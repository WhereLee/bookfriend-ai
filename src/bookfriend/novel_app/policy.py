from __future__ import annotations

from typing import Any, Mapping

from ..harness.session.types import SessionHeader
from ..harness.tools import ToolRegistry
from ..local.errors import LocalError, LocalValidationError
from ..novel.errors import NovelError
from ..novel.service import NovelLibrary
from .mode import (
    DEFAULT_NOVEL_MODE,
    NOVEL_MODE_METADATA_KEY,
    NOVEL_MODE_REGULAR,
    metadata_novel_mode,
    normalize_novel_mode,
)

NOVEL_BOOK_METADATA_KEY = "bookId"
NOVEL_TOOL_NAMES = (
    "list_books",
    "list_chapters",
    "read_chapter",
    "search_text",
)
REGULAR_HIDDEN_TOOL_NAMES = frozenset(
    {
        "subagent",
        "send_message",
        "list_agents",
        "interrupt_agent",
        "wait_agent",
        "job_output",
        "job_list",
        "job_kill",
    }
)


class NovelSessionPolicy:
    def __init__(self, library: NovelLibrary) -> None:
        self._library = library
        self._tools: ToolRegistry | None = None

    @property
    def library(self) -> NovelLibrary:
        return self._library

    def bind_tools(self, tools: ToolRegistry) -> None:
        self._tools = tools

    def prepare_metadata(self, metadata: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(metadata, Mapping):
            raise LocalValidationError("metadata must be a JSON object")
        result = dict(metadata)
        raw_book = result.get(NOVEL_BOOK_METADATA_KEY)
        if raw_book is not None:
            if not isinstance(raw_book, str):
                raise LocalValidationError("bookId must be a string")
            cleaned = raw_book.strip()
            if cleaned:
                try:
                    self._library.validate_book(cleaned)
                except NovelError as exc:
                    if exc.code == "BOOK_NOT_FOUND":
                        raise LocalError(exc.message, code="BOOK_NOT_FOUND") from exc
                    raise LocalValidationError(exc.message) from exc
                result[NOVEL_BOOK_METADATA_KEY] = cleaned
            else:
                result.pop(NOVEL_BOOK_METADATA_KEY, None)
        else:
            result.pop(NOVEL_BOOK_METADATA_KEY, None)
        raw_mode = result.get(NOVEL_MODE_METADATA_KEY)
        mode = DEFAULT_NOVEL_MODE
        if raw_mode is not None:
            if not isinstance(raw_mode, str):
                raise LocalValidationError("mode must be regular or research")
            if raw_mode.strip():
                normalized = normalize_novel_mode(raw_mode)
                if normalized is None:
                    raise LocalValidationError("mode must be regular or research")
                mode = normalized
        result[NOVEL_MODE_METADATA_KEY] = mode
        return result

    def tool_filter(self, header: SessionHeader) -> tuple[str, ...] | None:
        if metadata_novel_mode(getattr(header, "metadata", None)) != NOVEL_MODE_REGULAR:
            return None
        if self._tools is None:
            return NOVEL_TOOL_NAMES
        return tuple(
            tool.name
            for tool in self._tools.get_all()
            if tool.name not in REGULAR_HIDDEN_TOOL_NAMES
        )

    def view_fields(self, header: SessionHeader) -> Mapping[str, Any]:
        metadata = getattr(header, "metadata", None)
        book_id = None
        if isinstance(metadata, Mapping):
            raw = metadata.get(NOVEL_BOOK_METADATA_KEY)
            if isinstance(raw, str) and raw.strip():
                book_id = raw.strip()
        return {
            "bookId": book_id,
            "mode": metadata_novel_mode(metadata),
        }


__all__ = [
    "NOVEL_BOOK_METADATA_KEY",
    "NOVEL_TOOL_NAMES",
    "NovelSessionPolicy",
    "REGULAR_HIDDEN_TOOL_NAMES",
]
