from __future__ import annotations

import json

import pytest

from bookfriend.harness.llm import (
    AssistantMessage,
    AttemptEnd,
    AttemptRun,
    AttemptStart,
    FinishChunk,
    GenerateOptions,
    LlmError,
    LlmRuntime,
    ModelMessageSource,
    RetryExecutor,
    RetryPolicy,
    RetryState,
    Stop,
    TextBlock,
    ToolCallBlock,
    ToolResultMessage,
    UserMessage,
)
from bookfriend.harness.llm.adapters import (
    AnthropicMessagesAdapter,
    AnthropicMessagesConfig,
)
from bookfriend.harness.llm.cancel import CancelToken
from bookfriend.harness.llm.config import LlmModelConfig
from bookfriend.harness.llm.transport import HttpRequest, HttpResponse, TransportError
from bookfriend.harness.llm.types import ReasoningEffort


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200):
        self.status = status
        self.headers = {"content-type": "text/event-stream"}
        self._body = body
        self.closed = False

    def iter_bytes(self):
        for index in range(0, len(self._body), 5):
            yield self._body[index : index + 5]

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


def sse(*payloads: dict) -> bytes:
    return b"".join(
        b"data: " + json.dumps(payload, ensure_ascii=False).encode() + b"\n\n"
        for payload in payloads
    )


def text_stream() -> bytes:
    return sse(
        {
            "type": "message_start",
            "message": {"usage": {"input_tokens": 3, "output_tokens": 0}},
        },
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "ok"},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"input_tokens": 3, "output_tokens": 1},
        },
        {"type": "message_stop"},
    )


class FailingTransport:
    def __init__(self, error: TransportError):
        self.error = error
        self.requests: list[HttpRequest] = []

    def open(self, request: HttpRequest, cancel: CancelToken) -> HttpResponse:
        self.requests.append(request)
        raise self.error


EFFORTS = tuple(
    ReasoningEffort(effort, effort.title()) for effort in ("off", "low", "high", "max")
)


def config(
    provider: str = "deepseek-messages",
    *,
    base: str = "https://api.deepseek.com/anthropic",
    auth_style: str = "bearer",
    supports_output_effort: bool = True,
) -> AnthropicMessagesConfig:
    return AnthropicMessagesConfig(
        provider=provider,
        display_name="Provider",
        messages_base_url=base,
        api_key="key",
        auth_style=auth_style,
        supports_output_effort=supports_output_effort,
        models=(
            LlmModelConfig(
                "deepseek-flash",
                "DeepSeek Flash",
                context_window=1000,
                reasoning_efforts=EFFORTS,
            ),
            LlmModelConfig(
                "mimo-v2.6-flash",
                "MiMo Flash",
                context_window=1000,
                reasoning_efforts=EFFORTS,
            ),
        ),
    )


def options(provider: str = "deepseek-messages", model: str = "deepseek-flash"):
    return GenerateOptions(
        provider=provider,
        model=model,
        messages=(UserMessage((TextBlock("hi"),)),),
        reasoning_effort="off",
    )


def test_deepseek_endpoint_auth_and_body() -> None:
    transport = FakeTransport(text_stream())
    adapter = AnthropicMessagesAdapter(config(), transport)
    chunks = list(adapter.stream(options()))
    assert isinstance(chunks[-1], FinishChunk)
    request = transport.requests[0]
    assert request.url == "https://api.deepseek.com/anthropic/v1/messages"
    assert request.headers["Authorization"] == "Bearer key"
    assert request.headers["anthropic-version"] == "2023-06-01"
    body = json.loads(request.body)
    assert body["model"] == "deepseek-flash"
    assert body["thinking"] == {"type": "disabled"}
    assert body["stream"] is True


def test_mimo_token_plan_endpoint_and_no_output_effort() -> None:
    transport = FakeTransport(text_stream())
    adapter = AnthropicMessagesAdapter(
        config(
            "mimo-messages",
            base="https://token-plan-cn.xiaomimimo.com/anthropic",
            supports_output_effort=False,
        ),
        transport,
    )
    list(adapter.stream(options("mimo-messages", "mimo-v2.6-flash")))
    request = transport.requests[0]
    assert request.url == (
        "https://token-plan-cn.xiaomimimo.com/anthropic/v1/messages"
    )
    body = json.loads(request.body)
    assert "output_config" not in body


def test_auth_styles() -> None:
    for style, header in (
        ("x-api-key", "x-api-key"),
        ("api-key", "api-key"),
    ):
        transport = FakeTransport(text_stream())
        adapter = AnthropicMessagesAdapter(config(auth_style=style), transport)
        list(adapter.stream(options()))
        assert transport.requests[0].headers[header] == "key"


def test_full_v1_or_messages_base_is_not_duplicated() -> None:
    for base, expected in (
        ("https://api.deepseek.com/anthropic/v1", "https://api.deepseek.com/anthropic/v1/messages"),
        ("https://api.deepseek.com/anthropic/v1/messages", "https://api.deepseek.com/anthropic/v1/messages"),
    ):
        transport = FakeTransport(text_stream())
        adapter = AnthropicMessagesAdapter(config(base=base), transport)
        list(adapter.stream(options()))
        assert transport.requests[0].url == expected


def test_http_error_is_classified() -> None:
    transport = FakeTransport(
        b'{"error":{"type":"rate_limit_error","message":"slow"}}',
        status=429,
    )
    adapter = AnthropicMessagesAdapter(config(), transport)
    with pytest.raises(LlmError) as info:
        list(adapter.stream(options()))
    assert info.value.failure.code == "RATE_LIMIT"


def test_missing_credential_fails_before_request() -> None:
    cfg = AnthropicMessagesConfig(
        provider="p",
        display_name="P",
        messages_base_url="https://example.test/anthropic",
        api_key="",
    )
    transport = FakeTransport(b"")
    with pytest.raises(LlmError) as info:
        list(AnthropicMessagesAdapter(cfg, transport).stream(options("p", "m")))
    assert info.value.failure.code == "MISSING_CREDENTIAL"
    assert transport.requests == []


def test_transport_timeout_is_classified() -> None:
    adapter = AnthropicMessagesAdapter(
        config(),
        FailingTransport(TransportError("timeout", "timeout")),
    )
    with pytest.raises(LlmError) as info:
        list(adapter.stream(options()))
    assert info.value.failure.code == "TIMEOUT"


def test_transport_cancel_is_classified() -> None:
    adapter = AnthropicMessagesAdapter(
        config(),
        FailingTransport(TransportError("cancelled", "cancelled")),
    )
    with pytest.raises(LlmError) as info:
        list(adapter.stream(options()))
    assert info.value.failure.code == "ABORTED"


def test_adapter_rejects_a_different_provider_name() -> None:
    transport = FakeTransport(text_stream())
    adapter = AnthropicMessagesAdapter(config(), transport)
    with pytest.raises(LlmError) as info:
        list(adapter.stream(options("other-provider")))
    assert info.value.failure.code == "INVALID_REQUEST"
    assert transport.requests == []


def test_whitespace_api_key_is_missing() -> None:
    cfg = AnthropicMessagesConfig(
        provider="p",
        display_name="P",
        messages_base_url="https://example.test/anthropic",
        api_key="   ",
    )
    transport = FakeTransport(b"")
    with pytest.raises(LlmError) as info:
        list(AnthropicMessagesAdapter(cfg, transport).stream(options("p", "m")))
    assert info.value.failure.code == "MISSING_CREDENTIAL"
    assert transport.requests == []


def test_credential_check_ignores_empty_header_values() -> None:
    cfg = AnthropicMessagesConfig(
        provider="p",
        display_name="P",
        messages_base_url="https://example.test/anthropic",
        api_key="",
        headers={"authorization": "   "},
    )
    transport = FakeTransport(b"")
    with pytest.raises(LlmError) as info:
        list(AnthropicMessagesAdapter(cfg, transport).stream(options("p", "m")))
    assert info.value.failure.code == "MISSING_CREDENTIAL"
    assert transport.requests == []


def test_runtime_streams_through_messages_adapter() -> None:
    transport = FakeTransport(text_stream())
    runtime = LlmRuntime()
    runtime.register_adapter(
        ["deepseek-messages"],
        AnthropicMessagesAdapter(config(), transport),
    )
    chunks = list(runtime.stream(options()))
    finish = chunks[-1]
    assert isinstance(finish, FinishChunk)
    assert finish.reason == Stop()
    assert len(transport.requests) == 1
    request = transport.requests[0]
    assert request.url == "https://api.deepseek.com/anthropic/v1/messages"
    assert json.loads(request.body)["model"] == "deepseek-flash"


def test_invalid_history_tool_arguments_are_not_retried() -> None:
    bad_assistant = AssistantMessage(
        content=(ToolCallBlock("call-1", "search", "not-json"),),
        source=ModelMessageSource("deepseek-messages", "deepseek-flash"),
    )
    bad_options = GenerateOptions(
        provider="deepseek-messages",
        model="deepseek-flash",
        messages=(
            UserMessage((TextBlock("hi"),)),
            bad_assistant,
            ToolResultMessage("call-1", (TextBlock("result"),)),
        ),
        reasoning_effort="off",
    )
    transport = FakeTransport(text_stream())
    adapter = AnthropicMessagesAdapter(config(), transport)
    frames = list(
        RetryExecutor().stream(
            lambda _state: AttemptRun(
                "deepseek-messages",
                "deepseek-flash",
                adapter.stream(bad_options),
            ),
            RetryPolicy(
                max_retries=3,
                initial_delay_ms=1,
                max_delay_ms=2,
                jitter_ratio=0.0,
            ),
            RetryState(),
            CancelToken(),
            provider="deepseek-messages",
            model="deepseek-flash",
        )
    )
    assert transport.requests == []
    assert sum(isinstance(frame, AttemptStart) for frame in frames) == 1
    endings = [frame for frame in frames if isinstance(frame, AttemptEnd)]
    assert len(endings) == 1
    outcome = endings[0].outcome
    assert outcome.failure.code == "INVALID_REQUEST"
    assert "not valid JSON" in outcome.failure.message
