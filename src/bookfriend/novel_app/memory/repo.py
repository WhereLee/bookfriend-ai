"""记忆仓储数据类、异常族与 MemoryRepo 协议（Spec v2 §5.1 / §6）。

`SqliteMemoryRepo`（SQLite，Schema v8 无 FTS/向量）实现本协议定义的业务语义：游标只增不减、按完整回合
组批、apply_extraction_result 全有或全无、explicit 页保护与乐观锁版本校验；回忆走结构化翻阅（客观字段过滤 + 分页）。
内存参考实现已迁至 ``tests/support/memory_inmemory.py``，仅供单测与语义契约使用。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ..shared_contracts import ADMIN_MERGE_MAX_PAGES
from . import constants

# ---------------------------------------------------------------------------
# 异常族（全部定义在此，其他模块一律从这里 import）
# ---------------------------------------------------------------------------


class MemoryServiceError(Exception):
    code = "MEMORY_UNAVAILABLE"
    default_message = "记忆服务暂不可用，请稍后重试"

    def __init__(self, message: str | None = None) -> None:
        self.message = message or self.default_message
        super().__init__(self.message)


class MemoryRepoConflictError(MemoryServiceError):
    code = "MEMORY_CONFLICT"


class MemoryRepoProtectedError(MemoryRepoConflictError):
    code = "MEMORY_CONFLICT"


class MemoryPageNotFoundError(MemoryServiceError):
    code = "MEMORY_PAGE_NOT_FOUND"


class MemoryPointNotFoundError(MemoryPageNotFoundError):
    code = "MEMORY_POINT_NOT_FOUND"


class MemoryInvalidInputError(MemoryServiceError):
    code = "MEMORY_INVALID_INPUT"


class MemoryConfigError(MemoryServiceError):
    code = "MEMORY_CONFIG_INVALID"


class MemoryValidationError(MemoryServiceError):
    code = "MEMORY_VALIDATION_FAILED"

    def __init__(self, reasons: list[str]) -> None:
        self.reasons = list(reasons)
        super().__init__("；".join(self.reasons))


# ---------------------------------------------------------------------------
# 数据类（全部 frozen）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DialogueMessageInput:
    session_id: str
    seq: int
    book_id: str | None
    turn_index: int
    role: str
    kind: str
    content: str
    created_at_ms: int


@dataclass(frozen=True)
class IngestCursorState:
    last_seq: int = -1
    byte_offset: int = 0
    turn_counter: int = 0
    book_id: str | None = None


@dataclass(frozen=True)
class DialogueMessage:
    id: int
    session_id: str
    seq: int
    book_id: str | None
    turn_index: int
    role: str
    kind: str
    content: str
    created_at_ms: int
    memory_processed: int = 0


@dataclass(frozen=True)
class WikiPage:
    id: str
    scope: str
    book_id: str | None
    title: str
    summary: str
    body_markdown: str
    origin: str
    status: str
    version: int
    created_at_ms: int
    updated_at_ms: int
    importance: int = constants.WIKI_IMPORTANCE_DEFAULT
    access_count: int = 0
    last_accessed_at_ms: int | None = None


@dataclass(frozen=True)
class WikiRevision:
    page_id: str
    version: int
    action: str
    actor: str
    snapshot_title: str
    snapshot_summary: str
    snapshot_body: str
    reason: str
    created_at_ms: int


@dataclass(frozen=True)
class ConversationHit:
    message: DialogueMessage
    similarity: float | None = None
    bm25_score: float | None = None
    rrf_score: float = 0.0
    rerank_score: float | None = None


@dataclass(frozen=True)
class MemoryOperationInput:
    action: str
    scope: str
    book_id: str | None = None
    target_page_id: str | None = None
    title: str | None = None
    summary: str | None = None
    body_markdown: str | None = None
    reason: str | None = None
    evidence_message_ids: tuple[int, ...] = ()
    importance: int | None = None


@dataclass(frozen=True)
class BookPrompt:
    book_id: str
    prompt: str
    version: int
    updated_at_ms: int
    updated_by: str
    reason: str = ""


@dataclass(frozen=True)
class BookPromptRevision:
    book_id: str
    version: int
    prompt: str
    reason: str
    actor: str
    created_at_ms: int
    evidence_message_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class ProfileItem:
    id: int
    category: str
    content: str
    importance: int
    origin: str
    status: str
    version: int
    access_count: int
    last_accessed_at_ms: int | None
    created_at_ms: int
    updated_at_ms: int


@dataclass(frozen=True)
class ProfileUpdateInput:
    action: str
    target_item_id: int | None = None
    category: str | None = None
    content: str | None = None
    importance: int | None = None
    reason: str | None = None
    evidence_message_ids: tuple[int, ...] = ()
    expected_version: int | None = None


@dataclass(frozen=True)
class MemoryPoint:
    id: str
    scope: str
    book_id: str | None
    content: str
    importance: int
    status: str
    version: int
    created_at_ms: int
    updated_at_ms: int
    access_count: int = 0
    last_accessed_at_ms: int | None = None


@dataclass(frozen=True)
class MemoryPointRevision:
    point_id: str
    version: int
    action: str
    actor: str
    snapshot_content: str
    snapshot_importance: int
    reason: str
    created_at_ms: int


@dataclass(frozen=True)
class MemoryPointEvidence:
    point_id: str
    version: int
    message_id: int
    quote: str
    created_at_ms: int


@dataclass(frozen=True)
class MemoryPointOperationInput:
    action: str
    scope: str
    book_id: str | None = None
    target_point_id: str | None = None
    content: str | None = None
    reason: str | None = None
    evidence_message_ids: tuple[int, ...] = ()
    importance: int | None = None


@dataclass(frozen=True)
class PromptFeedbackInput:
    should_update: bool
    book_id: str | None = None
    new_prompt: str | None = None
    reason: str = ""
    evidence_message_ids: tuple[int, ...] = ()
    expected_version: int | None = None


@dataclass(frozen=True)
class ExtractJob:
    id: int
    dedupe_key: str
    book_id: str | None
    session_id: str | None
    trigger: str
    compaction_seq: int | None
    status: str
    attempts: int
    last_error: str | None
    created_at_ms: int
    updated_at_ms: int
    applied_operations: int = 0
    profile_updates_applied: int = 0
    memory_points_applied: int = 0
    prompt_updated: bool = False
    prompt_decision_reason: str = ""


@dataclass(frozen=True)
class MemoryEvidence:
    page_id: str
    version: int
    message_id: int
    quote: str
    created_at_ms: int


def _evidence_quote(content: str) -> str:
    """按 V3 §2.2 生成证据原话快照：去首尾空白后截断到上限，超长末尾加 `…`。"""
    stripped = content.strip()
    max_chars = constants.MEMORY_EVIDENCE_QUOTE_MAX_CHARS
    if len(stripped) > max_chars:
        return stripped[:max_chars] + "…"
    return stripped


def _validate_wiki_scope(scope: str) -> None:
    if not isinstance(scope, str) or scope not in ("context", "user"):
        raise MemoryInvalidInputError("scope 只能是 context 或 user")


def _wiki_page_in_scope(
    page: WikiPage, current_book_id: str | None, scope: str
) -> bool:
    if scope == "user":
        return page.scope == "user"
    if page.scope == "user":
        return True
    return page.scope == "book" and page.book_id == current_book_id and current_book_id is not None


def _wiki_page_status_allowed(status: str, include_dormant: bool) -> bool:
    if include_dormant:
        return status in ("active", "dormant")
    return status == "active"


# ---------------------------------------------------------------------------
# 管理员操作输入校验（memory-admin-architecture §5.2；内存与 SQLite 实现共用）
# ---------------------------------------------------------------------------

_ADMIN_MERGE_MIN_PAGES = 2


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _admin_merge_max_pages() -> int:
    return ADMIN_MERGE_MAX_PAGES


def _validate_admin_scope_and_book(scope: object, book_id: object) -> str | None:
    """校验管理员写入的目标作用域，返回规范化后的 book_id。"""
    if scope == "user":
        if book_id is not None:
            raise MemoryInvalidInputError("user 作用域记忆页不能绑定 book_id")
        return None
    if scope == "book":
        if not isinstance(book_id, str) or not book_id:
            raise MemoryInvalidInputError("book 作用域记忆页必须提供 book_id")
        return book_id
    raise MemoryInvalidInputError("scope 只能是 user 或 book")


def _validate_admin_list_params(
    *,
    scope: object,
    bound_book_id: object,
    status: object,
    query: object,
    limit: object,
    offset: object,
) -> None:
    if not isinstance(scope, str) or scope not in ("context", "user", "book"):
        raise MemoryInvalidInputError("scope 只能是 context、user 或 book")
    if bound_book_id is not None and not isinstance(bound_book_id, str):
        raise MemoryInvalidInputError("bound_book_id 必须是字符串或 None")
    if scope == "book" and not bound_book_id:
        raise MemoryInvalidInputError("book 作用域必须提供绑定书 id")
    if status is not None and (
        not isinstance(status, str) or status not in ("active", "dormant", "retired")
    ):
        raise MemoryInvalidInputError("status 只能是 active、dormant 或 retired")
    if query is not None and (not isinstance(query, str) or query == ""):
        raise MemoryInvalidInputError("query 必须是非空字符串或 None")
    if not _is_strict_int(limit) or limit < 0:
        raise MemoryInvalidInputError("limit 必须是非负整数")
    if not _is_strict_int(offset) or offset < 0:
        raise MemoryInvalidInputError("offset 必须是非负整数")


def _validate_admin_merge_request(
    target_page_id: object, page_versions: object
) -> list[tuple[str, int]]:
    """校验合并请求结构，返回规范化的 (page_id, version) 列表。"""
    if not isinstance(target_page_id, str) or not target_page_id:
        raise MemoryInvalidInputError("target_page_id 必须是非空字符串")
    if not isinstance(page_versions, (list, tuple)):
        raise MemoryInvalidInputError("page_versions 必须是 (page_id, version) 列表")
    normalized: list[tuple[str, int]] = []
    seen: set[str] = set()
    for entry in page_versions:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            raise MemoryInvalidInputError("page_versions 每项必须是 (page_id, version)")
        page_id, version = entry
        if not isinstance(page_id, str) or not page_id:
            raise MemoryInvalidInputError("page_id 必须是非空字符串")
        if not _is_strict_int(version) or version < 1:
            raise MemoryInvalidInputError("version 必须是正整数")
        if page_id in seen:
            raise MemoryInvalidInputError("page_versions 不能包含重复的 page_id")
        seen.add(page_id)
        normalized.append((page_id, version))
    if len(normalized) < _ADMIN_MERGE_MIN_PAGES or len(normalized) > _admin_merge_max_pages():
        raise MemoryInvalidInputError("合并页数不合法")
    if target_page_id not in seen:
        raise MemoryInvalidInputError("target_page_id 必须出现在 page_versions 中")
    return normalized


# ---------------------------------------------------------------------------
# 仓储协议（内存与 SQLite 实现必须逐一实现）
# ---------------------------------------------------------------------------


class MemoryRepo(Protocol):
    def get_ingest_cursor(self, session_id: str) -> int: ...

    def get_ingest_cursor_state(self, session_id: str) -> IngestCursorState: ...

    def commit_ingest_batch(
        self,
        *,
        session_id: str,
        book_id: str | None,
        rows: list[DialogueMessageInput],
        next_last_seq: int,
        byte_offset: int,
        turn_counter: int,
        now_ms: int,
    ) -> int: ...

    def count_unprocessed_closed_turns(self) -> dict[str | None, int]: ...

    def fetch_unprocessed_batch(
        self,
        *,
        book_id: str | None,
        max_messages: int,
        max_dialogue_chars: int,
        context_per_message_chars: int,
    ) -> list[DialogueMessage]: ...

    def apply_extraction_result(
        self,
        *,
        operations: list[MemoryOperationInput],
        expected_versions: dict[str, int],
        message_ids_to_mark: list[int],
        prompt_version: str,
        now_ms: int,
        profile_updates: list[ProfileUpdateInput] | None = None,
        prompt_feedback: PromptFeedbackInput | None = None,
        point_operations: list[MemoryPointOperationInput] | None = None,
        expected_point_versions: dict[str, int] | None = None,
    ) -> list[WikiPage]: ...

    def list_active_pages(self, *, scope: str, book_id: str | None) -> list[WikiPage]: ...

    def list_pages_for_index(
        self, *, current_book_id: str | None, max_user: int, max_book: int
    ) -> tuple[list[WikiPage], list[WikiPage]]: ...

    def get_page(self, page_id: str, *, current_book_id: str | None) -> WikiPage: ...

    def explicit_upsert(
        self,
        *,
        scope: str,
        book_id: str | None,
        target_page_id: str | None,
        title: str,
        summary: str,
        body_markdown: str,
        now_ms: int,
    ) -> tuple[WikiPage, bool]: ...

    def browse_conversations(
        self,
        *,
        book_id_filter: str | None,
        restrict_to_book: bool,
        session_id: str | None,
        role: str | None,
        kind: str | None,
        after_ms: int | None,
        before_ms: int | None,
        offset: int,
        limit: int,
    ) -> tuple[list[DialogueMessage], int]: ...

    def get_conversations_by_ids(self, ids: list[int]) -> list[DialogueMessage]: ...

    def list_wiki_pages(
        self, *, scope: str | None, status: str | None, limit: int, offset: int
    ) -> tuple[list[WikiPage], int]: ...

    def list_recent_revisions(
        self, *, page_id: str | None, limit: int
    ) -> list[WikiRevision]: ...

    def stats_snapshot(self) -> dict[str, int]: ...

    # ---- V3 扩展（wiki 检索、访问强化、休眠/唤醒、证据） ----

    def browse_wiki_pages(
        self,
        *,
        current_book_id: str | None,
        scope: str,
        status: str,
        offset: int,
        limit: int,
    ) -> tuple[list[WikiPage], int]: ...

    def list_wiki_pages_for_scope(
        self,
        *,
        current_book_id: str | None,
        scope: str = "context",
        include_dormant: bool = False,
    ) -> list[WikiPage]: ...

    def list_review_candidates(self, *, limit: int) -> list[WikiPage]: ...

    def touch_page_access(self, *, page_id: str, now_ms: int) -> bool: ...

    def mark_page_dormant(
        self,
        *,
        page_id: str,
        expected_version: int,
        now_ms: int,
        reason: str,
    ) -> WikiPage: ...

    def revive_page(self, *, page_id: str, now_ms: int) -> WikiPage: ...

    def list_page_evidence(
        self, *, page_id: str, version: int | None = None
    ) -> list[MemoryEvidence]: ...

    # ---- 记忆点（独立于 wiki 页的原子读者侧要点） ----

    def list_active_points(self, *, scope: str, book_id: str | None) -> list[MemoryPoint]: ...

    def get_point(self, point_id: str, *, current_book_id: str | None) -> MemoryPoint: ...

    def browse_memory_points(
        self,
        *,
        current_book_id: str | None,
        scope: str,
        status: str,
        offset: int,
        limit: int,
    ) -> tuple[list[MemoryPoint], int]: ...

    def list_point_evidence(
        self, *, point_id: str, version: int | None = None
    ) -> list[MemoryPointEvidence]: ...

    def list_recent_point_revisions(
        self, *, point_id: str, limit: int
    ) -> list[MemoryPointRevision]: ...

    def list_point_review_candidates(self, *, limit: int) -> list[MemoryPoint]: ...

    def touch_point_access(self, *, point_id: str, now_ms: int) -> bool: ...

    def mark_point_dormant(
        self,
        *,
        point_id: str,
        expected_version: int,
        now_ms: int,
        reason: str,
    ) -> MemoryPoint: ...

    def revive_point(self, *, point_id: str, now_ms: int) -> MemoryPoint: ...

    # ---- 记忆管理员扩展（memory-admin-architecture §5.2） ----

    def admin_get_page(self, *, page_id: str) -> WikiPage: ...

    def admin_list_pages(
        self,
        *,
        scope: str,
        bound_book_id: str | None,
        status: str | None,
        query: str | None,
        limit: int,
        offset: int,
    ) -> tuple[list[WikiPage], int]: ...

    def admin_update_page(
        self,
        *,
        page_id: str,
        expected_version: int,
        title: str,
        summary: str,
        body_markdown: str,
        importance: int,
        scope: str,
        book_id: str | None,
        reason: str,
        now_ms: int,
    ) -> WikiPage: ...

    def admin_merge_pages(
        self,
        *,
        target_page_id: str,
        page_versions: list[tuple[str, int]],
        title: str,
        summary: str,
        body_markdown: str,
        importance: int,
        reason: str,
        now_ms: int,
    ) -> tuple[WikiPage, list[WikiPage]]: ...

    def admin_retire_page(
        self, *, page_id: str, expected_version: int, reason: str, now_ms: int
    ) -> WikiPage: ...

    def admin_restore_page(
        self, *, page_id: str, expected_version: int, reason: str, now_ms: int
    ) -> WikiPage: ...

    def admin_revert_page(
        self,
        *,
        page_id: str,
        expected_version: int,
        target_version: int,
        reason: str,
        now_ms: int,
    ) -> WikiPage: ...

    # ---- 记忆管理员：独立记忆点 ----

    def admin_get_point(self, *, point_id: str) -> MemoryPoint: ...

    def admin_list_points(
        self,
        *,
        bound_book_id: str | None,
        scope: str,
        status: str | None,
        limit: int,
        offset: int,
    ) -> tuple[list[MemoryPoint], int]: ...

    def admin_update_point(
        self,
        *,
        point_id: str,
        expected_version: int,
        content: str,
        importance: int,
        reason: str,
        now_ms: int,
    ) -> MemoryPoint: ...

    def admin_retire_point(
        self, *, point_id: str, expected_version: int, reason: str, now_ms: int
    ) -> MemoryPoint: ...

    def admin_restore_point(
        self, *, point_id: str, expected_version: int, reason: str, now_ms: int
    ) -> MemoryPoint: ...

    def admin_revert_point(
        self,
        *,
        point_id: str,
        expected_version: int,
        target_version: int,
        reason: str,
        now_ms: int,
    ) -> MemoryPoint: ...

    # ---- 抽取任务与删除清理 ----

    def create_extract_job(
        self,
        *,
        dedupe_key: str,
        book_id: str | None,
        session_id: str | None,
        trigger: str,
        compaction_seq: int | None,
        now_ms: int,
    ) -> tuple[ExtractJob, bool]: ...

    def update_extract_job(
        self,
        job_id: int,
        *,
        status: str,
        attempts: int | None = None,
        last_error: str | None = None,
        applied_operations: int | None = None,
        profile_updates_applied: int | None = None,
        memory_points_applied: int | None = None,
        prompt_updated: bool | None = None,
        prompt_decision_reason: str | None = None,
        now_ms: int,
    ) -> ExtractJob: ...

    def cleanup_deleted_session(
        self, session_id: str, *, now_ms: int
    ) -> dict[str, int]: ...

    def cleanup_deleted_book(self, book_id: str, *, now_ms: int) -> dict[str, int]: ...


__all__ = [
    "ConversationHit",
    "DialogueMessage",
    "DialogueMessageInput",
    "IngestCursorState",
    "MemoryConfigError",
    "MemoryEvidence",
    "MemoryInvalidInputError",
    "MemoryPoint",
    "MemoryPointEvidence",
    "MemoryPointOperationInput",
    "MemoryPointRevision",
    "MemoryOperationInput",
    "MemoryPageNotFoundError",
    "MemoryRepo",
    "MemoryRepoConflictError",
    "MemoryRepoProtectedError",
    "MemoryServiceError",
    "MemoryValidationError",
    "WikiPage",
    "WikiRevision",
]
