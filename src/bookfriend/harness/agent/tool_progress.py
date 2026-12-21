from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ..llm.types import BlockEnd, BlockStart, StreamChunk, ToolCallBlock, ToolCallDelta
from ..standards import TOOL_PROGRESS_DETAIL_MAX_CHARS

_DETAIL_KEYS = (
    "description",
    "title",
    "objective",
    "task",
    "query",
    "prompt",
    "name",
    "path",
    "command",
)
_KEY_PATTERNS = {
    key: re.compile(r'(?<!\\)"' + re.escape(key) + r'"\s*:\s*"')
    for key in _DETAIL_KEYS
}
_ESCAPES = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "b": "\b",
    "f": "\f",
    '"': '"',
    "\\": "\\",
    "/": "/",
}


@dataclass
class _Draft:
    index: int
    call_id: str = ""
    name: str = ""
    arguments: str = ""
    detail: str = ""
    complete: bool = False
    announced: bool = False
    dirty: bool = False

    def snapshot(self) -> dict[str, Any]:
        return {
            "kind": "tool",
            "phase": "ready" if self.complete else "preparing",
            "index": self.index,
            "callId": self.call_id,
            "name": self.name,
            "detail": self.detail,
            "argsChars": len(self.arguments),
            "argsComplete": self.complete,
        }


def _partial_string(arguments: str, key: str) -> str | None:
    match = _KEY_PATTERNS[key].search(arguments)
    if match is None:
        return None
    raw = arguments[match.end():]
    chars: list[str] = []
    limit = TOOL_PROGRESS_DETAIL_MAX_CHARS * 2
    index = 0
    while index < len(raw) and len(chars) < limit:
        char = raw[index]
        if char == '"':
            break
        if char == "\\":
            if index + 1 >= len(raw):
                break
            escaped = raw[index + 1]
            if escaped == "u":
                hex_digits = raw[index + 2:index + 6]
                if len(hex_digits) < 4:
                    break
                try:
                    chars.append(chr(int(hex_digits, 16)))
                except ValueError:
                    break
                index += 6
                continue
            chars.append(_ESCAPES.get(escaped, escaped))
            index += 2
            continue
        chars.append(char)
        index += 1
    text = " ".join("".join(chars).split())
    if not text:
        return None
    if len(text) > TOOL_PROGRESS_DETAIL_MAX_CHARS:
        return text[: TOOL_PROGRESS_DETAIL_MAX_CHARS - 1].rstrip() + "…"
    return text


def _extract_detail(arguments: str) -> str:
    if not arguments:
        return ""
    for key in _DETAIL_KEYS:
        detail = _partial_string(arguments, key)
        if detail:
            return detail
    return ""


class ToolProgressTracker:
    def __init__(self) -> None:
        self._drafts: dict[int, _Draft] = {}

    @property
    def active(self) -> bool:
        return bool(self._drafts)

    def reset(self) -> None:
        self._drafts.clear()

    def observe(self, chunk: StreamChunk) -> str | None:
        if isinstance(chunk, BlockStart):
            if chunk.block_type == "tool-call" and chunk.index not in self._drafts:
                self._drafts[chunk.index] = _Draft(index=chunk.index)
            return None
        if isinstance(chunk, ToolCallDelta):
            return self._observe_delta(chunk)
        if isinstance(chunk, BlockEnd) and isinstance(chunk.block, ToolCallBlock):
            return self._observe_block_end(chunk.index, chunk.block)
        return None

    def _observe_delta(self, chunk: ToolCallDelta) -> str | None:
        draft = self._drafts.get(chunk.index)
        if draft is None:
            draft = _Draft(index=chunk.index)
            self._drafts[chunk.index] = draft
        changed = False
        if chunk.id and draft.call_id != chunk.id:
            draft.call_id = chunk.id
            changed = True
        if chunk.name and draft.name != chunk.name:
            draft.name = chunk.name
            changed = True
        if chunk.arguments_delta:
            draft.arguments += chunk.arguments_delta
            changed = True
        detail = _extract_detail(draft.arguments)
        if detail != draft.detail:
            draft.detail = detail
            changed = True
        if not changed and draft.announced:
            return None
        if not draft.announced:
            if not (draft.name or draft.call_id or draft.arguments):
                return None
            draft.announced = True
            draft.dirty = True
            return "start"
        if draft.complete:
            return None
        draft.dirty = True
        return "update"

    def _observe_block_end(self, index: int, block: ToolCallBlock) -> str:
        draft = self._drafts.get(index)
        if draft is None:
            draft = _Draft(index=index)
            self._drafts[index] = draft
        if block.id:
            draft.call_id = block.id
        if block.name:
            draft.name = block.name
        if block.arguments:
            draft.arguments = block.arguments
        draft.detail = _extract_detail(draft.arguments) or draft.detail
        draft.complete = True
        draft.announced = True
        draft.dirty = True
        return "ready"

    def snapshots(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for index in sorted(self._drafts):
            draft = self._drafts[index]
            if not draft.announced or not draft.dirty:
                continue
            draft.dirty = False
            result.append(draft.snapshot())
        return result


__all__ = ["ToolProgressTracker"]
