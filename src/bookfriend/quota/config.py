from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from typing import Mapping

log = logging.getLogger("bookfriend.quota")

_TRUE = frozenset({"1", "on", "true", "yes"})
_WARN_LOCK = threading.Lock()
_WARNED: set[str] = set()


def reset_warnings() -> None:
    with _WARN_LOCK:
        _WARNED.clear()


def warn_once(key: str, message: str, *args: object) -> None:
    with _WARN_LOCK:
        if key in _WARNED:
            return
        _WARNED.add(key)
    log.warning(message, *args)


def _flag(env: Mapping[str, str], name: str, default: bool = False) -> bool:
    raw = env.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in _TRUE


def _number(
    env: Mapping[str, str],
    name: str,
    default: float,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    raw = env.get(name)
    if raw is None or not str(raw).strip():
        value = default
    else:
        try:
            value = float(str(raw).strip())
        except ValueError:
            value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def _integer(
    env: Mapping[str, str],
    name: str,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    raw = env.get(name)
    if raw is None or not str(raw).strip():
        value = default
    else:
        try:
            value = int(str(raw).strip())
        except ValueError:
            value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


@dataclass(frozen=True, slots=True)
class QuotaConfig:
    enabled: bool = False
    base_url: str = ""
    secret: str = ""
    timeout_s: float = 2.0
    max_retries: int = 2
    retry_backoff_s: float = 0.2
    estimate_credits: int = 500
    renew_interval_s: float = 0.0
    min_renew_interval_s: float = 1.0
    default_ttl_s: float = 1800.0
    require_context: bool = True
    fail_open: bool = False

    @property
    def configured(self) -> bool:
        return (
            self.base_url.startswith(("http://", "https://"))
            and bool(self.base_url)
            and bool(self.secret)
        )

    @property
    def active(self) -> bool:
        return self.enabled and self.configured

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "QuotaConfig":
        source = os.environ if env is None else env
        base_url = str(source.get("BOOKFRIEND_CORE_BASE_URL", "") or "").strip()
        base_url = base_url.rstrip("/")
        secret = str(source.get("BOOKFRIEND_INTERNAL_AUTH_SECRET", "") or "").strip()
        return cls(
            enabled=_flag(source, "BOOKFRIEND_QUOTA_ENABLED", False),
            base_url=base_url,
            secret=secret,
            timeout_s=_number(
                source, "BOOKFRIEND_QUOTA_TIMEOUT_S", 2.0, minimum=0.1, maximum=30.0
            ),
            max_retries=_integer(
                source, "BOOKFRIEND_QUOTA_MAX_RETRIES", 2, minimum=0, maximum=2
            ),
            retry_backoff_s=_number(
                source,
                "BOOKFRIEND_QUOTA_RETRY_BACKOFF_S",
                0.2,
                minimum=0.0,
                maximum=5.0,
            ),
            estimate_credits=_integer(
                source,
                "BOOKFRIEND_QUOTA_ESTIMATE_CREDITS",
                500,
                minimum=1,
                maximum=10_000_000,
            ),
            renew_interval_s=_number(
                source,
                "BOOKFRIEND_QUOTA_RENEW_INTERVAL_S",
                0.0,
                minimum=0.0,
                maximum=86_400.0,
            ),
            min_renew_interval_s=_number(
                source,
                "BOOKFRIEND_QUOTA_MIN_RENEW_INTERVAL_S",
                1.0,
                minimum=0.001,
                maximum=3600.0,
            ),
            default_ttl_s=_number(
                source,
                "BOOKFRIEND_QUOTA_DEFAULT_TTL_S",
                1800.0,
                minimum=1.0,
                maximum=86_400.0,
            ),
            require_context=_flag(
                source, "BOOKFRIEND_QUOTA_REQUIRE_CONTEXT", True
            ),
            fail_open=_flag(source, "BOOKFRIEND_QUOTA_FAIL_OPEN", False),
        )


def warn_missing_config(config: QuotaConfig) -> None:
    warn_once(
        "quota_enabled_without_config",
        "BOOKFRIEND_QUOTA_ENABLED is on but BOOKFRIEND_CORE_BASE_URL "
        "or BOOKFRIEND_INTERNAL_AUTH_SECRET is missing/invalid; "
        "quota integration stays disabled",
    )


__all__ = [
    "QuotaConfig",
    "reset_warnings",
    "warn_missing_config",
    "warn_once",
]
