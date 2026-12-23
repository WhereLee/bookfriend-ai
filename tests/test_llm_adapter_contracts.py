from __future__ import annotations

import json
from typing import Any, Iterator, Mapping

from bookfriend.harness.llm.adapters import (
    AnthropicMessagesAdapter,
    AnthropicMessagesConfig,
    OpenAIChatAdapter,
    OpenAIResponsesAdapter,
)
from bookfriend.harness.llm.config import LlmModelConfig, LlmProviderConfig
from bookfriend.harness.llm.transport import HttpRequest
from bookfriend.harness.llm.types import (
    BlockEnd,
    FinishChunk,
    GenerateOptions,
    TextBlock,
    TextDelta,
    ToolCallBlock,
    ToolCallDelta,
    ToolSchema,
    UsageChunk,
    UserMessage,
)


class _Response:
    def __init__(self, chunks: list[bytes], status: int = 200) -> None:
        self.status = status
        self.headers: Mapping[str, str] = {"content-type": "text/event-stream"}
        self._chunks = chunks
        self.closed = False

    def iter_bytes(self) -> Iterator[bytes]:
        yield from self._chunks

    def close(self) -> None:
        self.closed = True


class _Transport:
    def __init__(self, payload: bytes, *, status: int = 200) -> None:
        self.requests: list[HttpRequest] = []
        self.response = _Response([payload[i : i + 7] for i in range(0, len(payload), 7)], status)

    def open(self, request: HttpRequest, cancel: Any) -> _Response:
        self.requests.append(request)
        return self.response


def _sse(*events: dict[str, Any]) -> bytes:
    body = "".join(
        "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
        for event in events
    )
    return (body + "data: [DONE]\n\n").encode("utf-8")


def _options() -> GenerateOptions:
    return GenerateOptions(
        provider="p",
        model="m",
        messages=(UserMessage(content=(TextBlock("hi"),)),),
    )


def _config() -> LlmProviderConfig:
    return LlmProviderConfig(
        provider="p",
        display_name="P",
        base_url="http://fake.invalid/v1",
        api_key="key",
        models=(LlmModelConfig(id="m", name="m"),),
    )


def _collect(adapter: Any) -> tuple[str, list[str], Any]:
    chunks = list(adapter.stream(_options()))
    text = "".join(chunk.text for chunk in chunks if isinstance(chunk, TextDelta))
    finishes = [chunk.reason.kind for chunk in chunks if isinstance(chunk, FinishChunk)]
    usage = next(chunk.usage for chunk in chunks if isinstance(chunk, UsageChunk))
    return text, finishes, usage


def _assert_usage(usage: Any) -> None:
    assert usage.input_tokens == 3
    assert usage.output_tokens == 2
    assert usage.total_tokens == 5


def test_chat_responses_and_messages_adapters_share_text_usage_contract() -> None:
    chat_transport = _Transport(
        _sse(
            {"choices": [{"delta": {"content": "hello"}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            {
                "choices": [],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            },
        )
    )
    chat = OpenAIChatAdapter(_config(), transport=chat_transport)
    text, finishes, usage = _collect(chat)
    assert (text, finishes) == ("hello", ["stop"])
    _assert_usage(usage)
    assert json.loads(chat_transport.requests[0].body)["stream"] is True
    assert chat_transport.response.closed is True

    responses_transport = _Transport(
        _sse(
            {
                "type": "response.output_item.added",
                "output_index": 0,
                "item": {"id": "msg_1", "type": "message", "content": []},
            },
            {
                "type": "response.output_text.delta",
                "output_index": 0,
                "item_id": "msg_1",
                "delta": "hello",
            },
            {
                "type": "response.output_item.done",
                "output_index": 0,
                "item": {
                    "id": "msg_1",
                    "type": "message",
                    "content": [{"type": "output_text", "text": "hello"}],
                },
            },
            {
                "type": "response.completed",
                "response": {
                    "status": "completed",
                    "usage": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5},
                },
            },
        )
    )
    responses = OpenAIResponsesAdapter(_config(), transport=responses_transport)
    text, finishes, usage = _collect(responses)
    assert (text, finishes) == ("hello", ["stop"])
    _assert_usage(usage)
    assert json.loads(responses_transport.requests[0].body)["stream"] is True
    assert responses_transport.response.closed is True

    messages_transport = _Transport(
        _sse(
            {
                "type": "message_start",
                "message": {
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "content": [],
                    "usage": {"input_tokens": 3, "output_tokens": 0},
                },
            },
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "hello"},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn"},
                "usage": {"output_tokens": 2},
            },
            {"type": "message_stop"},
        )
    )
    messages_config = AnthropicMessagesConfig(
        provider="p",
        display_name="P",
        messages_base_url="http://fake.invalid/v1",
        api_key="key",
        models=(LlmModelConfig(id="m", name="m"),),
    )
    messages = AnthropicMessagesAdapter(messages_config, transport=messages_transport)
    text, finishes, usage = _collect(messages)
    assert (text, finishes) == ("hello", ["stop"])
    _assert_usage(usage)
    assert json.loads(messages_transport.requests[0].body)["stream"] is True
    assert messages_transport.response.closed is True


def _tool_options() -> GenerateOptions:
    return GenerateOptions(
        provider="p",
        model="m",
        messages=(UserMessage(content=(TextBlock("hi"),)),),
        tools=(
            ToolSchema(
                name="echo",
                description="echo tool",
                parameters={
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                },
            ),
        ),
    )


def _collect_tool_call(adapter: Any) -> tuple[Any, list[str], Any]:
    chunks = list(adapter.stream(_tool_options()))
    block_end = next(
        chunk.block
        for chunk in chunks
        if isinstance(chunk, BlockEnd) and isinstance(chunk.block, ToolCallBlock)
    )
    deltas = [chunk for chunk in chunks if isinstance(chunk, ToolCallDelta)]
    finishes = [chunk.reason.kind for chunk in chunks if isinstance(chunk, FinishChunk)]
    usage = next(chunk.usage for chunk in chunks if isinstance(chunk, UsageChunk))
    assert deltas and "".join(chunk.arguments_delta for chunk in deltas) == '{"text":"hi"}'
    return block_end, finishes, usage


def test_three_adapters_share_tool_call_contract() -> None:
    chat = OpenAIChatAdapter(
        _config(),
        transport=_Transport(
            _sse(
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "c1",
                                        "type": "function",
                                        "function": {
                                            "name": "echo",
                                            "arguments": '{"text":',
                                        },
                                    }
                                ]
                            }
                        }
                    ]
                },
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "function": {"arguments": '"hi"}'},
                                    }
                                ]
                            }
                        }
                    ]
                },
                {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
                {
                    "choices": [],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
                },
            )
        ),
    )
    block, finishes, usage = _collect_tool_call(chat)
    assert (block.id, block.name) == ("c1", "echo")
    assert finishes == ["tool-calls"]
    _assert_usage(usage)

    responses = OpenAIResponsesAdapter(
        _config(),
        transport=_Transport(
            _sse(
                {
                    "type": "response.output_item.added",
                    "output_index": 0,
                    "item": {
                        "id": "fc1",
                        "type": "function_call",
                        "call_id": "c1",
                        "name": "echo",
                        "arguments": "",
                    },
                },
                {
                    "type": "response.function_call_arguments.delta",
                    "output_index": 0,
                    "item_id": "fc1",
                    "delta": '{"text":"hi"}',
                },
                {
                    "type": "response.output_item.done",
                    "output_index": 0,
                    "item": {
                        "id": "fc1",
                        "type": "function_call",
                        "call_id": "c1",
                        "name": "echo",
                        "arguments": '{"text":"hi"}',
                    },
                },
                {
                    "type": "response.completed",
                    "response": {
                        "status": "completed",
                        "usage": {
                            "input_tokens": 3,
                            "output_tokens": 2,
                            "total_tokens": 5,
                        },
                    },
                },
            )
        ),
    )
    block, finishes, usage = _collect_tool_call(responses)
    assert (block.id, block.name) == ("c1", "echo")
    assert finishes == ["tool-calls"]
    _assert_usage(usage)

    messages = AnthropicMessagesAdapter(
        AnthropicMessagesConfig(
            provider="p",
            display_name="P",
            messages_base_url="http://fake.invalid/v1",
            api_key="key",
            models=(LlmModelConfig(id="m", name="m"),),
        ),
        transport=_Transport(
            _sse(
                {
                    "type": "message_start",
                    "message": {
                        "id": "msg_1",
                        "type": "message",
                        "role": "assistant",
                        "content": [],
                        "usage": {"input_tokens": 3, "output_tokens": 0},
                    },
                },
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {
                        "type": "tool_use",
                        "id": "c1",
                        "name": "echo",
                        "input": {},
                    },
                },
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {
                        "type": "input_json_delta",
                        "partial_json": '{"text":"hi"}',
                    },
                },
                {"type": "content_block_stop", "index": 0},
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "tool_use"},
                    "usage": {"output_tokens": 2},
                },
                {"type": "message_stop"},
            )
        ),
    )
    block, finishes, usage = _collect_tool_call(messages)
    assert (block.id, block.name) == ("c1", "echo")
    assert finishes == ["tool-calls"]
    _assert_usage(usage)
