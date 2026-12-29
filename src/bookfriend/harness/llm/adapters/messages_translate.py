
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterator, Mapping

from ..errors import (
    EMPTY_RESPONSE,
    MALFORMED_RESPONSE,
    STREAM_CLOSED,
    LlmError,
)
from ..sse import SseEvent
from ..types import (
    BlockEnd,
    BlockStart,
    FinishChunk,
    MaxTokens,
    ReasoningBlock,
    ReasoningDelta,
    Stop,
    StreamChunk,
    TextBlock,
    TextDelta,
    TokenUsage,
    ToolCallBlock,
    ToolCallDelta,
    UsageChunk,
)
from .common import ensure_object, provider_error, sse_json, tool_text
from .finish import MESSAGES_FINISH_POLICY
from .messages_replay import MessagesReplayBlock, make_replay_envelope


def _count(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise LlmError.create(f"invalid Messages usage field {name}", MALFORMED_RESPONSE)
    return value


def _optional_count(value: Any, name: str) -> int | None:
    if value is None:
        return None
    return _count(value, name)


def merge_messages_usage(previous: TokenUsage | None, raw: Any) -> TokenUsage:

    if not isinstance(raw, Mapping):
        raise LlmError.create("Messages usage must be an object", MALFORMED_RESPONSE)
    input_tokens = previous.input_tokens if previous is not None else 0
    output_tokens = previous.output_tokens if previous is not None else 0
    cache_read = previous.cache_read_tokens if previous is not None else None
    cache_write = previous.cache_write_tokens if previous is not None else None
    reasoning = previous.reasoning_tokens if previous is not None else None
    if "input_tokens" in raw:
        input_tokens = _count(raw["input_tokens"], "input_tokens")
    if "output_tokens" in raw:
        output_tokens = _count(raw["output_tokens"], "output_tokens")
    if "cache_read_input_tokens" in raw:
        cache_read = _optional_count(
            raw["cache_read_input_tokens"], "cache_read_input_tokens"
        )
    if "cache_creation_input_tokens" in raw:
        cache_write = _optional_count(
            raw["cache_creation_input_tokens"], "cache_creation_input_tokens"
        )
    if "output_tokens_details" in raw:
        details = raw["output_tokens_details"]
        if details is not None:
            if not isinstance(details, Mapping):
                raise LlmError.create(
                    "Messages output_tokens_details must be an object",
                    MALFORMED_RESPONSE,
                )
            if "thinking_tokens" in details:
                reasoning = _optional_count(
                    details["thinking_tokens"], "thinking_tokens"
                )
    total = input_tokens + output_tokens
    total += cache_read or 0
    total += cache_write or 0
    try:
        return TokenUsage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
            reasoning_tokens=reasoning,
        )
    except TypeError as exc:
        raise LlmError.create(
            f"Messages usage is inconsistent: {exc}",
            MALFORMED_RESPONSE,
        ) from exc


def normalize_messages_usage(raw: Any) -> TokenUsage:
    return merge_messages_usage(None, raw)


@dataclass
class _Block:
    index: int
    kind: str
    text: str = ""
    tool_id: str = ""
    tool_name: str = ""
    args: str = ""
    input: Mapping[str, Any] | None = None
    signature: str = ""
    closed: bool = False


def translate_messages(
    events: Iterator[SseEvent],
    *,
    provider: str,
    model: str,
) -> Iterator[StreamChunk]:
    blocks: dict[int, _Block] = {}
    ordered: list[_Block] = []
    usage = TokenUsage(input_tokens=0, output_tokens=0, total_tokens=0)
    stop_reason: str | None = None
    started = False

    for event in events:
        if event.data == "[DONE]" or event.event == "ping":
            continue
        if not event.data.strip():
            continue
        payload = ensure_object(sse_json(event))
        if payload.get("error") is not None:
            raise provider_error(payload)
        kind = payload.get("type")
        if event.event is not None and isinstance(kind, str) and event.event != kind:
            raise LlmError.create(
                "Messages SSE event type does not match its payload",
                MALFORMED_RESPONSE,
            )
        if kind == "ping":
            continue
        if kind == "message_start":
            if started:
                raise LlmError.create("duplicate message_start", MALFORMED_RESPONSE)
            started = True
            message = payload.get("message")
            if isinstance(message, Mapping) and message.get("usage") is not None:
                usage = merge_messages_usage(usage, message["usage"])
            continue
        if kind == "content_block_start":
            yield from _translate_block_start(
                payload,
                blocks,
                ordered,
                started=started,
                stop_reason=stop_reason,
            )
            continue
        if kind == "content_block_delta":
            yield from _translate_block_delta(payload, blocks)
            continue
        if kind == "content_block_stop":
            yield from _translate_block_stop(payload, blocks)
            continue
        if kind == "message_delta":
            if not started:
                raise LlmError.create(
                    "Messages event precedes message_start",
                    MALFORMED_RESPONSE,
                )
            delta = payload.get("delta")
            if isinstance(delta, Mapping) and delta.get("stop_reason") is not None:
                stop_reason = str(delta["stop_reason"])
            elif payload.get("stop_reason") is not None:
                stop_reason = str(payload["stop_reason"])
            raw_usage = payload.get("usage")
            if (
                not isinstance(raw_usage, Mapping) or not raw_usage
            ) and isinstance(delta, Mapping):
                raw_usage = delta.get("usage", raw_usage)
            if raw_usage is not None:
                usage = merge_messages_usage(usage, raw_usage)
            continue
        if kind == "message_stop":
            if not started:
                raise LlmError.create(
                    "Messages stopped before message_start",
                    MALFORMED_RESPONSE,
                )
            yield from _finish_messages_stream(
                ordered,
                payload=payload,
                stop_reason=stop_reason,
                usage=usage,
                provider=provider,
                model=model,
            )
            return
        if kind == "error":
            raise provider_error(payload)
        continue
    raise LlmError.create(
        "Messages stream ended before message_stop",
        STREAM_CLOSED,
    )


def _translate_block_start(
    payload: Mapping[str, Any],
    blocks: dict[int, _Block],
    ordered: list[_Block],
    *,
    started: bool,
    stop_reason: str | None,
):
    if not started:
        raise LlmError.create(
            "Messages content arrived before message_start",
            MALFORMED_RESPONSE,
        )
    if stop_reason is not None:
        raise LlmError.create(
            "Messages content started after settlement",
            MALFORMED_RESPONSE,
        )
    wire_index = _index(payload)
    if wire_index in blocks:
        raise LlmError.create(
            "Messages content block started twice",
            MALFORMED_RESPONSE,
        )
    native = ensure_object(payload.get("content_block"))
    block = _start_block(len(ordered), native)
    blocks[wire_index] = block
    ordered.append(block)
    yield BlockStart(index=block.index, block_type=block.kind)
    if block.kind == "text" and block.text:
        yield TextDelta(index=block.index, text=block.text)
    elif block.kind == "reasoning" and block.text:
        yield ReasoningDelta(index=block.index, text=block.text)
    elif block.kind == "tool-call":
        yield ToolCallDelta(
            index=block.index,
            id=block.tool_id,
            name=block.tool_name or None,
            arguments_delta="",
        )


def _translate_block_delta(
    payload: Mapping[str, Any],
    blocks: dict[int, _Block],
):
        block = _open_block(blocks, _index(payload))
        delta = ensure_object(payload.get("delta"))
        delta_type = delta.get("type")
        if delta_type == "text_delta" and block.kind == "text":
            text = _string(delta.get("text"), "text")
            block.text += text
            yield TextDelta(index=block.index, text=text)
            return
        if delta_type == "thinking_delta" and block.kind == "reasoning":
            text = _string(delta.get("thinking"), "thinking")
            block.text += text
            yield ReasoningDelta(index=block.index, text=text)
            return
        if delta_type == "signature_delta" and block.kind == "reasoning":
            block.signature += _string(delta.get("signature"), "signature")
            return
        if delta_type == "input_json_delta" and block.kind == "tool-call":
            fragment = _string(delta.get("partial_json"), "partial_json")
            block.args += fragment
            yield ToolCallDelta(
                index=block.index,
                id=block.tool_id,
                name=None,
                arguments_delta=fragment,
            )
            return
        raise LlmError.create(
            f"Messages returned unsupported delta {delta_type!r} for {block.kind}",
            MALFORMED_RESPONSE,
        )


def _translate_block_stop(
    payload: Mapping[str, Any],
    blocks: dict[int, _Block],
):
        block = _open_block(blocks, _index(payload))
        block.closed = True
        if block.kind == "text":
            yield BlockEnd(index=block.index, block=TextBlock(text=block.text))
        elif block.kind == "reasoning":
            yield BlockEnd(
                index=block.index,
                block=ReasoningBlock(text=block.text),
            )
        else:
            if not block.args and block.input is not None:
                block.args = json.dumps(
                    dict(block.input),
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            yield BlockEnd(
                index=block.index,
                block=ToolCallBlock(
                    id=block.tool_id or f"call-{block.index}",
                    name=block.tool_name,
                    arguments=block.args,
                ),
            )


def _finish_messages_stream(
    ordered: list[_Block],
    *,
    payload: Mapping[str, Any],
    stop_reason: str | None,
    usage: TokenUsage,
    provider: str,
    model: str,
):
    if payload.get("usage") is not None:
        usage = merge_messages_usage(usage, payload["usage"])
    failure = (
        MESSAGES_FINISH_POLICY.failure(stop_reason)
        if stop_reason is not None
        else None
    )
    if failure is not None:
        yield UsageChunk(usage=usage)
        raise failure
    if any(not block.closed for block in ordered):
        raise LlmError.create(
            "Messages stopped with an open content block",
            MALFORMED_RESPONSE,
        )
    if stop_reason is None:
        raise LlmError.create(
            "Messages stopped without a stop reason",
            MALFORMED_RESPONSE,
        )
    reason = _finish_reason(stop_reason)
    if not ordered and isinstance(reason, Stop):
        raise LlmError.create(
            "Messages returned no content",
            EMPTY_RESPONSE,
        )
    if not isinstance(reason, MaxTokens):
        for block in ordered:
            if block.kind == "tool-call":
                tool_text(
                    ToolCallBlock(
                        id=block.tool_id or f"call-{block.index}",
                        name=block.tool_name,
                        arguments=block.args,
                    )
                )
    replay_blocks = [
        MessagesReplayBlock(
            type=block.kind,
            signature=block.signature or None,
        )
        for block in ordered
    ]
    envelope = make_replay_envelope(
        provider,
        model,
        replay_blocks,
        stop_reason=stop_reason,
    )
    yield UsageChunk(usage=usage)
    yield FinishChunk(reason, replay_state=envelope)


def _start_block(index: int, native: Mapping[str, Any]) -> _Block:
    block_type = native.get("type")
    if block_type == "text":
        return _Block(index=index, kind="text", text=_string(native.get("text", ""), "text"))
    if block_type == "thinking":
        return _Block(
            index=index,
            kind="reasoning",
            text=_string(native.get("thinking", ""), "thinking"),
            signature=_string(native.get("signature", ""), "signature"),
        )
    if block_type == "tool_use":
        tool_id = _string(native.get("id"), "tool_use.id")
        name = _string(native.get("name"), "tool_use.name")
        if not tool_id or not name:
            raise LlmError.create("Messages tool_use has empty identity", MALFORMED_RESPONSE)
        input_value = native.get("input")
        if not isinstance(input_value, Mapping):
            raise LlmError.create(
                "Messages tool_use input must be an object",
                MALFORMED_RESPONSE,
            )
        return _Block(
            index=index,
            kind="tool-call",
            tool_id=tool_id,
            tool_name=name,
            input=input_value,
        )
    raise LlmError.create(
        f"Messages returned unsupported content block {block_type!r}",
        "UNSUPPORTED_CONTENT",
    )


def _finish_reason(raw: str) -> Any:
    return MESSAGES_FINISH_POLICY.resolve(raw)


def _open_block(blocks: Mapping[int, _Block], index: int) -> _Block:
    block = blocks.get(index)
    if block is None or block.closed:
        raise LlmError.create(
            "Messages delta/stop arrived for a closed or missing block",
            MALFORMED_RESPONSE,
        )
    return block


def _index(payload: Mapping[str, Any]) -> int:
    value = payload.get("index")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise LlmError.create("Messages block index must be non-negative", MALFORMED_RESPONSE)
    return value


def _string(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise LlmError.create(f"Messages {name} must be a string", MALFORMED_RESPONSE)
    return value


__all__ = [
    "merge_messages_usage",
    "normalize_messages_usage",
    "translate_messages",
]
