from __future__ import annotations

from bookfriend.harness.llm import (
    AttemptEnd,
    AttemptRun,
    Error,
    ToolCallDelta,
    FallbackExecutor,
    FallbackSchedule,
    FinishChunk,
    LlmError,
    LlmFailure,
    RetryPolicy,
    RetryState,
    Route,
    RoutePlan,
    Stop,
    TextDelta,
)
from bookfriend.harness.llm.cancel import CancelToken


def failure(code: str) -> FinishChunk:
    return FinishChunk(Error(LlmFailure("boom", code)))


def success() -> FinishChunk:
    return FinishChunk(Stop())


def policy() -> RetryPolicy:
    return RetryPolicy(
        max_retries=0,
        initial_delay_ms=1,
        max_delay_ms=2,
        jitter_ratio=0.0,
    )


def plan(codes: set[str] | None = None) -> RoutePlan:
    return RoutePlan(
        routes=(Route("p1", "m"), Route("p2", "m")),
        allow_fallback_codes=frozenset(codes or {"AUTH", "SERVER"}),
    )


def test_falls_back_before_any_content() -> None:
    calls: list[str] = []

    def factory(route: Route):
        calls.append(route.provider)

        def attempt(state: RetryState) -> AttemptRun:
            if route.provider == "p1":
                return AttemptRun(
                    provider=route.provider,
                    model=route.model,
                    stream=iter([failure("AUTH")]),
                )
            return AttemptRun(
                provider=route.provider,
                model=route.model,
                stream=iter([TextDelta(0, "ok"), success()]),
            )

        return attempt

    frames = list(
        FallbackExecutor().stream(
            plan(),
            factory,
            policy(),
            lambda route, policy: RetryState(),
            CancelToken(),
        )
    )
    assert calls == ["p1", "p2"]
    assert any(isinstance(frame, FallbackSchedule) for frame in frames)
    assert [frame.outcome.kind for frame in frames if isinstance(frame, AttemptEnd)] == [
        "failure",
        "success",
    ]


def test_falls_back_when_primary_prepare_fails() -> None:
    calls: list[str] = []

    def factory(route: Route):
        calls.append(route.provider)
        if route.provider == "p1":
            raise LlmError.create("no adapter", "NO_ADAPTER")

        def attempt(state: RetryState) -> AttemptRun:
            return AttemptRun(route.provider, route.model, iter([success()]))

        return attempt

    frames = list(
        FallbackExecutor().stream(
            plan({"NO_ADAPTER"}),
            factory,
            policy(),
            lambda route, policy: RetryState(),
            CancelToken(),
        )
    )
    assert calls == ["p1", "p2"]
    assert any(isinstance(frame, FallbackSchedule) for frame in frames)
    assert [frame.outcome.kind for frame in frames if isinstance(frame, AttemptEnd)] == [
        "failure",
        "success",
    ]


def test_does_not_fall_back_after_content() -> None:
    calls: list[str] = []

    def factory(route: Route):
        calls.append(route.provider)

        def attempt(state: RetryState) -> AttemptRun:
            if route.provider == "p1":
                return AttemptRun(
                    provider=route.provider,
                    model=route.model,
                    stream=iter([TextDelta(0, "half"), failure("SERVER")]),
                )
            return AttemptRun(
                provider=route.provider,
                model=route.model,
                stream=iter([success()]),
            )

        return attempt

    frames = list(
        FallbackExecutor().stream(
            plan(),
            factory,
            policy(),
            lambda route, policy: RetryState(),
            CancelToken(),
        )
    )
    assert calls == ["p1"]
    assert not any(isinstance(frame, FallbackSchedule) for frame in frames)


def test_id_only_tool_call_delta_blocks_fallback() -> None:
    calls: list[str] = []

    def factory(route: Route):
        calls.append(route.provider)

        def attempt(state: RetryState) -> AttemptRun:
            return AttemptRun(
                provider=route.provider,
                model=route.model,
                stream=iter(
                    [
                        ToolCallDelta(
                            index=0,
                            id="call-1",
                            name=None,
                            arguments_delta="",
                        ),
                        failure("SERVER"),
                    ]
                ),
            )

        return attempt

    frames = list(
        FallbackExecutor().stream(
            plan(),
            factory,
            policy(),
            lambda route, policy: RetryState(),
            CancelToken(),
        )
    )
    assert calls == ["p1"]
    assert not any(isinstance(frame, FallbackSchedule) for frame in frames)


def test_code_outside_allowlist_does_not_fall_back() -> None:
    calls: list[str] = []

    def factory(route: Route):
        calls.append(route.provider)

        def attempt(state: RetryState) -> AttemptRun:
            return AttemptRun(
                provider=route.provider,
                model=route.model,
                stream=iter([failure("INVALID_REQUEST")]),
            )

        return attempt

    frames = list(
        FallbackExecutor().stream(
            plan({"AUTH"}),
            factory,
            policy(),
            lambda route, policy: RetryState(),
            CancelToken(),
        )
    )
    assert calls == ["p1"]
    assert not any(isinstance(frame, FallbackSchedule) for frame in frames)


def test_all_routes_fail_returns_last_failure() -> None:
    calls: list[str] = []

    def factory(route: Route):
        calls.append(route.provider)

        def attempt(state: RetryState) -> AttemptRun:
            return AttemptRun(
                provider=route.provider,
                model=route.model,
                stream=iter([failure("SERVER")]),
            )

        return attempt

    frames = list(
        FallbackExecutor().stream(
            plan(),
            factory,
            policy(),
            lambda route, policy: RetryState(),
            CancelToken(),
        )
    )
    assert calls == ["p1", "p2"]
    ends = [frame.outcome for frame in frames if isinstance(frame, AttemptEnd)]
    assert [outcome.kind for outcome in ends] == ["failure", "failure"]


def test_cancelled_plan_does_not_start() -> None:
    token = CancelToken()
    token.cancel()
    calls: list[str] = []

    def factory(route: Route):
        calls.append(route.provider)
        return lambda state: AttemptRun(route.provider, route.model, iter([success()]))

    frames = list(
        FallbackExecutor().stream(
            plan(),
            factory,
            policy(),
            lambda route, policy: RetryState(),
            token,
        )
    )
    assert calls == []
    assert frames == []


def test_cancel_during_retry_wait_does_not_schedule_fallback() -> None:
    token = CancelToken()

    def factory(route: Route):
        def attempt(state: RetryState) -> AttemptRun:
            return AttemptRun(
                provider=route.provider,
                model=route.model,
                stream=iter([failure("SERVER")]),
            )

        return attempt

    def on_scheduled(schedule) -> None:
        token.cancel()

    frames = list(
        FallbackExecutor().stream(
            plan(),
            factory,
            RetryPolicy(
                max_retries=3,
                initial_delay_ms=1000,
                max_delay_ms=1000,
                jitter_ratio=0.0,
            ),
            lambda route, policy: RetryState(),
            token,
            on_scheduled=on_scheduled,
        )
    )
    assert not any(isinstance(frame, FallbackSchedule) for frame in frames)


def test_success_does_not_start_fallback() -> None:
    calls: list[str] = []

    def factory(route: Route):
        calls.append(route.provider)

        def attempt(state: RetryState) -> AttemptRun:
            return AttemptRun(
                provider=route.provider,
                model=route.model,
                stream=iter([TextDelta(0, "ok"), success()]),
            )

        return attempt

    list(
        FallbackExecutor().stream(
            plan(),
            factory,
            policy(),
            lambda route, policy: RetryState(),
            CancelToken(),
        )
    )
    assert calls == ["p1"]


def test_fallback_schedule_carries_routes_and_failure() -> None:
    def factory(route: Route):
        def attempt(state: RetryState) -> AttemptRun:
            if route.provider == "p1":
                return AttemptRun(route.provider, route.model, iter([failure("AUTH")]))
            return AttemptRun(route.provider, route.model, iter([success()]))

        return attempt

    frames = list(
        FallbackExecutor().stream(
            plan(),
            factory,
            policy(),
            lambda route, policy: RetryState(),
            CancelToken(),
        )
    )
    schedule = next(frame for frame in frames if isinstance(frame, FallbackSchedule))
    assert schedule.from_provider == "p1"
    assert schedule.to_provider == "p2"
    assert schedule.failure.code == "AUTH"
