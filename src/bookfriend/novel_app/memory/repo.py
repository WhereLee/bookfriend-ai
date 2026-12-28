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
            result_pages: list[WikiPage] = []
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
                    updated = replace(
                        current,
                        title=operation.title or "",
                        summary=operation.summary or "",
                        body_markdown=operation.body_markdown or "",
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
