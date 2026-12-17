from __future__ import annotations

import json

import pytest

from bookfriend.harness.llm import (
    AssistantMessage,
    DeveloperMessage,
    GenerateOptions,
    LlmError,
    ModelMessageSource,
    ReasoningBlock,
    SystemMessage,
    TextBlock,
    ToolCallBlock,
    ToolResultMessage,
    ToolSchema,
    UserMessage,
)
from bookfriend.harness.llm.adapters.messages_replay import (
    MessagesReplayBlock,
    make_replay_envelope,
)
from bookfriend.harness.llm.adapters.messages_serialize import serialize_request


def options(messages, **kwargs) -> GenerateOptions:
    return GenerateOptions(
        provider="deepseek-messages",
        model="deepseek-flash",
        messages=tuple(messages),
        **kwargs,
    )


def assistant_with_replay() -> AssistantMessage:
    envelope = make_replay_envelope(
        "deepseek-messages",
        "deepseek-flash",
        [
            MessagesReplayBlock("text"),
            MessagesReplayBlock("reasoning", "sig-1"),
            MessagesReplayBlock("tool-call"),
        ],
    )
    return AssistantMessage(
        content=(
            TextBlock("answer"),
            ReasoningBlock("thinking"),
            ToolCallBlock("call-1", "search", '{"q":"x"}'),
        ),
        source=ModelMessageSource(
            "deepseek-messages",
            "deepseek-flash",
            replay_state=envelope.to_record(),
        ),
    )


def test_serializes_system_messages_tools_and_signature() -> None:
    body = serialize_request(
        options(
            [
                SystemMessage((TextBlock("system"),)),
                UserMessage((TextBlock("hi"),)),
                assistant_with_replay(),
                ToolResultMessage("call-1", (TextBlock("result"),), is_error=True),
            ],
            system="outer",
            tools=(ToolSchema("search", "find", {"type": "object"}),),
            reasoning_effort="high",
            temperature=0.2,
            stop=("STOP",),
        ),
        provider="deepseek-messages",
        max_tokens=100,
        supports_output_effort=True,
    )
    assert body["system"] == "outer\n\nsystem"
    assert body["thinking"] == {"type": "enabled"}
    assert body["output_config"] == {"effort": "high"}
    assert "temperature" not in body
    assert body["stop_sequences"] == ["STOP"]
    assert body["max_tokens"] == 100
    assert body["tools"] == [
        {
            "name": "search",
            "description": "find",
            "input_schema": {"type": "object"},
        }
    ]
    assistant = body["messages"][1]
    assert assistant["role"] == "assistant"
    assert assistant["content"][1] == {
        "type": "thinking",
        "thinking": "thinking",
        "signature": "sig-1",
    }
    assert assistant["content"][2] == {
        "type": "tool_use",
        "id": "call-1",
        "name": "search",
        "input": {"q": "x"},
    }
    tool_turn = body["messages"][2]
    assert tool_turn["role"] == "user"
    assert tool_turn["content"][0]["type"] == "tool_result"
    assert tool_turn["content"][0]["is_error"] is True


def test_mimo_does_not_send_output_effort_or_cross_provider_signature() -> None:
    body = serialize_request(
        options(
            [
                UserMessage((TextBlock("hi"),)),
                assistant_with_replay(),
                ToolResultMessage("call-1", (TextBlock("result"),)),
            ],
            reasoning_effort="high",
        ),
        provider="mimo-messages",
        max_tokens=100,
        supports_output_effort=False,
    )
    assert body["thinking"] == {"type": "enabled"}
    assert "output_config" not in body
    assistant = body["messages"][1]
    assert assistant["content"] == [
        {"type": "text", "text": "answer"},
        {
            "type": "tool_use",
            "id": "call-1",
            "name": "search",
            "input": {"q": "x"},
        },
    ]
    assert body["messages"][2]["content"][0]["type"] == "tool_result"


def test_disabled_thinking_keeps_temperature() -> None:
    body = serialize_request(
        options(
            [UserMessage((TextBlock("hi"),))],
            reasoning_effort="off",
            temperature=0.5,
        ),
        provider="deepseek-messages",
        max_tokens=10,
        supports_output_effort=True,
    )
    assert body["thinking"] == {"type": "disabled"}
    assert body["temperature"] == 0.5


def test_non_leading_system_is_rejected() -> None:
    with pytest.raises(LlmError) as info:
        serialize_request(
            options(
                [
                    UserMessage((TextBlock("hi"),)),
                    SystemMessage((TextBlock("late"),)),
                ]
            ),
            provider="deepseek-messages",
            max_tokens=10,
            supports_output_effort=True,
        )
    assert info.value.failure.code == "INVALID_REQUEST"


def test_tool_results_are_moved_before_text_in_the_same_user_turn() -> None:
    assistant = AssistantMessage(
        content=(ToolCallBlock("call-1", "search", "{}"),),
        source=ModelMessageSource("deepseek-messages", "deepseek-flash"),
    )
    body = serialize_request(
        options(
            [
                UserMessage((TextBlock("hi"),)),
                assistant,
                ToolResultMessage("call-1", (TextBlock("result"),)),
                UserMessage((TextBlock("follow up"),)),
            ]
        ),
        provider="deepseek-messages",
        max_tokens=10,
        supports_output_effort=True,
    )
    content = body["messages"][2]["content"]
    assert content[0] == {
        "type": "tool_result",
        "tool_use_id": "call-1",
        "content": [{"type": "text", "text": "result"}],
    }
    assert content[1] == {"type": "text", "text": "follow up"}


def test_tool_call_requires_immediate_results() -> None:
    assistant = AssistantMessage(
        content=(ToolCallBlock("call-1", "search", "{}"),),
        source=ModelMessageSource("deepseek-messages", "deepseek-flash"),
    )
    with pytest.raises(LlmError) as info:
        serialize_request(
            options([UserMessage((TextBlock("hi"),)), assistant]),
            provider="deepseek-messages",
            max_tokens=10,
            supports_output_effort=True,
        )
    assert info.value.failure.code == "INVALID_REQUEST"


def test_tool_result_without_call_is_rejected() -> None:
    with pytest.raises(LlmError) as info:
        serialize_request(
            options(
                [
                    UserMessage((TextBlock("hi"),)),
                    ToolResultMessage("missing", (TextBlock("result"),)),
                ]
            ),
            provider="deepseek-messages",
            max_tokens=10,
            supports_output_effort=True,
        )
    assert info.value.failure.code == "INVALID_REQUEST"


def test_non_leading_developer_message_is_rejected() -> None:
    with pytest.raises(LlmError) as info:
        serialize_request(
            options(
                [
                    UserMessage((TextBlock("hi"),)),
                    DeveloperMessage((TextBlock("late update"),)),
                ]
            ),
            provider="deepseek-messages",
            max_tokens=10,
            supports_output_effort=True,
        )
    assert info.value.failure.code == "INVALID_REQUEST"


def test_duplicate_tool_call_ids_are_rejected() -> None:
    assistant = AssistantMessage(
        content=(
            ToolCallBlock("call-1", "search", "{}"),
            ToolCallBlock("call-1", "search", "{}"),
        ),
        source=ModelMessageSource("deepseek-messages", "deepseek-flash"),
    )
    with pytest.raises(LlmError) as info:
        serialize_request(
            options([UserMessage((TextBlock("hi"),)), assistant]),
            provider="deepseek-messages",
            max_tokens=10,
            supports_output_effort=True,
        )
    assert info.value.failure.code == "INVALID_REQUEST"


def test_developer_message_is_folded_into_system() -> None:
    body = serialize_request(
        options(
            [
                DeveloperMessage((TextBlock("developer"),)),
                UserMessage((TextBlock("hi"),)),
            ]
        ),
        provider="deepseek-messages",
        max_tokens=10,
        supports_output_effort=True,
    )
    assert body["system"] == "developer"


def test_invalid_history_tool_arguments_fail_instead_of_running_empty() -> None:
    assistant = AssistantMessage(
        content=(ToolCallBlock("call-1", "search", "not-json"),),
        source=ModelMessageSource("deepseek-messages", "deepseek-flash"),
    )
    with pytest.raises(LlmError) as info:
        serialize_request(
            options(
                [
                    UserMessage((TextBlock("hi"),)),
                    assistant,
                    ToolResultMessage("call-1", (TextBlock("result"),)),
                ]
            ),
            provider="deepseek-messages",
            max_tokens=10,
            supports_output_effort=True,
        )
    assert info.value.failure.code == "INVALID_REQUEST"
    assert "not valid JSON" in info.value.failure.message


def test_non_object_history_tool_arguments_are_rejected() -> None:
    assistant = AssistantMessage(
        content=(ToolCallBlock("call-1", "search", '["q"]'),),
        source=ModelMessageSource("deepseek-messages", "deepseek-flash"),
    )
    with pytest.raises(LlmError) as info:
        serialize_request(
            options(
                [
                    UserMessage((TextBlock("hi"),)),
                    assistant,
                    ToolResultMessage("call-1", (TextBlock("result"),)),
                ]
            ),
            provider="deepseek-messages",
            max_tokens=10,
            supports_output_effort=True,
        )
    assert info.value.failure.code == "INVALID_REQUEST"
    assert "must be a JSON object" in info.value.failure.message


def test_unspecified_effort_omits_temperature_and_thinking() -> None:
    body = serialize_request(
        options(
            [UserMessage((TextBlock("hi"),))],
            temperature=0.5,
        ),
        provider="deepseek-messages",
        max_tokens=10,
        supports_output_effort=True,
    )
    assert "thinking" not in body
    assert "temperature" not in body


def test_user_text_blocks_keep_their_boundaries() -> None:
    body = serialize_request(
        options(
            [
                UserMessage(
                    (TextBlock("first"), TextBlock(""), TextBlock("second")),
                )
            ]
        ),
        provider="deepseek-messages",
        max_tokens=10,
        supports_output_effort=True,
    )
    assert body["messages"][0]["content"] == [
        {"type": "text", "text": "first"},
        {"type": "text", "text": "second"},
    ]


def test_system_text_blocks_join_with_blank_line() -> None:
    body = serialize_request(
        options(
            [
                SystemMessage((TextBlock("first"), TextBlock("second"))),
                UserMessage((TextBlock("hi"),)),
            ]
        ),
        provider="deepseek-messages",
        max_tokens=10,
        supports_output_effort=True,
    )
    assert body["system"] == "first\n\nsecond"


def test_deferred_tool_is_rejected() -> None:
    with pytest.raises(LlmError) as info:
        serialize_request(
            options(
                [UserMessage((TextBlock("hi"),))],
                tools=(
                    ToolSchema(
                        "search",
                        "find",
                        {"type": "object"},
                        defer_loading=True,
                    ),
                ),
            ),
            provider="deepseek-messages",
            max_tokens=10,
            supports_output_effort=True,
        )
    assert info.value.failure.code == "INVALID_REQUEST"


def test_empty_tool_tuple_omits_tools() -> None:
    body = serialize_request(
        options([UserMessage((TextBlock("hi"),))], tools=()),
        provider="deepseek-messages",
        max_tokens=10,
        supports_output_effort=True,
    )
    assert "tools" not in body


def test_unsupported_effort_is_rejected() -> None:
    with pytest.raises(LlmError) as info:
        serialize_request(
            options(
                [UserMessage((TextBlock("hi"),))],
                reasoning_effort="medium",
            ),
            provider="deepseek-messages",
            max_tokens=10,
            supports_output_effort=True,
        )
    assert info.value.failure.code == "UNSUPPORTED_REASONING_EFFORT"


def test_request_contains_no_done_marker_and_stream_true() -> None:
    body = serialize_request(
        options([UserMessage((TextBlock("hi"),))]),
        provider="deepseek-messages",
        max_tokens=10,
        supports_output_effort=True,
    )
    assert body["stream"] is True
    assert "done" not in json.dumps(body).lower()
