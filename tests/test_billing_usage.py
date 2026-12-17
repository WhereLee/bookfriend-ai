from __future__ import annotations

import threading
from types import SimpleNamespace

from quota_helpers import FakeQuotaClient

from bookfriend.harness.llm import (
    AttemptEnd,
    AttemptRun,
    AttemptStart,
    BlockStart,
    CancelToken,
    Error as FinishError,
    FailureOutcome,
    FallbackExecutor,
    FallbackSchedule,
    FinishChunk,
    LlmFailure,
    RetryPolicy,
    RetryState,
    Route,
    RoutePlan,
    Stop,
    SuccessOutcome,
    TextDelta,
    TokenUsage,
    UsageChunk,
)
from bookfriend.quota import (
    QuotaTurn,
    Reservation,
    TurnOutcome,
    classify_turn,
    extract_turn_usage,
    resolve_model_info,
)
from bookfriend.usage import Usage, snapshot_to_quota_usage


def _event(type_: str, seq: int | None = None, **data):
    return SimpleNamespace(type=type_, seq=seq, data=data)


def _reservation() -> Reservation:
    return Reservation(
        reservation_no="RSV-1",
        reserved_credits=500,
        expires_at=None,
        raw={},
    )


def test_extract_turn_usage_accounts_failed_attempts() -> None:
    events = [
        _event(
            "assistant/attempt",
            1,
            turn=1,
            step=1,
            attemptId="attempt-1",
            usage={
                "inputTokens": 30,
                "outputTokens": 2,
                "cacheReadTokens": 4,
            },
        ),
        _event(
            "assistant/message",
            2,
            turn=1,
            step=1,
            attemptId="attempt-2",
            usage={
                "inputTokens": 1,
                "outputTokens": 1,
                "cacheReadTokens": 0,
            },
        ),
        _event("tool/call", 3, turn=1, step=1, name="read_chapter"),
        _event(
            "assistant/attempt",
            4,
            turn=1,
            step=1,
            attemptId="attempt-3",
        ),
    ]

    usage = extract_turn_usage(events, 1)
    assert usage.prompt_tokens == 31
    assert usage.completion_tokens == 3
    assert usage.cached_tokens == 4
    assert usage.cache_miss_tokens == 31
    assert usage.llm_calls == 2
    assert usage.tool_calls == 1
    assert usage.consumed is True


def test_extract_turn_usage_dedupes_attempt_ids_and_seqs() -> None:
    events = [
        _event(
            "assistant/attempt",
            1,
            turn=1,
            attemptId="a1",
            usage={"inputTokens": 10, "outputTokens": 2},
        ),
        _event(
            "assistant/message",
            2,
            turn=1,
            attemptId="a1",
            usage={"inputTokens": 10, "outputTokens": 2},
        ),
        _event(
            "assistant/message",
            2,
            turn=1,
            attemptId="a1",
            usage={"inputTokens": 10, "outputTokens": 2},
        ),
        _event(
            "assistant/message",
            3,
            turn=1,
            attemptId="a2",
            usage={"inputTokens": 5, "outputTokens": 1},
        ),
        _event("tool/call", 4, turn=1, name="read_chapter"),
        _event("tool/call", 4, turn=1, name="read_chapter"),
    ]

    usage = extract_turn_usage(events, 1)
    assert usage.prompt_tokens == 15
    assert usage.completion_tokens == 3
    assert usage.llm_calls == 2
    assert usage.tool_calls == 1


def test_extract_turn_usage_attributes_compaction_summary_to_owner_turn() -> None:
    events = [
        _event("compaction/start", 1, compactionId="c1", turn=1),
        _event(
            "compaction/summary",
            2,
            compactionId="c1",
            usage={
                "inputTokens": 70,
                "outputTokens": 9,
                "reasoningTokens": 2,
                "cacheReadTokens": 20,
            },
        ),
        _event("compaction/end", 3, compactionId="c1", turn=1),
        _event("compaction/start", 4, compactionId="manual", turn=None),
        _event(
            "compaction/summary",
            5,
            compactionId="manual",
            usage={"inputTokens": 999, "outputTokens": 99},
        ),
        _event("compaction/end", 6, compactionId="manual", turn=None),
        _event("compaction/start", 7, compactionId="c2", turn=2),
        _event(
            "compaction/summary",
            8,
            compactionId="c2",
            usage={"inputTokens": 500, "outputTokens": 50},
        ),
        _event(
            "compaction/summary",
            9,
            compactionId="unknown",
            usage={"inputTokens": 444, "outputTokens": 44},
        ),
        _event(
            "assistant/message",
            10,
            turn=1,
            usage={
                "inputTokens": 12,
                "outputTokens": 7,
                "cacheReadTokens": 5,
            },
        ),
        _event("tool/call", 11, turn=1, name="read_chapter"),
        _event(
            "assistant/attempt",
            12,
            turn=1,
            usage={
                "inputTokens": 30,
                "outputTokens": 2,
                "cacheReadTokens": 4,
            },
        ),
        _event("assistant/attempt", 13, turn=1),
        _event("turn/end", 14, turn=1, reason={"kind": "completed"}),
    ]

    first = extract_turn_usage(events, 1)
    assert first.prompt_tokens == 112
    assert first.completion_tokens == 18
    assert first.reasoning_tokens == 2
    assert first.cached_tokens == 29
    assert first.cache_miss_tokens == 112
    assert first.llm_calls == 3
    assert first.tool_calls == 1

    second = extract_turn_usage(events, 2)
    assert second.prompt_tokens == 500
    assert second.completion_tokens == 50
    assert second.llm_calls == 1

    assert extract_turn_usage(events, 3).consumed is False


def test_extract_turn_usage_compaction_usage_from_compaction_end() -> None:
    events = [
        _event(
            "compaction/summary",
            1,
            compactionId="c-late",
            usage={"inputTokens": 15, "outputTokens": 3},
        ),
        _event("compaction/end", 2, compactionId="c-late", turn=1),
    ]
    usage = extract_turn_usage(events, 1)
    assert usage.prompt_tokens == 15
    assert usage.completion_tokens == 3
    assert usage.llm_calls == 1


def test_extract_turn_usage_seq_scope_aggregates_multiple_turns() -> None:
    events = [
        _event(
            "assistant/message",
            1,
            turn=1,
            usage={"inputTokens": 100, "outputTokens": 10},
        ),
        _event("turn/start", 2, turn=2),
        _event(
            "assistant/message",
            3,
            turn=2,
            usage={
                "inputTokens": 10,
                "outputTokens": 2,
                "cacheReadTokens": 3,
            },
        ),
        _event("turn/end", 4, turn=2, reason={"kind": "completed"}),
        _event("turn/start", 5, turn=3),
        _event(
            "compaction/start",
            6,
            compactionId="c-scope",
            turn=3,
        ),
        _event(
            "compaction/summary",
            7,
            compactionId="c-scope",
            usage={"inputTokens": 20, "outputTokens": 4},
        ),
        _event("compaction/end", 8, compactionId="c-scope", turn=3),
        _event(
            "assistant/message",
            9,
            turn=3,
            usage={"inputTokens": 5, "outputTokens": 1},
        ),
        _event("turn/end", 10, turn=3, reason={"kind": "completed"}),
        _event("turn/start", 11, turn=4),
        _event(
            "assistant/message",
            12,
            turn=4,
            usage={"inputTokens": 999, "outputTokens": 99},
        ),
        _event("turn/end", 13, turn=4, reason={"kind": "completed"}),
    ]

    usage = extract_turn_usage(events, 2, start_seq=2, end_seq=11)
    assert usage.prompt_tokens == 35
    assert usage.completion_tokens == 7
    assert usage.cached_tokens == 3
    assert usage.cache_miss_tokens == 35
    assert usage.llm_calls == 3

    with_end = extract_turn_usage(events, 2, start_seq=2, end_seq=11)
    assert with_end == usage
    only_first = extract_turn_usage(events, 2, start_seq=2, end_seq=5)
    assert only_first.prompt_tokens == 10
    assert only_first.llm_calls == 1


def test_extract_turn_usage_turn_range_scope_without_seq() -> None:
    events = [
        _event(
            "assistant/message",
            1,
            turn=2,
            usage={"inputTokens": 10, "outputTokens": 2},
        ),
        _event(
            "assistant/message",
            2,
            turn=3,
            usage={"inputTokens": 5, "outputTokens": 1},
        ),
        _event(
            "assistant/message",
            3,
            turn=4,
            usage={"inputTokens": 999, "outputTokens": 99},
        ),
    ]
    usage = extract_turn_usage(events, 2, turn_end=3)
    assert usage.prompt_tokens == 15
    assert usage.completion_tokens == 3
    assert usage.llm_calls == 2


def test_extract_turn_usage_merges_web_usage_in_quota_semantics() -> None:
    events = [
        _event(
            "assistant/message",
            1,
            turn=1,
            usage={
                "inputTokens": 12,
                "outputTokens": 7,
                "cacheReadTokens": 5,
            },
        ),
        _event("tool/call", 2, turn=1, name="web_search"),
    ]
    web_usage = {
        "prompt_tokens": 20,
        "completion_tokens": 5,
        "reasoning_tokens": 1,
        "cached_tokens": 80,
        "cache_miss_tokens": 20,
        "llm_calls": 1,
        "tool_calls": 2,
        "web_calls": 3,
    }

    usage = extract_turn_usage(events, 1, web_usage)
    assert usage.prompt_tokens == 32
    assert usage.completion_tokens == 12
    assert usage.reasoning_tokens == 1
    assert usage.cached_tokens == 85
    assert usage.cache_miss_tokens == 32
    assert usage.llm_calls == 2
    assert usage.tool_calls == 3
    assert usage.web_calls == 3


def test_web_usage_pipeline_does_not_double_count_cached_tokens() -> None:
    usage = Usage()
    base = usage.snapshot()
    usage.add(
        SimpleNamespace(
            prompt_tokens=100,
            completion_tokens=5,
            reasoning_tokens=0,
            cached_tokens=80,
        )
    )
    usage.web_calls += 2
    web_usage = snapshot_to_quota_usage(usage.delta(base))

    turn_usage = extract_turn_usage([], 1, web_usage)
    assert turn_usage.prompt_tokens == 20
    assert turn_usage.cached_tokens == 80
    assert turn_usage.cache_miss_tokens == 20
    assert turn_usage.llm_calls == 1
    assert turn_usage.web_calls == 2
    assert turn_usage.consumed is True


def test_fallback_executor_failure_outcome_keeps_usage() -> None:
    failure = LlmFailure(message="boom", code="SERVER")
    first_chunks = [
        UsageChunk(
            TokenUsage(
                input_tokens=30,
                output_tokens=2,
                cache_read_tokens=4,
            )
        ),
        FinishChunk(FinishError(failure)),
    ]
    second_chunks = [
        BlockStart(index=0, block_type="text"),
        TextDelta(index=0, text="fallback ok"),
        UsageChunk(TokenUsage(input_tokens=1, output_tokens=1)),
        FinishChunk(Stop()),
    ]

    def factory(route: Route):
        chunks = first_chunks if route.model == "m1" else second_chunks
        return lambda _state: AttemptRun(
            provider=route.provider,
            model=route.model,
            stream=iter(chunks),
        )

    plan = RoutePlan(
        routes=(Route("p1", "m1"), Route("p2", "m2"))
    )
    policy = RetryPolicy(
        mode="normal",
        max_retries=0,
        retryable_codes=frozenset({"SERVER"}),
        initial_delay_ms=1,
        max_delay_ms=1,
        jitter_ratio=0.0,
    )
    frames = list(
        FallbackExecutor().stream(
            plan,
            factory,
            policy,
            lambda _route, _policy: RetryState(),
            CancelToken(),
        )
    )
    starts = [frame for frame in frames if isinstance(frame, AttemptStart)]
    ends = [frame for frame in frames if isinstance(frame, AttemptEnd)]
    schedules = [
        frame for frame in frames if isinstance(frame, FallbackSchedule)
    ]

    assert len(starts) == 2
    assert len(ends) == 2
    assert schedules[0].from_model == "m1"
    assert schedules[0].to_model == "m2"
    failed, succeeded = ends[0].outcome, ends[1].outcome
    assert isinstance(failed, FailureOutcome)
    assert failed.usage == TokenUsage(
        input_tokens=30, output_tokens=2, cache_read_tokens=4
    )
    assert isinstance(succeeded, SuccessOutcome)
    assert succeeded.usage == TokenUsage(input_tokens=1, output_tokens=1)

    events = [
        _event(
            "assistant/attempt",
            1,
            turn=1,
            step=1,
            attemptId=starts[0].attempt_id,
            provider=starts[0].provider,
            model=starts[0].model,
            usage=failed.usage.to_record(),
        ),
        _event(
            "assistant/message",
            2,
            turn=1,
            step=1,
            attemptId=starts[1].attempt_id,
            message=succeeded.message.to_record(),
            usage=succeeded.usage.to_record(),
        ),
        _event("turn/end", 3, turn=1, reason={"kind": "completed"}),
    ]
    usage = extract_turn_usage(events, 1)
    assert usage.prompt_tokens == 31
    assert usage.completion_tokens == 3
    assert usage.cached_tokens == 4
    assert usage.llm_calls == 2
    assert resolve_model_info(events, 1, "p1", "m1") == ("p2", "m2")


def test_quota_turn_reports_failed_attempt_usage_as_error() -> None:
    quota = FakeQuotaClient()
    turn = QuotaTurn(
        quota,
        user_id=1,
        session_id="s-1",
        turn_number=1,
        client_message_id="msg-fail",
        reservation=_reservation(),
    )
    events = [
        _event(
            "assistant/attempt",
            1,
            turn=1,
            step=1,
            attemptId="a1",
            usage={
                "inputTokens": 30,
                "outputTokens": 2,
                "cacheReadTokens": 4,
            },
        ),
        _event("turn/end", 2, turn=1, reason={"kind": "error"}),
    ]

    first = turn.finish(events)
    second = turn.finish(events)

    assert first is second
    assert first.action == "usage"
    assert first.outcome == "ERROR"
    payloads = quota.named("usage")
    assert len(payloads) == 1
    payload = payloads[0]
    assert payload["outcome"] == "ERROR"
    assert payload["usage"]["prompt_tokens"] == 30
    assert payload["usage"]["completion_tokens"] == 2
    assert payload["usage"]["cached_tokens"] == 4
    assert payload["usage"]["cache_miss_tokens"] == 30
    assert payload["usage"]["llm_calls"] == 1
    assert quota.named("finalize") == []


def test_quota_turn_seq_scope_aggregates_two_turns_from_one_submit() -> None:
    quota = FakeQuotaClient()
    turn = QuotaTurn(
        quota,
        user_id=1,
        session_id="s-1",
        turn_number=2,
        client_message_id="msg-multi",
        reservation=_reservation(),
        start_seq=2,
    )
    events = [
        _event(
            "assistant/message",
            1,
            turn=1,
            usage={"inputTokens": 100, "outputTokens": 10},
        ),
        _event("turn/start", 2, turn=2),
        _event(
            "assistant/message",
            3,
            turn=2,
            usage={"inputTokens": 10, "outputTokens": 2},
        ),
        _event("turn/end", 4, turn=2, reason={"kind": "completed"}),
        _event("turn/start", 5, turn=3),
        _event(
            "assistant/message",
            6,
            turn=3,
            usage={"inputTokens": 5, "outputTokens": 1},
        ),
        _event("turn/end", 7, turn=3, reason={"kind": "completed"}),
        _event("turn/start", 8, turn=4),
        _event(
            "assistant/message",
            9,
            turn=4,
            usage={"inputTokens": 999, "outputTokens": 99},
        ),
        _event("turn/end", 10, turn=4, reason={"kind": "completed"}),
    ]

    result = turn.finish(events, end_seq=8)
    assert result.action == "usage"
    assert result.outcome == "SUCCESS"
    payload = quota.named("usage")[0]
    assert payload["usage"]["prompt_tokens"] == 15
    assert payload["usage"]["completion_tokens"] == 3
    assert payload["usage"]["cache_miss_tokens"] == 15
    assert payload["usage"]["llm_calls"] == 2
    assert quota.named("finalize") == []

    assert turn.finish(events) is result
    assert len(quota.named("usage")) == 1


def test_quota_turn_finish_end_seq_bounds_the_scope() -> None:
    quota = FakeQuotaClient()
    turn = QuotaTurn(
        quota,
        user_id=1,
        session_id="s-1",
        turn_number=2,
        client_message_id="msg-bounded",
        reservation=_reservation(),
        start_seq=2,
    )
    events = [
        _event("turn/start", 2, turn=2),
        _event(
            "assistant/message",
            3,
            turn=2,
            usage={"inputTokens": 10, "outputTokens": 2},
        ),
        _event("turn/end", 4, turn=2, reason={"kind": "completed"}),
        _event("turn/start", 5, turn=3),
        _event(
            "assistant/message",
            6,
            turn=3,
            usage={"inputTokens": 5, "outputTokens": 1},
        ),
        _event("turn/end", 7, turn=3, reason={"kind": "completed"}),
    ]
    result = turn.finish(events, end_seq=5)
    assert result.action == "usage"
    payload = quota.named("usage")[0]
    assert payload["usage"]["prompt_tokens"] == 10
    assert payload["usage"]["completion_tokens"] == 2
    assert payload["usage"]["llm_calls"] == 1


def test_quota_turn_multi_turn_outcome_uses_last_turn() -> None:
    quota = FakeQuotaClient()
    turn = QuotaTurn(
        quota,
        user_id=1,
        session_id="s-1",
        turn_number=2,
        client_message_id="msg-last-error",
        reservation=_reservation(),
        start_seq=2,
    )
    events = [
        _event("turn/start", 2, turn=2),
        _event(
            "assistant/message",
            3,
            turn=2,
            usage={"inputTokens": 10, "outputTokens": 2},
        ),
        _event("turn/end", 4, turn=2, reason={"kind": "completed"}),
        _event("turn/start", 5, turn=3),
        _event(
            "assistant/attempt",
            6,
            turn=3,
            attemptId="a1",
            usage={"inputTokens": 5, "outputTokens": 1},
        ),
        _event("turn/end", 7, turn=3, reason={"kind": "error"}),
    ]
    result = turn.finish(events)
    assert result.action == "usage"
    assert result.outcome == "ERROR"
    payload = quota.named("usage")[0]
    assert payload["outcome"] == "ERROR"
    assert payload["usage"]["prompt_tokens"] == 15
    assert payload["usage"]["completion_tokens"] == 3
    assert payload["usage"]["llm_calls"] == 2
    assert quota.named("finalize") == []


def test_classify_turn_scope_uses_last_turn_and_detects_open_turn() -> None:
    completed = [
        _event("turn/start", 2, turn=2),
        _event("turn/end", 3, turn=2, reason={"kind": "completed"}),
        _event("turn/start", 4, turn=3),
        _event("turn/end", 5, turn=3, reason={"kind": "error"}),
    ]
    scoped = classify_turn(completed, 2, start_seq=2, end_seq=6)
    assert scoped.outcome == "ERROR"
    assert scoped.zero_reason == "error_without_usage"
    assert classify_turn(completed, 2).outcome == "SUCCESS"

    open_turn = [
        _event("turn/start", 2, turn=2),
        _event("turn/end", 3, turn=2, reason={"kind": "completed"}),
        _event("turn/start", 4, turn=3),
    ]
    fallback = classify_turn(
        open_turn,
        2,
        start_seq=2,
        end_seq=9,
        fallback_outcome="CANCELLED",
        fallback_reason="runtime_closed_without_usage",
    )
    assert fallback == TurnOutcome(
        "CANCELLED", "runtime_closed_without_usage"
    )


def test_quota_turn_turn_range_fallback_without_event_seqs() -> None:
    quota = FakeQuotaClient()
    turn = QuotaTurn(
        quota,
        user_id=1,
        session_id="s-1",
        turn_number=2,
        client_message_id="msg-range",
        reservation=_reservation(),
        start_seq=2,
    )
    events = [
        _event(
            "assistant/message",
            turn=1,
            usage={"inputTokens": 100, "outputTokens": 10},
        ),
        _event(
            "assistant/message",
            turn=2,
            usage={"inputTokens": 10, "outputTokens": 2},
        ),
        _event(
            "assistant/message",
            turn=3,
            usage={"inputTokens": 5, "outputTokens": 1},
        ),
    ]
    result = turn.finish(events)
    assert result.action == "usage"
    payload = quota.named("usage")[0]
    assert payload["usage"]["prompt_tokens"] == 15
    assert payload["usage"]["completion_tokens"] == 3
    assert payload["usage"]["llm_calls"] == 2


def test_quota_turn_finish_is_idempotent_under_concurrency() -> None:
    quota = FakeQuotaClient()
    turn = QuotaTurn(
        quota,
        user_id=1,
        session_id="s-1",
        turn_number=1,
        client_message_id="msg-concurrent",
        reservation=_reservation(),
    )
    events = [
        _event("turn/start", 1, turn=1),
        _event("turn/end", 2, turn=1, reason={"kind": "completed"}),
    ]
    barrier = threading.Barrier(2)
    results: list[object] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            barrier.wait(timeout=3.0)
            results.append(turn.finish(events))
        except BaseException as error:
            errors.append(error)

    threads = [
        threading.Thread(target=worker, daemon=True) for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3.0)

    assert errors == []
    assert len(results) == 2
    assert results[0] is results[1]
    assert results[0].action == "usage"
    assert len(quota.named("usage")) == 1
    assert quota.named("finalize") == []


def test_resolve_model_info_falls_back_to_attempt() -> None:
    events = [
        _event(
            "assistant/attempt",
            1,
            turn=1,
            step=1,
            provider="deepseek-chat",
            model="deepseek-flash",
        )
    ]
    assert resolve_model_info(events, 1, "mimo", "mimo-v2") == (
        "deepseek",
        "deepseek-flash",
    )
    events.append(
        _event(
            "assistant/message",
            2,
            turn=1,
            step=1,
            message={
                "source": {"provider": "mimo", "model": "mimo-v2.6-flash"}
            },
        )
    )
    assert resolve_model_info(events, 1, "deepseek", "deepseek-flash") == (
        "mimo",
        "mimo-v2.6-flash",
    )
    assert resolve_model_info(
        [_event("assistant/attempt", 1, turn=2, provider="p-chat", model="m")],
        1,
        "base",
        "base-model",
    ) == ("base", "base-model")


def test_resolve_model_info_respects_scope() -> None:
    events = [
        _event(
            "assistant/message",
            1,
            turn=2,
            message={"source": {"provider": "p2-chat", "model": "m2"}},
        ),
        _event(
            "assistant/message",
            2,
            turn=3,
            message={"source": {"provider": "p3", "model": "m3"}},
        ),
    ]
    assert resolve_model_info(
        events, 2, "base", "base-model", start_seq=1, end_seq=2
    ) == ("p2", "m2")
    assert resolve_model_info(
        events, 2, "base", "base-model", turn_end=2
    ) == ("p2", "m2")
