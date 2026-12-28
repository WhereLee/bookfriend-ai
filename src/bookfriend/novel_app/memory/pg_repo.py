"""PostgreSQL 仓储实现（Spec v2 §5 / §6.2）。

所有 SQL 值统一走 %s 参数绑定；只读或单语句使用 db_connection，多语句原子操作使用
db_transaction（块内异常自动回滚并向上抛出）；返回行一律映射为 repo.py 的 frozen
dataclass，不向外透出裸 dict。
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

import psycopg

from . import constants
from .config import MemorySettings
from .db import db_connection, db_transaction
from .repo import (
    DialogueMessage,
    DialogueMessageInput,
    MemoryOperationInput,
    MemoryPageNotFoundError,
    MemoryRepoConflictError,
    MemoryRepoProtectedError,
    WikiPage,
    WikiRevision,
)

_MESSAGE_COLUMNS = (
    "id, session_id, seq, book_id, turn_index, role, kind, content, "
    "created_at_ms, memory_processed"
)
_PAGE_COLUMNS = (
    "id, scope, book_id, title, summary, body_markdown, origin, status, "
    "version, created_at_ms, updated_at_ms"
)
_REVISION_COLUMNS = (
    "page_id, version, action, actor, snapshot_title, snapshot_summary, "
    "snapshot_body, reason, created_at_ms"
)
_SELECT_MESSAGE = f"SELECT {_MESSAGE_COLUMNS} FROM memory_conversations"
_SELECT_PAGE = f"SELECT {_PAGE_COLUMNS} FROM memory_wiki_pages"
_SELECT_REVISION = f"SELECT {_REVISION_COLUMNS} FROM memory_wiki_revisions"

_PAGE_ORDER = " ORDER BY updated_at_ms DESC, id ASC"
_REVISION_ORDER = " ORDER BY created_at_ms DESC, version DESC, page_id ASC, id DESC"


def _vector_text(vector: list[float]) -> str:
    return "[" + ",".join(f"{float(value):.7f}" for value in vector) + "]"


def _row_to_message(row: dict[str, Any]) -> DialogueMessage:
    return DialogueMessage(
        id=int(row["id"]),
        session_id=str(row["session_id"]),
        seq=int(row["seq"]),
        book_id=row["book_id"],
        turn_index=int(row["turn_index"]),
        role=str(row["role"]),
        kind=str(row["kind"]),
        content=str(row["content"]),
        created_at_ms=int(row["created_at_ms"]),
        memory_processed=int(row["memory_processed"]),
    )


def _row_to_page(row: dict[str, Any]) -> WikiPage:
    return WikiPage(
        id=str(row["id"]),
        scope=str(row["scope"]),
        book_id=row["book_id"],
        title=str(row["title"]),
        summary=str(row["summary"]),
        body_markdown=str(row["body_markdown"]),
        origin=str(row["origin"]),
        status=str(row["status"]),
        version=int(row["version"]),
        created_at_ms=int(row["created_at_ms"]),
        updated_at_ms=int(row["updated_at_ms"]),
    )


def _row_to_revision(row: dict[str, Any]) -> WikiRevision:
    return WikiRevision(
        page_id=str(row["page_id"]),
        version=int(row["version"]),
        action=str(row["action"]),
        actor=str(row["actor"]),
        snapshot_title=str(row["snapshot_title"]),
        snapshot_summary=str(row["snapshot_summary"]),
        snapshot_body=str(row["snapshot_body"]),
        reason=str(row["reason"]),
        created_at_ms=int(row["created_at_ms"]),
    )


class PgMemoryRepo:
    """MemoryRepo 的真实 PostgreSQL 实现。"""

    def __init__(self, settings: MemorySettings) -> None:
        self.settings = settings

    # ------------------------------------------------------------------
    # 内部辅助
    # ------------------------------------------------------------------

    @staticmethod
    def _insert_revision(
        conn: psycopg.Connection,
        *,
        page_id: str,
        version: int,
        action: str,
        actor: str,
        snapshot_title: str,
        snapshot_summary: str,
        snapshot_body: str,
        reason: str,
        now_ms: int,
    ) -> None:
        conn.execute(
            "INSERT INTO memory_wiki_revisions "
            "(page_id, version, action, actor, snapshot_title, snapshot_summary, "
            "snapshot_body, reason, created_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                page_id,
                version,
                action,
                actor,
                snapshot_title,
                snapshot_summary,
                snapshot_body,
                reason,
                now_ms,
            ),
        )

    @staticmethod
    def _explicit_update(
        conn: psycopg.Connection,
        current: WikiPage,
        *,
        title: str,
        summary: str,
        body_markdown: str,
        now_ms: int,
    ) -> tuple[WikiPage, bool]:
        new_version = current.version + 1
        conn.execute(
            "UPDATE memory_wiki_pages SET title = %s, summary = %s, "
            "body_markdown = %s, origin = 'explicit', version = %s, updated_at_ms = %s "
            "WHERE id = %s",
            (title, summary, body_markdown, new_version, now_ms, current.id),
        )
        PgMemoryRepo._insert_revision(
            conn,
            page_id=current.id,
            version=new_version,
            action="update",
            actor="explicit_tool",
            snapshot_title=title,
            snapshot_summary=summary,
            snapshot_body=body_markdown,
            reason="",
            now_ms=now_ms,
        )
        updated = replace(
            current,
            title=title,
            summary=summary,
            body_markdown=body_markdown,
            origin="explicit",
            version=new_version,
            updated_at_ms=now_ms,
        )
        return updated, False

    @staticmethod
    def _normalize_new_scope(scope: str, book_id: str | None) -> str | None:
        if scope == "user":
            if book_id is not None:
                raise MemoryRepoConflictError("user 作用域记忆页不能绑定 book_id")
            return None
        if scope == "book":
            if not isinstance(book_id, str) or not book_id:
                raise MemoryRepoConflictError("book 作用域记忆页必须提供 book_id")
            return book_id
        raise MemoryRepoConflictError("未知的记忆作用域")

    # ------------------------------------------------------------------
    # 1. 对账与游标
    # ------------------------------------------------------------------

    def get_ingest_cursor(self, session_id: str) -> int:
        with db_connection(self.settings) as conn:
            row = conn.execute(
                "SELECT last_seq FROM memory_ingest_cursors WHERE session_id = %s",
                (session_id,),
            ).fetchone()
        if row is None:
            return -1
        return int(row["last_seq"])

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
        with db_transaction(self.settings) as conn:
            for row in rows:
                result = conn.execute(
                    "INSERT INTO memory_conversations "
                    "(session_id, seq, book_id, turn_index, role, kind, content, created_at_ms) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (session_id, seq) DO NOTHING RETURNING id",
                    (
                        row.session_id,
                        row.seq,
                        row.book_id,
                        row.turn_index,
                        row.role,
                        row.kind,
                        row.content,
                        row.created_at_ms,
                    ),
                ).fetchone()
                if result is not None:
                    inserted += 1
            if inserted > 0:
                conn.execute(
                    "INSERT INTO memory_meta (key, value) VALUES ('corpus_version', '1') "
                    "ON CONFLICT (key) DO UPDATE SET "
                    "value = ((memory_meta.value::bigint + 1)::text)"
                )
                conn.execute(
                    "INSERT INTO memory_ingest_cursors "
                    "(session_id, last_seq, book_id, updated_at_ms) "
                    "VALUES (%s, %s, %s, %s) "
                    "ON CONFLICT (session_id) DO UPDATE SET "
                    "last_seq = GREATEST("
                    "COALESCE(memory_ingest_cursors.last_seq, -1), EXCLUDED.last_seq), "
                    "book_id = EXCLUDED.book_id, "
                    "updated_at_ms = EXCLUDED.updated_at_ms",
                    (session_id, next_last_seq, book_id, now_ms),
                )
        return inserted

    def get_corpus_version(self) -> int:
        with db_connection(self.settings) as conn:
            row = conn.execute(
                "SELECT value FROM memory_meta WHERE key = %s",
                ("corpus_version",),
            ).fetchone()
        if row is None:
            return 0
        return int(row["value"])

    # ------------------------------------------------------------------
    # 2. B 组批读取与原子提交
    # ------------------------------------------------------------------

    def count_unprocessed_closed_turns(self) -> dict[str | None, int]:
        with db_connection(self.settings) as conn:
            rows = conn.execute(
                "SELECT book_id, COUNT(DISTINCT (session_id, turn_index)) AS cnt "
                "FROM memory_conversations "
                "WHERE memory_processed = 0 AND kind IN ('user', 'reply') "
                "GROUP BY book_id"
            ).fetchall()
        return {row["book_id"]: int(row["cnt"]) for row in rows}

    def fetch_unprocessed_batch(
        self,
        *,
        book_id: str | None,
        max_messages: int,
        max_dialogue_chars: int,
        context_per_message_chars: int,
    ) -> list[DialogueMessage]:
        del context_per_message_chars
        order_sql = " ORDER BY turn_index ASC, session_id ASC, seq ASC, id ASC"
        with db_connection(self.settings) as conn:
            if book_id is None:
                rows = conn.execute(
                    f"{_SELECT_MESSAGE} "
                    "WHERE memory_processed = 0 AND book_id IS NULL" + order_sql
                ).fetchall()
            else:
                rows = conn.execute(
                    f"{_SELECT_MESSAGE} "
                    "WHERE memory_processed = 0 AND book_id = %s" + order_sql,
                    (book_id,),
                ).fetchall()
        messages = [_row_to_message(row) for row in rows]
        groups: list[list[DialogueMessage]] = []
        for message in messages:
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
        result_pages: list[WikiPage] = []
        with db_transaction(self.settings) as conn:
            for operation in operations:
                action = operation.action
                if action == "create":
                    page_book_id = self._normalize_new_scope(
                        operation.scope, operation.book_id
                    )
                    page_id = uuid.uuid4().hex
                    title = operation.title or ""
                    summary = operation.summary or ""
                    body_markdown = operation.body_markdown or ""
                    conn.execute(
                        "INSERT INTO memory_wiki_pages "
                        "(id, scope, book_id, title, summary, body_markdown, origin, "
                        "status, version, created_at_ms, updated_at_ms) "
                        "VALUES (%s, %s, %s, %s, %s, %s, 'auto', 'active', 1, %s, %s)",
                        (
                            page_id,
                            operation.scope,
                            page_book_id,
                            title,
                            summary,
                            body_markdown,
                            now_ms,
                            now_ms,
                        ),
                    )
                    self._insert_revision(
                        conn,
                        page_id=page_id,
                        version=1,
                        action="create",
                        actor="b_auto",
                        snapshot_title=title,
                        snapshot_summary=summary,
                        snapshot_body=body_markdown,
                        reason="",
                        now_ms=now_ms,
                    )
                    result_pages.append(
                        WikiPage(
                            id=page_id,
                            scope=operation.scope,
                            book_id=page_book_id,
                            title=title,
                            summary=summary,
                            body_markdown=body_markdown,
                            origin="auto",
                            status="active",
                            version=1,
                            created_at_ms=now_ms,
                            updated_at_ms=now_ms,
                        )
                    )
                    continue
                if action not in ("update", "retire"):
                    raise MemoryRepoConflictError("未知的记忆操作类型")
                target_id = operation.target_page_id
                row = None
                if target_id:
                    row = conn.execute(
                        f"{_SELECT_PAGE} WHERE id = %s FOR UPDATE",
                        (target_id,),
                    ).fetchone()
                if row is None or row["status"] != "active":
                    raise MemoryRepoConflictError("目标记忆页不存在或已废止")
                if row["origin"] == "explicit":
                    raise MemoryRepoProtectedError("用户显式记忆页不允许自动修改或废止")
                current = _row_to_page(row)
                expected_version = expected.get(current.id)
                if expected_version is None or current.version != expected_version:
                    raise MemoryRepoConflictError("目标记忆页版本已变化")
                if (
                    operation.scope != current.scope
                    or operation.book_id != current.book_id
                ):
                    raise MemoryRepoConflictError("目标记忆页作用域与请求不一致")
                new_version = current.version + 1
                if action == "update":
                    title = operation.title or ""
                    summary = operation.summary or ""
                    body_markdown = operation.body_markdown or ""
                    conn.execute(
                        "UPDATE memory_wiki_pages SET title = %s, summary = %s, "
                        "body_markdown = %s, version = %s, updated_at_ms = %s "
                        "WHERE id = %s",
                        (title, summary, body_markdown, new_version, now_ms, current.id),
                    )
                    self._insert_revision(
                        conn,
                        page_id=current.id,
                        version=new_version,
                        action="update",
                        actor="b_auto",
                        snapshot_title=title,
                        snapshot_summary=summary,
                        snapshot_body=body_markdown,
                        reason="",
                        now_ms=now_ms,
                    )
                    updated = replace(
                        current,
                        title=title,
                        summary=summary,
                        body_markdown=body_markdown,
                        version=new_version,
                        updated_at_ms=now_ms,
                    )
                else:
                    conn.execute(
                        "UPDATE memory_wiki_pages SET status = 'retired', "
                        "version = %s, updated_at_ms = %s WHERE id = %s",
                        (new_version, now_ms, current.id),
                    )
                    self._insert_revision(
                        conn,
                        page_id=current.id,
                        version=new_version,
                        action="retire",
                        actor="b_auto",
                        snapshot_title=current.title,
                        snapshot_summary=current.summary,
                        snapshot_body=current.body_markdown,
                        reason=operation.reason or "",
                        now_ms=now_ms,
                    )
                    updated = replace(
                        current,
                        status="retired",
                        version=new_version,
                        updated_at_ms=now_ms,
                    )
                result_pages.append(updated)
            if unique_ids:
                row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM memory_conversations "
                    "WHERE id = ANY(%s::bigint[])",
                    (unique_ids,),
                ).fetchone()
                if row is None or int(row["cnt"]) != len(unique_ids):
                    raise MemoryRepoConflictError("要标记的对话消息不存在")
                conn.execute(
                    "UPDATE memory_conversations SET memory_processed = 1 "
                    "WHERE id = ANY(%s::bigint[]) AND memory_processed = 0",
                    (unique_ids,),
                )
            conn.execute(
                "DELETE FROM memory_batches_state WHERE state_key = 'cooldown'"
            )
        return result_pages

    # ------------------------------------------------------------------
    # 3. 页读取与显式工具写入
    # ------------------------------------------------------------------

    def list_active_pages(self, *, scope: str, book_id: str | None) -> list[WikiPage]:
        with db_connection(self.settings) as conn:
            if scope == "user":
                rows = conn.execute(
                    f"{_SELECT_PAGE} WHERE status = 'active' AND scope = 'user' "
                    "AND book_id IS NULL" + _PAGE_ORDER
                ).fetchall()
            elif scope == "book":
                if book_id is None:
                    return []
                rows = conn.execute(
                    f"{_SELECT_PAGE} WHERE status = 'active' AND scope = 'book' "
                    "AND book_id = %s" + _PAGE_ORDER,
                    (book_id,),
                ).fetchall()
            else:
                return []
        return [_row_to_page(row) for row in rows]

    def list_pages_for_index(
        self, *, current_book_id: str | None, max_user: int, max_book: int
    ) -> tuple[list[WikiPage], list[WikiPage]]:
        user_limit = max(int(max_user), 0)
        book_limit = max(int(max_book), 0)
        with db_connection(self.settings) as conn:
            user_rows = conn.execute(
                f"{_SELECT_PAGE} WHERE status = 'active' AND scope = 'user' "
                "AND book_id IS NULL" + _PAGE_ORDER + " LIMIT %s",
                (user_limit,),
            ).fetchall()
            book_rows: list[dict[str, Any]] = []
            if current_book_id is not None and book_limit > 0:
                book_rows = conn.execute(
                    f"{_SELECT_PAGE} WHERE status = 'active' AND scope = 'book' "
                    "AND book_id = %s" + _PAGE_ORDER + " LIMIT %s",
                    (current_book_id, book_limit),
                ).fetchall()
        return (
            [_row_to_page(row) for row in user_rows],
            [_row_to_page(row) for row in book_rows],
        )

    def get_page(self, page_id: str, *, current_book_id: str | None) -> WikiPage:
        with db_connection(self.settings) as conn:
            row = conn.execute(
                f"{_SELECT_PAGE} WHERE id = %s",
                (page_id,),
            ).fetchone()
        if row is None:
            raise MemoryPageNotFoundError()
        page = _row_to_page(row)
        if page.status != "active":
            raise MemoryPageNotFoundError()
        if page.scope == "book" and page.book_id != current_book_id:
            raise MemoryPageNotFoundError()
        return page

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
        with db_transaction(self.settings) as conn:
            if target_page_id is not None:
                row = conn.execute(
                    f"{_SELECT_PAGE} WHERE id = %s FOR UPDATE",
                    (target_page_id,),
                ).fetchone()
                if row is None or row["status"] != "active":
                    raise MemoryPageNotFoundError()
                current = _row_to_page(row)
                if current.scope != scope or current.book_id != book_id:
                    raise MemoryRepoConflictError("目标记忆页作用域与请求不一致")
                return self._explicit_update(
                    conn,
                    current,
                    title=title,
                    summary=summary,
                    body_markdown=body_markdown,
                    now_ms=now_ms,
                )
            normalized_book_id = self._normalize_new_scope(scope, book_id)
            if scope == "user":
                row = conn.execute(
                    f"{_SELECT_PAGE} WHERE status = 'active' AND scope = 'user' "
                    "AND book_id IS NULL AND title = %s" + _PAGE_ORDER + " LIMIT 1 FOR UPDATE",
                    (title,),
                ).fetchone()
            else:
                row = conn.execute(
                    f"{_SELECT_PAGE} WHERE status = 'active' AND scope = 'book' "
                    "AND book_id = %s AND title = %s" + _PAGE_ORDER + " LIMIT 1 FOR UPDATE",
                    (normalized_book_id, title),
                ).fetchone()
            if row is not None:
                current = _row_to_page(row)
                return self._explicit_update(
                    conn,
                    current,
                    title=title,
                    summary=summary,
                    body_markdown=body_markdown,
                    now_ms=now_ms,
                )
            page_id = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO memory_wiki_pages "
                "(id, scope, book_id, title, summary, body_markdown, origin, status, "
                "version, created_at_ms, updated_at_ms) "
                "VALUES (%s, %s, %s, %s, %s, %s, 'explicit', 'active', 1, %s, %s)",
                (
                    page_id,
                    scope,
                    normalized_book_id,
                    title,
                    summary,
                    body_markdown,
                    now_ms,
                    now_ms,
                ),
            )
            self._insert_revision(
                conn,
                page_id=page_id,
                version=1,
                action="create",
                actor="explicit_tool",
                snapshot_title=title,
                snapshot_summary=summary,
                snapshot_body=body_markdown,
                reason="",
                now_ms=now_ms,
            )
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
            return page, True

    # ------------------------------------------------------------------
    # 4. 第三层向量与 BM25 语料读取
    # ------------------------------------------------------------------

    def fetch_pending_embeddings(self, *, limit: int) -> list[tuple[int, str]]:
        with db_connection(self.settings) as conn:
            rows = conn.execute(
                "SELECT id, content FROM memory_conversations "
                "WHERE embedding IS NULL AND kind IN ('user', 'reply') "
                "ORDER BY id ASC LIMIT %s",
                (max(int(limit), 0),),
            ).fetchall()
        return [(int(row["id"]), str(row["content"])) for row in rows]

    def save_embeddings(self, *, items: list[tuple[int, list[float]]]) -> int:
        prepared: list[tuple[str, int]] = []
        for message_id, vector in items:
            if len(vector) != constants.EMBEDDING_DIM:
                raise ValueError(
                    f"向量维度必须为 {constants.EMBEDDING_DIM}，实际为 {len(vector)}"
                )
            prepared.append((_vector_text(vector), int(message_id)))
        if not prepared:
            return 0
        saved = 0
        with db_transaction(self.settings) as conn:
            for vector_text, message_id in prepared:
                cursor = conn.execute(
                    "UPDATE memory_conversations SET embedding = %s::vector "
                    "WHERE id = %s AND embedding IS NULL",
                    (vector_text, message_id),
                )
                if cursor.rowcount and cursor.rowcount > 0:
                    saved += cursor.rowcount
        return saved

    def search_vector_conversations(
        self,
        *,
        query_vector: list[float],
        book_id_filter: str | None,
        restrict_to_book: bool,
        limit: int,
    ) -> list[tuple[DialogueMessage, float]]:
        query_text = _vector_text(query_vector)
        sql = (
            f"SELECT {_MESSAGE_COLUMNS}, "
            "(1 - (embedding <=> %s::vector))::float8 AS similarity "
            "FROM memory_conversations "
            "WHERE embedding IS NOT NULL AND kind IN ('user', 'reply')"
        )
        params: list[Any] = [query_text]
        if restrict_to_book:
            if book_id_filter is None:
                sql += " AND book_id IS NULL"
            else:
                sql += " AND book_id = %s"
                params.append(book_id_filter)
        sql += " ORDER BY embedding <=> %s::vector ASC, id ASC LIMIT %s"
        params.append(query_text)
        params.append(max(int(limit), 0))
        with db_transaction(self.settings) as conn:
            conn.execute("SET LOCAL hnsw.iterative_scan = strict_order")
            rows = conn.execute(sql, params).fetchall()
        return [
            (_row_to_message(row), float(row["similarity"])) for row in rows
        ]

    def fetch_bm25_corpus(self) -> list[tuple[int, str | None, str]]:
        with db_connection(self.settings) as conn:
            rows = conn.execute(
                "SELECT id, book_id, content FROM memory_conversations "
                "WHERE kind IN ('user', 'reply') ORDER BY id ASC"
            ).fetchall()
        return [
            (int(row["id"]), row["book_id"], str(row["content"])) for row in rows
        ]

    def get_conversations_by_ids(self, ids: list[int]) -> list[DialogueMessage]:
        if not ids:
            return []
        unique_ids = list(dict.fromkeys(int(value) for value in ids))
        with db_connection(self.settings) as conn:
            rows = conn.execute(
                f"{_SELECT_MESSAGE} WHERE id = ANY(%s::bigint[])",
                (unique_ids,),
            ).fetchall()
        by_id = {int(row["id"]): _row_to_message(row) for row in rows}
        return [by_id[message_id] for message_id in unique_ids if message_id in by_id]

    # ------------------------------------------------------------------
    # 5. HTTP 可观测只读方法
    # ------------------------------------------------------------------

    def list_wiki_pages(
        self, *, scope: str | None, status: str | None, limit: int, offset: int
    ) -> tuple[list[WikiPage], int]:
        clauses: list[str] = []
        params: list[Any] = []
        if scope is not None:
            clauses.append("scope = %s")
            params.append(scope)
        if status is not None:
            clauses.append("status = %s")
            params.append(status)
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        offset_value = max(int(offset), 0)
        limit_value = max(int(limit), 0)
        with db_connection(self.settings) as conn:
            total_row = conn.execute(
                "SELECT COUNT(*) AS total FROM memory_wiki_pages" + where_sql,
                tuple(params),
            ).fetchone()
            rows = conn.execute(
                _SELECT_PAGE
                + where_sql
                + _PAGE_ORDER
                + " LIMIT %s OFFSET %s",
                (*params, limit_value, offset_value),
            ).fetchall()
        total = int(total_row["total"]) if total_row is not None else 0
        return [_row_to_page(row) for row in rows], total

    def list_recent_revisions(
        self, *, page_id: str | None, limit: int
    ) -> list[WikiRevision]:
        limit_value = max(int(limit), 0)
        with db_connection(self.settings) as conn:
            if page_id is None:
                rows = conn.execute(
                    _SELECT_REVISION + _REVISION_ORDER + " LIMIT %s",
                    (limit_value,),
                ).fetchall()
            else:
                rows = conn.execute(
                    _SELECT_REVISION
                    + " WHERE page_id = %s"
                    + _REVISION_ORDER
                    + " LIMIT %s",
                    (page_id, limit_value),
                ).fetchall()
        return [_row_to_revision(row) for row in rows]

    def stats_snapshot(self) -> dict[str, int]:
        sql = (
            "SELECT "
            "(SELECT COUNT(*) FROM memory_conversations) AS total_conversations, "
            "(SELECT COUNT(*) FROM memory_conversations "
            " WHERE memory_processed = 0) AS unprocessed_messages, "
            "(SELECT COUNT(*) FROM memory_conversations "
            " WHERE embedding IS NULL AND kind IN ('user', 'reply')) "
            "AS unembedded_messages, "
            "(SELECT COUNT(*) FROM memory_wiki_pages "
            " WHERE status = 'active') AS active_wiki_pages, "
            "(SELECT COUNT(*) FROM memory_wiki_pages "
            " WHERE status = 'active' AND scope = 'user') AS user_wiki_pages, "
            "(SELECT COUNT(*) FROM memory_wiki_pages "
            " WHERE status = 'active' AND scope = 'book') AS book_wiki_pages, "
            "(SELECT COUNT(*) FROM memory_wiki_pages "
            " WHERE status = 'active' AND origin = 'explicit') AS explicit_wiki_pages"
        )
        with db_connection(self.settings) as conn:
            row = conn.execute(sql).fetchone()
        if row is None:
            return {
                "total_conversations": 0,
                "unprocessed_messages": 0,
                "unembedded_messages": 0,
                "active_wiki_pages": 0,
                "user_wiki_pages": 0,
                "book_wiki_pages": 0,
                "explicit_wiki_pages": 0,
            }
        return {
            "total_conversations": int(row["total_conversations"]),
            "unprocessed_messages": int(row["unprocessed_messages"]),
            "unembedded_messages": int(row["unembedded_messages"]),
            "active_wiki_pages": int(row["active_wiki_pages"]),
            "user_wiki_pages": int(row["user_wiki_pages"]),
            "book_wiki_pages": int(row["book_wiki_pages"]),
            "explicit_wiki_pages": int(row["explicit_wiki_pages"]),
        }


__all__ = ["PgMemoryRepo"]
