"""记忆管理员依赖端口（Protocol）。

管理员工具只依赖本协议描述的读写能力与最小运行时持有者形状，
不直接依赖 ``MemoryServiceFacade`` 具体类或 ``memory.lifecycle`` 装配模块；
具体门面由 ``novel_app.feature`` 在组合根注入。接口使用结构化类型（Protocol），
运行时无需继承或显式注册。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:  # pragma: no cover - 仅供类型检查
    from ..memory.repo import (
        MemoryEvidence,
        MemoryPoint,
        MemoryPointEvidence,
        MemoryPointRevision,
        WikiPage,
        WikiRevision,
    )


class MemoryAdminService(Protocol):
    def admin_list_pages(
        self,
        *,
        bound_book_id: str | None,
        scope: str = "context",
        status: str = "all",
        query: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list["WikiPage"], int]: ...

    def admin_read_page(
        self, *, bound_book_id: str | None, page_id: str
    ) -> tuple["WikiPage", list["MemoryEvidence"], list["WikiRevision"]]: ...

    def admin_update_page(
        self,
        *,
        bound_book_id: str | None,
        page_id: str,
        base_version: int,
        title: str | None = None,
        summary: str | None = None,
        body_markdown: str | None = None,
        importance: int | None = None,
        scope: str | None = None,
        book_id: str | None = None,
        reason: str,
    ) -> "WikiPage": ...

    def admin_merge_pages(
        self,
        *,
        bound_book_id: str | None,
        page_ids: Any,
        versions: Any,
        target_page_id: str,
        title: str,
        summary: str,
        body_markdown: str,
        importance: int | None = None,
        reason: str,
    ) -> tuple["WikiPage", list["WikiPage"]]: ...

    def admin_retire_page(
        self,
        *,
        bound_book_id: str | None,
        page_id: str,
        base_version: int,
        reason: str,
    ) -> "WikiPage": ...

    def admin_restore_page(
        self,
        *,
        bound_book_id: str | None,
        page_id: str,
        base_version: int,
        reason: str,
    ) -> "WikiPage": ...

    def admin_revert_page(
        self,
        *,
        bound_book_id: str | None,
        page_id: str,
        base_version: int,
        target_version: int,
        reason: str,
    ) -> "WikiPage": ...

    def admin_list_points(
        self,
        *,
        bound_book_id: str | None,
        scope: str = "context",
        status: str = "all",
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list["MemoryPoint"], int]: ...

    def admin_read_point(
        self, *, bound_book_id: str | None, point_id: str
    ) -> tuple[
        "MemoryPoint",
        list["MemoryPointEvidence"],
        list["MemoryPointRevision"],
    ]: ...

    def admin_update_point(
        self,
        *,
        bound_book_id: str | None,
        point_id: str,
        base_version: int,
        content: str | None = None,
        importance: int | None = None,
        reason: str,
    ) -> "MemoryPoint": ...

    def admin_retire_point(
        self,
        *,
        bound_book_id: str | None,
        point_id: str,
        base_version: int,
        reason: str,
    ) -> "MemoryPoint": ...

    def admin_restore_point(
        self,
        *,
        bound_book_id: str | None,
        point_id: str,
        base_version: int,
        reason: str,
    ) -> "MemoryPoint": ...

    def admin_revert_point(
        self,
        *,
        bound_book_id: str | None,
        point_id: str,
        base_version: int,
        target_version: int,
        reason: str,
    ) -> "MemoryPoint": ...


class MemoryAdminBox(Protocol):
    settings: Any
    service: MemoryAdminService | None


__all__ = ["MemoryAdminBox", "MemoryAdminService"]
