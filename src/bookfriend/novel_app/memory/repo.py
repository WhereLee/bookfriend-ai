"""记忆仓储数据类、异常族、MemoryRepo 协议与内存参考实现（Spec v2 §5.1 / §6）。

`InMemoryMemoryRepo` 与 `PgMemoryRepo` 实现同一套业务语义：游标只增不减、按完整回合
组批、apply_extraction_result 全有或全无、explicit 页保护与乐观锁版本校验。
"""

from __future__ import annotations

import math
import threading
import uuid
from dataclasses import dataclass, replace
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
# 管理员操作输入校验（memory-admin-architecture §5.2；PG 与内存实现共用）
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
# 仓储协议（PG 与内存实现必须逐一实现）
# ---------------------------------------------------------------------------


class MemoryRepo(Protocol):
    def get_ingest_cursor(self, session_id: str) -> int: ...

    def insert_messages_and_advance_cursor(
        self,
        *,
        session_id: str,
        book_id: str | None,
        rows: list[DialogueMessageInput],
        next_last_seq: int,
        now_ms: int,
    ) -> int: ...

    def get_corpus_version(self) -> int: ...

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

    def fetch_pending_embeddings(self, *, limit: int) -> list[tuple[int, str]]: ...

    def save_embeddings(self, *, items: list[tuple[int, list[float]]]) -> int: ...

    def search_vector_conversations(
        self,
        *,
        query_vector: list[float],
        book_id_filter: str | None,
        restrict_to_book: bool,
        limit: int,
    ) -> list[tuple[DialogueMessage, float]]: ...

    def fetch_bm25_corpus(self) -> list[tuple[int, str | None, str]]: ...

    def get_conversations_by_ids(self, ids: list[int]) -> list[DialogueMessage]: ...

    def list_wiki_pages(
        self, *, scope: str | None, status: str | None, limit: int, offset: int
    ) -> tuple[list[WikiPage], int]: ...

    def list_recent_revisions(
        self, *, page_id: str | None, limit: int
    ) -> list[WikiRevision]: ...

    def stats_snapshot(self) -> dict[str, int]: ...

    # ---- V3 扩展（wiki 检索、访问强化、休眠/唤醒、证据） ----

    def fetch_pending_wiki_embeddings(
        self, *, limit: int
    ) -> list[tuple[str, int, str]]: ...

    def save_wiki_embeddings(
        self, *, items: list[tuple[str, int, list[float]]]
    ) -> int: ...

    def search_vector_wiki_pages(
        self,
        *,
        query_vector: list[float],
        current_book_id: str | None,
        scope: str = "context",
        include_dormant: bool = True,
        limit: int,
    ) -> list[tuple[WikiPage, float]]: ...

    def list_wiki_pages_for_scope(
        self,
        *,
        current_book_id: str | None,
        scope: str = "context",
        include_dormant: bool = False,
    ) -> list[WikiPage]: ...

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


# ---------------------------------------------------------------------------
# 纯内存参考实现（供单测与无 PG 场景使用）
# ---------------------------------------------------------------------------


def _page_order_key(page: WikiPage) -> tuple[int, str]:
    return (-page.updated_at_ms, page.id)


def _revision_order_key(revision: WikiRevision) -> tuple[int, int, str]:
    return (-revision.created_at_ms, -revision.version, revision.page_id)


class InMemoryMemoryRepo:
    """纯 Python 内存存储，语义与 PgMemoryRepo 完全一致。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._next_message_id = 1
        self._messages: dict[int, DialogueMessage] = {}
        self._seen_message_keys: set[tuple[str, int]] = set()
        self._cursors: dict[str, int] = {}
        self._corpus_version = 0
        self._pages: dict[str, WikiPage] = {}
        self._revisions: list[WikiRevision] = []
        self._embeddings: dict[int, list[float]] = {}
        self._wiki_embeddings: dict[str, tuple[int, list[float]]] = {}
        self._evidence: list[MemoryEvidence] = []

    # ---- 1. 对账与游标 ----

    def get_ingest_cursor(self, session_id: str) -> int:
        with self._lock:
            return self._cursors.get(session_id, -1)

    def insert_messages_and_advance_cursor(
        self,
        *,
        session_id: str,
        book_id: str | None,
        rows: list[DialogueMessageInput],
        next_last_seq: int,
        now_ms: int,
    ) -> int:
        inserted = 0
        with self._lock:
            for row in rows:
                key = (row.session_id, row.seq)
                if key in self._seen_message_keys:
                    continue
                self._seen_message_keys.add(key)
                message_id = self._next_message_id
                self._next_message_id += 1
                self._messages[message_id] = DialogueMessage(
                    id=message_id,
                    session_id=row.session_id,
                    seq=row.seq,
                    book_id=row.book_id,
                    turn_index=row.turn_index,
                    role=row.role,
                    kind=row.kind,
                    content=row.content,
                    created_at_ms=row.created_at_ms,
                    memory_processed=0,
                )
                inserted += 1
            if inserted > 0:
                self._corpus_version += 1
                previous = self._cursors.get(session_id, -1)
                self._cursors[session_id] = max(previous, next_last_seq)
            return inserted

    def get_corpus_version(self) -> int:
        with self._lock:
            return self._corpus_version

    # ---- 2. B 组批读取与原子提交 ----

    def count_unprocessed_closed_turns(self) -> dict[str | None, int]:
        with self._lock:
            turns: dict[str | None, set[tuple[str, int]]] = {}
            for message in self._messages.values():
                if message.memory_processed != 0:
                    continue
                if message.kind not in ("user", "reply"):
                    continue
                bucket = turns.setdefault(message.book_id, set())
                bucket.add((message.session_id, message.turn_index))
            return {
                book_id: len(keys)
                for book_id, keys in turns.items()
                if keys
            }

    def fetch_unprocessed_batch(
        self,
        *,
        book_id: str | None,
        max_messages: int,
        max_dialogue_chars: int,
        context_per_message_chars: int,
    ) -> list[DialogueMessage]:
        del context_per_message_chars
        with self._lock:
            rows = [
                message
                for message in self._messages.values()
                if message.memory_processed == 0 and message.book_id == book_id
            ]
        rows.sort(key=lambda m: (m.turn_index, m.session_id, m.seq))
        groups: list[list[DialogueMessage]] = []
        for message in rows:
            if groups:
                last = groups[-1]
                if (
                    last[0].session_id == message.session_id
                    and last[0].turn_index == message.turn_index
                ):
                    last.append(message)
                    continue
            groups.append([message])
        batch: list[DialogueMessage] = []
        batch_chars = 0
        for group in groups:
            group_chars = sum(len(message.content) for message in group)
            if batch:
                if len(batch) + len(group) > max_messages:
                    break
                if batch_chars + group_chars > max_dialogue_chars:
                    break
            batch.extend(group)
            batch_chars += group_chars
        return batch

    def apply_extraction_result(
        self,
        *,
        operations: list[MemoryOperationInput],
        expected_versions: dict[str, int],
        message_ids_to_mark: list[int],
        prompt_version: str,
        now_ms: int,
    ) -> list[WikiPage]:
        del prompt_version
        expected = dict(expected_versions)
        unique_ids = list(dict.fromkeys(message_ids_to_mark))
        with self._lock:
            working_pages = dict(self._pages)
            new_revisions: list[WikiRevision] = []
            new_evidence: list[MemoryEvidence] = []
            result_pages: list[WikiPage] = []

            def collect_evidence(
                page_id: str,
                version: int,
                raw_message_ids: tuple[int, ...] | list[int],
            ) -> None:
                for message_id in dict.fromkeys(raw_message_ids):
                    message = self._messages.get(message_id)
                    if message is None:
                        raise MemoryRepoConflictError("证据引用的对话消息不存在")
                    new_evidence.append(
                        MemoryEvidence(
                            page_id=page_id,
                            version=version,
                            message_id=message_id,
                            quote=_evidence_quote(message.content),
                            created_at_ms=now_ms,
                        )
                    )

            for operation in operations:
                action = operation.action
                if action == "create":
                    if operation.scope == "user":
                        if operation.book_id is not None:
                            raise MemoryRepoConflictError("user 作用域记忆页不能绑定 book_id")
                        book_id: str | None = None
                    elif operation.scope == "book":
                        if not isinstance(operation.book_id, str) or not operation.book_id:
                            raise MemoryRepoConflictError("book 作用域记忆页必须提供 book_id")
                        book_id = operation.book_id
                    else:
                        raise MemoryRepoConflictError("未知的记忆作用域")
                    page_id = uuid.uuid4().hex
                    while page_id in working_pages:
                        page_id = uuid.uuid4().hex
                    importance = (
                        operation.importance
                        if operation.importance is not None
                        else constants.WIKI_IMPORTANCE_DEFAULT
                    )
                    page = WikiPage(
                        id=page_id,
                        scope=operation.scope,
                        book_id=book_id,
                        title=operation.title or "",
                        summary=operation.summary or "",
                        body_markdown=operation.body_markdown or "",
                        origin="auto",
                        status="active",
                        version=1,
                        created_at_ms=now_ms,
                        updated_at_ms=now_ms,
                        importance=importance,
                        access_count=0,
                        last_accessed_at_ms=None,
                    )
                    working_pages[page_id] = page
                    new_revisions.append(
                        WikiRevision(
                            page_id=page_id,
                            version=1,
                            action="create",
                            actor="b_auto",
                            snapshot_title=page.title,
                            snapshot_summary=page.summary,
                            snapshot_body=page.body_markdown,
                            reason="",
                            created_at_ms=now_ms,
                        )
                    )
                    collect_evidence(page_id, 1, operation.evidence_message_ids)
                    result_pages.append(page)
                    continue
                if action not in ("update", "retire"):
                    raise MemoryRepoConflictError("未知的记忆操作类型")
                target_id = operation.target_page_id
                current = working_pages.get(target_id) if target_id else None
                if current is None or current.status != "active":
                    raise MemoryRepoConflictError("目标记忆页不存在或已废止")
                if current.origin == "explicit":
                    raise MemoryRepoProtectedError("用户显式记忆页不允许自动修改或废止")
                expected_version = expected.get(target_id) if target_id else None
                if expected_version is None or current.version != expected_version:
                    raise MemoryRepoConflictError("目标记忆页版本已变化")
                if operation.scope != current.scope or operation.book_id != current.book_id:
                    raise MemoryRepoConflictError("目标记忆页作用域与请求不一致")
                if action == "update":
                    importance = (
                        operation.importance
                        if operation.importance is not None
                        else current.importance
                    )
                    updated = replace(
                        current,
                        title=operation.title or "",
                        summary=operation.summary or "",
                        body_markdown=operation.body_markdown or "",
                        importance=importance,
                        version=current.version + 1,
                        updated_at_ms=now_ms,
                    )
                    new_revisions.append(
                        WikiRevision(
                            page_id=current.id,
                            version=updated.version,
                            action="update",
                            actor="b_auto",
                            snapshot_title=updated.title,
                            snapshot_summary=updated.summary,
                            snapshot_body=updated.body_markdown,
                            reason="",
                            created_at_ms=now_ms,
                        )
                    )
                else:
                    updated = replace(
                        current,
                        status="retired",
                        version=current.version + 1,
                        updated_at_ms=now_ms,
                    )
                    new_revisions.append(
                        WikiRevision(
                            page_id=current.id,
                            version=updated.version,
                            action="retire",
                            actor="b_auto",
                            snapshot_title=current.title,
                            snapshot_summary=current.summary,
                            snapshot_body=current.body_markdown,
                            reason=operation.reason or "",
                            created_at_ms=now_ms,
                        )
                    )
                collect_evidence(current.id, updated.version, operation.evidence_message_ids)
                working_pages[current.id] = updated
                result_pages.append(updated)
            for message_id in unique_ids:
                if message_id not in self._messages:
                    raise MemoryRepoConflictError("要标记的对话消息不存在")
            for message_id in unique_ids:
                message = self._messages[message_id]
                if message.memory_processed == 0:
                    self._messages[message_id] = replace(message, memory_processed=1)
            self._pages = working_pages
            self._revisions.extend(new_revisions)
            self._evidence.extend(new_evidence)
            return result_pages

    # ---- 3. 显式工具写入 ----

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
    ) -> tuple[WikiPage, bool]:
        with self._lock:
            if target_page_id is not None:
                current = self._pages.get(target_page_id)
                if current is None or current.status != "active":
                    raise MemoryPageNotFoundError()
                if current.scope != scope or current.book_id != book_id:
                    raise MemoryRepoConflictError("目标记忆页作用域与请求不一致")
                return self._explicit_update(current, title, summary, body_markdown, now_ms)
            matches = [
                page
                for page in self._pages.values()
                if page.status == "active"
                and page.scope == scope
                and page.book_id == book_id
                and page.title == title
            ]
            if matches:
                matches.sort(key=_page_order_key)
                return self._explicit_update(matches[0], title, summary, body_markdown, now_ms)
            if scope == "user":
                if book_id is not None:
                    raise MemoryRepoConflictError("user 作用域记忆页不能绑定 book_id")
                normalized_book_id: str | None = None
            elif scope == "book":
                if not isinstance(book_id, str) or not book_id:
                    raise MemoryRepoConflictError("book 作用域记忆页必须提供 book_id")
                normalized_book_id = book_id
            else:
                raise MemoryRepoConflictError("未知的记忆作用域")
            page_id = uuid.uuid4().hex
            while page_id in self._pages:
                page_id = uuid.uuid4().hex
            page = WikiPage(
                id=page_id,
                scope=scope,
                book_id=normalized_book_id,
                title=title,
                summary=summary,
                body_markdown=body_markdown,
                origin="explicit",
                status="active",
                version=1,
                created_at_ms=now_ms,
                updated_at_ms=now_ms,
            )
            self._pages[page_id] = page
            self._revisions.append(
                WikiRevision(
                    page_id=page_id,
                    version=1,
                    action="create",
                    actor="explicit_tool",
                    snapshot_title=title,
                    snapshot_summary=summary,
                    snapshot_body=body_markdown,
                    reason="",
                    created_at_ms=now_ms,
                )
            )
            return page, True

    def _explicit_update(
        self,
        current: WikiPage,
        title: str,
        summary: str,
        body_markdown: str,
        now_ms: int,
    ) -> tuple[WikiPage, bool]:
        updated = replace(
            current,
            title=title,
            summary=summary,
            body_markdown=body_markdown,
            origin="explicit",
            version=current.version + 1,
            updated_at_ms=now_ms,
        )
        self._pages[current.id] = updated
        self._revisions.append(
            WikiRevision(
                page_id=current.id,
                version=updated.version,
                action="update",
                actor="explicit_tool",
                snapshot_title=title,
                snapshot_summary=summary,
                snapshot_body=body_markdown,
                reason="",
                created_at_ms=now_ms,
            )
        )
        return updated, False

    # ---- 4. 第三层向量与语料读取 ----

    def fetch_pending_embeddings(self, *, limit: int) -> list[tuple[int, str]]:
        with self._lock:
            rows = [
                (message_id, message.content)
                for message_id, message in sorted(self._messages.items())
                if message.kind in ("user", "reply")
                and message_id not in self._embeddings
            ]
        return rows[: max(limit, 0)]

    def save_embeddings(self, *, items: list[tuple[int, list[float]]]) -> int:
        for _, vector in items:
            if len(vector) != constants.EMBEDDING_DIM:
                raise ValueError(
                    f"向量维度必须为 {constants.EMBEDDING_DIM}，实际为 {len(vector)}"
                )
        saved = 0
        with self._lock:
            for message_id, vector in items:
                if message_id in self._messages and message_id not in self._embeddings:
                    self._embeddings[message_id] = [float(value) for value in vector]
                    saved += 1
        return saved

    def search_vector_conversations(
        self,
        *,
        query_vector: list[float],
        book_id_filter: str | None,
        restrict_to_book: bool,
        limit: int,
    ) -> list[tuple[DialogueMessage, float]]:
        with self._lock:
            scored: list[tuple[DialogueMessage, float]] = []
            for message_id, vector in self._embeddings.items():
                message = self._messages.get(message_id)
                if message is None or message.kind not in ("user", "reply"):
                    continue
                if restrict_to_book:
                    if book_id_filter is None:
                        if message.book_id is not None:
                            continue
                    elif message.book_id != book_id_filter:
                        continue
                score = self._cosine_similarity(query_vector, vector)
                scored.append((message, score))
        scored.sort(key=lambda item: (-item[1], item[0].id))
        if limit <= 0:
            return []
        return scored[:limit]

    def fetch_bm25_corpus(self) -> list[tuple[int, str | None, str]]:
        with self._lock:
            return [
                (message.id, message.book_id, message.content)
                for message in sorted(self._messages.values(), key=lambda m: m.id)
                if message.kind in ("user", "reply")
            ]

    def get_conversations_by_ids(self, ids: list[int]) -> list[DialogueMessage]:
        with self._lock:
            result: list[DialogueMessage] = []
            for message_id in ids:
                message = self._messages.get(message_id)
                if message is not None:
                    result.append(message)
            return result

    # ---- 5. HTTP 可观测只读方法 ----

    def list_active_pages(self, *, scope: str, book_id: str | None) -> list[WikiPage]:
        with self._lock:
            pages = [
                page
                for page in self._pages.values()
                if page.status == "active"
                and page.scope == scope
                and page.book_id == book_id
            ]
        pages.sort(key=_page_order_key)
        return pages

    def list_pages_for_index(
        self, *, current_book_id: str | None, max_user: int, max_book: int
    ) -> tuple[list[WikiPage], list[WikiPage]]:
        user_pages = self.list_active_pages(scope="user", book_id=None)[: max(max_user, 0)]
        if current_book_id is None:
            return user_pages, []
        book_pages = self.list_active_pages(scope="book", book_id=current_book_id)[
            : max(max_book, 0)
        ]
        return user_pages, book_pages

    def get_page(self, page_id: str, *, current_book_id: str | None) -> WikiPage:
        with self._lock:
            page = self._pages.get(page_id)
            if page is None or page.status != "active":
                raise MemoryPageNotFoundError()
            if page.scope == "book" and page.book_id != current_book_id:
                raise MemoryPageNotFoundError()
            return page

    def list_wiki_pages(
        self, *, scope: str | None, status: str | None, limit: int, offset: int
    ) -> tuple[list[WikiPage], int]:
        with self._lock:
            pages = [
                page
                for page in self._pages.values()
                if (scope is None or page.scope == scope)
                and (status is None or page.status == status)
            ]
        pages.sort(key=_page_order_key)
        total = len(pages)
        start = max(offset, 0)
        end = start + max(limit, 0)
        return pages[start:end], total

    def list_recent_revisions(
        self, *, page_id: str | None, limit: int
    ) -> list[WikiRevision]:
        with self._lock:
            revisions = [
                revision
                for revision in self._revisions
                if page_id is None or revision.page_id == page_id
            ]
        revisions.sort(key=_revision_order_key)
        return revisions[: max(limit, 0)]

    def stats_snapshot(self) -> dict[str, int]:
        with self._lock:
            messages = list(self._messages.values())
            pages = list(self._pages.values())
            active_pages = [page for page in pages if page.status == "active"]
            return {
                "total_conversations": len(messages),
                "unprocessed_messages": sum(
                    1 for message in messages if message.memory_processed == 0
                ),
                "unembedded_messages": sum(
                    1
                    for message in messages
                    if message.kind in ("user", "reply")
                    and message.id not in self._embeddings
                ),
                "active_wiki_pages": len(active_pages),
                "user_wiki_pages": sum(1 for page in active_pages if page.scope == "user"),
                "book_wiki_pages": sum(1 for page in active_pages if page.scope == "book"),
                "explicit_wiki_pages": sum(
                    1 for page in active_pages if page.origin == "explicit"
                ),
            }

    # ---- 6. V3：wiki 向量、混合检索支撑、访问强化与休眠/唤醒 ----

    def fetch_pending_wiki_embeddings(
        self, *, limit: int
    ) -> list[tuple[str, int, str]]:
        with self._lock:
            pending: list[tuple[WikiPage, str]] = []
            for page in self._pages.values():
                if page.status != "active":
                    continue
                stored = self._wiki_embeddings.get(page.id)
                if stored is not None and stored[0] == page.version:
                    continue
                text = f"{page.title}\n{page.summary}\n{page.body_markdown}"
                pending.append((page, text))
        pending.sort(key=lambda item: _page_order_key(item[0]))
        limit_value = max(int(limit), 0)
        return [
            (page.id, page.version, text) for page, text in pending[:limit_value]
        ]

    def save_wiki_embeddings(
        self, *, items: list[tuple[str, int, list[float]]]
    ) -> int:
        for _page_id, _version, vector in items:
            if len(vector) != constants.EMBEDDING_DIM:
                raise ValueError(
                    f"向量维度必须为 {constants.EMBEDDING_DIM}，实际为 {len(vector)}"
                )
        saved = 0
        with self._lock:
            for page_id, version, vector in items:
                page = self._pages.get(page_id)
                if page is None or page.status != "active" or page.version != version:
                    continue
                stored = self._wiki_embeddings.get(page_id)
                if stored is not None and stored[0] == version:
                    continue
                self._wiki_embeddings[page_id] = (
                    version,
                    [float(value) for value in vector],
                )
                saved += 1
        return saved

    def search_vector_wiki_pages(
        self,
        *,
        query_vector: list[float],
        current_book_id: str | None,
        scope: str = "context",
        include_dormant: bool = True,
        limit: int,
    ) -> list[tuple[WikiPage, float]]:
        if len(query_vector) != constants.EMBEDDING_DIM:
            raise ValueError(
                f"查询向量维度必须为 {constants.EMBEDDING_DIM}，实际为 {len(query_vector)}"
            )
        _validate_wiki_scope(scope)
        with self._lock:
            scored: list[tuple[WikiPage, float]] = []
            for page_id, (_stored_version, vector) in self._wiki_embeddings.items():
                page = self._pages.get(page_id)
                if page is None:
                    continue
                if not _wiki_page_status_allowed(page.status, include_dormant):
                    continue
                if not _wiki_page_in_scope(page, current_book_id, scope):
                    continue
                similarity = self._cosine_similarity(query_vector, vector)
                scored.append((page, similarity))
        scored.sort(key=lambda item: (-item[1], item[0].id))
        limit_value = max(int(limit), 0)
        return scored[:limit_value]

    def list_wiki_pages_for_scope(
        self,
        *,
        current_book_id: str | None,
        scope: str = "context",
        include_dormant: bool = False,
    ) -> list[WikiPage]:
        _validate_wiki_scope(scope)
        with self._lock:
            pages = [
                page
                for page in self._pages.values()
                if _wiki_page_status_allowed(page.status, include_dormant)
                and _wiki_page_in_scope(page, current_book_id, scope)
            ]
        pages.sort(key=_page_order_key)
        return pages

    def touch_page_access(self, *, page_id: str, now_ms: int) -> bool:
        with self._lock:
            page = self._pages.get(page_id)
            if page is None or page.status != "active":
                return False
            self._pages[page_id] = replace(
                page,
                access_count=page.access_count + 1,
                last_accessed_at_ms=now_ms,
            )
            return True

    def mark_page_dormant(
        self,
        *,
        page_id: str,
        expected_version: int,
        now_ms: int,
        reason: str,
    ) -> WikiPage:
        with self._lock:
            current = self._pages.get(page_id)
            if current is None:
                raise MemoryRepoConflictError("目标记忆页不存在或已失效")
            if current.origin == "explicit":
                raise MemoryRepoProtectedError("用户显式记忆页不允许自动休眠")
            if current.status != "active" or current.version != expected_version:
                raise MemoryRepoConflictError("目标记忆页状态或版本已变化")
            new_version = current.version + 1
            updated = replace(
                current,
                status="dormant",
                version=new_version,
                updated_at_ms=now_ms,
            )
            self._pages[page_id] = updated
            self._revisions.append(
                WikiRevision(
                    page_id=current.id,
                    version=new_version,
                    action="dormant",
                    actor="system_review",
                    snapshot_title=current.title,
                    snapshot_summary=current.summary,
                    snapshot_body=current.body_markdown,
                    reason=reason,
                    created_at_ms=now_ms,
                )
            )
            return updated

    def revive_page(self, *, page_id: str, now_ms: int) -> WikiPage:
        with self._lock:
            current = self._pages.get(page_id)
            if current is None:
                raise MemoryPageNotFoundError()
            if current.status == "active":
                return current
            if current.status == "retired":
                raise MemoryRepoConflictError("目标记忆页已废止，不可唤醒")
            if current.origin == "explicit":
                raise MemoryRepoConflictError("用户显式记忆页不允许自动唤醒")
            new_version = current.version + 1
            new_access_count = current.access_count + 1
            updated = replace(
                current,
                status="active",
                version=new_version,
                updated_at_ms=now_ms,
                access_count=new_access_count,
                last_accessed_at_ms=now_ms,
            )
            self._pages[page_id] = updated
            self._revisions.append(
                WikiRevision(
                    page_id=current.id,
                    version=new_version,
                    action="revive",
                    actor="system_review",
                    snapshot_title=current.title,
                    snapshot_summary=current.summary,
                    snapshot_body=current.body_markdown,
                    reason="检索命中自动唤醒",
                    created_at_ms=now_ms,
                )
            )
            return updated

    def list_page_evidence(
        self, *, page_id: str, version: int | None = None
    ) -> list[MemoryEvidence]:
        with self._lock:
            items = [
                item
                for item in self._evidence
                if item.page_id == page_id
                and (version is None or item.version == version)
            ]
        items.sort(key=lambda item: (-item.version, item.message_id))
        return items

    # ---- 7. 记忆管理员操作（memory-admin-architecture §5.2） ----

    def _copy_version_evidence(
        self, page_id: str, from_version: int, to_version: int
    ) -> list[MemoryEvidence]:
        return [
            replace(item, version=to_version)
            for item in self._evidence
            if item.page_id == page_id and item.version == from_version
        ]

    def admin_get_page(self, *, page_id: str) -> WikiPage:
        with self._lock:
            page = self._pages.get(page_id)
            if page is None:
                raise MemoryPageNotFoundError()
            return page

    def admin_list_pages(
        self,
        *,
        scope: str,
        bound_book_id: str | None,
        status: str | None,
        query: str | None,
        limit: int,
        offset: int,
    ) -> tuple[list[WikiPage], int]:
        _validate_admin_list_params(
            scope=scope,
            bound_book_id=bound_book_id,
            status=status,
            query=query,
            limit=limit,
            offset=offset,
        )
        needle = None if query is None else query.casefold()
        with self._lock:
            pages: list[WikiPage] = []
            for page in self._pages.values():
                if scope == "context":
                    visible = page.scope == "user" or (
                        bound_book_id is not None
                        and page.scope == "book"
                        and page.book_id == bound_book_id
                    )
                elif scope == "user":
                    visible = page.scope == "user"
                else:
                    visible = page.scope == "book" and page.book_id == bound_book_id
                if not visible:
                    continue
                if status is not None and page.status != status:
                    continue
                if needle is not None:
                    haystack = f"{page.title} {page.summary} {page.body_markdown}"
                    if needle not in haystack.casefold():
                        continue
                pages.append(page)
        pages.sort(key=_page_order_key)
        total = len(pages)
        return pages[offset : offset + limit], total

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
    ) -> WikiPage:
        normalized_book_id = _validate_admin_scope_and_book(scope, book_id)
        with self._lock:
            current = self._pages.get(page_id)
            if current is None:
                raise MemoryPageNotFoundError()
            if (
                current.status != "active"
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆页状态或版本已变化")
            new_version = current.version + 1
            updated = replace(
                current,
                title=title,
                summary=summary,
                body_markdown=body_markdown,
                importance=importance,
                scope=scope,
                book_id=normalized_book_id,
                version=new_version,
                updated_at_ms=now_ms,
            )
            revision = WikiRevision(
                page_id=current.id,
                version=new_version,
                action="update",
                actor="memory_admin",
                snapshot_title=title,
                snapshot_summary=summary,
                snapshot_body=body_markdown,
                reason=reason,
                created_at_ms=now_ms,
            )
            new_evidence = self._copy_version_evidence(
                current.id, current.version, new_version
            )
            self._pages[page_id] = updated
            self._revisions.append(revision)
            self._evidence.extend(new_evidence)
            return updated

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
    ) -> tuple[WikiPage, list[WikiPage]]:
        pairs = _validate_admin_merge_request(target_page_id, page_versions)
        with self._lock:
            pages_by_id: dict[str, WikiPage] = {}
            for page_id, _version in pairs:
                page = self._pages.get(page_id)
                if page is None:
                    raise MemoryPageNotFoundError()
                pages_by_id[page_id] = page
            target = pages_by_id[target_page_id]
            for page_id, version in pairs:
                page = pages_by_id[page_id]
                if page.status != "active" or page.version != version:
                    raise MemoryRepoConflictError("合并目标页面状态或版本已变化")
            for page_id, _version in pairs:
                page = pages_by_id[page_id]
                if page.scope != target.scope or page.book_id != target.book_id:
                    raise MemoryRepoConflictError("合并页面作用域不一致")

            new_target_version = target.version + 1
            new_origin = (
                "explicit"
                if any(pages_by_id[page_id].origin == "explicit" for page_id, _ in pairs)
                else target.origin
            )
            updated_target = replace(
                target,
                title=title,
                summary=summary,
                body_markdown=body_markdown,
                importance=importance,
                origin=new_origin,
                status="active",
                version=new_target_version,
                updated_at_ms=now_ms,
            )
            new_revisions: list[WikiRevision] = [
                WikiRevision(
                    page_id=target.id,
                    version=new_target_version,
                    action="update",
                    actor="memory_admin",
                    snapshot_title=title,
                    snapshot_summary=summary,
                    snapshot_body=body_markdown,
                    reason=reason,
                    created_at_ms=now_ms,
                )
            ]
            new_evidence: list[MemoryEvidence] = []
            seen_message_ids: set[int] = set()
            for page_id, version in pairs:
                page_items = [
                    item
                    for item in self._evidence
                    if item.page_id == page_id and item.version == version
                ]
                page_items.sort(key=lambda item: item.message_id)
                for item in page_items:
                    if item.message_id in seen_message_ids:
                        continue
                    seen_message_ids.add(item.message_id)
                    new_evidence.append(
                        MemoryEvidence(
                            page_id=target.id,
                            version=new_target_version,
                            message_id=item.message_id,
                            quote=item.quote,
                            created_at_ms=item.created_at_ms,
                        )
                    )
            updated_sources: list[WikiPage] = []
            updated_pages: dict[str, WikiPage] = {target.id: updated_target}
            for page_id, version in pairs:
                if page_id == target_page_id:
                    continue
                source = pages_by_id[page_id]
                source_new_version = source.version + 1
                updated_source = replace(
                    source,
                    status="retired",
                    version=source_new_version,
                    updated_at_ms=now_ms,
                )
                updated_sources.append(updated_source)
                updated_pages[source.id] = updated_source
                new_revisions.append(
                    WikiRevision(
                        page_id=source.id,
                        version=source_new_version,
                        action="retire",
                        actor="memory_admin",
                        snapshot_title=source.title,
                        snapshot_summary=source.summary,
                        snapshot_body=source.body_markdown,
                        reason=f"合并至 {target_page_id}：{reason}",
                        created_at_ms=now_ms,
                    )
                )
                source_items = [
                    item
                    for item in self._evidence
                    if item.page_id == source.id and item.version == version
                ]
                source_items.sort(key=lambda item: item.message_id)
                for item in source_items:
                    new_evidence.append(
                        MemoryEvidence(
                            page_id=source.id,
                            version=source_new_version,
                            message_id=item.message_id,
                            quote=item.quote,
                            created_at_ms=item.created_at_ms,
                        )
                    )
            for page_id, page in updated_pages.items():
                self._pages[page_id] = page
            self._revisions.extend(new_revisions)
            self._evidence.extend(new_evidence)
            return updated_target, updated_sources

    def admin_retire_page(
        self, *, page_id: str, expected_version: int, reason: str, now_ms: int
    ) -> WikiPage:
        with self._lock:
            current = self._pages.get(page_id)
            if current is None:
                raise MemoryPageNotFoundError()
            if (
                current.status not in ("active", "dormant")
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆页状态或版本已变化")
            new_version = current.version + 1
            updated = replace(
                current,
                status="retired",
                version=new_version,
                updated_at_ms=now_ms,
            )
            revision = WikiRevision(
                page_id=current.id,
                version=new_version,
                action="retire",
                actor="memory_admin",
                snapshot_title=current.title,
                snapshot_summary=current.summary,
                snapshot_body=current.body_markdown,
                reason=reason,
                created_at_ms=now_ms,
            )
            new_evidence = self._copy_version_evidence(
                current.id, current.version, new_version
            )
            self._pages[page_id] = updated
            self._revisions.append(revision)
            self._evidence.extend(new_evidence)
            return updated

    def admin_restore_page(
        self, *, page_id: str, expected_version: int, reason: str, now_ms: int
    ) -> WikiPage:
        with self._lock:
            current = self._pages.get(page_id)
            if current is None:
                raise MemoryPageNotFoundError()
            if (
                current.status not in ("dormant", "retired")
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆页状态或版本已变化")
            new_version = current.version + 1
            updated = replace(
                current,
                status="active",
                version=new_version,
                updated_at_ms=now_ms,
            )
            revision = WikiRevision(
                page_id=current.id,
                version=new_version,
                action="revive",
                actor="memory_admin",
                snapshot_title=current.title,
                snapshot_summary=current.summary,
                snapshot_body=current.body_markdown,
                reason=reason,
                created_at_ms=now_ms,
            )
            new_evidence = self._copy_version_evidence(
                current.id, current.version, new_version
            )
            self._pages[page_id] = updated
            self._revisions.append(revision)
            self._evidence.extend(new_evidence)
            return updated

    def admin_revert_page(
        self,
        *,
        page_id: str,
        expected_version: int,
        target_version: int,
        reason: str,
        now_ms: int,
    ) -> WikiPage:
        with self._lock:
            current = self._pages.get(page_id)
            if current is None:
                raise MemoryPageNotFoundError()
            if (
                current.status != "active"
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆页状态或版本已变化")
            if (
                not _is_strict_int(target_version)
                or target_version <= 0
                or target_version >= expected_version
            ):
                raise MemoryRepoConflictError("回退目标版本不合法")
            target_revision = next(
                (
                    revision
                    for revision in self._revisions
                    if revision.page_id == page_id and revision.version == target_version
                ),
                None,
            )
            if target_revision is None:
                raise MemoryRepoConflictError("回退目标版本不存在")
            new_version = current.version + 1
            restored_title = target_revision.snapshot_title
            restored_summary = target_revision.snapshot_summary
            restored_body = target_revision.snapshot_body
            updated = replace(
                current,
                title=restored_title,
                summary=restored_summary,
                body_markdown=restored_body,
                version=new_version,
                updated_at_ms=now_ms,
            )
            revision = WikiRevision(
                page_id=current.id,
                version=new_version,
                action="update",
                actor="memory_admin",
                snapshot_title=restored_title,
                snapshot_summary=restored_summary,
                snapshot_body=restored_body,
                reason=f"回退至 v{target_version}：{reason}",
                created_at_ms=now_ms,
            )
            new_evidence = self._copy_version_evidence(
                current.id, current.version, new_version
            )
            self._pages[page_id] = updated
            self._revisions.append(revision)
            self._evidence.extend(new_evidence)
            return updated

    @staticmethod
    def _cosine_similarity(left: list[float], right: list[float]) -> float:
        dot = 0.0
        left_norm = 0.0
        right_norm = 0.0
        for a, b in zip(left, right):
            dot += a * b
            left_norm += a * a
            right_norm += b * b
        if left_norm <= 0.0 or right_norm <= 0.0:
            return 0.0
        return dot / (math.sqrt(left_norm) * math.sqrt(right_norm))


__all__ = [
    "ConversationHit",
    "DialogueMessage",
    "DialogueMessageInput",
    "InMemoryMemoryRepo",
    "MemoryConfigError",
    "MemoryEvidence",
    "MemoryInvalidInputError",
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
