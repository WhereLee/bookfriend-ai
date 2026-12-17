from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from bookfriend.harness.agent import AgentLoop, AgentOptions, new_user_message
from bookfriend.harness.llm import (
    AttemptEnd,
    AttemptRun,
    AttemptStart,
    GenerateOptions,
    LlmAdapter,
    LlmError,
    LlmRuntime,
    MaxTokens,
    RetryExecutor,
    RetryPolicy,
    RetryState,
    Route,
    RoutePlan,
    Stop,
    TextBlock,
    ToolCalls,
    UserMessage,
    UsageChunk,
)
from bookfriend.harness.llm.adapters import (
    AnthropicMessagesAdapter,
    AnthropicMessagesConfig,
    OpenAIChatAdapter,
    OpenAIResponsesAdapter,
)
from bookfriend.harness.llm.adapters.finish import (
    CHAT_FINISH_POLICY,
    MESSAGES_FINISH_POLICY,
    RESPONSES_INCOMPLETE_FINISH_POLICY,
)
from bookfriend.harness.llm.cancel import CancelToken
from bookfriend.harness.llm import compat
from bookfriend.harness.llm.compat import llm_counters, make_client
from bookfriend.harness.llm.config import LlmProviderConfig
from bookfriend.harness.llm.errors import (
    CONTENT_REFUSED,
    DEFAULT_RETRYABLE_CODES,
    SERVER,
)
from bookfriend.harness.llm.fallback import DEFAULT_FALLBACK_CODES
from bookfriend.harness.llm.transport import HttpRequest, HttpResponse
from bookfriend.harness.session import Session, SessionHeader
from bookfriend.harness.tools import ToolRegistry


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200):
        self.status = status
        self.headers = {"content-type": "text/event-stream"}
        self._body = body
        self.closed = False

    def iter_bytes(self):
        yield self._body

    def close(self) -> None:
        self.closed = True


class SequenceTransport:
    def __init__(self, bodies: list[bytes]):
        self.bodies = list(bodies)
        self.requests: list[HttpRequest] = []

    def open(self, request: HttpRequest, cancel: CancelToken) -> HttpResponse:
        self.requests.append(request)
        body = self.bodies.pop(0) if len(self.bodies) > 1 else self.bodies[0]
        return FakeResponse(body)


def sse(*events: dict, done: bool = False) -> bytes:
    body = b"".join(
        b"data: " + json.dumps(event, ensure_ascii=False).encode() + b"\n\n"
        for event in events
    )
    return body + (b"data: [DONE]\n\n" if done else b"")


def chat_body(
    finish_reason: str = "stop",
    *,
    text: str = "ok",
    refusal: str = "",
) -> bytes:
    events: list[dict] = []
    if text:
        events.append({"choices": [{"delta": {"content": text}}]})
    if refusal:
        events.append({"choices": [{"delta": {"refusal": refusal}}]})
    events.append(
        {
            "choices": [{"delta": {}, "finish_reason": finish_reason}],
            "usage": {"prompt_tokens": 2, "completion_tokens": 1},
        }
    )
    return sse(*events, done=True)


def chat_refusal_delta_body() -> bytes:
    return sse(
        {"choices": [{"delta": {"refusal": "cannot help"}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        done=True,
    )


def messages_body(stop_reason: str = "end_turn", *, text: str = "ok") -> bytes:
    events: list[dict] = [
        {
            "type": "message_start",
            "message": {"usage": {"input_tokens": 2, "output_tokens": 0}},
        }
    ]
    if text:
        events.extend(
            [
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "text", "text": ""},
                },
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": text},
                },
                {"type": "content_block_stop", "index": 0},
            ]
        )
    events.extend(
        [
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop_reason},
                "usage": {"input_tokens": 2, "output_tokens": 1},
            },
            {"type": "message_stop"},
        ]
    )
    return sse(*events)


def responses_success_body(text: str = "ok") -> bytes:
    return sse(
        {
            "type": "response.output_item.added",
            "output_index": 0,
            "item": {"type": "message", "id": "m1", "content": []},
        },
        {"type": "response.output_text.delta", "output_index": 0, "delta": text},
        {
            "type": "response.output_item.done",
            "output_index": 0,
            "item": {
                "type": "message",
                "id": "m1",
                "content": [{"type": "output_text", "text": text}],
            },
        },
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "usage": {"input_tokens": 2, "output_tokens": 1},
            },
        },
    )


def responses_failed_body() -> bytes:
    return sse(
        {
            "type": "response.failed",
            "response": {
                "status": "failed",
                "error": {"type": "server_error", "message": "upstream failed"},
            },
        }
    )


def responses_content_filter_body() -> bytes:
    return sse(
        {
            "type": "response.incomplete",
            "response": {
                "status": "incomplete",
                "incomplete_details": {"reason": "content_filter"},
                "usage": {"input_tokens": 2, "output_tokens": 0},
            },
        }
    )


def responses_completed_with_error_body(status: str) -> bytes:
    return sse(
        {
            "type": "response.output_item.added",
            "output_index": 0,
            "item": {"type": "message", "id": "m1", "content": []},
        },
        {"type": "response.output_text.delta", "output_index": 0, "delta": "partial"},
        {
            "type": "response.output_item.done",
            "output_index": 0,
            "item": {
                "type": "message",
                "id": "m1",
                "content": [{"type": "output_text", "text": "partial"}],
            },
        },
        {
            "type": "response.completed",
            "response": {
                "status": status,
                "error": {"type": "server_error", "message": "upstream failed"},
                "usage": {"input_tokens": 2, "output_tokens": 1},
            },
        },
    )


def responses_interrupted_with_error_body() -> bytes:
    return sse(
        {
            "type": "response.output_item.added",
            "output_index": 0,
            "item": {"type": "message", "id": "m1", "content": []},
        },
        {"type": "response.output_text.delta", "output_index": 0, "delta": "partial"},
        {
            "type": "response.completed",
            "response": {
                "status": "failed",
                "error": {"type": "server_error", "message": "upstream failed"},
                "usage": {"input_tokens": 2, "output_tokens": 1},
            },
        },
    )


def responses_refusal_body() -> bytes:
    return sse(
        {
            "type": "response.output_item.added",
            "output_index": 0,
            "item": {"type": "message", "id": "m1", "content": []},
        },
        {
            "type": "response.refusal.delta",
            "output_index": 0,
            "item_id": "m1",
            "delta": "cannot help",
        },
        {
            "type": "response.output_item.done",
            "output_index": 0,
            "item": {
                "type": "message",
                "id": "m1",
                "content": [{"type": "refusal", "refusal": "cannot help"}],
            },
        },
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "usage": {"input_tokens": 2, "output_tokens": 1},
            },
        },
    )


def provider_config(
    provider: str,
    *,
    retry_policy: RetryPolicy | None = None,
) -> LlmProviderConfig:
    return LlmProviderConfig(
        provider=provider,
        display_name=provider,
        base_url="https://example.test/v1",
        api_key="key",
        max_output_tokens=128,
        retry_policy=retry_policy,
    )


def messages_config(
    provider: str,
    *,
    retry_policy: RetryPolicy | None = None,
) -> AnthropicMessagesConfig:
    return AnthropicMessagesConfig(
        provider=provider,
        display_name=provider,
        messages_base_url="https://example.test/anthropic",
        api_key="key",
        max_output_tokens=128,
        retry_policy=retry_policy,
    )


def options(provider: str, model: str = "m") -> GenerateOptions:
    return GenerateOptions(
        provider=provider,
        model=model,
        messages=(UserMessage((TextBlock("hi"),)),),
    )


def protocol_adapter(
    kind: str,
    bodies: list[bytes],
    policy: RetryPolicy | None = None,
) -> tuple[LlmAdapter, GenerateOptions]:
    provider = kind
    transport = SequenceTransport(bodies)
    if kind == "chat":
        adapter: LlmAdapter = OpenAIChatAdapter(
            provider_config(provider, retry_policy=policy), transport
        )
    elif kind == "messages":
        adapter = AnthropicMessagesAdapter(
            messages_config(provider, retry_policy=policy), transport
        )
    elif kind == "responses":
        adapter = OpenAIResponsesAdapter(
            provider_config(provider, retry_policy=policy), transport
        )
    else:
        raise AssertionError(f"unknown protocol kind {kind!r}")
    return adapter, options(provider)


def no_retry() -> RetryPolicy:
    return RetryPolicy(
        max_retries=0,
        initial_delay_ms=1,
        max_delay_ms=1,
        jitter_ratio=0.0,
    )


def one_retry() -> RetryPolicy:
    return RetryPolicy(
        max_retries=1,
        initial_delay_ms=1,
        max_delay_ms=1,
        jitter_ratio=0.0,
    )


def run_turn(
    *registrations: tuple[str, LlmAdapter],
    options: AgentOptions,
) -> Session:
    runtime = LlmRuntime()
    for provider, adapter in registrations:
        runtime.register_adapter([provider], adapter)
    loop = AgentLoop(llm=runtime, tool_registry=ToolRegistry())
    session = Session(SessionHeader(id="s1", created_at=0))
    agent = loop.create(session, options).agent
    agent.followup(new_user_message("hi"))
    agent.when_idle()
    return session


def events_of(session: Session, kind: str) -> list:
    return [event for event in session.events if event.type == kind]


def test_finish_policies_keep_success_and_refusal_semantics() -> None:
    assert CHAT_FINISH_POLICY.resolve("stop") == Stop()
    assert CHAT_FINISH_POLICY.resolve("tool_calls") == ToolCalls()
    assert CHAT_FINISH_POLICY.resolve("length") == MaxTokens()
    assert MESSAGES_FINISH_POLICY.resolve("end_turn") == Stop()
    assert MESSAGES_FINISH_POLICY.resolve("stop_sequence") == Stop()
    assert MESSAGES_FINISH_POLICY.resolve("repetition_truncation") == Stop()
    assert MESSAGES_FINISH_POLICY.resolve("tool_use") == ToolCalls()
    assert MESSAGES_FINISH_POLICY.resolve("max_tokens") == MaxTokens()
    assert (
        RESPONSES_INCOMPLETE_FINISH_POLICY.resolve("max_output_tokens") == MaxTokens()
    )
    for policy, raw in (
        (CHAT_FINISH_POLICY, "content_filter"),
        (CHAT_FINISH_POLICY, "refusal"),
        (MESSAGES_FINISH_POLICY, "refusal"),
    ):
        with pytest.raises(LlmError) as info:
            policy.resolve(raw)
        assert info.value.failure.code == CONTENT_REFUSED


@pytest.mark.parametrize(
    "reason",
    [
        "error",
        "failed",
        "abort",
        "aborted",
        "repetition",
        "insufficient_system_resource",
    ],
)
def test_chat_provider_error_finishes_are_retryable_failures(reason: str) -> None:
    adapter = OpenAIChatAdapter(
        provider_config("chat"),
        SequenceTransport([chat_body(reason, text="")]),
    )
    with pytest.raises(LlmError) as info:
        list(adapter.stream(options("chat")))
    assert info.value.failure.code == SERVER
    assert SERVER in DEFAULT_RETRYABLE_CODES
    assert SERVER in DEFAULT_FALLBACK_CODES


@pytest.mark.parametrize(
    "reason",
    [
        "error",
        "failed",
        "abort",
        "aborted",
        "repetition",
        "insufficient_system_resource",
    ],
)
def test_messages_provider_error_stop_reasons_are_retryable_failures(
    reason: str,
) -> None:
    adapter = AnthropicMessagesAdapter(
        messages_config("messages"),
        SequenceTransport([messages_body(reason, text="")]),
    )
    with pytest.raises(LlmError) as info:
        list(adapter.stream(options("messages")))
    assert info.value.failure.code == SERVER
    assert SERVER in DEFAULT_RETRYABLE_CODES
    assert SERVER in DEFAULT_FALLBACK_CODES


@pytest.mark.parametrize("reason", ["content_filter", "refusal"])
def test_chat_refusal_finishes_are_terminal_content_refused(reason: str) -> None:
    adapter = OpenAIChatAdapter(
        provider_config("chat"),
        SequenceTransport([chat_body(reason, text="")]),
    )
    with pytest.raises(LlmError) as info:
        list(adapter.stream(options("chat")))
    assert info.value.failure.code == CONTENT_REFUSED
    assert CONTENT_REFUSED not in DEFAULT_RETRYABLE_CODES
    assert CONTENT_REFUSED not in DEFAULT_FALLBACK_CODES


@pytest.mark.parametrize("reason", ["content_filter", "refusal"])
def test_messages_refusal_stop_reasons_are_terminal_content_refused(
    reason: str,
) -> None:
    adapter = AnthropicMessagesAdapter(
        messages_config("messages"),
        SequenceTransport([messages_body(reason, text="partial")]),
    )
    with pytest.raises(LlmError) as info:
        list(adapter.stream(options("messages")))
    assert info.value.failure.code == CONTENT_REFUSED


def test_chat_refusal_delta_with_stop_is_content_refused() -> None:
    adapter = OpenAIChatAdapter(
        provider_config("chat"),
        SequenceTransport([chat_refusal_delta_body()]),
    )
    with pytest.raises(LlmError) as info:
        list(adapter.stream(options("chat")))
    assert info.value.failure.code == CONTENT_REFUSED


def test_responses_refusal_content_is_content_refused() -> None:
    adapter = OpenAIResponsesAdapter(
        provider_config("responses"),
        SequenceTransport([responses_refusal_body()]),
    )
    with pytest.raises(LlmError) as info:
        list(adapter.stream(options("responses")))
    assert info.value.failure.code == CONTENT_REFUSED


@pytest.mark.parametrize("status", ["failed", "completed"])
def test_responses_completed_with_error_is_server_failure(status: str) -> None:
    adapter = OpenAIResponsesAdapter(
        provider_config("responses"),
        SequenceTransport([responses_completed_with_error_body(status)]),
    )
    with pytest.raises(LlmError) as info:
        list(adapter.stream(options("responses")))
    assert info.value.failure.code == SERVER
    assert SERVER in DEFAULT_RETRYABLE_CODES
    assert SERVER in DEFAULT_FALLBACK_CODES


def test_responses_incomplete_error_reason_is_server_failure() -> None:
    body = sse(
        {
            "type": "response.incomplete",
            "response": {
                "status": "incomplete",
                "incomplete_details": {"reason": "error"},
                "usage": {"input_tokens": 2, "output_tokens": 0},
            },
        }
    )
    adapter = OpenAIResponsesAdapter(
        provider_config("responses"),
        SequenceTransport([body]),
    )
    with pytest.raises(LlmError) as info:
        list(adapter.stream(options("responses")))
    assert info.value.failure.code == SERVER


def test_responses_error_finish_wins_over_open_block() -> None:
    adapter = OpenAIResponsesAdapter(
        provider_config("responses"),
        SequenceTransport([responses_interrupted_with_error_body()]),
    )
    with pytest.raises(LlmError) as info:
        list(adapter.stream(options("responses")))
    assert info.value.failure.code == SERVER
    assert SERVER in DEFAULT_RETRYABLE_CODES


def test_chat_error_finish_reports_usage_before_raising() -> None:
    adapter = OpenAIChatAdapter(
        provider_config("chat"),
        SequenceTransport([chat_body("error", text="")]),
    )
    stream = adapter.stream(options("chat"))
    first = next(stream)
    assert isinstance(first, UsageChunk)
    with pytest.raises(LlmError) as info:
        next(stream)
    assert info.value.failure.code == SERVER


def test_normal_stop_preserves_content_and_finish() -> None:
    from bookfriend.harness.llm import BlockAssembler

    adapter = OpenAIChatAdapter(
        provider_config("chat"),
        SequenceTransport([chat_body("stop", text="ok")]),
    )
    assembler = BlockAssembler()
    for chunk in adapter.stream(options("chat")):
        assembler.push(chunk)
    assert assembler.finish == Stop()
    assert assembler.blocks() == (TextBlock("ok"),)


@pytest.mark.parametrize(
    ("kind", "error_body", "success_body"),
    [
        ("chat", chat_body("error", text=""), chat_body("stop", text="ok")),
        (
            "messages",
            messages_body("error", text=""),
            messages_body("end_turn", text="ok"),
        ),
        (
            "responses",
            responses_failed_body(),
            responses_success_body("ok"),
        ),
    ],
)
def test_retry_executor_retries_error_finish(
    kind: str,
    error_body: bytes,
    success_body: bytes,
) -> None:
    adapter, opts = protocol_adapter(kind, [error_body, success_body])
    frames = list(
        RetryExecutor().stream(
            lambda _state: AttemptRun(kind, "m", adapter.stream(opts)),
            one_retry(),
            RetryState(),
            CancelToken(),
            provider=kind,
            model="m",
        )
    )
    starts = [frame for frame in frames if isinstance(frame, AttemptStart)]
    ends = [frame for frame in frames if isinstance(frame, AttemptEnd)]
    assert len(starts) == 2
    assert [outcome.outcome.kind for outcome in ends] == ["failure", "success"]
    assert ends[0].outcome.failure.code == SERVER
    assert ends[1].outcome.finish == Stop()


def test_agent_retries_error_finish_and_succeeds() -> None:
    policy = one_retry()
    transport = SequenceTransport(
        [chat_body("error", text=""), chat_body("stop", text="recovered")]
    )
    adapter = OpenAIChatAdapter(
        provider_config("chat", retry_policy=policy),
        transport,
    )
    session = run_turn(
        ("chat", adapter),
        options=AgentOptions(provider="chat", model="m"),
    )

    retries = events_of(session, "llm/retry")
    assert len(retries) == 1
    assert retries[0].data["failure"]["code"] == SERVER
    assert len(events_of(session, "llm/retry-started")) == 1
    assert len(events_of(session, "assistant/attempt")) == 1
    messages = events_of(session, "assistant/message")
    assert len(messages) == 1
    assert messages[0].data["message"]["content"][0]["text"] == "recovered"
    assert session.events[-1].data["reason"] == {"kind": "completed"}
    assert len(transport.requests) == 2


def test_agent_falls_back_to_next_route_on_error_finish() -> None:
    chat = OpenAIChatAdapter(
        provider_config("chat"),
        SequenceTransport([chat_body("error", text="")]),
    )
    responses = OpenAIResponsesAdapter(
        provider_config("responses"),
        SequenceTransport([responses_success_body("fallback")]),
    )
    plan = RoutePlan(
        routes=(
            Route("chat", "m", retry_policy=no_retry()),
            Route("responses", "m", retry_policy=no_retry()),
        )
    )
    session = run_turn(
        ("chat", chat),
        ("responses", responses),
        options=AgentOptions(provider="chat", model="m", route_plan=plan),
    )

    headers = [
        event.data["header"]["provider"]
        for event in events_of(session, "request/header")
    ]
    assert headers == ["chat", "responses"]
    assert events_of(session, "llm/retry") == []
    assert len(events_of(session, "assistant/attempt")) == 1
    messages = events_of(session, "assistant/message")
    assert len(messages) == 1
    assert messages[0].data["message"]["content"][0]["text"] == "fallback"
    assert session.events[-1].data["reason"] == {"kind": "completed"}


def test_agent_reports_turn_error_when_all_routes_fail() -> None:
    chat = OpenAIChatAdapter(
        provider_config("chat"),
        SequenceTransport([chat_body("error", text="")]),
    )
    responses = OpenAIResponsesAdapter(
        provider_config("responses"),
        SequenceTransport([responses_failed_body()]),
    )
    plan = RoutePlan(
        routes=(
            Route("chat", "m", retry_policy=no_retry()),
            Route("responses", "m", retry_policy=no_retry()),
        )
    )
    session = run_turn(
        ("chat", chat),
        ("responses", responses),
        options=AgentOptions(provider="chat", model="m", route_plan=plan),
    )

    assert events_of(session, "assistant/message") == []
    assert len(events_of(session, "assistant/attempt")) == 2
    headers = [
        event.data["header"]["provider"]
        for event in events_of(session, "request/header")
    ]
    assert headers == ["chat", "responses"]
    end = session.events[-1]
    assert end.type == "turn/end"
    assert end.data["reason"]["kind"] == "error"
    assert end.data["reason"]["error"]["code"] == SERVER


def test_agent_normal_stop_is_not_retried() -> None:
    transport = SequenceTransport([chat_body("stop", text="ok")])
    adapter = OpenAIChatAdapter(provider_config("chat"), transport)
    session = run_turn(
        ("chat", adapter),
        options=AgentOptions(provider="chat", model="m"),
    )

    assert events_of(session, "llm/retry") == []
    assert events_of(session, "assistant/attempt") == []
    messages = events_of(session, "assistant/message")
    assert len(messages) == 1
    assert messages[0].data["message"]["content"][0]["text"] == "ok"
    assert session.events[-1].data["reason"] == {"kind": "completed"}
    assert len(transport.requests) == 1


def install_compat_transports(
    monkeypatch: pytest.MonkeyPatch,
    responses: SequenceTransport,
    chat: SequenceTransport,
) -> None:
    monkeypatch.setattr(
        compat,
        "OpenAIResponsesAdapter",
        lambda config: OpenAIResponsesAdapter(config, responses),
    )
    monkeypatch.setattr(
        compat,
        "OpenAIChatAdapter",
        lambda config: OpenAIChatAdapter(config, chat),
    )


def compat_client():
    provider = SimpleNamespace(
        name="p",
        base_url="http://127.0.0.1:9",
        api_key="test-key",
        timeout=1.0,
        stream_timeout=None,
        max_output_tokens=128,
    )
    return make_client(provider, SimpleNamespace(model="m"))


def test_compat_wire_error_finish_falls_back_to_chat_protocol(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses_transport = SequenceTransport([responses_failed_body()])
    chat_transport = SequenceTransport([chat_body("stop", text="fallback")])
    install_compat_transports(monkeypatch, responses_transport, chat_transport)
    client = compat_client()
    before = llm_counters()

    result = client.chat([{"role": "user", "content": "hi"}])

    assert result.content == "fallback"
    assert result.finish_reason == "stop"
    assert client.protocol == "chat_completions"
    assert "upstream failed" in client.last_fallback_reason
    assert len(responses_transport.requests) == 1
    assert len(chat_transport.requests) == 1
    after = llm_counters()
    assert (
        after["protocol_fallback_attempts"]
        == before["protocol_fallback_attempts"] + 1
    )
    assert (
        after["protocol_fallback_success"]
        == before["protocol_fallback_success"] + 1
    )


def test_compat_wire_error_finish_exhausts_protocols(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses_transport = SequenceTransport([responses_failed_body()])
    chat_transport = SequenceTransport([chat_body("error", text="")])
    install_compat_transports(monkeypatch, responses_transport, chat_transport)
    client = compat_client()
    before = llm_counters()

    with pytest.raises(LlmError) as info:
        client.chat([{"role": "user", "content": "hi"}])

    assert info.value.failure.code == SERVER
    assert len(responses_transport.requests) == 1
    assert len(chat_transport.requests) == 1
    after = llm_counters()
    assert (
        after["protocol_fallback_attempts"]
        == before["protocol_fallback_attempts"] + 1
    )
    assert (
        after["protocol_fallback_failures"]
        == before["protocol_fallback_failures"] + 1
    )


def test_compat_wire_refusal_does_not_fall_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses_transport = SequenceTransport([responses_content_filter_body()])
    chat_transport = SequenceTransport([chat_body("stop", text="should not run")])
    install_compat_transports(monkeypatch, responses_transport, chat_transport)
    client = compat_client()
    before = llm_counters()

    with pytest.raises(LlmError) as info:
        client.chat([{"role": "user", "content": "hi"}])

    assert info.value.failure.code == CONTENT_REFUSED
    assert len(responses_transport.requests) == 1
    assert chat_transport.requests == []
    after = llm_counters()
    assert after["protocol_fallback_skipped"] == before["protocol_fallback_skipped"] + 1
