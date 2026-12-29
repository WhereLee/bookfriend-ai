"""记忆管理员 DomainPack 装配（组合入口，禁止在此启动后台资源）。"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from bookfriend.harness.domain import DomainPack

from .constants import MEMORY_ADMIN_CONTEXT_NAME, MEMORY_ADMIN_DOMAIN_ID
from .context import build_memory_admin_prompt_context
from .tools import build_memory_admin_tools

if TYPE_CHECKING:  # pragma: no cover - 仅供类型检查
    from .ports import MemoryAdminBox


def build_memory_admin_domain(
    box: "MemoryAdminBox",
    *,
    book_title_resolver: Callable[[str], str | None] | None = None,
) -> DomainPack:
    """构造仅含 13 个管理员专属工具的管理员 DomainPack（共享只读工具留在记忆域）。"""
    admin_context = build_memory_admin_prompt_context(
        box, book_title_resolver=book_title_resolver
    )
    return DomainPack(
        id=MEMORY_ADMIN_DOMAIN_ID,
        name="记忆管理员",
        order=16,
        tools=build_memory_admin_tools(box),
        prompt_contexts=(admin_context,),
    )


__all__ = ["MEMORY_ADMIN_CONTEXT_NAME", "MEMORY_ADMIN_DOMAIN_ID", "build_memory_admin_domain"]
