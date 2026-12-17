from __future__ import annotations

from types import SimpleNamespace

import pytest

from bookfriend.harness.llm.compat import ChatClient, LLMResponse, llm_counters
from bookfriend.harness.llm import (
    Aborted,
    BlockStart,
    Error,
    FinishChunk,
    LlmAdapter,
    LlmFailure,
    LlmProviderInfo,
    LlmResolvedModelInfo,
    LlmRuntime,
    Stop,
    TextDelta,
)
from bookfriend.harness.llm.errors import (
    ABORTED,
    CONTENT_REFUSED,
    CONTEXT_WINDOW_EXCEEDED,
    SERVER,
    LlmError,
)
from bookfriend.harness.llm.types import AssistantMessage, ToolResultMessage, UserMessage


def make_client() -> ChatClient:
    provider = SimpleNamespace(
        name="mimo",
        base_url="http://127.0.0.1:9",
        api_key="test-key",
        timeout=1.0,
        stream_timeout=None,
        max_output_tokens=128,
    )
    model = SimpleNamespace(model="test-model")
    return ChatClient(provider, model)


def response(text: str = "ok") -> LLMResponse:
    return LLMResponse(
        content=text,
        tool_calls=[],
        annotations=[],
        prompt_tokens=3,
        completion_tokens=2,
        finish_reason="stop",
    )


class ScriptedAdapter(LlmAdapter):
    def __init__(self, scripts: list[list[object]]) -> None:
        self.scripts = list(scripts)
        self.calls = 0

    def provider_info(self, provider: str) -> LlmProviderInfo:
        return LlmProviderInfo(id=provider, name="Scripted")

    def resolve_model(
        self,
        provider: str,
        model: str,
        cancel=None,
    ) -> LlmResolvedModelInfo:
        return LlmResolvedModelInfo(provider=provider, id=model, name=model)

    def stream(self, options):
        self.calls += 1
        if not self.scripts:
            raise AssertionError("no scripted attempt left")
        yield from self.scripts.pop(0)


def text_chunks(text: str = "ok") -> list[object]:
    return [
        BlockStart(index=0, block_type="text"),
        TextDelta(index=0, text=text),
        FinishChunk(Stop()),
    ]


def error_chunks(code: str = SERVER, message: str = "upstream failed") -> list[object]:
    return [FinishChunk(Error(LlmFailure(message=message, code=code)))]


def aborted_chunks(message: str = "cancelled") -> list[object]:
    return [FinishChunk(Aborted(LlmFailure(message=message, code=ABORTED)))]


def scripted_client(
    primary: list[list[object]],
    fallback: list[list[object]],
) -> tuple[ChatClient, ScriptedAdapter, ScriptedAdapter]:
    client = make_client()
    runtime = LlmRuntime()
    primary_adapter = ScriptedAdapter(primary)
    fallback_adapter = ScriptedAdapter(fallback)
    runtime.register_adapter(["mimo-chat"], primary_adapter)
    runtime.register_adapter(["mimo"], fallback_adapter)
    client.runtime = runtime
    return client, primary_adapter, fallback_adapter


def test_chat_converts_messages_and_returns_primary() -> None:
    client = make_client()
    captured: dict = {}

    def fake_collect(options, on_delta, **kwargs):
        captured["options"] = options
        if on_delta:
            on_delta("o")
            on_delta("k")
        return response("ok")

    client._collect = fake_collect
    chunks: list[str] = []
    result = client.chat(
        [
            {"role": "system", "content": "系统"},
            {"role": "user", "content": "问题"},
            {
                "role": "assistant",
                "content": "调用",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "search_text", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "结果"},
        ],
        tools=[
            {
                "type": "function",
                "function": {"name": "search_text", "parameters": {"type": "object"}},
            }
        ],
        on_delta=chunks.append,
    )

    assert result.content == "ok"
    assert client.protocol == "chat_completions"
    options = captured["options"]
    assert any(isinstance(item, UserMessage) for item in options.messages)
    assert any(isinstance(item, AssistantMessage) for item in options.messages)
    assert any(isinstance(item, ToolResultMessage) for item in options.messages)
    assert options.tools[0].name == "search_text"
    assert chunks == ["o", "k"]


def test_chat_falls_back_to_responses_protocol() -> None:
    client = make_client()
    before = llm_counters()

    def fake_collect(options, on_delta, **kwargs):
        if options.provider == "mimo":
            return response("fallback")
        raise LlmError.create("primary down", "PROVIDER_ERROR")

    client._collect = fake_collect
    result = client.chat([{"role": "user", "content": "问题"}])

    assert result.content == "fallback"
    assert client.protocol == "responses"
    after = llm_counters()
    assert after["protocol_fallback_attempts"] > before["protocol_fallback_attempts"]
    assert after["protocol_fallback_success"] > before["protocol_fallback_success"]


def test_chat_rejects_empty_messages() -> None:
    client = make_client()
    with pytest.raises(LlmError):
        client.chat([])


def test_error_finish_falls_back_to_responses_protocol() -> None:
    client, primary, fallback = scripted_client(
        [error_chunks(SERVER, "primary down")],
        [text_chunks("fallback")],
    )
    before = llm_counters()

    result = client.chat([{"role": "user", "content": "问题"}])

    assert result.content == "fallback"
    assert result.finish_reason == "stop"
    assert client.protocol == "responses"
    assert client.last_protocol == "responses"
    assert client.last_fallback_reason == "primary down"
    assert primary.calls == 1
    assert fallback.calls == 1
    after = llm_counters()
    assert after["primary_failures"] == before["primary_failures"] + 1
    assert (
        after["protocol_fallback_attempts"]
        == before["protocol_fallback_attempts"] + 1
    )
    assert (
        after["protocol_fallback_success"]
        == before["protocol_fallback_success"] + 1
    )
    assert after["protocol_fallback_failures"] == before["protocol_fallback_failures"]


def test_error_finish_on_both_protocols_raises_last_failure() -> None:
    client, primary, fallback = scripted_client(
        [error_chunks(SERVER, "primary down")],
        [error_chunks(SERVER, "secondary down")],
    )
    before = llm_counters()

    with pytest.raises(LlmError) as info:
        client.chat([{"role": "user", "content": "问题"}])

    assert info.value.failure.code == SERVER
    assert info.value.failure.message == "secondary down"
    assert client.protocol == "chat_completions"
    assert primary.calls == 1
    assert fallback.calls == 1
    after = llm_counters()
    assert after["primary_failures"] == before["primary_failures"] + 1
    assert (
        after["protocol_fallback_attempts"]
        == before["protocol_fallback_attempts"] + 1
    )
    assert (
        after["protocol_fallback_failures"]
        == before["protocol_fallback_failures"] + 1
    )
    assert after["protocol_fallback_success"] == before["protocol_fallback_success"]


def test_content_refusal_is_not_retried_on_another_protocol() -> None:
    client, primary, fallback = scripted_client(
        [error_chunks(CONTENT_REFUSED, "filtered")],
        [text_chunks("should not run")],
    )
    before = llm_counters()

    with pytest.raises(LlmError) as info:
        client.chat([{"role": "user", "content": "问题"}])

    assert info.value.failure.code == CONTENT_REFUSED
    assert primary.calls == 1
    assert fallback.calls == 0
    after = llm_counters()
    assert (
        after["protocol_fallback_attempts"]
        == before["protocol_fallback_attempts"]
    )
    assert after["protocol_fallback_skipped"] == before["protocol_fallback_skipped"] + 1


def test_aborted_finish_is_not_a_normal_response() -> None:
    client, primary, fallback = scripted_client(
        [aborted_chunks()],
        [text_chunks("should not run")],
    )
    before = llm_counters()

    with pytest.raises(LlmError) as info:
        client.chat([{"role": "user", "content": "问题"}])

    assert info.value.failure.code == ABORTED
    assert primary.calls == 1
    assert fallback.calls == 0
    after = llm_counters()
    assert after["protocol_fallback_skipped"] == before["protocol_fallback_skipped"] + 1


def test_error_finish_after_content_does_not_fall_back() -> None:
    client, primary, fallback = scripted_client(
        [
            [
                BlockStart(index=0, block_type="text"),
                TextDelta(index=0, text="partial"),
                *error_chunks(SERVER, "cut off"),
            ]
        ],
        [text_chunks("should not run")],
    )
    chunks: list[str] = []
    before = llm_counters()

    with pytest.raises(LlmError) as info:
        client.chat(
            [{"role": "user", "content": "问题"}],
            on_delta=chunks.append,
        )

    assert chunks == ["partial"]
    assert info.value.failure.code == SERVER
    assert info.value.failure.message == "cut off"
    assert fallback.calls == 0
    after = llm_counters()
    assert after["protocol_fallback_skipped"] == before["protocol_fallback_skipped"] + 1


def test_normal_stop_does_not_fall_back() -> None:
    client, primary, fallback = scripted_client(
        [text_chunks("ok")],
        [text_chunks("should not run")],
    )
    before = llm_counters()

    result = client.chat([{"role": "user", "content": "问题"}])

    assert result.content == "ok"
    assert result.finish_reason == "stop"
    assert client.protocol == "chat_completions"
    assert client.last_fallback_reason == ""
    assert primary.calls == 1
    assert fallback.calls == 0
    after = llm_counters()
    assert after["primary_failures"] == before["primary_failures"]
    assert (
        after["protocol_fallback_attempts"]
        == before["protocol_fallback_attempts"]
    )


def test_error_finish_preserves_failure_metadata() -> None:
    failure = LlmFailure(
        message="context too long",
        code=CONTEXT_WINDOW_EXCEEDED,
        status=400,
        request_id="req-1",
    )
    client, primary, fallback = scripted_client(
        [[FinishChunk(Error(failure))]],
        [text_chunks("should not run")],
    )

    with pytest.raises(LlmError) as info:
        client.chat([{"role": "user", "content": "问题"}])

    assert info.value.failure == failure
    assert primary.calls == 1
    assert fallback.calls == 0
