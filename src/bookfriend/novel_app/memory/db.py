"""PostgreSQL 连接、事务上下文与幂等 DDL（Spec v2 §5）。

DSN 由 `psycopg.conninfo.make_conninfo` 组装，连接失败日志只记录 host/port/dbname/异常类名，
不输出含密码的连接串；事务内异常自然回滚并向上抛出。
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from . import constants
from .config import MemorySettings
from .repo import MemoryConfigError

log = logging.getLogger(__name__)


def make_memory_conninfo(settings: MemorySettings) -> str:
    return make_conninfo(
        host=settings.pg_host,
        port=settings.pg_port,
        dbname=settings.pg_db,
        user=settings.pg_user,
        password=settings.pg_password,
        connect_timeout=constants.MEMORY_PG_CONNECT_TIMEOUT_S,
        options=f"-c statement_timeout={constants.MEMORY_PG_STATEMENT_TIMEOUT_MS}",
    )


@contextmanager
def db_connection(settings: MemorySettings) -> Iterator[psycopg.Connection]:
    conninfo = make_memory_conninfo(settings)
    try:
        conn = psycopg.connect(
            conninfo, autocommit=False, row_factory=dict_row
        )
    except Exception as exc:
        log.warning(
            "memory db connect failed: host=%s port=%s dbname=%s error=%s",
            settings.pg_host,
            settings.pg_port,
            settings.pg_db,
            type(exc).__name__,
        )
        raise
    try:
        with conn:
            yield conn
    finally:
        conn.close()


@contextmanager
def db_transaction(settings: MemorySettings) -> Iterator[psycopg.Connection]:
    with db_connection(settings) as conn:
        with conn.transaction():
            yield conn


# vector 列维度由 constants.EMBEDDING_DIM 通过 f-string 注入（DDL 内唯一允许的字符串注入例外）
_CONVERSATIONS_DDL = f"""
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
    embedding vector({constants.EMBEDDING_DIM}),
    UNIQUE (session_id, seq)
);
"""

_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS memory_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    _CONVERSATIONS_DDL,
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


def ensure_schema(conn: psycopg.Connection) -> None:
    """单事务幂等建表/建索引并校验 memory_meta.schema_version。"""
    expected_version = str(constants.MEMORY_SCHEMA_VERSION)
    with conn.transaction():
        with conn.cursor() as cursor:
            cursor.execute("CREATE EXTENSION IF NOT EXISTS vector")
            for statement in _SCHEMA_STATEMENTS:
                cursor.execute(statement)
        with conn.cursor(row_factory=dict_row) as cursor:
            row = cursor.execute(
                "SELECT value FROM memory_meta WHERE key = %s",
                ("schema_version",),
            ).fetchone()
            if row is None:
                cursor.execute(
                    "INSERT INTO memory_meta (key, value) VALUES (%s, %s) "
                    "ON CONFLICT (key) DO NOTHING",
                    ("schema_version", expected_version),
                )
                row = cursor.execute(
                    "SELECT value FROM memory_meta WHERE key = %s",
                    ("schema_version",),
                ).fetchone()
        if row is None or row["value"] != expected_version:
            raise MemoryConfigError("记忆库结构版本不受支持")


__all__ = ["db_connection", "db_transaction", "ensure_schema", "make_memory_conninfo"]
