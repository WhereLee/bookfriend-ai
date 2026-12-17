from __future__ import annotations

from dataclasses import dataclass

PRIMARY_ROUTE_SHARE = 0.55
MIN_ATTEMPT_BUDGET_S = 0.05


@dataclass(frozen=True)
class AttemptTimeouts:
    request_timeout_s: float
    stream_idle_timeout_s: float


def slow_attempt_count(
    *,
    attempts_left: int,
    timeout_max_retries: int,
) -> int:
    return max(1, min(max(1, attempts_left), max(0, timeout_max_retries) + 1))


def route_budget_s(
    remaining_s: float,
    *,
    route_index: int,
    route_count: int,
) -> float:
    remaining = max(0.0, remaining_s)
    if route_count > 1 and route_index < route_count - 1:
        return remaining * PRIMARY_ROUTE_SHARE
    return remaining


def attempt_timeout_budget_s(
    remaining_s: float | None,
    *,
    route_index: int,
    route_count: int,
    attempts_left: int,
    timeout_max_retries: int,
) -> float | None:
    if remaining_s is None:
        return None
    budget = route_budget_s(
        remaining_s,
        route_index=route_index,
        route_count=max(1, route_count),
    )
    slow_attempts = slow_attempt_count(
        attempts_left=attempts_left,
        timeout_max_retries=timeout_max_retries,
    )
    return max(MIN_ATTEMPT_BUDGET_S, budget / slow_attempts)


def bounded_timeouts(
    *,
    request_timeout_s: float,
    stream_idle_timeout_s: float,
    attempt_budget_s: float | None,
) -> AttemptTimeouts:
    if attempt_budget_s is None:
        return AttemptTimeouts(
            request_timeout_s=request_timeout_s,
            stream_idle_timeout_s=stream_idle_timeout_s,
        )
    return AttemptTimeouts(
        request_timeout_s=min(request_timeout_s, attempt_budget_s),
        stream_idle_timeout_s=min(stream_idle_timeout_s, attempt_budget_s),
    )


__all__ = [
    "AttemptTimeouts",
    "MIN_ATTEMPT_BUDGET_S",
    "PRIMARY_ROUTE_SHARE",
    "attempt_timeout_budget_s",
    "bounded_timeouts",
    "route_budget_s",
    "slow_attempt_count",
]
