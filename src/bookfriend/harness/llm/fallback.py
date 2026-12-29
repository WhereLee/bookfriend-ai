
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable, Iterator, Union

from .attempts import AttemptChunk, AttemptEnd, AttemptRun, CallFrame, SuccessOutcome, AbortedOutcome, FailureOutcome
from .cancel import CancelToken
from .circuit import CIRCUIT_FAILURE_CODES, ProviderCircuitBreaker
from .errors import LlmError, PROVIDER_CIRCUIT_OPEN
from .retry import (
    RetryExecutor,
    RetryPolicy,
    RetrySchedule,
    RetryStarted,
    RetryState,
    chunk_has_content,
)
from .types import (
    LlmFailure,
)

DEFAULT_FALLBACK_CODES = frozenset(
    {
        "RATE_LIMIT",
        "SERVER",
        "TIMEOUT",
        "TRANSPORT",
        "EMPTY_RESPONSE",
        "STREAM_CLOSED",
    }
)
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Route:
    provider: str
    model: str
    retry_policy: RetryPolicy | None = None

    def __post_init__(self) -> None:
        if not self.provider:
            raise ValueError("route provider must not be empty")
        if not self.model:
            raise ValueError("route model must not be empty")


@dataclass(frozen=True)
class RoutePlan:
    routes: tuple[Route, ...]
    allow_fallback_codes: frozenset[str] = field(
        default_factory=lambda: frozenset(DEFAULT_FALLBACK_CODES)
    )

    def __post_init__(self) -> None:
        routes = tuple(self.routes)
        if not routes:
            raise ValueError("route plan must contain at least one route")
        keys = [(route.provider, route.model) for route in routes]
        if len(set(keys)) != len(keys):
            raise ValueError("route plan must not contain duplicate routes")
        object.__setattr__(self, "routes", routes)
        object.__setattr__(
            self,
            "allow_fallback_codes",
            frozenset(str(code) for code in self.allow_fallback_codes),
        )


@dataclass(frozen=True)
class FallbackSchedule:
    from_provider: str
    from_model: str
    to_provider: str
    to_model: str
    failure: LlmFailure
    type: str = "fallback-schedule"


@dataclass(frozen=True)
class CircuitSkip:
    provider: str
    model: str
    next_provider: str | None = None
    next_model: str | None = None
    type: str = "circuit-skip"


FallbackFrame = Union[
    CallFrame,
    RetrySchedule,
    RetryStarted,
    FallbackSchedule,
    CircuitSkip,
]


class FallbackExecutor:

    def stream(
        self,
        plan: RoutePlan,
        attempt_factory: Callable[[Route], Callable[[RetryState], AttemptRun]],
        default_policy: RetryPolicy,
        state_for_route: Callable[[Route, RetryPolicy], RetryState],
        cancel: CancelToken,
        on_scheduled: Callable[[RetrySchedule], None] | None = None,
        on_started: Callable[[RetryStarted], None] | None = None,
        random: Callable[[], float] | None = None,
        clock: Callable[[], int] | None = None,
        circuit: ProviderCircuitBreaker | None = None,
    ) -> Iterator[FallbackFrame]:
        if not isinstance(plan, RoutePlan):
            raise TypeError("plan must be a RoutePlan")
        attempted = False
        for index, route in enumerate(plan.routes):
            if cancel.cancelled:
                return
            if circuit is not None and not circuit.allow(route.provider):
                log.warning(
                    "LLM provider circuit open; skipping route provider=%s model=%s",
                    route.provider, route.model,
                )
                next_route = (
                    plan.routes[index + 1]
                    if index + 1 < len(plan.routes)
                    else None
                )
                yield CircuitSkip(
                    provider=route.provider,
                    model=route.model,
                    next_provider=next_route.provider if next_route else None,
                    next_model=next_route.model if next_route else None,
                )
                continue
            attempted = True
            policy = route.retry_policy or default_policy
            state = state_for_route(route, policy)
            last_outcome, route_content = yield from self._stream_route(
                route=route,
                attempt_factory=attempt_factory,
                policy=policy,
                state=state,
                cancel=cancel,
                on_scheduled=on_scheduled,
                on_started=on_started,
                random=random,
                clock=clock,
                circuit=circuit,
            )
            if isinstance(last_outcome, SuccessOutcome | AbortedOutcome):
                return
            if last_outcome is None:
                return
            assert isinstance(last_outcome, FailureOutcome)
            if route_content:
                return
            if last_outcome.failure.code not in plan.allow_fallback_codes:
                return
            if index + 1 >= len(plan.routes):
                return
            next_route = plan.routes[index + 1]
            log.warning(
                "LLM fallback scheduled %s/%s -> %s/%s code=%s status=%s request_id=%s: %s",
                route.provider, route.model,
                next_route.provider, next_route.model,
                last_outcome.failure.code, last_outcome.failure.status,
                last_outcome.failure.request_id,
                last_outcome.failure.message[:300],
            )
            yield FallbackSchedule(
                from_provider=route.provider,
                from_model=route.model,
                to_provider=next_route.provider,
                to_model=next_route.model,
                failure=last_outcome.failure,
            )
        if circuit is not None and not attempted and plan.routes:
            log.error(
                "LLM call aborted: all providers are in circuit-open cooldown (%s)",
                ", ".join(route.provider for route in plan.routes),
            )
            raise LlmError.create(
                "all providers are in circuit-open cooldown",
                PROVIDER_CIRCUIT_OPEN,
            )

    def _stream_route(
        self,
        *,
        route: Route,
        attempt_factory: Callable[[Route], Callable[[RetryState], AttemptRun]],
        policy: RetryPolicy,
        state: RetryState,
        cancel: CancelToken,
        on_scheduled: Callable[[RetrySchedule], None] | None,
        on_started: Callable[[RetryStarted], None] | None,
        random: Callable[[], float] | None,
        clock: Callable[[], int] | None,
        circuit: ProviderCircuitBreaker | None,
    ) -> Iterator[FallbackFrame]:
        route_content = False
        last_outcome: SuccessOutcome | AbortedOutcome | FailureOutcome | None = None
        circuit_recorded = False
        retry = RetryExecutor()

        def bound_factory(state: RetryState, route: Route = route):
            return attempt_factory(route)(state)

        try:
            frames = retry.stream(
                bound_factory,
                policy,
                state,
                cancel,
                on_scheduled=on_scheduled,
                on_started=on_started,
                random=random,
                clock=clock,
                provider=route.provider,
                model=route.model,
            )
            try:
                for frame in frames:
                    if (
                        isinstance(frame, AttemptChunk)
                        and chunk_has_content(frame.chunk)
                    ):
                        route_content = True
                    if isinstance(frame, AttemptEnd):
                        last_outcome = frame.outcome
                        if circuit is not None:
                            if isinstance(frame.outcome, SuccessOutcome):
                                circuit.record_success(route.provider)
                                circuit_recorded = True
                            elif isinstance(frame.outcome, AbortedOutcome):
                                circuit.release(route.provider)
                                circuit_recorded = True
                    yield frame
            finally:
                close = getattr(frames, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception as exc:
                        log.warning("fallback stream close failed: %s", type(exc).__name__, exc_info=True)
            if cancel.cancelled:
                return last_outcome, route_content
            if (
                circuit is not None
                and not circuit_recorded
                and isinstance(last_outcome, FailureOutcome)
            ):
                if last_outcome.failure.code in CIRCUIT_FAILURE_CODES:
                    circuit.record_failure(route.provider)
                else:
                    circuit.record_neutral(route.provider)
                circuit_recorded = True
        finally:
            if circuit is not None and not circuit_recorded:
                circuit.release(route.provider)
        return last_outcome, route_content



__all__ = [
    "DEFAULT_FALLBACK_CODES",
    "CircuitSkip",
    "FallbackExecutor",
    "FallbackFrame",
    "FallbackSchedule",
    "Route",
    "RoutePlan",
]
