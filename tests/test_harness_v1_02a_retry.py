from __future__ import annotations

import pytest

from bookfriend.harness.llm import (
    AttemptEnd,
    AttemptRun,
    AttemptStart,
    Error,
    FinishChunk,
    LlmFailure,
    RetryExecutor,
    RetryPolicy,
    RetrySchedule,
    RetryStarted,
    RetryState,
    Stop,
    TextDelta,
)
from bookfriend.harness.llm.cancel import CancelReason, CancelToken
from bookfriend.harness.llm.errors import LlmError
from bookfriend.harness.llm.retry import local_delay


def execute(factory, policy, state, cancel, **kwargs):
    return RetryExecutor().stream(
        factory,
        policy,
        state,
        cancel,
        provider="p",
        model="m",
        **kwargs,
    )


def run(*chunks: object, provider: str = "p", model: str = "m") -> AttemptRun:
    return AttemptRun(provider=provider, model=model, stream=iter(chunks))


def failure(code: str = "RATE_LIMIT") -> FinishChunk:
    return FinishChunk(Error(LlmFailure("boom", code)))


def success() -> FinishChunk:
    return FinishChunk(Stop())


def policy(**kwargs) -> RetryPolicy:
    values = {"initial_delay_ms": 1, "max_delay_ms": 10, "jitter_ratio": 0.0}
    values.update(kwargs)
    return RetryPolicy(**values)


def test_retries_transient_failure_then_succeeds() -> None:
    calls = 0
    scheduled: list[RetrySchedule] = []
    started: list[RetryStarted] = []

    def factory(state: RetryState) -> AttemptRun:
        nonlocal calls
        calls += 1
        if calls == 1:
            return run(failure())
        return run(TextDelta(0, "b"), success())

    frames = list(
        execute(
            factory,
            policy(max_retries=1),
            RetryState(),
            CancelToken(),
            on_scheduled=scheduled.append,
            on_started=started.append,
            clock=lambda: 1,
        )
    )
    starts = [frame for frame in frames if isinstance(frame, AttemptStart)]
    ends = [frame for frame in frames if isinstance(frame, AttemptEnd)]
    assert len(starts) == 2
    assert starts[0].attempt_id != starts[1].attempt_id
    assert [end.outcome.kind for end in ends] == ["failure", "success"]
    assert scheduled[0].retry == 1
    assert scheduled[0].failure.code == "RATE_LIMIT"
    assert started[0].retry == 1


def test_visible_content_stops_retry() -> None:
    calls = 0
    scheduled: list[RetrySchedule] = []

    def factory(state: RetryState) -> AttemptRun:
        nonlocal calls
        calls += 1
        if calls == 1:
            return run(TextDelta(0, "a"), failure())
        return run(TextDelta(0, "b"), success())

    frames = list(
        execute(
            factory,
            policy(max_retries=2),
            RetryState(),
            CancelToken(),
            on_scheduled=scheduled.append,
            clock=lambda: 1,
        )
    )
    assert calls == 1
    assert scheduled == []
    assert sum(isinstance(frame, AttemptStart) for frame in frames) == 1
    ends = [frame for frame in frames if isinstance(frame, AttemptEnd)]
    assert [end.outcome.kind for end in ends] == ["failure"]


def test_normal_policy_stops_at_max_retries() -> None:
    calls = 0

    def factory(state: RetryState) -> AttemptRun:
        nonlocal calls
        calls += 1
        return run(failure())

    frames = list(
        execute(
            factory,
            policy(max_retries=1),
            RetryState(),
            CancelToken(),
            clock=lambda: 1,
        )
    )
    assert calls == 2
    assert sum(isinstance(frame, AttemptStart) for frame in frames) == 2
    assert [frame.outcome.kind for frame in frames if isinstance(frame, AttemptEnd)] == [
        "failure",
        "failure",
    ]


def test_non_retryable_failure_does_not_retry() -> None:
    calls = 0

    def factory(state: RetryState) -> AttemptRun:
        nonlocal calls
        calls += 1
        return run(failure("INVALID_REQUEST"))

    frames = list(
        execute(
            factory,
            policy(),
            RetryState(),
            CancelToken(),
            clock=lambda: 1,
        )
    )
    assert calls == 1
    assert not any(isinstance(frame, RetrySchedule) for frame in frames)


def test_cancel_during_wait_skips_started_callback() -> None:
    token = CancelToken()
    scheduled: list[RetrySchedule] = []
    started: list[RetryStarted] = []
    calls = 0

    def factory(state: RetryState) -> AttemptRun:
        nonlocal calls
        calls += 1
        return run(failure())

    def on_scheduled(schedule: RetrySchedule) -> None:
        scheduled.append(schedule)
        token.cancel(CancelReason.USER)

    frames = list(
        execute(
            factory,
            policy(max_retries=3, initial_delay_ms=1000, max_delay_ms=1000),
            RetryState(),
            token,
            on_scheduled=on_scheduled,
            on_started=started.append,
            clock=lambda: 1,
        )
    )
    assert len(scheduled) == 1
    assert started == []
    assert calls == 1
    assert not any(isinstance(frame, AttemptStart) for frame in frames[1:])


def test_retry_after_beyond_max_delay_is_terminal_for_normal() -> None:
    failure_chunk = FinishChunk(
        Error(LlmFailure("busy", "RATE_LIMIT", provider_retry_after_ms=5000))
    )
    calls = 0

    def factory(state: RetryState) -> AttemptRun:
        nonlocal calls
        calls += 1
        return run(failure_chunk)

    frames = list(
        execute(
            factory,
            policy(max_delay_ms=100),
            RetryState(),
            CancelToken(),
            clock=lambda: 1,
        )
    )
    assert calls == 1
    assert not any(isinstance(frame, RetrySchedule) for frame in frames)


def test_always_policy_ignores_max_retries() -> None:
    calls = 0

    def factory(state: RetryState) -> AttemptRun:
        nonlocal calls
        calls += 1
        if calls < 2:
            return run(failure())
        return run(success())

    frames = list(
        execute(
            factory,
            policy(mode="always", max_retries=0),
            RetryState(),
            CancelToken(),
            clock=lambda: 1,
        )
    )
    assert calls == 2
    assert [frame.outcome.kind for frame in frames if isinstance(frame, AttemptEnd)] == [
        "failure",
        "success",
    ]


def test_factory_failure_is_framed_and_retryable() -> None:
    calls = 0

    def factory(state: RetryState) -> AttemptRun:
        nonlocal calls
        calls += 1
        raise LlmError.create("prepare failed", "SERVER")

    frames = list(
        execute(
            factory,
            policy(max_retries=1),
            RetryState(),
            CancelToken(),
            clock=lambda: 1,
        )
    )
    assert calls == 2
    assert sum(isinstance(frame, AttemptStart) for frame in frames) == 2
    assert [frame.outcome.kind for frame in frames if isinstance(frame, AttemptEnd)] == [
        "failure",
        "failure",
    ]
    assert any(isinstance(frame, RetrySchedule) for frame in frames)


def test_consumer_exception_propagates_without_retry() -> None:
    calls = 0

    def factory(state: RetryState) -> AttemptRun:
        nonlocal calls
        calls += 1
        return run(TextDelta(0, "a"), failure())

    stream = execute(
        factory,
        policy(max_retries=5),
        RetryState(),
        CancelToken(),
        clock=lambda: 1,
    )
    next(stream)
    next(stream)
    with pytest.raises(RuntimeError):
        stream.throw(RuntimeError("consumer failed"))
    assert calls == 1


def test_existing_retry_state_is_used_and_reused() -> None:
    scheduled: list[RetrySchedule] = []
    calls = 0

    def factory(state: RetryState) -> AttemptRun:
        nonlocal calls
        calls += 1
        return run(failure())

    frames = list(
        execute(
            factory,
            policy(max_retries=1),
            RetryState(retry=1, retry_id="existing"),
            CancelToken(),
            on_scheduled=scheduled.append,
            clock=lambda: 1,
        )
    )
    assert calls == 1
    assert scheduled == []
    assert not any(isinstance(frame, RetrySchedule) for frame in frames)


def test_local_delay_is_bounded_and_jittered() -> None:
    value = local_delay(policy(initial_delay_ms=100, max_delay_ms=250), 2, lambda: 1.0)
    assert 100 <= value <= 250
    value = local_delay(policy(initial_delay_ms=100, max_delay_ms=250), 100, lambda: 0.0)
    assert value <= 250
