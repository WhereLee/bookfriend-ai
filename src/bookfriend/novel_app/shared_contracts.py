"""跨上下文共享的会话与工具契约（叶子模块，仅依赖标准库）。

``novel_app.memory``、``novel_app.memory_admin``、``novel_app.policy`` 与
``novel_app.domain`` 都需要同一份会话元数据键、管理员工具名与共享上限；
把这些常量放在这里可以避免任一上下文为了一个常量而导入另一个上下文的包，
也避免 ``__init__.py`` 初始化链造成隐式耦合。本模块不得导入任何
``bookfriend`` 模块。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

AGENT_KIND_METADATA_KEY = "agentKind"
BOOK_ID_METADATA_KEY = "bookId"
MEMORY_ADMIN_AGENT_KIND = "memory_admin"

ADMIN_LIST_PAGES_DEFAULT_LIMIT = 20
ADMIN_LIST_PAGES_MAX_LIMIT = 50
ADMIN_PAGE_REVISIONS_LIMIT = 20
ADMIN_REASON_MAX_CHARS = 500
ADMIN_QUERY_MAX_CHARS = 100
ADMIN_MERGE_MAX_PAGES = 8

ADMIN_ONLY_TOOL_NAMES = (
    "list_memory_pages",
    "list_memory_points",
    "read_memory_page",
    "read_memory_point",
    "update_memory_page",
    "merge_memory_pages",
    "retire_memory_page",
    "restore_memory_page",
    "revert_memory_page",
    "update_memory_point",
    "retire_memory_point",
    "restore_memory_point",
    "revert_memory_point",
)

MEMORY_ADMIN_TOOL_NAMES = (
    "list_memory_pages",
    "list_memory_points",
    "read_memory_page",
    "read_memory_point",
    "search_conversation",
    "search_wiki",
    "update_memory_page",
    "merge_memory_pages",
    "retire_memory_page",
    "restore_memory_page",
    "revert_memory_page",
    "update_memory_point",
    "retire_memory_point",
    "restore_memory_point",
    "revert_memory_point",
)


def is_memory_admin_header(header: Any) -> bool:
    """判断会话 header（对象或 JSON dict）是否属于记忆管理员会话。"""
    if header is None:
        return False
    if isinstance(header, Mapping):
        metadata = header.get("metadata")
    else:
        metadata = getattr(header, "metadata", None)
    if not isinstance(metadata, Mapping):
        return False
    return metadata.get(AGENT_KIND_METADATA_KEY) == MEMORY_ADMIN_AGENT_KIND


__all__ = [
    "ADMIN_LIST_PAGES_DEFAULT_LIMIT",
    "ADMIN_LIST_PAGES_MAX_LIMIT",
    "ADMIN_MERGE_MAX_PAGES",
    "ADMIN_ONLY_TOOL_NAMES",
    "ADMIN_PAGE_REVISIONS_LIMIT",
    "ADMIN_QUERY_MAX_CHARS",
    "ADMIN_REASON_MAX_CHARS",
    "AGENT_KIND_METADATA_KEY",
    "BOOK_ID_METADATA_KEY",
    "MEMORY_ADMIN_AGENT_KIND",
    "MEMORY_ADMIN_TOOL_NAMES",
    "is_memory_admin_header",
]
