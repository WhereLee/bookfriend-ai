from __future__ import annotations

from typing import Any, Sequence

from .types import (
    AssistantMessage,
    ContentBlock,
    DeveloperMessage,
    ModelMessageSource,
    ReasoningBlock,
    RequestMessage,
    SystemMessage,
    TextBlock,
    ToolCallBlock,
    ToolResultMessage,
    UserMessage,
)


def _block(record: Any) -> ContentBlock | None:
    if not isinstance(record, dict):
        return None
    kind = record.get("type")
    if kind == "text":
        return TextBlock(text=str(record.get("text", "")))
    if kind == "reasoning":
        return ReasoningBlock(text=str(record.get("text", "")))
    if kind == "tool-call":
        return ToolCallBlock(
            id=str(record.get("id", "")),
            name=str(record.get("name", "")),
            arguments=str(record.get("arguments", "")),
        )
    return None


def _blocks(record: dict) -> tuple[ContentBlock, ...]:
    content = record.get("content")
    if not isinstance(content, list):
        return ()
    blocks = [_block(item) for item in content]
    return tuple(block for block in blocks if block is not None)


def _replay_state(source: dict) -> dict[str, Any] | None:
    raw = source.get("replayState")
    if not isinstance(raw, dict):
        return None
    return raw


def request_message(record: Any) -> RequestMessage | None:
    if not isinstance(record, dict):
        return None
    role = record.get("role")
    if role == "user":
        return UserMessage(content=_blocks(record))
    if role == "system":
        return SystemMessage(content=_blocks(record))
    if role == "developer":
        return DeveloperMessage(content=_blocks(record))
    if role == "tool":
        call_id = record.get("toolCallId")
        if not isinstance(call_id, str) or not call_id:
            return None
        return ToolResultMessage(
            tool_call_id=call_id,
            content=_blocks(record),
            is_error=bool(record.get("isError")),
        )
    if role == "assistant":
        source = record.get("source")
        if not isinstance(source, dict):
            return None
        provider = source.get("provider")
        model = source.get("model")
        if not isinstance(provider, str) or not isinstance(model, str):
            return None
        return AssistantMessage(
            content=_blocks(record),
            source=ModelMessageSource(
                provider=provider,
                model=model,
                replay_state=_replay_state(source),
            ),
        )
    return None


def request_messages(
    records: Sequence[Any],
) -> tuple[RequestMessage, ...]:
    messages: list[RequestMessage] = []
    for record in records:
        message = request_message(record)
        if message is not None:
            messages.append(message)
    return tuple(messages)


__all__ = ["request_message", "request_messages"]
