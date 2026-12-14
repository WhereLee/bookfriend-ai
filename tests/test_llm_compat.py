from __future__ import annotations

from types import SimpleNamespace

import pytest

from bookfriend.harness.llm.compat import ChatClient, LLMResponse, llm_counters
from bookfriend.harness.llm.errors import LlmError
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
    assert client.protocol == "responses"
    options = captured["options"]
    assert any(isinstance(item, UserMessage) for item in options.messages)
    assert any(isinstance(item, AssistantMessage) for item in options.messages)
    assert any(isinstance(item, ToolResultMessage) for item in options.messages)
    assert options.tools[0].name == "search_text"
    assert chunks == ["o", "k"]


def test_chat_falls_back_to_chat_protocol() -> None:
    client = make_client()
    before = llm_counters()

    def fake_collect(options, on_delta, **kwargs):
        if options.provider.endswith("-chat"):
            return response("fallback")
        raise LlmError.create("primary down", "PROVIDER_ERROR")

    client._collect = fake_collect
    result = client.chat([{"role": "user", "content": "问题"}])

    assert result.content == "fallback"
    assert client.protocol == "chat_completions"
    after = llm_counters()
    assert after["protocol_fallback_attempts"] > before["protocol_fallback_attempts"]
    assert after["protocol_fallback_success"] > before["protocol_fallback_success"]


def test_chat_rejects_empty_messages() -> None:
    client = make_client()
    with pytest.raises(LlmError):
        client.chat([])
