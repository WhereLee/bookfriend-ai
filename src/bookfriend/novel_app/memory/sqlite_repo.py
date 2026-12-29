"""SQLite 仓储实现（Schema v8：无 FTS5/向量，结构化翻阅回忆 + 独立记忆点/画像/书本提示词/任务）。

所有 SQL 值统一走 ``?`` 参数绑定；只读或单语句用 db_connection，多语句原子操作使用
db_transaction（BEGIN IMMEDIATE，块内异常自动回滚并向上抛出）；写事务以
BEGIN IMMEDIATE 串行化。回忆通过客观字段过滤与分页翻阅结构化记录，不做词面匹配或向量检索。
返回行一律映射为 repo.py 的 frozen dataclass，不向外透出裸 dict。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import replace
from typing import Any

from . import constants
from .config import MemorySettings
from .db import db_connection, db_transaction
from .repo import (
    BookPrompt,
    BookPromptRevision,
    DialogueMessage,
    DialogueMessageInput,
    ExtractJob,
    IngestCursorState,
    MemoryEvidence,
    MemoryOperationInput,
    MemoryPoint,
    MemoryPointEvidence,
    MemoryPointOperationInput,
    MemoryPointRevision,
    ProfileItem,
    ProfileUpdateInput,
    PromptFeedbackInput,
    MemoryPageNotFoundError,
    MemoryPointNotFoundError,
    MemoryRepoConflictError,
    MemoryRepoProtectedError,
    WikiPage,
    WikiRevision,
    _evidence_quote,
    _is_strict_int,
    _validate_admin_list_params,
    _validate_admin_merge_request,
    _validate_admin_scope_and_book,
    _validate_wiki_scope,
)

_MESSAGE_COLUMNS = (
    "id, session_id, seq, book_id, turn_index, role, kind, content, "
    "created_at_ms, memory_processed"
)
_PAGE_COLUMNS = (
    "id, scope, book_id, title, summary, body_markdown, origin, status, "
    "version, created_at_ms, updated_at_ms, importance, access_count, "
    "last_accessed_at_ms"
)
_REVISION_COLUMNS = (
    "page_id, version, action, actor, snapshot_title, snapshot_summary, "
    "snapshot_body, reason, created_at_ms"
)
_SELECT_MESSAGE = f"SELECT {_MESSAGE_COLUMNS} FROM memory_conversations"
_SELECT_PAGE = f"SELECT {_PAGE_COLUMNS} FROM memory_wiki_pages"
_SELECT_REVISION = f"SELECT {_REVISION_COLUMNS} FROM memory_wiki_revisions"
_POINT_COLUMNS = (
    "id, scope, book_id, content, importance, status, version, "
    "created_at_ms, updated_at_ms, access_count, last_accessed_at_ms"
)
_POINT_REVISION_COLUMNS = (
    "point_id, version, action, actor, snapshot_content, snapshot_importance, "
    "reason, created_at_ms"
)
_SELECT_POINT = f"SELECT {_POINT_COLUMNS} FROM memory_points"
_SELECT_POINT_REVISION = (
    f"SELECT {_POINT_REVISION_COLUMNS} FROM memory_point_revisions"
)

_PAGE_ORDER = " ORDER BY updated_at_ms DESC, id ASC"
_REVISION_ORDER = " ORDER BY created_at_ms DESC, version DESC, page_id ASC, id DESC"


def _placeholders(count: int) -> str:
    return ", ".join("?" for _ in range(count))


def _row_to_message(row: Any) -> DialogueMessage:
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


def _row_to_page(row: Any) -> WikiPage:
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
        importance=int(row["importance"]),
        access_count=int(row["access_count"]),
        last_accessed_at_ms=(
            None
            if row["last_accessed_at_ms"] is None
            else int(row["last_accessed_at_ms"])
        ),
    )


def _row_to_evidence(row: Any) -> MemoryEvidence:
    return MemoryEvidence(
        page_id=str(row["page_id"]),
        version=int(row["version"]),
        message_id=int(row["message_id"]),
        quote=str(row["quote"]),
        created_at_ms=int(row["created_at_ms"]),
    )


def _row_to_revision(row: Any) -> WikiRevision:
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


def _row_to_profile(row: Any) -> ProfileItem:
    return ProfileItem(
        id=int(row["id"]),
        category=str(row["category"]),
        content=str(row["content"]),
        importance=int(row["importance"]),
        origin=str(row["origin"]),
        status=str(row["status"]),
        version=int(row["version"]),
        access_count=int(row["access_count"]),
        last_accessed_at_ms=(
            None if row["last_accessed_at_ms"] is None else int(row["last_accessed_at_ms"])
        ),
        created_at_ms=int(row["created_at_ms"]),
        updated_at_ms=int(row["updated_at_ms"]),
    )


def _row_to_book_prompt(row: Any) -> BookPrompt:
    return BookPrompt(
        book_id=str(row["book_id"]),
        prompt=str(row["prompt"]),
        version=int(row["version"]),
        updated_at_ms=int(row["updated_at_ms"]),
        updated_by=str(row["updated_by"]),
        reason=str(row["reason"]),
    )


def _row_to_extract_job(row: Any) -> ExtractJob:
    return ExtractJob(
        id=int(row["id"]),
        dedupe_key=str(row["dedupe_key"]),
        book_id=None if row["book_id"] is None else str(row["book_id"]),
        session_id=None if row["session_id"] is None else str(row["session_id"]),
        trigger=str(row["trigger"]),
        compaction_seq=(
            None if row["compaction_seq"] is None else int(row["compaction_seq"])
        ),
        status=str(row["status"]),
        attempts=int(row["attempts"]),
        last_error=None if row["last_error"] is None else str(row["last_error"]),
        created_at_ms=int(row["created_at_ms"]),
        updated_at_ms=int(row["updated_at_ms"]),
        applied_operations=int(row["applied_operations"]),
        profile_updates_applied=int(row["profile_updates_applied"]),
        memory_points_applied=int(row["memory_points_applied"]),
        prompt_updated=bool(int(row["prompt_updated"])),
        prompt_decision_reason=str(row["prompt_decision_reason"]),
    )


def _row_to_point(row: Any) -> MemoryPoint:
    return MemoryPoint(
        id=str(row["id"]),
        scope=str(row["scope"]),
        book_id=None if row["book_id"] is None else str(row["book_id"]),
        content=str(row["content"]),
        importance=int(row["importance"]),
        status=str(row["status"]),
        version=int(row["version"]),
        created_at_ms=int(row["created_at_ms"]),
        updated_at_ms=int(row["updated_at_ms"]),
        access_count=int(row["access_count"]),
        last_accessed_at_ms=(
            None if row["last_accessed_at_ms"] is None else int(row["last_accessed_at_ms"])
        ),
    )


def _row_to_point_revision(row: Any) -> MemoryPointRevision:
    return MemoryPointRevision(
        point_id=str(row["point_id"]),
        version=int(row["version"]),
        action=str(row["action"]),
        actor=str(row["actor"]),
        snapshot_content=str(row["snapshot_content"]),
        snapshot_importance=int(row["snapshot_importance"]),
        reason=str(row["reason"]),
        created_at_ms=int(row["created_at_ms"]),
    )


def _row_to_point_evidence(row: Any) -> MemoryPointEvidence:
    return MemoryPointEvidence(
        point_id=str(row["point_id"]),
        version=int(row["version"]),
        message_id=int(row["message_id"]),
        quote=str(row["quote"]),
        created_at_ms=int(row["created_at_ms"]),
    )


class SqliteMemoryRepo:
    """MemoryRepo 的 SQLite 实现（Schema v6，无 FTS5）。"""

    def __init__(self, settings: MemorySettings) -> None:
        self.settings = settings

    # ------------------------------------------------------------------
    # 内部辅助
    # ------------------------------------------------------------------

    @staticmethod
    def _insert_revision(
        conn: Any,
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
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
    def _insert_evidence(
        conn: Any,
        *,
        page_id: str,
        version: int,
        message_ids: tuple[int, ...] | list[int],
        now_ms: int,
    ) -> None:
        """同一事务内校验证据消息存在并写入 quote 快照（去重保序，缺失消息抛冲突）。"""
        unique_ids = list(dict.fromkeys(int(value) for value in message_ids))
        if not unique_ids:
            return
        rows = conn.execute(
            "SELECT id, content FROM memory_conversations "
            f"WHERE id IN ({_placeholders(len(unique_ids))})",
            tuple(unique_ids),
        ).fetchall()
        content_by_id = {int(row["id"]): str(row["content"]) for row in rows}
        if len(content_by_id) != len(unique_ids):
            raise MemoryRepoConflictError("证据引用的对话消息不存在")
        for message_id in unique_ids:
            conn.execute(
                "INSERT INTO memory_wiki_evidence "
                "(page_id, version, message_id, quote, created_at_ms) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    page_id,
                    version,
                    int(message_id),
                    _evidence_quote(content_by_id[int(message_id)]),
                    now_ms,
                ),
            )

    @staticmethod
    def _copy_evidence(
        conn: Any,
        *,
        page_id: str,
        from_version: int,
        to_version: int,
    ) -> None:
        """把旧版本证据原样复制到新版本（message_id/quote/created_at_ms 不变，唯一键去重）。"""
        conn.execute(
            "INSERT OR IGNORE INTO memory_wiki_evidence "
            "(page_id, version, message_id, quote, created_at_ms) "
            "SELECT ?, ?, message_id, quote, created_at_ms "
            "FROM memory_wiki_evidence WHERE page_id = ? AND version = ?",
            (page_id, to_version, page_id, from_version),
        )

    @staticmethod
    def _explicit_update(
        conn: Any,
        current: WikiPage,
        *,
        title: str,
        summary: str,
        body_markdown: str,
        now_ms: int,
    ) -> tuple[WikiPage, bool]:
        new_version = current.version + 1
        conn.execute(
            "UPDATE memory_wiki_pages SET title = ?, summary = ?, "
            "body_markdown = ?, origin = 'explicit', version = ?, updated_at_ms = ? "
            "WHERE id = ?",
            (title, summary, body_markdown, new_version, now_ms, current.id),
        )
        SqliteMemoryRepo._insert_revision(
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

    def _insert_profile_evidence(
        self,
        conn: Any,
        *,
        item_id: int,
        version: int,
        message_ids: tuple[int, ...] | list[int],
        now_ms: int,
    ) -> None:
        for message_id in dict.fromkeys(message_ids):
            row = conn.execute(
                "SELECT content FROM memory_conversations WHERE id = ?",
                (int(message_id),),
            ).fetchone()
            if row is None:
                raise MemoryRepoConflictError("画像证据引用的对话消息不存在")
            conn.execute(
                "INSERT INTO memory_user_profile_evidence "
                "(item_id, version, message_id, quote, created_at_ms) "
                "VALUES (?, ?, ?, ?, ?)",
                (item_id, version, int(message_id), _evidence_quote(str(row["content"])), now_ms),
            )

    @staticmethod
    def _insert_point_revision(
        conn: Any,
        *,
        point_id: str,
        version: int,
        action: str,
        actor: str,
        snapshot_content: str,
        snapshot_importance: int,
        reason: str,
        now_ms: int,
    ) -> None:
        conn.execute(
            "INSERT INTO memory_point_revisions "
            "(point_id, version, action, actor, snapshot_content, snapshot_importance, "
            "reason, created_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                point_id,
                version,
                action,
                actor,
                snapshot_content,
                snapshot_importance,
                reason,
                now_ms,
            ),
        )

    @staticmethod
    def _insert_point_evidence(
        conn: Any,
        *,
        point_id: str,
        version: int,
        message_ids: tuple[int, ...] | list[int],
        now_ms: int,
    ) -> None:
        unique_ids = list(dict.fromkeys(int(value) for value in message_ids))
        if not unique_ids:
            return
        rows = conn.execute(
            "SELECT id, content FROM memory_conversations "
            f"WHERE id IN ({_placeholders(len(unique_ids))})",
            tuple(unique_ids),
        ).fetchall()
        content_by_id = {int(row["id"]): str(row["content"]) for row in rows}
        if len(content_by_id) != len(unique_ids):
            raise MemoryRepoConflictError("记忆点证据引用的对话消息不存在")
        for message_id in unique_ids:
            conn.execute(
                "INSERT INTO memory_point_evidence "
                "(point_id, version, message_id, quote, created_at_ms) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    point_id,
                    version,
                    int(message_id),
                    _evidence_quote(content_by_id[int(message_id)]),
                    now_ms,
                ),
            )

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
        state = self.get_ingest_cursor_state(session_id)
        return state.last_seq

    def get_ingest_cursor_state(self, session_id: str) -> IngestCursorState:
        with db_connection(self.settings) as conn:
            row = conn.execute(
                "SELECT last_seq, byte_offset, turn_counter, book_id "
                "FROM memory_ingest_cursors WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return IngestCursorState()
        return IngestCursorState(
            last_seq=int(row["last_seq"]),
            byte_offset=int(row["byte_offset"]),
            turn_counter=int(row["turn_counter"]),
            book_id=row["book_id"],
        )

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
    ) -> int:
        inserted = 0
        with db_transaction(self.settings) as conn:
            for row in rows:
                cursor = conn.execute(
                    "INSERT INTO memory_conversations "
                    "(session_id, seq, book_id, turn_index, role, kind, content, created_at_ms) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (session_id, seq) DO NOTHING",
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
                )
                if cursor.rowcount and cursor.rowcount > 0:
                    inserted += 1
            conn.execute(
                "INSERT INTO memory_ingest_cursors "
                "(session_id, last_seq, book_id, byte_offset, turn_counter, updated_at_ms) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (session_id) DO UPDATE SET "
                "last_seq = MAX(COALESCE(memory_ingest_cursors.last_seq, -1), "
                "excluded.last_seq), "
                "book_id = excluded.book_id, "
                "byte_offset = excluded.byte_offset, "
                "turn_counter = excluded.turn_counter, "
                "updated_at_ms = excluded.updated_at_ms",
                (
                    session_id,
                    next_last_seq,
                    book_id,
                    int(byte_offset),
                    int(turn_counter),
                    now_ms,
                ),
            )
        return inserted

    # ------------------------------------------------------------------
    # 2. B 组批读取与原子提交
    # ------------------------------------------------------------------

    def count_unprocessed_closed_turns(self) -> dict[str | None, int]:
        with db_connection(self.settings) as conn:
            rows = conn.execute(
                "SELECT book_id, COUNT(DISTINCT session_id || ':' || turn_index) AS cnt "
                "FROM memory_conversations "
                "WHERE memory_processed = 0 AND kind IN ('user', 'reply') "
                "AND session_id NOT IN (SELECT session_id FROM memory_deleted_sessions) "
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
                    "WHERE memory_processed = 0 AND book_id IS NULL "
                    "AND session_id NOT IN (SELECT session_id FROM memory_deleted_sessions)"
                    + order_sql
                ).fetchall()
            else:
                rows = conn.execute(
                    f"{_SELECT_MESSAGE} "
                    "WHERE memory_processed = 0 AND book_id = ? "
                    "AND session_id NOT IN (SELECT session_id FROM memory_deleted_sessions)"
                    + order_sql,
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

    def _apply_wiki_operations(
        self,
        conn: sqlite3.Connection,
        *,
        operations: list[MemoryOperationInput],
        expected_versions: dict[str, int],
        now_ms: int,
    ) -> list[WikiPage]:
        pages: list[WikiPage] = []
        for operation in operations:
            action = operation.action
            if action == "create":
                pages.append(self._create_auto_wiki_page(conn, operation, now_ms))
                continue
            if action not in ("update", "retire"):
                raise MemoryRepoConflictError("未知的记忆操作类型")
            pages.append(
                self._revise_auto_wiki_page(
                    conn,
                    operation,
                    action=action,
                    expected_versions=expected_versions,
                    now_ms=now_ms,
                )
            )
        return pages

    def _create_auto_wiki_page(
        self,
        conn: sqlite3.Connection,
        operation: MemoryOperationInput,
        now_ms: int,
    ) -> WikiPage:
        page_book_id = self._normalize_new_scope(operation.scope, operation.book_id)
        page_id = uuid.uuid4().hex
        title = operation.title or ""
        summary = operation.summary or ""
        body_markdown = operation.body_markdown or ""
        importance = (
            operation.importance
            if operation.importance is not None
            else constants.WIKI_IMPORTANCE_DEFAULT
        )
        conn.execute(
            "INSERT INTO memory_wiki_pages "
            "(id, scope, book_id, title, summary, body_markdown, origin, "
            "status, version, created_at_ms, updated_at_ms, importance, "
            "access_count, last_accessed_at_ms) "
            "VALUES (?, ?, ?, ?, ?, ?, 'auto', 'active', 1, ?, ?, ?, 0, NULL)",
            (
                page_id,
                operation.scope,
                page_book_id,
                title,
                summary,
                body_markdown,
                now_ms,
                now_ms,
                importance,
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
        self._insert_evidence(
            conn,
            page_id=page_id,
            version=1,
            message_ids=operation.evidence_message_ids,
            now_ms=now_ms,
        )
        return WikiPage(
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
            importance=importance,
            access_count=0,
            last_accessed_at_ms=None,
        )

    def _revise_auto_wiki_page(
        self,
        conn: sqlite3.Connection,
        operation: MemoryOperationInput,
        *,
        action: str,
        expected_versions: dict[str, int],
        now_ms: int,
    ) -> WikiPage:
        target_id = operation.target_page_id
        row = None
        if target_id:
            row = conn.execute(
                f"{_SELECT_PAGE} WHERE id = ?",
                (target_id,),
            ).fetchone()
        if row is None or row["status"] != "active":
            raise MemoryRepoConflictError("目标记忆页不存在或已废止")
        if row["origin"] == "explicit":
            raise MemoryRepoProtectedError("用户显式记忆页不允许自动修改或废止")
        current = _row_to_page(row)
        expected_version = expected_versions.get(current.id)
        if expected_version is None or current.version != expected_version:
            raise MemoryRepoConflictError("目标记忆页版本已变化")
        if operation.scope != current.scope or operation.book_id != current.book_id:
            raise MemoryRepoConflictError("目标记忆页作用域与请求不一致")
        new_version = current.version + 1
        if action == "update":
            updated = self._update_auto_wiki_page(
                conn, current, operation, new_version=new_version, now_ms=now_ms
            )
        else:
            updated = self._retire_auto_wiki_page(
                conn, current, operation, new_version=new_version, now_ms=now_ms
            )
        self._insert_evidence(
            conn,
            page_id=current.id,
            version=new_version,
            message_ids=operation.evidence_message_ids,
            now_ms=now_ms,
        )
        return updated

    def _update_auto_wiki_page(
        self,
        conn: sqlite3.Connection,
        current: WikiPage,
        operation: MemoryOperationInput,
        *,
        new_version: int,
        now_ms: int,
    ) -> WikiPage:
        title = operation.title or ""
        summary = operation.summary or ""
        body_markdown = operation.body_markdown or ""
        importance = (
            operation.importance
            if operation.importance is not None
            else current.importance
        )
        conn.execute(
            "UPDATE memory_wiki_pages SET title = ?, summary = ?, "
            "body_markdown = ?, importance = ?, version = ?, "
            "updated_at_ms = ? WHERE id = ?",
            (
                title,
                summary,
                body_markdown,
                importance,
                new_version,
                now_ms,
                current.id,
            ),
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
        return replace(
            current,
            title=title,
            summary=summary,
            body_markdown=body_markdown,
            importance=importance,
            version=new_version,
            updated_at_ms=now_ms,
        )

    def _retire_auto_wiki_page(
        self,
        conn: sqlite3.Connection,
        current: WikiPage,
        operation: MemoryOperationInput,
        *,
        new_version: int,
        now_ms: int,
    ) -> WikiPage:
        conn.execute(
            "UPDATE memory_wiki_pages SET status = 'retired', "
            "version = ?, updated_at_ms = ? WHERE id = ?",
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
        return replace(
            current,
            status="retired",
            version=new_version,
            updated_at_ms=now_ms,
        )

    def _apply_point_operations(
        self,
        conn: sqlite3.Connection,
        *,
        point_operations: list[MemoryPointOperationInput] | None,
        expected_point_versions: dict[str, int],
        now_ms: int,
    ) -> None:
        for point_op in point_operations or []:
            action = point_op.action
            point_book_id = self._point_scope_book_id(point_op)
            if action == "create":
                self._create_auto_point(
                    conn, point_op, point_book_id=point_book_id, now_ms=now_ms
                )
                continue
            if action not in ("update", "retire"):
                raise MemoryRepoConflictError("未知的记忆点操作类型")
            self._revise_auto_point(
                conn,
                point_op,
                action=action,
                expected_point_versions=expected_point_versions,
                now_ms=now_ms,
            )

    def _point_scope_book_id(self, point_op: MemoryPointOperationInput) -> str | None:
        scope = point_op.scope
        if scope == "user":
            if point_op.book_id is not None:
                raise MemoryRepoConflictError("user 作用域记忆点不能绑定 book_id")
            return None
        if scope == "book":
            if not isinstance(point_op.book_id, str) or not point_op.book_id:
                raise MemoryRepoConflictError("book 作用域记忆点必须提供 book_id")
            return point_op.book_id
        raise MemoryRepoConflictError("未知的记忆点作用域")

    def _create_auto_point(
        self,
        conn: sqlite3.Connection,
        point_op: MemoryPointOperationInput,
        *,
        point_book_id: str | None,
        now_ms: int,
    ) -> None:
        scope = point_op.scope
        if point_op.target_point_id is not None:
            raise MemoryRepoConflictError("create 的 target_point_id 必须为空")
        content = point_op.content or ""
        if not content.strip():
            raise MemoryRepoConflictError("记忆点内容不能为空")
        if len(content) > constants.MEMORY_POINT_CONTENT_MAX_CHARS:
            raise MemoryRepoConflictError("记忆点内容超过长度上限")
        point_id = uuid.uuid4().hex
        importance = (
            point_op.importance
            if point_op.importance is not None
            else constants.WIKI_IMPORTANCE_DEFAULT
        )
        conn.execute(
            "INSERT INTO memory_points "
            "(id, scope, book_id, content, importance, status, version, "
            "created_at_ms, updated_at_ms, access_count, last_accessed_at_ms) "
            "VALUES (?, ?, ?, ?, ?, 'active', 1, ?, ?, 0, NULL)",
            (
                point_id,
                scope,
                point_book_id,
                content,
                importance,
                now_ms,
                now_ms,
            ),
        )
        self._insert_point_revision(
            conn,
            point_id=point_id,
            version=1,
            action="create",
            actor="b_auto",
            snapshot_content=content,
            snapshot_importance=importance,
            reason="",
            now_ms=now_ms,
        )
        self._insert_point_evidence(
            conn,
            point_id=point_id,
            version=1,
            message_ids=point_op.evidence_message_ids,
            now_ms=now_ms,
        )

    def _revise_auto_point(
        self,
        conn: sqlite3.Connection,
        point_op: MemoryPointOperationInput,
        *,
        action: str,
        expected_point_versions: dict[str, int],
        now_ms: int,
    ) -> None:
        target_id = point_op.target_point_id
        row = None
        if target_id:
            row = conn.execute(
                f"{_SELECT_POINT} WHERE id = ?", (target_id,)
            ).fetchone()
        if row is None or row["status"] != "active":
            raise MemoryRepoConflictError("目标记忆点不存在或已失效")
        current_point = _row_to_point(row)
        expected_version = expected_point_versions.get(current_point.id)
        if expected_version is None or current_point.version != expected_version:
            raise MemoryRepoConflictError("目标记忆点版本已变化")
        if (
            point_op.scope != current_point.scope
            or point_op.book_id != current_point.book_id
        ):
            raise MemoryRepoConflictError("目标记忆点作用域与请求不一致")
        new_version = current_point.version + 1
        if action == "update":
            self._update_auto_point(
                conn,
                current_point,
                point_op,
                new_version=new_version,
                now_ms=now_ms,
            )
        else:
            self._retire_auto_point(
                conn,
                current_point,
                point_op,
                new_version=new_version,
                now_ms=now_ms,
            )
        self._insert_point_evidence(
            conn,
            point_id=current_point.id,
            version=new_version,
            message_ids=point_op.evidence_message_ids,
            now_ms=now_ms,
        )

    def _update_auto_point(
        self,
        conn: sqlite3.Connection,
        current_point: MemoryPoint,
        point_op: MemoryPointOperationInput,
        *,
        new_version: int,
        now_ms: int,
    ) -> None:
        content = point_op.content or ""
        if not content.strip():
            raise MemoryRepoConflictError("记忆点内容不能为空")
        if len(content) > constants.MEMORY_POINT_CONTENT_MAX_CHARS:
            raise MemoryRepoConflictError("记忆点内容超过长度上限")
        importance = (
            point_op.importance
            if point_op.importance is not None
            else current_point.importance
        )
        conn.execute(
            "UPDATE memory_points SET content = ?, importance = ?, "
            "version = ?, updated_at_ms = ? WHERE id = ?",
            (content, importance, new_version, now_ms, current_point.id),
        )
        self._insert_point_revision(
            conn,
            point_id=current_point.id,
            version=new_version,
            action="update",
            actor="b_auto",
            snapshot_content=content,
            snapshot_importance=importance,
            reason="",
            now_ms=now_ms,
        )

    def _retire_auto_point(
        self,
        conn: sqlite3.Connection,
        current_point: MemoryPoint,
        point_op: MemoryPointOperationInput,
        *,
        new_version: int,
        now_ms: int,
    ) -> None:
        reason = point_op.reason or ""
        if not reason.strip():
            raise MemoryRepoConflictError("retire 必须提供原因")
        conn.execute(
            "UPDATE memory_points SET status = 'retired', version = ?, "
            "updated_at_ms = ? WHERE id = ?",
            (new_version, now_ms, current_point.id),
        )
        self._insert_point_revision(
            conn,
            point_id=current_point.id,
            version=new_version,
            action="retire",
            actor="b_auto",
            snapshot_content=current_point.content,
            snapshot_importance=current_point.importance,
            reason=reason,
            now_ms=now_ms,
        )

    def _apply_profile_updates(
        self,
        conn: sqlite3.Connection,
        *,
        profile_updates: list[ProfileUpdateInput] | None,
        now_ms: int,
    ) -> None:
        for update in profile_updates or []:
            if update.action == "retire":
                self._retire_profile_item(conn, update, now_ms=now_ms)
                continue
            if update.action != "upsert":
                raise MemoryRepoConflictError("未知的画像更新动作")
            self._upsert_profile_item(conn, update, now_ms=now_ms)

    def _retire_profile_item(
        self,
        conn: sqlite3.Connection,
        update: ProfileUpdateInput,
        *,
        now_ms: int,
    ) -> None:
        if update.target_item_id is None:
            raise MemoryRepoConflictError("retire 必须指定目标画像条目")
        row = conn.execute(
            "SELECT * FROM memory_user_profile_items WHERE id = ?",
            (int(update.target_item_id),),
        ).fetchone()
        if row is None or row["status"] != "active":
            raise MemoryRepoConflictError("目标画像条目不存在或已失效")
        if row["origin"] == "explicit":
            raise MemoryRepoProtectedError("显式画像条目不允许自动修改")
        if (
            update.expected_version is not None
            and int(row["version"]) != update.expected_version
        ):
            raise MemoryRepoConflictError("目标画像条目版本已变化")
        next_version = int(row["version"]) + 1
        conn.execute(
            "UPDATE memory_user_profile_items SET status = 'retired', "
            "version = ?, updated_at_ms = ? WHERE id = ?",
            (next_version, now_ms, int(row["id"])),
        )
        conn.execute(
            "INSERT INTO memory_user_profile_revisions "
            "(item_id, version, action, actor, snapshot_category, snapshot_content, "
            "snapshot_importance, reason, created_at_ms) "
            "VALUES (?, ?, 'retire', 'b_auto', ?, ?, ?, ?, ?)",
            (
                int(row["id"]),
                next_version,
                str(row["category"]),
                str(row["content"]),
                int(row["importance"]),
                update.reason or "",
                now_ms,
            ),
        )
        self._insert_profile_evidence(
            conn,
            item_id=int(row["id"]),
            version=next_version,
            message_ids=update.evidence_message_ids,
            now_ms=now_ms,
        )

    def _upsert_profile_item(
        self,
        conn: sqlite3.Connection,
        update: ProfileUpdateInput,
        *,
        now_ms: int,
    ) -> None:
        category = update.category
        if category not in constants.PROFILE_CATEGORIES:
            raise MemoryRepoConflictError("画像条目的类别非法")
        content = update.content or ""
        if not content.strip():
            raise MemoryRepoConflictError("画像条目内容不能为空")
        importance = (
            update.importance
            if update.importance is not None
            else constants.WIKI_IMPORTANCE_DEFAULT
        )
        if update.target_item_id is None:
            count_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM memory_user_profile_items"
            ).fetchone()
            if int(count_row["cnt"]) >= constants.PROFILE_ITEMS_MAX:
                raise MemoryRepoConflictError("用户画像条目数量已达上限")
            cursor = conn.execute(
                "INSERT INTO memory_user_profile_items "
                "(category, content, importance, origin, status, version, "
                "access_count, last_accessed_at_ms, created_at_ms, updated_at_ms) "
                "VALUES (?, ?, ?, 'auto', 'active', 1, 0, NULL, ?, ?)",
                (category, content, importance, now_ms, now_ms),
            )
            target_id = int(cursor.lastrowid)
            action_version = 1
            conn.execute(
                "INSERT INTO memory_user_profile_revisions "
                "(item_id, version, action, actor, snapshot_category, snapshot_content, "
                "snapshot_importance, reason, created_at_ms) "
                "VALUES (?, 1, 'create', 'b_auto', ?, ?, ?, ?, ?)",
                (
                    target_id,
                    category,
                    content,
                    importance,
                    update.reason or "",
                    now_ms,
                ),
            )
        else:
            target_id, action_version = self._update_profile_item(
                conn, update, category, content, importance, now_ms=now_ms
            )
        self._insert_profile_evidence(
            conn,
            item_id=target_id,
            version=action_version,
            message_ids=update.evidence_message_ids,
            now_ms=now_ms,
        )

    def _update_profile_item(
        self,
        conn: sqlite3.Connection,
        update: ProfileUpdateInput,
        category: str,
        content: str,
        importance: int,
        *,
        now_ms: int,
    ) -> tuple[int, int]:
        row = conn.execute(
            "SELECT * FROM memory_user_profile_items WHERE id = ?",
            (int(update.target_item_id),),
        ).fetchone()
        if row is None or row["status"] != "active":
            raise MemoryRepoConflictError("目标画像条目不存在或已失效")
        if row["origin"] == "explicit":
            raise MemoryRepoProtectedError("显式画像条目不允许自动修改")
        if (
            update.expected_version is not None
            and int(row["version"]) != update.expected_version
        ):
            raise MemoryRepoConflictError("目标画像条目版本已变化")
        target_id = int(row["id"])
        action_version = int(row["version"]) + 1
        conn.execute(
            "UPDATE memory_user_profile_items SET category = ?, content = ?, "
            "importance = ?, version = ?, updated_at_ms = ? WHERE id = ?",
            (category, content, importance, action_version, now_ms, target_id),
        )
        conn.execute(
            "INSERT INTO memory_user_profile_revisions "
            "(item_id, version, action, actor, snapshot_category, snapshot_content, "
            "snapshot_importance, reason, created_at_ms) "
            "VALUES (?, ?, 'update', 'b_auto', ?, ?, ?, ?, ?)",
            (
                target_id,
                action_version,
                category,
                content,
                importance,
                update.reason or "",
                now_ms,
            ),
        )
        return target_id, action_version

    def _apply_prompt_feedback(
        self,
        conn: sqlite3.Connection,
        *,
        prompt_feedback: PromptFeedbackInput | None,
        now_ms: int,
    ) -> None:
        if prompt_feedback is not None and prompt_feedback.should_update:
            feedback_book = prompt_feedback.book_id
            if not isinstance(feedback_book, str) or not feedback_book.strip():
                raise MemoryRepoConflictError("书本提示词更新缺少 book_id")
            new_text = prompt_feedback.new_prompt or ""
            if not new_text.strip():
                raise MemoryRepoConflictError("书本提示词更新内容不能为空")
            if len(new_text) > constants.BOOK_PROMPT_MAX_CHARS:
                raise MemoryRepoConflictError("书本提示词超过长度上限")
            prompt_row = conn.execute(
                "SELECT * FROM memory_book_prompts WHERE book_id = ?",
                (feedback_book,),
            ).fetchone()
            current_version = int(prompt_row["version"]) if prompt_row else 0
            if (
                prompt_feedback.expected_version is None
                or current_version != prompt_feedback.expected_version
            ):
                raise MemoryRepoConflictError("书本提示词版本已变化")
            if prompt_row is not None and str(prompt_row["prompt"]).strip() == new_text.strip():
                raise MemoryRepoConflictError("书本提示词没有实质变化")
            next_version = current_version + 1
            conn.execute(
                "INSERT INTO memory_book_prompts "
                "(book_id, prompt, version, updated_at_ms, updated_by, reason) "
                "VALUES (?, ?, ?, ?, 'auto_feedback', ?) "
                "ON CONFLICT (book_id) DO UPDATE SET prompt = excluded.prompt, "
                "version = excluded.version, updated_at_ms = excluded.updated_at_ms, "
                "updated_by = excluded.updated_by, reason = excluded.reason",
                (feedback_book, new_text, next_version, now_ms, prompt_feedback.reason),
            )
            conn.execute(
                "INSERT INTO memory_book_prompt_revisions "
                "(book_id, version, prompt, reason, actor, created_at_ms, evidence_message_ids) "
                "VALUES (?, ?, ?, ?, 'b_auto', ?, ?)",
                (
                    feedback_book,
                    next_version,
                    new_text,
                    prompt_feedback.reason,
                    now_ms,
                    json.dumps(list(prompt_feedback.evidence_message_ids)),
                ),
            )
            for message_id in prompt_feedback.evidence_message_ids:
                exists = conn.execute(
                    "SELECT 1 FROM memory_conversations WHERE id = ?",
                    (int(message_id),),
                ).fetchone()
                if exists is None:
                    raise MemoryRepoConflictError("提示词证据引用的对话消息不存在")

    def _mark_messages_processed(
        self,
        conn: sqlite3.Connection,
        *,
        unique_ids: list[int],
    ) -> None:
        if unique_ids:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM memory_conversations "
                f"WHERE id IN ({_placeholders(len(unique_ids))})",
                tuple(unique_ids),
            ).fetchone()
            if row is None or int(row["cnt"]) != len(unique_ids):
                raise MemoryRepoConflictError("要标记的对话消息不存在")
            conn.execute(
                "UPDATE memory_conversations SET memory_processed = 1 "
                f"WHERE id IN ({_placeholders(len(unique_ids))}) "
                "AND memory_processed = 0",
                tuple(unique_ids),
            )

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
    ) -> list[WikiPage]:
        del prompt_version
        expected = dict(expected_versions)
        expected_points = dict(expected_point_versions or {})
        unique_ids = list(dict.fromkeys(int(v) for v in message_ids_to_mark))
        with db_transaction(self.settings) as conn:
            result_pages = self._apply_wiki_operations(
                conn,
                operations=operations,
                expected_versions=expected,
                now_ms=now_ms,
            )
            self._apply_point_operations(
                conn,
                point_operations=point_operations,
                expected_point_versions=expected_points,
                now_ms=now_ms,
            )
            self._apply_profile_updates(
                conn,
                profile_updates=profile_updates,
                now_ms=now_ms,
            )
            self._apply_prompt_feedback(
                conn,
                prompt_feedback=prompt_feedback,
                now_ms=now_ms,
            )
            self._mark_messages_processed(conn, unique_ids=unique_ids)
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
                    "AND book_id = ?" + _PAGE_ORDER,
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
                "AND book_id IS NULL" + _PAGE_ORDER + " LIMIT ?",
                (user_limit,),
            ).fetchall()
            book_rows: list[Any] = []
            if current_book_id is not None and book_limit > 0:
                book_rows = conn.execute(
                    f"{_SELECT_PAGE} WHERE status = 'active' AND scope = 'book' "
                    "AND book_id = ?" + _PAGE_ORDER + " LIMIT ?",
                    (current_book_id, book_limit),
                ).fetchall()
        return (
            [_row_to_page(row) for row in user_rows],
            [_row_to_page(row) for row in book_rows],
        )

    def get_page(self, page_id: str, *, current_book_id: str | None) -> WikiPage:
        with db_connection(self.settings) as conn:
            row = conn.execute(
                f"{_SELECT_PAGE} WHERE id = ?",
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
                    f"{_SELECT_PAGE} WHERE id = ?",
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
                    "AND book_id IS NULL AND title = ?"
                    + _PAGE_ORDER
                    + " LIMIT 1",
                    (title,),
                ).fetchone()
            else:
                row = conn.execute(
                    f"{_SELECT_PAGE} WHERE status = 'active' AND scope = 'book' "
                    "AND book_id = ? AND title = ?"
                    + _PAGE_ORDER
                    + " LIMIT 1",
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
                "VALUES (?, ?, ?, ?, ?, ?, 'explicit', 'active', 1, ?, ?)",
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
    # 4. 结构化翻阅（无 FTS5/向量）
    # ------------------------------------------------------------------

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
    ) -> tuple[list[DialogueMessage], int]:
        clauses: list[str] = [
            "session_id NOT IN (SELECT session_id FROM memory_deleted_sessions)"
        ]
        params: list[Any] = []
        if restrict_to_book:
            if book_id_filter is None:
                clauses.append("book_id IS NULL")
            else:
                clauses.append("book_id = ?")
                params.append(book_id_filter)
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if role is not None:
            clauses.append("role = ?")
            params.append(role)
        if kind is not None:
            clauses.append("kind = ?")
            params.append(kind)
        if after_ms is not None:
            clauses.append("created_at_ms >= ?")
            params.append(int(after_ms))
        if before_ms is not None:
            clauses.append("created_at_ms <= ?")
            params.append(int(before_ms))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with db_connection(self.settings) as conn:
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) AS c FROM memory_conversations{where}",
                    tuple(params),
                ).fetchone()["c"]
            )
            rows = conn.execute(
                f"{_SELECT_MESSAGE}{where} ORDER BY created_at_ms ASC, id ASC LIMIT ? OFFSET ?",
                (*params, int(limit), int(offset)),
            ).fetchall()
        return [_row_to_message(row) for row in rows], total

    def get_conversations_by_ids(self, ids: list[int]) -> list[DialogueMessage]:
        if not ids:
            return []
        unique_ids = list(dict.fromkeys(int(value) for value in ids))
        with db_connection(self.settings) as conn:
            rows = conn.execute(
                f"{_SELECT_MESSAGE} WHERE id IN ({_placeholders(len(unique_ids))})",
                tuple(unique_ids),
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
            clauses.append("scope = ?")
            params.append(scope)
        if status is not None:
            clauses.append("status = ?")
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
                + " LIMIT ? OFFSET ?",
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
                    _SELECT_REVISION + _REVISION_ORDER + " LIMIT ?",
                    (limit_value,),
                ).fetchall()
            else:
                rows = conn.execute(
                    _SELECT_REVISION
                    + " WHERE page_id = ?"
                    + _REVISION_ORDER
                    + " LIMIT ?",
                    (page_id, limit_value),
                ).fetchall()
        return [_row_to_revision(row) for row in rows]

    def stats_snapshot(self) -> dict[str, int]:
        sql = (
            "SELECT "
            "(SELECT COUNT(*) FROM memory_conversations) AS total_conversations, "
            "(SELECT COUNT(*) FROM memory_conversations "
            " WHERE memory_processed = 0) AS unprocessed_messages, "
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
                "active_wiki_pages": 0,
                "user_wiki_pages": 0,
                "book_wiki_pages": 0,
                "explicit_wiki_pages": 0,
            }
        return {
            "total_conversations": int(row["total_conversations"]),
            "unprocessed_messages": int(row["unprocessed_messages"]),
            "active_wiki_pages": int(row["active_wiki_pages"]),
            "user_wiki_pages": int(row["user_wiki_pages"]),
            "book_wiki_pages": int(row["book_wiki_pages"]),
            "explicit_wiki_pages": int(row["explicit_wiki_pages"]),
        }

    # ------------------------------------------------------------------
    # 6. V3：wiki 结构化翻阅、生命周期与证据
    # ------------------------------------------------------------------

    @staticmethod
    def _wiki_scope_clause(
        scope: str, current_book_id: str | None, prefix: str = ""
    ) -> tuple[str, list[Any]]:
        col = f"{prefix}scope" if prefix else "scope"
        book_col = f"{prefix}book_id" if prefix else "book_id"
        if scope == "user" or current_book_id is None:
            return f"{col} = 'user'", []
        return f"({col} = 'user' OR ({col} = 'book' AND {book_col} = ?))", [
            current_book_id
        ]

    def browse_wiki_pages(
        self,
        *,
        current_book_id: str | None,
        scope: str,
        status: str,
        offset: int,
        limit: int,
    ) -> tuple[list[WikiPage], int]:
        _validate_wiki_scope(scope)
        if status not in ("active", "dormant"):
            raise ValueError("invalid wiki status")
        clauses = ["status = ?"]
        params: list[Any] = [status]
        if scope == "user":
            clauses.append("scope = 'user'")
        else:
            if current_book_id is None:
                clauses.append("scope = 'user'")
            else:
                clauses.append("(scope = 'user' OR (scope = 'book' AND book_id = ?))")
                params.append(current_book_id)
        where = " WHERE " + " AND ".join(clauses)
        with db_connection(self.settings) as conn:
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) AS c FROM memory_wiki_pages{where}",
                    tuple(params),
                ).fetchone()["c"]
            )
            rows = conn.execute(
                f"{_SELECT_PAGE}{where} ORDER BY updated_at_ms DESC, id ASC LIMIT ? OFFSET ?",
                (*params, int(limit), int(offset)),
            ).fetchall()
        return [_row_to_page(row) for row in rows], total

    def list_wiki_pages_for_scope(
        self,
        *,
        current_book_id: str | None,
        scope: str = "context",
        include_dormant: bool = False,
    ) -> list[WikiPage]:
        _validate_wiki_scope(scope)
        scope_sql, scope_params = self._wiki_scope_clause(
            scope, current_book_id, prefix=""
        )
        status_sql = (
            "status IN ('active', 'dormant')"
            if include_dormant
            else "status = 'active'"
        )
        sql = f"{_SELECT_PAGE} WHERE {status_sql} AND {scope_sql}{_PAGE_ORDER}"
        with db_connection(self.settings) as conn:
            rows = conn.execute(sql, tuple(scope_params)).fetchall()
        return [_row_to_page(row) for row in rows]

    def list_review_candidates(self, *, limit: int) -> list[WikiPage]:
        with db_connection(self.settings) as conn:
            rows = conn.execute(
                f"{_SELECT_PAGE} WHERE status = 'active' AND origin = 'auto' "
                "ORDER BY COALESCE(last_accessed_at_ms, updated_at_ms) ASC, id ASC "
                "LIMIT ?",
                (max(int(limit), 0),),
            ).fetchall()
        return [_row_to_page(row) for row in rows]

    def touch_page_access(self, *, page_id: str, now_ms: int) -> bool:
        with db_transaction(self.settings) as conn:
            cursor = conn.execute(
                "UPDATE memory_wiki_pages SET access_count = access_count + 1, "
                "last_accessed_at_ms = ? WHERE id = ? AND status = 'active'",
                (now_ms, page_id),
            )
            return bool(cursor.rowcount and cursor.rowcount > 0)

    def mark_page_dormant(
        self,
        *,
        page_id: str,
        expected_version: int,
        now_ms: int,
        reason: str,
    ) -> WikiPage:
        with db_transaction(self.settings) as conn:
            row = conn.execute(
                f"{_SELECT_PAGE} WHERE id = ?",
                (page_id,),
            ).fetchone()
            if row is None:
                raise MemoryRepoConflictError("目标记忆页不存在或已失效")
            if row["origin"] == "explicit":
                raise MemoryRepoProtectedError("用户显式记忆页不允许自动休眠")
            current = _row_to_page(row)
            if current.status != "active" or current.version != expected_version:
                raise MemoryRepoConflictError("目标记忆页状态或版本已变化")
            new_version = current.version + 1
            conn.execute(
                "UPDATE memory_wiki_pages SET status = 'dormant', version = ?, "
                "updated_at_ms = ? WHERE id = ?",
                (new_version, now_ms, page_id),
            )
            self._insert_revision(
                conn,
                page_id=page_id,
                version=new_version,
                action="dormant",
                actor="system_review",
                snapshot_title=current.title,
                snapshot_summary=current.summary,
                snapshot_body=current.body_markdown,
                reason=reason,
                now_ms=now_ms,
            )
            return replace(
                current,
                status="dormant",
                version=new_version,
                updated_at_ms=now_ms,
            )

    def revive_page(self, *, page_id: str, now_ms: int) -> WikiPage:
        with db_transaction(self.settings) as conn:
            row = conn.execute(
                f"{_SELECT_PAGE} WHERE id = ?",
                (page_id,),
            ).fetchone()
            if row is None:
                raise MemoryPageNotFoundError()
            current = _row_to_page(row)
            if current.status == "active":
                return current
            if current.status == "retired":
                raise MemoryRepoConflictError("目标记忆页已废止，不可唤醒")
            if current.origin == "explicit":
                raise MemoryRepoConflictError("用户显式记忆页不允许自动唤醒")
            new_version = current.version + 1
            conn.execute(
                "UPDATE memory_wiki_pages SET status = 'active', version = ?, "
                "updated_at_ms = ?, access_count = access_count + 1, "
                "last_accessed_at_ms = ? WHERE id = ?",
                (new_version, now_ms, now_ms, page_id),
            )
            self._insert_revision(
                conn,
                page_id=page_id,
                version=new_version,
                action="revive",
                actor="system_review",
                snapshot_title=current.title,
                snapshot_summary=current.summary,
                snapshot_body=current.body_markdown,
                reason="检索命中自动唤醒",
                now_ms=now_ms,
            )
            return replace(
                current,
                status="active",
                version=new_version,
                updated_at_ms=now_ms,
                access_count=current.access_count + 1,
                last_accessed_at_ms=now_ms,
            )

    def list_page_evidence(
        self, *, page_id: str, version: int | None = None
    ) -> list[MemoryEvidence]:
        base_sql = (
            "SELECT page_id, version, message_id, quote, created_at_ms "
            "FROM memory_wiki_evidence WHERE page_id = ?"
        )
        params: list[Any] = [page_id]
        if version is not None:
            base_sql += " AND version = ?"
            params.append(int(version))
        base_sql += " ORDER BY version DESC, message_id ASC"
        with db_connection(self.settings) as conn:
            rows = conn.execute(base_sql, tuple(params)).fetchall()
        return [_row_to_evidence(row) for row in rows]

    # ------------------------------------------------------------------
    # 6b. 记忆点读取、访问强化与复习（Schema v8）
    # ------------------------------------------------------------------

    def list_active_points(self, *, scope: str, book_id: str | None) -> list[MemoryPoint]:
        if scope == "user":
            if book_id is not None:
                return []
            sql = (
                f"{_SELECT_POINT} WHERE status = 'active' AND scope = 'user' "
                "AND book_id IS NULL ORDER BY importance DESC, updated_at_ms DESC, id ASC"
            )
            params: tuple[Any, ...] = ()
        elif scope == "book":
            if not isinstance(book_id, str) or not book_id:
                return []
            sql = (
                f"{_SELECT_POINT} WHERE status = 'active' AND scope = 'book' "
                "AND book_id = ? ORDER BY importance DESC, updated_at_ms DESC, id ASC"
            )
            params = (book_id,)
        else:
            return []
        with db_connection(self.settings) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_row_to_point(row) for row in rows]

    def get_point(self, point_id: str, *, current_book_id: str | None) -> MemoryPoint:
        with db_connection(self.settings) as conn:
            row = conn.execute(
                f"{_SELECT_POINT} WHERE id = ?", (point_id,)
            ).fetchone()
        if row is None:
            raise MemoryPointNotFoundError()
        point = _row_to_point(row)
        if point.status != "active":
            raise MemoryPointNotFoundError()
        if point.scope == "book" and point.book_id != current_book_id:
            raise MemoryPointNotFoundError()
        return point

    def browse_memory_points(
        self,
        *,
        current_book_id: str | None,
        scope: str,
        status: str,
        offset: int,
        limit: int,
    ) -> tuple[list[MemoryPoint], int]:
        _validate_wiki_scope(scope)
        if status not in ("active", "dormant"):
            raise ValueError("invalid point status")
        if scope == "user":
            scope_sql = "scope = 'user' AND book_id IS NULL"
            params: list[Any] = []
        elif current_book_id is None:
            scope_sql = "scope = 'user' AND book_id IS NULL"
            params = []
        else:
            scope_sql = (
                "((scope = 'user' AND book_id IS NULL) "
                "OR (scope = 'book' AND book_id = ?))"
            )
            params = [current_book_id]
        where = f"status = ? AND {scope_sql}"
        count_params = [status, *params]
        page_params = [status, *params, max(int(limit), 0), max(int(offset), 0)]
        with db_connection(self.settings) as conn:
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) AS cnt FROM memory_points WHERE {where}",
                    tuple(count_params),
                ).fetchone()["cnt"]
            )
            rows = conn.execute(
                f"{_SELECT_POINT} WHERE {where} "
                "ORDER BY updated_at_ms DESC, id ASC LIMIT ? OFFSET ?",
                tuple(page_params),
            ).fetchall()
        return [_row_to_point(row) for row in rows], total

    def list_point_evidence(
        self, *, point_id: str, version: int | None = None
    ) -> list[MemoryPointEvidence]:
        base_sql = (
            "SELECT point_id, version, message_id, quote, created_at_ms "
            "FROM memory_point_evidence WHERE point_id = ?"
        )
        params: list[Any] = [point_id]
        if version is not None:
            base_sql += " AND version = ?"
            params.append(int(version))
        base_sql += " ORDER BY version DESC, message_id ASC"
        with db_connection(self.settings) as conn:
            rows = conn.execute(base_sql, tuple(params)).fetchall()
        return [_row_to_point_evidence(row) for row in rows]

    def list_recent_point_revisions(
        self, *, point_id: str, limit: int
    ) -> list[MemoryPointRevision]:
        with db_connection(self.settings) as conn:
            rows = conn.execute(
                f"{_SELECT_POINT_REVISION} WHERE point_id = ? "
                "ORDER BY version DESC, id DESC LIMIT ?",
                (point_id, max(int(limit), 0)),
            ).fetchall()
        return [_row_to_point_revision(row) for row in rows]

    def list_point_review_candidates(self, *, limit: int) -> list[MemoryPoint]:
        with db_connection(self.settings) as conn:
            rows = conn.execute(
                f"{_SELECT_POINT} WHERE status = 'active' "
                "ORDER BY COALESCE(last_accessed_at_ms, updated_at_ms) ASC, id ASC "
                "LIMIT ?",
                (max(int(limit), 0),),
            ).fetchall()
        return [_row_to_point(row) for row in rows]

    def touch_point_access(self, *, point_id: str, now_ms: int) -> bool:
        with db_transaction(self.settings) as conn:
            cursor = conn.execute(
                "UPDATE memory_points SET access_count = access_count + 1, "
                "last_accessed_at_ms = ? WHERE id = ? AND status = 'active'",
                (now_ms, point_id),
            )
            return bool(cursor.rowcount and cursor.rowcount > 0)

    def mark_point_dormant(
        self,
        *,
        point_id: str,
        expected_version: int,
        now_ms: int,
        reason: str,
    ) -> MemoryPoint:
        with db_transaction(self.settings) as conn:
            row = conn.execute(
                f"{_SELECT_POINT} WHERE id = ?", (point_id,)
            ).fetchone()
            if row is None:
                raise MemoryRepoConflictError("目标记忆点不存在或已失效")
            current = _row_to_point(row)
            if current.status != "active" or current.version != expected_version:
                raise MemoryRepoConflictError("目标记忆点状态或版本已变化")
            new_version = current.version + 1
            conn.execute(
                "UPDATE memory_points SET status = 'dormant', version = ?, "
                "updated_at_ms = ? WHERE id = ?",
                (new_version, now_ms, point_id),
            )
            self._insert_point_revision(
                conn,
                point_id=current.id,
                version=new_version,
                action="dormant",
                actor="system_review",
                snapshot_content=current.content,
                snapshot_importance=current.importance,
                reason=reason,
                now_ms=now_ms,
            )
            return replace(
                current,
                status="dormant",
                version=new_version,
                updated_at_ms=now_ms,
            )

    def revive_point(self, *, point_id: str, now_ms: int) -> MemoryPoint:
        with db_transaction(self.settings) as conn:
            row = conn.execute(
                f"{_SELECT_POINT} WHERE id = ?", (point_id,)
            ).fetchone()
            if row is None:
                raise MemoryPointNotFoundError()
            current = _row_to_point(row)
            if current.status == "active":
                return current
            if current.status == "retired":
                raise MemoryRepoConflictError("目标记忆点已废止，不可唤醒")
            new_version = current.version + 1
            conn.execute(
                "UPDATE memory_points SET status = 'active', version = ?, "
                "updated_at_ms = ?, access_count = access_count + 1, "
                "last_accessed_at_ms = ? WHERE id = ?",
                (new_version, now_ms, now_ms, point_id),
            )
            self._insert_point_revision(
                conn,
                point_id=current.id,
                version=new_version,
                action="revive",
                actor="system_review",
                snapshot_content=current.content,
                snapshot_importance=current.importance,
                reason="检索命中自动唤醒",
                now_ms=now_ms,
            )
            return replace(
                current,
                status="active",
                version=new_version,
                updated_at_ms=now_ms,
                access_count=current.access_count + 1,
                last_accessed_at_ms=now_ms,
            )

    # ------------------------------------------------------------------
    # 7. 记忆管理员操作（memory-admin-architecture §5.2）
    # ------------------------------------------------------------------

    def _copy_point_evidence(
        self,
        conn: Any,
        *,
        point_id: str,
        from_version: int,
        to_version: int,
    ) -> None:
        conn.execute(
            "INSERT OR IGNORE INTO memory_point_evidence "
            "(point_id, version, message_id, quote, created_at_ms) "
            "SELECT ?, ?, message_id, quote, created_at_ms "
            "FROM memory_point_evidence WHERE point_id = ? AND version = ?",
            (point_id, to_version, point_id, from_version),
        )

    def admin_get_point(self, *, point_id: str) -> MemoryPoint:
        with db_connection(self.settings) as conn:
            row = conn.execute(
                f"{_SELECT_POINT} WHERE id = ?", (point_id,)
            ).fetchone()
        if row is None:
            raise MemoryPointNotFoundError()
        return _row_to_point(row)

    def admin_list_points(
        self,
        *,
        bound_book_id: str | None,
        scope: str,
        status: str | None,
        limit: int,
        offset: int,
    ) -> tuple[list[MemoryPoint], int]:
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if scope == "user":
            clauses.append("scope = 'user'")
        elif scope == "book":
            clauses.append("scope = 'book' AND book_id = ?")
            params.append(bound_book_id)
        else:
            if bound_book_id is None:
                clauses.append("scope = 'user'")
            else:
                clauses.append(
                    "(scope = 'user' OR (scope = 'book' AND book_id = ?))"
                )
                params.append(bound_book_id)
        where = " AND ".join(clauses) if clauses else "1 = 1"
        with db_connection(self.settings) as conn:
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) AS cnt FROM memory_points WHERE {where}",
                    tuple(params),
                ).fetchone()["cnt"]
            )
            rows = conn.execute(
                f"{_SELECT_POINT} WHERE {where} "
                "ORDER BY updated_at_ms DESC, id ASC LIMIT ? OFFSET ?",
                tuple([*params, max(int(limit), 0), max(int(offset), 0)]),
            ).fetchall()
        return [_row_to_point(row) for row in rows], total

    def admin_update_point(
        self,
        *,
        point_id: str,
        expected_version: int,
        content: str,
        importance: int,
        reason: str,
        now_ms: int,
    ) -> MemoryPoint:
        with db_transaction(self.settings) as conn:
            row = conn.execute(
                f"{_SELECT_POINT} WHERE id = ?", (point_id,)
            ).fetchone()
            if row is None:
                raise MemoryPointNotFoundError()
            current = _row_to_point(row)
            if (
                current.status != "active"
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆点状态或版本已变化")
            new_version = current.version + 1
            conn.execute(
                "UPDATE memory_points SET content = ?, importance = ?, "
                "version = ?, updated_at_ms = ? WHERE id = ?",
                (content, importance, new_version, now_ms, point_id),
            )
            self._insert_point_revision(
                conn,
                point_id=point_id,
                version=new_version,
                action="update",
                actor="memory_admin",
                snapshot_content=content,
                snapshot_importance=importance,
                reason=reason,
                now_ms=now_ms,
            )
            self._copy_point_evidence(
                conn,
                point_id=point_id,
                from_version=current.version,
                to_version=new_version,
            )
            return replace(
                current,
                content=content,
                importance=importance,
                version=new_version,
                updated_at_ms=now_ms,
            )

    def admin_retire_point(
        self, *, point_id: str, expected_version: int, reason: str, now_ms: int
    ) -> MemoryPoint:
        with db_transaction(self.settings) as conn:
            row = conn.execute(
                f"{_SELECT_POINT} WHERE id = ?", (point_id,)
            ).fetchone()
            if row is None:
                raise MemoryPointNotFoundError()
            current = _row_to_point(row)
            if (
                current.status not in ("active", "dormant")
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆点状态或版本已变化")
            new_version = current.version + 1
            conn.execute(
                "UPDATE memory_points SET status = 'retired', version = ?, "
                "updated_at_ms = ? WHERE id = ?",
                (new_version, now_ms, point_id),
            )
            self._insert_point_revision(
                conn,
                point_id=point_id,
                version=new_version,
                action="retire",
                actor="memory_admin",
                snapshot_content=current.content,
                snapshot_importance=current.importance,
                reason=reason,
                now_ms=now_ms,
            )
            self._copy_point_evidence(
                conn,
                point_id=point_id,
                from_version=current.version,
                to_version=new_version,
            )
            return replace(
                current,
                status="retired",
                version=new_version,
                updated_at_ms=now_ms,
            )

    def admin_restore_point(
        self, *, point_id: str, expected_version: int, reason: str, now_ms: int
    ) -> MemoryPoint:
        with db_transaction(self.settings) as conn:
            row = conn.execute(
                f"{_SELECT_POINT} WHERE id = ?", (point_id,)
            ).fetchone()
            if row is None:
                raise MemoryPointNotFoundError()
            current = _row_to_point(row)
            if (
                current.status not in ("dormant", "retired")
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆点状态或版本已变化")
            new_version = current.version + 1
            conn.execute(
                "UPDATE memory_points SET status = 'active', version = ?, "
                "updated_at_ms = ? WHERE id = ?",
                (new_version, now_ms, point_id),
            )
            self._insert_point_revision(
                conn,
                point_id=point_id,
                version=new_version,
                action="revive",
                actor="memory_admin",
                snapshot_content=current.content,
                snapshot_importance=current.importance,
                reason=reason,
                now_ms=now_ms,
            )
            self._copy_point_evidence(
                conn,
                point_id=point_id,
                from_version=current.version,
                to_version=new_version,
            )
            return replace(
                current,
                status="active",
                version=new_version,
                updated_at_ms=now_ms,
            )

    def admin_revert_point(
        self,
        *,
        point_id: str,
        expected_version: int,
        target_version: int,
        reason: str,
        now_ms: int,
    ) -> MemoryPoint:
        with db_transaction(self.settings) as conn:
            row = conn.execute(
                f"{_SELECT_POINT} WHERE id = ?", (point_id,)
            ).fetchone()
            if row is None:
                raise MemoryPointNotFoundError()
            current = _row_to_point(row)
            if (
                current.status != "active"
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆点状态或版本已变化")
            if (
                not _is_strict_int(target_version)
                or target_version <= 0
                or target_version >= expected_version
            ):
                raise MemoryRepoConflictError("回退目标版本不合法")
            target_row = conn.execute(
                f"{_SELECT_POINT_REVISION} WHERE point_id = ? AND version = ?",
                (point_id, target_version),
            ).fetchone()
            if target_row is None:
                raise MemoryRepoConflictError("回退目标版本不存在")
            target = _row_to_point_revision(target_row)
            new_version = current.version + 1
            conn.execute(
                "UPDATE memory_points SET content = ?, importance = ?, "
                "version = ?, updated_at_ms = ? WHERE id = ?",
                (
                    target.snapshot_content,
                    target.snapshot_importance,
                    new_version,
                    now_ms,
                    point_id,
                ),
            )
            self._insert_point_revision(
                conn,
                point_id=point_id,
                version=new_version,
                action="update",
                actor="memory_admin",
                snapshot_content=target.snapshot_content,
                snapshot_importance=target.snapshot_importance,
                reason=f"回退至 v{target_version}：{reason}",
                now_ms=now_ms,
            )
            self._copy_point_evidence(
                conn,
                point_id=point_id,
                from_version=target_version,
                to_version=new_version,
            )
            return replace(
                current,
                content=target.snapshot_content,
                importance=target.snapshot_importance,
                version=new_version,
                updated_at_ms=now_ms,
            )

    def admin_get_page(self, *, page_id: str) -> WikiPage:
        with db_connection(self.settings) as conn:
            row = conn.execute(
                f"{_SELECT_PAGE} WHERE id = ?",
                (page_id,),
            ).fetchone()
        if row is None:
            raise MemoryPageNotFoundError()
        return _row_to_page(row)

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
        clauses: list[str] = []
        params: list[Any] = []
        if scope == "user":
            clauses.append("scope = 'user'")
        elif scope == "book":
            clauses.append("scope = 'book' AND book_id = ?")
            params.append(bound_book_id)
        elif bound_book_id is None:
            clauses.append("scope = 'user'")
        else:
            clauses.append("(scope = 'user' OR (scope = 'book' AND book_id = ?))")
            params.append(bound_book_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if query is not None:
            clauses.append(
                "instr(lower(title || ' ' || summary || ' ' || body_markdown), "
                "lower(?)) > 0"
            )
            params.append(query)
        where_sql = " WHERE " + " AND ".join(clauses)
        with db_connection(self.settings) as conn:
            total_row = conn.execute(
                "SELECT COUNT(*) AS total FROM memory_wiki_pages" + where_sql,
                tuple(params),
            ).fetchone()
            rows = conn.execute(
                _SELECT_PAGE + where_sql + _PAGE_ORDER + " LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        total = int(total_row["total"]) if total_row is not None else 0
        return [_row_to_page(row) for row in rows], total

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
        with db_transaction(self.settings) as conn:
            row = conn.execute(
                f"{_SELECT_PAGE} WHERE id = ?",
                (page_id,),
            ).fetchone()
            if row is None:
                raise MemoryPageNotFoundError()
            current = _row_to_page(row)
            if (
                current.status != "active"
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆页状态或版本已变化")
            new_version = current.version + 1
            conn.execute(
                "UPDATE memory_wiki_pages SET title = ?, summary = ?, "
                "body_markdown = ?, importance = ?, scope = ?, book_id = ?, "
                "version = ?, updated_at_ms = ? WHERE id = ?",
                (
                    title,
                    summary,
                    body_markdown,
                    importance,
                    scope,
                    normalized_book_id,
                    new_version,
                    now_ms,
                    page_id,
                ),
            )
            self._insert_revision(
                conn,
                page_id=page_id,
                version=new_version,
                action="update",
                actor="memory_admin",
                snapshot_title=title,
                snapshot_summary=summary,
                snapshot_body=body_markdown,
                reason=reason,
                now_ms=now_ms,
            )
            self._copy_evidence(
                conn,
                page_id=page_id,
                from_version=current.version,
                to_version=new_version,
            )
            return replace(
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
        with db_transaction(self.settings) as conn:
            pages_by_id, target = self._load_merge_pages(
                conn, pairs, target_page_id=target_page_id
            )
            new_target_version = target.version + 1
            new_origin = (
                "explicit"
                if any(
                    pages_by_id[page_id].origin == "explicit"
                    for page_id, _version in pairs
                )
                else target.origin
            )
            self._write_merged_target(
                conn,
                page_id=target_page_id,
                title=title,
                summary=summary,
                body_markdown=body_markdown,
                importance=importance,
                new_origin=new_origin,
                new_version=new_target_version,
                reason=reason,
                now_ms=now_ms,
            )
            self._copy_merged_evidence(
                conn,
                pairs=pairs,
                target_page_id=target_page_id,
                target_version=new_target_version,
            )
            updated_sources = self._retire_merged_sources(
                conn,
                pairs=pairs,
                pages_by_id=pages_by_id,
                target_page_id=target_page_id,
                reason=reason,
                now_ms=now_ms,
            )
            updated_target = replace(
                target,
                title=title,
                summary=summary,
                body_markdown=body_markdown,
                importance=importance,
                origin=new_origin,
                version=new_target_version,
                updated_at_ms=now_ms,
            )
            return updated_target, updated_sources

    def _load_merge_pages(
        self,
        conn: sqlite3.Connection,
        pairs: list[tuple[str, int]],
        *,
        target_page_id: str,
    ) -> tuple[dict[str, WikiPage], WikiPage]:
        page_ids = [page_id for page_id, _version in pairs]
        rows = conn.execute(
            f"{_SELECT_PAGE} WHERE id IN ({_placeholders(len(page_ids))}) "
            "ORDER BY id",
            tuple(page_ids),
        ).fetchall()
        pages_by_id = {str(row["id"]): _row_to_page(row) for row in rows}
        for page_id, _version in pairs:
            if page_id not in pages_by_id:
                raise MemoryPageNotFoundError()
        target = pages_by_id[target_page_id]
        for page_id, version in pairs:
            page = pages_by_id[page_id]
            if page.status != "active" or page.version != version:
                raise MemoryRepoConflictError("合并目标页面状态或版本已变化")
        for page_id, _version in pairs:
            page = pages_by_id[page_id]
            if page.scope != target.scope or page.book_id != target.book_id:
                raise MemoryRepoConflictError("合并页面作用域不一致")
        return pages_by_id, target

    def _write_merged_target(
        self,
        conn: sqlite3.Connection,
        *,
        page_id: str,
        title: str,
        summary: str,
        body_markdown: str,
        importance: int,
        new_origin: str,
        new_version: int,
        reason: str,
        now_ms: int,
    ) -> None:
        conn.execute(
            "UPDATE memory_wiki_pages SET title = ?, summary = ?, "
            "body_markdown = ?, importance = ?, origin = ?, "
            "status = 'active', version = ?, updated_at_ms = ? WHERE id = ?",
            (
                title,
                summary,
                body_markdown,
                importance,
                new_origin,
                new_version,
                now_ms,
                page_id,
            ),
        )
        self._insert_revision(
            conn,
            page_id=page_id,
            version=new_version,
            action="update",
            actor="memory_admin",
            snapshot_title=title,
            snapshot_summary=summary,
            snapshot_body=body_markdown,
            reason=reason,
            now_ms=now_ms,
        )

    def _copy_merged_evidence(
        self,
        conn: sqlite3.Connection,
        *,
        pairs: list[tuple[str, int]],
        target_page_id: str,
        target_version: int,
    ) -> None:
        seen_message_ids: set[int] = set()
        for page_id, version in pairs:
            evidence_rows = conn.execute(
                "SELECT message_id, quote, created_at_ms "
                "FROM memory_wiki_evidence "
                "WHERE page_id = ? AND version = ? "
                "ORDER BY message_id ASC",
                (page_id, version),
            ).fetchall()
            for evidence_row in evidence_rows:
                message_id = int(evidence_row["message_id"])
                if message_id in seen_message_ids:
                    continue
                seen_message_ids.add(message_id)
                conn.execute(
                    "INSERT INTO memory_wiki_evidence "
                    "(page_id, version, message_id, quote, created_at_ms) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        target_page_id,
                        target_version,
                        message_id,
                        str(evidence_row["quote"]),
                        int(evidence_row["created_at_ms"]),
                    ),
                )

    def _retire_merged_sources(
        self,
        conn: sqlite3.Connection,
        *,
        pairs: list[tuple[str, int]],
        pages_by_id: dict[str, WikiPage],
        target_page_id: str,
        reason: str,
        now_ms: int,
    ) -> list[WikiPage]:
        updated_sources: list[WikiPage] = []
        for page_id, version in pairs:
            if page_id == target_page_id:
                continue
            source = pages_by_id[page_id]
            source_new_version = source.version + 1
            conn.execute(
                "UPDATE memory_wiki_pages SET status = 'retired', "
                "version = ?, updated_at_ms = ? WHERE id = ?",
                (source_new_version, now_ms, page_id),
            )
            self._insert_revision(
                conn,
                page_id=page_id,
                version=source_new_version,
                action="retire",
                actor="memory_admin",
                snapshot_title=source.title,
                snapshot_summary=source.summary,
                snapshot_body=source.body_markdown,
                reason=f"合并至 {target_page_id}：{reason}",
                now_ms=now_ms,
            )
            self._copy_evidence(
                conn,
                page_id=page_id,
                from_version=version,
                to_version=source_new_version,
            )
            updated_sources.append(
                replace(
                    source,
                    status="retired",
                    version=source_new_version,
                    updated_at_ms=now_ms,
                )
            )
        return updated_sources

    def admin_retire_page(
        self, *, page_id: str, expected_version: int, reason: str, now_ms: int
    ) -> WikiPage:
        with db_transaction(self.settings) as conn:
            row = conn.execute(
                f"{_SELECT_PAGE} WHERE id = ?",
                (page_id,),
            ).fetchone()
            if row is None:
                raise MemoryPageNotFoundError()
            current = _row_to_page(row)
            if (
                current.status not in ("active", "dormant")
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆页状态或版本已变化")
            new_version = current.version + 1
            conn.execute(
                "UPDATE memory_wiki_pages SET status = 'retired', version = ?, "
                "updated_at_ms = ? WHERE id = ?",
                (new_version, now_ms, page_id),
            )
            self._insert_revision(
                conn,
                page_id=page_id,
                version=new_version,
                action="retire",
                actor="memory_admin",
                snapshot_title=current.title,
                snapshot_summary=current.summary,
                snapshot_body=current.body_markdown,
                reason=reason,
                now_ms=now_ms,
            )
            self._copy_evidence(
                conn,
                page_id=page_id,
                from_version=current.version,
                to_version=new_version,
            )
            return replace(
                current,
                status="retired",
                version=new_version,
                updated_at_ms=now_ms,
            )

    def admin_restore_page(
        self, *, page_id: str, expected_version: int, reason: str, now_ms: int
    ) -> WikiPage:
        with db_transaction(self.settings) as conn:
            row = conn.execute(
                f"{_SELECT_PAGE} WHERE id = ?",
                (page_id,),
            ).fetchone()
            if row is None:
                raise MemoryPageNotFoundError()
            current = _row_to_page(row)
            if (
                current.status not in ("dormant", "retired")
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆页状态或版本已变化")
            new_version = current.version + 1
            conn.execute(
                "UPDATE memory_wiki_pages SET status = 'active', version = ?, "
                "updated_at_ms = ? WHERE id = ?",
                (new_version, now_ms, page_id),
            )
            self._insert_revision(
                conn,
                page_id=page_id,
                version=new_version,
                action="revive",
                actor="memory_admin",
                snapshot_title=current.title,
                snapshot_summary=current.summary,
                snapshot_body=current.body_markdown,
                reason=reason,
                now_ms=now_ms,
            )
            self._copy_evidence(
                conn,
                page_id=page_id,
                from_version=current.version,
                to_version=new_version,
            )
            return replace(
                current,
                status="active",
                version=new_version,
                updated_at_ms=now_ms,
            )

    def admin_revert_page(
        self,
        *,
        page_id: str,
        expected_version: int,
        target_version: int,
        reason: str,
        now_ms: int,
    ) -> WikiPage:
        with db_transaction(self.settings) as conn:
            row = conn.execute(
                f"{_SELECT_PAGE} WHERE id = ?",
                (page_id,),
            ).fetchone()
            if row is None:
                raise MemoryPageNotFoundError()
            current = _row_to_page(row)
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
            snapshot = conn.execute(
                "SELECT snapshot_title, snapshot_summary, snapshot_body "
                "FROM memory_wiki_revisions WHERE page_id = ? AND version = ? "
                "ORDER BY id DESC LIMIT 1",
                (page_id, target_version),
            ).fetchone()
            if snapshot is None:
                raise MemoryRepoConflictError("回退目标版本不存在")
            restored_title = str(snapshot["snapshot_title"])
            restored_summary = str(snapshot["snapshot_summary"])
            restored_body = str(snapshot["snapshot_body"])
            new_version = current.version + 1
            conn.execute(
                "UPDATE memory_wiki_pages SET title = ?, summary = ?, "
                "body_markdown = ?, version = ?, updated_at_ms = ? WHERE id = ?",
                (
                    restored_title,
                    restored_summary,
                    restored_body,
                    new_version,
                    now_ms,
                    page_id,
                ),
            )
            self._insert_revision(
                conn,
                page_id=page_id,
                version=new_version,
                action="update",
                actor="memory_admin",
                snapshot_title=restored_title,
                snapshot_summary=restored_summary,
                snapshot_body=restored_body,
                reason=f"回退至 v{target_version}：{reason}",
                now_ms=now_ms,
            )
            self._copy_evidence(
                conn,
                page_id=page_id,
                from_version=current.version,
                to_version=new_version,
            )
            return replace(
                current,
                title=restored_title,
                summary=restored_summary,
                body_markdown=restored_body,
                version=new_version,
                updated_at_ms=now_ms,
            )


    # ------------------------------------------------------------------
    # 7. 书本提示词、用户画像、抽取任务与清理
    # ------------------------------------------------------------------

    def list_profile_items(self, *, status: str = "active") -> list[ProfileItem]:
        with db_connection(self.settings) as conn:
            rows = conn.execute(
                "SELECT * FROM memory_user_profile_items WHERE status = ? "
                "ORDER BY importance DESC, updated_at_ms DESC, id ASC",
                (status,),
            ).fetchall()
        return [_row_to_profile(row) for row in rows]

    def get_book_prompt(self, book_id: str) -> BookPrompt | None:
        with db_connection(self.settings) as conn:
            row = conn.execute(
                "SELECT * FROM memory_book_prompts WHERE book_id = ?", (book_id,)
            ).fetchone()
        return None if row is None else _row_to_book_prompt(row)

    def list_book_prompt_revisions(self, book_id: str) -> list[BookPromptRevision]:
        with db_connection(self.settings) as conn:
            rows = conn.execute(
                "SELECT * FROM memory_book_prompt_revisions WHERE book_id = ? "
                "ORDER BY version DESC",
                (book_id,),
            ).fetchall()
        result: list[BookPromptRevision] = []
        for row in rows:
            raw_ids = row["evidence_message_ids"]
            try:
                parsed = json.loads(raw_ids) if isinstance(raw_ids, str) else []
            except (TypeError, ValueError):
                parsed = []
            ids = tuple(
                int(item) for item in parsed if type(item) is int and item > 0
            ) if isinstance(parsed, list) else ()
            result.append(
                BookPromptRevision(
                    book_id=str(row["book_id"]),
                    version=int(row["version"]),
                    prompt=str(row["prompt"]),
                    reason=str(row["reason"]),
                    actor=str(row["actor"]),
                    created_at_ms=int(row["created_at_ms"]),
                    evidence_message_ids=ids,
                )
            )
        return result

    def revert_book_prompt(
        self, book_id: str, version: int, *, now_ms: int
    ) -> BookPrompt:
        with db_transaction(self.settings) as conn:
            current = conn.execute(
                "SELECT * FROM memory_book_prompts WHERE book_id = ?", (book_id,)
            ).fetchone()
            target = conn.execute(
                "SELECT * FROM memory_book_prompt_revisions "
                "WHERE book_id = ? AND version = ?",
                (book_id, int(version)),
            ).fetchone()
            if current is None or target is None:
                raise MemoryRepoConflictError("书本提示词或目标版本不存在")
            next_version = int(current["version"]) + 1
            reason = f"回退到版本 {version}"
            conn.execute(
                "UPDATE memory_book_prompts SET prompt = ?, version = ?, "
                "updated_at_ms = ?, updated_by = 'manual', reason = ? WHERE book_id = ?",
                (str(target["prompt"]), next_version, now_ms, reason, book_id),
            )
            conn.execute(
                "INSERT INTO memory_book_prompt_revisions "
                "(book_id, version, prompt, reason, actor, created_at_ms, evidence_message_ids) "
                "VALUES (?, ?, ?, ?, 'manual', ?, '[]')",
                (book_id, next_version, str(target["prompt"]), reason, now_ms),
            )
            row = conn.execute(
                "SELECT * FROM memory_book_prompts WHERE book_id = ?", (book_id,)
            ).fetchone()
        return _row_to_book_prompt(row)

    def create_extract_job(
        self,
        *,
        dedupe_key: str,
        book_id: str | None,
        session_id: str | None,
        trigger: str,
        compaction_seq: int | None,
        now_ms: int,
    ) -> tuple[ExtractJob, bool]:
        with db_transaction(self.settings) as conn:
            row = conn.execute(
                "SELECT * FROM memory_extract_jobs WHERE dedupe_key = ?",
                (dedupe_key,),
            ).fetchone()
            if row is not None:
                return _row_to_extract_job(row), False
            cursor = conn.execute(
                "INSERT INTO memory_extract_jobs "
                "(dedupe_key, book_id, session_id, trigger, compaction_seq, status, "
                "attempts, last_error, created_at_ms, updated_at_ms) "
                "VALUES (?, ?, ?, ?, ?, 'pending', 0, NULL, ?, ?)",
                (dedupe_key, book_id, session_id, trigger, compaction_seq, now_ms, now_ms),
            )
            job_id = int(cursor.lastrowid)
            row = conn.execute(
                "SELECT * FROM memory_extract_jobs WHERE id = ?", (job_id,)
            ).fetchone()
        return _row_to_extract_job(row), True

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
    ) -> ExtractJob:
        with db_transaction(self.settings) as conn:
            row = conn.execute(
                "SELECT * FROM memory_extract_jobs WHERE id = ?", (int(job_id),)
            ).fetchone()
            if row is None:
                raise MemoryRepoConflictError("抽取任务不存在")
            new_attempts = int(row["attempts"]) if attempts is None else int(attempts)
            new_error = row["last_error"] if last_error is None else last_error
            new_applied_ops = (
                int(row["applied_operations"])
                if applied_operations is None
                else int(applied_operations)
            )
            new_profile_applied = (
                int(row["profile_updates_applied"])
                if profile_updates_applied is None
                else int(profile_updates_applied)
            )
            new_points_applied = (
                int(row["memory_points_applied"])
                if memory_points_applied is None
                else int(memory_points_applied)
            )
            new_prompt_updated = (
                int(row["prompt_updated"]) if prompt_updated is None else int(bool(prompt_updated))
            )
            new_prompt_reason = (
                str(row["prompt_decision_reason"])
                if prompt_decision_reason is None
                else str(prompt_decision_reason)
            )
            conn.execute(
                "UPDATE memory_extract_jobs SET status = ?, attempts = ?, "
                "last_error = ?, applied_operations = ?, profile_updates_applied = ?, "
                "memory_points_applied = ?, prompt_updated = ?, prompt_decision_reason = ?, "
                "updated_at_ms = ? WHERE id = ?",
                (
                    status,
                    new_attempts,
                    new_error,
                    new_applied_ops,
                    new_profile_applied,
                    new_points_applied,
                    new_prompt_updated,
                    new_prompt_reason,
                    now_ms,
                    int(job_id),
                ),
            )
            row = conn.execute(
                "SELECT * FROM memory_extract_jobs WHERE id = ?", (int(job_id),)
            ).fetchone()
        return _row_to_extract_job(row)

    def list_extract_jobs(self, *, limit: int = 50) -> list[ExtractJob]:
        with db_connection(self.settings) as conn:
            rows = conn.execute(
                "SELECT * FROM memory_extract_jobs ORDER BY id DESC LIMIT ?",
                (max(0, int(limit)),),
            ).fetchall()
        return [_row_to_extract_job(row) for row in rows]

    def cleanup_deleted_session(self, session_id: str, *, now_ms: int) -> dict[str, int]:
        with db_transaction(self.settings) as conn:
            conn.execute(
                "INSERT INTO memory_deleted_sessions (session_id, deleted_at_ms) "
                "VALUES (?, ?) ON CONFLICT (session_id) DO UPDATE SET "
                "deleted_at_ms = excluded.deleted_at_ms",
                (session_id, now_ms),
            )
            referenced_wiki = {
                int(row["message_id"])
                for row in conn.execute(
                    "SELECT ev.message_id FROM memory_wiki_evidence ev "
                    "JOIN memory_conversations c ON c.id = ev.message_id "
                    "WHERE c.session_id = ?",
                    (session_id,),
                ).fetchall()
            }
            referenced_profile = {
                int(row["message_id"])
                for row in conn.execute(
                    "SELECT ev.message_id FROM memory_user_profile_evidence ev "
                    "JOIN memory_conversations c ON c.id = ev.message_id "
                    "WHERE c.session_id = ?",
                    (session_id,),
                ).fetchall()
            }
            referenced_points = {
                int(row["message_id"])
                for row in conn.execute(
                    "SELECT ev.message_id FROM memory_point_evidence ev "
                    "JOIN memory_conversations c ON c.id = ev.message_id "
                    "WHERE c.session_id = ?",
                    (session_id,),
                ).fetchall()
            }
            referenced = referenced_wiki | referenced_profile | referenced_points
            rows = conn.execute(
                "SELECT id FROM memory_conversations WHERE session_id = ?",
                (session_id,),
            ).fetchall()
            all_ids = [int(row["id"]) for row in rows]
            removable = [mid for mid in all_ids if mid not in referenced]
            if removable:
                conn.execute(
                    f"DELETE FROM memory_conversations WHERE id IN ({_placeholders(len(removable))})",
                    tuple(removable),
                )
            conn.execute(
                "DELETE FROM memory_ingest_cursors WHERE session_id = ?", (session_id,)
            )
            jobs_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM memory_extract_jobs WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            conn.execute(
                "DELETE FROM memory_extract_jobs WHERE session_id = ?", (session_id,)
            )
        return {
            "removedMessages": len(removable),
            "keptEvidenceMessages": len(all_ids) - len(removable),
            "removedJobs": int(jobs_row["cnt"]),
        }

    def cleanup_deleted_book(self, book_id: str, *, now_ms: int) -> dict[str, int]:
        del now_ms
        with db_transaction(self.settings) as conn:
            removed_pages, removed_wiki_evidence = self._delete_book_wiki(
                conn, book_id
            )
            removed_points, removed_point_evidence = self._delete_book_points(
                conn, book_id
            )
            (
                removed_messages,
                extra_wiki,
                extra_profile,
                extra_points,
            ) = self._delete_book_conversations(conn, book_id)
            conn.execute(
                "DELETE FROM memory_ingest_cursors WHERE book_id = ?", (book_id,)
            )
            prompt_revisions, jobs = self._delete_book_prompts_and_jobs(
                conn, book_id
            )
        return {
            "removedWikiPages": removed_pages,
            "removedWikiEvidence": removed_wiki_evidence + extra_wiki,
            "removedMessages": removed_messages,
            "removedPromptRevisions": prompt_revisions,
            "removedProfileEvidence": extra_profile,
            "removedJobs": jobs,
            "removedPoints": removed_points,
            "removedPointEvidence": removed_point_evidence + extra_points,
        }

    def _delete_book_wiki(
        self, conn: sqlite3.Connection, book_id: str
    ) -> tuple[int, int]:
        page_ids = [
            str(row["id"])
            for row in conn.execute(
                "SELECT id FROM memory_wiki_pages WHERE scope = 'book' AND book_id = ?",
                (book_id,),
            ).fetchall()
        ]
        removed_pages = len(page_ids)
        removed_evidence = 0
        if page_ids:
            placeholders = _placeholders(len(page_ids))
            removed_evidence = int(
                conn.execute(
                    f"SELECT COUNT(*) AS cnt FROM memory_wiki_evidence "
                    f"WHERE page_id IN ({placeholders})",
                    tuple(page_ids),
                ).fetchone()["cnt"]
            )
            conn.execute(
                f"DELETE FROM memory_wiki_evidence WHERE page_id IN ({placeholders})",
                tuple(page_ids),
            )
            conn.execute(
                f"DELETE FROM memory_wiki_revisions WHERE page_id IN ({placeholders})",
                tuple(page_ids),
            )
            conn.execute(
                f"DELETE FROM memory_wiki_pages WHERE id IN ({placeholders})",
                tuple(page_ids),
            )
        return removed_pages, removed_evidence

    def _delete_book_points(
        self, conn: sqlite3.Connection, book_id: str
    ) -> tuple[int, int]:
        point_ids = [
            str(row["id"])
            for row in conn.execute(
                "SELECT id FROM memory_points WHERE scope = 'book' AND book_id = ?",
                (book_id,),
            ).fetchall()
        ]
        removed_points = len(point_ids)
        removed_evidence = 0
        if point_ids:
            point_ph = _placeholders(len(point_ids))
            removed_evidence = int(
                conn.execute(
                    f"SELECT COUNT(*) AS cnt FROM memory_point_evidence "
                    f"WHERE point_id IN ({point_ph})",
                    tuple(point_ids),
                ).fetchone()["cnt"]
            )
            conn.execute(
                f"DELETE FROM memory_point_evidence WHERE point_id IN ({point_ph})",
                tuple(point_ids),
            )
            conn.execute(
                f"DELETE FROM memory_point_revisions WHERE point_id IN ({point_ph})",
                tuple(point_ids),
            )
            conn.execute(
                f"DELETE FROM memory_points WHERE id IN ({point_ph})",
                tuple(point_ids),
            )
        return removed_points, removed_evidence

    def _delete_book_conversations(
        self, conn: sqlite3.Connection, book_id: str
    ) -> tuple[int, int, int, int]:
        message_ids = [
            int(row["id"])
            for row in conn.execute(
                "SELECT id FROM memory_conversations WHERE book_id = ?",
                (book_id,),
            ).fetchall()
        ]
        extra_wiki = 0
        extra_profile = 0
        extra_points = 0
        if message_ids:
            msg_ph = _placeholders(len(message_ids))
            extra_wiki = int(
                conn.execute(
                    f"SELECT COUNT(*) AS cnt FROM memory_wiki_evidence "
                    f"WHERE message_id IN ({msg_ph})",
                    tuple(message_ids),
                ).fetchone()["cnt"]
            )
            conn.execute(
                f"DELETE FROM memory_wiki_evidence WHERE message_id IN ({msg_ph})",
                tuple(message_ids),
            )
            extra_profile = int(
                conn.execute(
                    f"SELECT COUNT(*) AS cnt FROM memory_user_profile_evidence "
                    f"WHERE message_id IN ({msg_ph})",
                    tuple(message_ids),
                ).fetchone()["cnt"]
            )
            conn.execute(
                f"DELETE FROM memory_user_profile_evidence WHERE message_id IN ({msg_ph})",
                tuple(message_ids),
            )
            extra_points = int(
                conn.execute(
                    f"SELECT COUNT(*) AS cnt FROM memory_point_evidence "
                    f"WHERE message_id IN ({msg_ph})",
                    tuple(message_ids),
                ).fetchone()["cnt"]
            )
            conn.execute(
                f"DELETE FROM memory_point_evidence WHERE message_id IN ({msg_ph})",
                tuple(message_ids),
            )
            conn.execute(
                f"DELETE FROM memory_conversations WHERE id IN ({msg_ph})",
                tuple(message_ids),
            )
        return len(message_ids), extra_wiki, extra_profile, extra_points

    def _delete_book_prompts_and_jobs(
        self, conn: sqlite3.Connection, book_id: str
    ) -> tuple[int, int]:
        prompt_revisions = int(
            conn.execute(
                "SELECT COUNT(*) AS cnt FROM memory_book_prompt_revisions WHERE book_id = ?",
                (book_id,),
            ).fetchone()["cnt"]
        )
        conn.execute(
            "DELETE FROM memory_book_prompt_revisions WHERE book_id = ?", (book_id,)
        )
        conn.execute("DELETE FROM memory_book_prompts WHERE book_id = ?", (book_id,))
        jobs = int(
            conn.execute(
                "SELECT COUNT(*) AS cnt FROM memory_extract_jobs WHERE book_id = ?",
                (book_id,),
            ).fetchone()["cnt"]
        )
        conn.execute("DELETE FROM memory_extract_jobs WHERE book_id = ?", (book_id,))
        return prompt_revisions, jobs


__all__ = ["SqliteMemoryRepo"]
