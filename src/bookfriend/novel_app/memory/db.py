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


_META_DDL = """
CREATE TABLE IF NOT EXISTS memory_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
)
"""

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

# Schema v2 完整表定义（V3 §2.1 / §2.2）
_WIKI_PAGES_DDL = f"""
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
    embedding vector({constants.EMBEDDING_DIM}),
    embedding_version INTEGER NOT NULL DEFAULT 0 CHECK (embedding_version >= 0),
    importance SMALLINT NOT NULL DEFAULT 3 CHECK (importance BETWEEN 1 AND 5),
    access_count INTEGER NOT NULL DEFAULT 0 CHECK (access_count >= 0),
    last_accessed_at_ms BIGINT,
    CONSTRAINT memory_wiki_scope_book_check CHECK (
        (scope = 'user' AND book_id IS NULL)
        OR (scope = 'book' AND book_id IS NOT NULL)
    )
)
"""

_WIKI_REVISIONS_DDL = """
CREATE TABLE IF NOT EXISTS memory_wiki_revisions (
    id BIGSERIAL PRIMARY KEY,
    page_id TEXT NOT NULL REFERENCES memory_wiki_pages(id) ON DELETE RESTRICT,
    version INTEGER NOT NULL,
    action TEXT NOT NULL
        CHECK (action IN ('create', 'update', 'retire', 'dormant', 'revive')),
    actor TEXT NOT NULL
        CHECK (actor IN ('b_auto', 'explicit_tool', 'system_review', 'memory_admin')),
    snapshot_title TEXT NOT NULL,
    snapshot_summary TEXT NOT NULL,
    snapshot_body TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at_ms BIGINT NOT NULL
)
"""

# 证据表外键：V3 §2.2 语义为“被证据引用的页/消息不可物理删除”。
# 用 ON DELETE NO ACTION（拒绝删除且报 23503 foreign_key_violation）而非 RESTRICT
# （23001 restrict_violation）：两者都阻止物理删除，但冻结契约测试断言
# psycopg.errors.ForeignKeyViolation，故这里选择同语义的 NO ACTION。
_WIKI_EVIDENCE_DDL = """
CREATE TABLE IF NOT EXISTS memory_wiki_evidence (
    id BIGSERIAL PRIMARY KEY,
    page_id TEXT NOT NULL REFERENCES memory_wiki_pages(id) ON DELETE NO ACTION,
    version INTEGER NOT NULL CHECK (version >= 1),
    message_id BIGINT NOT NULL REFERENCES memory_conversations(id) ON DELETE NO ACTION,
    quote TEXT NOT NULL,
    created_at_ms BIGINT NOT NULL,
    UNIQUE (page_id, version, message_id)
)
"""

_TABLE_DDL: tuple[str, ...] = (
    _META_DDL,
    _CONVERSATIONS_DDL,
    _WIKI_PAGES_DDL,
    _WIKI_REVISIONS_DDL,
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
    _WIKI_EVIDENCE_DDL,
)

# v1 → v2 幂等迁移（V3 §2.3）：补齐新列并替换旧 CHECK 约束名（PG 自动命名规则与 v1 DDL 一致）
_MIGRATION_V1_STATEMENTS: tuple[str, ...] = (
    # memory_wiki_pages 新列（旧行由 DEFAULT 回填 importance=3 / access_count=0 / embedding_version=0）
    f"""
    ALTER TABLE memory_wiki_pages
        ADD COLUMN IF NOT EXISTS embedding vector({constants.EMBEDDING_DIM})
    """,
    """
    ALTER TABLE memory_wiki_pages
        ADD COLUMN IF NOT EXISTS embedding_version INTEGER NOT NULL DEFAULT 0
    """,
    """
    ALTER TABLE memory_wiki_pages
        ADD COLUMN IF NOT EXISTS importance SMALLINT NOT NULL DEFAULT 3
    """,
    """
    ALTER TABLE memory_wiki_pages
        ADD COLUMN IF NOT EXISTS access_count INTEGER NOT NULL DEFAULT 0
    """,
    """
    ALTER TABLE memory_wiki_pages
        ADD COLUMN IF NOT EXISTS last_accessed_at_ms BIGINT
    """,
    # 页状态约束：允许 dormant
    """
    ALTER TABLE memory_wiki_pages
        DROP CONSTRAINT IF EXISTS memory_wiki_pages_status_check
    """,
    """
    ALTER TABLE memory_wiki_pages
        ADD CONSTRAINT memory_wiki_pages_status_check
        CHECK (status IN ('active', 'dormant', 'retired'))
    """,
    # 新列约束（显式命名，避免 PG 自动命名歧义）
    """
    ALTER TABLE memory_wiki_pages
        DROP CONSTRAINT IF EXISTS memory_wiki_pages_embedding_version_check
    """,
    """
    ALTER TABLE memory_wiki_pages
        ADD CONSTRAINT memory_wiki_pages_embedding_version_check
        CHECK (embedding_version >= 0)
    """,
    """
    ALTER TABLE memory_wiki_pages
        DROP CONSTRAINT IF EXISTS memory_wiki_pages_importance_check
    """,
    """
    ALTER TABLE memory_wiki_pages
        ADD CONSTRAINT memory_wiki_pages_importance_check
        CHECK (importance BETWEEN 1 AND 5)
    """,
    """
    ALTER TABLE memory_wiki_pages
        DROP CONSTRAINT IF EXISTS memory_wiki_pages_access_count_check
    """,
    """
    ALTER TABLE memory_wiki_pages
        ADD CONSTRAINT memory_wiki_pages_access_count_check
        CHECK (access_count >= 0)
    """,
    # 修订约束：允许 dormant/revive 与 system_review
    """
    ALTER TABLE memory_wiki_revisions
        DROP CONSTRAINT IF EXISTS memory_wiki_revisions_action_check
    """,
    """
    ALTER TABLE memory_wiki_revisions
        ADD CONSTRAINT memory_wiki_revisions_action_check
        CHECK (action IN ('create', 'update', 'retire', 'dormant', 'revive'))
    """,
    """
    ALTER TABLE memory_wiki_revisions
        DROP CONSTRAINT IF EXISTS memory_wiki_revisions_actor_check
    """,
    """
    ALTER TABLE memory_wiki_revisions
        ADD CONSTRAINT memory_wiki_revisions_actor_check
        CHECK (actor IN ('b_auto', 'explicit_tool', 'system_review'))
    """,
)

# v2 → v3 幂等迁移（memory-admin-architecture §3.2）：仅放宽 revisions.actor 约束，允许记忆管理员写入
_MIGRATION_V2_TO_V3_STATEMENTS: tuple[str, ...] = (
    """
    ALTER TABLE memory_wiki_revisions
        DROP CONSTRAINT IF EXISTS memory_wiki_revisions_actor_check
    """,
    """
    ALTER TABLE memory_wiki_revisions
        ADD CONSTRAINT memory_wiki_revisions_actor_check
        CHECK (actor IN ('b_auto', 'explicit_tool', 'system_review', 'memory_admin'))
    """,
)

_INDEX_DDL: tuple[str, ...] = (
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


def _read_schema_version(conn: psycopg.Connection) -> str | None:
    with conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            "SELECT value FROM memory_meta WHERE key = %s",
            ("schema_version",),
        ).fetchone()
    return None if row is None else str(row["value"])


def ensure_schema(conn: psycopg.Connection) -> None:
    """单事务幂等建表/v1→v3 迁移/建索引，并校验 memory_meta.schema_version（V3 §2.3 + 管理员 §3.2）。"""
    expected_version = str(constants.MEMORY_SCHEMA_VERSION)
    with conn.transaction():
        with conn.cursor() as cursor:
            cursor.execute("CREATE EXTENSION IF NOT EXISTS vector")
            cursor.execute(_META_DDL)
        current_version = _read_schema_version(conn)
        if current_version not in (None, "1", "2", expected_version):
            # 未知版本：不改表、不重建、不清空数据（整个事务随异常回滚）
            raise MemoryConfigError("记忆库结构版本不受支持")
        with conn.cursor() as cursor:
            if current_version == "1":
                # 先迁移旧表（加列/换约束），再继续后续版本迁移
                for statement in _MIGRATION_V1_STATEMENTS:
                    cursor.execute(statement)
            if current_version in ("1", "2"):
                # v2→v3：仅放宽 revisions.actor 约束
                for statement in _MIGRATION_V2_TO_V3_STATEMENTS:
                    cursor.execute(statement)
            for statement in _TABLE_DDL:
                cursor.execute(statement)
            for statement in _INDEX_DDL:
                cursor.execute(statement)
            if current_version in ("1", "2"):
                cursor.execute(
                    "UPDATE memory_meta SET value = %s WHERE key = %s",
                    (expected_version, "schema_version"),
                )
            elif current_version is None:
                cursor.execute(
                    "INSERT INTO memory_meta (key, value) VALUES (%s, %s) "
                    "ON CONFLICT (key) DO NOTHING",
                    ("schema_version", expected_version),
                )
        final_version = _read_schema_version(conn)
        if final_version != expected_version:
            raise MemoryConfigError("记忆库结构版本不受支持")


__all__ = ["db_connection", "db_transaction", "ensure_schema", "make_memory_conninfo"]
