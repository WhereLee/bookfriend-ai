from __future__ import annotations

from typing import Any, Mapping

from ..harness.session.types import SessionHeader
from ..harness.tools import ToolRegistry
from ..local.errors import LocalError, LocalValidationError
from ..novel.errors import NovelError
from ..novel.service import NovelLibrary
from .shared_contracts import (
    ADMIN_ONLY_TOOL_NAMES,
    AGENT_KIND_METADATA_KEY,
    BOOK_ID_METADATA_KEY,
    MEMORY_ADMIN_AGENT_KIND,
    MEMORY_ADMIN_TOOL_NAMES,
    is_memory_admin_header,
)

NOVEL_BOOK_METADATA_KEY = BOOK_ID_METADATA_KEY
NOVEL_TOOL_NAMES = (
    "list_books",
    "list_chapters",
    "read_chapter",
    "search_text",
    "read_wiki_page",
    "save_memory",
    "search_conversation",
    "search_wiki",
    "search_memory_points",
)
NOVEL_HIDDEN_TOOL_NAMES = frozenset(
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
        if AGENT_KIND_METADATA_KEY in result:
            raw_kind = result[AGENT_KIND_METADATA_KEY]
            if not isinstance(raw_kind, str):
                raise LocalValidationError("agentKind 必须是字符串")
            if raw_kind != MEMORY_ADMIN_AGENT_KIND:
                raise LocalValidationError("agentKind 只能是 memory_admin")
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
        result.pop("mode", None)
        return result

    def tool_filter(self, header: SessionHeader) -> tuple[str, ...] | None:
        if is_memory_admin_header(header):
            return MEMORY_ADMIN_TOOL_NAMES
        if self._tools is None:
            return NOVEL_TOOL_NAMES
        return tuple(
            tool.name
            for tool in self._tools.get_all()
            if tool.name not in NOVEL_HIDDEN_TOOL_NAMES
            and tool.name not in ADMIN_ONLY_TOOL_NAMES
        )

    def view_fields(self, header: SessionHeader) -> Mapping[str, Any]:
        metadata = getattr(header, "metadata", None)
        book_id = None
        if isinstance(metadata, Mapping):
            raw = metadata.get(NOVEL_BOOK_METADATA_KEY)
            if isinstance(raw, str) and raw.strip():
                book_id = raw.strip()
        if is_memory_admin_header(header):
            return {
                "bookId": book_id,
                "agentKind": MEMORY_ADMIN_AGENT_KIND,
                "memoryScope": "book" if book_id else "user",
            }
        return {"bookId": book_id}


__all__ = [
    "ADMIN_ONLY_TOOL_NAMES",
    "AGENT_KIND_METADATA_KEY",
    "MEMORY_ADMIN_AGENT_KIND",
    "MEMORY_ADMIN_TOOL_NAMES",
    "NOVEL_BOOK_METADATA_KEY",
    "NOVEL_HIDDEN_TOOL_NAMES",
    "NOVEL_TOOL_NAMES",
    "NovelSessionPolicy",
    "is_memory_admin_header",
]
