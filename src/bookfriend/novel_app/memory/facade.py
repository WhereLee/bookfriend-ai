"""记忆服务门面（Spec v2 §11.1 / V3 增补 / memory-admin §5.3）。

把记忆仓储、wiki 存储、抽取器、worker、结构化回忆与投影器聚合为唯一调用门面，
供书友工具、管理员工具与 HTTP 路由共同使用；本模块不负责启动/关闭生命周期，
也不导入 FastAPI 路由、SQLite 连接管理或后台线程实现。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from typing import Any

from bookfriend.local.errors import LocalError

from ..shared_contracts import (
    ADMIN_LIST_PAGES_DEFAULT_LIMIT,
    ADMIN_LIST_PAGES_MAX_LIMIT,
    ADMIN_MERGE_MAX_PAGES,
    ADMIN_PAGE_REVISIONS_LIMIT,
    ADMIN_QUERY_MAX_CHARS,
    ADMIN_REASON_MAX_CHARS,
)
from . import constants
from .config import MemorySettings
from .extractor import MemoryExtractor
from .ingest import ConversationProjector
from .repo import (
    MemoryConfigError,
    MemoryEvidence,
    MemoryPoint,
    MemoryInvalidInputError,
    MemoryPageNotFoundError,
    MemoryPointNotFoundError,
    MemoryRepoConflictError,
    WikiPage,
)
from .retrieval import ConversationRecallEngine, ConversationRecallOutcome
from .review import ReviewReport, page_strength
from .point_search import MemoryPointBrowseEngine, MemoryPointBrowseOutcome
from .wiki_search import WikiBrowseOutcome
from .wiki_store import WikiStore
from .worker import MemoryWorker

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 序列化辅助
# ---------------------------------------------------------------------------


def _page_summary_payload(page: WikiPage, now_ms: int) -> dict[str, Any]:
    return {
        "id": page.id,
        "scope": page.scope,
        "bookId": page.book_id,
        "title": page.title,
        "summary": page.summary,
        "origin": page.origin,
        "status": page.status,
        "version": page.version,
        "createdAtMs": page.created_at_ms,
        "updatedAtMs": page.updated_at_ms,
        "importance": page.importance,
        "accessCount": page.access_count,
        "lastAccessedAtMs": page.last_accessed_at_ms,
        "strength": round(float(page_strength(page, now_ms)), 4),
    }


def _cooldown_payload(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {"active": False, "untilMs": None, "lastError": None}
    until_raw = raw.get("until_ms")
    until_ms = int(until_raw) if type(until_raw) is int else None
    last_error_raw = raw.get("last_error")
    last_error = last_error_raw if isinstance(last_error_raw, str) else None
    active = until_ms is not None and int(time.time() * 1000) < until_ms
    return {"active": active, "untilMs": until_ms, "lastError": last_error}


# ---------------------------------------------------------------------------
# 记忆管理员校验辅助（docs/memory-admin-architecture.md §5.1 / §5.3）
# ---------------------------------------------------------------------------


def _admin_page_accessible(page: WikiPage, bound_book_id: str | None) -> bool:
    if page.scope == "user":
        return True
    return (
        page.scope == "book"
        and isinstance(bound_book_id, str)
        and bool(bound_book_id)
        and page.book_id == bound_book_id
    )


def _admin_clean_page_id(page_id: Any) -> str:
    if not isinstance(page_id, str) or not page_id.strip():
        raise MemoryInvalidInputError("page_id 必须是非空字符串")
    return page_id.strip()


def _admin_clean_positive_version(value: Any, name: str) -> int:
    if type(value) is not int or value < 1:
        raise MemoryInvalidInputError(f"{name} 必须是正整数")
    return value


def _admin_clean_reason(reason: Any) -> str:
    if not isinstance(reason, str):
        raise MemoryInvalidInputError("reason 必须是非空字符串")
    cleaned = reason.strip()
    if not cleaned:
        raise MemoryInvalidInputError("reason 必须是非空字符串")
    if len(cleaned) > ADMIN_REASON_MAX_CHARS:
        raise MemoryInvalidInputError(
            f"reason 不能超过 {ADMIN_REASON_MAX_CHARS} 个字符"
        )
    return cleaned


def _admin_clean_text(value: Any, name: str, max_chars: int) -> str:
    if not isinstance(value, str):
        raise MemoryInvalidInputError(f"{name} 必须是字符串")
    cleaned = value.strip()
    if not cleaned:
        raise MemoryInvalidInputError(f"{name} 不能为空")
    if len(cleaned) > max_chars:
        raise MemoryInvalidInputError(f"{name} 不能超过 {max_chars} 个字符")
    return cleaned


def _admin_clean_importance(value: Any) -> int:
    if type(value) is not int or not (
        constants.WIKI_IMPORTANCE_MIN <= value <= constants.WIKI_IMPORTANCE_MAX
    ):
        raise MemoryInvalidInputError(
            "importance 必须是 "
            f"{constants.WIKI_IMPORTANCE_MIN} 到 "
            f"{constants.WIKI_IMPORTANCE_MAX} 之间的整数"
        )
    return value


def _admin_point_accessible(point: Any, bound_book_id: str | None) -> bool:
    if point.scope == "user":
        return True
    return (
        point.scope == "book"
        and isinstance(bound_book_id, str)
        and bool(bound_book_id)
        and point.book_id == bound_book_id
    )


def _admin_clean_point_id(point_id: Any) -> str:
    if not isinstance(point_id, str) or not point_id.strip():
        raise MemoryInvalidInputError("point_id 必须是非空字符串")
    return point_id.strip()


def _admin_point_not_found() -> MemoryPointNotFoundError:
    return MemoryPointNotFoundError("未找到指定的记忆点，或该点不在当前管理范围")


def _admin_page_not_found() -> MemoryPageNotFoundError:
    return MemoryPageNotFoundError("未找到指定的记忆页，或该页已失效")


# ---------------------------------------------------------------------------
# 门面
# ---------------------------------------------------------------------------


def _join_budgeted_lines(
    header: str,
    entries: list[str],
    *,
    max_items: int,
    max_chars: int,
    omitted_template: str,
) -> str:
    lines = [header]
    used = len(header)
    included = 0
    omitted = 0
    for line in entries:
        if included >= max_items:
            omitted += 1
            continue
        if included > 0 and used + len(line) + 1 > max_chars:
            omitted += 1
            continue
        lines.append(line)
        used += len(line) + 1
        included += 1
    if omitted > 0:
        lines.append(omitted_template.format(omitted=omitted))
    return "\n".join(lines)


def _admin_clean_page_updates(
    title: str | None,
    summary: str | None,
    body_markdown: str | None,
    importance: int | None,
) -> tuple[str | None, str | None, str | None, int | None]:
    cleaned_title = (
        _admin_clean_text(title, "title", constants.B_TITLE_MAX_CHARS)
        if title is not None
        else None
    )
    cleaned_summary = (
        _admin_clean_text(summary, "summary", constants.B_SUMMARY_MAX_CHARS)
        if summary is not None
        else None
    )
    cleaned_body = (
        _admin_clean_text(body_markdown, "body_markdown", constants.B_BODY_MAX_CHARS)
        if body_markdown is not None
        else None
    )
    cleaned_importance = (
        _admin_clean_importance(importance) if importance is not None else None
    )
    return cleaned_title, cleaned_summary, cleaned_body, cleaned_importance


def _admin_resolve_target_scope(
    scope: str | None,
    book_id: str | None,
    bound_book_id: str | None,
) -> tuple[str | None, str | None]:
    if scope is None:
        return None, None
    if not isinstance(scope, str) or scope not in ("user", "book"):
        raise MemoryInvalidInputError("scope 只能是 user 或 book")
    if scope == "user":
        if book_id is not None:
            raise MemoryInvalidInputError("scope 为 user 时不能指定 book_id")
        return "user", None
    if not isinstance(book_id, str) or not book_id.strip():
        raise MemoryInvalidInputError("scope 为 book 时必须提供非空 book_id")
    cleaned_target_book = book_id.strip()
    if (
        not isinstance(bound_book_id, str)
        or not bound_book_id
        or cleaned_target_book != bound_book_id
    ):
        raise MemoryInvalidInputError("scope 为 book 时 book_id 必须是当前会话绑定的书")
    return "book", cleaned_target_book


def _admin_clean_page_updates(
    title: str | None,
    summary: str | None,
    body_markdown: str | None,
    importance: int | None,
) -> tuple[str | None, str | None, str | None, int | None]:
    cleaned_title = (
        _admin_clean_text(title, "title", constants.B_TITLE_MAX_CHARS)
        if title is not None
        else None
    )
    cleaned_summary = (
        _admin_clean_text(summary, "summary", constants.B_SUMMARY_MAX_CHARS)
        if summary is not None
        else None
    )
    cleaned_body = (
        _admin_clean_text(body_markdown, "body_markdown", constants.B_BODY_MAX_CHARS)
        if body_markdown is not None
        else None
    )
    cleaned_importance = (
        _admin_clean_importance(importance) if importance is not None else None
    )
    return cleaned_title, cleaned_summary, cleaned_body, cleaned_importance


def _admin_resolve_target_scope(
    scope: str | None,
    book_id: str | None,
    bound_book_id: str | None,
) -> tuple[str | None, str | None]:
    if scope is None:
        return None, None
    if not isinstance(scope, str) or scope not in ("user", "book"):
        raise MemoryInvalidInputError("scope 只能是 user 或 book")
    if scope == "user":
        if book_id is not None:
            raise MemoryInvalidInputError("scope 为 user 时不能指定 book_id")
        return "user", None
    if not isinstance(book_id, str) or not book_id.strip():
        raise MemoryInvalidInputError("scope 为 book 时必须提供非空 book_id")
    cleaned_target_book = book_id.strip()
    if (
        not isinstance(bound_book_id, str)
        or not bound_book_id
        or cleaned_target_book != bound_book_id
    ):
        raise MemoryInvalidInputError("scope 为 book 时 book_id 必须是当前会话绑定的书")
    return "book", cleaned_target_book


class MemoryServiceFacade:
    """A 侧工具与 HTTP 接口的唯一调用入口，全部转发真实存储/模型/后台组件。"""

    def __init__(
        self,
        *,
        settings: MemorySettings,
        repo: Any,
        wiki_store: WikiStore,
        extractor: MemoryExtractor,
        worker: MemoryWorker,
        search_engine: ConversationRecallEngine,
        projector: ConversationProjector,
        list_session_ids: Callable[[], list[str]],
        wiki_search_engine: Any = None,
        review_engine: Any = None,
        clock_ms: Callable[[], int] | None = None,
        book_exists: Callable[[str], bool] | None = None,
    ) -> None:
        self._settings = settings
        self._repo = repo
        self._wiki_store = wiki_store
        self._extractor = extractor
        self._worker = worker
        self._search_engine = search_engine
        self._projector = projector
        self._list_session_ids = list_session_ids
        self._wiki_search_engine = wiki_search_engine
        self._review_engine = review_engine
        self._clock_ms = clock_ms
        self._book_exists = book_exists

    def _now_ms(self) -> int:
        if self._clock_ms is not None:
            return int(self._clock_ms())
        return int(time.time() * 1000)

    # -- 记忆管理员门面（§5.1 / §5.3） ---------------------------------

    def admin_list_pages(
        self,
        *,
        bound_book_id: str | None,
        scope: str = "context",
        status: str = "all",
        query: str | None = None,
        limit: int = ADMIN_LIST_PAGES_DEFAULT_LIMIT,
        offset: int = 0,
    ) -> tuple[list[WikiPage], int]:
        if not isinstance(scope, str) or scope not in ("context", "user", "book"):
            raise MemoryInvalidInputError("scope 只能是 context、user 或 book")
        if not isinstance(status, str) or status not in (
            "all",
            "active",
            "dormant",
            "retired",
        ):
            raise MemoryInvalidInputError(
                "status 只能是 all、active、dormant 或 retired"
            )
        cleaned_query: str | None = None
        if query is not None:
            if not isinstance(query, str):
                raise MemoryInvalidInputError("query 必须是字符串")
            cleaned_query = query.strip()
            if not cleaned_query:
                raise MemoryInvalidInputError("query 不能为空")
            if len(cleaned_query) > ADMIN_QUERY_MAX_CHARS:
                raise MemoryInvalidInputError(
                    f"query 不能超过 {ADMIN_QUERY_MAX_CHARS} 个字符"
                )
        if type(limit) is not int or not (
            1 <= limit <= ADMIN_LIST_PAGES_MAX_LIMIT
        ):
            raise MemoryInvalidInputError(
                f"limit 必须是 1 到 {ADMIN_LIST_PAGES_MAX_LIMIT} 之间的整数"
            )
        if type(offset) is not int or offset < 0:
            raise MemoryInvalidInputError("offset 必须是非负整数")
        if scope == "book" and not (
            isinstance(bound_book_id, str) and bound_book_id.strip()
        ):
            raise MemoryInvalidInputError("book 作用域需要会话绑定一本书")
        status_filter = None if status == "all" else status
        return self._repo.admin_list_pages(
            scope=scope,
            bound_book_id=bound_book_id,
            status=status_filter,
            query=cleaned_query,
            limit=limit,
            offset=offset,
        )

    def admin_read_page(
        self, *, bound_book_id: str | None, page_id: str
    ) -> tuple[WikiPage, list[MemoryEvidence], list[Any]]:
        cleaned_page_id = _admin_clean_page_id(page_id)
        page = self._repo.admin_get_page(page_id=cleaned_page_id)
        if not _admin_page_accessible(page, bound_book_id):
            raise _admin_page_not_found()
        evidence = self._repo.list_page_evidence(page_id=page.id)
        revisions = self._repo.list_recent_revisions(
            page_id=page.id, limit=ADMIN_PAGE_REVISIONS_LIMIT
        )
        return page, evidence, revisions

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
    ) -> WikiPage:
        cleaned_page_id = _admin_clean_page_id(page_id)
        _admin_clean_positive_version(base_version, "base_version")
        cleaned_reason = _admin_clean_reason(reason)
        if not any(
            value is not None
            for value in (title, summary, body_markdown, importance, scope)
        ):
            raise MemoryInvalidInputError("没有需要修改的内容")
        if scope is None and book_id is not None:
            raise MemoryInvalidInputError("指定 book_id 时必须同时指定 scope")

        cleaned_title, cleaned_summary, cleaned_body, cleaned_importance = (
            _admin_clean_page_updates(title, summary, body_markdown, importance)
        )
        target_scope, target_book_id = _admin_resolve_target_scope(
            scope, book_id, bound_book_id
        )

        current = self._repo.admin_get_page(page_id=cleaned_page_id)
        if not _admin_page_accessible(current, bound_book_id):
            raise _admin_page_not_found()
        if current.status != "active":
            raise MemoryRepoConflictError("只有启用状态的记忆页可以修改")

        final_title = cleaned_title if cleaned_title is not None else current.title
        final_summary = (
            cleaned_summary if cleaned_summary is not None else current.summary
        )
        final_body = (
            cleaned_body if cleaned_body is not None else current.body_markdown
        )
        final_importance = (
            cleaned_importance
            if cleaned_importance is not None
            else current.importance
        )
        final_scope = (
            target_scope if target_scope is not None else current.scope
        )
        final_book_id = (
            target_book_id if target_scope is not None else current.book_id
        )
        if (
            final_title,
            final_summary,
            final_body,
            final_importance,
            final_scope,
            final_book_id,
        ) == (
            current.title,
            current.summary,
            current.body_markdown,
            current.importance,
            current.scope,
            current.book_id,
        ):
            raise MemoryInvalidInputError("没有需要修改的内容")

        return self._repo.admin_update_page(
            page_id=current.id,
            expected_version=base_version,
            title=final_title,
            summary=final_summary,
            body_markdown=final_body,
            importance=final_importance,
            scope=final_scope,
            book_id=final_book_id,
            reason=cleaned_reason,
            now_ms=self._now_ms(),
        )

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
    ) -> tuple[WikiPage, list[WikiPage]]:
        if not isinstance(page_ids, (list, tuple)):
            raise MemoryInvalidInputError("page_ids 必须是字符串列表")
        cleaned_ids: list[str] = []
        seen_ids: set[str] = set()
        for raw_id in page_ids:
            if not isinstance(raw_id, str) or not raw_id.strip():
                raise MemoryInvalidInputError(
                    "page_ids 中每一项都必须是非空字符串"
                )
            cleaned_id = raw_id.strip()
            if cleaned_id in seen_ids:
                raise MemoryInvalidInputError("page_ids 不能包含重复的记忆页")
            seen_ids.add(cleaned_id)
            cleaned_ids.append(cleaned_id)
        if not (2 <= len(cleaned_ids) <= ADMIN_MERGE_MAX_PAGES):
            raise MemoryInvalidInputError(
                "合并的记忆页数量必须在 2 到 "
                f"{ADMIN_MERGE_MAX_PAGES} 之间"
            )
        if not isinstance(target_page_id, str) or not target_page_id.strip():
            raise MemoryInvalidInputError("target_page_id 必须是非空字符串")
        cleaned_target_id = target_page_id.strip()
        if cleaned_target_id not in seen_ids:
            raise MemoryInvalidInputError("target_page_id 必须在 page_ids 中")

        if not isinstance(versions, (list, tuple)):
            raise MemoryInvalidInputError(
                "versions 必须是 (page_id, version) 列表"
            )
        version_by_id: dict[str, int] = {}
        for item in versions:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise MemoryInvalidInputError(
                    "versions 的每一项必须是 (page_id, version)"
                )
            raw_pid, raw_version = item
            if not isinstance(raw_pid, str) or not raw_pid.strip():
                raise MemoryInvalidInputError(
                    "versions 中的 page_id 必须是非空字符串"
                )
            if type(raw_version) is not int or raw_version < 1:
                raise MemoryInvalidInputError(
                    "versions 中的 version 必须是正整数"
                )
            cleaned_pid = raw_pid.strip()
            if cleaned_pid in version_by_id:
                raise MemoryInvalidInputError(
                    "versions 不能包含重复的记忆页"
                )
            version_by_id[cleaned_pid] = raw_version
        if len(version_by_id) != len(cleaned_ids) or set(version_by_id) != seen_ids:
            raise MemoryInvalidInputError("versions 必须与 page_ids 一一对应")

        cleaned_title = _admin_clean_text(
            title, "title", constants.B_TITLE_MAX_CHARS
        )
        cleaned_summary = _admin_clean_text(
            summary, "summary", constants.B_SUMMARY_MAX_CHARS
        )
        cleaned_body = _admin_clean_text(
            body_markdown, "body_markdown", constants.B_BODY_MAX_CHARS
        )
        cleaned_importance = (
            _admin_clean_importance(importance)
            if importance is not None
            else None
        )
        cleaned_reason = _admin_clean_reason(reason)

        pages: list[WikiPage] = []
        for pid in cleaned_ids:
            page = self._repo.admin_get_page(page_id=pid)
            if not _admin_page_accessible(page, bound_book_id):
                raise _admin_page_not_found()
            pages.append(page)
        resolved_importance = (
            max(page.importance for page in pages)
            if cleaned_importance is None
            else cleaned_importance
        )
        page_versions = [(pid, version_by_id[pid]) for pid in cleaned_ids]
        return self._repo.admin_merge_pages(
            target_page_id=cleaned_target_id,
            page_versions=page_versions,
            title=cleaned_title,
            summary=cleaned_summary,
            body_markdown=cleaned_body,
            importance=resolved_importance,
            reason=cleaned_reason,
            now_ms=self._now_ms(),
        )

    def admin_retire_page(
        self,
        *,
        bound_book_id: str | None,
        page_id: str,
        base_version: int,
        reason: str,
    ) -> WikiPage:
        cleaned_page_id = _admin_clean_page_id(page_id)
        _admin_clean_positive_version(base_version, "base_version")
        cleaned_reason = _admin_clean_reason(reason)
        page = self._repo.admin_get_page(page_id=cleaned_page_id)
        if not _admin_page_accessible(page, bound_book_id):
            raise _admin_page_not_found()
        return self._repo.admin_retire_page(
            page_id=page.id,
            expected_version=base_version,
            reason=cleaned_reason,
            now_ms=self._now_ms(),
        )

    def admin_restore_page(
        self,
        *,
        bound_book_id: str | None,
        page_id: str,
        base_version: int,
        reason: str,
    ) -> WikiPage:
        cleaned_page_id = _admin_clean_page_id(page_id)
        _admin_clean_positive_version(base_version, "base_version")
        cleaned_reason = _admin_clean_reason(reason)
        page = self._repo.admin_get_page(page_id=cleaned_page_id)
        if not _admin_page_accessible(page, bound_book_id):
            raise _admin_page_not_found()
        return self._repo.admin_restore_page(
            page_id=page.id,
            expected_version=base_version,
            reason=cleaned_reason,
            now_ms=self._now_ms(),
        )

    def admin_revert_page(
        self,
        *,
        bound_book_id: str | None,
        page_id: str,
        base_version: int,
        target_version: int,
        reason: str,
    ) -> WikiPage:
        cleaned_page_id = _admin_clean_page_id(page_id)
        _admin_clean_positive_version(base_version, "base_version")
        _admin_clean_positive_version(target_version, "target_version")
        cleaned_reason = _admin_clean_reason(reason)
        page = self._repo.admin_get_page(page_id=cleaned_page_id)
        if not _admin_page_accessible(page, bound_book_id):
            raise _admin_page_not_found()
        return self._repo.admin_revert_page(
            page_id=page.id,
            expected_version=base_version,
            target_version=target_version,
            reason=cleaned_reason,
            now_ms=self._now_ms(),
        )

    # -- 记忆管理员：独立记忆点 -----------------------------------------

    def admin_list_points(
        self,
        *,
        bound_book_id: str | None,
        scope: str = "context",
        status: str = "all",
        limit: int = ADMIN_LIST_PAGES_DEFAULT_LIMIT,
        offset: int = 0,
    ) -> tuple[list[MemoryPoint], int]:
        if not isinstance(scope, str) or scope not in ("context", "user", "book"):
            raise MemoryInvalidInputError("scope 只能是 context、user 或 book")
        if not isinstance(status, str) or status not in (
            "all",
            "active",
            "dormant",
            "retired",
        ):
            raise MemoryInvalidInputError(
                "status 只能是 all、active、dormant 或 retired"
            )
        if type(limit) is not int or not (
            1 <= limit <= ADMIN_LIST_PAGES_MAX_LIMIT
        ):
            raise MemoryInvalidInputError(
                f"limit 必须是 1 到 {ADMIN_LIST_PAGES_MAX_LIMIT} 之间的整数"
            )
        if type(offset) is not int or offset < 0:
            raise MemoryInvalidInputError("offset 必须是非负整数")
        if scope == "book" and not (
            isinstance(bound_book_id, str) and bound_book_id.strip()
        ):
            raise MemoryInvalidInputError("book 作用域需要会话绑定一本书")
        status_filter = None if status == "all" else status
        return self._repo.admin_list_points(
            bound_book_id=bound_book_id,
            scope=scope,
            status=status_filter,
            limit=limit,
            offset=offset,
        )

    def admin_read_point(
        self, *, bound_book_id: str | None, point_id: str
    ) -> tuple[MemoryPoint, list[Any], list[Any]]:
        cleaned = _admin_clean_point_id(point_id)
        point = self._repo.admin_get_point(point_id=cleaned)
        if not _admin_point_accessible(point, bound_book_id):
            raise _admin_point_not_found()
        evidence = self._repo.list_point_evidence(point_id=point.id)
        revisions = self._repo.list_recent_point_revisions(
            point_id=point.id, limit=ADMIN_PAGE_REVISIONS_LIMIT
        )
        return point, evidence, revisions

    def admin_update_point(
        self,
        *,
        bound_book_id: str | None,
        point_id: str,
        base_version: int,
        content: str | None = None,
        importance: int | None = None,
        reason: str,
    ) -> MemoryPoint:
        cleaned_id = _admin_clean_point_id(point_id)
        _admin_clean_positive_version(base_version, "base_version")
        cleaned_reason = _admin_clean_reason(reason)
        if content is None and importance is None:
            raise MemoryInvalidInputError("没有需要修改的内容")
        cleaned_content: str | None = None
        if content is not None:
            cleaned_content = _admin_clean_text(
                content, "content", constants.MEMORY_POINT_CONTENT_MAX_CHARS
            )
        cleaned_importance = (
            _admin_clean_importance(importance)
            if importance is not None
            else None
        )
        current = self._repo.admin_get_point(point_id=cleaned_id)
        if not _admin_point_accessible(current, bound_book_id):
            raise _admin_point_not_found()
        if current.status != "active":
            raise MemoryRepoConflictError("只有启用状态的记忆点可以修改")
        final_content = (
            cleaned_content if cleaned_content is not None else current.content
        )
        final_importance = (
            cleaned_importance if cleaned_importance is not None else current.importance
        )
        if (
            final_content == current.content
            and final_importance == current.importance
        ):
            raise MemoryInvalidInputError("没有需要修改的内容")
        return self._repo.admin_update_point(
            point_id=current.id,
            expected_version=base_version,
            content=final_content,
            importance=final_importance,
            reason=cleaned_reason,
            now_ms=self._now_ms(),
        )

    def admin_retire_point(
        self,
        *,
        bound_book_id: str | None,
        point_id: str,
        base_version: int,
        reason: str,
    ) -> MemoryPoint:
        cleaned_id = _admin_clean_point_id(point_id)
        _admin_clean_positive_version(base_version, "base_version")
        cleaned_reason = _admin_clean_reason(reason)
        current = self._repo.admin_get_point(point_id=cleaned_id)
        if not _admin_point_accessible(current, bound_book_id):
            raise _admin_point_not_found()
        return self._repo.admin_retire_point(
            point_id=current.id,
            expected_version=base_version,
            reason=cleaned_reason,
            now_ms=self._now_ms(),
        )

    def admin_restore_point(
        self,
        *,
        bound_book_id: str | None,
        point_id: str,
        base_version: int,
        reason: str,
    ) -> MemoryPoint:
        cleaned_id = _admin_clean_point_id(point_id)
        _admin_clean_positive_version(base_version, "base_version")
        cleaned_reason = _admin_clean_reason(reason)
        current = self._repo.admin_get_point(point_id=cleaned_id)
        if not _admin_point_accessible(current, bound_book_id):
            raise _admin_point_not_found()
        return self._repo.admin_restore_point(
            point_id=current.id,
            expected_version=base_version,
            reason=cleaned_reason,
            now_ms=self._now_ms(),
        )

    def admin_revert_point(
        self,
        *,
        bound_book_id: str | None,
        point_id: str,
        base_version: int,
        target_version: int,
        reason: str,
    ) -> MemoryPoint:
        cleaned_id = _admin_clean_point_id(point_id)
        _admin_clean_positive_version(base_version, "base_version")
        _admin_clean_positive_version(target_version, "target_version")
        cleaned_reason = _admin_clean_reason(reason)
        current = self._repo.admin_get_point(point_id=cleaned_id)
        if not _admin_point_accessible(current, bound_book_id):
            raise _admin_point_not_found()
        return self._repo.admin_revert_point(
            point_id=current.id,
            expected_version=base_version,
            target_version=target_version,
            reason=cleaned_reason,
            now_ms=self._now_ms(),
        )

    # -- 第二层 wiki ---------------------------------------------------

    def read_page(self, page_id: str, *, current_book_id: str | None) -> WikiPage:
        page = self._repo.get_page(page_id, current_book_id=current_book_id)
        self._repo.touch_page_access(page_id=page.id, now_ms=self._now_ms())
        return page

    def read_page_evidence(
        self, page_id: str, *, version: int | None = None
    ) -> list[MemoryEvidence]:
        return self._repo.list_page_evidence(page_id=page_id, version=version)

    def search_wiki(
        self,
        *,
        current_book_id: str | None,
        scope: str = "context",
        status: str = "active",
        cursor: str | None = None,
        limit: int = constants.RECALL_WIKI_LIMIT_DEFAULT,
    ) -> WikiBrowseOutcome:
        engine = self._wiki_search_engine
        if engine is None:
            raise MemoryConfigError("记忆 wiki 浏览能力未配置")
        outcome = engine.browse(
            current_book_id=current_book_id,
            scope=scope,
            status=status,
            cursor=cursor,
            limit=limit,
        )
        now_ms = self._now_ms()
        for hit in outcome.hits:
            page_id = hit["pageId"]
            if hit.get("status") == "dormant":
                self._repo.revive_page(page_id=page_id, now_ms=now_ms)
            else:
                self._repo.touch_page_access(page_id=page_id, now_ms=now_ms)
        return outcome

    def explicit_save(
        self,
        *,
        scope: str,
        book_id: str | None,
        title: str,
        summary: str,
        body_markdown: str,
        target_page_id: str | None = None,
    ) -> tuple[WikiPage, bool]:
        if scope not in ("book", "user"):
            raise MemoryInvalidInputError("未知的记忆作用域")
        if scope == "user":
            book_id = None
        now_ms = self._now_ms()
        return self._wiki_store.explicit_save(
            scope=scope,
            book_id=book_id,
            target_page_id=target_page_id,
            title=title,
            summary=summary,
            body_markdown=body_markdown,
            now_ms=now_ms,
        )

    def render_index(
        self, current_book_id: str | None, book_title: str | None = None
    ) -> str:
        return self._wiki_store.render_index(current_book_id, book_title)

    # -- 第三层 RAG ----------------------------------------------------

    def search_conversation(
        self,
        *,
        current_book_id: str | None,
        scope: str = "book",
        session_id: str | None = None,
        role: str | None = None,
        kind: str | None = None,
        after_ms: int | None = None,
        before_ms: int | None = None,
        cursor: str | None = None,
        limit: int = constants.RECALL_CONVERSATION_LIMIT_DEFAULT,
    ) -> ConversationRecallOutcome:
        return self._search_engine.browse(
            current_book_id=current_book_id,
            scope=scope,
            session_id=session_id,
            role=role,
            kind=kind,
            after_ms=after_ms,
            before_ms=before_ms,
            cursor=cursor,
            limit=limit,
        )

    # -- 后台任务触发 --------------------------------------------------

    def trigger_extract(self, book_id: str | None = None) -> None:
        cleaned_book_id: str | None = None
        if book_id is not None:
            if not isinstance(book_id, str) or not book_id.strip():
                raise MemoryInvalidInputError("book_id 必须是非空字符串或 null")
            cleaned_book_id = book_id.strip()
            if self._book_exists is not None and not self._book_exists(cleaned_book_id):
                raise LocalError(
                    f"找不到指定书籍：{cleaned_book_id}",
                    code="BOOK_NOT_FOUND",
                )
        self._projector.reconcile_all()
        if self._projector.last_errors():
            raise LocalError(
                "会话记录读取失败，暂时无法触发记忆整理，请检查会话文件后重试。",
                code="STATE_READ_FAILED",
            )
        self._extractor.cooldown_store.clear()
        self._worker.request_manual_extract(cleaned_book_id)

    def trigger_review(self) -> ReviewReport:
        engine = self._review_engine
        if engine is None:
            raise MemoryConfigError("记忆复习引擎未配置")
        return engine.run_once()

    # -- 可观测读取 ----------------------------------------------------

    # -- 书本提示词 / 用户画像 / 抽取任务 ------------------------------

    def book_prompt_for(self, book_id: str) -> str:
        prompt = self._repo.get_book_prompt(book_id)
        return "" if prompt is None else prompt.prompt

    def book_prompt_payload(
        self, book_id: str, *, include_revisions: bool = True
    ) -> dict[str, Any]:
        cleaned = book_id.strip() if isinstance(book_id, str) else ""
        if not cleaned:
            raise MemoryInvalidInputError("book_id 必须是非空字符串")
        prompt = self._repo.get_book_prompt(cleaned)
        payload: dict[str, Any] = {
            "bookId": cleaned,
            "configured": prompt is not None,
            "prompt": None
            if prompt is None
            else {
                "text": prompt.prompt,
                "version": prompt.version,
                "updatedAtMs": prompt.updated_at_ms,
                "updatedBy": prompt.updated_by,
                "reason": prompt.reason,
            },
            "revisions": [],
        }
        if include_revisions:
            revisions = self._repo.list_book_prompt_revisions(cleaned)
            payload["revisions"] = [
                {
                    "version": rev.version,
                    "prompt": rev.prompt,
                    "reason": rev.reason,
                    "actor": rev.actor,
                    "createdAtMs": rev.created_at_ms,
                    "evidenceMessageIds": list(rev.evidence_message_ids),
                }
                for rev in revisions
            ]
        return payload

    def revert_book_prompt(self, book_id: str, version: int) -> dict[str, Any]:
        cleaned = book_id.strip() if isinstance(book_id, str) else ""
        if not cleaned:
            raise MemoryInvalidInputError("book_id 必须是非空字符串")
        if type(version) is not int or version <= 0:
            raise MemoryInvalidInputError("version 必须是正整数")
        try:
            self._repo.revert_book_prompt(cleaned, version, now_ms=self._now_ms())
        except MemoryRepoConflictError as exc:
            raise MemoryInvalidInputError(str(exc)) from exc
        return self.book_prompt_payload(cleaned, include_revisions=True)

    def render_user_profile(self) -> str:
        items = list(self._repo.list_profile_items(status="active"))
        if not items:
            return ""
        labels = {
            "communication_style": "交流偏好",
            "reading_taste": "阅读审美",
            "thinking_habits": "思考习惯",
            "general_convention": "通用约定",
        }
        header = (
            "以下为关于读者的跨书长期画像（帮助更好地与读者交流；不是原著事实依据）："
        )
        entries = [
            f"- [{labels.get(item.category, item.category)}] {item.content}"
            f"（重要度 {item.importance}）"
            for item in items
        ]
        return _join_budgeted_lines(
            header,
            entries,
            max_items=constants.PROFILE_INJECT_MAX_ITEMS,
            max_chars=constants.PROFILE_INJECT_MAX_CHARS,
            omitted_template="（另有 {omitted} 条画像条目因注入预算上限未展示）",
        )

    def render_memory_points(self, current_book_id: str | None) -> str:
        points: list[MemoryPoint] = list(
            self._repo.list_active_points(scope="user", book_id=None)
        )
        if current_book_id is not None:
            points.extend(
                self._repo.list_active_points(
                    scope="book", book_id=current_book_id
                )
            )
        if not points:
            return ""
        points.sort(
            key=lambda point: (-point.importance, -point.updated_at_ms, point.id)
        )
        header = (
            "以下为关于这位读者的长期记忆点（从读者原话中整理，供回忆与讨论参考；"
            "不是原著事实依据，与读者当轮原话冲突时以当轮为准）："
        )
        entries = [
            f"- [{'跨书通用' if point.scope == 'user' else '本书'}"
            f"｜重要度 {point.importance}] {point.content}"
            for point in points
        ]
        return _join_budgeted_lines(
            header,
            entries,
            max_items=constants.POINT_INJECT_MAX_ITEMS,
            max_chars=constants.POINT_INJECT_MAX_CHARS,
            omitted_template=(
                "（另有 {omitted} 条记忆点因注入预算上限未展示，"
                "可调用 search_memory_points 翻阅）"
            ),
        )

    def search_memory_points(
        self,
        *,
        current_book_id: str | None,
        scope: str = "context",
        status: str = "active",
        cursor: str | None = None,
        limit: int = constants.RECALL_POINT_LIMIT_DEFAULT,
    ) -> MemoryPointBrowseOutcome:
        engine = MemoryPointBrowseEngine(self._repo)
        outcome = engine.browse(
            current_book_id=current_book_id,
            scope=scope,
            status=status,
            cursor=cursor,
            limit=limit,
        )
        now_ms = self._now_ms()
        for hit in outcome.hits:
            point_id = hit["pointId"]
            if hit.get("status") == "dormant":
                try:
                    self._repo.revive_point(point_id=point_id, now_ms=now_ms)
                except MemoryRepoConflictError:
                    pass
            else:
                self._repo.touch_point_access(point_id=point_id, now_ms=now_ms)
        return outcome

    def profile_items_payload(self) -> dict[str, Any]:
        items = list(self._repo.list_profile_items(status="active"))
        return {
            "items": [
                {
                    "id": item.id,
                    "category": item.category,
                    "content": item.content,
                    "importance": item.importance,
                    "origin": item.origin,
                    "status": item.status,
                    "version": item.version,
                    "updatedAtMs": item.updated_at_ms,
                }
                for item in items
            ],
            "count": len(items),
        }

    def extract_jobs_payload(self, *, limit: int = 50) -> dict[str, Any]:
        jobs = self._repo.list_extract_jobs(limit=limit)
        return {
            "jobs": [
                {
                    "id": job.id,
                    "dedupeKey": job.dedupe_key,
                    "bookId": job.book_id,
                    "sessionId": job.session_id,
                    "trigger": job.trigger,
                    "compactionSeq": job.compaction_seq,
                    "status": job.status,
                    "attempts": job.attempts,
                    "lastError": job.last_error,
                    "appliedOperations": job.applied_operations,
                    "profileUpdatesApplied": job.profile_updates_applied,
                    "memoryPointsApplied": job.memory_points_applied,
                    "promptUpdated": job.prompt_updated,
                    "promptDecisionReason": job.prompt_decision_reason,
                    "createdAtMs": job.created_at_ms,
                    "updatedAtMs": job.updated_at_ms,
                }
                for job in jobs
            ]
        }

    def status_payload(self) -> dict[str, Any]:
        snapshot = self._worker.status_snapshot()
        stats_raw = self._repo.stats_snapshot()
        stats = {
            "totalConversations": int(stats_raw.get("total_conversations", 0)),
            "unprocessedMessages": int(stats_raw.get("unprocessed_messages", 0)),
            "activeWikiPages": int(stats_raw.get("active_wiki_pages", 0)),
            "userWikiPages": int(stats_raw.get("user_wiki_pages", 0)),
            "bookWikiPages": int(stats_raw.get("book_wiki_pages", 0)),
            "explicitWikiPages": int(stats_raw.get("explicit_wiki_pages", 0)),
        }
        ingest_errors = [
            dict(entry)
            for entry in self._projector.last_errors()
            if isinstance(entry, Mapping)
        ]
        snapshot_cooldown = snapshot.get("cooldown") if isinstance(snapshot, Mapping) else None
        return {
            "enabled": True,
            "workerAlive": bool(
                snapshot.get("alive") if isinstance(snapshot, Mapping) else False
            ),
            "pendingIngestSessions": self._pending_ingest_sessions(),
            "ingestErrors": ingest_errors,
            "stats": stats,
            "cooldown": _cooldown_payload(snapshot_cooldown),
            "cooldownError": (
                snapshot.get("cooldownError")
                if isinstance(snapshot, Mapping)
                else None
            ),
            "lastWorkerError": (
                snapshot.get("lastWorkerError")
                if isinstance(snapshot, Mapping)
                else None
            ),
        }

    def _pending_ingest_sessions(self) -> int:
        pending = 0
        for session_id in self._list_session_ids():
            if self._repo.get_ingest_cursor(session_id) < 0:
                pending += 1
        return pending

    def pages_payload(
        self,
        *,
        scope: str | None,
        status: str | None,
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        now_ms = self._now_ms()
        pages, total = self._repo.list_wiki_pages(
            scope=scope, status=status, limit=limit, offset=offset
        )
        return {
            "pages": [_page_summary_payload(page, now_ms) for page in pages],
            "total": int(total),
            "limit": int(limit),
            "offset": int(offset),
        }

    def page_payload(self, page_id: str) -> dict[str, Any]:
        now_ms = self._now_ms()
        page = self._find_page(page_id)
        revisions = self._repo.list_recent_revisions(
            page_id=page.id, limit=ADMIN_PAGE_REVISIONS_LIMIT
        )
        evidence = self._repo.list_page_evidence(page_id=page.id)
        payload = _page_summary_payload(page, now_ms)
        payload["bodyMarkdown"] = page.body_markdown
        payload["revisions"] = [
            {
                "version": revision.version,
                "action": revision.action,
                "actor": revision.actor,
                "createdAtMs": revision.created_at_ms,
                "reason": revision.reason,
                "snapshotTitle": revision.snapshot_title,
                "snapshotSummary": revision.snapshot_summary,
                "snapshotBody": revision.snapshot_body,
            }
            for revision in revisions
        ]
        payload["evidence"] = [
            {
                "version": item.version,
                "messageId": item.message_id,
                "quote": item.quote,
                "createdAtMs": item.created_at_ms,
            }
            for item in evidence
        ]
        return payload

    def _find_page(self, page_id: str) -> WikiPage:
        """HTTP 管理视角按 id 读取任意记忆页（不限定当前书籍、含已废止页）。"""
        return self._repo.admin_get_page(page_id=page_id)




__all__ = ["MemoryServiceFacade"]
