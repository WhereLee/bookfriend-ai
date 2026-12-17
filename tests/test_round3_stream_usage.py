from __future__ import annotations

import json
import threading

import pytest

from bookfriend.harness.agent import AgentOptions
from bookfriend.harness.agent.types import AgentCancelCause
from bookfriend.harness.compaction import LlmSummarizer, SummaryInput
from bookfriend.harness.compaction.types import CompactionError
from bookfriend.harness.llm import (
    FinishChunk,
    LlmError,
    LlmRuntime,
    ReasoningDelta,
    RetryPolicy,
    Route,
    RoutePlan,
    Stop,
    TextDelta,
)
from bookfriend.harness.llm.adapters import OpenAIChatAdapter, OpenAIResponsesAdapter
from bookfriend.harness.llm.cancel import CancelToken
from bookfriend.harness.llm.config import LlmProviderConfig
from bookfriend.harness.llm.transport import HttpRequest
from bookfriend.quota import extract_turn_usage

from v1_04_helpers import (
    ScriptedAdapter,
    error_script,
    make_loop,
    make_session,
    text_script,
    user_text,
)


class _FakeResponse:
    def __init__(self, body: bytes, status: int = 200):
        self.status = status
        self.headers = {"content-type": "text/event-stream"}
        self._body = body
        self.closed = False

    def iter_bytes(self):
        yield self._body

    def close(self) -> None:
        self.closed = True


class _FakeTransport:
    def __init__(self, body: bytes, status: int = 200):
        self.body = body
        self.status = status

    def open(self, request: HttpRequest, cancel: CancelToken):
        return _FakeResponse(self.body, self.status)


def _config(provider: str = "p") -> LlmProviderConfig:
    return LlmProviderConfig(
        provider=provider,
        display_name="Provider",
        base_url="https://example.test/v1",
        api_key="key",
    )


def _sse(*events: dict) -> bytes:
    return b"".join(
        b"data: " + json.dumps(event, ensure_ascii=False).encode() + b"\n\n"
        for event in events
    ) + b"data: [DONE]\n\n"


def _options(provider: str = "p"):
    from bookfriend.harness.llm import GenerateOptions, TextBlock, UserMessage

    return GenerateOptions(
        provider=provider,
        model="m",
        messages=(UserMessage((TextBlock("hi"),)),),
    )


@pytest.mark.parametrize("finish", ["stop", "length"])
def test_chat_reasoning_only_is_empty_response(finish: str) -> None:
    body = _sse(
        {"choices": [{"delta": {"reasoning_content": "only think"}}]},
        {"choices": [{"delta": {}, "finish_reason": finish}]},
    )
    adapter = OpenAIChatAdapter(_config(), _FakeTransport(body))
    with pytest.raises(LlmError) as info:
        list(adapter.stream(_options()))
    assert info.value.failure.code == "EMPTY_RESPONSE"


def test_chat_reasoning_with_text_still_succeeds() -> None:
    body = _sse(
        {"choices": [{"delta": {"reasoning_content": "think"}}]},
        {"choices": [{"delta": {"content": "answer"}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
    )
    adapter = OpenAIChatAdapter(_config(), _FakeTransport(body))
    chunks = list(adapter.stream(_options()))
    assert any(isinstance(chunk, ReasoningDelta) for chunk in chunks)
    assert any(isinstance(chunk, TextDelta) and chunk.text == "answer" for chunk in chunks)


def test_responses_reasoning_only_is_empty_response() -> None:
    body = _sse(
        {
            "type": "response.output_item.added",
            "output_index": 0,
            "item": {"type": "reasoning", "id": "r1", "summary": []},
        },
        {
            "type": "response.reasoning_summary_text.delta",
            "output_index": 0,
            "item_id": "r1",
            "delta": "think",
        },
        {
            "type": "response.output_item.done",
            "output_index": 0,
            "item": {"type": "reasoning", "id": "r1", "summary": [{"text": "think"}]},
        },
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "usage": {"input_tokens": 2, "output_tokens": 1},
            },
        },
    )
    adapter = OpenAIResponsesAdapter(_config("r"), _FakeTransport(body))
    with pytest.raises(LlmError) as info:
        list(adapter.stream(_options("r")))
    assert info.value.failure.code == "EMPTY_RESPONSE"


def test_zero_content_stream_closed_retries_then_falls_back() -> None:
    policy = RetryPolicy(
        max_retries=1,
        initial_delay_ms=1,
        max_delay_ms=1,
        jitter_ratio=0.0,
    )
    primary = ScriptedAdapter(
        [error_script("STREAM_CLOSED"), error_script("STREAM_CLOSED")],
        policy=policy,
    )
    fallback = ScriptedAdapter([text_script("fallback ok")], policy=policy)
    runtime = LlmRuntime()
    runtime.register_adapter(["p1"], primary)
    runtime.register_adapter(["p2"], fallback)
    from bookfriend.harness.agent import AgentLoop
    from bookfriend.harness.tools import ToolRegistry

    loop = AgentLoop(
        llm=runtime,
        tool_registry=ToolRegistry(),
    )
    plan = RoutePlan(
        routes=(
            Route("p1", "m1", retry_policy=policy),
            Route("p2", "m2", retry_policy=policy),
        )
    )
    session = make_session("stream-closed")
    agent = loop.create(session, AgentOptions("p1", "m1", route_plan=plan)).agent
    agent.followup(user_text("hi"))
    agent.when_idle()
    assert len(primary.calls) == 2
    assert len(fallback.calls) == 1
    endings = [event for event in session.events if event.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "completed"


def test_partial_output_then_eof_does_not_retry_or_fallback() -> None:
    policy = RetryPolicy(
        max_retries=3,
        initial_delay_ms=1,
        max_delay_ms=1,
        jitter_ratio=0.0,
    )

    def partial_then_eof(_options):
        yield TextDelta(0, "partial")
        raise LlmError.create("stream ended", "STREAM_CLOSED")
        yield

    primary = ScriptedAdapter([partial_then_eof], policy=policy)
    fallback = ScriptedAdapter([text_script("unused")], policy=policy)
    runtime = LlmRuntime()
    runtime.register_adapter(["p1"], primary)
    runtime.register_adapter(["p2"], fallback)
    from bookfriend.harness.agent import AgentLoop
    from bookfriend.harness.tools import ToolRegistry

    loop = AgentLoop(llm=runtime, tool_registry=ToolRegistry())
    plan = RoutePlan(
        routes=(
            Route("p1", "m1", retry_policy=policy),
            Route("p2", "m2", retry_policy=policy),
        )
    )
    session = make_session("partial-eof")
    agent = loop.create(session, AgentOptions("p1", "m1", route_plan=plan)).agent
    agent.followup(user_text("hi"))
    agent.when_idle()
    assert len(primary.calls) == 1
    assert len(fallback.calls) == 0
    endings = [event for event in session.events if event.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "error"
    assert endings[-1].data["reason"]["error"]["code"] == "STREAM_CLOSED"


def test_reasoning_only_output_is_visible_and_prevents_retry() -> None:
    policy = RetryPolicy(
        max_retries=3,
        initial_delay_ms=1,
        max_delay_ms=1,
        jitter_ratio=0.0,
    )

    def reasoning_only(_options):
        yield ReasoningDelta(0, "only reasoning")
        raise LlmError.create("no visible answer", "EMPTY_RESPONSE")
        yield

    primary = ScriptedAdapter([reasoning_only], policy=policy)
    fallback = ScriptedAdapter([text_script("unused")], policy=policy)
    runtime = LlmRuntime()
    runtime.register_adapter(["p1"], primary)
    runtime.register_adapter(["p2"], fallback)
    from bookfriend.harness.agent import AgentLoop
    from bookfriend.harness.tools import ToolRegistry

    loop = AgentLoop(llm=runtime, tool_registry=ToolRegistry())
    plan = RoutePlan(
        routes=(
            Route("p1", "m1", retry_policy=policy),
            Route("p2", "m2", retry_policy=policy),
        )
    )
    session = make_session("reasoning-only")
    agent = loop.create(session, AgentOptions("p1", "m1", route_plan=plan)).agent
    agent.followup(user_text("hi"))
    agent.when_idle()
    assert len(primary.calls) == 1
    assert len(fallback.calls) == 0
    endings = [event for event in session.events if event.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "error"
    assert endings[-1].data["reason"]["error"]["code"] == "EMPTY_RESPONSE"


def test_missing_usage_is_estimated_and_marked() -> None:
    def no_usage(_options):
        from bookfriend.harness.llm import BlockStart

        yield BlockStart(index=0, block_type="text")
        yield TextDelta(0, "estimated answer")
        yield FinishChunk(Stop())

    adapter = ScriptedAdapter([no_usage])
    session = make_session("estimated-success")
    agent = make_loop(adapter).create(
        session, AgentOptions("p", "m")
    ).agent
    agent.followup(user_text("hello"))
    agent.when_idle()
    messages = [
        event for event in session.events if event.type == "assistant/message"
    ]
    assert len(messages) == 1
    usage = messages[0].data["usage"]
    assert messages[0].data["usageEstimated"] is True
    assert usage["inputTokens"] >= 1
    assert usage["outputTokens"] >= 1
    assert usage["totalTokens"] == usage["inputTokens"] + usage["outputTokens"]
    assert extract_turn_usage(session.events, 1).consumed is True
    endings = [event for event in session.events if event.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "completed"


def test_real_usage_is_not_replaced_or_marked() -> None:
    adapter = ScriptedAdapter([text_script("real")])
    session = make_session("real-usage")
    agent = make_loop(adapter).create(
        session, AgentOptions("p", "m")
    ).agent
    agent.followup(user_text("hello"))
    agent.when_idle()
    message = next(
        event for event in session.events if event.type == "assistant/message"
    )
    assert message.data["usage"] == {"inputTokens": 1, "outputTokens": 1}
    assert "usageEstimated" not in message.data


def test_cancelled_partial_output_estimates_usage() -> None:
    started = threading.Event()

    def partial(_options):
        yield TextDelta(0, "partial answer")
        started.set()
        _options.cancel.wait(2.0)

    adapter = ScriptedAdapter([partial])
    session = make_session("cancel-estimate")
    agent = make_loop(adapter).create(
        session, AgentOptions("p", "m")
    ).agent
    agent.followup(user_text("hello"))
    assert started.wait(2.0)
    agent.cancel(AgentCancelCause("user"))
    agent.when_idle()
    message = next(
        event for event in session.events if event.type == "assistant/message"
    )
    assert message.data["interrupted"] is True
    assert message.data["usageEstimated"] is True
    assert message.data["usage"]["inputTokens"] >= 1
    assert message.data["usage"]["outputTokens"] >= 1


def test_cancelled_before_output_records_audit_estimate_without_billing() -> None:
    started = threading.Event()

    def blocked(_options):
        started.set()
        _options.cancel.wait(2.0)
        return
        yield

    adapter = ScriptedAdapter([blocked])
    session = make_session("cancel-audit")
    agent = make_loop(adapter).create(
        session, AgentOptions("p", "m")
    ).agent
    agent.followup(user_text("hello"))
    assert started.wait(2.0)
    agent.cancel(AgentCancelCause("user"))
    agent.when_idle()
    attempts = [
        event for event in session.events if event.type == "assistant/attempt"
    ]
    assert len(attempts) == 1
    assert "usage" not in attempts[0].data
    estimate = attempts[0].data["usageEstimate"]
    assert estimate["inputTokens"] >= 1
    assert estimate["outputTokens"] == 0
    assert estimate["source"] == "cancelled_before_output"
    assert extract_turn_usage(session.events, 1).consumed is False


def test_summarizer_falls_back_to_second_route() -> None:
    policy = RetryPolicy(
        max_retries=0,
        initial_delay_ms=1,
        max_delay_ms=1,
        jitter_ratio=0.0,
    )
    runtime = LlmRuntime()
    runtime.register_adapter(
        ["p1"], ScriptedAdapter([error_script("SERVER")], policy=policy)
    )
    runtime.register_adapter(
        ["p2"], ScriptedAdapter([text_script("summary from fallback")], policy=policy)
    )
    plan = RoutePlan(
        routes=(
            Route("p1", "m1", retry_policy=policy),
            Route("p2", "m2", retry_policy=policy),
        )
    )
    summarizer = LlmSummarizer(
        runtime,
        provider="p1",
        model="m1",
        route_plan=plan,
    )
    output = summarizer(
        SummaryInput(
            messages=({"role": "user", "content": [{"type": "text", "text": "hi"}]},),
            provider="p1",
            model="m1",
        )
    )
    assert output.provider == "p2"
    assert output.blocks[0]["text"] == "summary from fallback"


def test_summarizer_cancellation_aborts_quickly() -> None:
    started = threading.Event()

    def blocked(_options):
        started.set()
        _options.cancel.wait(2.0)
        return
        yield

    runtime = LlmRuntime()
    runtime.register_adapter(["p1"], ScriptedAdapter([blocked]))
    summarizer = LlmSummarizer(runtime, provider="p1", model="m1")
    signal = CancelToken()
    result: list[BaseException] = []

    def run() -> None:
        try:
            summarizer(
                SummaryInput(
                    messages=(
                        {
                            "role": "user",
                            "content": [{"type": "text", "text": "hi"}],
                        },
                    ),
                    provider="p1",
                    model="m1",
                ),
                signal=signal,
            )
        except BaseException as error:
            result.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    assert started.wait(2.0)
    signal.cancel()
    thread.join(2.0)
    assert not thread.is_alive()
    assert result
    assert isinstance(result[0], CompactionError)
    assert result[0].code == "cancelled"


def test_summarizer_respects_deadline_for_timeouts() -> None:
    import time

    seen: list[float | None] = []

    def record_options(options):
        seen.append(options.request_timeout_s)
        yield from text_script("summary")

    runtime = LlmRuntime()
    runtime.register_adapter(["p1"], ScriptedAdapter([record_options]))
    summarizer = LlmSummarizer(runtime, provider="p1", model="m1")
    summarizer(
        SummaryInput(
            messages=(
                {
                    "role": "user",
                    "content": [{"type": "text", "text": "hi"}],
                },
            ),
            provider="p1",
            model="m1",
            deadline=time.monotonic() + 1.0,
        )
    )
    assert seen and seen[0] is not None and 0 < seen[0] <= 1.0
