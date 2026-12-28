"""Real PostgreSQL acceptance contracts for the memory admin system (Schema v3).

Contract anchors:
- docs/memory-admin-architecture.md §3 Schema v3 与迁移（schema_version='3'、
  memory_wiki_revisions.actor 扩为含 memory_admin）
- docs/memory-admin-architecture.md §5.2 新增 MemoryRepo admin_* 方法语义
- docs/memory-admin-architecture.md §8 独立验收锚点（真实 PG 验收）

Hard rules:
- Only public interfaces (memory.db / memory.repo / memory.pg_repo) and isolated
  temporary databases created by the `temp_pg_db` fixture are used.
- Expected values are independent literals; production constants are never imported
  as expected values.
- No skips / xfails / weak assertions; rollback paths assert concrete exception class,
  error code and unchanged on-disk state.
- Module top-level imports only stdlib, pytest and psycopg; production modules are
  imported inside test/helper functions so missing contracts fail tests, not collection.
"""

from __future__ import annotations

from typing import Any, Callable

import psycopg
import pytest
from psycopg.rows import dict_row

_EMBEDDING_DIM = 1792
_REQUIRED_TABLES = {
    "memory_meta",
    "memory_conversations",
    "memory_wiki_pages",
    "memory_wiki_revisions",
    "memory_ingest_cursors",
    "memory_batches_state",
    "memory_wiki_evidence",
}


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


# ---------------------------------------------------------------------------
# 向量辅助（维度 1792 独立字面量）
# ---------------------------------------------------------------------------


def _basis_vector_1792(index: int) -> list[float]:
    values = [0.0] * _EMBEDDING_DIM
    values[index] = 1.0
    return values


def _vector_text(values: list[float]) -> str:
    return "[" + ",".join(f"{float(value):.7f}" for value in values) + "]"


def _cosine_similarity(dsn: str, page_id: str, query_vector: list[float]) -> float:
    rows = _fetchall(
        dsn,
        "SELECT (1 - (embedding <=> %s::vector))::float8 AS similarity "
        "FROM memory_wiki_pages WHERE id = %s",
        (_vector_text(query_vector), page_id),
    )
    return float(rows[0]["similarity"])


# ---------------------------------------------------------------------------
# 行插入 / 查询辅助
# ---------------------------------------------------------------------------


def _insert_messages(
    dsn: str,
    count: int,
    *,
    session_id: str = "s-admin",
    book_id: str = "book-A",
    content: str = "原话",
) -> list[int]:
    ids: list[int] = []
    for seq in range(count):
        rows = _fetchall(
            dsn,
            "INSERT INTO memory_conversations "
            "(session_id, seq, book_id, turn_index, role, kind, content, "
            "created_at_ms, memory_processed) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (session_id, seq, book_id, 1, "user", "user", f"{content}{seq}", 1_000, 0),
        )
        ids.append(int(rows[0]["id"]))
    return ids


def _insert_page(
    dsn: str,
    *,
    page_id: str,
    scope: str,
    book_id: str | None,
    title: str = "标题",
    summary: str = "摘要",
    body_markdown: str = "正文",
    origin: str = "auto",
    status: str = "active",
    version: int = 1,
    created_at_ms: int = 1_000,
    updated_at_ms: int = 2_000,
    importance: int = 3,
    access_count: int = 0,
    last_accessed_at_ms: int | None = None,
    embedding: str | None = None,
    embedding_version: int = 0,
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
            body_markdown,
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


def _insert_revision(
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


def _insert_evidence(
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


_PAGE_ROW_COLUMNS = (
    "id, scope, book_id, title, summary, body_markdown, origin, status, version, "
    "created_at_ms, updated_at_ms, importance, access_count, last_accessed_at_ms"
)


def _fetch_page_row(dsn: str, page_id: str) -> dict[str, Any] | None:
    rows = _fetchall(
        dsn,
        f"SELECT {_PAGE_ROW_COLUMNS} FROM memory_wiki_pages WHERE id = %s",
        (page_id,),
    )
    return rows[0] if rows else None


def _as_page_dict(page: Any) -> dict[str, Any]:
    return {
        "id": page.id,
        "scope": page.scope,
        "book_id": page.book_id,
        "title": page.title,
        "summary": page.summary,
        "body_markdown": page.body_markdown,
        "origin": page.origin,
        "status": page.status,
        "version": page.version,
        "created_at_ms": page.created_at_ms,
        "updated_at_ms": page.updated_at_ms,
        "importance": page.importance,
        "access_count": page.access_count,
        "last_accessed_at_ms": page.last_accessed_at_ms,
    }


def _fetch_revisions(dsn: str, page_id: str) -> list[dict[str, Any]]:
    return _fetchall(
        dsn,
        "SELECT page_id, version, action, actor, snapshot_title, snapshot_summary, "
        "snapshot_body, reason, created_at_ms FROM memory_wiki_revisions "
        "WHERE page_id = %s ORDER BY version ASC, id ASC",
        (page_id,),
    )


def _fetch_evidence(
    dsn: str,
    page_id: str,
    version: int | None = None,
    *,
    order_by_id: bool = False,
) -> list[dict[str, Any]]:
    sql = (
        "SELECT page_id, version, message_id, quote, created_at_ms "
        "FROM memory_wiki_evidence WHERE page_id = %s"
    )
    params: list[Any] = [page_id]
    if version is not None:
        sql += " AND version = %s"
        params.append(version)
    if order_by_id:
        sql += " ORDER BY id ASC"
    else:
        sql += " ORDER BY version ASC, message_id ASC, id ASC"
    return _fetchall(dsn, sql, tuple(params))


def _db_snapshot(dsn: str) -> dict[str, Any]:
    return {
        "pages": _fetchall(
            dsn,
            "SELECT id, scope, book_id, title, summary, body_markdown, origin, status, "
            "version, created_at_ms, updated_at_ms, importance, access_count, "
            "last_accessed_at_ms, embedding IS NULL AS embedding_is_null, "
            "embedding_version FROM memory_wiki_pages ORDER BY id",
        ),
        "revisions": _fetchall(
            dsn,
            "SELECT id, page_id, version, action, actor, snapshot_title, "
            "snapshot_summary, snapshot_body, reason, created_at_ms "
            "FROM memory_wiki_revisions ORDER BY id",
        ),
        "evidence": _fetchall(
            dsn,
            "SELECT id, page_id, version, message_id, quote, created_at_ms "
            "FROM memory_wiki_evidence ORDER BY id",
        ),
    }


def _schema_snapshot(dsn: str) -> dict[str, Any]:
    return {
        "tables": _fetchall(
            dsn,
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' ORDER BY table_name",
        ),
        "columns": _fetchall(
            dsn,
            "SELECT table_name, column_name, data_type, udt_name, is_nullable, "
            "character_maximum_length, numeric_precision, numeric_scale, column_default "
            "FROM information_schema.columns WHERE table_schema = 'public' "
            "ORDER BY table_name, ordinal_position",
        ),
        "constraints": _fetchall(
            dsn,
            "SELECT c.relname AS table_name, con.conname AS constraint_name, "
            "con.contype AS constraint_type, pg_get_constraintdef(con.oid) AS definition "
            "FROM pg_constraint con "
            "JOIN pg_class c ON c.oid = con.conrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' ORDER BY c.relname, con.conname",
        ),
        "indexes": _fetchall(
            dsn,
            "SELECT tablename, indexname, indexdef FROM pg_indexes "
            "WHERE schemaname = 'public' ORDER BY tablename, indexname",
        ),
    }


def _data_snapshot(dsn: str, *, include_meta: bool = True) -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        "pages": _fetchall(
            dsn,
            "SELECT id, scope, book_id, title, summary, body_markdown, origin, status, "
            "version, created_at_ms, updated_at_ms, importance, access_count, "
            "last_accessed_at_ms, embedding IS NULL AS embedding_is_null, "
            "embedding_version FROM memory_wiki_pages ORDER BY id",
        ),
        "revisions": _fetchall(
            dsn,
            "SELECT id, page_id, version, action, actor, snapshot_title, "
            "snapshot_summary, snapshot_body, reason, created_at_ms "
            "FROM memory_wiki_revisions ORDER BY id",
        ),
        "evidence": _fetchall(
            dsn,
            "SELECT id, page_id, version, message_id, quote, created_at_ms "
            "FROM memory_wiki_evidence ORDER BY id",
        ),
        "conversations": _fetchall(
            dsn,
            "SELECT id, session_id, seq, book_id, turn_index, role, kind, content, "
            "created_at_ms, memory_processed, embedding IS NULL AS embedding_is_null "
            "FROM memory_conversations ORDER BY id",
        ),
        "cursors": _fetchall(
            dsn,
            "SELECT session_id, last_seq, book_id, updated_at_ms "
            "FROM memory_ingest_cursors ORDER BY session_id",
        ),
        "batches": _fetchall(
            dsn,
            "SELECT state_key, payload, updated_at_ms FROM memory_batches_state "
            "ORDER BY state_key",
        ),
    }
    if include_meta:
        snapshot["meta"] = _fetchall(
            dsn, "SELECT key, value FROM memory_meta ORDER BY key"
        )
    return snapshot


# ---------------------------------------------------------------------------
# 冻结的 V2（schema_version='2'）与 V1（schema_version='1'）旧 DDL 字面量：
# 仅作迁移测试 fixture，独立抄录自改造前 schema，禁止 import 生产 DDL 字符串。
# ---------------------------------------------------------------------------

_V2_SCHEMA_DDL: tuple[str, ...] = (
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
    CREATE TABLE IF NOT EXISTS memory_wiki_pages (
        id TEXT PRIMARY KEY,
        scope TEXT NOT NULL CHECK (scope IN ('user', 'book')),
        book_id TEXT,
        title TEXT NOT NULL,
        summary TEXT NOT NULL,
        body_markdown TEXT NOT NULL,
        origin TEXT NOT NULL DEFAULT 'auto' CHECK (origin IN ('auto', 'explicit')),
        status TEXT NOT NULL DEFAULT 'active'
            CHECK (status IN ('active', 'dormant', 'retired')),
        version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
        created_at_ms BIGINT NOT NULL,
        updated_at_ms BIGINT NOT NULL,
        embedding vector(1792),
        embedding_version INTEGER NOT NULL DEFAULT 0 CHECK (embedding_version >= 0),
        importance SMALLINT NOT NULL DEFAULT 3 CHECK (importance BETWEEN 1 AND 5),
        access_count INTEGER NOT NULL DEFAULT 0 CHECK (access_count >= 0),
        last_accessed_at_ms BIGINT,
        CONSTRAINT memory_wiki_scope_book_check CHECK (
            (scope = 'user' AND book_id IS NULL)
            OR (scope = 'book' AND book_id IS NOT NULL)
        )
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS memory_wiki_revisions (
        id BIGSERIAL PRIMARY KEY,
        page_id TEXT NOT NULL REFERENCES memory_wiki_pages(id) ON DELETE RESTRICT,
        version INTEGER NOT NULL,
        action TEXT NOT NULL
            CHECK (action IN ('create', 'update', 'retire', 'dormant', 'revive')),
        actor TEXT NOT NULL
            CHECK (actor IN ('b_auto', 'explicit_tool', 'system_review')),
        snapshot_title TEXT NOT NULL,
        snapshot_summary TEXT NOT NULL,
        snapshot_body TEXT NOT NULL,
        reason TEXT NOT NULL DEFAULT '',
        created_at_ms BIGINT NOT NULL
    )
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
    """
    CREATE TABLE IF NOT EXISTS memory_wiki_evidence (
        id BIGSERIAL PRIMARY KEY,
        page_id TEXT NOT NULL REFERENCES memory_wiki_pages(id) ON DELETE NO ACTION,
        version INTEGER NOT NULL CHECK (version >= 1),
        message_id BIGINT NOT NULL REFERENCES memory_conversations(id) ON DELETE NO ACTION,
        quote TEXT NOT NULL,
        created_at_ms BIGINT NOT NULL,
        UNIQUE (page_id, version, message_id)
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
    CREATE INDEX IF NOT EXISTS idx_memory_wiki_active_scope
        ON memory_wiki_pages (scope, book_id, updated_at_ms DESC, id ASC)
        WHERE status = 'active'
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_wiki_embedding_hnsw
        ON memory_wiki_pages USING hnsw (embedding vector_cosine_ops)
        WITH (m = 16, ef_construction = 200)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_wiki_embed_pending
        ON memory_wiki_pages (status, embedding_version, version, id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_revisions_page
        ON memory_wiki_revisions (page_id, version DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_evidence_page_version
        ON memory_wiki_evidence (page_id, version DESC, message_id ASC)
    """,
)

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


_V2_BOOK_ACTIVE_ID = "v2-book-active"
_V2_USER_DORMANT_ID = "v2-user-dormant"
_V1_AUTO_ID = "legacy-auto-page"
_V1_EXPLICIT_ID = "legacy-explicit-page"


def _seed_v2_database(db: Any, *, schema_version: str = "2") -> dict[str, Any]:
    with psycopg.connect(db.dsn, autocommit=False) as conn:
        for statement in _V2_SCHEMA_DDL:
            conn.execute(statement)
        conn.execute(
            "INSERT INTO memory_meta (key, value) VALUES (%s, %s)",
            ("schema_version", schema_version),
        )
        conn.execute(
            "INSERT INTO memory_meta (key, value) VALUES (%s, %s)",
            ("corpus_version", "11"),
        )
        msg1 = conn.execute(
            "INSERT INTO memory_conversations "
            "(session_id, seq, book_id, turn_index, role, kind, content, "
            "created_at_ms, memory_processed) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            ("s-v2-old", 0, "book-A", 1, "user", "user", "旧对话原话一", 1_000, 0),
        ).fetchone()[0]
        msg2 = conn.execute(
            "INSERT INTO memory_conversations "
            "(session_id, seq, book_id, turn_index, role, kind, content, "
            "created_at_ms, memory_processed) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            ("s-v2-old", 1, "book-A", 1, "assistant", "reply", "旧对话原话二", 1_001, 0),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO memory_ingest_cursors "
            "(session_id, last_seq, book_id, updated_at_ms) "
            "VALUES (%s, %s, %s, %s)",
            ("s-v2-old", 1, "book-A", 2_222),
        )
        conn.execute(
            "INSERT INTO memory_batches_state (state_key, payload, updated_at_ms) "
            "VALUES (%s, %s::jsonb, %s)",
            ("cooldown", '{"until_ms": 12345, "last_error": "旧冷却"}', 2_222),
        )
        conn.execute(
            "INSERT INTO memory_wiki_pages "
            "(id, scope, book_id, title, summary, body_markdown, origin, status, "
            "version, created_at_ms, updated_at_ms, embedding, embedding_version, "
            "importance, access_count, last_accessed_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector, %s, %s, %s, %s)",
            (
                _V2_BOOK_ACTIVE_ID,
                "book",
                "book-A",
                "旧书页",
                "旧书摘要",
                "旧书正文",
                "auto",
                "active",
                3,
                111,
                222,
                _vector_text(_basis_vector_1792(0)),
                3,
                4,
                2,
                777,
            ),
        )
        conn.execute(
            "INSERT INTO memory_wiki_pages "
            "(id, scope, book_id, title, summary, body_markdown, origin, status, "
            "version, created_at_ms, updated_at_ms, embedding, embedding_version, "
            "importance, access_count, last_accessed_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector, %s, %s, %s, %s)",
            (
                _V2_USER_DORMANT_ID,
                "user",
                None,
                "旧用户休眠页",
                "旧用户摘要",
                "旧用户正文",
                "explicit",
                "dormant",
                2,
                333,
                444,
                None,
                0,
                5,
                1,
                888,
            ),
        )
        conn.execute(
            "INSERT INTO memory_wiki_revisions "
            "(page_id, version, action, actor, snapshot_title, snapshot_summary, "
            "snapshot_body, reason, created_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (_V2_BOOK_ACTIVE_ID, 1, "create", "b_auto", "旧书首版", "旧书摘要", "旧书正文", "", 101),
        )
        conn.execute(
            "INSERT INTO memory_wiki_revisions "
            "(page_id, version, action, actor, snapshot_title, snapshot_summary, "
            "snapshot_body, reason, created_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (_V2_BOOK_ACTIVE_ID, 2, "update", "explicit_tool", "旧书页", "旧书摘要", "旧书正文", "读者更正", 202),
        )
        conn.execute(
            "INSERT INTO memory_wiki_revisions "
            "(page_id, version, action, actor, snapshot_title, snapshot_summary, "
            "snapshot_body, reason, created_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (_V2_BOOK_ACTIVE_ID, 3, "update", "system_review", "旧书页", "旧书摘要", "旧书正文", "系统整理", 303),
        )
        conn.execute(
            "INSERT INTO memory_wiki_revisions "
            "(page_id, version, action, actor, snapshot_title, snapshot_summary, "
            "snapshot_body, reason, created_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (_V2_USER_DORMANT_ID, 1, "create", "explicit_tool", "旧用户休眠页", "旧用户摘要", "旧用户正文", "", 331),
        )
        conn.execute(
            "INSERT INTO memory_wiki_revisions "
            "(page_id, version, action, actor, snapshot_title, snapshot_summary, "
            "snapshot_body, reason, created_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (_V2_USER_DORMANT_ID, 2, "dormant", "system_review", "旧用户休眠页", "旧用户摘要", "旧用户正文", "长期未复习自动休眠", 441),
        )
        conn.execute(
            "INSERT INTO memory_wiki_evidence "
            "(page_id, version, message_id, quote, created_at_ms) "
            "VALUES (%s, %s, %s, %s, %s)",
            (_V2_BOOK_ACTIVE_ID, 3, msg2, "v2旧证据二", 2_001),
        )
        conn.execute(
            "INSERT INTO memory_wiki_evidence "
            "(page_id, version, message_id, quote, created_at_ms) "
            "VALUES (%s, %s, %s, %s, %s)",
            (_V2_BOOK_ACTIVE_ID, 3, msg1, "v2旧证据一", 2_000),
        )
        conn.execute(
            "INSERT INTO memory_wiki_evidence "
            "(page_id, version, message_id, quote, created_at_ms) "
            "VALUES (%s, %s, %s, %s, %s)",
            (_V2_USER_DORMANT_ID, 2, msg2, "v2旧休眠证据", 3_001),
        )
        conn.commit()
    return {
        "message_ids": [int(msg1), int(msg2)],
        "book_page_id": _V2_BOOK_ACTIVE_ID,
        "user_page_id": _V2_USER_DORMANT_ID,
    }


def _seed_v1_database(db: Any, *, schema_version: str = "1") -> dict[str, Any]:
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
        conn.execute(
            "INSERT INTO memory_batches_state (state_key, payload, updated_at_ms) "
            "VALUES (%s, %s::jsonb, %s)",
            ("cooldown", '{"until_ms": 54321, "last_error": "v1冷却"}', 1_500),
        )
        msg_id = conn.execute(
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
                _V1_AUTO_ID,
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
                _V1_EXPLICIT_ID,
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
            (_V1_AUTO_ID, 1, "create", "b_auto", "旧自动页", "旧摘要", "旧正文", "", 111),
        )
        conn.execute(
            "INSERT INTO memory_wiki_revisions "
            "(page_id, version, action, actor, snapshot_title, snapshot_summary, "
            "snapshot_body, reason, created_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (_V1_EXPLICIT_ID, 1, "create", "explicit_tool", "旧显式页", "旧显式摘要", "旧显式正文", "", 333),
        )
        conn.commit()
    return {"message_id": int(msg_id)}


# ---------------------------------------------------------------------------
# A. 全新 Schema v3
# ---------------------------------------------------------------------------


def test_fresh_schema_v3_reports_version_three_tables_and_twice_idempotent(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §3.1/§3.2(2)（全新库 ensure_schema 两次幂等，schema_version='3'，七张表齐全）。"""
    from bookfriend.novel_app.memory.db import ensure_schema

    db = temp_pg_db()
    with psycopg.connect(db.dsn, row_factory=dict_row) as conn:
        ensure_schema(conn)
        ensure_schema(conn)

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
    assert _REQUIRED_TABLES <= tables


def test_fresh_schema_v3_revisions_actor_allows_memory_admin_and_keeps_action_set(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §3.1（revisions actor 允许 b_auto/explicit_tool/system_review/memory_admin；action 仍只允许 create/update/retire/dormant/revive；非法 actor/action 抛 CheckViolation）。"""
    db = temp_pg_db()
    _ensure_schema(db.dsn)
    _insert_page(db.dsn, page_id="rev-page", scope="book", book_id="book-A", version=10)

    valid = [
        (1, "create", "b_auto"),
        (2, "update", "explicit_tool"),
        (3, "retire", "system_review"),
        (4, "dormant", "system_review"),
        (5, "revive", "system_review"),
        (6, "create", "memory_admin"),
        (7, "update", "memory_admin"),
        (8, "retire", "memory_admin"),
        (9, "dormant", "memory_admin"),
        (10, "revive", "memory_admin"),
    ]
    for version, action, actor in valid:
        _insert_revision(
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
        _insert_revision(
            db.dsn,
            page_id="rev-page",
            version=11,
            action="update",
            actor="human",
            created_at_ms=1_011,
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_revision(
            db.dsn,
            page_id="rev-page",
            version=12,
            action="update",
            actor="",
            created_at_ms=1_012,
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_revision(
            db.dsn,
            page_id="rev-page",
            version=13,
            action="archive",
            actor="memory_admin",
            created_at_ms=1_013,
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_revision(
            db.dsn,
            page_id="rev-page",
            version=14,
            action="",
            actor="memory_admin",
            created_at_ms=1_014,
        )
    remaining = _fetchall(
        db.dsn,
        "SELECT version, action, actor FROM memory_wiki_revisions "
        "WHERE page_id = %s ORDER BY version ASC",
        ("rev-page",),
    )
    assert remaining == rows


def test_fresh_schema_v3_keeps_v2_page_columns_defaults_indexes_and_evidence(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §3.1（v3 不新增表/列/索引；v2 页列/默认值/索引与 evidence 表结构保持）。"""
    db = temp_pg_db()
    _ensure_schema(db.dsn)

    meta = _fetchall(
        db.dsn, "SELECT key, value FROM memory_meta WHERE key = 'schema_version'"
    )
    assert meta == [{"key": "schema_version", "value": "3"}]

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

    _insert_page(db.dsn, page_id="v3-defaults", scope="user", book_id=None)
    defaults = _fetchall(
        db.dsn,
        "SELECT importance, access_count, embedding_version, last_accessed_at_ms, "
        "embedding IS NULL AS embedding_is_null FROM memory_wiki_pages WHERE id = %s",
        ("v3-defaults",),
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
    assert "using hnsw" in by_name["idx_memory_wiki_embedding_hnsw"].lower()
    assert "(embedding vector_cosine_ops)" in by_name["idx_memory_wiki_embedding_hnsw"]
    assert "idx_memory_wiki_embed_pending" in by_name
    assert "(status, embedding_version, version, id)" in by_name["idx_memory_wiki_embed_pending"]

    evidence_columns = _fetchall(
        db.dsn,
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'memory_wiki_evidence'",
    )
    assert {row["column_name"] for row in evidence_columns} == {
        "id",
        "page_id",
        "version",
        "message_id",
        "quote",
        "created_at_ms",
    }
    evidence_indexes = {
        row["indexname"]
        for row in _fetchall(
            db.dsn,
            "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' "
            "AND tablename = 'memory_wiki_evidence'",
        )
    }
    assert "idx_memory_evidence_page_version" in evidence_indexes


# ---------------------------------------------------------------------------
# B. 迁移（v2→v3 / v1→v3 / 不支持版本）
# ---------------------------------------------------------------------------


def test_migration_v2_to_v3_preserves_data_and_allows_memory_admin_actor(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §3.2(4)（v2→v3 旧表/列/数据/修订/证据保留，只放宽 actor 约束并更新 version='3'）。"""
    db = temp_pg_db()
    seeded = _seed_v2_database(db, schema_version="2")
    before_schema = _schema_snapshot(db.dsn)
    before_data = _data_snapshot(db.dsn, include_meta=False)

    _ensure_schema(db.dsn)

    meta = _fetchall(db.dsn, "SELECT key, value FROM memory_meta ORDER BY key")
    assert meta == [
        {"key": "corpus_version", "value": "11"},
        {"key": "schema_version", "value": "3"},
    ]
    assert _data_snapshot(db.dsn, include_meta=False) == before_data

    after_schema = _schema_snapshot(db.dsn)
    assert after_schema["tables"] == before_schema["tables"]
    assert after_schema["columns"] == before_schema["columns"]
    assert after_schema["indexes"] == before_schema["indexes"]
    assert after_schema["constraints"] != before_schema["constraints"]
    changed = [
        (before, after)
        for before, after in zip(
            before_schema["constraints"], after_schema["constraints"]
        )
        if before != after
    ]
    same_length = len(before_schema["constraints"]) == len(after_schema["constraints"])
    assert same_length is True
    assert len(changed) == 1
    old_constraint, new_constraint = changed[0]
    assert old_constraint["table_name"] == "memory_wiki_revisions"
    assert old_constraint["constraint_name"] == "memory_wiki_revisions_actor_check"
    assert new_constraint["table_name"] == "memory_wiki_revisions"
    assert new_constraint["constraint_name"] == "memory_wiki_revisions_actor_check"
    assert "memory_admin" in new_constraint["definition"]
    assert "memory_admin" not in old_constraint["definition"]

    assert (
        _cosine_similarity(
            db.dsn, seeded["book_page_id"], _basis_vector_1792(0)
        )
        == pytest.approx(1.0, abs=1e-6)
    )

    before_revisions = _fetchall(
        db.dsn,
        "SELECT id, page_id, version, action, actor, snapshot_title, "
        "snapshot_summary, snapshot_body, reason, created_at_ms "
        "FROM memory_wiki_revisions ORDER BY id",
    )
    assert len(before_revisions) == 5

    _insert_revision(
        db.dsn,
        page_id=seeded["book_page_id"],
        version=4,
        action="update",
        actor="memory_admin",
        snapshot_title="管理员改后标题",
        snapshot_summary="管理员改后摘要",
        snapshot_body="管理员改后正文",
        reason="读者在记忆管理员里要求修改",
        created_at_ms=9_999,
    )
    after_revisions = _fetchall(
        db.dsn,
        "SELECT id, page_id, version, action, actor, snapshot_title, "
        "snapshot_summary, snapshot_body, reason, created_at_ms "
        "FROM memory_wiki_revisions ORDER BY id",
    )
    assert after_revisions[:5] == before_revisions
    assert len(after_revisions) == 6
    new_revision = after_revisions[5]
    assert {
        "page_id": new_revision["page_id"],
        "version": new_revision["version"],
        "action": new_revision["action"],
        "actor": new_revision["actor"],
        "snapshot_title": new_revision["snapshot_title"],
        "snapshot_summary": new_revision["snapshot_summary"],
        "snapshot_body": new_revision["snapshot_body"],
        "reason": new_revision["reason"],
        "created_at_ms": new_revision["created_at_ms"],
    } == {
        "page_id": _V2_BOOK_ACTIVE_ID,
        "version": 4,
        "action": "update",
        "actor": "memory_admin",
        "snapshot_title": "管理员改后标题",
        "snapshot_summary": "管理员改后摘要",
        "snapshot_body": "管理员改后正文",
        "reason": "读者在记忆管理员里要求修改",
        "created_at_ms": 9_999,
    }

    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_revision(
            db.dsn,
            page_id=seeded["book_page_id"],
            version=90,
            action="update",
            actor="human",
            created_at_ms=9_999,
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_revision(
            db.dsn,
            page_id=seeded["book_page_id"],
            version=91,
            action="archive",
            actor="memory_admin",
            created_at_ms=9_999,
        )


def test_migration_v2_to_v3_repeat_ensure_schema_is_idempotent(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §3.2(5)（v2→v3 迁移后重复 ensure_schema 无数据/约束漂移）。"""
    from bookfriend.novel_app.memory.db import ensure_schema

    db = temp_pg_db()
    _seed_v2_database(db, schema_version="2")
    _ensure_schema(db.dsn)

    def snapshot() -> dict[str, Any]:
        return {
            "schema": _schema_snapshot(db.dsn),
            "data": _data_snapshot(db.dsn, include_meta=True),
        }

    first = snapshot()
    assert first["data"]["meta"] == [
        {"key": "corpus_version", "value": "11"},
        {"key": "schema_version", "value": "3"},
    ]
    with psycopg.connect(db.dsn, row_factory=dict_row) as conn:
        ensure_schema(conn)
        ensure_schema(conn)
    second = snapshot()
    assert second == first


def test_migration_v1_to_v3_preserves_data_and_applies_v3_schema_and_actor(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §3.2(3)（v1→v3 保留旧数据、补 v3 新列/evidence 表/约束、version='3'，迁移后接受 memory_admin）。"""
    db = temp_pg_db()
    seeded = _seed_v1_database(db, schema_version="1")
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
    batches = _fetchall(
        db.dsn,
        "SELECT state_key, payload, updated_at_ms FROM memory_batches_state",
    )
    assert batches == [
        {
            "state_key": "cooldown",
            "payload": {"until_ms": 54_321, "last_error": "v1冷却"},
            "updated_at_ms": 1_500,
        }
    ]

    auto_row = _fetchall(
        db.dsn,
        "SELECT id, scope, book_id, title, summary, body_markdown, origin, status, "
        "version, created_at_ms, updated_at_ms, importance, access_count, "
        "last_accessed_at_ms, embedding IS NULL AS embedding_is_null, embedding_version "
        "FROM memory_wiki_pages WHERE id = %s",
        (_V1_AUTO_ID,),
    )
    assert auto_row == [
        {
            "id": _V1_AUTO_ID,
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
            "importance": 3,
            "access_count": 0,
            "last_accessed_at_ms": None,
            "embedding_is_null": True,
            "embedding_version": 0,
        }
    ]
    explicit_row = _fetchall(
        db.dsn,
        "SELECT id, scope, book_id, title, summary, body_markdown, origin, status, "
        "version, created_at_ms, updated_at_ms, importance, access_count, "
        "last_accessed_at_ms, embedding IS NULL AS embedding_is_null, embedding_version "
        "FROM memory_wiki_pages WHERE id = %s",
        (_V1_EXPLICIT_ID,),
    )
    assert explicit_row == [
        {
            "id": _V1_EXPLICIT_ID,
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
            "importance": 3,
            "access_count": 0,
            "last_accessed_at_ms": None,
            "embedding_is_null": True,
            "embedding_version": 0,
        }
    ]
    assert _fetch_revisions(db.dsn, _V1_AUTO_ID) == [
        {
            "page_id": _V1_AUTO_ID,
            "version": 1,
            "action": "create",
            "actor": "b_auto",
            "snapshot_title": "旧自动页",
            "snapshot_summary": "旧摘要",
            "snapshot_body": "旧正文",
            "reason": "",
            "created_at_ms": 111,
        }
    ]
    assert _fetch_revisions(db.dsn, _V1_EXPLICIT_ID) == [
        {
            "page_id": _V1_EXPLICIT_ID,
            "version": 1,
            "action": "create",
            "actor": "explicit_tool",
            "snapshot_title": "旧显式页",
            "snapshot_summary": "旧显式摘要",
            "snapshot_body": "旧显式正文",
            "reason": "",
            "created_at_ms": 333,
        }
    ]

    evidence_columns = {
        row["column_name"]
        for row in _fetchall(
            db.dsn,
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'memory_wiki_evidence'",
        )
    }
    assert evidence_columns == {
        "id",
        "page_id",
        "version",
        "message_id",
        "quote",
        "created_at_ms",
    }
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_evidence") == 0

    _insert_page(
        db.dsn,
        page_id="post-v3-dormant",
        scope="book",
        book_id="book-A",
        status="dormant",
        version=2,
        importance=5,
        access_count=1,
        last_accessed_at_ms=555,
        updated_at_ms=2_000,
    )
    _insert_revision(
        db.dsn,
        page_id="post-v3-dormant",
        version=2,
        action="dormant",
        actor="system_review",
        snapshot_title="标题",
        snapshot_summary="摘要",
        snapshot_body="正文",
        reason="长期未复习自动休眠",
        created_at_ms=3_000,
    )
    _insert_revision(
        db.dsn,
        page_id=_V1_AUTO_ID,
        version=2,
        action="update",
        actor="memory_admin",
        snapshot_title="旧自动页",
        snapshot_summary="管理员摘要",
        snapshot_body="管理员正文",
        reason="读者要求修改",
        created_at_ms=4_000,
    )
    _insert_evidence(
        db.dsn,
        page_id=_V1_AUTO_ID,
        version=2,
        message_id=seeded["message_id"],
        quote="旧对话原话",
        created_at_ms=4_000,
    )
    assert _fetch_evidence(db.dsn, _V1_AUTO_ID, 2) == [
        {
            "page_id": _V1_AUTO_ID,
            "version": 2,
            "message_id": seeded["message_id"],
            "quote": "旧对话原话",
            "created_at_ms": 4_000,
        }
    ]
    assert _fetch_page_row(db.dsn, "post-v3-dormant") == {
        "id": "post-v3-dormant",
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
        "importance": 5,
        "access_count": 1,
        "last_accessed_at_ms": 555,
    }

    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_revision(
            db.dsn,
            page_id=_V1_AUTO_ID,
            version=90,
            action="update",
            actor="human",
            created_at_ms=9_000,
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_revision(
            db.dsn,
            page_id=_V1_AUTO_ID,
            version=91,
            action="archive",
            actor="memory_admin",
            created_at_ms=9_001,
        )


def test_migration_v1_to_v3_repeat_ensure_schema_is_idempotent(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §3.2(3/5)（v1→v3 后重复 ensure_schema 幂等，版本 '3' 与数据/约束不变）。"""
    from bookfriend.novel_app.memory.db import ensure_schema

    db = temp_pg_db()
    _seed_v1_database(db, schema_version="1")
    _ensure_schema(db.dsn)

    def snapshot() -> dict[str, Any]:
        return {
            "schema": _schema_snapshot(db.dsn),
            "data": _data_snapshot(db.dsn, include_meta=True),
        }

    first = snapshot()
    assert first["data"]["meta"] == [
        {"key": "corpus_version", "value": "7"},
        {"key": "schema_version", "value": "3"},
    ]
    assert [row["id"] for row in first["data"]["pages"]] == [
        _V1_AUTO_ID,
        _V1_EXPLICIT_ID,
    ]
    with psycopg.connect(db.dsn, row_factory=dict_row) as conn:
        ensure_schema(conn)
        ensure_schema(conn)
    second = snapshot()
    assert second == first


def test_unsupported_schema_version_999_raises_without_any_schema_or_data_change(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §3.2(1)（999 抛 MemoryConfigError code=MEMORY_CONFIG_INVALID message="记忆库结构版本不受支持"，表/列/数据/约束零改动）。"""
    from bookfriend.novel_app.memory.db import ensure_schema
    from bookfriend.novel_app.memory.repo import MemoryConfigError

    db = temp_pg_db()
    _seed_v2_database(db, schema_version="999")
    before_schema = _schema_snapshot(db.dsn)
    before_data = _data_snapshot(db.dsn, include_meta=True)

    with pytest.raises(MemoryConfigError) as exc_info:
        with psycopg.connect(db.dsn, row_factory=dict_row) as conn:
            ensure_schema(conn)
    assert exc_info.value.code == "MEMORY_CONFIG_INVALID"
    assert str(exc_info.value) == "记忆库结构版本不受支持"

    assert _schema_snapshot(db.dsn) == before_schema
    assert _data_snapshot(db.dsn, include_meta=True) == before_data
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_pages") == 2
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_revisions") == 5
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_evidence") == 3


# ---------------------------------------------------------------------------
# C. PgMemoryRepo admin_* 方法
# ---------------------------------------------------------------------------


def test_admin_get_page_returns_any_scope_and_status_and_does_not_touch_access(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(1)（admin_get_page 按 id 返回任意作用域/状态页，含 dormant/retired；不改变 access_count 等字段）。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)
    fixtures = [
        {
            "page_id": "get-user-active",
            "scope": "user",
            "book_id": None,
            "title": "用户活跃",
            "summary": "用户摘要",
            "body_markdown": "用户正文",
            "origin": "auto",
            "status": "active",
            "version": 1,
            "created_at_ms": 111,
            "updated_at_ms": 222,
            "importance": 3,
            "access_count": 2,
            "last_accessed_at_ms": 333,
        },
        {
            "page_id": "get-book-active",
            "scope": "book",
            "book_id": "book-A",
            "title": "书内活跃",
            "summary": "书内摘要",
            "body_markdown": "书内正文",
            "origin": "explicit",
            "status": "active",
            "version": 2,
            "created_at_ms": 444,
            "updated_at_ms": 555,
            "importance": 5,
            "access_count": 0,
            "last_accessed_at_ms": None,
        },
        {
            "page_id": "get-book-dormant",
            "scope": "book",
            "book_id": "book-A",
            "title": "书内休眠",
            "summary": "休眠摘要",
            "body_markdown": "休眠正文",
            "origin": "auto",
            "status": "dormant",
            "version": 3,
            "created_at_ms": 666,
            "updated_at_ms": 777,
            "importance": 4,
            "access_count": 1,
            "last_accessed_at_ms": 888,
        },
        {
            "page_id": "get-user-retired",
            "scope": "user",
            "book_id": None,
            "title": "用户遗忘",
            "summary": "遗忘摘要",
            "body_markdown": "遗忘正文",
            "origin": "explicit",
            "status": "retired",
            "version": 4,
            "created_at_ms": 999,
            "updated_at_ms": 1_111,
            "importance": 2,
            "access_count": 5,
            "last_accessed_at_ms": 2_222,
        },
    ]
    for item in fixtures:
        _insert_page(db.dsn, **item)
    baseline = _db_snapshot(db.dsn)
    for item in fixtures:
        page = repo.admin_get_page(page_id=item["page_id"])
        assert isinstance(page, WikiPage)
        expected = {
            key: item[key]
            for key in (
                "scope",
                "book_id",
                "title",
                "summary",
                "body_markdown",
                "origin",
                "status",
                "version",
                "created_at_ms",
                "updated_at_ms",
                "importance",
                "access_count",
                "last_accessed_at_ms",
            )
        }
        expected["id"] = item["page_id"]
        assert _as_page_dict(page) == expected
        assert _fetch_page_row(db.dsn, item["page_id"]) == expected
    assert _db_snapshot(db.dsn) == baseline


def test_admin_get_page_missing_raises_page_not_found(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(1)（不存在抛 MemoryPageNotFoundError code=MEMORY_PAGE_NOT_FOUND）。"""
    from bookfriend.novel_app.memory.repo import MemoryPageNotFoundError

    db = temp_pg_db()
    repo = _init_repo(db)
    with pytest.raises(MemoryPageNotFoundError) as exc_info:
        repo.admin_get_page(page_id="no-such-page")
    assert exc_info.value.code == "MEMORY_PAGE_NOT_FOUND"


def test_admin_list_pages_scope_context_user_book_filtering(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(2)（context=user+绑定书、user=仅 user、book=仅绑定书；按 updated_at_ms DESC,id ASC 排序）。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)
    _insert_page(db.dsn, page_id="p-u1", scope="user", book_id=None, updated_at_ms=5_000)
    _insert_page(db.dsn, page_id="p-a1", scope="book", book_id="book-A", updated_at_ms=4_000)
    _insert_page(db.dsn, page_id="p-a2", scope="book", book_id="book-A", updated_at_ms=6_000)
    _insert_page(db.dsn, page_id="p-b1", scope="book", book_id="book-B", updated_at_ms=7_000)
    _insert_page(db.dsn, page_id="p-u2", scope="user", book_id=None, updated_at_ms=8_000)

    pages, total = repo.admin_list_pages(
        scope="context", bound_book_id="book-A", status=None, query=None, limit=50, offset=0
    )
    assert all(isinstance(page, WikiPage) for page in pages)
    assert [page.id for page in pages] == ["p-u2", "p-a2", "p-u1", "p-a1"]
    assert total == 4

    pages_no_book, total_no_book = repo.admin_list_pages(
        scope="context", bound_book_id=None, status=None, query=None, limit=50, offset=0
    )
    assert [page.id for page in pages_no_book] == ["p-u2", "p-u1"]
    assert total_no_book == 2

    pages_user, total_user = repo.admin_list_pages(
        scope="user", bound_book_id="book-A", status=None, query=None, limit=50, offset=0
    )
    assert [page.id for page in pages_user] == ["p-u2", "p-u1"]
    assert total_user == 2

    pages_book, total_book = repo.admin_list_pages(
        scope="book", bound_book_id="book-A", status=None, query=None, limit=50, offset=0
    )
    assert [page.id for page in pages_book] == ["p-a2", "p-a1"]
    assert total_book == 2

    pages_book_b, total_book_b = repo.admin_list_pages(
        scope="book", bound_book_id="book-B", status=None, query=None, limit=50, offset=0
    )
    assert [page.id for page in pages_book_b] == ["p-b1"]
    assert total_book_b == 1


def test_admin_list_pages_book_scope_without_bound_book_raises_invalid_input(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(2)（scope='book' 且 bound_book_id=None → MemoryInvalidInputError）。"""
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError

    db = temp_pg_db()
    repo = _init_repo(db)
    _insert_page(db.dsn, page_id="p-any", scope="user", book_id=None)
    with pytest.raises(MemoryInvalidInputError) as exc_info:
        repo.admin_list_pages(
            scope="book", bound_book_id=None, status=None, query=None, limit=10, offset=0
        )
    assert exc_info.value.code == "MEMORY_INVALID_INPUT"


def test_admin_list_pages_status_filters_active_dormant_retired_and_none(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(2)（status None=全部，active/dormant/retired 精确过滤，total 为过滤后总数）。"""
    db = temp_pg_db()
    repo = _init_repo(db)
    rows = [
        ("st-u-act", "user", None, "active", 5_000),
        ("st-u-dor", "user", None, "dormant", 4_000),
        ("st-u-ret", "user", None, "retired", 3_000),
        ("st-a-act", "book", "book-A", "active", 2_000),
        ("st-a-dor", "book", "book-A", "dormant", 1_000),
        ("st-a-ret", "book", "book-A", "retired", 6_000),
        ("st-b-act", "book", "book-B", "active", 7_000),
    ]
    for page_id, scope, book_id, status, updated_at_ms in rows:
        _insert_page(
            db.dsn,
            page_id=page_id,
            scope=scope,
            book_id=book_id,
            status=status,
            updated_at_ms=updated_at_ms,
        )

    active_pages, active_total = repo.admin_list_pages(
        scope="context", bound_book_id="book-A", status="active", query=None, limit=50, offset=0
    )
    assert [page.id for page in active_pages] == ["st-u-act", "st-a-act"]
    assert active_total == 2

    dormant_pages, dormant_total = repo.admin_list_pages(
        scope="context", bound_book_id="book-A", status="dormant", query=None, limit=50, offset=0
    )
    assert [page.id for page in dormant_pages] == ["st-u-dor", "st-a-dor"]
    assert dormant_total == 2

    retired_pages, retired_total = repo.admin_list_pages(
        scope="context", bound_book_id="book-A", status="retired", query=None, limit=50, offset=0
    )
    assert [page.id for page in retired_pages] == ["st-a-ret", "st-u-ret"]
    assert retired_total == 2

    all_pages, all_total = repo.admin_list_pages(
        scope="context", bound_book_id="book-A", status=None, query=None, limit=50, offset=0
    )
    assert [page.id for page in all_pages] == [
        "st-a-ret",
        "st-u-act",
        "st-u-dor",
        "st-u-ret",
        "st-a-act",
        "st-a-dor",
    ]
    assert all_total == 6
    assert "st-b-act" not in [page.id for page in all_pages]

    user_retired, user_retired_total = repo.admin_list_pages(
        scope="user", bound_book_id="book-A", status="retired", query=None, limit=50, offset=0
    )
    assert [page.id for page in user_retired] == ["st-u-ret"]
    assert user_retired_total == 1


def test_admin_list_pages_query_case_insensitive_substring_and_literal_wildcards(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(2)（query 对 title/summary/body 合并文本大小写不敏感子串；% 与 _ 按字面匹配而非 LIKE 通配符）。"""
    db = temp_pg_db()
    repo = _init_repo(db)
    _insert_page(
        db.dsn,
        page_id="q-a",
        scope="user",
        book_id=None,
        title="阅读偏好 50% 武侠",
        summary="喜欢Alpha节奏",
        body_markdown="正文一",
        updated_at_ms=1_000,
    )
    _insert_page(
        db.dsn,
        page_id="q-b",
        scope="user",
        book_id=None,
        title="Other",
        summary="关于beta",
        body_markdown="正文二",
        updated_at_ms=2_000,
    )
    _insert_page(
        db.dsn,
        page_id="q-c",
        scope="user",
        book_id=None,
        title="下划线_x",
        summary="摘要",
        body_markdown="正文三",
        updated_at_ms=3_000,
    )
    _insert_page(
        db.dsn,
        page_id="q-d",
        scope="user",
        book_id=None,
        title="无关",
        summary="摘要",
        body_markdown="正文四",
        updated_at_ms=4_000,
    )

    def query_ids(query: str | None) -> tuple[list[str], int]:
        pages, total = repo.admin_list_pages(
            scope="user", bound_book_id=None, status=None, query=query, limit=50, offset=0
        )
        return [page.id for page in pages], total

    assert query_ids("alpha") == (["q-a"], 1)
    assert query_ids("ALPHA") == (["q-a"], 1)
    assert query_ids("beta") == (["q-b"], 1)
    assert query_ids("BETA") == (["q-b"], 1)
    assert query_ids("50%") == (["q-a"], 1)
    assert query_ids("%") == (["q-a"], 1)
    assert query_ids("_") == (["q-c"], 1)
    assert query_ids("摘要") == (["q-d", "q-c"], 2)
    assert query_ids("正文四") == (["q-d"], 1)
    assert query_ids("不存在xyz") == ([], 0)
    assert query_ids(None) == (["q-d", "q-c", "q-b", "q-a"], 4)


def test_admin_list_pages_pagination_total_and_updated_at_desc_id_asc_order(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(2)（updated_at_ms DESC,id ASC 排序；limit/offset 分页；total 不受分页影响）。"""
    db = temp_pg_db()
    repo = _init_repo(db)
    for page_id, updated_at_ms in (
        ("pg-c", 6_000),
        ("pg-b", 5_000),
        ("pg-a", 5_000),
        ("pg-d", 4_000),
        ("pg-e", 3_000),
    ):
        _insert_page(
            db.dsn,
            page_id=page_id,
            scope="user",
            book_id=None,
            title=f"标题-{page_id}",
            summary=f"摘要-{page_id}",
            body_markdown=f"正文-{page_id}",
            updated_at_ms=updated_at_ms,
        )

    page_one, total_one = repo.admin_list_pages(
        scope="user", bound_book_id=None, status=None, query=None, limit=2, offset=0
    )
    assert [page.id for page in page_one] == ["pg-c", "pg-a"]
    assert total_one == 5
    assert page_one[1].title == "标题-pg-a"
    assert page_one[1].summary == "摘要-pg-a"
    assert page_one[1].body_markdown == "正文-pg-a"
    assert page_one[1].updated_at_ms == 5_000

    page_two, total_two = repo.admin_list_pages(
        scope="user", bound_book_id=None, status=None, query=None, limit=2, offset=2
    )
    assert [page.id for page in page_two] == ["pg-b", "pg-d"]
    assert total_two == 5

    page_mid, total_mid = repo.admin_list_pages(
        scope="user", bound_book_id=None, status=None, query=None, limit=1, offset=1
    )
    assert [page.id for page in page_mid] == ["pg-a"]
    assert total_mid == 5

    page_last, total_last = repo.admin_list_pages(
        scope="user", bound_book_id=None, status=None, query=None, limit=10, offset=4
    )
    assert [page.id for page in page_last] == ["pg-e"]
    assert total_last == 5

    page_empty, total_empty = repo.admin_list_pages(
        scope="user", bound_book_id=None, status=None, query=None, limit=10, offset=10
    )
    assert page_empty == []
    assert total_empty == 5


def test_admin_list_pages_rejects_invalid_scope_and_negative_limit_or_offset(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(2)（非法 scope 与负数 limit/offset 抛 MemoryInvalidInputError code=MEMORY_INVALID_INPUT）。"""
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError

    db = temp_pg_db()
    repo = _init_repo(db)
    _insert_page(db.dsn, page_id="p-invalid-scope", scope="user", book_id=None)

    for bad_scope in ("all", "bad", "", "USER"):
        with pytest.raises(MemoryInvalidInputError) as exc_info:
            repo.admin_list_pages(
                scope=bad_scope,
                bound_book_id="book-A",
                status=None,
                query=None,
                limit=10,
                offset=0,
            )
        assert exc_info.value.code == "MEMORY_INVALID_INPUT"

    with pytest.raises(MemoryInvalidInputError) as exc_info:
        repo.admin_list_pages(
            scope="context", bound_book_id="book-A", status=None, query=None, limit=-1, offset=0
        )
    assert exc_info.value.code == "MEMORY_INVALID_INPUT"
    with pytest.raises(MemoryInvalidInputError) as exc_info:
        repo.admin_list_pages(
            scope="context", bound_book_id="book-A", status=None, query=None, limit=10, offset=-1
        )
    assert exc_info.value.code == "MEMORY_INVALID_INPUT"


def test_admin_update_page_updates_fields_revision_evidence_and_preserves_others(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(3)（更新字段/version+1/updated_at_ms，保持 origin/status/access_count/created_at；revision update/memory_admin 快照新内容；证据从旧版本复制）。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)
    m1, m2, m3 = _insert_messages(db.dsn, 3)
    _insert_page(
        db.dsn,
        page_id="upd-1",
        scope="user",
        book_id=None,
        title="旧标题",
        summary="旧摘要",
        body_markdown="旧正文",
        origin="auto",
        status="active",
        version=2,
        created_at_ms=111,
        updated_at_ms=222,
        importance=2,
        access_count=4,
        last_accessed_at_ms=333,
    )
    _insert_revision(
        db.dsn,
        page_id="upd-1",
        version=2,
        action="create",
        actor="b_auto",
        snapshot_title="旧标题",
        snapshot_summary="旧摘要",
        snapshot_body="旧正文",
        reason="",
        created_at_ms=222,
    )
    _insert_evidence(
        db.dsn, page_id="upd-1", version=1, message_id=m3, quote="v1证据", created_at_ms=1_700
    )
    _insert_evidence(
        db.dsn, page_id="upd-1", version=2, message_id=m2, quote="v2证据二", created_at_ms=1_900
    )
    _insert_evidence(
        db.dsn, page_id="upd-1", version=2, message_id=m1, quote="v2证据一", created_at_ms=1_800
    )
    before_v1 = _fetch_evidence(db.dsn, "upd-1", 1)
    before_v2 = _fetch_evidence(db.dsn, "upd-1", 2)

    page = repo.admin_update_page(
        page_id="upd-1",
        expected_version=2,
        title="新标题",
        summary="新摘要",
        body_markdown="新正文",
        importance=5,
        scope="book",
        book_id="book-A",
        reason="读者说记错了",
        now_ms=10_000,
    )
    assert isinstance(page, WikiPage)
    expected = {
        "id": "upd-1",
        "scope": "book",
        "book_id": "book-A",
        "title": "新标题",
        "summary": "新摘要",
        "body_markdown": "新正文",
        "origin": "auto",
        "status": "active",
        "version": 3,
        "created_at_ms": 111,
        "updated_at_ms": 10_000,
        "importance": 5,
        "access_count": 4,
        "last_accessed_at_ms": 333,
    }
    assert _as_page_dict(page) == expected
    assert _fetch_page_row(db.dsn, "upd-1") == expected

    assert _fetch_revisions(db.dsn, "upd-1") == [
        {
            "page_id": "upd-1",
            "version": 2,
            "action": "create",
            "actor": "b_auto",
            "snapshot_title": "旧标题",
            "snapshot_summary": "旧摘要",
            "snapshot_body": "旧正文",
            "reason": "",
            "created_at_ms": 222,
        },
        {
            "page_id": "upd-1",
            "version": 3,
            "action": "update",
            "actor": "memory_admin",
            "snapshot_title": "新标题",
            "snapshot_summary": "新摘要",
            "snapshot_body": "新正文",
            "reason": "读者说记错了",
            "created_at_ms": 10_000,
        },
    ]
    assert _fetch_evidence(db.dsn, "upd-1", 3) == [
        {
            "page_id": "upd-1",
            "version": 3,
            "message_id": m1,
            "quote": "v2证据一",
            "created_at_ms": 1_800,
        },
        {
            "page_id": "upd-1",
            "version": 3,
            "message_id": m2,
            "quote": "v2证据二",
            "created_at_ms": 1_900,
        },
    ]
    assert _fetch_evidence(db.dsn, "upd-1", 1) == before_v1
    assert _fetch_evidence(db.dsn, "upd-1", 2) == before_v2
    assert _count(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_wiki_evidence WHERE page_id = %s AND version = 3",
        ("upd-1",),
    ) == 2


def test_admin_update_page_preserves_embedding_and_explicit_origin_when_moving_to_user(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(3/8)（admin_* 不改 embedding/embedding_version；explicit 页可更新且 origin/status 保持；book→user 作用域调整生效）。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)
    _insert_page(
        db.dsn,
        page_id="upd-exp",
        scope="book",
        book_id="book-A",
        title="显式旧标题",
        summary="显式旧摘要",
        body_markdown="显式旧正文",
        origin="explicit",
        status="active",
        version=4,
        created_at_ms=55,
        updated_at_ms=66,
        importance=4,
        access_count=6,
        last_accessed_at_ms=655,
        embedding=_vector_text(_basis_vector_1792(0)),
        embedding_version=4,
    )
    page = repo.admin_update_page(
        page_id="upd-exp",
        expected_version=4,
        title="显式新标题",
        summary="显式新摘要",
        body_markdown="显式新正文",
        importance=2,
        scope="user",
        book_id=None,
        reason="移回跨书通用",
        now_ms=11_000,
    )
    assert isinstance(page, WikiPage)
    expected = {
        "id": "upd-exp",
        "scope": "user",
        "book_id": None,
        "title": "显式新标题",
        "summary": "显式新摘要",
        "body_markdown": "显式新正文",
        "origin": "explicit",
        "status": "active",
        "version": 5,
        "created_at_ms": 55,
        "updated_at_ms": 11_000,
        "importance": 2,
        "access_count": 6,
        "last_accessed_at_ms": 655,
    }
    assert _as_page_dict(page) == expected
    assert _fetch_page_row(db.dsn, "upd-exp") == expected
    row = _fetchall(
        db.dsn,
        "SELECT embedding_version, embedding IS NULL AS embedding_is_null "
        "FROM memory_wiki_pages WHERE id = %s",
        ("upd-exp",),
    )
    assert row == [{"embedding_version": 4, "embedding_is_null": False}]
    assert _cosine_similarity(db.dsn, "upd-exp", _basis_vector_1792(0)) == pytest.approx(
        1.0, abs=1e-6
    )


def test_admin_update_page_missing_version_inactive_failures_roll_back_completely(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(3)/§5.1（不存在→MemoryPageNotFoundError；版本冲突/dormant/retired→MemoryRepoConflictError；失败零副作用）。"""
    from bookfriend.novel_app.memory.repo import (
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
    )

    db = temp_pg_db()
    repo = _init_repo(db)
    m1 = _insert_messages(db.dsn, 1)[0]
    _insert_page(
        db.dsn,
        page_id="upd-active",
        scope="user",
        book_id=None,
        status="active",
        version=2,
        title="活跃旧标题",
        summary="活跃旧摘要",
        body_markdown="活跃旧正文",
    )
    _insert_evidence(
        db.dsn, page_id="upd-active", version=2, message_id=m1, quote="活跃证据", created_at_ms=1_200
    )
    _insert_revision(
        db.dsn,
        page_id="upd-active",
        version=2,
        action="create",
        actor="b_auto",
        snapshot_title="活跃旧标题",
        snapshot_summary="活跃旧摘要",
        snapshot_body="活跃旧正文",
        created_at_ms=1_200,
    )
    _insert_page(
        db.dsn,
        page_id="upd-dormant",
        scope="user",
        book_id=None,
        status="dormant",
        version=1,
        title="休眠标题",
        summary="休眠摘要",
        body_markdown="休眠正文",
    )
    _insert_evidence(
        db.dsn, page_id="upd-dormant", version=1, message_id=m1, quote="休眠证据", created_at_ms=1_300
    )
    _insert_page(
        db.dsn,
        page_id="upd-retired",
        scope="user",
        book_id=None,
        status="retired",
        version=1,
        title="遗忘标题",
        summary="遗忘摘要",
        body_markdown="遗忘正文",
    )
    baseline = _db_snapshot(db.dsn)

    with pytest.raises(MemoryPageNotFoundError) as exc_info:
        repo.admin_update_page(
            page_id="missing-page",
            expected_version=1,
            title="新标题",
            summary="新摘要",
            body_markdown="新正文",
            importance=3,
            scope="user",
            book_id=None,
            reason="不存在",
            now_ms=12_000,
        )
    assert exc_info.value.code == "MEMORY_PAGE_NOT_FOUND"
    assert _db_snapshot(db.dsn) == baseline

    for page_id, expected_version in (
        ("upd-active", 99),
        ("upd-dormant", 1),
        ("upd-retired", 1),
    ):
        with pytest.raises(MemoryRepoConflictError) as exc_info:
            repo.admin_update_page(
                page_id=page_id,
                expected_version=expected_version,
                title="不应写入标题",
                summary="不应写入摘要",
                body_markdown="不应写入正文",
                importance=4,
                scope="user",
                book_id=None,
                reason="冲突",
                now_ms=12_000,
            )
        assert exc_info.value.code == "MEMORY_CONFLICT"
        assert _db_snapshot(db.dsn) == baseline


def test_admin_update_page_invalid_scope_book_combination_rolls_back(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(3)（scope='book' 无 book_id、scope='user' 带 book_id 等约束不合法→MemoryInvalidInputError，零改动）。"""
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError

    db = temp_pg_db()
    repo = _init_repo(db)
    _insert_page(
        db.dsn,
        page_id="scope-user",
        scope="user",
        book_id=None,
        status="active",
        version=1,
    )
    _insert_page(
        db.dsn,
        page_id="scope-book",
        scope="book",
        book_id="book-A",
        status="active",
        version=1,
    )
    baseline = _db_snapshot(db.dsn)
    cases = [
        ("scope-user", "book", None),
        ("scope-user", "book", ""),
        ("scope-user", "user", "book-A"),
        ("scope-book", "book", None),
        ("scope-book", "book", ""),
        ("scope-book", "user", "book-A"),
        ("scope-user", "other", None),
    ]
    for page_id, scope, book_id in cases:
        with pytest.raises(MemoryInvalidInputError) as exc_info:
            repo.admin_update_page(
                page_id=page_id,
                expected_version=1,
                title="不应写入标题",
                summary="不应写入摘要",
                body_markdown="不应写入正文",
                importance=3,
                scope=scope,
                book_id=book_id,
                reason="非法作用域",
                now_ms=13_000,
            )
        assert exc_info.value.code == "MEMORY_INVALID_INPUT"
        assert _db_snapshot(db.dsn) == baseline


def test_admin_merge_pages_updates_target_retires_sources_writes_revisions_and_returns_order(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(4)（3 页合并：target=update/retire 源页；字段/version+1/updated_at/importance/status；返回顺序按 page_versions 去 target）。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)
    _insert_page(
        db.dsn,
        page_id="p-target",
        scope="book",
        book_id="book-A",
        title="目标旧标题",
        summary="目标旧摘要",
        body_markdown="目标旧正文",
        origin="auto",
        status="active",
        version=2,
        created_at_ms=111,
        updated_at_ms=222,
        importance=2,
        access_count=3,
        last_accessed_at_ms=333,
    )
    _insert_page(
        db.dsn,
        page_id="p-src1",
        scope="book",
        book_id="book-A",
        title="源一旧标题",
        summary="源一旧摘要",
        body_markdown="源一旧正文",
        origin="auto",
        status="active",
        version=1,
        created_at_ms=444,
        updated_at_ms=555,
        importance=4,
        access_count=1,
        last_accessed_at_ms=666,
    )
    _insert_page(
        db.dsn,
        page_id="p-src2",
        scope="book",
        book_id="book-A",
        title="源二旧标题",
        summary="源二旧摘要",
        body_markdown="源二旧正文",
        origin="auto",
        status="active",
        version=3,
        created_at_ms=777,
        updated_at_ms=888,
        importance=3,
        access_count=0,
        last_accessed_at_ms=None,
    )

    target, sources = repo.admin_merge_pages(
        target_page_id="p-target",
        page_versions=[("p-src1", 1), ("p-target", 2), ("p-src2", 3)],
        title="合并新标题",
        summary="合并新摘要",
        body_markdown="合并新正文",
        importance=5,
        reason="重复内容",
        now_ms=20_000,
    )
    assert isinstance(target, WikiPage)
    assert all(isinstance(source, WikiPage) for source in sources)

    expected_target = {
        "id": "p-target",
        "scope": "book",
        "book_id": "book-A",
        "title": "合并新标题",
        "summary": "合并新摘要",
        "body_markdown": "合并新正文",
        "origin": "auto",
        "status": "active",
        "version": 3,
        "created_at_ms": 111,
        "updated_at_ms": 20_000,
        "importance": 5,
        "access_count": 3,
        "last_accessed_at_ms": 333,
    }
    assert _as_page_dict(target) == expected_target
    assert _fetch_page_row(db.dsn, "p-target") == expected_target

    assert [source.id for source in sources] == ["p-src1", "p-src2"]
    expected_src1 = {
        "id": "p-src1",
        "scope": "book",
        "book_id": "book-A",
        "title": "源一旧标题",
        "summary": "源一旧摘要",
        "body_markdown": "源一旧正文",
        "origin": "auto",
        "status": "retired",
        "version": 2,
        "created_at_ms": 444,
        "updated_at_ms": 20_000,
        "importance": 4,
        "access_count": 1,
        "last_accessed_at_ms": 666,
    }
    expected_src2 = {
        "id": "p-src2",
        "scope": "book",
        "book_id": "book-A",
        "title": "源二旧标题",
        "summary": "源二旧摘要",
        "body_markdown": "源二旧正文",
        "origin": "auto",
        "status": "retired",
        "version": 4,
        "created_at_ms": 777,
        "updated_at_ms": 20_000,
        "importance": 3,
        "access_count": 0,
        "last_accessed_at_ms": None,
    }
    assert _as_page_dict(sources[0]) == expected_src1
    assert _as_page_dict(sources[1]) == expected_src2
    assert _fetch_page_row(db.dsn, "p-src1") == expected_src1
    assert _fetch_page_row(db.dsn, "p-src2") == expected_src2

    assert _fetch_revisions(db.dsn, "p-target") == [
        {
            "page_id": "p-target",
            "version": 3,
            "action": "update",
            "actor": "memory_admin",
            "snapshot_title": "合并新标题",
            "snapshot_summary": "合并新摘要",
            "snapshot_body": "合并新正文",
            "reason": "重复内容",
            "created_at_ms": 20_000,
        }
    ]
    assert _fetch_revisions(db.dsn, "p-src1") == [
        {
            "page_id": "p-src1",
            "version": 2,
            "action": "retire",
            "actor": "memory_admin",
            "snapshot_title": "源一旧标题",
            "snapshot_summary": "源一旧摘要",
            "snapshot_body": "源一旧正文",
            "reason": "合并至 p-target：重复内容",
            "created_at_ms": 20_000,
        }
    ]
    assert _fetch_revisions(db.dsn, "p-src2") == [
        {
            "page_id": "p-src2",
            "version": 4,
            "action": "retire",
            "actor": "memory_admin",
            "snapshot_title": "源二旧标题",
            "snapshot_summary": "源二旧摘要",
            "snapshot_body": "源二旧正文",
            "reason": "合并至 p-target：重复内容",
            "created_at_ms": 20_000,
        }
    ]


def test_admin_merge_pages_evidence_union_order_dedupe_and_source_copies(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(4)（目标新版本证据并集：page_versions 顺序、页内 message_id ASC、按 message_id 去重保留首次出现、quote/created_at 原样；源页新版本复制自身旧证据）。"""
    db = temp_pg_db()
    repo = _init_repo(db)
    m0, m1, m2, m3, m4 = _insert_messages(db.dsn, 5)
    for page_id, version in (("p-b", 1), ("p-target", 2), ("p-c", 1)):
        _insert_page(
            db.dsn,
            page_id=page_id,
            scope="book",
            book_id="book-A",
            status="active",
            version=version,
            updated_at_ms=1_000,
        )
    # 故意乱序插入，验证页内按 message_id ASC 选择
    _insert_evidence(
        db.dsn, page_id="p-b", version=1, message_id=m3, quote="B-m3", created_at_ms=103
    )
    _insert_evidence(
        db.dsn, page_id="p-b", version=1, message_id=m1, quote="B-m1", created_at_ms=101
    )
    _insert_evidence(
        db.dsn, page_id="p-target", version=2, message_id=m4, quote="T-m4", created_at_ms=204
    )
    _insert_evidence(
        db.dsn, page_id="p-target", version=2, message_id=m1, quote="T-m1", created_at_ms=201
    )
    _insert_evidence(
        db.dsn, page_id="p-target", version=2, message_id=m2, quote="T-m2", created_at_ms=202
    )
    _insert_evidence(
        db.dsn, page_id="p-c", version=1, message_id=m0, quote="C-m0", created_at_ms=300
    )
    _insert_evidence(
        db.dsn, page_id="p-c", version=1, message_id=m3, quote="C-m3", created_at_ms=303
    )

    target, sources = repo.admin_merge_pages(
        target_page_id="p-target",
        page_versions=[("p-b", 1), ("p-target", 2), ("p-c", 1)],
        title="证据合并标题",
        summary="证据合并摘要",
        body_markdown="证据合并正文",
        importance=4,
        reason="证据并集测试",
        now_ms=21_000,
    )
    assert target.id == "p-target"
    assert target.version == 3
    assert [source.id for source in sources] == ["p-b", "p-c"]
    assert _fetch_page_row(db.dsn, "p-b")["version"] == 2
    assert _fetch_page_row(db.dsn, "p-c")["version"] == 2

    target_new_rows = _fetch_evidence(db.dsn, "p-target", 3, order_by_id=True)
    assert target_new_rows == [
        {"page_id": "p-target", "version": 3, "message_id": m1, "quote": "B-m1", "created_at_ms": 101},
        {"page_id": "p-target", "version": 3, "message_id": m3, "quote": "B-m3", "created_at_ms": 103},
        {"page_id": "p-target", "version": 3, "message_id": m2, "quote": "T-m2", "created_at_ms": 202},
        {"page_id": "p-target", "version": 3, "message_id": m4, "quote": "T-m4", "created_at_ms": 204},
        {"page_id": "p-target", "version": 3, "message_id": m0, "quote": "C-m0", "created_at_ms": 300},
    ]
    assert _fetch_evidence(db.dsn, "p-target", 2) == [
        {"page_id": "p-target", "version": 2, "message_id": m1, "quote": "T-m1", "created_at_ms": 201},
        {"page_id": "p-target", "version": 2, "message_id": m2, "quote": "T-m2", "created_at_ms": 202},
        {"page_id": "p-target", "version": 2, "message_id": m4, "quote": "T-m4", "created_at_ms": 204},
    ]
    assert _fetch_evidence(db.dsn, "p-b", 2) == [
        {"page_id": "p-b", "version": 2, "message_id": m1, "quote": "B-m1", "created_at_ms": 101},
        {"page_id": "p-b", "version": 2, "message_id": m3, "quote": "B-m3", "created_at_ms": 103},
    ]
    assert _fetch_evidence(db.dsn, "p-c", 2) == [
        {"page_id": "p-c", "version": 2, "message_id": m0, "quote": "C-m0", "created_at_ms": 300},
        {"page_id": "p-c", "version": 2, "message_id": m3, "quote": "C-m3", "created_at_ms": 303},
    ]
    assert _fetch_evidence(db.dsn, "p-b", 1) == [
        {"page_id": "p-b", "version": 1, "message_id": m1, "quote": "B-m1", "created_at_ms": 101},
        {"page_id": "p-b", "version": 1, "message_id": m3, "quote": "B-m3", "created_at_ms": 103},
    ]
    assert _fetch_evidence(db.dsn, "p-c", 1) == [
        {"page_id": "p-c", "version": 1, "message_id": m0, "quote": "C-m0", "created_at_ms": 300},
        {"page_id": "p-c", "version": 1, "message_id": m3, "quote": "C-m3", "created_at_ms": 303},
    ]
    assert _count(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_wiki_evidence WHERE page_id = %s AND version = 3",
        ("p-target",),
    ) == 5


def test_admin_merge_pages_promotes_target_origin_to_explicit_when_any_page_explicit(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(4)（任一被合并页含目标为 explicit → target origin='explicit'）。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)
    _insert_page(
        db.dsn, page_id="mix-t1", scope="user", book_id=None, origin="auto", version=1
    )
    _insert_page(
        db.dsn, page_id="mix-s1", scope="user", book_id=None, origin="auto", version=1
    )
    _insert_page(
        db.dsn, page_id="mix-s2", scope="user", book_id=None, origin="explicit", version=1
    )
    target1, sources1 = repo.admin_merge_pages(
        target_page_id="mix-t1",
        page_versions=[("mix-t1", 1), ("mix-s1", 1), ("mix-s2", 1)],
        title="含显式源合并",
        summary="摘要",
        body_markdown="正文",
        importance=3,
        reason="来源含显式",
        now_ms=22_000,
    )
    assert isinstance(target1, WikiPage)
    assert target1.origin == "explicit"
    assert _fetch_page_row(db.dsn, "mix-t1")["origin"] == "explicit"
    assert [source.id for source in sources1] == ["mix-s1", "mix-s2"]
    assert _fetch_page_row(db.dsn, "mix-s1")["origin"] == "auto"
    assert _fetch_page_row(db.dsn, "mix-s2")["origin"] == "explicit"

    _insert_page(
        db.dsn, page_id="mix-t2", scope="user", book_id=None, origin="explicit", version=1
    )
    _insert_page(
        db.dsn, page_id="mix-s3", scope="user", book_id=None, origin="auto", version=1
    )
    target2, sources2 = repo.admin_merge_pages(
        target_page_id="mix-t2",
        page_versions=[("mix-t2", 1), ("mix-s3", 1)],
        title="目标显式合并",
        summary="摘要",
        body_markdown="正文",
        importance=3,
        reason="目标显式",
        now_ms=22_500,
    )
    assert isinstance(target2, WikiPage)
    assert target2.origin == "explicit"
    assert _fetch_page_row(db.dsn, "mix-t2")["origin"] == "explicit"
    assert [source.id for source in sources2] == ["mix-s3"]


def test_admin_merge_pages_keeps_auto_origin_when_all_pages_auto(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(4)（全部 auto 时 target origin 保持 auto）。"""
    db = temp_pg_db()
    repo = _init_repo(db)
    for page_id in ("auto-t", "auto-s1", "auto-s2"):
        _insert_page(
            db.dsn, page_id=page_id, scope="book", book_id="book-A", origin="auto", version=1
        )
    target, sources = repo.admin_merge_pages(
        target_page_id="auto-t",
        page_versions=[("auto-t", 1), ("auto-s1", 1), ("auto-s2", 1)],
        title="全自动合并",
        summary="摘要",
        body_markdown="正文",
        importance=4,
        reason="全自动",
        now_ms=23_000,
    )
    assert target.origin == "auto"
    assert _fetch_page_row(db.dsn, "auto-t")["origin"] == "auto"
    assert [source.id for source in sources] == ["auto-s1", "auto-s2"]
    assert all(_fetch_page_row(db.dsn, pid)["origin"] == "auto" for pid in ("auto-s1", "auto-s2"))


def test_admin_merge_pages_missing_page_raises_not_found_and_rolls_back(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(4)（任一页不存在→MemoryPageNotFoundError，全有或全无零副作用）。"""
    from bookfriend.novel_app.memory.repo import MemoryPageNotFoundError

    db = temp_pg_db()
    repo = _init_repo(db)
    m1 = _insert_messages(db.dsn, 1)[0]
    _insert_page(
        db.dsn,
        page_id="merge-t",
        scope="user",
        book_id=None,
        title="目标标题",
        summary="目标摘要",
        body_markdown="目标正文",
        version=1,
    )
    _insert_evidence(
        db.dsn, page_id="merge-t", version=1, message_id=m1, quote="目标证据", created_at_ms=1_100
    )
    _insert_page(
        db.dsn, page_id="merge-s", scope="user", book_id=None, version=1
    )
    baseline = _db_snapshot(db.dsn)
    with pytest.raises(MemoryPageNotFoundError) as exc_info:
        repo.admin_merge_pages(
            target_page_id="merge-t",
            page_versions=[("merge-t", 1), ("missing-page", 1)],
            title="不应合并",
            summary="摘要",
            body_markdown="正文",
            importance=3,
            reason="缺页",
            now_ms=24_000,
        )
    assert exc_info.value.code == "MEMORY_PAGE_NOT_FOUND"
    assert _db_snapshot(db.dsn) == baseline


def test_admin_merge_pages_conflicts_inactive_mixed_scope_or_version_roll_back(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(4)/§5.1（非 active、混合 scope/book、版本不符→MemoryRepoConflictError，整批回滚）。"""
    from bookfriend.novel_app.memory.repo import MemoryRepoConflictError

    db = temp_pg_db()
    repo = _init_repo(db)
    m1 = _insert_messages(db.dsn, 1)[0]
    _insert_page(
        db.dsn,
        page_id="cf-t",
        scope="book",
        book_id="book-A",
        title="目标",
        summary="目标摘要",
        body_markdown="目标正文",
        status="active",
        version=1,
    )
    _insert_evidence(
        db.dsn, page_id="cf-t", version=1, message_id=m1, quote="证据", created_at_ms=1_100
    )
    _insert_page(
        db.dsn, page_id="cf-ok", scope="book", book_id="book-A", status="active", version=1
    )
    _insert_page(
        db.dsn, page_id="cf-dormant", scope="book", book_id="book-A", status="dormant", version=1
    )
    _insert_page(
        db.dsn, page_id="cf-retired", scope="book", book_id="book-A", status="retired", version=1
    )
    _insert_page(
        db.dsn, page_id="cf-other-book", scope="book", book_id="book-B", status="active", version=1
    )
    _insert_page(
        db.dsn, page_id="cf-user", scope="user", book_id=None, status="active", version=1
    )
    _insert_page(
        db.dsn, page_id="cf-v2", scope="book", book_id="book-A", status="active", version=2
    )
    baseline = _db_snapshot(db.dsn)
    conflict_cases = [
        [("cf-t", 1), ("cf-dormant", 1)],
        [("cf-t", 1), ("cf-retired", 1)],
        [("cf-t", 1), ("cf-other-book", 1)],
        [("cf-t", 1), ("cf-user", 1)],
        [("cf-t", 99), ("cf-ok", 1)],
        [("cf-t", 1), ("cf-v2", 1)],
        [("cf-t", 1), ("cf-ok", 1), ("cf-dormant", 1)],
    ]
    for page_versions in conflict_cases:
        with pytest.raises(MemoryRepoConflictError) as exc_info:
            repo.admin_merge_pages(
                target_page_id="cf-t",
                page_versions=page_versions,
                title="不应合并",
                summary="不应合并摘要",
                body_markdown="不应合并正文",
                importance=3,
                reason="冲突合并",
                now_ms=25_000,
            )
        assert exc_info.value.code == "MEMORY_CONFLICT"
        assert _db_snapshot(db.dsn) == baseline


def test_admin_merge_pages_rejects_duplicate_missing_target_count_and_invalid_versions(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(4) + 任务契约（页数<2 或 >8、缺 target、重复页、版本非法→MemoryInvalidInputError，零副作用）。"""
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError

    db = temp_pg_db()
    repo = _init_repo(db)
    page_ids = [f"inv-{index}" for index in range(9)]
    for page_id in page_ids:
        _insert_page(
            db.dsn, page_id=page_id, scope="book", book_id="book-A", status="active", version=1
        )
    baseline = _db_snapshot(db.dsn)
    p0 = page_ids[0]
    invalid_cases: list[tuple[str, list[tuple[str, int]]]] = [
        (p0, [(p0, 1)]),
        (p0, []),
        (p0, [(page_ids[1], 1), (page_ids[2], 1)]),
        (p0, [(p0, 1), (p0, 1)]),
        (p0, [(p0, 1), (p0, 2)]),
        (p0, [(p0, 1), (page_ids[1], 1), (page_ids[1], 1)]),
        (p0, [(page_id, 1) for page_id in page_ids]),
        (p0, [(p0, 0), (page_ids[1], 1)]),
        (p0, [(p0, 1), (page_ids[1], -2)]),
    ]
    for target_page_id, page_versions in invalid_cases:
        with pytest.raises(MemoryInvalidInputError) as exc_info:
            repo.admin_merge_pages(
                target_page_id=target_page_id,
                page_versions=page_versions,
                title="不应合并",
                summary="摘要",
                body_markdown="正文",
                importance=3,
                reason="非法合并",
                now_ms=26_000,
            )
        assert exc_info.value.code == "MEMORY_INVALID_INPUT"
        assert _db_snapshot(db.dsn) == baseline


def test_admin_retire_page_active_and_dormant_success_with_revision_and_evidence_copy(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(5)（active 与 dormant 均可遗忘；retire 修订 memory_admin 快照当前内容/reason 原样；证据复制；其余字段不变）。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)
    m1, m2, m3 = _insert_messages(db.dsn, 3)
    _insert_page(
        db.dsn,
        page_id="ret-act",
        scope="book",
        book_id="book-A",
        title="活跃页",
        summary="活跃摘要",
        body_markdown="活跃正文",
        origin="auto",
        status="active",
        version=2,
        created_at_ms=111,
        updated_at_ms=222,
        importance=4,
        access_count=3,
        last_accessed_at_ms=777,
    )
    _insert_revision(
        db.dsn,
        page_id="ret-act",
        version=2,
        action="create",
        actor="b_auto",
        snapshot_title="活跃页",
        snapshot_summary="活跃摘要",
        snapshot_body="活跃正文",
        reason="",
        created_at_ms=1_000,
    )
    _insert_evidence(
        db.dsn, page_id="ret-act", version=1, message_id=m3, quote="活跃旧版证据", created_at_ms=1_000
    )
    _insert_evidence(
        db.dsn, page_id="ret-act", version=2, message_id=m2, quote="活跃二", created_at_ms=1_200
    )
    _insert_evidence(
        db.dsn, page_id="ret-act", version=2, message_id=m1, quote="活跃一", created_at_ms=1_100
    )
    _insert_page(
        db.dsn,
        page_id="ret-dor",
        scope="user",
        book_id=None,
        title="休眠页",
        summary="休眠摘要",
        body_markdown="休眠正文",
        origin="explicit",
        status="dormant",
        version=1,
        created_at_ms=333,
        updated_at_ms=444,
        importance=2,
        access_count=1,
        last_accessed_at_ms=555,
    )
    _insert_revision(
        db.dsn,
        page_id="ret-dor",
        version=1,
        action="create",
        actor="explicit_tool",
        snapshot_title="休眠页",
        snapshot_summary="休眠摘要",
        snapshot_body="休眠正文",
        reason="",
        created_at_ms=333,
    )
    _insert_evidence(
        db.dsn, page_id="ret-dor", version=1, message_id=m1, quote="休眠证据", created_at_ms=1_300
    )

    page_act = repo.admin_retire_page(
        page_id="ret-act", expected_version=2, reason="读者要求遗忘", now_ms=30_000
    )
    assert isinstance(page_act, WikiPage)
    expected_act = {
        "id": "ret-act",
        "scope": "book",
        "book_id": "book-A",
        "title": "活跃页",
        "summary": "活跃摘要",
        "body_markdown": "活跃正文",
        "origin": "auto",
        "status": "retired",
        "version": 3,
        "created_at_ms": 111,
        "updated_at_ms": 30_000,
        "importance": 4,
        "access_count": 3,
        "last_accessed_at_ms": 777,
    }
    assert _as_page_dict(page_act) == expected_act
    assert _fetch_page_row(db.dsn, "ret-act") == expected_act
    assert _fetch_revisions(db.dsn, "ret-act") == [
        {
            "page_id": "ret-act",
            "version": 2,
            "action": "create",
            "actor": "b_auto",
            "snapshot_title": "活跃页",
            "snapshot_summary": "活跃摘要",
            "snapshot_body": "活跃正文",
            "reason": "",
            "created_at_ms": 1_000,
        },
        {
            "page_id": "ret-act",
            "version": 3,
            "action": "retire",
            "actor": "memory_admin",
            "snapshot_title": "活跃页",
            "snapshot_summary": "活跃摘要",
            "snapshot_body": "活跃正文",
            "reason": "读者要求遗忘",
            "created_at_ms": 30_000,
        },
    ]
    assert _fetch_evidence(db.dsn, "ret-act", 3) == [
        {"page_id": "ret-act", "version": 3, "message_id": m1, "quote": "活跃一", "created_at_ms": 1_100},
        {"page_id": "ret-act", "version": 3, "message_id": m2, "quote": "活跃二", "created_at_ms": 1_200},
    ]
    assert _fetch_evidence(db.dsn, "ret-act", 1) == [
        {"page_id": "ret-act", "version": 1, "message_id": m3, "quote": "活跃旧版证据", "created_at_ms": 1_000}
    ]
    assert _count(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_wiki_evidence WHERE page_id = %s AND version = 3",
        ("ret-act",),
    ) == 2

    page_dor = repo.admin_retire_page(
        page_id="ret-dor", expected_version=1, reason="休眠页也可遗忘", now_ms=31_000
    )
    assert isinstance(page_dor, WikiPage)
    expected_dor = {
        "id": "ret-dor",
        "scope": "user",
        "book_id": None,
        "title": "休眠页",
        "summary": "休眠摘要",
        "body_markdown": "休眠正文",
        "origin": "explicit",
        "status": "retired",
        "version": 2,
        "created_at_ms": 333,
        "updated_at_ms": 31_000,
        "importance": 2,
        "access_count": 1,
        "last_accessed_at_ms": 555,
    }
    assert _as_page_dict(page_dor) == expected_dor
    assert _fetch_page_row(db.dsn, "ret-dor") == expected_dor
    assert _fetch_revisions(db.dsn, "ret-dor") == [
        {
            "page_id": "ret-dor",
            "version": 1,
            "action": "create",
            "actor": "explicit_tool",
            "snapshot_title": "休眠页",
            "snapshot_summary": "休眠摘要",
            "snapshot_body": "休眠正文",
            "reason": "",
            "created_at_ms": 333,
        },
        {
            "page_id": "ret-dor",
            "version": 2,
            "action": "retire",
            "actor": "memory_admin",
            "snapshot_title": "休眠页",
            "snapshot_summary": "休眠摘要",
            "snapshot_body": "休眠正文",
            "reason": "休眠页也可遗忘",
            "created_at_ms": 31_000,
        },
    ]
    assert _fetch_evidence(db.dsn, "ret-dor", 2) == [
        {"page_id": "ret-dor", "version": 2, "message_id": m1, "quote": "休眠证据", "created_at_ms": 1_300}
    ]


def test_admin_retire_page_retired_version_conflict_and_missing_roll_back(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(5)（已 retired 或版本不符→MemoryRepoConflictError；不存在→MemoryPageNotFoundError；零改动）。"""
    from bookfriend.novel_app.memory.repo import (
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
    )

    db = temp_pg_db()
    repo = _init_repo(db)
    _insert_page(
        db.dsn, page_id="retf-active", scope="user", book_id=None, status="active", version=1
    )
    _insert_page(
        db.dsn, page_id="retf-dormant", scope="user", book_id=None, status="dormant", version=1
    )
    _insert_page(
        db.dsn, page_id="retf-retired", scope="user", book_id=None, status="retired", version=1
    )
    baseline = _db_snapshot(db.dsn)

    with pytest.raises(MemoryPageNotFoundError) as exc_info:
        repo.admin_retire_page(page_id="missing", expected_version=1, reason="缺失", now_ms=32_000)
    assert exc_info.value.code == "MEMORY_PAGE_NOT_FOUND"
    assert _db_snapshot(db.dsn) == baseline

    for page_id, expected_version in (
        ("retf-retired", 1),
        ("retf-active", 99),
        ("retf-dormant", 99),
    ):
        with pytest.raises(MemoryRepoConflictError) as exc_info:
            repo.admin_retire_page(
                page_id=page_id, expected_version=expected_version, reason="冲突", now_ms=32_000
            )
        assert exc_info.value.code == "MEMORY_CONFLICT"
        assert _db_snapshot(db.dsn) == baseline


def test_admin_restore_page_dormant_and_retired_success_preserves_access_and_copies_evidence(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(6)（dormant/retired 恢复为 active；不改 access_count/last_accessed_at_ms；revive 修订 memory_admin；证据复制）。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)
    m1, m2 = _insert_messages(db.dsn, 2)
    _insert_page(
        db.dsn,
        page_id="res-dor",
        scope="book",
        book_id="book-A",
        title="休眠待恢复",
        summary="休眠摘要",
        body_markdown="休眠正文",
        origin="auto",
        status="dormant",
        version=2,
        created_at_ms=111,
        updated_at_ms=222,
        importance=4,
        access_count=5,
        last_accessed_at_ms=888,
    )
    _insert_revision(
        db.dsn,
        page_id="res-dor",
        version=2,
        action="dormant",
        actor="system_review",
        snapshot_title="休眠待恢复",
        snapshot_summary="休眠摘要",
        snapshot_body="休眠正文",
        reason="长期未复习自动休眠",
        created_at_ms=222,
    )
    _insert_evidence(
        db.dsn, page_id="res-dor", version=2, message_id=m2, quote="休眠证据二", created_at_ms=1_400
    )
    _insert_evidence(
        db.dsn, page_id="res-dor", version=2, message_id=m1, quote="休眠证据一", created_at_ms=1_300
    )
    _insert_page(
        db.dsn,
        page_id="res-ret",
        scope="user",
        book_id=None,
        title="遗忘待恢复",
        summary="遗忘摘要",
        body_markdown="遗忘正文",
        origin="auto",
        status="retired",
        version=3,
        created_at_ms=333,
        updated_at_ms=444,
        importance=2,
        access_count=1,
        last_accessed_at_ms=999,
    )
    _insert_revision(
        db.dsn,
        page_id="res-ret",
        version=3,
        action="retire",
        actor="b_auto",
        snapshot_title="遗忘待恢复",
        snapshot_summary="遗忘摘要",
        snapshot_body="遗忘正文",
        reason="旧遗忘",
        created_at_ms=444,
    )
    _insert_evidence(
        db.dsn, page_id="res-ret", version=3, message_id=m1, quote="遗忘证据", created_at_ms=1_500
    )

    page_dor = repo.admin_restore_page(
        page_id="res-dor", expected_version=2, reason="恢复记忆", now_ms=40_000
    )
    assert isinstance(page_dor, WikiPage)
    expected_dor = {
        "id": "res-dor",
        "scope": "book",
        "book_id": "book-A",
        "title": "休眠待恢复",
        "summary": "休眠摘要",
        "body_markdown": "休眠正文",
        "origin": "auto",
        "status": "active",
        "version": 3,
        "created_at_ms": 111,
        "updated_at_ms": 40_000,
        "importance": 4,
        "access_count": 5,
        "last_accessed_at_ms": 888,
    }
    assert _as_page_dict(page_dor) == expected_dor
    assert _fetch_page_row(db.dsn, "res-dor") == expected_dor
    assert _fetch_revisions(db.dsn, "res-dor") == [
        {
            "page_id": "res-dor",
            "version": 2,
            "action": "dormant",
            "actor": "system_review",
            "snapshot_title": "休眠待恢复",
            "snapshot_summary": "休眠摘要",
            "snapshot_body": "休眠正文",
            "reason": "长期未复习自动休眠",
            "created_at_ms": 222,
        },
        {
            "page_id": "res-dor",
            "version": 3,
            "action": "revive",
            "actor": "memory_admin",
            "snapshot_title": "休眠待恢复",
            "snapshot_summary": "休眠摘要",
            "snapshot_body": "休眠正文",
            "reason": "恢复记忆",
            "created_at_ms": 40_000,
        },
    ]
    assert _fetch_evidence(db.dsn, "res-dor", 3) == [
        {"page_id": "res-dor", "version": 3, "message_id": m1, "quote": "休眠证据一", "created_at_ms": 1_300},
        {"page_id": "res-dor", "version": 3, "message_id": m2, "quote": "休眠证据二", "created_at_ms": 1_400},
    ]
    assert _fetch_evidence(db.dsn, "res-dor", 2) == [
        {"page_id": "res-dor", "version": 2, "message_id": m1, "quote": "休眠证据一", "created_at_ms": 1_300},
        {"page_id": "res-dor", "version": 2, "message_id": m2, "quote": "休眠证据二", "created_at_ms": 1_400},
    ]

    page_ret = repo.admin_restore_page(
        page_id="res-ret", expected_version=3, reason="恢复遗忘页", now_ms=41_000
    )
    assert isinstance(page_ret, WikiPage)
    expected_ret = {
        "id": "res-ret",
        "scope": "user",
        "book_id": None,
        "title": "遗忘待恢复",
        "summary": "遗忘摘要",
        "body_markdown": "遗忘正文",
        "origin": "auto",
        "status": "active",
        "version": 4,
        "created_at_ms": 333,
        "updated_at_ms": 41_000,
        "importance": 2,
        "access_count": 1,
        "last_accessed_at_ms": 999,
    }
    assert _as_page_dict(page_ret) == expected_ret
    assert _fetch_page_row(db.dsn, "res-ret") == expected_ret
    assert _fetch_revisions(db.dsn, "res-ret") == [
        {
            "page_id": "res-ret",
            "version": 3,
            "action": "retire",
            "actor": "b_auto",
            "snapshot_title": "遗忘待恢复",
            "snapshot_summary": "遗忘摘要",
            "snapshot_body": "遗忘正文",
            "reason": "旧遗忘",
            "created_at_ms": 444,
        },
        {
            "page_id": "res-ret",
            "version": 4,
            "action": "revive",
            "actor": "memory_admin",
            "snapshot_title": "遗忘待恢复",
            "snapshot_summary": "遗忘摘要",
            "snapshot_body": "遗忘正文",
            "reason": "恢复遗忘页",
            "created_at_ms": 41_000,
        },
    ]
    assert _fetch_evidence(db.dsn, "res-ret", 4) == [
        {"page_id": "res-ret", "version": 4, "message_id": m1, "quote": "遗忘证据", "created_at_ms": 1_500}
    ]


def test_admin_restore_page_allows_explicit_dormant_and_retired_pages(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(6)（explicit 页亦可恢复，origin 保持 explicit）。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)
    _insert_page(
        db.dsn,
        page_id="res-exp-dor",
        scope="user",
        book_id=None,
        origin="explicit",
        status="dormant",
        version=1,
        access_count=2,
        last_accessed_at_ms=321,
    )
    _insert_page(
        db.dsn,
        page_id="res-exp-ret",
        scope="book",
        book_id="book-A",
        origin="explicit",
        status="retired",
        version=2,
        access_count=3,
        last_accessed_at_ms=654,
    )
    page1 = repo.admin_restore_page(
        page_id="res-exp-dor", expected_version=1, reason="显式休眠恢复", now_ms=42_000
    )
    page2 = repo.admin_restore_page(
        page_id="res-exp-ret", expected_version=2, reason="显式遗忘恢复", now_ms=43_000
    )
    assert isinstance(page1, WikiPage)
    assert isinstance(page2, WikiPage)
    assert page1.status == "active"
    assert page1.origin == "explicit"
    assert page1.version == 2
    assert page1.access_count == 2
    assert page1.last_accessed_at_ms == 321
    assert page1.updated_at_ms == 42_000
    assert page2.status == "active"
    assert page2.origin == "explicit"
    assert page2.version == 3
    assert page2.access_count == 3
    assert page2.last_accessed_at_ms == 654
    assert page2.updated_at_ms == 43_000
    assert _fetch_revisions(db.dsn, "res-exp-dor") == [
        {
            "page_id": "res-exp-dor",
            "version": 2,
            "action": "revive",
            "actor": "memory_admin",
            "snapshot_title": "标题",
            "snapshot_summary": "摘要",
            "snapshot_body": "正文",
            "reason": "显式休眠恢复",
            "created_at_ms": 42_000,
        }
    ]
    assert _fetch_revisions(db.dsn, "res-exp-ret") == [
        {
            "page_id": "res-exp-ret",
            "version": 3,
            "action": "revive",
            "actor": "memory_admin",
            "snapshot_title": "标题",
            "snapshot_summary": "摘要",
            "snapshot_body": "正文",
            "reason": "显式遗忘恢复",
            "created_at_ms": 43_000,
        }
    ]


def test_admin_restore_page_active_version_conflict_and_missing_roll_back(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(6)（active 或版本不符→MemoryRepoConflictError；不存在→MemoryPageNotFoundError；零改动）。"""
    from bookfriend.novel_app.memory.repo import (
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
    )

    db = temp_pg_db()
    repo = _init_repo(db)
    _insert_page(
        db.dsn, page_id="resf-active", scope="user", book_id=None, status="active", version=1
    )
    _insert_page(
        db.dsn, page_id="resf-dormant", scope="user", book_id=None, status="dormant", version=1
    )
    _insert_page(
        db.dsn, page_id="resf-retired", scope="user", book_id=None, status="retired", version=2
    )
    baseline = _db_snapshot(db.dsn)

    with pytest.raises(MemoryPageNotFoundError) as exc_info:
        repo.admin_restore_page(page_id="missing", expected_version=1, reason="缺失", now_ms=44_000)
    assert exc_info.value.code == "MEMORY_PAGE_NOT_FOUND"
    assert _db_snapshot(db.dsn) == baseline

    for page_id, expected_version in (
        ("resf-active", 1),
        ("resf-dormant", 99),
        ("resf-retired", 1),
    ):
        with pytest.raises(MemoryRepoConflictError) as exc_info:
            repo.admin_restore_page(
                page_id=page_id, expected_version=expected_version, reason="冲突", now_ms=44_000
            )
        assert exc_info.value.code == "MEMORY_CONFLICT"
        assert _db_snapshot(db.dsn) == baseline


def test_admin_revert_page_restores_only_content_writes_revision_and_copies_evidence(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(7)（仅恢复 title/summary/body；scope/book/importance/status/origin 不变；version+1；update/memory_admin；reason="回退至 v{target}：{reason}"；证据复制）。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)
    m1, m2, m3 = _insert_messages(db.dsn, 3)
    _insert_page(
        db.dsn,
        page_id="rev-1",
        scope="book",
        book_id="book-A",
        title="当前标题",
        summary="当前摘要",
        body_markdown="当前正文",
        origin="explicit",
        status="active",
        version=4,
        created_at_ms=111,
        updated_at_ms=222,
        importance=4,
        access_count=6,
        last_accessed_at_ms=777,
        embedding=_vector_text(_basis_vector_1792(0)),
        embedding_version=4,
    )
    revisions_before = [
        ("rev-1", 1, "create", "b_auto", "首版标题", "首版摘要", "首版正文", "", 100),
        ("rev-1", 2, "update", "b_auto", "v2标题", "v2摘要", "v2正文", "第二版", 200),
        ("rev-1", 3, "update", "system_review", "v3标题", "v3摘要", "v3正文", "第三版", 300),
        ("rev-1", 4, "revive", "system_review", "当前标题", "当前摘要", "当前正文", "唤醒", 400),
    ]
    for page_id, version, action, actor, st, ss, sb, reason, created in revisions_before:
        _insert_revision(
            db.dsn,
            page_id=page_id,
            version=version,
            action=action,
            actor=actor,
            snapshot_title=st,
            snapshot_summary=ss,
            snapshot_body=sb,
            reason=reason,
            created_at_ms=created,
        )
    _insert_evidence(
        db.dsn, page_id="rev-1", version=2, message_id=m3, quote="旧版证据", created_at_ms=1_200
    )
    _insert_evidence(
        db.dsn, page_id="rev-1", version=4, message_id=m2, quote="当前证据二", created_at_ms=2_200
    )
    _insert_evidence(
        db.dsn, page_id="rev-1", version=4, message_id=m1, quote="当前证据一", created_at_ms=2_100
    )

    page = repo.admin_revert_page(
        page_id="rev-1",
        expected_version=4,
        target_version=2,
        reason="改回旧版",
        now_ms=50_000,
    )
    assert isinstance(page, WikiPage)
    expected = {
        "id": "rev-1",
        "scope": "book",
        "book_id": "book-A",
        "title": "v2标题",
        "summary": "v2摘要",
        "body_markdown": "v2正文",
        "origin": "explicit",
        "status": "active",
        "version": 5,
        "created_at_ms": 111,
        "updated_at_ms": 50_000,
        "importance": 4,
        "access_count": 6,
        "last_accessed_at_ms": 777,
    }
    assert _as_page_dict(page) == expected
    assert _fetch_page_row(db.dsn, "rev-1") == expected

    expected_revisions = [
        {
            "page_id": page_id,
            "version": version,
            "action": action,
            "actor": actor,
            "snapshot_title": st,
            "snapshot_summary": ss,
            "snapshot_body": sb,
            "reason": reason,
            "created_at_ms": created,
        }
        for page_id, version, action, actor, st, ss, sb, reason, created in revisions_before
    ]
    expected_revisions.append(
        {
            "page_id": "rev-1",
            "version": 5,
            "action": "update",
            "actor": "memory_admin",
            "snapshot_title": "v2标题",
            "snapshot_summary": "v2摘要",
            "snapshot_body": "v2正文",
            "reason": "回退至 v2：改回旧版",
            "created_at_ms": 50_000,
        }
    )
    assert _fetch_revisions(db.dsn, "rev-1") == expected_revisions

    assert _fetch_evidence(db.dsn, "rev-1", 5) == [
        {"page_id": "rev-1", "version": 5, "message_id": m1, "quote": "当前证据一", "created_at_ms": 2_100},
        {"page_id": "rev-1", "version": 5, "message_id": m2, "quote": "当前证据二", "created_at_ms": 2_200},
    ]
    assert _fetch_evidence(db.dsn, "rev-1", 4) == [
        {"page_id": "rev-1", "version": 4, "message_id": m1, "quote": "当前证据一", "created_at_ms": 2_100},
        {"page_id": "rev-1", "version": 4, "message_id": m2, "quote": "当前证据二", "created_at_ms": 2_200},
    ]
    assert _fetch_evidence(db.dsn, "rev-1", 2) == [
        {"page_id": "rev-1", "version": 2, "message_id": m3, "quote": "旧版证据", "created_at_ms": 1_200}
    ]
    assert _count(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_wiki_evidence WHERE page_id = %s AND version = 5",
        ("rev-1",),
    ) == 2
    embedding_row = _fetchall(
        db.dsn,
        "SELECT embedding_version, embedding IS NULL AS embedding_is_null "
        "FROM memory_wiki_pages WHERE id = %s",
        ("rev-1",),
    )
    assert embedding_row == [{"embedding_version": 4, "embedding_is_null": False}]
    assert _cosine_similarity(db.dsn, "rev-1", _basis_vector_1792(0)) == pytest.approx(
        1.0, abs=1e-6
    )


def test_admin_revert_page_rejects_bad_target_version_state_conflict_and_missing_roll_back(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-admin-architecture §5.2(7)（页不存在→MemoryPageNotFoundError；非 active/版本不符/target_version<=0 或 >=当前/目标修订不存在→MemoryRepoConflictError；零改动）。"""
    from bookfriend.novel_app.memory.repo import (
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
    )

    db = temp_pg_db()
    repo = _init_repo(db)
    m1 = _insert_messages(db.dsn, 1)[0]
    _insert_page(
        db.dsn,
        page_id="revf-act",
        scope="user",
        book_id=None,
        status="active",
        version=3,
        title="当前标题",
        summary="当前摘要",
        body_markdown="当前正文",
    )
    _insert_revision(
        db.dsn,
        page_id="revf-act",
        version=1,
        action="create",
        actor="b_auto",
        snapshot_title="v1标题",
        snapshot_summary="v1摘要",
        snapshot_body="v1正文",
        created_at_ms=100,
    )
    _insert_revision(
        db.dsn,
        page_id="revf-act",
        version=2,
        action="update",
        actor="b_auto",
        snapshot_title="v2旧标题",
        snapshot_summary="v2旧摘要",
        snapshot_body="v2旧正文",
        reason="旧版",
        created_at_ms=200,
    )
    _insert_evidence(
        db.dsn, page_id="revf-act", version=3, message_id=m1, quote="当前证据", created_at_ms=3_000
    )
    _insert_page(
        db.dsn,
        page_id="revf-dormant",
        scope="user",
        book_id=None,
        status="dormant",
        version=2,
    )
    _insert_revision(
        db.dsn,
        page_id="revf-dormant",
        version=1,
        action="create",
        actor="b_auto",
        snapshot_title="休眠v1",
        snapshot_summary="休眠v1摘要",
        snapshot_body="休眠v1正文",
        created_at_ms=100,
    )
    _insert_page(
        db.dsn,
        page_id="revf-retired",
        scope="user",
        book_id=None,
        status="retired",
        version=2,
    )
    _insert_revision(
        db.dsn,
        page_id="revf-retired",
        version=1,
        action="create",
        actor="b_auto",
        snapshot_title="遗忘v1",
        snapshot_summary="遗忘v1摘要",
        snapshot_body="遗忘v1正文",
        created_at_ms=100,
    )
    _insert_page(
        db.dsn,
        page_id="revf-notarget",
        scope="user",
        book_id=None,
        status="active",
        version=3,
    )
    _insert_revision(
        db.dsn,
        page_id="revf-notarget",
        version=1,
        action="create",
        actor="b_auto",
        snapshot_title="无目标v1",
        snapshot_summary="无目标摘要",
        snapshot_body="无目标正文",
        created_at_ms=100,
    )
    baseline = _db_snapshot(db.dsn)

    with pytest.raises(MemoryPageNotFoundError) as exc_info:
        repo.admin_revert_page(
            page_id="missing", expected_version=2, target_version=1, reason="缺失", now_ms=51_000
        )
    assert exc_info.value.code == "MEMORY_PAGE_NOT_FOUND"
    assert _db_snapshot(db.dsn) == baseline

    conflict_cases = [
        ("revf-act", 99, 2),
        ("revf-dormant", 2, 1),
        ("revf-retired", 2, 1),
        ("revf-act", 3, 0),
        ("revf-act", 3, -1),
        ("revf-act", 3, 3),
        ("revf-act", 3, 4),
        ("revf-notarget", 3, 2),
    ]
    for page_id, expected_version, target_version in conflict_cases:
        with pytest.raises(MemoryRepoConflictError) as exc_info:
            repo.admin_revert_page(
                page_id=page_id,
                expected_version=expected_version,
                target_version=target_version,
                reason="冲突回退",
                now_ms=51_000,
            )
        assert exc_info.value.code == "MEMORY_CONFLICT"
        assert _db_snapshot(db.dsn) == baseline
