from __future__ import annotations

import json

import pytest

from bookfriend.harness.llm import (
    BlockEnd,
    BlockStart,
    GenerateOptions,
    LlmError,
    LlmRuntime,
    ReasoningDelta,
    TextBlock,
    TextDelta,
    ToolCallBlock,
    ToolCallDelta,
    UserMessage,
    UsageChunk,
)
from bookfriend.harness.llm.adapters import OpenAIChatAdapter, OpenAIResponsesAdapter
from bookfriend.harness.llm.cancel import CancelToken
from bookfriend.harness.llm.config import LlmProviderConfig
from bookfriend.harness.llm.transport import HttpRequest, HttpResponse


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200):
        self.status = status
        self.headers = {"content-type": "text/event-stream"}
        self._body = body
        self.closed = False

    def iter_bytes(self):
        for index in range(0, len(self._body), 3):
            yield self._body[index : index + 3]

    def close(self) -> None:
        self.closed = True


class FakeTransport:
    def __init__(self, body: bytes, status: int = 200):
        self.body = body
        self.status = status
        self.requests: list[HttpRequest] = []

    def open(self, request: HttpRequest, cancel: CancelToken) -> HttpResponse:
        self.requests.append(request)
        return FakeResponse(self.body, self.status)


def config(provider: str = "p") -> LlmProviderConfig:
    return LlmProviderConfig(
        provider=provider,
        display_name="Provider",
        base_url="https://example.test/v1",
        api_key="key",
        models=(),
    )


def options(provider: str = "p") -> GenerateOptions:
    return GenerateOptions(
        provider=provider,
        model="m",
        messages=(UserMessage((TextBlock("hi"),)),),
    )


def sse(*events: dict) -> bytes:
    return b"".join(
        b"data: " + json.dumps(event, ensure_ascii=False).encode() + b"\n\n"
        for event in events
    ) + b"data: [DONE]\n\n"


def test_responses_adapter_emits_text_reasoning_and_usage() -> None:
    body = sse(
        {
            "type": "response.output_item.added",
            "output_index": 0,
            "item": {"type": "message", "id": "m1", "content": []},
        },
        {"type": "response.output_text.delta", "output_index": 0, "delta": "你"},
        {"type": "response.output_text.delta", "output_index": 0, "delta": "好"},
        {
            "type": "response.output_item.done",
            "output_index": 0,
            "item": {
                "type": "message",
                "id": "m1",
                "content": [{"type": "output_text", "text": "你好"}],
            },
        },
        {
            "type": "response.output_item.added",
            "output_index": 1,
            "item": {"type": "reasoning", "id": "r1", "summary": []},
        },
        {
            "type": "response.reasoning_summary_text.delta",
            "output_index": 1,
            "delta": "想",
        },
        {
            "type": "response.output_item.done",
            "output_index": 1,
            "item": {"type": "reasoning", "id": "r1", "summary": [{"text": "想"}]},
        },
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "usage": {
                    "input_tokens": 10,
                    "output_tokens": 2,
                    "total_tokens": 12,
                },
            },
        },
    )
    adapter = OpenAIResponsesAdapter(config(), FakeTransport(body))
    chunks = list(adapter.stream(options()))
    types = [type(chunk).__name__ for chunk in chunks]
    assert types == [
        "BlockStart",
        "TextDelta",
        "TextDelta",
        "BlockEnd",
        "BlockStart",
        "ReasoningDelta",
        "BlockEnd",
        "UsageChunk",
        "FinishChunk",
    ]
    assert chunks[0] == BlockStart(index=0, block_type="text")
    assert chunks[1] == TextDelta(index=0, text="你")
    assert chunks[3] == BlockEnd(index=0, block=TextBlock("你好"))
    assert chunks[5] == ReasoningDelta(index=1, text="想")
    assert isinstance(chunks[7], UsageChunk)
    assert chunks[7].usage.input_tokens == 10
    assert chunks[8].reason.kind == "stop"


def test_responses_adapter_tool_call_and_finish() -> None:
    body = sse(
        {
            "type": "response.output_item.added",
            "output_index": 0,
            "item": {
                "type": "function_call",
                "id": "f1",
                "call_id": "call-1",
                "name": "search",
                "arguments": "",
            },
        },
        {
            "type": "response.function_call_arguments.delta",
            "output_index": 0,
            "delta": '{"q":"x"}',
        },
        {
            "type": "response.output_item.done",
            "output_index": 0,
            "item": {
                "type": "function_call",
                "id": "f1",
                "call_id": "call-1",
                "name": "search",
                "arguments": '{"q":"x"}',
            },
        },
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        },
    )
    chunks = list(OpenAIResponsesAdapter(config(), FakeTransport(body)).stream(options()))
    assert any(isinstance(chunk, ToolCallDelta) for chunk in chunks)
    assert chunks[-1].reason.kind == "tool-calls"


def test_adapters_require_a_credential() -> None:
    empty = LlmProviderConfig(
        provider="p",
        display_name="P",
        base_url="https://example.test/v1",
        api_key="",
    )
    with pytest.raises(LlmError) as info:
        list(OpenAIResponsesAdapter(empty, FakeTransport(b"")).stream(options()))
    assert info.value.failure.code == "MISSING_CREDENTIAL"
    with pytest.raises(LlmError) as info:
        list(OpenAIChatAdapter(empty, FakeTransport(b"")).stream(options()))
    assert info.value.failure.code == "MISSING_CREDENTIAL"


def test_responses_adapter_http_error_is_classified() -> None:
    body = b'{"error":{"type":"rate_limit_error","message":"slow down"}}'
    adapter = OpenAIResponsesAdapter(config(), FakeTransport(body, status=429))
    with pytest.raises(LlmError) as info:
        list(adapter.stream(options()))
    assert info.value.failure.code == "RATE_LIMIT"
    assert info.value.failure.status == 429


def test_responses_adapter_empty_response() -> None:
    body = sse(
        {
            "type": "response.completed",
            "response": {"status": "completed", "usage": {"input_tokens": 1, "output_tokens": 0}},
        }
    )
    with pytest.raises(LlmError) as info:
        list(OpenAIResponsesAdapter(config(), FakeTransport(body)).stream(options()))
    assert info.value.failure.code == "EMPTY_RESPONSE"


def test_runtime_streams_through_a_real_adapter() -> None:
    body = sse(
        {
            "type": "response.output_item.added",
            "output_index": 0,
            "item": {"type": "message", "id": "m1", "content": []},
        },
        {
            "type": "response.output_text.delta",
            "output_index": 0,
            "delta": "ok",
        },
        {
            "type": "response.output_item.done",
            "output_index": 0,
            "item": {
                "type": "message",
                "id": "m1",
                "content": [{"type": "output_text", "text": "ok"}],
            },
        },
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        },
    )
    runtime = LlmRuntime()
    runtime.register_adapter(
        ["p"],
        OpenAIResponsesAdapter(config(), FakeTransport(body)),
    )
    chunks = list(runtime.stream(options()))
    assert [type(chunk).__name__ for chunk in chunks] == [
        "BlockStart",
        "TextDelta",
        "BlockEnd",
        "UsageChunk",
        "FinishChunk",
    ]


def test_chat_usage_stream_option_is_configurable() -> None:
    body = sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})
    transport = FakeTransport(body)
    cfg = LlmProviderConfig(
        provider="p",
        display_name="P",
        base_url="https://example.test/v1",
        api_key="k",
        include_usage=False,
    )
    list(OpenAIChatAdapter(cfg, transport).stream(options()))
    payload = json.loads(transport.requests[0].body)
    assert "stream_options" not in payload


def test_chat_adapter_emits_text_tool_and_usage() -> None:
    body = sse(
        {"choices": [{"delta": {"reasoning_content": "想"}}]},
        {"choices": [{"delta": {"content": "你"}}]},
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call-1",
                                "function": {
                                    "name": "search",
                                    "arguments": '{"q":',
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
                            {"index": 0, "function": {"arguments": '"x"}'}}
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ]
        },
        {
            "choices": [],
            "usage": {
                "prompt_tokens": 10,
                "completion_tokens": 3,
                "total_tokens": 13,
            },
        },
    )
    chunks = list(OpenAIChatAdapter(config(), FakeTransport(body)).stream(options()))
    assert any(isinstance(chunk, ReasoningDelta) for chunk in chunks)
    assert any(isinstance(chunk, TextDelta) for chunk in chunks)
    assert any(isinstance(chunk, ToolCallDelta) for chunk in chunks)
    assert isinstance(chunks[-2], UsageChunk)
    assert chunks[-1].reason.kind == "tool-calls"


def test_chat_adapter_merges_interleaved_tool_calls_by_call_id() -> None:
    def fragment(index: int, call_id: str | None, **function: str) -> dict:
        payload: dict = {"index": index}
        if call_id is not None:
            payload["id"] = call_id
        payload["function"] = function
        return {"choices": [{"delta": {"tool_calls": [payload]}}]}

    body = sse(
        fragment(0, "call-1", name="search", arguments='{"q":'),
        fragment(0, "call-2", name="read", arguments='{"c":'),
        fragment(0, "call-1", arguments='"x"}'),
        fragment(0, "call-2", arguments="1}"),
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    )
    chunks = list(OpenAIChatAdapter(config(), FakeTransport(body)).stream(options()))
    ends = [chunk.block for chunk in chunks if isinstance(chunk, BlockEnd)]
    calls = [block for block in ends if isinstance(block, ToolCallBlock)]
    assert [(call.id, call.name, call.arguments) for call in calls] == [
        ("call-1", "search", '{"q":"x"}'),
        ("call-2", "read", '{"c":1}'),
    ]


def test_chat_adapter_empty_response() -> None:
    body = sse({"choices": [{"delta": {}, "finish_reason": "stop"}]})
    with pytest.raises(LlmError) as info:
        list(OpenAIChatAdapter(config(), FakeTransport(body)).stream(options()))
    assert info.value.failure.code == "EMPTY_RESPONSE"


def test_chat_adapter_requires_done_or_finish() -> None:
    body = b'data: {"choices":[{"delta":{"content":"a"}}]}\n\n'
    with pytest.raises(LlmError) as info:
        list(OpenAIChatAdapter(config(), FakeTransport(body)).stream(options()))
    assert info.value.failure.code == "STREAM_CLOSED"


def test_chat_content_filter_reports_usage_before_raising() -> None:
    body = sse(
        {
            "choices": [
                {
                    "delta": {},
                    "finish_reason": "content_filter",
                }
            ],
            "usage": {
                "prompt_tokens": 5,
                "completion_tokens": 1,
            },
        },
    )
    stream = OpenAIChatAdapter(config(), FakeTransport(body)).stream(options())
    first = next(stream)
    assert isinstance(first, UsageChunk)
    assert first.usage.total_tokens == 6
    with pytest.raises(LlmError) as info:
        next(stream)
    assert info.value.failure.code == "CONTENT_REFUSED"


def test_chat_adapter_rejects_a_nameless_tool_call() -> None:
    body = sse(
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call-1",
                                "function": {"arguments": "{}"},
                            }
                        ]
                    }
                }
            ]
        },
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    )
    with pytest.raises(LlmError) as info:
        list(OpenAIChatAdapter(config(), FakeTransport(body)).stream(options()))
    assert info.value.failure.code == "MALFORMED_RESPONSE"


def test_chat_adapter_rejects_bad_tool_arguments_after_usage() -> None:
    body = sse(
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call-1",
                                "function": {"name": "search", "arguments": "not-json"},
                            }
                        ]
                    }
                }
            ]
        },
        {
            "choices": [{"delta": {}, "finish_reason": "tool_calls"}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 2},
        },
    )
    stream = OpenAIChatAdapter(config(), FakeTransport(body)).stream(options())
    seen_usage = False
    with pytest.raises(LlmError) as info:
        for chunk in stream:
            if isinstance(chunk, UsageChunk):
                seen_usage = True
    assert seen_usage
    assert info.value.failure.code == "INVALID_TOOL_ARGUMENTS"


def test_responses_adapter_incomplete_max_tokens() -> None:
    body = sse(
        {
            "type": "response.output_item.added",
            "output_index": 0,
            "item": {"type": "message", "id": "m1", "content": []},
        },
        {
            "type": "response.output_text.delta",
            "output_index": 0,
            "delta": "partial",
        },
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
            "type": "response.incomplete",
            "response": {
                "status": "incomplete",
                "incomplete_details": {"reason": "max_output_tokens"},
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        },
    )
    chunks = list(
        OpenAIResponsesAdapter(config(), FakeTransport(body)).stream(options())
    )
    assert chunks[-1].reason.kind == "max-tokens"


def test_responses_adapter_unsupported_incomplete_reason() -> None:
    body = sse(
        {
            "type": "response.incomplete",
            "response": {
                "status": "incomplete",
                "incomplete_details": {"reason": "something_else"},
                "usage": {"input_tokens": 1, "output_tokens": 0},
            },
        },
    )
    with pytest.raises(LlmError) as info:
        list(OpenAIResponsesAdapter(config(), FakeTransport(body)).stream(options()))
    assert info.value.failure.code == "INVALID_RESPONSE"


def test_responses_adapter_content_filter_is_refused() -> None:
    body = sse(
        {
            "type": "response.incomplete",
            "response": {
                "status": "incomplete",
                "incomplete_details": {"reason": "content_filter"},
                "usage": {"input_tokens": 1, "output_tokens": 0},
            },
        },
    )
    with pytest.raises(LlmError) as info:
        list(OpenAIResponsesAdapter(config(), FakeTransport(body)).stream(options()))
    assert info.value.failure.code == "CONTENT_REFUSED"


def test_responses_adapter_failed_event_is_classified() -> None:
    body = sse(
        {
            "type": "response.failed",
            "response": {
                "error": {
                    "type": "server_error",
                    "message": "upstream failed",
                }
            },
        },
    )
    with pytest.raises(LlmError) as info:
        list(OpenAIResponsesAdapter(config(), FakeTransport(body)).stream(options()))
    assert info.value.failure.code == "SERVER"
