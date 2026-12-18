from __future__ import annotations

import os
import math
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from .errors import (
    RATE_LIMIT,
    SERVER,
    STREAM_CLOSED,
    TIMEOUT,
    TRANSPORT,
)
from ..standards import (
    LLM_CIRCUIT_COOLDOWN_S,
    LLM_CIRCUIT_FAILURE_THRESHOLD,
)

CIRCUIT_FAILURE_CODES = frozenset(
    {RATE_LIMIT, SERVER, STREAM_CLOSED, TIMEOUT, TRANSPORT}
)


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    lowered = raw.strip().lower()
    if lowered in {"1", "on", "true", "yes", "enabled"}:
        return True
    if lowered in {"0", "off", "false", "no", "disabled"}:
        return False
    raise ValueError(f"{name} must be on/off or true/false, got {raw!r}")


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be a finite number, got {raw!r}") from exc


@dataclass(frozen=True)
class CircuitConfig:
    enabled: bool = True
    failure_threshold: int = LLM_CIRCUIT_FAILURE_THRESHOLD
    cooldown_s: float = LLM_CIRCUIT_COOLDOWN_S

    def __post_init__(self) -> None:
        if self.failure_threshold < 1:
            raise ValueError("failure_threshold must be positive")
        if not math.isfinite(self.cooldown_s) or self.cooldown_s <= 0:
            raise ValueError("cooldown_s must be a positive finite number")

    @classmethod
    def from_env(cls) -> "CircuitConfig":
        return cls(
            enabled=_env_flag("HARNESS_LLM_CIRCUIT_ENABLED", True),
            failure_threshold=_env_int(
                "HARNESS_LLM_CIRCUIT_THRESHOLD",
                LLM_CIRCUIT_FAILURE_THRESHOLD,
            ),
            cooldown_s=_env_float(
                "HARNESS_LLM_CIRCUIT_COOLDOWN_S",
                LLM_CIRCUIT_COOLDOWN_S,
            ),
        )


@dataclass
class _CircuitState:
    consecutive_failures: int = 0
    opened_at: float | None = None
    probe_in_flight: bool = False
    opens: int = 0
    failures: int = 0
    recoveries: int = 0


class ProviderCircuitBreaker:

    def __init__(
        self,
        config: CircuitConfig | None = None,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.config = config or CircuitConfig.from_env()
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._states: dict[str, _CircuitState] = {}
        self._skips = 0
        self._probes = 0

    @classmethod
    def from_env(cls) -> "ProviderCircuitBreaker":
        return cls(CircuitConfig.from_env())

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    def allow(self, provider: str) -> bool:
        if not self.config.enabled:
            return True
        now = self._clock()
        with self._lock:
            state = self._states.get(provider)
            if state is None or state.opened_at is None:
                return True
            elapsed = now - state.opened_at
            if elapsed < self.config.cooldown_s or state.probe_in_flight:
                self._skips += 1
                return False
            state.probe_in_flight = True
            self._probes += 1
            return True

    def record_success(self, provider: str) -> None:
        if not self.config.enabled:
            return
        with self._lock:
            state = self._states.get(provider)
            if state is None:
                return
            was_open = state.opened_at is not None or state.probe_in_flight
            state.consecutive_failures = 0
            state.opened_at = None
            state.probe_in_flight = False
            if was_open:
                state.recoveries += 1

    def record_neutral(self, provider: str) -> None:
        if not self.config.enabled:
            return
        with self._lock:
            state = self._states.get(provider)
            if state is None:
                return
            was_open = state.opened_at is not None or state.probe_in_flight
            state.consecutive_failures = 0
            state.opened_at = None
            state.probe_in_flight = False
            if was_open:
                state.recoveries += 1

    def release(self, provider: str) -> None:
        if not self.config.enabled:
            return
        with self._lock:
            state = self._states.get(provider)
            if state is not None:
                state.probe_in_flight = False

    def record_failure(self, provider: str) -> None:
        if not self.config.enabled:
            return
        now = self._clock()
        with self._lock:
            state = self._states.setdefault(provider, _CircuitState())
            state.failures += 1
            was_probe = state.probe_in_flight
            was_open = state.opened_at is not None
            state.probe_in_flight = False
            state.consecutive_failures += 1
            if was_probe or was_open:
                state.opened_at = now
                state.opens += 1
                return
            if state.consecutive_failures >= self.config.failure_threshold:
                state.opened_at = now
                state.opens += 1

    def counters(self) -> dict[str, int]:
        with self._lock:
            states = list(self._states.values())
            opens = sum(state.opens for state in states)
            failures = sum(state.failures for state in states)
            recoveries = sum(state.recoveries for state in states)
            skips = self._skips
            probes = self._probes
        return {
            "circuit_open": opens,
            "circuit_failures": failures,
            "circuit_skips": skips,
            "circuit_probes": probes,
            "circuit_recoveries": recoveries,
        }

    def snapshot(self) -> dict[str, dict[str, Any]]:
        now = self._clock()
        with self._lock:
            entries = []
            for provider, state in self._states.items():
                if (
                    state.consecutive_failures == 0
                    and state.opened_at is None
                    and state.opens == 0
                    and state.failures == 0
                ):
                    continue
                if state.opened_at is None:
                    phase = "closed"
                    remaining = 0.0
                else:
                    remaining = max(
                        0.0, self.config.cooldown_s - (now - state.opened_at)
                    )
                    if remaining > 0:
                        phase = "open"
                    elif state.probe_in_flight:
                        phase = "half-open-probe"
                    else:
                        phase = "half-open"
                entries.append(
                    (
                        provider,
                        {
                            "state": phase,
                            "consecutiveFailures": state.consecutive_failures,
                            "opens": state.opens,
                            "failures": state.failures,
                            "recoveries": state.recoveries,
                            "cooldownRemainingS": round(remaining, 3),
                        },
                    )
                )
        return dict(sorted(entries))


__all__ = [
    "CIRCUIT_FAILURE_CODES",
    "CircuitConfig",
    "ProviderCircuitBreaker",
]
