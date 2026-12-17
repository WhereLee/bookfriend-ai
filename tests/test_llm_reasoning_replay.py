from __future__ import annotations

import json
from dataclasses import replace

import pytest

from bookfriend.harness.llm import (
    AssistantMessage,
    GenerateOptions,
    LlmError,
    ModelMessageSource,
    ReasoningBlock,
    TextBlock,
    ToolCallBlock,
    ToolResultMessage,
    ToolSchema,
    UserMessage,
)
from bookfriend.harness.llm.adapters import OpenAIChatAdapter, OpenAIResponsesAdapter
from bookfriend.harness.llm.adapters.messages_replay import (
    MessagesReplayBlock,
    make_replay_envelope,
)
from bookfriend.harness.llm.adapters.messages_serialize import serialize_request
from bookfriend.harness.llm.cancel import CancelToken
from bookfriend.harness.llm.config import LlmProviderConfig
from bookfriend.harness.llm.protocols import (
    CHAT_COMPLETIONS,
    PROTOCOLS,
    REASONING_REPLAY_CONTENT,
    REASONING_REPLAY_NONE,
    ProtocolCapabilities,
)
from bookfriend.harness.llm.transport import HttpRequest, HttpResponse

TOOLS = (ToolSchema("search", "find", {"type": "object"}),)
RAW_ARGUMENTS = ' {\n  "q": "中文 \\"quoted\\" \\\\ path / 😀",\n  "n": 1.0\n} '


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


class FakeTransport:
    def __init__(self, body: bytes = b"", status: int = 200):
        self.body = body
        self.status = status
        self.requests: list[HttpRequest] = []

    def open(self, request: HttpRequest, cancel: CancelToken) -> HttpResponse:
        self.requests.append(request)
        return FakeResponse(self.body, self.status)


def config(provider: str = "deepseek-chat") -> LlmProviderConfig:
    return LlmProviderConfig(
        provider=provider,
        display_name="Provider",
        base_url="https://example.test/v1",
        api_key="key",
    )


def chat_sse(text: str = "ok") -> bytes:
    payload = {"choices": [{"delta": {"content": text}, "finish_reason": "stop"}]}
    return (
        b"data: "
        + json.dumps(payload, ensure_ascii=False).encode("utf-8")
        + b"\n\ndata: [DONE]\n\n"
    )


def chat_options(
    messages,
    *,
    provider: str = "deepseek-chat",
    model: str = "deepseek-flash",
    tools: tuple[ToolSchema, ...] | None = TOOLS,
) -> GenerateOptions:
    return GenerateOptions(
        provider=provider,
        model=model,
        messages=tuple(messages),
        tools=tools,
    )


def assistant(
    content,
    *,
    provider: str = "deepseek",
    model: str = "deepseek-flash",
    replay_state=None,
) -> AssistantMessage:
    return AssistantMessage(
        content=tuple(content),
        source=ModelMessageSource(provider, model, replay_state=replay_state),
    )


def chat_payload(
    messages,
    *,
    provider: str = "deepseek-chat",
    model: str = "deepseek-flash",
    tools: tuple[ToolSchema, ...] | None = TOOLS,
    capabilities: ProtocolCapabilities | None = None,
) -> dict:
    adapter = OpenAIChatAdapter(
        config(provider),
        FakeTransport(),
        capabilities=capabilities,
    )
    return adapter._payload(
        chat_options(messages, provider=provider, model=model, tools=tools)
    )


def replay_state_for(
    provider: str,
    model: str,
    blocks: list[MessagesReplayBlock],
) -> dict:
    return make_replay_envelope(provider, model, blocks).to_record()


def thinking_assistant(
    *,
    provider: str = "deepseek-messages",
    model: str = "deepseek-flash",
    replay_state=None,
) -> AssistantMessage:
    return assistant(
        (
            TextBlock("answer"),
            ReasoningBlock("private thought"),
            ToolCallBlock("call-1", "search", '{"q":"x"}'),
        ),
        provider=provider,
        model=model,
        replay_state=replay_state,
    )


def serialize_messages(
    messages,
    *,
    provider: str = "deepseek-messages",
    model: str = "deepseek-flash",
) -> dict:
    return serialize_request(
        GenerateOptions(
            provider=provider,
            model=model,
            messages=tuple(messages),
            tools=TOOLS,
            reasoning_effort="high",
        ),
        provider=provider,
        max_tokens=100,
        supports_output_effort=False,
    )


def thinking_body(
    message: AssistantMessage,
    *,
    provider: str = "deepseek-messages",
    model: str = "deepseek-flash",
) -> dict:
    return serialize_messages(
        (
            UserMessage((TextBlock("hi"),)),
            message,
            ToolResultMessage("call-1", (TextBlock("result"),)),
        ),
        provider=provider,
        model=model,
    )


def test_chat_capabilities_default_to_chat_protocol() -> None:
    adapter = OpenAIChatAdapter(config(), FakeTransport())
    assert adapter.capabilities == PROTOCOLS[CHAT_COMPLETIONS]
    assert adapter.capabilities.reasoning_replay == REASONING_REPLAY_CONTENT


def test_chat_replays_reasoning_blocks_in_content_order_with_tools() -> None:
    message = assistant(
        (
            ToolCallBlock("call-1", "search", '{"q":"x"}'),
            ReasoningBlock("first "),
            TextBlock("answer"),
            ReasoningBlock("second"),
            ToolCallBlock("call-2", "read", '{"c":1}'),
            TextBlock(" tail"),
        )
    )
    payload = chat_payload([UserMessage((TextBlock("hi"),)), message])
    item = payload["messages"][1]
    assert item["content"] == "answer tail"
    assert item["reasoning_content"] == "first second"
    assert [call["id"] for call in item["tool_calls"]] == ["call-1", "call-2"]


@pytest.mark.parametrize("tools", [None, ()])
def test_chat_omits_reasoning_without_tools_by_default(tools) -> None:
    message = assistant(
        (
            TextBlock("answer"),
            ReasoningBlock("private"),
            ToolCallBlock("call-1", "search", '{"q":"x"}'),
        )
    )
    payload = chat_payload(
        [UserMessage((TextBlock("hi"),)), message],
        tools=tools,
    )
    item = payload["messages"][1]
    assert item == {
        "role": "assistant",
        "content": "answer",
        "tool_calls": [
            {
                "id": "call-1",
                "type": "function",
                "function": {"name": "search", "arguments": '{"q":"x"}'},
            }
        ],
    }
    assert "reasoning_content" not in item


def test_chat_capability_override_replays_reasoning_without_tools() -> None:
    capabilities = replace(
        PROTOCOLS[CHAT_COMPLETIONS],
        replay_reasoning_without_tools=True,
    )
    adapter = OpenAIChatAdapter(
        config(),
        FakeTransport(),
        capabilities=capabilities,
    )
    message = assistant((ReasoningBlock("thinking"), TextBlock("answer")))
    payload = adapter._payload(
        chat_options([UserMessage((TextBlock("hi"),)), message], tools=None)
    )
    item = payload["messages"][1]
    assert item["reasoning_content"] == "thinking"
    assert item["content"] == "answer"


def test_chat_reasoning_replay_none_capability_omits_reasoning() -> None:
    capabilities = replace(
        PROTOCOLS[CHAT_COMPLETIONS],
        reasoning_replay=REASONING_REPLAY_NONE,
        replay_reasoning_without_tools=True,
    )
    adapter = OpenAIChatAdapter(
        config(),
        FakeTransport(),
        capabilities=capabilities,
    )
    message = assistant((ReasoningBlock("thinking"), TextBlock("answer")))
    payload = adapter._payload(
        chat_options([UserMessage((TextBlock("hi"),)), message])
    )
    assert payload["messages"][1] == {"role": "assistant", "content": "answer"}


def test_chat_omits_reasoning_content_without_reasoning_blocks() -> None:
    message = assistant(
        (TextBlock("answer"), ToolCallBlock("call-1", "search", '{"q":"x"}')),
        provider="deepseek-messages",
        model="deepseek-flash",
        replay_state=replay_state_for(
            "deepseek-messages",
            "deepseek-flash",
            [
                MessagesReplayBlock("text"),
                MessagesReplayBlock("tool-call"),
            ],
        ),
    )
    payload = chat_payload([UserMessage((TextBlock("hi"),)), message])
    item = payload["messages"][1]
    assert "reasoning_content" not in item
    assert item["content"] == "answer"
    assert item["tool_calls"][0]["id"] == "call-1"


def test_chat_preserves_tool_call_identity_and_arguments_verbatim() -> None:
    message = assistant(
        (
            ReasoningBlock("thinking"),
            ToolCallBlock("call-α/1:😀", "search_工具", RAW_ARGUMENTS),
        )
    )
    payload = chat_payload([UserMessage((TextBlock("hi"),)), message])
    item = payload["messages"][1]
    assert item["reasoning_content"] == "thinking"
    assert item["tool_calls"] == [
        {
            "id": "call-α/1:😀",
            "type": "function",
            "function": {"name": "search_工具", "arguments": RAW_ARGUMENTS},
        }
    ]


def test_chat_request_body_carries_replayed_reasoning_and_raw_tool_arguments() -> None:
    message = assistant(
        (
            ReasoningBlock("first "),
            TextBlock("answer"),
            ReasoningBlock("second"),
            ToolCallBlock("call-1", "search", RAW_ARGUMENTS),
        )
    )
    transport = FakeTransport(chat_sse("ok"))
    adapter = OpenAIChatAdapter(config(), transport)
    chunks = list(
        adapter.stream(
            chat_options(
                [
                    UserMessage((TextBlock("hi"),)),
                    message,
                    ToolResultMessage("call-1", (TextBlock("result"),)),
                ]
            )
        )
    )
    body = json.loads(transport.requests[0].body)
    assert body["messages"] == [
        {"role": "user", "content": "hi"},
        {
            "role": "assistant",
            "content": "answer",
            "reasoning_content": "first second",
            "tool_calls": [
                {
                    "id": "call-1",
                    "type": "function",
                    "function": {"name": "search", "arguments": RAW_ARGUMENTS},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call-1", "content": "result"},
    ]
    assert chunks[-1].reason.kind == "stop"


def test_chat_skips_assistant_without_text_tool_calls_or_replayable_reasoning() -> None:
    payload = chat_payload(
        [
            UserMessage((TextBlock("hi"),)),
            assistant(()),
            assistant((TextBlock(""),)),
            assistant((ReasoningBlock("hidden"),)),
            assistant((ReasoningBlock(""),)),
            UserMessage((TextBlock("next"),)),
        ],
        tools=None,
    )
    assert payload["messages"] == [
        {"role": "user", "content": "hi"},
        {"role": "user", "content": "next"},
    ]


def test_chat_skips_assistant_with_only_empty_reasoning_when_tools_present() -> None:
    payload = chat_payload(
        [
            UserMessage((TextBlock("hi"),)),
            assistant((ReasoningBlock(""),)),
            UserMessage((TextBlock("next"),)),
        ]
    )
    assert payload["messages"] == [
        {"role": "user", "content": "hi"},
        {"role": "user", "content": "next"},
    ]


def test_chat_replays_reasoning_with_empty_content() -> None:
    payload = chat_payload(
        [
            UserMessage((TextBlock("hi"),)),
            assistant((ReasoningBlock("thinking"),)),
        ]
    )
    assert payload["messages"][1] == {
        "role": "assistant",
        "content": "",
        "reasoning_content": "thinking",
    }


def test_chat_keeps_tool_only_assistant_messages() -> None:
    payload = chat_payload(
        [
            UserMessage((TextBlock("hi"),)),
            assistant((ToolCallBlock("call-1", "search", '{"q":"x"}'),)),
        ]
    )
    item = payload["messages"][1]
    assert item["content"] == ""
    assert item["tool_calls"][0]["id"] == "call-1"
    assert "reasoning_content" not in item


@pytest.mark.parametrize(
    ("target_provider", "target_model"),
    [
        ("mimo-chat", "mimo-v2.6-flash"),
        ("deepseek-chat", "deepseek-flash"),
    ],
)
def test_chat_replays_reasoning_from_any_source_provider_and_model(
    target_provider: str,
    target_model: str,
) -> None:
    messages = [
        UserMessage((TextBlock("hi"),)),
        assistant(
            (
                ReasoningBlock("mimo thought"),
                ToolCallBlock("call-1", "search", '{"q":"x"}'),
            ),
            provider="mimo",
            model="mimo-v2.6-flash",
            replay_state=replay_state_for(
                "mimo-messages",
                "mimo-v2.6-flash",
                [
                    MessagesReplayBlock("reasoning", "mimo-sig"),
                    MessagesReplayBlock("tool-call"),
                ],
            ),
        ),
        ToolResultMessage("call-1", (TextBlock("result"),)),
        assistant(
            (ReasoningBlock("deepseek thought"), TextBlock("answer")),
            provider="deepseek",
            model="deepseek-flash",
        ),
    ]
    payload = chat_payload(
        messages,
        provider=target_provider,
        model=target_model,
    )
    assistants = [
        message for message in payload["messages"] if message["role"] == "assistant"
    ]
    assert [message["reasoning_content"] for message in assistants] == [
        "mimo thought",
        "deepseek thought",
    ]


@pytest.mark.parametrize(
    "content",
    [
        (TextBlock("answer"), ReasoningBlock("thinking")),
        (ReasoningBlock("thinking"),),
    ],
)
def test_responses_rejects_historical_reasoning_before_request(content) -> None:
    transport = FakeTransport(chat_sse("ok"))
    adapter = OpenAIResponsesAdapter(config("mimo"), transport)
    request_options = chat_options(
        [UserMessage((TextBlock("hi"),)), assistant(content)],
        provider="mimo",
        model="mimo-v2.6-flash",
    )
    with pytest.raises(LlmError) as info:
        list(adapter.stream(request_options))
    assert info.value.failure.code == "INVALID_REQUEST"
    assert info.value.failure.message == (
        "Responses cannot replay historical reasoning blocks"
    )
    assert transport.requests == []


def test_responses_history_without_reasoning_still_serializes() -> None:
    adapter = OpenAIResponsesAdapter(config("mimo"), FakeTransport())
    payload = adapter._payload(
        chat_options(
            [
                UserMessage((TextBlock("hi"),)),
                assistant(
                    (
                        TextBlock("answer"),
                        ToolCallBlock("call-1", "search", '{"q":"x"}'),
                    )
                ),
                ToolResultMessage("call-1", (TextBlock("result"),)),
            ],
            provider="mimo",
            model="mimo-v2.6-flash",
        )
    )
    assert payload["input"] == [
        {"role": "user", "content": [{"type": "input_text", "text": "hi"}]},
        {"role": "assistant", "content": [{"type": "output_text", "text": "answer"}]},
        {
            "type": "function_call",
            "call_id": "call-1",
            "name": "search",
            "arguments": '{"q":"x"}',
        },
        {"type": "function_call_output", "call_id": "call-1", "output": "result"},
    ]


def test_messages_emits_signed_thinking_for_matching_provider_and_model() -> None:
    message = assistant(
        (
            TextBlock("answer"),
            ReasoningBlock("first thought"),
            ReasoningBlock("second thought"),
            ToolCallBlock("call-1", "search", '{"q":"x"}'),
        ),
        provider="deepseek-messages",
        model="deepseek-flash",
        replay_state=replay_state_for(
            "deepseek-messages",
            "deepseek-flash",
            [
                MessagesReplayBlock("text"),
                MessagesReplayBlock("reasoning", "sig-1"),
                MessagesReplayBlock("reasoning", "sig-2"),
                MessagesReplayBlock("tool-call"),
            ],
        ),
    )
    body = thinking_body(message)
    assert body["messages"][1]["content"] == [
        {"type": "text", "text": "answer"},
        {
            "type": "thinking",
            "thinking": "first thought",
            "signature": "sig-1",
        },
        {
            "type": "thinking",
            "thinking": "second thought",
            "signature": "sig-2",
        },
        {
            "type": "tool_use",
            "id": "call-1",
            "name": "search",
            "input": {"q": "x"},
        },
    ]
    assert body["messages"][2]["content"][0] == {
        "type": "tool_result",
        "tool_use_id": "call-1",
        "content": [{"type": "text", "text": "result"}],
    }
    assert body["thinking"] == {"type": "enabled"}


def test_messages_emits_only_signed_reasoning_blocks() -> None:
    message = assistant(
        (
            TextBlock("answer"),
            ReasoningBlock("signed thought"),
            ReasoningBlock("unsigned thought"),
            ToolCallBlock("call-1", "search", '{"q":"x"}'),
        ),
        provider="deepseek-messages",
        model="deepseek-flash",
        replay_state=replay_state_for(
            "deepseek-messages",
            "deepseek-flash",
            [
                MessagesReplayBlock("text"),
                MessagesReplayBlock("reasoning", "sig-1"),
                MessagesReplayBlock("reasoning"),
                MessagesReplayBlock("tool-call"),
            ],
        ),
    )
    body = thinking_body(message)
    assert body["messages"][1]["content"] == [
        {"type": "text", "text": "answer"},
        {"type": "thinking", "thinking": "signed thought", "signature": "sig-1"},
        {
            "type": "tool_use",
            "id": "call-1",
            "name": "search",
            "input": {"q": "x"},
        },
    ]
    assert body["messages"][2]["content"][0]["type"] == "tool_result"


@pytest.mark.parametrize(
    ("source_provider", "source_model", "target_provider", "target_model"),
    [
        (
            "mimo-messages",
            "mimo-v2.6-flash",
            "deepseek-messages",
            "deepseek-flash",
        ),
        (
            "deepseek-messages",
            "other-model",
            "deepseek-messages",
            "deepseek-flash",
        ),
    ],
)
def test_messages_omits_thinking_for_cross_provider_or_model_replay(
    source_provider: str,
    source_model: str,
    target_provider: str,
    target_model: str,
) -> None:
    message = thinking_assistant(
        provider=source_provider,
        model=source_model,
        replay_state=replay_state_for(
            source_provider,
            source_model,
            [
                MessagesReplayBlock("text"),
                MessagesReplayBlock("reasoning", "foreign-sig"),
                MessagesReplayBlock("tool-call"),
            ],
        ),
    )
    body = thinking_body(
        message,
        provider=target_provider,
        model=target_model,
    )
    assert body["messages"][1]["content"] == [
        {"type": "text", "text": "answer"},
        {
            "type": "tool_use",
            "id": "call-1",
            "name": "search",
            "input": {"q": "x"},
        },
    ]
    assert body["messages"][2]["content"][0]["tool_use_id"] == "call-1"


def test_messages_omits_thinking_when_replay_is_absent() -> None:
    body = thinking_body(thinking_assistant())
    assert body["messages"][1]["content"] == [
        {"type": "text", "text": "answer"},
        {
            "type": "tool_use",
            "id": "call-1",
            "name": "search",
            "input": {"q": "x"},
        },
    ]
    assert body["messages"][2]["content"][0]["tool_use_id"] == "call-1"


@pytest.mark.parametrize("signature", [None, ""])
def test_messages_omits_thinking_when_replay_signature_is_missing_or_empty(
    signature: str | None,
) -> None:
    message = thinking_assistant(
        replay_state=replay_state_for(
            "deepseek-messages",
            "deepseek-flash",
            [
                MessagesReplayBlock("text"),
                MessagesReplayBlock("reasoning", signature),
                MessagesReplayBlock("tool-call"),
            ],
        )
    )
    body = thinking_body(message)
    assert body["messages"][1]["content"] == [
        {"type": "text", "text": "answer"},
        {
            "type": "tool_use",
            "id": "call-1",
            "name": "search",
            "input": {"q": "x"},
        },
    ]
    assert body["messages"][2]["content"][0]["tool_use_id"] == "call-1"


@pytest.mark.parametrize("case", ["wrong_kind", "block_count"])
def test_messages_omits_thinking_when_replay_envelope_is_degraded(case: str) -> None:
    envelope = replay_state_for(
        "deepseek-messages",
        "deepseek-flash",
        [
            MessagesReplayBlock("text"),
            MessagesReplayBlock("reasoning", "sig-1"),
            MessagesReplayBlock("tool-call"),
        ],
    )
    degraded = json.loads(json.dumps(envelope))
    if case == "wrong_kind":
        degraded["response"]["kind"] = "other"
    else:
        degraded["blocks"] = degraded["blocks"][:2]
    body = thinking_body(thinking_assistant(replay_state=degraded))
    assert body["messages"][1]["content"] == [
        {"type": "text", "text": "answer"},
        {
            "type": "tool_use",
            "id": "call-1",
            "name": "search",
            "input": {"q": "x"},
        },
    ]
    assert body["messages"][2]["content"][0]["tool_use_id"] == "call-1"


def test_messages_tool_pairing_validation_still_applies_when_thinking_dropped() -> None:
    with pytest.raises(LlmError) as info:
        serialize_messages(
            (
                UserMessage((TextBlock("hi"),)),
                thinking_assistant(),
            )
        )
    assert info.value.failure.code == "INVALID_REQUEST"
    assert "tool_use" in info.value.failure.message
