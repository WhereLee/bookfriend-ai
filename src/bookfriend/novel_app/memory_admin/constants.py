"""记忆管理员常量登记表（docs/memory-admin-architecture.md §4）。

跨上下文共享的元数据/工具名/上限常量定义在叶子模块
``novel_app.shared_contracts``，这里统一重导出，保持管理员模块的公开常量面稳定。
"""

from __future__ import annotations

from ..shared_contracts import (
    ADMIN_LIST_PAGES_DEFAULT_LIMIT,
    ADMIN_LIST_PAGES_MAX_LIMIT,
    ADMIN_MERGE_MAX_PAGES,
    ADMIN_ONLY_TOOL_NAMES,
    ADMIN_PAGE_REVISIONS_LIMIT,
    ADMIN_QUERY_MAX_CHARS,
    ADMIN_REASON_MAX_CHARS,
    MEMORY_ADMIN_AGENT_KIND,
    MEMORY_ADMIN_TOOL_NAMES,
)

MEMORY_ADMIN_PROMPT_VERSION = "memory-admin-v0.1"
MEMORY_ADMIN_DOMAIN_ID = "novel-memory-admin"
MEMORY_ADMIN_CONTEXT_NAME = "memory-admin-domain"
ADMIN_TOOL_TIMEOUT_S = 30.0

__all__ = [
    "MEMORY_ADMIN_AGENT_KIND",
    "MEMORY_ADMIN_PROMPT_VERSION",
    "MEMORY_ADMIN_DOMAIN_ID",
    "MEMORY_ADMIN_CONTEXT_NAME",
    "ADMIN_LIST_PAGES_DEFAULT_LIMIT",
    "ADMIN_LIST_PAGES_MAX_LIMIT",
    "ADMIN_PAGE_REVISIONS_LIMIT",
    "ADMIN_REASON_MAX_CHARS",
    "ADMIN_QUERY_MAX_CHARS",
    "ADMIN_MERGE_MAX_PAGES",
    "ADMIN_TOOL_TIMEOUT_S",
    "ADMIN_ONLY_TOOL_NAMES",
    "MEMORY_ADMIN_TOOL_NAMES",
]
