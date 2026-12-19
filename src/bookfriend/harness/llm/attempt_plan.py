from __future__ import annotations

import time
from typing import Any

from .attempts import AttemptRun
from .budget import AttemptTimeouts, attempt_timeout_budget_s, bounded_timeouts
from .cancel import CancelToken
from .types import GenerateOptions, LlmCallConfig


def route_positions(plan: Any) -> dict[tuple[str, str], int]:
    return {
        (route.provider, route.model): index
        for index, route in enumerate(plan.routes)
    }


def attempt_allowance(policy: Any, retry: int) -> int:
    if policy.mode == "normal":
        return max(1, policy.max_retries - retry + 1)
    return max(1, policy.timeout_max_retries + 1)


def remaining_budget_s(deadline: float | None) -> float | None:
    if deadline is None:
        return None
    return max(0.0, deadline - time.monotonic())


def prepare_attempt_call(
    llm: Any,
    route: Any,
    cancel: CancelToken,
    *,
    reasoning_effort: str | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    stop: tuple[str, ...] | None = None,
) -> Any:
    config = LlmCallConfig(
        provider=route.provider,
        model=route.model,
        reasoning_effort=reasoning_effort,
        temperature=temperature,
        max_tokens=max_tokens,
        stop=stop,
    )
    return llm.prepare_call(config, cancel)


def attempt_timeouts(
    prepared: Any,
    remaining_s: float | None,
    *,
    route_index: int,
    route_count: int,
    attempts_left: int,
    timeout_max_retries: int,
) -> AttemptTimeouts | None:
    budget = attempt_timeout_budget_s(
        remaining_s,
        route_index=route_index,
        route_count=route_count,
        attempts_left=attempts_left,
        timeout_max_retries=timeout_max_retries,
    )
    if budget is None:
        return None
    base_request = (
        prepared.request_timeout_s
        if prepared.request_timeout_s is not None
        else budget
    )
    base_idle = (
        prepared.stream_idle_timeout_s
        if prepared.stream_idle_timeout_s is not None
        else budget
    )
    return bounded_timeouts(
        request_timeout_s=base_request,
        stream_idle_timeout_s=base_idle,
        attempt_budget_s=budget,
    )


def build_attempt_run(
    route: Any,
    prepared: Any,
    options: GenerateOptions,
) -> AttemptRun:
    return AttemptRun(
        provider=route.provider,
        model=route.model,
        stream=prepared.stream(options),
    )


__all__ = [
    "attempt_allowance",
    "attempt_timeouts",
    "build_attempt_run",
    "prepare_attempt_call",
    "remaining_budget_s",
    "route_positions",
]
