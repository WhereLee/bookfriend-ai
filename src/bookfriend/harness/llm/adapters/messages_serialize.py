
from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from ..errors import (
    INVALID_REQUEST,
    UNSUPPORTED_REASONING_EFFORT,
    LlmError,
)
from ..types import (
    AssistantMessage,
    ContentBlock,
    DeveloperMessage,
    GenerateOptions,
    SystemMessage,
    ToolCallBlock,
    ToolResultMessage,
    UserMessage,
)
from .messages_replay import read_replay

_SUPPORTED_EFFORTS = {"off", "low", "high", "max"}


def serialize_request(
    options: GenerateOptions,
    *,
    provider: str,
    max_tokens: int,
    supports_output_effort: bool,
) -> dict[str, Any]:
    system_parts: list[str] = [options.system] if options.system else []
    wire_messages: list[dict[str, Any]] = []
    seen_non_leading = False

    for message in options.messages:
        if isinstance(message, SystemMessage | DeveloperMessage):
            if seen_non_leading:
                raise LlmError.create(
                    "mid-conversation system/developer messages are not supported",
                    INVALID_REQUEST,
                )
            text = _system_text(message.content)
            if text:
                system_parts.append(text)
            continue

        seen_non_leading = True

        if isinstance(message, UserMessage):
            content = [
                {"type": "text", "text": block.text}
                for block in message.content
                if block.type == "text" and block.text
            ]
            if content:
                _append_user(wire_messages, content)
            continue

        if isinstance(message, AssistantMessage):
            content = _assistant_content(message, provider, options.model)
            if content:
                wire_messages.append({"role": "assistant", "content": content})
            continue

        if isinstance(message, ToolResultMessage):
            content = [
                {
                    "type": "tool_result",
                    "tool_use_id": message.tool_call_id,
                    "content": [
                        {"type": "text", "text": block.text}
                        for block in message.content
                    ],
                    **({"is_error": True} if message.is_error else {}),
                }
            ]
            _append_user(wire_messages, content)
            continue

        raise LlmError.create(
            f"Messages cannot represent message role {message.role}",
            INVALID_REQUEST,
        )

    _validate_tool_pairing(wire_messages)
    system = "\n\n".join(part for part in system_parts if part)
    effort = options.reasoning_effort
    if effort is not None and effort not in _SUPPORTED_EFFORTS:
        raise LlmError.create(
            f"Messages does not support reasoning effort {effort!r}",
            UNSUPPORTED_REASONING_EFFORT,
        )
    thinking_enabled = effort in {"low", "high", "max"}
    body: dict[str, Any] = {
        "model": options.model,
        "stream": True,
        "max_tokens": max_tokens,
        "messages": wire_messages,
    }
    if system:
        body["system"] = system
    if effort == "off":
        body["thinking"] = {"type": "disabled"}
    elif thinking_enabled:
        body["thinking"] = {"type": "enabled"}
        if supports_output_effort:
            body["output_config"] = {"effort": effort}
    if options.temperature is not None and effort == "off":
        body["temperature"] = options.temperature
    if options.stop is not None:
        body["stop_sequences"] = list(options.stop)
    if options.tools:
        tools = []
        for tool in options.tools:
            if tool.defer_loading:
                raise LlmError.create(
                    "Messages does not support deferred tools",
                    INVALID_REQUEST,
                )
            tools.append(
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": dict(tool.parameters),
                }
            )
        body["tools"] = tools
    return body


def _system_text(content: Sequence[ContentBlock]) -> str:
    return "\n\n".join(
        block.text for block in content if block.type == "text" and block.text
    )


def _assistant_content(
    message: AssistantMessage,
    provider: str,
    model: str,
) -> list[dict[str, Any]]:
    replay = read_replay(message, provider, model)
    content: list[dict[str, Any]] = []
    for index, block in enumerate(message.content):
        if block.type == "text":
            if block.text:
                content.append({"type": "text", "text": block.text})
            continue
        if block.type == "reasoning":
            signature = replay[index].signature if replay is not None else None
            if signature:
                content.append(
                    {
                        "type": "thinking",
                        "thinking": block.text,
                        "signature": signature,
                    }
                )
            continue
        if block.type == "tool-call":
            content.append(
                {
                    "type": "tool_use",
                    "id": block.id,
                    "name": block.name,
                    "input": _tool_input(block),
                }
            )
            continue
        raise LlmError.create(
            f"Messages cannot represent assistant block {block.type}",
            INVALID_REQUEST,
        )
    return content


def _tool_input(block: ToolCallBlock) -> dict[str, Any]:
    try:
        value = json.loads(block.arguments)
    except (json.JSONDecodeError, TypeError) as error:
        raise LlmError.create(
            "Messages history tool call arguments are not valid JSON",
            INVALID_REQUEST,
        ) from error
    if not isinstance(value, Mapping):
        raise LlmError.create(
            "Messages history tool call arguments must be a JSON object",
            INVALID_REQUEST,
        )
    return dict(value)


def _append_user(
    wire_messages: list[dict[str, Any]],
    content: Sequence[Mapping[str, Any]],
) -> None:
    if wire_messages and wire_messages[-1]["role"] == "user":
        combined = wire_messages[-1]["content"] + [dict(block) for block in content]
        results = [
            block for block in combined if block.get("type") == "tool_result"
        ]
        others = [block for block in combined if block.get("type") != "tool_result"]
        wire_messages[-1]["content"] = results + others
        return
    wire_messages.append(
        {"role": "user", "content": [dict(block) for block in content]}
    )


def _validate_tool_pairing(wire_messages: Sequence[Mapping[str, Any]]) -> None:
    pending: set[str] = set()
    for message in wire_messages:
        role = message.get("role")
        content = message.get("content")
        if not isinstance(content, list):
            raise LlmError.create("Messages content must be an array", INVALID_REQUEST)
        if role == "assistant":
            calls = [
                block
                for block in content
                if isinstance(block, Mapping) and block.get("type") == "tool_use"
            ]
            ids = [str(block.get("id", "")) for block in calls]
            if any(not call_id for call_id in ids) or len(set(ids)) != len(ids):
                raise LlmError.create(
                    "Messages tool_use ids must be non-empty and unique",
                    INVALID_REQUEST,
                )
            if pending:
                raise LlmError.create(
                    "Messages assistant tool_use is missing its tool_result turn",
                    INVALID_REQUEST,
                )
            pending = set(ids)
            continue
        if role == "user":
            results = [
                block
                for block in content
                if isinstance(block, Mapping) and block.get("type") == "tool_result"
            ]
            for block in results:
                call_id = str(block.get("tool_use_id", ""))
                if call_id not in pending:
                    raise LlmError.create(
                        "Messages tool_result has no matching tool_use",
                        INVALID_REQUEST,
                    )
                pending.remove(call_id)
            if pending:
                raise LlmError.create(
                    "Messages tool_use needs immediate matching tool_results",
                    INVALID_REQUEST,
                )
    if pending:
        raise LlmError.create(
            "Messages history ends with unresolved tool_use",
            INVALID_REQUEST,
        )


__all__ = ["serialize_request"]
