
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from .adapters import OpenAIChatAdapter, OpenAIResponsesAdapter
from .config import LlmProviderConfig
from .errors import (
    ABORTED,
    CONTENT_REFUSED,
    CONTEXT_WINDOW_EXCEEDED,
    INVALID_RESPONSE,
    LlmError,
)
from .runtime import LlmRuntime
from .types import (
    Aborted,
    AssistantMessage,
    Error,
    GenerateOptions,
    ModelMessageSource,
    ReasoningBlock,
    ReasoningDelta,
    RequestMessage,
    SystemMessage,
    TextBlock,
    TextDelta,
    ToolCallBlock,
    ToolResultMessage,
    ToolSchema,
    UserMessage,
)
from .assembler import BlockAssembler
from .fallback import Route, RoutePlan
from .protocols import (
    CHAT_COMPLETIONS,
    RESPONSES,
    ProtocolSelection,
    protocol_route_id,
    select_protocols,
)

class _Provider(Protocol):
    name: str
    base_url: str
    api_key: str
    timeout: float
    stream_timeout: float | None
    max_output_tokens: int | None


class _Model(Protocol):
    model: str


class _CompatAbort(Exception):
    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


_COUNTERS: dict[str, int] = {
    "primary_attempts": 0,
    "primary_failures": 0,
    "fallback_attempts": 0,
    "fallback_success": 0,
    "fallback_failures": 0,
    "circuit_open": 0,
    "protocol_fallback_attempts": 0,
    "protocol_fallback_success": 0,
    "protocol_fallback_failures": 0,
    "protocol_fallback_skipped": 0,
}
_COUNTER_LOCK = threading.Lock()

_PROTOCOL_FALLBACK_SKIP_CODES = frozenset(
    {ABORTED, CONTENT_REFUSED, CONTEXT_WINDOW_EXCEEDED}
)


def _inc_counter(name: str, amount: int = 1) -> None:
    with _COUNTER_LOCK:
        _COUNTERS[name] = _COUNTERS.get(name, 0) + amount


def llm_counters() -> dict[str, int]:
    with _COUNTER_LOCK:
        return dict(_COUNTERS)


def circuit_snapshot() -> dict[str, dict[str, Any]]:
    return {}


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass
class LLMResponse:
    content: str
    tool_calls: list[ToolCall]
    annotations: list[dict[str, Any]]
    prompt_tokens: int
    completion_tokens: int
    finish_reason: str
    usage: dict[str, Any] = field(default_factory=dict)
    latency_ms: int = 0
    reasoning_tokens: int = 0
    cached_tokens: int = 0
    reasoning: str = ""


def _provider_config(provider: _Provider) -> LlmProviderConfig:
    return LlmProviderConfig(
        provider=provider.name,
        display_name=provider.name,
        base_url=provider.base_url,
        api_key=provider.api_key,
        request_timeout_s=provider.timeout,
        stream_idle_timeout_s=provider.stream_timeout or provider.timeout,
        max_output_tokens=provider.max_output_tokens,
        headers={"api-key": provider.api_key} if provider.name == "mimo" else {},
    )


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif isinstance(item, str):
                parts.append(item)
        return "".join(parts)
    return "" if content is None else str(content)


def _tool_schemas(tools: list[dict[str, Any]] | None) -> tuple[ToolSchema, ...] | None:
    if not tools:
        return None
    out: list[ToolSchema] = []
    for item in tools:
        if not isinstance(item, dict) or item.get("type") != "function":
            continue
        function = item.get("function")
        if not isinstance(function, dict):
            continue
        name = function.get("name")
        if not isinstance(name, str) or not name:
            continue
        parameters = function.get("parameters")
        out.append(
            ToolSchema(
                name=name,
                description=str(function.get("description") or ""),
                parameters=parameters if isinstance(parameters, dict) else {},
            )
        )
    return tuple(out) or None


def _request_messages(
    messages: list[dict[str, Any]],
    *,
    provider: str,
    model: str,
) -> tuple[RequestMessage, ...]:
    out: list[RequestMessage] = []
    for message in messages:
        role = message.get("role")
        if role == "system":
            out.append(SystemMessage(content=(TextBlock(_text_of(message.get("content"))),)))
        elif role == "developer":
            out.append(SystemMessage(content=(TextBlock(_text_of(message.get("content"))),)))
        elif role == "user":
            out.append(UserMessage(content=(TextBlock(_text_of(message.get("content"))),)))
        elif role == "assistant":
            blocks: list[Any] = []
            reasoning = message.get("reasoning_content")
            if isinstance(reasoning, str) and reasoning:
                blocks.append(ReasoningBlock(reasoning))
            text = _text_of(message.get("content"))
            if text:
                blocks.append(TextBlock(text))
            for call in message.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                function = call.get("function") or {}
                name = function.get("name")
                if not isinstance(name, str) or not name:
                    continue
                blocks.append(
                    ToolCallBlock(
                        id=str(call.get("id") or ""),
                        name=name,
                        arguments=str(function.get("arguments") or "{}"),
                    )
                )
            if not blocks:
                continue
            out.append(
                AssistantMessage(
                    content=tuple(blocks),
                    source=ModelMessageSource(provider=provider, model=model),
                )
            )
        elif role == "tool":
            call_id = message.get("tool_call_id")
            if not isinstance(call_id, str) or not call_id:
                continue
            out.append(
                ToolResultMessage(
                    tool_call_id=call_id,
                    content=(TextBlock(_text_of(message.get("content"))),),
                    is_error=bool(message.get("is_error")),
                )
            )
    return tuple(out)


class _Client:

    def __init__(
        self,
        provider: _Provider,
        model: _Model,
        *,
        protocol: str | None = None,
        fallback: bool | None = None,
    ) -> None:
        self.provider = provider
        self.model = model
        self._protocol_override = protocol
        self._fallback_enabled = fallback is not False
        declared = tuple(
            getattr(
                provider,
                "protocols",
                (CHAT_COMPLETIONS, RESPONSES),
            )
        )
        self._available_protocols = tuple(
            name
            for name in (CHAT_COMPLETIONS, RESPONSES)
            if name in declared
        )
        self.protocol = CHAT_COMPLETIONS
        self.last_protocol = CHAT_COMPLETIONS
        self.last_fallback_reason = ""
        config = _provider_config(provider)
        self.runtime = LlmRuntime()
        self._response_id = protocol_route_id(provider.name, RESPONSES)
        self._chat_id = protocol_route_id(provider.name, CHAT_COMPLETIONS)
        self.runtime.register_adapter(
            [self._response_id], OpenAIResponsesAdapter(config)
        )
        self.runtime.register_adapter(
            [self._chat_id], OpenAIChatAdapter(config)
        )
        initial = self._select_protocols(frozenset())
        primary = initial.protocols[0] if initial.protocols else CHAT_COMPLETIONS
        self.protocol = primary
        self.last_protocol = primary
        self.route_plan = RoutePlan(
            routes=tuple(
                Route(
                    provider=protocol_route_id(provider.name, name),
                    model=model.model,
                )
                for name in initial.protocols
            )
            or (Route(provider=self._chat_id, model=model.model),)
        )

    def _select_protocols(
        self, required: frozenset[str]
    ) -> ProtocolSelection:
        environ: dict[str, str] | None = None
        if self._protocol_override is not None:
            environ = dict(os.environ)
            environ[f"{self.provider.name.upper()}_PROTOCOL"] = (
                self._protocol_override
            )
        supported = tuple(
            getattr(
                self.provider,
                "protocols",
                (CHAT_COMPLETIONS, RESPONSES),
            )
        )
        return select_protocols(
            self.provider.name,
            available=self._available_protocols,
            required=required,
            supported=supported,
            environ=environ,
        )

    def _options(
        self,
        messages: tuple[RequestMessage, ...],
        *,
        tools: tuple[ToolSchema, ...] | None,
        temperature: float | None,
        max_tokens: int | None,
        provider: str,
        extra_body: dict[str, Any] | None = None,
    ) -> GenerateOptions:
        return GenerateOptions(
            provider=provider,
            model=self.model.model,
            messages=messages,
            tools=tools,
            temperature=temperature,
            max_tokens=max_tokens,
            extra_body=extra_body,
        )

    def _collect(
        self,
        options: GenerateOptions,
        on_delta: Callable[[str], None] | None,
        *,
        on_reasoning: Callable[[str], None] | None = None,
        deadline: float | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> LLMResponse:
        assembler = BlockAssembler()
        started = time.monotonic()
        for chunk in self.runtime.stream(options):
            if cancel_check is not None and cancel_check():
                raise _CompatAbort("cancelled")
            if deadline is not None and time.monotonic() > deadline:
                raise _CompatAbort("deadline")
            assembler.push(chunk)
            if on_delta is not None and isinstance(chunk, TextDelta):
                on_delta(chunk.text)
            if on_reasoning is not None and isinstance(chunk, ReasoningDelta):
                on_reasoning(chunk.text)
        usage = assembler.usage
        tool_calls = [
            ToolCall(id=block.id, name=block.name, arguments=block.arguments)
            for block in assembler.blocks()
            if isinstance(block, ToolCallBlock)
        ]
        text = "".join(
            block.text for block in assembler.blocks() if isinstance(block, TextBlock)
        )
        reasoning = "".join(
            block.text
            for block in assembler.blocks()
            if getattr(block, "type", "") == "reasoning"
        )
        finish = assembler.finish
        if isinstance(finish, Error | Aborted):
            raise LlmError.from_failure(finish.failure)
        finish_reason = {
            "stop": "stop",
            "tool-calls": "tool_calls",
            "max-tokens": "length",
        }.get(finish.kind)
        if finish_reason is None:
            raise LlmError.create(
                f"compat client received unsupported finish {finish.kind!r}",
                INVALID_RESPONSE,
            )
        return LLMResponse(
            content=text,
            tool_calls=tool_calls,
            annotations=[],
            prompt_tokens=int(usage.input_tokens) if usage else 0,
            completion_tokens=int(usage.output_tokens) if usage else 0,
            finish_reason=finish_reason,
            usage={},
            latency_ms=int((time.monotonic() - started) * 1000),
            reasoning_tokens=int(usage.reasoning_tokens or 0) if usage else 0,
            cached_tokens=int(usage.cache_read_tokens or 0) if usage else 0,
            reasoning=reasoning,
        )

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        max_tokens: int | None = None,
        temperature: float = 0.2,
        extra_body: dict[str, Any] | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_reasoning: Callable[[str], None] | None = None,
        deadline: float | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> LLMResponse:
        del tool_choice
        typed = _request_messages(
            messages, provider=self.provider.name, model=self.model.model
        )
        if not typed:
            raise LlmError.create("messages must not be empty", "INVALID_REQUEST")
        schemas = _tool_schemas(tools)
        required: set[str] = {"tools"} if schemas else set()
        if any(
            isinstance(message, AssistantMessage)
            and any(block.type == "reasoning" for block in message.content)
            for message in typed
        ):
            required.add("reasoning_replay")
        selection = self._select_protocols(frozenset(required))
        if not selection.protocols:
            raise LlmError.create(
                "no protocol supports requested capabilities",
                "INVALID_REQUEST",
            )
        primary = selection.protocols[0]
        fallbacks = (
            tuple(selection.protocols[1:])
            if self._fallback_enabled
            else ()
        )
        self.protocol = primary
        self.last_protocol = primary
        self.last_fallback_reason = ""
        emitted = False

        def forward_text(text: str) -> None:
            nonlocal emitted
            emitted = True
            if on_delta is not None:
                on_delta(text)

        def forward_reasoning(text: str) -> None:
            nonlocal emitted
            emitted = True
            if on_reasoning is not None:
                on_reasoning(text)

        _inc_counter("primary_attempts")
        try:
            return self._collect(
                self._options(
                    typed,
                    tools=schemas,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    provider=protocol_route_id(self.provider.name, primary),
                    extra_body=extra_body,
                ),
                forward_text,
                on_reasoning=forward_reasoning,
                deadline=deadline,
                cancel_check=cancel_check,
            )
        except LlmError as primary_error:
            _inc_counter("primary_failures")
            if (
                emitted
                or primary_error.failure.code
                in _PROTOCOL_FALLBACK_SKIP_CODES
                or not fallbacks
            ):
                _inc_counter("protocol_fallback_skipped")
                raise
            last_error = primary_error
            for fallback in fallbacks:
                _inc_counter("protocol_fallback_attempts")
                try:
                    response = self._collect(
                        self._options(
                            typed,
                            tools=schemas,
                            temperature=temperature,
                            max_tokens=max_tokens,
                            provider=protocol_route_id(
                                self.provider.name, fallback
                            ),
                            extra_body=extra_body,
                        ),
                        forward_text,
                        on_reasoning=forward_reasoning,
                        deadline=deadline,
                        cancel_check=cancel_check,
                    )
                except LlmError as fallback_error:
                    _inc_counter("protocol_fallback_failures")
                    last_error = fallback_error
                    continue
                _inc_counter("protocol_fallback_success")
                self.protocol = fallback
                self.last_protocol = fallback
                self.last_fallback_reason = str(primary_error)[:200]
                return response
            raise last_error


class ChatClient(_Client):

    protocol = "chat_completions"


def make_client(
    provider: _Provider,
    model: _Model,
    protocol: str | None = None,
    *,
    fallback: bool | None = None,
) -> ChatClient:
    return ChatClient(provider, model, protocol=protocol, fallback=fallback)


def make_resilient_client(
    provider: _Provider,
    model: _Model,
    fallback_model: str = "",
) -> ChatClient:
    del fallback_model
    return ChatClient(provider, model)


__all__ = [
    "ChatClient",
    "LLMResponse",
    "ToolCall",
    "circuit_snapshot",
    "llm_counters",
    "make_client",
    "make_resilient_client",
]
