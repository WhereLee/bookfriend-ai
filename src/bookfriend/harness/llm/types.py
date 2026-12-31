
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Mapping, Sequence, Union

from ..session.types import freeze_json

if TYPE_CHECKING:
    from .cancel import CancelToken

ContentBlockType = Literal["text", "reasoning", "tool-call"]


def _require_str(value: Any, name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    if not allow_empty and not value:
        raise TypeError(f"{name} must not be empty")
    return value


def _require_int(value: Any, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer")
    if value < minimum:
        raise TypeError(f"{name} must be >= {minimum}")
    return value


def _require_index(value: Any, name: str = "index") -> int:
    return _require_int(value, name)


def _freeze_block(block: Any) -> "ContentBlock":
    if isinstance(block, TextBlock | ReasoningBlock | ToolCallBlock):
        return block
    if isinstance(block, dict):
        kind = block.get("type")
        if kind == "text":
            return TextBlock(text=str(block.get("text", "")))
        if kind == "reasoning":
            return ReasoningBlock(text=str(block.get("text", "")))
        if kind == "tool-call":
            return ToolCallBlock(
                id=str(block.get("id", "")),
                name=str(block.get("name", "")),
                arguments=str(block.get("arguments", "")),
            )
    raise TypeError(f"unsupported content block: {block!r}")


def _freeze_blocks(blocks: Sequence[Any]) -> tuple["ContentBlock", ...]:
    return tuple(_freeze_block(block) for block in blocks)


def _freeze_request_message(message: Any) -> "RequestMessage":
    if isinstance(
        message,
        UserMessage | SystemMessage | DeveloperMessage | AssistantMessage | ToolResultMessage,
    ):
        return message
    if isinstance(message, dict):
        role = message.get("role")
        if role == "user":
            return UserMessage(content=_freeze_blocks(message.get("content") or ()))
        if role == "system":
            return SystemMessage(content=_freeze_blocks(message.get("content") or ()))
        if role == "developer":
            return DeveloperMessage(content=_freeze_blocks(message.get("content") or ()))
        if role == "assistant":
            source = message.get("source")
            if not isinstance(source, dict):
                source = {"provider": "", "model": ""}
            return AssistantMessage(
                content=_freeze_blocks(message.get("content") or ()),
                source=ModelMessageSource(
                    provider=str(source.get("provider", "")),
                    model=str(source.get("model", "")),
                    replay_state=source.get("replayState"),
                ),
            )
        if role == "tool":
            return ToolResultMessage(
                tool_call_id=str(message.get("toolCallId", "")),
                content=_freeze_blocks(message.get("content") or ()),
                is_error=bool(message.get("isError", False)),
            )
    raise TypeError(f"unsupported request message: {message!r}")


@dataclass(frozen=True)
class TextBlock:

    text: str
    type: Literal["text"] = "text"

    def __post_init__(self) -> None:
        _require_str(self.text, "text", allow_empty=True)

    def to_record(self) -> dict[str, Any]:
        return {"type": "text", "text": self.text}


@dataclass(frozen=True)
class ReasoningBlock:

    text: str
    type: Literal["reasoning"] = "reasoning"

    def __post_init__(self) -> None:
        _require_str(self.text, "reasoning text", allow_empty=True)

    def to_record(self) -> dict[str, Any]:
        return {"type": "reasoning", "text": self.text}


@dataclass(frozen=True)
class ToolCallBlock:

    id: str
    name: str
    arguments: str
    type: Literal["tool-call"] = "tool-call"

    def __post_init__(self) -> None:
        _require_str(self.id, "tool call id")
        _require_str(self.name, "tool call name", allow_empty=True)
        _require_str(self.arguments, "tool call arguments", allow_empty=True)

    def to_record(self) -> dict[str, Any]:
        return {
            "type": "tool-call",
            "id": self.id,
            "name": self.name,
            "arguments": self.arguments,
        }


ContentBlock = Union[TextBlock, ReasoningBlock, ToolCallBlock]


@dataclass(frozen=True)
class ModelMessageSource:

    provider: str
    model: str
    replay_state: Any | None = None
    kind: Literal["model"] = "model"

    def __post_init__(self) -> None:
        _require_str(self.provider, "source.provider")
        _require_str(self.model, "source.model")
        if self.replay_state is not None:
            object.__setattr__(self, "replay_state", freeze_json(self.replay_state))

    def without_replay_state(self) -> "ModelMessageSource":
        return ModelMessageSource(provider=self.provider, model=self.model)

    def to_record(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "kind": "model",
            "provider": self.provider,
            "model": self.model,
        }
        if self.replay_state is not None:
            record["replayState"] = self.replay_state
        return record


@dataclass(frozen=True)
class UserMessage:
    content: tuple[ContentBlock, ...]
    role: Literal["user"] = "user"

    def __post_init__(self) -> None:
        object.__setattr__(self, "content", _freeze_blocks(self.content))
        for block in self.content:
            if not isinstance(block, TextBlock):
                raise TypeError("user messages currently support text blocks only")

    def to_record(self) -> dict[str, Any]:
        return {"role": "user", "content": [block.to_record() for block in self.content]}


@dataclass(frozen=True)
class SystemMessage:
    content: tuple[ContentBlock, ...]
    role: Literal["system"] = "system"

    def __post_init__(self) -> None:
        object.__setattr__(self, "content", _freeze_blocks(self.content))
        for block in self.content:
            if not isinstance(block, TextBlock):
                raise TypeError("system messages currently support text blocks only")

    def to_record(self) -> dict[str, Any]:
        return {
            "role": "system",
            "content": [block.to_record() for block in self.content],
        }


@dataclass(frozen=True)
class DeveloperMessage:
    content: tuple[ContentBlock, ...]
    role: Literal["developer"] = "developer"

    def __post_init__(self) -> None:
        object.__setattr__(self, "content", _freeze_blocks(self.content))
        for block in self.content:
            if not isinstance(block, TextBlock):
                raise TypeError("developer messages currently support text blocks only")

    def to_record(self) -> dict[str, Any]:
        return {
            "role": "developer",
            "content": [block.to_record() for block in self.content],
        }


@dataclass(frozen=True)
class AssistantMessage:
    content: tuple[ContentBlock, ...]
    source: ModelMessageSource
    role: Literal["assistant"] = "assistant"

    def __post_init__(self) -> None:
        object.__setattr__(self, "content", _freeze_blocks(self.content))
        if not isinstance(self.source, ModelMessageSource):
            raise TypeError("assistant source must be a ModelMessageSource")

    def to_record(self) -> dict[str, Any]:
        return {
            "role": "assistant",
            "content": [block.to_record() for block in self.content],
            "source": self.source.to_record(),
        }


@dataclass(frozen=True)
class ToolResultMessage:
    tool_call_id: str
    content: tuple[ContentBlock, ...]
    is_error: bool = False
    role: Literal["tool"] = "tool"

    def __post_init__(self) -> None:
        _require_str(self.tool_call_id, "toolCallId")
        object.__setattr__(self, "content", _freeze_blocks(self.content))
        for block in self.content:
            if not isinstance(block, TextBlock):
                raise TypeError("tool results currently support text blocks only")

    def to_record(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "role": "tool",
            "toolCallId": self.tool_call_id,
            "content": [block.to_record() for block in self.content],
        }
        if self.is_error:
            record["isError"] = True
        return record


RequestMessage = Union[
    UserMessage,
    SystemMessage,
    DeveloperMessage,
    AssistantMessage,
    ToolResultMessage,
]


def message_to_record(message: RequestMessage) -> dict[str, Any]:

    return message.to_record()


@dataclass(frozen=True)
class ToolSchema:
    name: str
    description: str
    parameters: Mapping[str, Any] = field(default_factory=dict)
    defer_loading: bool = False

    def __post_init__(self) -> None:
        _require_str(self.name, "tool name")
        _require_str(self.description, "tool description", allow_empty=True)
        if not isinstance(self.parameters, Mapping):
            raise TypeError("tool parameters must be an object")
        object.__setattr__(self, "parameters", freeze_json(dict(self.parameters)))

    def to_record(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
            **({"deferLoading": True} if self.defer_loading else {}),
        }


@dataclass(frozen=True)
class ReasoningEffort:
    id: str
    name: str
    description: str | None = None

    def __post_init__(self) -> None:
        _require_str(self.id, "reasoning effort id")
        _require_str(self.name, "reasoning effort name")
        if self.description is not None:
            _require_str(self.description, "reasoning effort description", allow_empty=True)


@dataclass(frozen=True)
class LlmProviderInfo:
    id: str
    name: str

    def __post_init__(self) -> None:
        _require_str(self.id, "provider id")
        _require_str(self.name, "provider name")


@dataclass(frozen=True)
class LlmResolvedModelInfo:
    provider: str
    id: str
    name: str
    description: str | None = None
    context_window: int | None = None
    default_max_tokens: int | None = None
    input_modalities: tuple[str, ...] | None = None
    reasoning_efforts: tuple[ReasoningEffort, ...] = ()
    default_reasoning_effort: str | None = None
    system_prompt_update: Literal["in-history"] | None = None
    tool_update: Literal["in-history", "addition-only"] | None = None

    def __post_init__(self) -> None:
        _require_str(self.provider, "model provider")
        _require_str(self.id, "model id")
        _require_str(self.name, "model name")
        if self.description is not None:
            _require_str(self.description, "model description", allow_empty=True)
        if self.context_window is not None:
            _require_int(self.context_window, "contextWindow", minimum=1)
        if self.default_max_tokens is not None:
            _require_int(self.default_max_tokens, "defaultMaxTokens", minimum=1)
        if self.input_modalities is not None:
            modalities = tuple(str(item) for item in self.input_modalities)
            if any(item not in {"text", "image"} for item in modalities):
                raise TypeError("input modalities must be text or image")
            object.__setattr__(self, "input_modalities", modalities)
        efforts = tuple(self.reasoning_efforts)
        object.__setattr__(self, "reasoning_efforts", efforts)
        effort_ids = [effort.id for effort in efforts]
        if len(set(effort_ids)) != len(effort_ids):
            raise TypeError("reasoning effort ids must be unique")
        if self.default_reasoning_effort is not None:
            if self.default_reasoning_effort not in effort_ids:
                raise TypeError("default reasoning effort must be listed")
        if self.system_prompt_update not in (None, "in-history"):
            raise TypeError("unsupported system prompt update mode")
        if self.tool_update not in (None, "in-history", "addition-only"):
            raise TypeError("unsupported tool update mode")


@dataclass(frozen=True)
class LlmCallConfig:
    provider: str
    model: str
    reasoning_effort: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    stop: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        _require_str(self.provider, "provider")
        _require_str(self.model, "model")
        if self.reasoning_effort is not None:
            _require_str(self.reasoning_effort, "reasoningEffort")
        if self.temperature is not None:
            if not isinstance(self.temperature, (int, float)) or isinstance(
                self.temperature, bool
            ):
                raise TypeError("temperature must be a number")
            if not math.isfinite(float(self.temperature)):
                raise TypeError("temperature must be finite")
        if self.max_tokens is not None:
            _require_int(self.max_tokens, "maxTokens", minimum=1)
        if self.stop is not None:
            stops = tuple(self.stop)
            if any(not isinstance(item, str) for item in stops):
                raise TypeError("stop must contain strings")
            object.__setattr__(self, "stop", stops)


@dataclass(frozen=True)
class LlmCallConfigAdapterDefaults:
    reasoning_effort: bool = False
    max_tokens: bool = False


def call_config_equals(a: LlmCallConfig, b: LlmCallConfig) -> bool:

    if (
        a.provider != b.provider
        or a.model != b.model
        or a.reasoning_effort != b.reasoning_effort
        or a.temperature != b.temperature
        or a.max_tokens != b.max_tokens
    ):
        return False
    if a.stop is None or b.stop is None:
        return a.stop is b.stop
    return a.stop == b.stop


@dataclass(frozen=True)
class GenerateOptions:
    provider: str
    model: str
    messages: tuple[RequestMessage, ...]
    system: str | None = None
    tools: tuple[ToolSchema, ...] | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    stop: tuple[str, ...] | None = None
    reasoning_effort: str | None = None
    extra_body: Mapping[str, Any] | None = None
    cancel: "CancelToken | None" = None
    session_id: str | None = None
    purpose: str | None = None
    request_timeout_s: float | None = None
    stream_idle_timeout_s: float | None = None

    def __post_init__(self) -> None:
        _require_str(self.provider, "provider")
        _require_str(self.model, "model")
        messages = tuple(_freeze_request_message(item) for item in self.messages)
        if not messages:
            raise TypeError("messages must not be empty")
        object.__setattr__(self, "messages", messages)
        if self.extra_body is not None:
            if not isinstance(self.extra_body, Mapping):
                raise TypeError("extra_body must be a mapping")
            object.__setattr__(self, "extra_body", dict(self.extra_body))
        if self.system is not None:
            _require_str(self.system, "system", allow_empty=True)
        if self.tools is not None:
            tools = tuple(self.tools)
            if any(not isinstance(tool, ToolSchema) for tool in tools):
                raise TypeError("tools must contain ToolSchema values")
            object.__setattr__(self, "tools", tools)
        config = LlmCallConfig(
            provider=self.provider,
            model=self.model,
            reasoning_effort=self.reasoning_effort,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            stop=self.stop,
        )
        object.__setattr__(self, "reasoning_effort", config.reasoning_effort)
        object.__setattr__(self, "temperature", config.temperature)
        object.__setattr__(self, "max_tokens", config.max_tokens)
        object.__setattr__(self, "stop", config.stop)
        if self.session_id is not None:
            _require_str(self.session_id, "sessionId")
        if self.purpose is not None:
            _require_str(self.purpose, "purpose")
        for name in ("request_timeout_s", "stream_idle_timeout_s"):
            value = getattr(self, name)
            if value is not None:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise TypeError(f"{name} must be a number")
                if not math.isfinite(float(value)) or float(value) <= 0:
                    raise TypeError(f"{name} must be positive")
                object.__setattr__(self, name, float(value))


@dataclass(frozen=True)
class LlmFailure:
    message: str
    code: str
    status: int | None = None
    provider_retry_after_ms: int | None = None
    request_id: str | None = None

    def __post_init__(self) -> None:
        _require_str(self.message, "failure message")
        _require_str(self.code, "failure code")
        if self.status is not None:
            _require_int(self.status, "failure status", minimum=100)
            if self.status > 599:
                raise TypeError("failure status must be <= 599")
        if self.provider_retry_after_ms is not None:
            _require_int(
                self.provider_retry_after_ms,
                "providerRetryAfterMs",
                minimum=1,
            )
        if self.request_id is not None:
            _require_str(self.request_id, "requestId")

    def to_record(self) -> dict[str, Any]:
        record: dict[str, Any] = {"message": self.message, "code": self.code}
        if self.status is not None:
            record["status"] = self.status
        if self.provider_retry_after_ms is not None:
            record["providerRetryAfterMs"] = self.provider_retry_after_ms
        if self.request_id is not None:
            record["requestId"] = self.request_id
        return record


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int
    output_tokens: int
    total_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    reasoning_tokens: int | None = None

    def __post_init__(self) -> None:
        _require_int(self.input_tokens, "inputTokens")
        _require_int(self.output_tokens, "outputTokens")
        for name in (
            "total_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "reasoning_tokens",
        ):
            value = getattr(self, name)
            if value is not None:
                _require_int(value, name)
        if self.reasoning_tokens is not None and self.reasoning_tokens > self.output_tokens:
            raise TypeError("reasoningTokens must not exceed outputTokens")
        if self.total_tokens is not None:
            known = self.input_tokens + self.output_tokens
            known += self.cache_read_tokens or 0
            known += self.cache_write_tokens or 0
            if self.total_tokens < known:
                raise TypeError("totalTokens must cover prompt and output counts")

    def to_record(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "inputTokens": self.input_tokens,
            "outputTokens": self.output_tokens,
        }
        if self.total_tokens is not None:
            record["totalTokens"] = self.total_tokens
        if self.cache_read_tokens is not None:
            record["cacheReadTokens"] = self.cache_read_tokens
        if self.cache_write_tokens is not None:
            record["cacheWriteTokens"] = self.cache_write_tokens
        if self.reasoning_tokens is not None:
            record["reasoningTokens"] = self.reasoning_tokens
        return record


@dataclass(frozen=True)
class ReplayEnvelope:
    response: Any
    blocks: tuple[Any, ...] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "response", freeze_json(self.response))
        if self.blocks is not None:
            object.__setattr__(
                self,
                "blocks",
                tuple(freeze_json(block) for block in self.blocks),
            )

    def to_record(self) -> dict[str, Any]:
        record: dict[str, Any] = {"response": self.response}
        if self.blocks is not None:
            record["blocks"] = list(self.blocks)
        return record


@dataclass(frozen=True)
class Stop:
    kind: Literal["stop"] = "stop"


@dataclass(frozen=True)
class ToolCalls:
    kind: Literal["tool-calls"] = "tool-calls"


@dataclass(frozen=True)
class MaxTokens:
    kind: Literal["max-tokens"] = "max-tokens"


@dataclass(frozen=True)
class Aborted:
    failure: LlmFailure
    kind: Literal["aborted"] = "aborted"


@dataclass(frozen=True)
class Error:
    failure: LlmFailure
    kind: Literal["error"] = "error"


FinishReason = Union[Stop, ToolCalls, MaxTokens, Aborted, Error]


def finish_to_record(reason: FinishReason) -> dict[str, Any]:
    record: dict[str, Any] = {"kind": reason.kind}
    if isinstance(reason, Aborted | Error):
        record["failure"] = reason.failure.to_record()
    return record


def finish_from_record(record: Mapping[str, Any]) -> FinishReason:
    kind = record.get("kind")
    if kind == "stop":
        return Stop()
    if kind == "tool-calls":
        return ToolCalls()
    if kind == "max-tokens":
        return MaxTokens()
    failure = record.get("failure")
    if not isinstance(failure, Mapping):
        raise TypeError("failure finish requires a failure object")
    parsed = LlmFailure(
        message=str(failure.get("message", "")),
        code=str(failure.get("code", "")),
        status=failure.get("status"),
        provider_retry_after_ms=failure.get("providerRetryAfterMs"),
        request_id=failure.get("requestId"),
    )
    if kind == "aborted":
        return Aborted(parsed)
    if kind == "error":
        return Error(parsed)
    raise TypeError(f"unsupported finish kind: {kind!r}")


@dataclass(frozen=True)
class BlockStart:
    index: int
    block_type: str
    type: Literal["block-start"] = "block-start"

    def __post_init__(self) -> None:
        _require_index(self.index)
        _require_str(self.block_type, "blockType")

    def to_record(self) -> dict[str, Any]:
        return {"type": "block-start", "index": self.index, "blockType": self.block_type}


@dataclass(frozen=True)
class TextDelta:
    index: int
    text: str
    type: Literal["text-delta"] = "text-delta"

    def __post_init__(self) -> None:
        _require_index(self.index)
        _require_str(self.text, "text", allow_empty=True)

    def to_record(self) -> dict[str, Any]:
        return {"type": "text-delta", "index": self.index, "text": self.text}


@dataclass(frozen=True)
class ReasoningDelta:
    index: int
    text: str
    type: Literal["reasoning-delta"] = "reasoning-delta"

    def __post_init__(self) -> None:
        _require_index(self.index)
        _require_str(self.text, "reasoning text", allow_empty=True)

    def to_record(self) -> dict[str, Any]:
        return {"type": "reasoning-delta", "index": self.index, "text": self.text}


@dataclass(frozen=True)
class ToolCallDelta:
    index: int
    id: str
    name: str | None
    arguments_delta: str
    type: Literal["tool-call-delta"] = "tool-call-delta"

    def __post_init__(self) -> None:
        _require_index(self.index)
        _require_str(self.id, "tool call id", allow_empty=True)
        if self.name is not None:
            _require_str(self.name, "tool call name", allow_empty=True)
        _require_str(self.arguments_delta, "argumentsDelta", allow_empty=True)

    def to_record(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "type": "tool-call-delta",
            "index": self.index,
            "id": self.id,
            "argumentsDelta": self.arguments_delta,
        }
        if self.name is not None:
            record["name"] = self.name
        return record


@dataclass(frozen=True)
class BlockEnd:
    index: int
    block: ContentBlock
    type: Literal["block-end"] = "block-end"

    def __post_init__(self) -> None:
        _require_index(self.index)
        object.__setattr__(self, "block", _freeze_block(self.block))

    def to_record(self) -> dict[str, Any]:
        return {"type": "block-end", "index": self.index, "block": self.block.to_record()}


@dataclass(frozen=True)
class UsageChunk:
    usage: TokenUsage
    type: Literal["usage"] = "usage"

    def __post_init__(self) -> None:
        if not isinstance(self.usage, TokenUsage):
            raise TypeError("usage must be TokenUsage")

    def to_record(self) -> dict[str, Any]:
        return {"type": "usage", "usage": self.usage.to_record()}


@dataclass(frozen=True)
class FinishChunk:
    reason: FinishReason
    replay_state: ReplayEnvelope | None = None
    # Provider-side request identifier when the upstream exposes one through a response header
    # (the BookFriend gateway sends ``X-BookFriend-Request-Id``); used to align one reply with its
    # metered usage on the gateway.
    request_id: str | None = None
    type: Literal["finish"] = "finish"

    def __post_init__(self) -> None:
        if not isinstance(self.reason, Stop | ToolCalls | MaxTokens | Aborted | Error):
            raise TypeError("reason must be a FinishReason")
        if self.replay_state is not None and not isinstance(
            self.replay_state, ReplayEnvelope
        ):
            raise TypeError("replayState must be ReplayEnvelope or None")
        if self.request_id is not None and (
            not isinstance(self.request_id, str) or not self.request_id
        ):
            raise TypeError("requestId must be a non-empty string or None")

    def to_record(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "type": "finish",
            "reason": finish_to_record(self.reason),
        }
        if self.replay_state is not None:
            record["replayState"] = self.replay_state.to_record()
        if self.request_id is not None:
            record["requestId"] = self.request_id
        return record


StreamChunk = Union[
    BlockStart,
    TextDelta,
    ReasoningDelta,
    ToolCallDelta,
    BlockEnd,
    UsageChunk,
    FinishChunk,
]


def chunk_to_record(chunk: StreamChunk) -> dict[str, Any]:
    return chunk.to_record()


def chunk_from_record(record: Mapping[str, Any]) -> StreamChunk:
    kind = record.get("type")
    if kind == "block-start":
        return BlockStart(index=record["index"], block_type=record["blockType"])
    if kind == "text-delta":
        return TextDelta(index=record["index"], text=record["text"])
    if kind == "reasoning-delta":
        return ReasoningDelta(index=record["index"], text=record["text"])
    if kind == "tool-call-delta":
        return ToolCallDelta(
            index=record["index"],
            id=record["id"],
            name=record.get("name"),
            arguments_delta=record["argumentsDelta"],
        )
    if kind == "block-end":
        return BlockEnd(index=record["index"], block=record["block"])
    if kind == "usage":
        raw = record["usage"]
        return UsageChunk(
            TokenUsage(
                input_tokens=raw["inputTokens"],
                output_tokens=raw["outputTokens"],
                total_tokens=raw.get("totalTokens"),
                cache_read_tokens=raw.get("cacheReadTokens"),
                cache_write_tokens=raw.get("cacheWriteTokens"),
                reasoning_tokens=raw.get("reasoningTokens"),
            )
        )
    if kind == "finish":
        replay = record.get("replayState")
        replay_state = None
        if replay is not None:
            replay_state = ReplayEnvelope(
                response=replay.get("response"),
                blocks=tuple(replay["blocks"]) if replay.get("blocks") is not None else None,
            )
        return FinishChunk(
            reason=finish_from_record(record["reason"]),
            replay_state=replay_state,
            request_id=record.get("requestId"),
        )
    raise TypeError(f"unsupported stream chunk: {kind!r}")


__all__ = [
    "Aborted",
    "AssistantMessage",
    "BlockEnd",
    "BlockStart",
    "ContentBlock",
    "ContentBlockType",
    "DeveloperMessage",
    "Error",
    "FinishChunk",
    "FinishReason",
    "GenerateOptions",
    "LlmCallConfig",
    "LlmCallConfigAdapterDefaults",
    "LlmFailure",
    "LlmProviderInfo",
    "LlmResolvedModelInfo",
    "MaxTokens",
    "ModelMessageSource",
    "ReasoningBlock",
    "ReasoningDelta",
    "ReasoningEffort",
    "ReplayEnvelope",
    "RequestMessage",
    "Stop",
    "StreamChunk",
    "SystemMessage",
    "TextBlock",
    "TextDelta",
    "TokenUsage",
    "ToolCallBlock",
    "ToolCallDelta",
    "ToolCalls",
    "ToolResultMessage",
    "ToolSchema",
    "UsageChunk",
    "UserMessage",
    "call_config_equals",
    "chunk_from_record",
    "chunk_to_record",
    "finish_from_record",
    "finish_to_record",
    "message_to_record",
]
