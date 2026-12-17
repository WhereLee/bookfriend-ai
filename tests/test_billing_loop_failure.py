"""Integration tests for A3 billing through the agent loop."""

from __future__ import annotations

from types import SimpleNamespace

from quota_helpers import FakeQuotaClient, make_runtime
from v1_04_helpers import (
    ScriptedAdapter,
    make_loop,
    make_session,
    text_script,
    user_text,
)

from bookfriend.harness.agent import AgentOptions
from bookfriend.harness.llm import (
    BlockStart,
    Error,
    FinishChunk,
    LlmFailure,
    LlmRuntime,
    RetryPolicy,
    Route,
    RoutePlan,
    Stop,
    TextDelta,
    TokenUsage,
    UsageChunk,
)

def _usage_then_error(
    input_tokens: int = 30,
    output_tokens: int = 2,
    cache_read_tokens: int = 4,
):
    return [
        UsageChunk(
            TokenUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_tokens=cache_read_tokens,
            )
        ),
        FinishChunk(
            Error(LlmFailure(message="boom", code="SERVER"))
        ),
    ]


def _runtime_with_policy(
    tmp_path,
    scripts,
    quota,
    *,
    policy: RetryPolicy,
    route_plan: RoutePlan | None = None,
):
    harness, _record, _adapter = make_runtime(tmp_path, [], quota)
    adapter = ScriptedAdapter(scripts, policy=policy)
    harness.llm = LlmRuntime()
    harness.llm.register_adapter(["scripted"], adapter)
    if route_plan is not None:
        harness.route_plan = route_plan
    return harness, adapter


def _fast_retry(max_retries: int) -> RetryPolicy:
    return RetryPolicy(
        mode="normal",
        max_retries=max_retries,
        retryable_codes=frozenset({"SERVER"}),
        initial_delay_ms=1,
        max_delay_ms=2,
        jitter_ratio=0.0,
    )


def test_retry_failed_attempt_usage_is_billed_and_measured(tmp_path) -> None:
    quota = FakeQuotaClient()
    harness, adapter = _runtime_with_policy(
        tmp_path,
        [
            _usage_then_error(),
            text_script("答", usage=TokenUsage(input_tokens=1, output_tokens=1)),
        ],
        quota,
        policy=_fast_retry(1),
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(
            session_id, "问", client_message_id="msg-retry", user_id=7
        )
        runtime._agent.when_idle()

        events = list(runtime.session.events)
        attempts = [
            event for event in events if event.type == "assistant/attempt"
        ]
        assert len(attempts) == 1
        assert attempts[0].data["attemptId"]
        assert attempts[0].data["provider"] == "scripted"
        assert attempts[0].data["model"] == "scripted-model"
        assert attempts[0].data["usage"]["inputTokens"] == 30
        assert attempts[0].data["usage"]["outputTokens"] == 2
        assert attempts[0].data["usage"]["cacheReadTokens"] == 4
        messages = [
            event for event in events if event.type == "assistant/message"
        ]
        assert messages[-1].data["attemptId"]
        assert adapter.calls and len(adapter.calls) == 2

        usage = quota.named("usage")
        assert len(usage) == 1
        payload = usage[0]
        assert payload["outcome"] == "SUCCESS"
        assert payload["usage"]["prompt_tokens"] == 31
        assert payload["usage"]["completion_tokens"] == 3
        assert payload["usage"]["cached_tokens"] == 4
        assert payload["usage"]["cache_miss_tokens"] == 31
        assert payload["usage"]["llm_calls"] == 2

        recent = harness.metrics.snapshot()["recent"][-1]
        assert recent["prompt_tokens"] == 31
        assert recent["completion_tokens"] == 3
        assert recent["llm_calls"] == 2
        assert recent["status"] == "completed"
    finally:
        harness.close()


def test_all_attempts_failed_with_usage_reports_error_not_finalize(
    tmp_path,
) -> None:
    quota = FakeQuotaClient()
    harness, _adapter = _runtime_with_policy(
        tmp_path,
        [_usage_then_error(), _usage_then_error()],
        quota,
        policy=_fast_retry(1),
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(
            session_id, "问", client_message_id="msg-all-fail", user_id=7
        )
        runtime._agent.when_idle()

        events = list(runtime.session.events)
        attempts = [
            event for event in events if event.type == "assistant/attempt"
        ]
        assert len(attempts) == 2
        assert all(event.data.get("usage") for event in attempts)
        assert all(event.data.get("attemptId") for event in attempts)
        assert {event.data.get("model") for event in attempts} == {
            "scripted-model"
        }
        ends = [event for event in events if event.type == "turn/end"]
        assert ends[-1].data["reason"]["kind"] == "error"

        assert quota.named("finalize") == []
        usage = quota.named("usage")
        assert len(usage) == 1
        payload = usage[0]
        assert payload["outcome"] == "ERROR"
        assert payload["usage"]["prompt_tokens"] == 60
        assert payload["usage"]["completion_tokens"] == 4
        assert payload["usage"]["cached_tokens"] == 8
        assert payload["usage"]["cache_miss_tokens"] == 60
        assert payload["usage"]["llm_calls"] == 2

        recent = harness.metrics.snapshot()["recent"][-1]
        assert recent["prompt_tokens"] == 60
        assert recent["completion_tokens"] == 4
        assert recent["llm_calls"] == 2
        assert recent["status"] == "error"
    finally:
        harness.close()


def test_fallback_failed_attempt_usage_is_billed(tmp_path) -> None:
    quota = FakeQuotaClient()
    plan = RoutePlan(routes=(Route("scripted", "m1"), Route("scripted", "m2")))
    harness, _adapter = _runtime_with_policy(
        tmp_path,
        [
            _usage_then_error(),
            text_script("降级答", usage=TokenUsage(input_tokens=2, output_tokens=1)),
        ],
        quota,
        policy=_fast_retry(0),
        route_plan=plan,
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(
            session_id, "问", client_message_id="msg-fallback", user_id=7
        )
        runtime._agent.when_idle()

        events = list(runtime.session.events)
        attempts = [
            event for event in events if event.type == "assistant/attempt"
        ]
        assert len(attempts) == 1
        assert attempts[0].data["model"] == "m1"
        assert attempts[0].data["attemptId"]
        assert attempts[0].data["usage"]["inputTokens"] == 30
        messages = [
            event for event in events if event.type == "assistant/message"
        ]
        assert messages[-1].data["message"]["source"]["model"] == "m2"
        assert messages[-1].data["attemptId"]

        usage = quota.named("usage")
        assert len(usage) == 1
        payload = usage[0]
        assert payload["model"] == "m2"
        assert payload["usage"]["prompt_tokens"] == 32
        assert payload["usage"]["completion_tokens"] == 3
        assert payload["usage"]["cached_tokens"] == 4
        assert payload["usage"]["llm_calls"] == 2

        recent = harness.metrics.snapshot()["recent"][-1]
        assert recent["prompt_tokens"] == 32
        assert recent["completion_tokens"] == 3
        assert recent["llm_calls"] == 2
    finally:
        harness.close()


def test_failed_attempt_tokens_count_toward_turn_token_budget() -> None:
    adapter = ScriptedAdapter(
        [
            _usage_then_error(5, 5, 0),
            text_script("never"),
        ],
        policy=_fast_retry(1),
    )
    session = make_session("budget-failure")
    agent = make_loop(adapter).create(
        session, AgentOptions("p", "m", turn_token_budget=1)
    ).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    attempts = [
        event for event in session.events if event.type == "assistant/attempt"
    ]
    assert len(attempts) == 1
    assert attempts[0].data["usage"]["inputTokens"] == 5
    assert len(adapter.calls) == 1
    reason = session.events[-1].data["reason"]
    assert reason == {
        "kind": "aborted",
        "reason": {"kind": "hook", "reason": "turn-token-budget"},
    }


def test_web_usage_matches_quota_and_metrics_without_double_cached(
    tmp_path,
) -> None:
    quota = FakeQuotaClient()
    harness, _record, adapter = make_runtime(tmp_path, [], quota)
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)

        def script(options):
            runtime.usage.add(
                SimpleNamespace(
                    prompt_tokens=100,
                    completion_tokens=5,
                    reasoning_tokens=0,
                    cached_tokens=80,
                )
            )
            runtime.usage.web_calls += 1
            yield BlockStart(index=0, block_type="text")
            yield TextDelta(index=0, text="答")
            yield UsageChunk(
                TokenUsage(
                    input_tokens=12,
                    output_tokens=7,
                    cache_read_tokens=5,
                )
            )
            yield FinishChunk(Stop())

        adapter.scripts.append(script)
        harness.submit(
            session_id, "问", client_message_id="msg-web", user_id=7
        )
        runtime._agent.when_idle()

        usage = quota.named("usage")
        assert len(usage) == 1
        payload = usage[0]
        assert payload["usage"]["prompt_tokens"] == 32
        assert payload["usage"]["completion_tokens"] == 12
        assert payload["usage"]["cached_tokens"] == 85
        assert payload["usage"]["cache_miss_tokens"] == 32
        assert payload["usage"]["llm_calls"] == 2
        assert payload["usage"]["web_calls"] == 1

        recent = harness.metrics.snapshot()["recent"][-1]
        assert recent["prompt_tokens"] == 32
        assert recent["completion_tokens"] == 12
        assert recent["llm_calls"] == 2
    finally:
        harness.close()
