"""记忆目录 PromptContext（Spec v2 §10.5 / §11.1）。

渲染闭包只捕获 ``MemoryRuntimeBox``；关闭/未就绪/读取异常/目录清空都有固定
可观测文本，避免旧目录快照残留，同时绝不抛出异常打断本轮对话组装。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from bookfriend.harness.context import AssembleContext, PromptContext

from ..shared_contracts import is_memory_admin_header

if TYPE_CHECKING:  # pragma: no cover - 仅供类型检查，避免与 lifecycle 循环导入
    from .lifecycle import MemoryRuntimeBox

log = logging.getLogger(__name__)

_BOOK_METADATA_KEY = "bookId"
_SUBAGENT_ORIGIN = "subagent"

_INDEX_HEADER = "以下为最新记忆目录；若上下文中存在更早的记忆目录，一律以本份为准。"
_CLEARED_INDEX_TEXT = (
    f"{_INDEX_HEADER}\n（当前长期记忆目录暂无条目。）"
)
_READ_FAILURE_TEXT = (
    "以下为最新记忆目录状态提示；若上下文中存在更早的记忆目录，一律以本份为准。\n"
    "（长期记忆目录本次读取失败，存储服务暂不可用；请勿依赖此前的记忆目录条目，"
    "可重试调用记忆工具确认。）"
)


def _book_id_from_header(header: Any) -> str | None:
    metadata = getattr(header, "metadata", None)
    if not isinstance(metadata, Mapping):
        return None
    value = metadata.get(_BOOK_METADATA_KEY)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def build_wiki_index_prompt_context(
    box: "MemoryRuntimeBox",
    *,
    book_title_resolver: Callable[[str], str | None] | None = None,
) -> PromptContext:
    """目录上下文；emitted_sessions 按 session 独立记录曾发出过的非空快照。"""
    emitted_lock = threading.Lock()
    emitted_sessions: set[str] = set()

    def resolve_book_title(book_id: str | None) -> str | None:
        if book_id is None or book_title_resolver is None:
            return None
        try:
            title = book_title_resolver(book_id)
        except Exception:
            return book_id
        if isinstance(title, str) and title.strip():
            return title.strip()
        return book_id

    def render(assembly: AssembleContext) -> str:
        session = getattr(assembly, "session", None)
        if session is None:
            return ""
        header = getattr(session, "header", None)
        if is_memory_admin_header(header):
            return ""
        if getattr(header, "origin", None) == _SUBAGENT_ORIGIN:
            return ""
        if box.settings.enabled is False:
            return ""

        session_id = getattr(session, "id", None)
        session_key = (
            session_id.strip()
            if isinstance(session_id, str) and session_id.strip()
            else None
        )
        book_id = _book_id_from_header(header)
        book_title = resolve_book_title(book_id)

        service = box.service
        if service is None:
            log.warning("wiki index unavailable: memory service is not ready")
            return _READ_FAILURE_TEXT
        try:
            text = service.render_index(book_id, book_title)
        except Exception as exc:
            log.warning("wiki index read failed: %s", type(exc).__name__)
            return _READ_FAILURE_TEXT

        if not isinstance(text, str) or not text.strip():
            if session_key is not None:
                with emitted_lock:
                    emitted_before = session_key in emitted_sessions
                if emitted_before:
                    return _CLEARED_INDEX_TEXT
            return ""
        if session_key is not None:
            with emitted_lock:
                emitted_sessions.add(session_key)
        return text

    return PromptContext(
        name="memory-wiki-index",
        order=25,
        text=render,
        required=False,
        interpolate=False,
        channel="wiki-index",
    )


__all__ = ["build_wiki_index_prompt_context"]
