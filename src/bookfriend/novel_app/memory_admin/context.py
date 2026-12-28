"""记忆管理员 PromptContext（docs/memory-admin-architecture.md §2.3）。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from bookfriend.harness.context import AssembleContext, PromptContext

from ..shared_contracts import (
    BOOK_ID_METADATA_KEY,
    is_memory_admin_header,
)
from .constants import MEMORY_ADMIN_CONTEXT_NAME
from .prompts import MEMORY_ADMIN_SYSTEM_PROMPT

if TYPE_CHECKING:  # pragma: no cover - 仅供类型检查
    from .ports import MemoryAdminBox

_SUBAGENT_ORIGIN = "subagent"

_USER_SCOPE_LINE = (
    "当前管理范围：跨书通用（user）记忆页。"
    "只能查看、修改、合并、遗忘、恢复或回退 user 作用域记忆页。"
)
_DISABLED_LINE = (
    "记忆系统当前未启用：你暂时无法读取或修改任何记忆页；"
    "如读者询问，请如实说明记忆功能未启用，不要编造记忆内容。"
)


def _book_id_from_header(header: Any) -> str | None:
    metadata = getattr(header, "metadata", None)
    if not isinstance(metadata, Mapping):
        return None
    value = metadata.get(BOOK_ID_METADATA_KEY)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def build_memory_admin_prompt_context(
    box: "MemoryAdminBox",
    *,
    book_title_resolver: Callable[[str], str | None] | None = None,
) -> PromptContext:
    def render(assembly: AssembleContext) -> str:
        session = getattr(assembly, "session", None)
        if session is None:
            return ""
        header = getattr(session, "header", None)
        if getattr(header, "origin", None) == _SUBAGENT_ORIGIN:
            return ""
        if not is_memory_admin_header(header):
            return ""

        book_id = _book_id_from_header(header)
        if book_id is not None:
            title = book_id
            if book_title_resolver is not None:
                try:
                    resolved = book_title_resolver(book_id)
                except Exception:
                    resolved = None
                if isinstance(resolved, str) and resolved.strip():
                    title = resolved.strip()
            scope_line = (
                f"当前管理范围：《{title}》（book_id={book_id}）这本书的记忆页，"
                "以及与这本书一起生效的跨书通用（user）记忆页。"
                "作用域调整只能在这本书与跨书通用之间进行。"
            )
        else:
            scope_line = _USER_SCOPE_LINE

        parts = [MEMORY_ADMIN_SYSTEM_PROMPT, scope_line]
        if getattr(box.settings, "enabled", None) is False:
            parts.append(_DISABLED_LINE)
        return "\n\n".join(parts)

    return PromptContext(
        name=MEMORY_ADMIN_CONTEXT_NAME,
        order=20,
        text=render,
        interpolate=False,
        channel="memory-admin",
    )


__all__ = ["build_memory_admin_prompt_context"]
