"""Real PostgreSQL acceptance contracts for the memory system V3 architecture addendum.

Contract anchors:
- docs/memory-architecture-v3.md §2 Schema v2（新列/CHECK/索引/evidence 表/迁移）
- docs/memory-architecture-v3.md §3 数据类与仓储接口扩展 / §8 真实 PG 锚点
- docs/memory-coding-spec.md §5.1 / §5.2 / §6.2（V3 不改写的 V2 主体契约）

Hard rules:
- Only public interfaces and isolated temporary databases created by the `temp_pg_db`
  fixture are used; the production database is never touched.
- No skips / xfails / weak assertions; all expected values are independent literals.
- Module top-level imports only stdlib, pytest and psycopg; production modules are
  imported inside test/helper functions so missing V3 contracts fail tests, not
  collection.
"""

from __future__ import annotations

from typing import Any, Callable

import psycopg
import pytest
from psycopg.rows import dict_row

_EMBEDDING_DIM = 1792
_EVIDENCE_QUOTE_MAX_CHARS = 200
_AUTO_REVIVE_REASON = "检索命中自动唤醒"

_LEGACY_AUTO_ID = "legacy-auto-page"
_LEGACY_EXPLICIT_ID = "legacy-explicit-page"


# ---------------------------------------------------------------------------
# 通用连接 / SQL 辅助（仅操作 temp_pg_db 创建的临时库）
# ---------------------------------------------------------------------------


def _ensure_schema(dsn: str) -> None:
    from bookfriend.novel_app.memory.db import ensure_schema

    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        ensure_schema(conn)


def _init_repo(db: Any) -> Any:
    from bookfriend.novel_app.memory.pg_repo import PgMemoryRepo

    _ensure_schema(db.dsn)
    return PgMemoryRepo(db.settings)


def _execute(dsn: str, sql: str, params: tuple[Any, ...] | None = None) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(sql, params)


def _fetchall(
    dsn: str, sql: str, params: tuple[Any, ...] | None = None
) -> list[dict[str, Any]]:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        return conn.execute(sql, params).fetchall()


def _count(dsn: str, sql: str, params: tuple[Any, ...] | None = None) -> int:
    rows = _fetchall(dsn, sql, params)
    return int(rows[0]["total"])


def _basis_vector_1792(index: int) -> list[float]:
    values = [0.0] * _EMBEDDING_DIM
    values[index] = 1.0
    return values


def _oblique_vector_1792() -> list[float]:
    # [0.6, 0.8, 0, ...] 单位向量；与 basis(0) 的余弦相似度为 0.6
    values = [0.0] * _EMBEDDING_DIM
    values[0] = 0.6
    values[1] = 0.8
    return values


def _vector_text(values: list[float]) -> str:
    return "[" + ",".join(f"{float(value):.7f}" for value in values) + "]"


def _expected_evidence_quote(content: str) -> str:
    """按 V3 §2.2 独立推导：去首尾空白后截断到 200 字符，超长末尾加 `…`。"""
    stripped = content.strip()
    if len(stripped) > _EVIDENCE_QUOTE_MAX_CHARS:
        return stripped[:_EVIDENCE_QUOTE_MAX_CHARS] + "…"
    return stripped


def _insert_message_row(
    dsn: str,
    *,
    session_id: str,
    seq: int,
    book_id: str | None,
    turn_index: int = 1,
    role: str = "user",
    kind: str = "user",
    content: str = "原话",
    created_at_ms: int = 1_000,
    memory_processed: int = 0,
) -> int:
    rows = _fetchall(
        dsn,
        "INSERT INTO memory_conversations "
        "(session_id, seq, book_id, turn_index, role, kind, content, created_at_ms, memory_processed) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            session_id,
            seq,
            book_id,
            turn_index,
            role,
            kind,
            content,
            created_at_ms,
            memory_processed,
        ),
    )
    return int(rows[0]["id"])


def _insert_page_row(
    dsn: str,
    *,
    page_id: str,
    scope: str,
    book_id: str | None,
    title: str = "标题",
    summary: str = "摘要",
    body: str = "正文",
    origin: str = "auto",
    status: str = "active",
    version: int = 1,
    created_at_ms: int = 1_000,
    updated_at_ms: int = 2_000,
    embedding: str | None = None,
    embedding_version: int = 0,
    importance: int = 3,
    access_count: int = 0,
    last_accessed_at_ms: int | None = None,
) -> None:
    _execute(
        dsn,
        "INSERT INTO memory_wiki_pages "
        "(id, scope, book_id, title, summary, body_markdown, origin, status, version, "
        "created_at_ms, updated_at_ms, embedding, embedding_version, importance, "
        "access_count, last_accessed_at_ms) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector, %s, %s, %s, %s)",
        (
            page_id,
            scope,
            book_id,
            title,
            summary,
            body,
            origin,
            status,
            version,
            created_at_ms,
            updated_at_ms,
            embedding,
            embedding_version,
            importance,
            access_count,
            last_accessed_at_ms,
        ),
    )


def _insert_revision_row(
    dsn: str,
    *,
    page_id: str,
    version: int,
    action: str,
    actor: str,
    snapshot_title: str = "标题",
    snapshot_summary: str = "摘要",
    snapshot_body: str = "正文",
    reason: str = "",
    created_at_ms: int = 1_000,
) -> None:
    _execute(
        dsn,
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
            created_at_ms,
        ),
    )


def _insert_evidence_row(
    dsn: str,
    *,
    page_id: str,
    version: int,
    message_id: int,
    quote: str,
    created_at_ms: int,
) -> None:
    _execute(
        dsn,
        "INSERT INTO memory_wiki_evidence "
        "(page_id, version, message_id, quote, created_at_ms) "
        "VALUES (%s, %s, %s, %s, %s)",
        (page_id, version, message_id, quote, created_at_ms),
    )


def _fetch_page_row_v3(dsn: str, page_id: str) -> dict[str, Any] | None:
    rows = _fetchall(
        dsn,
        "SELECT id, scope, book_id, title, summary, body_markdown, origin, status, "
        "version, created_at_ms, updated_at_ms, embedding IS NULL AS embedding_is_null, "
        "embedding_version, importance, access_count, last_accessed_at_ms "
        "FROM memory_wiki_pages WHERE id = %s",
        (page_id,),
    )
    return rows[0] if rows else None


def _fetch_revisions(dsn: str, page_id: str) -> list[dict[str, Any]]:
    return _fetchall(
        dsn,
        "SELECT page_id, version, action, actor, snapshot_title, snapshot_summary, "
        "snapshot_body, reason, created_at_ms FROM memory_wiki_revisions "
        "WHERE page_id = %s ORDER BY version ASC",
        (page_id,),
    )


def _fetch_evidence_rows(dsn: str, page_id: str) -> list[dict[str, Any]]:
    return _fetchall(
        dsn,
        "SELECT page_id, version, message_id, quote, created_at_ms "
        "FROM memory_wiki_evidence WHERE page_id = %s "
        "ORDER BY version DESC, message_id ASC",
        (page_id,),
    )


def _processed_by_id(dsn: str) -> dict[int, int]:
    rows = _fetchall(dsn, "SELECT id, memory_processed FROM memory_conversations ORDER BY id")
    return {int(row["id"]): int(row["memory_processed"]) for row in rows}


def _embedding_state(dsn: str, page_id: str) -> dict[str, Any]:
    rows = _fetchall(
        dsn,
        "SELECT embedding_version, embedding IS NULL AS embedding_is_null "
        "FROM memory_wiki_pages WHERE id = %s",
        (page_id,),
    )
    return rows[0]


def _cosine_similarity(dsn: str, page_id: str, query_vector: list[float]) -> float:
    rows = _fetchall(
        dsn,
        "SELECT (1 - (embedding <=> %s::vector))::float8 AS similarity "
        "FROM memory_wiki_pages WHERE id = %s",
        (_vector_text(query_vector), page_id),
    )
    return float(rows[0]["similarity"])


# ---------------------------------------------------------------------------
# 仓储输入辅助（生产模块延迟 import）
# ---------------------------------------------------------------------------


def _seed_turn(
    db: Any,
    repo: Any,
    *,
    session_id: str,
    book_id: str | None,
    turn_index: int,
    start_seq: int,
    items: list[tuple[str, str]],
    now_ms: int,
) -> list[int]:
    from bookfriend.novel_app.memory.repo import DialogueMessageInput

    rows = []
    for offset, (kind, content) in enumerate(items):
        rows.append(
            DialogueMessageInput(
                session_id=session_id,
                seq=start_seq + offset,
                book_id=book_id,
                turn_index=turn_index,
                role="user" if kind == "user" else "assistant",
                kind=kind,
                content=content,
                created_at_ms=now_ms,
            )
        )
    inserted = repo.insert_messages_and_advance_cursor(
        session_id=session_id,
        book_id=book_id,
        rows=rows,
        next_last_seq=start_seq + len(items) - 1,
        now_ms=now_ms,
    )
    assert inserted == len(items)
    fetched = _fetchall(
        db.dsn,
        "SELECT id FROM memory_conversations WHERE session_id = %s AND turn_index = %s "
        "ORDER BY seq ASC",
        (session_id, turn_index),
    )
    assert len(fetched) == len(items)
    return [int(row["id"]) for row in fetched]


def _operation(
    action: str,
    *,
    scope: str,
    book_id: str | None = None,
    target_page_id: str | None = None,
    title: str | None = None,
    summary: str | None = None,
    body_markdown: str | None = None,
    reason: str | None = None,
    evidence_message_ids: tuple[int, ...] = (),
    importance: int | None = None,
) -> Any:
    from bookfriend.novel_app.memory.repo import MemoryOperationInput

    return MemoryOperationInput(
        action=action,
        scope=scope,
        book_id=book_id,
        target_page_id=target_page_id,
        title=title,
        summary=summary,
        body_markdown=body_markdown,
        reason=reason,
        evidence_message_ids=evidence_message_ids,
        importance=importance,
    )


def _apply(
    repo: Any,
    operations: list[Any],
    *,
    now_ms: int,
    expected_versions: dict[str, int] | None = None,
    message_ids_to_mark: list[int] | None = None,
) -> list[Any]:
    return repo.apply_extraction_result(
        operations=operations,
        expected_versions=expected_versions if expected_versions is not None else {},
        message_ids_to_mark=(
            message_ids_to_mark if message_ids_to_mark is not None else []
        ),
        prompt_version="memory-b-v0.2",
        now_ms=now_ms,
    )


# ---------------------------------------------------------------------------
# 冻结的 Spec v2（schema_version='1'）旧 DDL 字面量：仅作迁移测试 fixture，
# 独立抄录自 V2 现状，禁止 import 生产 DDL 字符串，也不要随生产 DDL 更新。
# ---------------------------------------------------------------------------

_V1_SCHEMA_DDL: tuple[str, ...] = (
    "CREATE EXTENSION IF NOT EXISTS vector",
    """
    CREATE TABLE IF NOT EXISTS memory_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS memory_conversations (
        id BIGSERIAL PRIMARY KEY,
        session_id TEXT NOT NULL,
        seq BIGINT NOT NULL,
        book_id TEXT,
        turn_index BIGINT NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
        kind TEXT NOT NULL CHECK (kind IN ('user', 'reply', 'progress')),
        content TEXT NOT NULL,
        created_at_ms BIGINT NOT NULL,
        memory_processed SMALLINT NOT NULL DEFAULT 0
            CHECK (memory_processed IN (0, 1)),
        embedding vector(1792),
        UNIQUE (session_id, seq)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_conv_unprocessed
        ON memory_conversations (book_id, turn_index, id)
        WHERE memory_processed = 0
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_conv_embed_pending
        ON memory_conversations (id)
        WHERE embedding IS NULL
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_conv_book_created
        ON memory_conversations (book_id, created_at_ms DESC, id DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_conv_embedding_hnsw
        ON memory_conversations USING hnsw (embedding vector_cosine_ops)
        WITH (m = 16, ef_construction = 200)
    """,
    """
    CREATE TABLE IF NOT EXISTS memory_wiki_pages (
        id TEXT PRIMARY KEY,
        scope TEXT NOT NULL CHECK (scope IN ('user', 'book')),
        book_id TEXT,
        title TEXT NOT NULL,
        summary TEXT NOT NULL,
        body_markdown TEXT NOT NULL,
        origin TEXT NOT NULL DEFAULT 'auto' CHECK (origin IN ('auto', 'explicit')),
        status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'retired')),
        version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
        created_at_ms BIGINT NOT NULL,
        updated_at_ms BIGINT NOT NULL,
        CONSTRAINT memory_wiki_scope_book_check CHECK (
            (scope = 'user' AND book_id IS NULL)
            OR (scope = 'book' AND book_id IS NOT NULL)
        )
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_wiki_active_scope
        ON memory_wiki_pages (scope, book_id, updated_at_ms DESC, id ASC)
        WHERE status = 'active'
    """,
    """
    CREATE TABLE IF NOT EXISTS memory_wiki_revisions (
        id BIGSERIAL PRIMARY KEY,
        page_id TEXT NOT NULL REFERENCES memory_wiki_pages(id) ON DELETE RESTRICT,
        version INTEGER NOT NULL,
        action TEXT NOT NULL CHECK (action IN ('create', 'update', 'retire')),
        actor TEXT NOT NULL CHECK (actor IN ('b_auto', 'explicit_tool')),
        snapshot_title TEXT NOT NULL,
        snapshot_summary TEXT NOT NULL,
        snapshot_body TEXT NOT NULL,
        reason TEXT NOT NULL DEFAULT '',
        created_at_ms BIGINT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_revisions_page
        ON memory_wiki_revisions (page_id, version DESC)
    """,
    """
    CREATE TABLE IF NOT EXISTS memory_ingest_cursors (
        session_id TEXT PRIMARY KEY,
        last_seq BIGINT NOT NULL DEFAULT -1,
        book_id TEXT,
        updated_at_ms BIGINT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS memory_batches_state (
        state_key TEXT PRIMARY KEY,
        payload JSONB NOT NULL,
        updated_at_ms BIGINT NOT NULL
    )
    """,
)


def _seed_legacy_v1_database(db: Any, *, schema_version: str = "1") -> dict[str, Any]:
    """按冻结 V1 DDL 建旧库并写入旧页/修订/消息/游标（提交后返回关键 id）。"""
    with psycopg.connect(db.dsn, autocommit=False) as conn:
        for statement in _V1_SCHEMA_DDL:
            conn.execute(statement)
        conn.execute(
            "INSERT INTO memory_meta (key, value) VALUES (%s, %s)",
            ("schema_version", schema_version),
        )
        conn.execute(
            "INSERT INTO memory_meta (key, value) VALUES (%s, %s)",
            ("corpus_version", "7"),
        )
        message_id = conn.execute(
            "INSERT INTO memory_conversations "
            "(session_id, seq, book_id, turn_index, role, kind, content, "
            "created_at_ms, memory_processed) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            ("s-old", 0, "book-A", 1, "user", "user", "旧对话原话", 1_000, 0),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO memory_ingest_cursors "
            "(session_id, last_seq, book_id, updated_at_ms) "
            "VALUES (%s, %s, %s, %s)",
            ("s-old", 0, "book-A", 1_000),
        )
        conn.execute(
            "INSERT INTO memory_wiki_pages "
            "(id, scope, book_id, title, summary, body_markdown, origin, status, "
            "version, created_at_ms, updated_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                _LEGACY_AUTO_ID,
                "book",
                "book-A",
                "旧自动页",
                "旧摘要",
                "旧正文",
                "auto",
                "active",
                1,
                111,
                222,
            ),
        )
        conn.execute(
            "INSERT INTO memory_wiki_pages "
            "(id, scope, book_id, title, summary, body_markdown, origin, status, "
            "version, created_at_ms, updated_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                _LEGACY_EXPLICIT_ID,
                "user",
                None,
                "旧显式页",
                "旧显式摘要",
                "旧显式正文",
                "explicit",
                "active",
                1,
                333,
                444,
            ),
        )
        conn.execute(
            "INSERT INTO memory_wiki_revisions "
            "(page_id, version, action, actor, snapshot_title, snapshot_summary, "
            "snapshot_body, reason, created_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                _LEGACY_AUTO_ID,
                1,
                "create",
                "b_auto",
                "旧自动页",
                "旧摘要",
                "旧正文",
                "",
                111,
            ),
        )
        conn.execute(
            "INSERT INTO memory_wiki_revisions "
            "(page_id, version, action, actor, snapshot_title, snapshot_summary, "
            "snapshot_body, reason, created_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                _LEGACY_EXPLICIT_ID,
                1,
                "create",
                "explicit_tool",
                "旧显式页",
                "旧显式摘要",
                "旧显式正文",
                "",
                333,
            ),
        )
        conn.commit()
    return {
        "message_id": int(message_id),
        "auto_page_id": _LEGACY_AUTO_ID,
        "explicit_page_id": _LEGACY_EXPLICIT_ID,
    }


def _fetch_legacy_page_row(dsn: str, page_id: str) -> dict[str, Any]:
    rows = _fetchall(
        dsn,
        "SELECT id, scope, book_id, title, summary, body_markdown, origin, status, "
        "version, created_at_ms, updated_at_ms FROM memory_wiki_pages WHERE id = %s",
        (page_id,),
    )
    return rows[0]


_LEGACY_AUTO_REVISION: dict[str, Any] = {
    "page_id": _LEGACY_AUTO_ID,
    "version": 1,
    "action": "create",
    "actor": "b_auto",
    "snapshot_title": "旧自动页",
    "snapshot_summary": "旧摘要",
    "snapshot_body": "旧正文",
    "reason": "",
    "created_at_ms": 111,
}

_LEGACY_EXPLICIT_REVISION: dict[str, Any] = {
    "page_id": _LEGACY_EXPLICIT_ID,
    "version": 1,
    "action": "create",
    "actor": "explicit_tool",
    "snapshot_title": "旧显式页",
    "snapshot_summary": "旧显式摘要",
    "snapshot_body": "旧显式正文",
    "reason": "",
    "created_at_ms": 333,
}


# ---------------------------------------------------------------------------
# A. v2 全新 schema
# ---------------------------------------------------------------------------


def test_fresh_schema_v2_reports_version_and_wiki_pages_columns_defaults_and_indexes(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §2.1/§2.2/§2.3 + docs/memory-admin-architecture.md §3（全新库 ensure_schema 后 schema_version='3'、七张表含 evidence、页新列类型与默认值、HNSW 与 pending 索引存在）。"""
    db = temp_pg_db()
    _ensure_schema(db.dsn)

    meta = _fetchall(
        db.dsn, "SELECT key, value FROM memory_meta WHERE key = 'schema_version'"
    )
    assert meta == [{"key": "schema_version", "value": "3"}]

    tables = {
        row["table_name"]
        for row in _fetchall(
            db.dsn,
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public'",
        )
    }
    assert {
        "memory_meta",
        "memory_conversations",
        "memory_wiki_pages",
        "memory_wiki_revisions",
        "memory_ingest_cursors",
        "memory_batches_state",
        "memory_wiki_evidence",
    } <= tables

    column_rows = _fetchall(
        db.dsn,
        "SELECT a.attname AS name, format_type(a.atttypid, a.atttypmod) AS coltype, "
        "a.attnotnull AS not_null FROM pg_attribute a "
        "JOIN pg_class c ON c.oid = a.attrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relname = 'memory_wiki_pages' "
        "AND a.attnum > 0 AND NOT a.attisdropped",
    )
    columns = {row["name"]: row for row in column_rows}
    assert columns["embedding"]["coltype"] == "vector(1792)"
    assert columns["embedding"]["not_null"] is False
    assert columns["embedding_version"]["coltype"] == "integer"
    assert columns["embedding_version"]["not_null"] is True
    assert columns["importance"]["coltype"] == "smallint"
    assert columns["importance"]["not_null"] is True
    assert columns["access_count"]["coltype"] == "integer"
    assert columns["access_count"]["not_null"] is True
    assert columns["last_accessed_at_ms"]["coltype"] == "bigint"
    assert columns["last_accessed_at_ms"]["not_null"] is False

    _insert_page_row(
        db.dsn,
        page_id="v2-defaults",
        scope="user",
        book_id=None,
        title="默认页",
        summary="默认摘要",
        body="默认正文",
    )
    defaults = _fetchall(
        db.dsn,
        "SELECT importance, access_count, embedding_version, last_accessed_at_ms, "
        "embedding IS NULL AS embedding_is_null FROM memory_wiki_pages WHERE id = %s",
        ("v2-defaults",),
    )
    assert defaults == [
        {
            "importance": 3,
            "access_count": 0,
            "embedding_version": 0,
            "last_accessed_at_ms": None,
            "embedding_is_null": True,
        }
    ]

    index_rows = _fetchall(
        db.dsn,
        "SELECT indexname, indexdef FROM pg_indexes "
        "WHERE schemaname = 'public' AND tablename = 'memory_wiki_pages'",
    )
    by_name = {row["indexname"]: row["indexdef"] for row in index_rows}
    assert "idx_memory_wiki_embedding_hnsw" in by_name
    hnsw_def = by_name["idx_memory_wiki_embedding_hnsw"]
    assert "using hnsw" in hnsw_def.lower()
    assert "(embedding vector_cosine_ops)" in hnsw_def
    assert "idx_memory_wiki_embed_pending" in by_name
    pending_def = by_name["idx_memory_wiki_embed_pending"]
    assert "(status, embedding_version, version, id)" in pending_def


def test_fresh_schema_wiki_pages_check_constraints_for_status_importance_access_and_embedding_version(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §2.1（status 允许 dormant 拒绝非法值；importance 1..5、access_count>=0、embedding_version>=0 的 CHECK 行为）。"""
    db = temp_pg_db()
    _ensure_schema(db.dsn)

    _insert_page_row(
        db.dsn,
        page_id="ok-min",
        scope="user",
        book_id=None,
        status="active",
        importance=1,
        access_count=0,
        embedding_version=0,
    )
    _insert_page_row(
        db.dsn,
        page_id="ok-max",
        scope="book",
        book_id="book-A",
        status="dormant",
        importance=5,
        access_count=7,
        embedding_version=9,
    )
    _insert_page_row(
        db.dsn,
        page_id="ok-retired",
        scope="book",
        book_id="book-A",
        status="retired",
        importance=3,
    )
    rows = _fetchall(
        db.dsn,
        "SELECT id, status, importance, access_count, embedding_version "
        "FROM memory_wiki_pages ORDER BY id",
    )
    assert rows == [
        {
            "id": "ok-max",
            "status": "dormant",
            "importance": 5,
            "access_count": 7,
            "embedding_version": 9,
        },
        {
            "id": "ok-min",
            "status": "active",
            "importance": 1,
            "access_count": 0,
            "embedding_version": 0,
        },
        {
            "id": "ok-retired",
            "status": "retired",
            "importance": 3,
            "access_count": 0,
            "embedding_version": 0,
        },
    ]

    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_page_row(
            db.dsn, page_id="bad-imp-0", scope="user", book_id=None, importance=0
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_page_row(
            db.dsn, page_id="bad-imp-6", scope="user", book_id=None, importance=6
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_page_row(
            db.dsn, page_id="bad-access", scope="user", book_id=None, access_count=-1
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_page_row(
            db.dsn,
            page_id="bad-embed-version",
            scope="user",
            book_id=None,
            embedding_version=-1,
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_page_row(
            db.dsn, page_id="bad-status", scope="user", book_id=None, status="bad"
        )

    remaining = _fetchall(db.dsn, "SELECT id FROM memory_wiki_pages ORDER BY id")
    assert remaining == [
        {"id": "ok-max"},
        {"id": "ok-min"},
        {"id": "ok-retired"},
    ]


def test_fresh_schema_revisions_accept_dormant_revive_actions_and_system_review_actor(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §2.1（revisions action 允许 create/update/retire/dormant/revive、actor 允许 b_auto/explicit_tool/system_review；非法 action/actor 抛 CheckViolation）。"""
    db = temp_pg_db()
    _ensure_schema(db.dsn)
    _insert_page_row(db.dsn, page_id="rev-page", scope="book", book_id="book-A", version=5)

    valid = [
        (1, "create", "b_auto"),
        (2, "update", "b_auto"),
        (3, "retire", "explicit_tool"),
        (4, "dormant", "system_review"),
        (5, "revive", "system_review"),
    ]
    for version, action, actor in valid:
        _insert_revision_row(
            db.dsn,
            page_id="rev-page",
            version=version,
            action=action,
            actor=actor,
            snapshot_title="标题",
            snapshot_summary="摘要",
            snapshot_body="正文",
            reason="",
            created_at_ms=1_000 + version,
        )
    rows = _fetchall(
        db.dsn,
        "SELECT version, action, actor FROM memory_wiki_revisions "
        "WHERE page_id = %s ORDER BY version ASC",
        ("rev-page",),
    )
    assert rows == [
        {"version": version, "action": action, "actor": actor}
        for version, action, actor in valid
    ]

    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_revision_row(
            db.dsn,
            page_id="rev-page",
            version=6,
            action="archive",
            actor="system_review",
            created_at_ms=1_006,
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_revision_row(
            db.dsn,
            page_id="rev-page",
            version=7,
            action="dormant",
            actor="human",
            created_at_ms=1_007,
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_revision_row(
            db.dsn,
            page_id="rev-page",
            version=8,
            action="",
            actor="system_review",
            created_at_ms=1_008,
        )


def test_fresh_schema_wiki_evidence_columns_fk_unique_check_and_index(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §2.2（memory_wiki_evidence 列类型/非空、FK ON DELETE RESTRICT、UNIQUE(page_id, version, message_id)、version>=1 CHECK 与 (page_id, version DESC, message_id ASC) 索引）。"""
    db = temp_pg_db()
    _ensure_schema(db.dsn)

    columns = _fetchall(
        db.dsn,
        "SELECT a.attname AS name, format_type(a.atttypid, a.atttypmod) AS coltype, "
        "a.attnotnull AS not_null FROM pg_attribute a "
        "JOIN pg_class c ON c.oid = a.attrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relname = 'memory_wiki_evidence' "
        "AND a.attnum > 0 AND NOT a.attisdropped",
    )
    assert {row["name"]: (row["coltype"], row["not_null"]) for row in columns} == {
        "id": ("bigint", True),
        "page_id": ("text", True),
        "version": ("integer", True),
        "message_id": ("bigint", True),
        "quote": ("text", True),
        "created_at_ms": ("bigint", True),
    }

    index_rows = _fetchall(
        db.dsn,
        "SELECT indexname, indexdef FROM pg_indexes "
        "WHERE schemaname = 'public' AND tablename = 'memory_wiki_evidence'",
    )
    indexes = {row["indexname"]: row["indexdef"] for row in index_rows}
    assert "idx_memory_evidence_page_version" in indexes
    idx_def = indexes["idx_memory_evidence_page_version"]
    assert "page_id" in idx_def
    assert "version DESC" in idx_def
    assert "message_id" in idx_def
    unique_triples = [
        definition
        for definition in indexes.values()
        if "UNIQUE" in definition and "(page_id, version, message_id)" in definition
    ]
    assert len(unique_triples) == 1

    _insert_page_row(db.dsn, page_id="ev-page", scope="user", book_id=None)
    _insert_page_row(db.dsn, page_id="ev-other", scope="user", book_id=None)
    msg1 = _insert_message_row(db.dsn, session_id="s-ev", seq=0, book_id=None)
    msg2 = _insert_message_row(
        db.dsn,
        session_id="s-ev",
        seq=1,
        book_id=None,
        role="assistant",
        kind="reply",
    )

    _insert_evidence_row(
        db.dsn,
        page_id="ev-page",
        version=1,
        message_id=msg1,
        quote="原话一",
        created_at_ms=1_000,
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        _insert_evidence_row(
            db.dsn,
            page_id="ev-page",
            version=1,
            message_id=msg1,
            quote="重复",
            created_at_ms=1_001,
        )
    _insert_evidence_row(
        db.dsn,
        page_id="ev-page",
        version=2,
        message_id=msg1,
        quote="新版本同消息",
        created_at_ms=1_002,
    )
    _insert_evidence_row(
        db.dsn,
        page_id="ev-other",
        version=1,
        message_id=msg1,
        quote="其他页",
        created_at_ms=1_003,
    )

    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        _insert_evidence_row(
            db.dsn,
            page_id="missing-page",
            version=1,
            message_id=msg1,
            quote="无页",
            created_at_ms=1_004,
        )
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        _insert_evidence_row(
            db.dsn,
            page_id="ev-page",
            version=1,
            message_id=99_999_999,
            quote="无消息",
            created_at_ms=1_005,
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_evidence_row(
            db.dsn,
            page_id="ev-page",
            version=0,
            message_id=msg2,
            quote="版本零",
            created_at_ms=1_006,
        )

    # ON DELETE RESTRICT：被证据引用的页面与消息不可物理删除
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        _execute(db.dsn, "DELETE FROM memory_wiki_pages WHERE id = %s", ("ev-page",))
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        _execute(db.dsn, "DELETE FROM memory_conversations WHERE id = %s", (msg1,))

    rows = _fetchall(
        db.dsn,
        "SELECT page_id, version, message_id, quote, created_at_ms "
        "FROM memory_wiki_evidence ORDER BY page_id, version, message_id",
    )
    assert rows == [
        {
            "page_id": "ev-other",
            "version": 1,
            "message_id": msg1,
            "quote": "其他页",
            "created_at_ms": 1_003,
        },
        {
            "page_id": "ev-page",
            "version": 1,
            "message_id": msg1,
            "quote": "原话一",
            "created_at_ms": 1_000,
        },
        {
            "page_id": "ev-page",
            "version": 2,
            "message_id": msg1,
            "quote": "新版本同消息",
            "created_at_ms": 1_002,
        },
    ]


def test_fresh_schema_with_meta_without_version_initializes_v2_and_preserves_other_meta(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §2.3(2) + docs/memory-admin-architecture.md §3（memory_meta 存在但没有 schema_version 行时按 v3 完整 DDL 建表并写 '3'，已有其他 meta 键保留）。"""
    db = temp_pg_db()
    _execute(
        db.dsn,
        "CREATE TABLE memory_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    )
    _execute(
        db.dsn,
        "INSERT INTO memory_meta (key, value) VALUES (%s, %s)",
        ("corpus_version", "5"),
    )
    _ensure_schema(db.dsn)

    meta = _fetchall(db.dsn, "SELECT key, value FROM memory_meta ORDER BY key")
    assert meta == [
        {"key": "corpus_version", "value": "5"},
        {"key": "schema_version", "value": "3"},
    ]
    _insert_page_row(db.dsn, page_id="meta-no-version", scope="user", book_id=None)
    row = _fetch_page_row_v3(db.dsn, "meta-no-version")
    assert row == {
        "id": "meta-no-version",
        "scope": "user",
        "book_id": None,
        "title": "标题",
        "summary": "摘要",
        "body_markdown": "正文",
        "origin": "auto",
        "status": "active",
        "version": 1,
        "created_at_ms": 1_000,
        "updated_at_ms": 2_000,
        "embedding_is_null": True,
        "embedding_version": 0,
        "importance": 3,
        "access_count": 0,
        "last_accessed_at_ms": None,
    }
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_evidence") == 0


# ---------------------------------------------------------------------------
# B. v1 → v2 迁移（核心）
# ---------------------------------------------------------------------------


def test_migration_v1_to_v2_preserves_data_applies_defaults_and_updates_constraints(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §2.3 v1→v2 迁移（旧数据与旧修订原样保留、新列默认 importance=3/access_count=0/last_accessed_at_ms NULL/embedding NULL/embedding_version=0、旧页仍合法、约束支持 dormant/system_review 并拒绝非法值、evidence 表建立）。"""
    db = temp_pg_db()
    seeded = _seed_legacy_v1_database(db)
    _ensure_schema(db.dsn)

    meta = _fetchall(db.dsn, "SELECT key, value FROM memory_meta ORDER BY key")
    assert meta == [
        {"key": "corpus_version", "value": "7"},
        {"key": "schema_version", "value": "3"},
    ]

    conversations = _fetchall(
        db.dsn,
        "SELECT id, session_id, seq, book_id, turn_index, role, kind, content, "
        "created_at_ms, memory_processed, embedding IS NULL AS embedding_is_null "
        "FROM memory_conversations",
    )
    assert conversations == [
        {
            "id": seeded["message_id"],
            "session_id": "s-old",
            "seq": 0,
            "book_id": "book-A",
            "turn_index": 1,
            "role": "user",
            "kind": "user",
            "content": "旧对话原话",
            "created_at_ms": 1_000,
            "memory_processed": 0,
            "embedding_is_null": True,
        }
    ]
    cursors = _fetchall(
        db.dsn,
        "SELECT session_id, last_seq, book_id, updated_at_ms FROM memory_ingest_cursors",
    )
    assert cursors == [
        {"session_id": "s-old", "last_seq": 0, "book_id": "book-A", "updated_at_ms": 1_000}
    ]

    assert _fetch_page_row_v3(db.dsn, _LEGACY_AUTO_ID) == {
        "id": _LEGACY_AUTO_ID,
        "scope": "book",
        "book_id": "book-A",
        "title": "旧自动页",
        "summary": "旧摘要",
        "body_markdown": "旧正文",
        "origin": "auto",
        "status": "active",
        "version": 1,
        "created_at_ms": 111,
        "updated_at_ms": 222,
        "embedding_is_null": True,
        "embedding_version": 0,
        "importance": 3,
        "access_count": 0,
        "last_accessed_at_ms": None,
    }
    assert _fetch_page_row_v3(db.dsn, _LEGACY_EXPLICIT_ID) == {
        "id": _LEGACY_EXPLICIT_ID,
        "scope": "user",
        "book_id": None,
        "title": "旧显式页",
        "summary": "旧显式摘要",
        "body_markdown": "旧显式正文",
        "origin": "explicit",
        "status": "active",
        "version": 1,
        "created_at_ms": 333,
        "updated_at_ms": 444,
        "embedding_is_null": True,
        "embedding_version": 0,
        "importance": 3,
        "access_count": 0,
        "last_accessed_at_ms": None,
    }
    assert _fetch_revisions(db.dsn, _LEGACY_AUTO_ID) == [_LEGACY_AUTO_REVISION]
    assert _fetch_revisions(db.dsn, _LEGACY_EXPLICIT_ID) == [_LEGACY_EXPLICIT_REVISION]
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_evidence") == 0
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_pages") == 2
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_revisions") == 2

    # 迁移后旧 status='active' 仍合法，且新约束接受 dormant / system_review
    _insert_page_row(
        db.dsn,
        page_id="post-migration-dormant",
        scope="book",
        book_id="book-A",
        status="dormant",
        version=2,
        importance=5,
        access_count=1,
        last_accessed_at_ms=555,
        updated_at_ms=2_000,
    )
    _insert_revision_row(
        db.dsn,
        page_id="post-migration-dormant",
        version=2,
        action="dormant",
        actor="system_review",
        snapshot_title="标题",
        snapshot_summary="摘要",
        snapshot_body="正文",
        reason="长期未复习自动休眠",
        created_at_ms=3_000,
    )
    _insert_revision_row(
        db.dsn,
        page_id="post-migration-dormant",
        version=3,
        action="revive",
        actor="system_review",
        snapshot_title="标题",
        snapshot_summary="摘要",
        snapshot_body="正文",
        reason=_AUTO_REVIVE_REASON,
        created_at_ms=4_000,
    )
    assert _fetch_page_row_v3(db.dsn, "post-migration-dormant") == {
        "id": "post-migration-dormant",
        "scope": "book",
        "book_id": "book-A",
        "title": "标题",
        "summary": "摘要",
        "body_markdown": "正文",
        "origin": "auto",
        "status": "dormant",
        "version": 2,
        "created_at_ms": 1_000,
        "updated_at_ms": 2_000,
        "embedding_is_null": True,
        "embedding_version": 0,
        "importance": 5,
        "access_count": 1,
        "last_accessed_at_ms": 555,
    }
    assert [r["action"] for r in _fetch_revisions(db.dsn, "post-migration-dormant")] == [
        "dormant",
        "revive",
    ]

    for bad_kwargs in (
        {"page_id": "post-bad-imp0", "importance": 0},
        {"page_id": "post-bad-imp6", "importance": 6},
        {"page_id": "post-bad-access", "access_count": -1},
        {"page_id": "post-bad-status", "status": "bad"},
    ):
        with pytest.raises(psycopg.errors.CheckViolation):
            _insert_page_row(db.dsn, scope="user", book_id=None, **bad_kwargs)

    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_revision_row(
            db.dsn,
            page_id=_LEGACY_AUTO_ID,
            version=9,
            action="archive",
            actor="system_review",
            created_at_ms=9_000,
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_revision_row(
            db.dsn,
            page_id=_LEGACY_AUTO_ID,
            version=10,
            action="create",
            actor="human",
            created_at_ms=9_001,
        )
    assert _count(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_wiki_revisions WHERE page_id = %s",
        (_LEGACY_AUTO_ID,),
    ) == 1


def test_migration_v1_to_v2_second_ensure_schema_is_idempotent(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §2.3(3/4) + docs/memory-admin-architecture.md §3（v1→v3 迁移后再次/重复调用 ensure_schema 幂等成功，版本 '3' 与数据、修订、meta 全部不变）。"""
    from bookfriend.novel_app.memory.db import ensure_schema

    db = temp_pg_db()
    _seed_legacy_v1_database(db)
    _ensure_schema(db.dsn)

    def _snapshot() -> dict[str, Any]:
        return {
            "meta": _fetchall(db.dsn, "SELECT key, value FROM memory_meta ORDER BY key"),
            "pages": _fetchall(
                db.dsn,
                "SELECT id, scope, book_id, title, summary, body_markdown, origin, "
                "status, version, created_at_ms, updated_at_ms, "
                "embedding IS NULL AS embedding_is_null, embedding_version, "
                "importance, access_count, last_accessed_at_ms "
                "FROM memory_wiki_pages ORDER BY id",
            ),
            "revisions": _fetchall(
                db.dsn,
                "SELECT page_id, version, action, actor, snapshot_title, "
                "snapshot_summary, snapshot_body, reason, created_at_ms "
                "FROM memory_wiki_revisions ORDER BY page_id, version",
            ),
            "conversations": _fetchall(
                db.dsn,
                "SELECT id, session_id, seq, content, memory_processed "
                "FROM memory_conversations ORDER BY id",
            ),
        }

    first = _snapshot()
    with psycopg.connect(db.dsn, row_factory=dict_row) as conn:
        ensure_schema(conn)
        ensure_schema(conn)
    second = _snapshot()

    assert second == first
    assert first["meta"] == [
        {"key": "corpus_version", "value": "7"},
        {"key": "schema_version", "value": "3"},
    ]
    assert [row["id"] for row in first["pages"]] == [
        _LEGACY_AUTO_ID,
        _LEGACY_EXPLICIT_ID,
    ]
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_evidence") == 0


def test_unsupported_schema_version_999_raises_config_error_without_mutating_schema(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §2.3(5)（schema_version='999' 时 ensure_schema 抛 MemoryConfigError 且 code=MEMORY_CONFIG_INVALID；不得迁移、改表、加列、建 evidence 表或清空既有数据）。"""
    from bookfriend.novel_app.memory.db import ensure_schema
    from bookfriend.novel_app.memory.repo import MemoryConfigError

    db = temp_pg_db()
    seeded = _seed_legacy_v1_database(db, schema_version="999")
    before_auto = _fetch_legacy_page_row(db.dsn, _LEGACY_AUTO_ID)
    before_explicit = _fetch_legacy_page_row(db.dsn, _LEGACY_EXPLICIT_ID)

    with pytest.raises(MemoryConfigError) as exc_info:
        with psycopg.connect(db.dsn, row_factory=dict_row) as conn:
            ensure_schema(conn)
    assert exc_info.value.code == "MEMORY_CONFIG_INVALID"
    assert str(exc_info.value) == "记忆库结构版本不受支持"

    meta = _fetchall(db.dsn, "SELECT key, value FROM memory_meta ORDER BY key")
    assert meta == [
        {"key": "corpus_version", "value": "7"},
        {"key": "schema_version", "value": "999"},
    ]
    assert _fetch_legacy_page_row(db.dsn, _LEGACY_AUTO_ID) == before_auto
    assert _fetch_legacy_page_row(db.dsn, _LEGACY_EXPLICIT_ID) == before_explicit
    assert _fetch_revisions(db.dsn, _LEGACY_AUTO_ID) == [_LEGACY_AUTO_REVISION]
    assert _fetch_revisions(db.dsn, _LEGACY_EXPLICIT_ID) == [_LEGACY_EXPLICIT_REVISION]
    conversations = _fetchall(
        db.dsn, "SELECT id, content FROM memory_conversations ORDER BY id"
    )
    assert conversations == [{"id": seeded["message_id"], "content": "旧对话原话"}]
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_ingest_cursors") == 1

    page_columns = {
        row["column_name"]
        for row in _fetchall(
            db.dsn,
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'memory_wiki_pages'",
        )
    }
    for forbidden in (
        "embedding",
        "embedding_version",
        "importance",
        "access_count",
        "last_accessed_at_ms",
    ):
        assert forbidden not in page_columns
    assert _fetchall(
        db.dsn, "SELECT to_regclass('public.memory_wiki_evidence') AS reg"
    ) == [{"reg": None}]


# ---------------------------------------------------------------------------
# C. 真实 PG 新仓储方法（PgMemoryRepo）
# ---------------------------------------------------------------------------


def test_fetch_pending_wiki_embeddings_filters_active_stale_orders_and_builds_text(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §3.2.1 fetch_pending_wiki_embeddings（仅 active 且 embedding 为空或 embedding_version<>version；按 updated_at_ms DESC,id ASC 取 limit；返回 (page_id, version, f"{title}\\n{summary}\\n{body}") 精确文本）。"""
    db = temp_pg_db()
    repo = _init_repo(db)
    _insert_page_row(
        db.dsn,
        page_id="fp-e",
        scope="book",
        book_id="book-A",
        title="标题戊",
        summary="摘要戊",
        body="正文戊",
        version=3,
        updated_at_ms=5_000,
        embedding=_vector_text(_basis_vector_1792(0)),
        embedding_version=1,
    )
    _insert_page_row(
        db.dsn,
        page_id="fp-a",
        scope="book",
        book_id="book-A",
        title="标题甲",
        summary="摘要甲",
        body="正文甲\n\n- 要点 100%",
        version=1,
        updated_at_ms=3_000,
    )
    _insert_page_row(
        db.dsn,
        page_id="fp-b",
        scope="user",
        book_id=None,
        title="标题乙",
        summary="摘要乙",
        body="正文乙",
        version=2,
        updated_at_ms=3_000,
    )
    _insert_page_row(
        db.dsn,
        page_id="fp-c",
        scope="user",
        book_id=None,
        title="标题丙",
        summary="摘要丙",
        body="正文丙",
        version=1,
        updated_at_ms=2_000,
    )
    _insert_page_row(
        db.dsn,
        page_id="fp-d",
        scope="book",
        book_id="book-A",
        title="标题丁",
        summary="摘要丁",
        body="正文丁",
        version=1,
        updated_at_ms=4_000,
        embedding=_vector_text(_basis_vector_1792(1)),
        embedding_version=1,
    )
    _insert_page_row(
        db.dsn,
        page_id="fp-f",
        scope="user",
        book_id=None,
        status="dormant",
        title="标题己",
        summary="摘要己",
        body="正文己",
        version=1,
        updated_at_ms=9_000,
    )
    _insert_page_row(
        db.dsn,
        page_id="fp-g",
        scope="book",
        book_id="book-A",
        status="retired",
        title="标题庚",
        summary="摘要庚",
        body="正文庚",
        version=1,
        updated_at_ms=9_500,
    )

    all_pending = repo.fetch_pending_wiki_embeddings(limit=10)
    assert all_pending == [
        ("fp-e", 3, "标题戊\n摘要戊\n正文戊"),
        ("fp-a", 1, "标题甲\n摘要甲\n正文甲\n\n- 要点 100%"),
        ("fp-b", 2, "标题乙\n摘要乙\n正文乙"),
        ("fp-c", 1, "标题丙\n摘要丙\n正文丙"),
    ]
    assert all(
        isinstance(item, tuple) and len(item) == 3 for item in all_pending
    )
    for page_id, version, text in all_pending:
        assert isinstance(page_id, str)
        assert isinstance(version, int) and not isinstance(version, bool)
        assert isinstance(text, str)

    assert repo.fetch_pending_wiki_embeddings(limit=2) == [
        ("fp-e", 3, "标题戊\n摘要戊\n正文戊"),
        ("fp-a", 1, "标题甲\n摘要甲\n正文甲\n\n- 要点 100%"),
    ]
    assert repo.fetch_pending_wiki_embeddings(limit=3) == [
        ("fp-e", 3, "标题戊\n摘要戊\n正文戊"),
        ("fp-a", 1, "标题甲\n摘要甲\n正文甲\n\n- 要点 100%"),
        ("fp-b", 2, "标题乙\n摘要乙\n正文乙"),
    ]


def test_save_wiki_embeddings_validates_dimension_atomically_writes_versions_and_skips_stale_or_inactive(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §3.2.2 save_wiki_embeddings（维度≠1792 抛 ValueError 且零写入；active 且向量未对齐时写入并返回行数；同版本重复/过期版本/非 active 跳过返回 0）。"""
    db = temp_pg_db()
    repo = _init_repo(db)
    _insert_page_row(
        db.dsn,
        page_id="sv-a",
        scope="book",
        book_id="book-A",
        version=1,
        updated_at_ms=1_000,
    )
    _insert_page_row(
        db.dsn,
        page_id="sv-b",
        scope="user",
        book_id=None,
        version=2,
        updated_at_ms=2_000,
    )
    _insert_page_row(
        db.dsn,
        page_id="sv-c",
        scope="user",
        book_id=None,
        status="dormant",
        version=1,
        updated_at_ms=3_000,
    )
    _insert_page_row(
        db.dsn,
        page_id="sv-d",
        scope="book",
        book_id="book-A",
        status="retired",
        version=1,
        updated_at_ms=4_000,
    )
    _insert_page_row(
        db.dsn,
        page_id="sv-e",
        scope="user",
        book_id=None,
        version=2,
        updated_at_ms=5_000,
        embedding=_vector_text(_basis_vector_1792(5)),
        embedding_version=2,
    )

    vec_a = _basis_vector_1792(0)
    vec_b = _basis_vector_1792(1)
    vec_c = _basis_vector_1792(2)
    vec_other = _basis_vector_1792(3)

    for bad_vector in ([0.0] * 1_791, [0.0] * 1_793, [0.1, 0.2, 0.3]):
        with pytest.raises(ValueError):
            repo.save_wiki_embeddings(
                items=[("sv-a", 1, vec_a), ("sv-b", 2, bad_vector)]
            )
        assert _embedding_state(db.dsn, "sv-a") == {
            "embedding_version": 0,
            "embedding_is_null": True,
        }
        assert _embedding_state(db.dsn, "sv-b") == {
            "embedding_version": 0,
            "embedding_is_null": True,
        }

    written = repo.save_wiki_embeddings(
        items=[
            ("sv-a", 1, vec_a),
            ("sv-b", 2, vec_b),
            ("sv-c", 1, vec_c),
            ("sv-d", 1, vec_c),
        ]
    )
    assert written == 2
    assert isinstance(written, int) and not isinstance(written, bool)
    assert _embedding_state(db.dsn, "sv-a") == {
        "embedding_version": 1,
        "embedding_is_null": False,
    }
    assert _embedding_state(db.dsn, "sv-b") == {
        "embedding_version": 2,
        "embedding_is_null": False,
    }
    assert _embedding_state(db.dsn, "sv-c") == {
        "embedding_version": 0,
        "embedding_is_null": True,
    }
    assert _embedding_state(db.dsn, "sv-d") == {
        "embedding_version": 0,
        "embedding_is_null": True,
    }
    assert _cosine_similarity(db.dsn, "sv-a", vec_a) == pytest.approx(1.0, abs=1e-6)
    assert _cosine_similarity(db.dsn, "sv-b", vec_b) == pytest.approx(1.0, abs=1e-6)

    # 同版本已一致：返回 0 且不改写向量
    again = repo.save_wiki_embeddings(items=[("sv-a", 1, vec_other)])
    assert again == 0
    assert _embedding_state(db.dsn, "sv-a") == {
        "embedding_version": 1,
        "embedding_is_null": False,
    }
    assert _cosine_similarity(db.dsn, "sv-a", vec_a) == pytest.approx(1.0, abs=1e-6)
    assert _cosine_similarity(db.dsn, "sv-a", vec_other) == pytest.approx(0.0, abs=1e-6)

    # 页面 version 递增后旧向量再次 pending，新版本写入成功返回 1
    _execute(
        db.dsn,
        "UPDATE memory_wiki_pages SET version = 2, updated_at_ms = 6_000 WHERE id = %s",
        ("sv-a",),
    )
    now_written = repo.save_wiki_embeddings(items=[("sv-a", 2, vec_c)])
    assert now_written == 1
    assert _embedding_state(db.dsn, "sv-a") == {
        "embedding_version": 2,
        "embedding_is_null": False,
    }
    assert _cosine_similarity(db.dsn, "sv-a", vec_c) == pytest.approx(1.0, abs=1e-6)

    # 过期 version 传入跳过返回 0
    stale = repo.save_wiki_embeddings(items=[("sv-a", 1, vec_a)])
    assert stale == 0
    assert _embedding_state(db.dsn, "sv-a") == {
        "embedding_version": 2,
        "embedding_is_null": False,
    }
    assert _cosine_similarity(db.dsn, "sv-a", vec_c) == pytest.approx(1.0, abs=1e-6)

    # dormant/retired 即使版本正确也无法写入
    inactive = repo.save_wiki_embeddings(
        items=[("sv-c", 1, vec_c), ("sv-d", 1, vec_c)]
    )
    assert inactive == 0
    assert _embedding_state(db.dsn, "sv-c") == {
        "embedding_version": 0,
        "embedding_is_null": True,
    }
    assert _embedding_state(db.dsn, "sv-d") == {
        "embedding_version": 0,
        "embedding_is_null": True,
    }

    # 同一调用中过期项跳过、有效项成功
    _execute(
        db.dsn,
        "UPDATE memory_wiki_pages SET version = 3, updated_at_ms = 7_000 WHERE id = %s",
        ("sv-b",),
    )
    mixed = repo.save_wiki_embeddings(
        items=[("sv-a", 1, vec_a), ("sv-b", 3, vec_other)]
    )
    assert mixed == 1
    assert _embedding_state(db.dsn, "sv-b") == {
        "embedding_version": 3,
        "embedding_is_null": False,
    }
    assert _cosine_similarity(db.dsn, "sv-b", vec_other) == pytest.approx(
        1.0, abs=1e-6
    )
    assert _embedding_state(db.dsn, "sv-a") == {
        "embedding_version": 2,
        "embedding_is_null": False,
    }
    assert _cosine_similarity(db.dsn, "sv-a", vec_c) == pytest.approx(1.0, abs=1e-6)


def test_search_vector_wiki_pages_scope_dormant_similarity_order_and_limits(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §3.2.3 search_vector_wiki_pages（仅 embedding 非空；context=user+当前书、user=仅 user、绝不返回他书；include_dormant 开关排除/包含 dormant 但始终排除 retired；余弦相似度降序同分 id ASC；limit 截断；返回 (WikiPage, similarity)）。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)
    vec0 = _basis_vector_1792(0)
    vec1 = _basis_vector_1792(1)
    oblique = _oblique_vector_1792()
    # 手算：查询 vec0 与 basis(0) 相似度 1.0；与 oblique [0.6,0.8,...] 相似度 0.6；
    # 与 basis(1) 相似度 0.0。
    fixtures = [
        ("u-1", "user", None, "active", 1_000, vec0, 3, 0, None),
        ("u-2", "user", None, "dormant", 2_000, oblique, 4, 1, 1_500),
        ("u-3", "user", None, "retired", 3_000, vec0, 3, 0, None),
        ("a-1", "book", "book-A", "active", 1_500, oblique, 2, 0, None),
        ("a-2", "book", "book-A", "active", 1_600, vec0, 5, 2, 1_234),
        ("a-3", "book", "book-A", "dormant", 2_500, vec1, 3, 4, 1_700),
        ("a-4", "book", "book-A", "retired", 3_500, vec0, 3, 0, None),
        ("a-5", "book", "book-A", "active", 1_700, None, 3, 0, None),
        ("b-1", "book", "book-B", "active", 4_000, vec0, 3, 0, None),
        ("b-2", "book", "book-B", "dormant", 4_100, vec0, 3, 0, None),
    ]
    for (
        page_id,
        scope,
        book_id,
        status,
        updated_at_ms,
        vector,
        importance,
        access_count,
        last_accessed_at_ms,
    ) in fixtures:
        _insert_page_row(
            db.dsn,
            page_id=page_id,
            scope=scope,
            book_id=book_id,
            status=status,
            updated_at_ms=updated_at_ms,
            embedding=None if vector is None else _vector_text(vector),
            importance=importance,
            access_count=access_count,
            last_accessed_at_ms=last_accessed_at_ms,
        )

    query_vector = vec0
    full = repo.search_vector_wiki_pages(
        query_vector=query_vector,
        current_book_id="book-A",
        scope="context",
        include_dormant=True,
        limit=10,
    )
    assert all(isinstance(hit, tuple) and len(hit) == 2 for hit in full)
    assert all(isinstance(hit[0], WikiPage) for hit in full)
    assert all(
        isinstance(hit[1], float) and not isinstance(hit[1], bool) for hit in full
    )
    assert [hit[0].id for hit in full] == ["a-2", "u-1", "a-1", "u-2", "a-3"]
    assert [hit[1] for hit in full] == pytest.approx(
        [1.0, 1.0, 0.6, 0.6, 0.0], abs=1e-6
    )
    by_id = {hit[0].id: hit[0] for hit in full}
    assert by_id["a-2"].scope == "book"
    assert by_id["a-2"].book_id == "book-A"
    assert by_id["a-2"].importance == 5
    assert by_id["a-2"].access_count == 2
    assert by_id["a-2"].last_accessed_at_ms == 1_234
    assert by_id["u-2"].scope == "user"
    assert by_id["u-2"].book_id is None
    assert by_id["u-2"].status == "dormant"
    assert by_id["a-3"].status == "dormant"

    active_only = repo.search_vector_wiki_pages(
        query_vector=query_vector,
        current_book_id="book-A",
        scope="context",
        include_dormant=False,
        limit=10,
    )
    assert [hit[0].id for hit in active_only] == ["a-2", "u-1", "a-1"]
    assert [hit[1] for hit in active_only] == pytest.approx(
        [1.0, 1.0, 0.6], abs=1e-6
    )

    no_book = repo.search_vector_wiki_pages(
        query_vector=query_vector,
        current_book_id=None,
        scope="context",
        include_dormant=True,
        limit=10,
    )
    assert [hit[0].id for hit in no_book] == ["u-1", "u-2"]
    assert [hit[1] for hit in no_book] == pytest.approx([1.0, 0.6], abs=1e-6)

    no_book_active = repo.search_vector_wiki_pages(
        query_vector=query_vector,
        current_book_id=None,
        scope="context",
        include_dormant=False,
        limit=10,
    )
    assert [hit[0].id for hit in no_book_active] == ["u-1"]

    user_scope = repo.search_vector_wiki_pages(
        query_vector=query_vector,
        current_book_id="book-A",
        scope="user",
        include_dormant=True,
        limit=10,
    )
    assert [hit[0].id for hit in user_scope] == ["u-1", "u-2"]
    assert all(hit[0].scope == "user" for hit in user_scope)

    user_scope_active = repo.search_vector_wiki_pages(
        query_vector=query_vector,
        current_book_id="book-A",
        scope="user",
        include_dormant=False,
        limit=10,
    )
    assert [hit[0].id for hit in user_scope_active] == ["u-1"]

    default_include_dormant = repo.search_vector_wiki_pages(
        query_vector=query_vector, current_book_id="book-A", limit=10
    )
    assert [hit[0].id for hit in default_include_dormant] == [
        "a-2",
        "u-1",
        "a-1",
        "u-2",
        "a-3",
    ]

    limited_two = repo.search_vector_wiki_pages(
        query_vector=query_vector,
        current_book_id="book-A",
        scope="context",
        include_dormant=True,
        limit=2,
    )
    assert [hit[0].id for hit in limited_two] == ["a-2", "u-1"]
    limited_three = repo.search_vector_wiki_pages(
        query_vector=query_vector,
        current_book_id="book-A",
        scope="context",
        include_dormant=True,
        limit=3,
    )
    assert [hit[0].id for hit in limited_three] == ["a-2", "u-1", "a-1"]

    for hits in (full, active_only, no_book, user_scope, default_include_dormant):
        hit_ids = [hit[0].id for hit in hits]
        assert "b-1" not in hit_ids
        assert "b-2" not in hit_ids
        assert "a-4" not in hit_ids
        assert "a-5" not in hit_ids
        assert "u-3" not in hit_ids


def test_search_vector_wiki_pages_rejects_invalid_scope_and_vector_length(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §3.2.3（query_vector 长度≠1792 抛 ValueError；scope 仅允许 context/user，其他抛 MemoryInvalidInputError code=MEMORY_INVALID_INPUT）。"""
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError

    db = temp_pg_db()
    repo = _init_repo(db)
    vec0 = _basis_vector_1792(0)

    with pytest.raises(ValueError):
        repo.search_vector_wiki_pages(
            query_vector=[0.0] * 1_791,
            current_book_id="book-A",
            scope="context",
            include_dormant=True,
            limit=5,
        )
    with pytest.raises(ValueError):
        repo.search_vector_wiki_pages(
            query_vector=[0.0] * 4,
            current_book_id="book-A",
            scope="user",
            include_dormant=True,
            limit=5,
        )
    for bad_scope in ("book", "all", "", "CONTEXT"):
        with pytest.raises(MemoryInvalidInputError) as exc_info:
            repo.search_vector_wiki_pages(
                query_vector=vec0,
                current_book_id="book-A",
                scope=bad_scope,
                include_dormant=True,
                limit=5,
            )
        assert exc_info.value.code == "MEMORY_INVALID_INPUT"

    assert (
        repo.search_vector_wiki_pages(
            query_vector=vec0,
            current_book_id="book-A",
            scope="context",
            include_dormant=True,
            limit=5,
        )
        == []
    )


def test_list_wiki_pages_for_scope_filters_status_scope_orders_and_rejects_invalid_scope(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §3.2.4 list_wiki_pages_for_scope（scope/status/include_dormant 过滤与 §3.2.3 一致且不含向量条件；updated_at_ms DESC,id ASC；scope 非法抛 MemoryInvalidInputError）。"""
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError, WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)
    fixtures = [
        ("ls-u1", "user", None, "active", 1_000, 3, 0, None),
        ("ls-u2", "user", None, "dormant", 2_000, 4, 2, 1_500),
        ("ls-u3", "user", None, "retired", 3_000, 3, 0, None),
        ("ls-a1", "book", "book-A", "active", 1_500, 5, 3, 777),
        ("ls-a2", "book", "book-A", "active", 1_500, 2, 0, None),
        ("ls-a3", "book", "book-A", "dormant", 2_500, 3, 1, 1_600),
        ("ls-a4", "book", "book-A", "retired", 3_500, 3, 0, None),
        ("ls-b1", "book", "book-B", "active", 4_000, 3, 0, None),
        ("ls-b2", "book", "book-B", "dormant", 4_500, 3, 0, None),
    ]
    for (
        page_id,
        scope,
        book_id,
        status,
        updated_at_ms,
        importance,
        access_count,
        last_accessed_at_ms,
    ) in fixtures:
        _insert_page_row(
            db.dsn,
            page_id=page_id,
            scope=scope,
            book_id=book_id,
            status=status,
            updated_at_ms=updated_at_ms,
            importance=importance,
            access_count=access_count,
            last_accessed_at_ms=last_accessed_at_ms,
        )

    default_context = repo.list_wiki_pages_for_scope(
        current_book_id="book-A", scope="context"
    )
    assert all(isinstance(page, WikiPage) for page in default_context)
    assert [page.id for page in default_context] == ["ls-a1", "ls-a2", "ls-u1"]
    assert all(page.status == "active" for page in default_context)
    first_page = default_context[0]
    assert first_page.importance == 5
    assert first_page.access_count == 3
    assert first_page.last_accessed_at_ms == 777
    assert first_page.book_id == "book-A"
    assert first_page.version == 1

    explicit_active = repo.list_wiki_pages_for_scope(
        current_book_id="book-A", scope="context", include_dormant=False
    )
    assert [page.id for page in explicit_active] == ["ls-a1", "ls-a2", "ls-u1"]

    with_dormant = repo.list_wiki_pages_for_scope(
        current_book_id="book-A", scope="context", include_dormant=True
    )
    assert [page.id for page in with_dormant] == [
        "ls-a3",
        "ls-u2",
        "ls-a1",
        "ls-a2",
        "ls-u1",
    ]
    assert {page.status for page in with_dormant} == {"active", "dormant"}
    assert "ls-a4" not in [page.id for page in with_dormant]
    assert "ls-b1" not in [page.id for page in with_dormant]
    assert "ls-b2" not in [page.id for page in with_dormant]

    no_book = repo.list_wiki_pages_for_scope(
        current_book_id=None, scope="context", include_dormant=False
    )
    assert [page.id for page in no_book] == ["ls-u1"]
    no_book_with_dormant = repo.list_wiki_pages_for_scope(
        current_book_id=None, scope="context", include_dormant=True
    )
    assert [page.id for page in no_book_with_dormant] == ["ls-u2", "ls-u1"]

    user_scope = repo.list_wiki_pages_for_scope(
        current_book_id="book-A", scope="user", include_dormant=False
    )
    assert [page.id for page in user_scope] == ["ls-u1"]
    user_scope_with_dormant = repo.list_wiki_pages_for_scope(
        current_book_id="book-A", scope="user", include_dormant=True
    )
    assert [page.id for page in user_scope_with_dormant] == ["ls-u2", "ls-u1"]

    with pytest.raises(MemoryInvalidInputError) as exc_info:
        repo.list_wiki_pages_for_scope(
            current_book_id="book-A", scope="bad", include_dormant=False
        )
    assert exc_info.value.code == "MEMORY_INVALID_INPUT"


def test_touch_page_access_updates_only_active_and_keeps_version_and_revisions(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §3.2.5 touch_page_access（仅 active 页原子 access_count+1、last_accessed_at_ms=now_ms；version/updated_at_ms 不变、不写 revision；dormant/retired/不存在返回 False 且行不变）。"""
    db = temp_pg_db()
    repo = _init_repo(db)
    _insert_page_row(
        db.dsn,
        page_id="ta-active",
        scope="book",
        book_id="book-A",
        status="active",
        version=1,
        created_at_ms=1_000,
        updated_at_ms=2_000,
        importance=3,
        access_count=0,
        last_accessed_at_ms=None,
    )
    _insert_page_row(
        db.dsn,
        page_id="ta-explicit",
        scope="user",
        book_id=None,
        origin="explicit",
        status="active",
        version=1,
        created_at_ms=1_000,
        updated_at_ms=2_000,
    )
    _insert_page_row(
        db.dsn,
        page_id="ta-dormant",
        scope="user",
        book_id=None,
        status="dormant",
        version=2,
        created_at_ms=1_000,
        updated_at_ms=3_000,
    )
    _insert_page_row(
        db.dsn,
        page_id="ta-retired",
        scope="book",
        book_id="book-A",
        status="retired",
        version=2,
        created_at_ms=1_000,
        updated_at_ms=4_000,
    )
    before = {
        page_id: _fetch_page_row_v3(db.dsn, page_id)
        for page_id in ("ta-active", "ta-explicit", "ta-dormant", "ta-retired")
    }

    assert repo.touch_page_access(page_id="ta-active", now_ms=5_000) is True
    after_first = _fetch_page_row_v3(db.dsn, "ta-active")
    assert after_first == {
        **before["ta-active"],
        "access_count": 1,
        "last_accessed_at_ms": 5_000,
    }
    assert after_first["version"] == 1
    assert after_first["updated_at_ms"] == 2_000

    assert repo.touch_page_access(page_id="ta-active", now_ms=6_000) is True
    after_second = _fetch_page_row_v3(db.dsn, "ta-active")
    assert after_second == {
        **before["ta-active"],
        "access_count": 2,
        "last_accessed_at_ms": 6_000,
    }
    assert after_second["version"] == 1
    assert after_second["updated_at_ms"] == 2_000

    assert repo.touch_page_access(page_id="ta-explicit", now_ms=7_000) is True
    assert _fetch_page_row_v3(db.dsn, "ta-explicit") == {
        **before["ta-explicit"],
        "access_count": 1,
        "last_accessed_at_ms": 7_000,
    }

    assert repo.touch_page_access(page_id="ta-dormant", now_ms=8_000) is False
    assert _fetch_page_row_v3(db.dsn, "ta-dormant") == before["ta-dormant"]
    assert repo.touch_page_access(page_id="ta-retired", now_ms=8_000) is False
    assert _fetch_page_row_v3(db.dsn, "ta-retired") == before["ta-retired"]
    assert repo.touch_page_access(page_id="ta-missing", now_ms=8_000) is False
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_pages") == 4
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_revisions") == 0


def test_mark_page_dormant_updates_auto_page_writes_system_review_revision_and_preserves_fields(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §3.2.6 mark_page_dormant（active auto 页→dormant、version+1、updated_at_ms=now_ms；写 action='dormant'/actor='system_review'/快照更新前正文/reason/created_at_ms=now_ms 的修订；其余字段保留）。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)
    _insert_page_row(
        db.dsn,
        page_id="md-auto",
        scope="book",
        book_id="book-A",
        title="手动页",
        summary="手动摘要",
        body="## 正文\n- 原样",
        origin="auto",
        status="active",
        version=1,
        created_at_ms=100,
        updated_at_ms=200,
        importance=4,
        access_count=2,
        last_accessed_at_ms=150,
    )
    _insert_revision_row(
        db.dsn,
        page_id="md-auto",
        version=1,
        action="create",
        actor="b_auto",
        snapshot_title="手动页",
        snapshot_summary="手动摘要",
        snapshot_body="## 正文\n- 原样",
        reason="",
        created_at_ms=100,
    )

    reason = "长期未复习自动休眠（重要度 4，强度 0.21）"
    updated = repo.mark_page_dormant(
        page_id="md-auto", expected_version=1, now_ms=9_000, reason=reason
    )
    assert isinstance(updated, WikiPage)
    assert updated == WikiPage(
        id="md-auto",
        scope="book",
        book_id="book-A",
        title="手动页",
        summary="手动摘要",
        body_markdown="## 正文\n- 原样",
        origin="auto",
        status="dormant",
        version=2,
        created_at_ms=100,
        updated_at_ms=9_000,
        importance=4,
        access_count=2,
        last_accessed_at_ms=150,
    )
    assert _fetch_page_row_v3(db.dsn, "md-auto") == {
        "id": "md-auto",
        "scope": "book",
        "book_id": "book-A",
        "title": "手动页",
        "summary": "手动摘要",
        "body_markdown": "## 正文\n- 原样",
        "origin": "auto",
        "status": "dormant",
        "version": 2,
        "created_at_ms": 100,
        "updated_at_ms": 9_000,
        "embedding_is_null": True,
        "embedding_version": 0,
        "importance": 4,
        "access_count": 2,
        "last_accessed_at_ms": 150,
    }
    assert _fetch_revisions(db.dsn, "md-auto") == [
        {
            "page_id": "md-auto",
            "version": 1,
            "action": "create",
            "actor": "b_auto",
            "snapshot_title": "手动页",
            "snapshot_summary": "手动摘要",
            "snapshot_body": "## 正文\n- 原样",
            "reason": "",
            "created_at_ms": 100,
        },
        {
            "page_id": "md-auto",
            "version": 2,
            "action": "dormant",
            "actor": "system_review",
            "snapshot_title": "手动页",
            "snapshot_summary": "手动摘要",
            "snapshot_body": "## 正文\n- 原样",
            "reason": reason,
            "created_at_ms": 9_000,
        },
    ]


def test_mark_page_dormant_protects_explicit_and_rolls_back_conflicts(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §3.2.6 mark_page_dormant（explicit 页抛 MemoryRepoProtectedError；版本过期/dormant/retired/不存在抛 MemoryRepoConflictError；整事务回滚无修订/行变化）。"""
    from bookfriend.novel_app.memory.repo import (
        MemoryRepoConflictError,
        MemoryRepoProtectedError,
    )

    db = temp_pg_db()
    repo = _init_repo(db)
    _insert_page_row(
        db.dsn,
        page_id="md-explicit",
        scope="user",
        book_id=None,
        origin="explicit",
        status="active",
        version=1,
        created_at_ms=100,
        updated_at_ms=200,
        importance=5,
    )
    _insert_revision_row(
        db.dsn,
        page_id="md-explicit",
        version=1,
        action="create",
        actor="explicit_tool",
        reason="",
        created_at_ms=100,
    )
    _insert_page_row(
        db.dsn,
        page_id="md-stale",
        scope="user",
        book_id=None,
        origin="auto",
        status="active",
        version=2,
        created_at_ms=100,
        updated_at_ms=200,
    )
    _insert_page_row(
        db.dsn,
        page_id="md-dormant",
        scope="user",
        book_id=None,
        origin="auto",
        status="dormant",
        version=3,
        created_at_ms=100,
        updated_at_ms=300,
    )
    _insert_page_row(
        db.dsn,
        page_id="md-retired",
        scope="user",
        book_id=None,
        origin="auto",
        status="retired",
        version=2,
        created_at_ms=100,
        updated_at_ms=400,
    )
    before = {
        page_id: _fetch_page_row_v3(db.dsn, page_id)
        for page_id in ("md-explicit", "md-stale", "md-dormant", "md-retired")
    }
    revisions_before = _fetchall(
        db.dsn,
        "SELECT page_id, version, action, actor, reason FROM memory_wiki_revisions "
        "ORDER BY page_id, version",
    )

    with pytest.raises(MemoryRepoProtectedError) as protected_exc:
        repo.mark_page_dormant(
            page_id="md-explicit", expected_version=1, now_ms=9_000, reason="不应生效"
        )
    assert protected_exc.value.code == "MEMORY_CONFLICT"

    with pytest.raises(MemoryRepoConflictError) as stale_exc:
        repo.mark_page_dormant(
            page_id="md-stale", expected_version=1, now_ms=9_000, reason="版本过期"
        )
    assert not isinstance(stale_exc.value, MemoryRepoProtectedError)

    for page_id, expected_version in (
        ("md-dormant", 3),
        ("md-retired", 2),
        ("md-missing", 1),
    ):
        with pytest.raises(MemoryRepoConflictError) as exc_info:
            repo.mark_page_dormant(
                page_id=page_id,
                expected_version=expected_version,
                now_ms=9_000,
                reason="非法目标",
            )
        assert not isinstance(exc_info.value, MemoryRepoProtectedError)

    for page_id in ("md-explicit", "md-stale", "md-dormant", "md-retired"):
        assert _fetch_page_row_v3(db.dsn, page_id) == before[page_id]
    assert (
        _fetchall(
            db.dsn,
            "SELECT page_id, version, action, actor, reason FROM memory_wiki_revisions "
            "ORDER BY page_id, version",
        )
        == revisions_before
    )
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_pages") == 4
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_revisions") == 1


def test_revive_page_reactivates_dormant_updates_access_and_writes_revision(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §3.2.7 revive_page（dormant auto 页→active、version+1、updated_at_ms=now_ms、access_count+1、last_accessed_at_ms=now_ms；写 revive/system_review/“检索命中自动唤醒”/当前正文快照修订）。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)
    _insert_page_row(
        db.dsn,
        page_id="rv-dormant",
        scope="book",
        book_id="book-A",
        title="休眠页",
        summary="休眠摘要",
        body="休眠正文",
        origin="auto",
        status="dormant",
        version=2,
        created_at_ms=100,
        updated_at_ms=200,
        importance=4,
        access_count=3,
        last_accessed_at_ms=150,
    )
    _insert_revision_row(
        db.dsn,
        page_id="rv-dormant",
        version=2,
        action="dormant",
        actor="system_review",
        snapshot_title="休眠页",
        snapshot_summary="休眠摘要",
        snapshot_body="休眠正文",
        reason="旧休眠原因",
        created_at_ms=200,
    )

    revived = repo.revive_page(page_id="rv-dormant", now_ms=9_000)
    assert isinstance(revived, WikiPage)
    assert revived == WikiPage(
        id="rv-dormant",
        scope="book",
        book_id="book-A",
        title="休眠页",
        summary="休眠摘要",
        body_markdown="休眠正文",
        origin="auto",
        status="active",
        version=3,
        created_at_ms=100,
        updated_at_ms=9_000,
        importance=4,
        access_count=4,
        last_accessed_at_ms=9_000,
    )
    assert _fetch_page_row_v3(db.dsn, "rv-dormant") == {
        "id": "rv-dormant",
        "scope": "book",
        "book_id": "book-A",
        "title": "休眠页",
        "summary": "休眠摘要",
        "body_markdown": "休眠正文",
        "origin": "auto",
        "status": "active",
        "version": 3,
        "created_at_ms": 100,
        "updated_at_ms": 9_000,
        "embedding_is_null": True,
        "embedding_version": 0,
        "importance": 4,
        "access_count": 4,
        "last_accessed_at_ms": 9_000,
    }
    assert _fetch_revisions(db.dsn, "rv-dormant") == [
        {
            "page_id": "rv-dormant",
            "version": 2,
            "action": "dormant",
            "actor": "system_review",
            "snapshot_title": "休眠页",
            "snapshot_summary": "休眠摘要",
            "snapshot_body": "休眠正文",
            "reason": "旧休眠原因",
            "created_at_ms": 200,
        },
        {
            "page_id": "rv-dormant",
            "version": 3,
            "action": "revive",
            "actor": "system_review",
            "snapshot_title": "休眠页",
            "snapshot_summary": "休眠摘要",
            "snapshot_body": "休眠正文",
            "reason": _AUTO_REVIVE_REASON,
            "created_at_ms": 9_000,
        },
    ]


def test_revive_page_is_idempotent_on_active_and_conflicts_on_retired_explicit_or_missing(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §3.2.7 revive_page（active 页返回原页且不写修订/不加访问；retired 与 dormant explicit 抛 MemoryRepoConflictError；不存在抛 MemoryPageNotFoundError code=MEMORY_PAGE_NOT_FOUND）。"""
    from bookfriend.novel_app.memory.repo import (
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
        WikiPage,
    )

    db = temp_pg_db()
    repo = _init_repo(db)
    _insert_page_row(
        db.dsn,
        page_id="rv-active",
        scope="book",
        book_id="book-A",
        title="活跃页",
        summary="活跃摘要",
        body="活跃正文",
        origin="auto",
        status="active",
        version=1,
        created_at_ms=100,
        updated_at_ms=300,
        importance=3,
        access_count=2,
        last_accessed_at_ms=250,
    )
    _insert_revision_row(
        db.dsn,
        page_id="rv-active",
        version=1,
        action="create",
        actor="b_auto",
        snapshot_title="活跃页",
        snapshot_summary="活跃摘要",
        snapshot_body="活跃正文",
        reason="",
        created_at_ms=100,
    )
    _insert_page_row(
        db.dsn,
        page_id="rv-retired",
        scope="user",
        book_id=None,
        origin="auto",
        status="retired",
        version=2,
        created_at_ms=100,
        updated_at_ms=400,
    )
    _insert_page_row(
        db.dsn,
        page_id="rv-explicit-dormant",
        scope="user",
        book_id=None,
        origin="explicit",
        status="dormant",
        version=2,
        created_at_ms=100,
        updated_at_ms=500,
    )
    _insert_revision_row(
        db.dsn,
        page_id="rv-explicit-dormant",
        version=2,
        action="dormant",
        actor="system_review",
        snapshot_title="标题",
        snapshot_summary="摘要",
        snapshot_body="正文",
        reason="",
        created_at_ms=500,
    )
    before_active = _fetch_page_row_v3(db.dsn, "rv-active")
    before_retired = _fetch_page_row_v3(db.dsn, "rv-retired")
    before_explicit_dormant = _fetch_page_row_v3(db.dsn, "rv-explicit-dormant")

    active_again = repo.revive_page(page_id="rv-active", now_ms=9_500)
    assert isinstance(active_again, WikiPage)
    assert active_again == WikiPage(
        id="rv-active",
        scope="book",
        book_id="book-A",
        title="活跃页",
        summary="活跃摘要",
        body_markdown="活跃正文",
        origin="auto",
        status="active",
        version=1,
        created_at_ms=100,
        updated_at_ms=300,
        importance=3,
        access_count=2,
        last_accessed_at_ms=250,
    )
    assert _fetch_page_row_v3(db.dsn, "rv-active") == before_active
    assert _fetch_revisions(db.dsn, "rv-active") == [
        {
            "page_id": "rv-active",
            "version": 1,
            "action": "create",
            "actor": "b_auto",
            "snapshot_title": "活跃页",
            "snapshot_summary": "活跃摘要",
            "snapshot_body": "活跃正文",
            "reason": "",
            "created_at_ms": 100,
        }
    ]

    with pytest.raises(MemoryRepoConflictError) as retired_exc:
        repo.revive_page(page_id="rv-retired", now_ms=9_500)
    assert retired_exc.value.code == "MEMORY_CONFLICT"
    assert _fetch_page_row_v3(db.dsn, "rv-retired") == before_retired

    with pytest.raises(MemoryRepoConflictError):
        repo.revive_page(page_id="rv-explicit-dormant", now_ms=9_500)
    assert (
        _fetch_page_row_v3(db.dsn, "rv-explicit-dormant") == before_explicit_dormant
    )

    with pytest.raises(MemoryPageNotFoundError) as missing_exc:
        repo.revive_page(page_id="rv-missing", now_ms=9_500)
    assert missing_exc.value.code == "MEMORY_PAGE_NOT_FOUND"

    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_pages") == 3
    assert _fetch_revisions(db.dsn, "rv-retired") == []
    assert _fetch_revisions(db.dsn, "rv-explicit-dormant") == [
        {
            "page_id": "rv-explicit-dormant",
            "version": 2,
            "action": "dormant",
            "actor": "system_review",
            "snapshot_title": "标题",
            "snapshot_summary": "摘要",
            "snapshot_body": "正文",
            "reason": "",
            "created_at_ms": 500,
        }
    ]


def test_list_page_evidence_orders_filters_and_returns_empty_for_missing_page(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §3.2.8 list_page_evidence（返回 MemoryEvidence 全字段；按 version DESC,message_id ASC；version 过滤与页过滤；不存在 page 返回 []）。"""
    from bookfriend.novel_app.memory.repo import MemoryEvidence

    db = temp_pg_db()
    repo = _init_repo(db)
    msg1 = _insert_message_row(
        db.dsn, session_id="s-ev", seq=0, book_id="book-A", content="原话一"
    )
    msg2 = _insert_message_row(
        db.dsn,
        session_id="s-ev",
        seq=1,
        book_id="book-A",
        content="原话二",
        role="assistant",
        kind="reply",
    )
    msg3 = _insert_message_row(
        db.dsn, session_id="s-ev", seq=2, book_id="book-A", content="原话三"
    )
    _insert_page_row(db.dsn, page_id="ev-page", scope="book", book_id="book-A")
    _insert_page_row(db.dsn, page_id="ev-other", scope="user", book_id=None)
    _insert_evidence_row(
        db.dsn,
        page_id="ev-page",
        version=1,
        message_id=msg2,
        quote="q-v1-m2",
        created_at_ms=1_001,
    )
    _insert_evidence_row(
        db.dsn,
        page_id="ev-page",
        version=1,
        message_id=msg1,
        quote="q-v1-m1",
        created_at_ms=1_002,
    )
    _insert_evidence_row(
        db.dsn,
        page_id="ev-page",
        version=2,
        message_id=msg3,
        quote="q-v2-m3",
        created_at_ms=2_001,
    )
    _insert_evidence_row(
        db.dsn,
        page_id="ev-page",
        version=2,
        message_id=msg1,
        quote="q-v2-m1",
        created_at_ms=2_002,
    )
    _insert_evidence_row(
        db.dsn,
        page_id="ev-other",
        version=1,
        message_id=msg1,
        quote="q-other",
        created_at_ms=3_001,
    )

    all_items = repo.list_page_evidence(page_id="ev-page")
    assert len(all_items) == 4
    assert all(isinstance(item, MemoryEvidence) for item in all_items)
    assert [
        (
            item.page_id,
            item.version,
            item.message_id,
            item.quote,
            item.created_at_ms,
        )
        for item in all_items
    ] == [
        ("ev-page", 2, msg1, "q-v2-m1", 2_002),
        ("ev-page", 2, msg3, "q-v2-m3", 2_001),
        ("ev-page", 1, msg1, "q-v1-m1", 1_002),
        ("ev-page", 1, msg2, "q-v1-m2", 1_001),
    ]

    v2_items = repo.list_page_evidence(page_id="ev-page", version=2)
    assert [(item.version, item.message_id, item.quote) for item in v2_items] == [
        (2, msg1, "q-v2-m1"),
        (2, msg3, "q-v2-m3"),
    ]
    v1_items = repo.list_page_evidence(page_id="ev-page", version=1)
    assert [(item.version, item.message_id, item.quote) for item in v1_items] == [
        (1, msg1, "q-v1-m1"),
        (1, msg2, "q-v1-m2"),
    ]
    assert repo.list_page_evidence(page_id="ev-page", version=3) == []
    assert repo.list_page_evidence(page_id="no-such-page") == []


# ---------------------------------------------------------------------------
# D. apply_extraction_result 证据与 importance（真实 PG）
# ---------------------------------------------------------------------------


def test_apply_extraction_create_and_update_store_evidence_quotes_importance_and_versions(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §2.2/§3.3（create/update 的 evidence 与 importance 同事务落库；quote 去空白截断 200 加 …；created_at_ms=now_ms；旧版本证据保留；list_page_evidence 版本过滤与排序）。"""
    from bookfriend.novel_app.memory.repo import MemoryEvidence, WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)

    content_user = "  读者原话：郭靖并不笨" + "甲" * 300 + "USER-TAIL  "
    content_reply = "书友回答：" + "乙" * 300 + "REPLY-TAIL"
    content_progress = "过程播报：" + "丙" * 260 + "PROGRESS-TAIL"
    content_update = "更新依据：" + "丁" * 260 + "UPDATE-TAIL"

    turn1 = _seed_turn(
        db,
        repo,
        session_id="s-ev",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[
            ("user", content_user),
            ("reply", content_reply),
            ("progress", content_progress),
        ],
        now_ms=1_000,
    )
    id_user, id_reply, id_progress = turn1
    turn2 = _seed_turn(
        db,
        repo,
        session_id="s-ev",
        book_id="book-A",
        turn_index=2,
        start_seq=3,
        items=[("user", content_update)],
        now_ms=2_000,
    )
    (id_update,) = turn2

    expected_user_quote = _expected_evidence_quote(content_user)
    expected_reply_quote = _expected_evidence_quote(content_reply)
    expected_update_quote = _expected_evidence_quote(content_update)
    assert len(expected_user_quote) == 201
    assert expected_user_quote.endswith("…")
    assert expected_user_quote.startswith("读者原话：郭靖并不笨")
    assert len(expected_reply_quote) == 201
    assert expected_reply_quote.endswith("…")
    assert len(expected_update_quote) == 201
    assert expected_update_quote.endswith("…")

    created = _apply(
        repo,
        [
            _operation(
                "create",
                scope="book",
                book_id="book-A",
                title="郭靖",
                summary="侠义",
                body_markdown="## 郭靖\n\n- 忠厚",
                evidence_message_ids=(id_reply, id_user),
                importance=5,
            )
        ],
        message_ids_to_mark=[id_user, id_reply, id_progress],
        now_ms=1_000_000,
    )
    assert len(created) == 1
    page = created[0]
    assert isinstance(page, WikiPage)
    assert page.version == 1
    assert page.importance == 5
    assert page.access_count == 0
    assert page.last_accessed_at_ms is None
    assert page.status == "active"
    assert page.origin == "auto"
    assert _fetch_page_row_v3(db.dsn, page.id) == {
        "id": page.id,
        "scope": "book",
        "book_id": "book-A",
        "title": "郭靖",
        "summary": "侠义",
        "body_markdown": "## 郭靖\n\n- 忠厚",
        "origin": "auto",
        "status": "active",
        "version": 1,
        "created_at_ms": 1_000_000,
        "updated_at_ms": 1_000_000,
        "embedding_is_null": True,
        "embedding_version": 0,
        "importance": 5,
        "access_count": 0,
        "last_accessed_at_ms": None,
    }

    v1_evidence = repo.list_page_evidence(page_id=page.id, version=1)
    assert len(v1_evidence) == 2
    assert all(isinstance(item, MemoryEvidence) for item in v1_evidence)
    assert [
        (
            item.page_id,
            item.version,
            item.message_id,
            item.quote,
            item.created_at_ms,
        )
        for item in v1_evidence
    ] == [
        (page.id, 1, id_user, expected_user_quote, 1_000_000),
        (page.id, 1, id_reply, expected_reply_quote, 1_000_000),
    ]
    assert repo.list_page_evidence(page_id=page.id) == v1_evidence
    assert (
        _count(
            db.dsn,
            "SELECT COUNT(*) AS total FROM memory_wiki_evidence WHERE page_id = %s",
            (page.id,),
        )
        == 2
    )

    updated = _apply(
        repo,
        [
            _operation(
                "update",
                scope="book",
                book_id="book-A",
                target_page_id=page.id,
                title="郭靖（补充）",
                summary="侠义与质朴",
                body_markdown="## 郭靖\n\n- 补充",
                evidence_message_ids=(id_update,),
                importance=2,
            )
        ],
        expected_versions={page.id: 1},
        message_ids_to_mark=[id_update],
        now_ms=2_000_000,
    )
    assert len(updated) == 1
    updated_page = updated[0]
    assert isinstance(updated_page, WikiPage)
    assert updated_page.id == page.id
    assert updated_page.version == 2
    assert updated_page.importance == 2
    assert updated_page.title == "郭靖（补充）"
    assert updated_page.created_at_ms == 1_000_000
    assert updated_page.updated_at_ms == 2_000_000

    assert repo.list_page_evidence(page_id=page.id, version=1) == v1_evidence
    v2_evidence = repo.list_page_evidence(page_id=page.id, version=2)
    assert [
        (item.version, item.message_id, item.quote, item.created_at_ms)
        for item in v2_evidence
    ] == [(2, id_update, expected_update_quote, 2_000_000)]
    all_evidence = repo.list_page_evidence(page_id=page.id)
    assert [(item.version, item.message_id) for item in all_evidence] == [
        (2, id_update),
        (1, id_user),
        (1, id_reply),
    ]
    assert (
        _count(
            db.dsn,
            "SELECT COUNT(*) AS total FROM memory_wiki_evidence WHERE page_id = %s",
            (page.id,),
        )
        == 3
    )
    assert (
        _count(
            db.dsn,
            "SELECT COUNT(*) AS total FROM memory_wiki_revisions WHERE page_id = %s",
            (page.id,),
        )
        == 2
    )
    assert _processed_by_id(db.dsn) == {
        id_user: 1,
        id_reply: 1,
        id_progress: 1,
        id_update: 1,
    }


def test_apply_extraction_missing_evidence_message_rolls_back_whole_batch(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §3.3（evidence_message_ids 含不存在 message 抛 MemoryRepoConflictError code=MEMORY_CONFLICT，整批回滚：页/修订/证据/消息 processed 均不变）。"""
    from bookfriend.novel_app.memory.repo import MemoryRepoConflictError

    db = temp_pg_db()
    repo = _init_repo(db)
    turn1 = _seed_turn(
        db,
        repo,
        session_id="s-rb",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "第一条原话"), ("reply", "第一条回答")],
        now_ms=1_000,
    )
    m1, m2 = turn1

    baseline = _apply(
        repo,
        [
            _operation(
                "create",
                scope="book",
                book_id="book-A",
                title="基线页",
                summary="基线摘要",
                body_markdown="基线正文",
                evidence_message_ids=(m1,),
                importance=4,
            )
        ],
        message_ids_to_mark=[],
        now_ms=1_000_000,
    )
    assert len(baseline) == 1
    page = baseline[0]
    baseline_row = _fetch_page_row_v3(db.dsn, page.id)
    assert baseline_row == {
        "id": page.id,
        "scope": "book",
        "book_id": "book-A",
        "title": "基线页",
        "summary": "基线摘要",
        "body_markdown": "基线正文",
        "origin": "auto",
        "status": "active",
        "version": 1,
        "created_at_ms": 1_000_000,
        "updated_at_ms": 1_000_000,
        "embedding_is_null": True,
        "embedding_version": 0,
        "importance": 4,
        "access_count": 0,
        "last_accessed_at_ms": None,
    }
    baseline_revisions = _fetch_revisions(db.dsn, page.id)
    baseline_evidence = _fetch_evidence_rows(db.dsn, page.id)
    assert [(r["version"], r["action"]) for r in baseline_revisions] == [
        (1, "create")
    ]
    assert baseline_evidence == [
        {
            "page_id": page.id,
            "version": 1,
            "message_id": m1,
            "quote": "第一条原话",
            "created_at_ms": 1_000_000,
        }
    ]
    missing_id = max(m1, m2) + 1_000_000

    # 批内前一条 update 的证据合法、后一条 create 证据引用缺失消息 → 整批回滚
    with pytest.raises(MemoryRepoConflictError) as exc_info:
        _apply(
            repo,
            [
                _operation(
                    "update",
                    scope="book",
                    book_id="book-A",
                    target_page_id=page.id,
                    title="不应落库标题",
                    summary="不应落库摘要",
                    body_markdown="不应落库正文",
                    evidence_message_ids=(m2,),
                    importance=1,
                ),
                _operation(
                    "create",
                    scope="book",
                    book_id="book-A",
                    title="带缺失证据的新页",
                    summary="摘要",
                    body_markdown="正文",
                    evidence_message_ids=(missing_id,),
                    importance=5,
                ),
            ],
            expected_versions={page.id: 1},
            message_ids_to_mark=[m1, m2],
            now_ms=5_000_000,
        )
    assert exc_info.value.code == "MEMORY_CONFLICT"
    assert _fetch_page_row_v3(db.dsn, page.id) == baseline_row
    assert _fetch_revisions(db.dsn, page.id) == baseline_revisions
    assert _fetch_evidence_rows(db.dsn, page.id) == baseline_evidence
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_pages") == 1
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_revisions") == 1
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_evidence") == 1
    assert _processed_by_id(db.dsn) == {m1: 0, m2: 0}

    # 单条 update 引用缺失 message 同样整批回滚
    with pytest.raises(MemoryRepoConflictError):
        _apply(
            repo,
            [
                _operation(
                    "update",
                    scope="book",
                    book_id="book-A",
                    target_page_id=page.id,
                    title="再次失败",
                    summary="摘要",
                    body_markdown="正文",
                    evidence_message_ids=(missing_id,),
                )
            ],
            expected_versions={page.id: 1},
            message_ids_to_mark=[m1],
            now_ms=6_000_000,
        )
    assert _fetch_page_row_v3(db.dsn, page.id) == baseline_row
    assert _fetch_revisions(db.dsn, page.id) == baseline_revisions
    assert _fetch_evidence_rows(db.dsn, page.id) == baseline_evidence
    assert _processed_by_id(db.dsn) == {m1: 0, m2: 0}

    # 单条 create 引用缺失 message：不建页、不写修订/证据、不翻消息
    with pytest.raises(MemoryRepoConflictError):
        _apply(
            repo,
            [
                _operation(
                    "create",
                    scope="book",
                    book_id="book-A",
                    title="缺失证据页",
                    summary="摘要",
                    body_markdown="正文",
                    evidence_message_ids=(missing_id,),
                )
            ],
            message_ids_to_mark=[m1, m2],
            now_ms=7_000_000,
        )
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_pages") == 1
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_revisions") == 1
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_evidence") == 1
    assert _processed_by_id(db.dsn) == {m1: 0, m2: 0}


def test_apply_extraction_without_evidence_and_duplicate_evidence_ids_are_compatible(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §2.2/§3.3（空 evidence 的 create/update 兼容成功且不写证据；缺省 importance create 默认 3、update 为空保持原值；重复 evidence id 去重保序不触发唯一冲突）。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)
    m1, m2, m3 = _seed_turn(
        db,
        repo,
        session_id="s-ne",
        book_id="book-B",
        turn_index=1,
        start_seq=0,
        items=[("user", "消息一"), ("reply", "消息二"), ("progress", "消息三")],
        now_ms=1_000,
    )

    default_created = _apply(
        repo,
        [
            _operation(
                "create",
                scope="user",
                book_id=None,
                title="无证据默认页",
                summary="默认摘要",
                body_markdown="默认正文",
            )
        ],
        message_ids_to_mark=[m1],
        now_ms=1_000_000,
    )
    assert len(default_created) == 1
    default_page = default_created[0]
    assert isinstance(default_page, WikiPage)
    assert default_page.version == 1
    assert default_page.importance == 3
    assert default_page.access_count == 0
    assert default_page.last_accessed_at_ms is None
    assert repo.list_page_evidence(page_id=default_page.id) == []
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_evidence") == 0

    dedup_created = _apply(
        repo,
        [
            _operation(
                "create",
                scope="user",
                book_id=None,
                title="重复证据页",
                summary="摘要",
                body_markdown="正文",
                evidence_message_ids=(m3, m3, m2, m3),
                importance=1,
            )
        ],
        message_ids_to_mark=[m2],
        now_ms=2_000_000,
    )
    assert len(dedup_created) == 1
    dedup_page = dedup_created[0]
    assert dedup_page.importance == 1
    dedup_evidence = repo.list_page_evidence(page_id=dedup_page.id)
    assert [
        (item.version, item.message_id, item.quote, item.created_at_ms)
        for item in dedup_evidence
    ] == [
        (1, m2, "消息二", 2_000_000),
        (1, m3, "消息三", 2_000_000),
    ]
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_evidence") == 2

    updated = _apply(
        repo,
        [
            _operation(
                "update",
                scope="user",
                book_id=None,
                target_page_id=default_page.id,
                title="更新无证据",
                summary="新摘要",
                body_markdown="新正文",
                evidence_message_ids=(),
                importance=None,
            )
        ],
        expected_versions={default_page.id: 1},
        message_ids_to_mark=[],
        now_ms=3_000_000,
    )
    assert len(updated) == 1
    updated_page = updated[0]
    assert isinstance(updated_page, WikiPage)
    assert updated_page.id == default_page.id
    assert updated_page.version == 2
    assert updated_page.importance == 3
    assert updated_page.title == "更新无证据"
    assert updated_page.updated_at_ms == 3_000_000
    assert repo.list_page_evidence(page_id=default_page.id) == []
    assert (
        _count(
            db.dsn,
            "SELECT COUNT(*) AS total FROM memory_wiki_evidence WHERE page_id = %s",
            (default_page.id,),
        )
        == 0
    )
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_evidence") == 2
    assert _processed_by_id(db.dsn) == {m1: 1, m2: 1, m3: 0}


def test_apply_extraction_retire_with_evidence_keeps_body_snapshot_and_importance_explicit_has_no_evidence(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §2.2/§3.3（retire 带 evidence 时 quote 入库、修订快照当前正文与 reason、不改变 importance；explicit_upsert 新建/更新均不产生证据）。"""
    db = temp_pg_db()
    repo = _init_repo(db)
    create_content = "  " + "原话" * 120 + "  "
    (id_create_msg,) = _seed_turn(
        db,
        repo,
        session_id="s-rt",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", create_content)],
        now_ms=1_000,
    )
    created = _apply(
        repo,
        [
            _operation(
                "create",
                scope="book",
                book_id="book-A",
                title="将废止页",
                summary="旧摘要",
                body_markdown="将废止正文",
                evidence_message_ids=(id_create_msg,),
                importance=4,
            )
        ],
        message_ids_to_mark=[id_create_msg],
        now_ms=1_000_000,
    )
    assert len(created) == 1
    page = created[0]
    assert page.importance == 4

    (id_retire_msg,) = _seed_turn(
        db,
        repo,
        session_id="s-rt",
        book_id="book-A",
        turn_index=2,
        start_seq=1,
        items=[("user", "  废止依据原话  ")],
        now_ms=2_000,
    )
    retired = _apply(
        repo,
        [
            _operation(
                "retire",
                scope="book",
                book_id="book-A",
                target_page_id=page.id,
                reason="读者已澄清",
                evidence_message_ids=(id_retire_msg,),
                importance=1,
            )
        ],
        expected_versions={page.id: 1},
        message_ids_to_mark=[id_retire_msg],
        now_ms=2_000_000,
    )
    assert len(retired) == 1
    retired_page = retired[0]
    assert retired_page.id == page.id
    assert retired_page.status == "retired"
    assert retired_page.version == 2
    assert retired_page.importance == 4
    assert retired_page.title == "将废止页"
    assert retired_page.summary == "旧摘要"
    assert retired_page.body_markdown == "将废止正文"
    assert retired_page.updated_at_ms == 2_000_000
    assert _fetch_page_row_v3(db.dsn, page.id) == {
        "id": page.id,
        "scope": "book",
        "book_id": "book-A",
        "title": "将废止页",
        "summary": "旧摘要",
        "body_markdown": "将废止正文",
        "origin": "auto",
        "status": "retired",
        "version": 2,
        "created_at_ms": 1_000_000,
        "updated_at_ms": 2_000_000,
        "embedding_is_null": True,
        "embedding_version": 0,
        "importance": 4,
        "access_count": 0,
        "last_accessed_at_ms": None,
    }
    revisions = _fetch_revisions(db.dsn, page.id)
    assert len(revisions) == 2
    assert revisions[1] == {
        "page_id": page.id,
        "version": 2,
        "action": "retire",
        "actor": "b_auto",
        "snapshot_title": "将废止页",
        "snapshot_summary": "旧摘要",
        "snapshot_body": "将废止正文",
        "reason": "读者已澄清",
        "created_at_ms": 2_000_000,
    }
    evidence = repo.list_page_evidence(page_id=page.id)
    assert [
        (item.version, item.message_id, item.quote, item.created_at_ms)
        for item in evidence
    ] == [
        (2, id_retire_msg, "废止依据原话", 2_000_000),
        (1, id_create_msg, "原话" * 100 + "…", 1_000_000),
    ]

    explicit_page, created_flag = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="显式页",
        summary="显式摘要",
        body_markdown="显式正文",
        now_ms=3_000_000,
    )
    assert created_flag is True
    explicit_updated, updated_flag = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="显式页",
        summary="显式摘要二",
        body_markdown="显式正文二",
        now_ms=4_000_000,
    )
    assert updated_flag is False
    assert explicit_updated.id == explicit_page.id
    assert explicit_page.importance == 3
    assert explicit_page.access_count == 0
    assert explicit_page.last_accessed_at_ms is None
    assert repo.list_page_evidence(page_id=explicit_page.id) == []
    assert (
        _count(
            db.dsn,
            "SELECT COUNT(*) AS total FROM memory_wiki_evidence WHERE page_id = %s",
            (explicit_page.id,),
        )
        == 0
    )
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_evidence") == 2


# ---------------------------------------------------------------------------
# E. 迁移后真实数据操作 smoke
# ---------------------------------------------------------------------------


def test_migrated_v1_auto_page_is_listable_embeddable_searchable_and_dormant_lifecycle(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §2.3 + §8 迁移后真实数据 smoke（旧 auto 页默认 importance=3/无向量可被 list_wiki_pages_for_scope 查到、可 save_wiki_embeddings 补向量并被 search_vector_wiki_pages 搜到、可 mark_page_dormant 与 revive_page）。"""
    from bookfriend.novel_app.memory.pg_repo import PgMemoryRepo

    db = temp_pg_db()
    _seed_legacy_v1_database(db)
    _ensure_schema(db.dsn)
    repo = PgMemoryRepo(db.settings)

    listed = repo.list_wiki_pages_for_scope(
        current_book_id="book-A", scope="context"
    )
    assert [page.id for page in listed] == [_LEGACY_EXPLICIT_ID, _LEGACY_AUTO_ID]
    auto_page = listed[1]
    assert auto_page.origin == "auto"
    assert auto_page.status == "active"
    assert auto_page.version == 1
    assert auto_page.importance == 3
    assert auto_page.access_count == 0
    assert auto_page.last_accessed_at_ms is None
    assert auto_page.title == "旧自动页"
    assert auto_page.body_markdown == "旧正文"

    vec_auto = _basis_vector_1792(0)
    vec_explicit = _oblique_vector_1792()
    written = repo.save_wiki_embeddings(
        items=[
            (_LEGACY_AUTO_ID, 1, vec_auto),
            (_LEGACY_EXPLICIT_ID, 1, vec_explicit),
        ]
    )
    assert written == 2
    assert repo.fetch_pending_wiki_embeddings(limit=10) == []

    hits = repo.search_vector_wiki_pages(
        query_vector=vec_auto,
        current_book_id="book-A",
        scope="context",
        include_dormant=False,
        limit=10,
    )
    assert [hit[0].id for hit in hits] == [_LEGACY_AUTO_ID, _LEGACY_EXPLICIT_ID]
    assert [hit[1] for hit in hits] == pytest.approx([1.0, 0.6], abs=1e-6)

    dormant = repo.mark_page_dormant(
        page_id=_LEGACY_AUTO_ID,
        expected_version=1,
        now_ms=9_000,
        reason="长期未复习自动休眠（重要度 3，强度 0.10）",
    )
    assert dormant.status == "dormant"
    assert dormant.version == 2
    assert dormant.importance == 3
    assert dormant.updated_at_ms == 9_000

    hits_active_only = repo.search_vector_wiki_pages(
        query_vector=vec_auto,
        current_book_id="book-A",
        scope="context",
        include_dormant=False,
        limit=10,
    )
    assert [hit[0].id for hit in hits_active_only] == [_LEGACY_EXPLICIT_ID]
    hits_with_dormant = repo.search_vector_wiki_pages(
        query_vector=vec_auto,
        current_book_id="book-A",
        scope="context",
        include_dormant=True,
        limit=10,
    )
    assert [hit[0].id for hit in hits_with_dormant] == [
        _LEGACY_AUTO_ID,
        _LEGACY_EXPLICIT_ID,
    ]
    assert [h[1] for h in hits_with_dormant] == pytest.approx([1.0, 0.6], abs=1e-6)

    revived = repo.revive_page(page_id=_LEGACY_AUTO_ID, now_ms=10_000)
    assert revived.status == "active"
    assert revived.version == 3
    assert revived.access_count == 1
    assert revived.last_accessed_at_ms == 10_000
    assert revived.updated_at_ms == 10_000
    assert revived.importance == 3

    listed_after = repo.list_wiki_pages_for_scope(
        current_book_id="book-A", scope="context"
    )
    assert [page.id for page in listed_after] == [
        _LEGACY_AUTO_ID,
        _LEGACY_EXPLICIT_ID,
    ]
    pending_after = repo.fetch_pending_wiki_embeddings(limit=10)
    assert pending_after == [(_LEGACY_AUTO_ID, 3, "旧自动页\n旧摘要\n旧正文")]


def test_migrated_v1_explicit_page_is_listable_embeddable_searchable_and_dormancy_protected(
    temp_pg_db: Callable[[], Any],
) -> None:
    """V3 锚点：docs/memory-architecture-v3.md §2.3 + §8 迁移后真实数据 smoke（旧 explicit 页可列出、可补向量并搜到，但 mark_page_dormant 抛 MemoryRepoProtectedError 且行与修订不变）。"""
    from bookfriend.novel_app.memory.pg_repo import PgMemoryRepo
    from bookfriend.novel_app.memory.repo import MemoryRepoProtectedError

    db = temp_pg_db()
    _seed_legacy_v1_database(db)
    _ensure_schema(db.dsn)
    repo = PgMemoryRepo(db.settings)

    listed = repo.list_wiki_pages_for_scope(current_book_id=None, scope="context")
    assert [page.id for page in listed] == [_LEGACY_EXPLICIT_ID]
    explicit_page = listed[0]
    assert explicit_page.origin == "explicit"
    assert explicit_page.importance == 3
    assert explicit_page.book_id is None
    assert explicit_page.access_count == 0
    assert explicit_page.last_accessed_at_ms is None

    vec = _basis_vector_1792(0)
    assert repo.save_wiki_embeddings(items=[(_LEGACY_EXPLICIT_ID, 1, vec)]) == 1
    hits = repo.search_vector_wiki_pages(
        query_vector=vec,
        current_book_id="book-A",
        scope="user",
        include_dormant=True,
        limit=10,
    )
    assert [hit[0].id for hit in hits] == [_LEGACY_EXPLICIT_ID]
    assert hits[0][1] == pytest.approx(1.0, abs=1e-6)

    before_row = _fetch_page_row_v3(db.dsn, _LEGACY_EXPLICIT_ID)
    before_revisions = _fetch_revisions(db.dsn, _LEGACY_EXPLICIT_ID)
    with pytest.raises(MemoryRepoProtectedError) as exc_info:
        repo.mark_page_dormant(
            page_id=_LEGACY_EXPLICIT_ID,
            expected_version=1,
            now_ms=9_000,
            reason="不应休眠显式页",
        )
    assert exc_info.value.code == "MEMORY_CONFLICT"
    assert _fetch_page_row_v3(db.dsn, _LEGACY_EXPLICIT_ID) == before_row
    assert _fetch_revisions(db.dsn, _LEGACY_EXPLICIT_ID) == before_revisions
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_pages") == 2
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_revisions") == 2
