from __future__ import annotations

from typing import Any

from bookfriend.prompts import untrusted_block, wrap_tool_result

_WRAPPED_PREFIX = "<untrusted-data"
_TEXT_CONTEXT_KINDS = frozenset({"compact-checkpoint"})


def _wrap_blocks(
    record: dict[str, Any],
    content: Any,
    builder: Any,
) -> dict[str, Any]:
    if not isinstance(content, list):
        return record
    blocks: list[Any] = []
    for block in content:
        if (
            isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
            and block["text"]
            and not block["text"].lstrip().startswith(_WRAPPED_PREFIX)
        ):
            blocks.append({**block, "text": builder(block["text"])})
        else:
            blocks.append(block)
    return {**record, "content": blocks}


def wrap_untrusted_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    tool_names: dict[str, str] = {}
    wrapped: list[dict[str, Any]] = []
    for record in records:
        if not isinstance(record, dict):
            wrapped.append(record)
            continue
        role = record.get("role")
        if role == "assistant":
            content = record.get("content")
            if isinstance(content, list):
                for block in content:
                    if (
                        isinstance(block, dict)
                        and block.get("type") == "tool-call"
                        and isinstance(block.get("id"), str)
                        and isinstance(block.get("name"), str)
                    ):
                        tool_names[block["id"]] = block["name"]
        elif role == "tool":
            call_id = record.get("toolCallId")
            tool_name = (
                tool_names.get(call_id, "unknown")
                if isinstance(call_id, str)
                else "unknown"
            )
            record = _wrap_blocks(
                record,
                record.get("content"),
                lambda text, name=tool_name: wrap_tool_result(name, text),
            )
        elif role == "user":
            source = record.get("source")
            if (
                isinstance(source, dict)
                and source.get("kind") in _TEXT_CONTEXT_KINDS
            ):
                kind = str(source.get("kind"))
                record = _wrap_blocks(
                    record,
                    record.get("content"),
                    lambda text, name=kind: untrusted_block(
                        f"context-{name}", text, max_chars=0
                    ),
                )
        wrapped.append(record)
    return wrapped


__all__ = ["wrap_untrusted_records"]
