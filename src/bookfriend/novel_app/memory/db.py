"""SQLite 记忆库连接、事务与 schema（Schema v6：无 FTS5/向量）。

单文件数据库位于 ``MemorySettings.db_path``；每个调用按需打开连接（WAL、foreign_keys=ON、
busy_timeout），多语句原子写用 ``db_transaction``（BEGIN IMMEDIATE 串行化写者）。
Schema v8 在无 FTS5 基础上新增独立记忆点三表、抽取任务结果列；保留 wiki/画像/书本提示词/任务/墓碑。
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from . import constants
from .config import MemorySettings
from .repo import MemoryConfigError

log = logging.getLogger(__name__)

_LITERAL_SCHEMA_VERSION = "8"
_MIGRATABLE_VERSIONS = frozenset({"4", "5", "6", "7"})

_META_DDL = """
CREATE TABLE IF NOT EXISTS memory_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
)
"""

_CONVERSATIONS_DDL = """
CREATE TABLE IF NOT EXISTS memory_conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    book_id TEXT,
    turn_index INTEGER NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    kind TEXT NOT NULL CHECK (kind IN ('user', 'reply', 'progress')),
    content TEXT NOT NULL,
    created_at_ms INTEGER NOT NULL,
    memory_processed INTEGER NOT NULL DEFAULT 0
        CHECK (memory_processed IN (0, 1)),
    UNIQUE (session_id, seq)
)
"""

_INGEST_CURSORS_DDL = """
CREATE TABLE IF NOT EXISTS memory_ingest_cursors (
    session_id TEXT PRIMARY KEY,
    last_seq INTEGER NOT NULL DEFAULT -1,
    book_id TEXT,
    byte_offset INTEGER NOT NULL DEFAULT 0 CHECK (byte_offset >= 0),
    turn_counter INTEGER NOT NULL DEFAULT 0 CHECK (turn_counter >= 0),
    updated_at_ms INTEGER NOT NULL
)
"""

_BATCHES_STATE_DDL = """
CREATE TABLE IF NOT EXISTS memory_batches_state (
    state_key TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    updated_at_ms INTEGER NOT NULL
)
"""

_WIKI_PAGES_DDL = """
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
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    importance INTEGER NOT NULL DEFAULT 3 CHECK (importance BETWEEN 1 AND 5),
    access_count INTEGER NOT NULL DEFAULT 0 CHECK (access_count >= 0),
    last_accessed_at_ms INTEGER,
    CONSTRAINT memory_wiki_scope_book_check CHECK (
        (scope = 'user' AND book_id IS NULL)
        OR (scope = 'book' AND book_id IS NOT NULL)
    )
)
"""

_WIKI_REVISIONS_DDL = """
CREATE TABLE IF NOT EXISTS memory_wiki_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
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
    created_at_ms INTEGER NOT NULL
)
"""

_WIKI_EVIDENCE_DDL = """
CREATE TABLE IF NOT EXISTS memory_wiki_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    page_id TEXT NOT NULL REFERENCES memory_wiki_pages(id) ON DELETE RESTRICT,
    version INTEGER NOT NULL CHECK (version >= 1),
    message_id INTEGER NOT NULL REFERENCES memory_conversations(id) ON DELETE RESTRICT,
    quote TEXT NOT NULL,
    created_at_ms INTEGER NOT NULL,
    UNIQUE (page_id, version, message_id)
)
"""

_BOOK_PROMPTS_DDL = """
CREATE TABLE IF NOT EXISTS memory_book_prompts (
    book_id TEXT PRIMARY KEY,
    prompt TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    updated_at_ms INTEGER NOT NULL,
    updated_by TEXT NOT NULL CHECK (updated_by IN ('auto_feedback', 'manual')),
    reason TEXT NOT NULL DEFAULT ''
)
"""

_BOOK_PROMPT_REVISIONS_DDL = """
CREATE TABLE IF NOT EXISTS memory_book_prompt_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    prompt TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL CHECK (actor IN ('b_auto', 'manual')),
    created_at_ms INTEGER NOT NULL,
    evidence_message_ids TEXT NOT NULL DEFAULT '[]',
    UNIQUE (book_id, version)
)
"""

_PROFILE_ITEMS_DDL = """
CREATE TABLE IF NOT EXISTS memory_user_profile_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL CHECK (category IN (
        'communication_style', 'reading_taste', 'thinking_habits', 'general_convention'
    )),
    content TEXT NOT NULL,
    importance INTEGER NOT NULL DEFAULT 3 CHECK (importance BETWEEN 1 AND 5),
    origin TEXT NOT NULL DEFAULT 'auto' CHECK (origin IN ('auto', 'explicit')),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'dormant', 'retired')),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    access_count INTEGER NOT NULL DEFAULT 0 CHECK (access_count >= 0),
    last_accessed_at_ms INTEGER,
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL
)
"""

_PROFILE_REVISIONS_DDL = """
CREATE TABLE IF NOT EXISTS memory_user_profile_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES memory_user_profile_items(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('create', 'update', 'retire')),
    actor TEXT NOT NULL CHECK (actor IN ('b_auto', 'manual')),
    snapshot_category TEXT NOT NULL,
    snapshot_content TEXT NOT NULL,
    snapshot_importance INTEGER NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at_ms INTEGER NOT NULL
)
"""

_PROFILE_EVIDENCE_DDL = """
CREATE TABLE IF NOT EXISTS memory_user_profile_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES memory_user_profile_items(id) ON DELETE CASCADE,
    version INTEGER NOT NULL CHECK (version >= 1),
    message_id INTEGER NOT NULL REFERENCES memory_conversations(id) ON DELETE RESTRICT,
    quote TEXT NOT NULL,
    created_at_ms INTEGER NOT NULL,
    UNIQUE (item_id, version, message_id)
)
"""

_EXTRACT_JOBS_DDL = """
CREATE TABLE IF NOT EXISTS memory_extract_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key TEXT NOT NULL UNIQUE,
    book_id TEXT,
    session_id TEXT,
    trigger TEXT NOT NULL CHECK (trigger IN ('compaction', 'threshold', 'manual')),
    compaction_seq INTEGER,
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'applied', 'partial', 'failed'))
        DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_error TEXT,
    applied_operations INTEGER NOT NULL DEFAULT 0 CHECK (applied_operations >= 0),
    profile_updates_applied INTEGER NOT NULL DEFAULT 0
        CHECK (profile_updates_applied >= 0),
    memory_points_applied INTEGER NOT NULL DEFAULT 0
        CHECK (memory_points_applied >= 0),
    prompt_updated INTEGER NOT NULL DEFAULT 0 CHECK (prompt_updated IN (0, 1)),
    prompt_decision_reason TEXT NOT NULL DEFAULT '',
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL
)
"""

_POINTS_DDL = """
CREATE TABLE IF NOT EXISTS memory_points (
    id TEXT PRIMARY KEY,
    scope TEXT NOT NULL CHECK (scope IN ('user', 'book')),
    book_id TEXT,
    content TEXT NOT NULL,
    importance INTEGER NOT NULL DEFAULT 3 CHECK (importance BETWEEN 1 AND 5),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'dormant', 'retired')),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    access_count INTEGER NOT NULL DEFAULT 0 CHECK (access_count >= 0),
    last_accessed_at_ms INTEGER,
    CONSTRAINT memory_point_scope_book_check CHECK (
        (scope = 'user' AND book_id IS NULL)
        OR (scope = 'book' AND book_id IS NOT NULL)
    )
)
"""

_POINT_REVISIONS_DDL = """
CREATE TABLE IF NOT EXISTS memory_point_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    point_id TEXT NOT NULL REFERENCES memory_points(id) ON DELETE RESTRICT,
    version INTEGER NOT NULL,
    action TEXT NOT NULL
        CHECK (action IN ('create', 'update', 'retire', 'dormant', 'revive')),
    actor TEXT NOT NULL
        CHECK (actor IN ('b_auto', 'system_review', 'memory_admin')),
    snapshot_content TEXT NOT NULL,
    snapshot_importance INTEGER NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at_ms INTEGER NOT NULL
)
"""

_POINT_EVIDENCE_DDL = """
CREATE TABLE IF NOT EXISTS memory_point_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    point_id TEXT NOT NULL REFERENCES memory_points(id) ON DELETE RESTRICT,
    version INTEGER NOT NULL CHECK (version >= 1),
    message_id INTEGER NOT NULL REFERENCES memory_conversations(id) ON DELETE RESTRICT,
    quote TEXT NOT NULL,
    created_at_ms INTEGER NOT NULL,
    UNIQUE (point_id, version, message_id)
)
"""

_DELETED_SESSIONS_DDL = """
CREATE TABLE IF NOT EXISTS memory_deleted_sessions (
    session_id TEXT PRIMARY KEY,
    deleted_at_ms INTEGER NOT NULL
)
"""

_TABLE_DDL: tuple[str, ...] = (
    _META_DDL,
    _CONVERSATIONS_DDL,
    _INGEST_CURSORS_DDL,
    _BATCHES_STATE_DDL,
    _WIKI_PAGES_DDL,
    _WIKI_REVISIONS_DDL,
    _WIKI_EVIDENCE_DDL,
    _BOOK_PROMPTS_DDL,
    _BOOK_PROMPT_REVISIONS_DDL,
    _PROFILE_ITEMS_DDL,
    _PROFILE_REVISIONS_DDL,
    _PROFILE_EVIDENCE_DDL,
    _POINTS_DDL,
    _POINT_REVISIONS_DDL,
    _POINT_EVIDENCE_DDL,
    _EXTRACT_JOBS_DDL,
    _DELETED_SESSIONS_DDL,
)

_INDEX_DDL: tuple[str, ...] = (
    """
    CREATE INDEX IF NOT EXISTS idx_memory_conv_unprocessed
        ON memory_conversations (book_id, turn_index, id)
        WHERE memory_processed = 0
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_conv_book_created
        ON memory_conversations (book_id, created_at_ms DESC, id DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_wiki_active_scope
        ON memory_wiki_pages (scope, book_id, updated_at_ms DESC, id ASC)
        WHERE status = 'active'
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_revisions_page
        ON memory_wiki_revisions (page_id, version DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_evidence_page_version
        ON memory_wiki_evidence (page_id, version DESC, message_id ASC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_profile_status
        ON memory_user_profile_items (status, importance DESC, updated_at_ms DESC, id ASC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_extract_jobs_status
        ON memory_extract_jobs (status, created_at_ms ASC, id ASC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_points_active_scope
        ON memory_points (scope, book_id, updated_at_ms DESC, id ASC)
        WHERE status = 'active'
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_point_revisions_point
        ON memory_point_revisions (point_id, version DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_point_evidence_point_version
        ON memory_point_evidence (point_id, version DESC, message_id ASC)
    """,
)


def db_path(settings: MemorySettings) -> Path:
    configured = getattr(settings, "db_path", "")
    if isinstance(configured, str) and configured.strip():
        return Path(configured.strip())
    raise MemoryConfigError("记忆库路径未配置")


def _connect(settings: MemorySettings) -> sqlite3.Connection:
    path = db_path(settings)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MemoryConfigError("记忆库目录不可写") from exc
    try:
        conn = sqlite3.connect(
            str(path),
            timeout=constants.SQLITE_BUSY_TIMEOUT_MS / 1000.0,
            isolation_level=None,
        )
    except sqlite3.Error as exc:
        log.warning("sqlite memory connect failed: %s", type(exc).__name__)
        raise MemoryConfigError("记忆库无法打开") from exc
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {int(constants.SQLITE_BUSY_TIMEOUT_MS)}")
    return conn


@contextmanager
def db_connection(settings: MemorySettings) -> Iterator[sqlite3.Connection]:
    conn = _connect(settings)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def db_transaction(settings: MemorySettings) -> Iterator[sqlite3.Connection]:
    conn = _connect(settings)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")
    finally:
        conn.close()


def _read_schema_version(conn: sqlite3.Connection) -> str | None:
    row = conn.execute(
        "SELECT value FROM memory_meta WHERE key = ?", ("schema_version",)
    ).fetchone()
    return None if row is None else str(row["value"])


def _cursor_columns(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("PRAGMA table_info(memory_ingest_cursors)").fetchall()
    return {str(row[1]) for row in rows}


def _extract_job_columns(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("PRAGMA table_info(memory_extract_jobs)").fetchall()
    return {str(row[1]) for row in rows}


_REQUIRED_JOB_RESULT_COLUMNS: tuple[tuple[str, str], ...] = (
    (
        "applied_operations",
        "INTEGER NOT NULL DEFAULT 0 CHECK (applied_operations >= 0)",
    ),
    (
        "profile_updates_applied",
        "INTEGER NOT NULL DEFAULT 0 CHECK (profile_updates_applied >= 0)",
    ),
    (
        "memory_points_applied",
        "INTEGER NOT NULL DEFAULT 0 CHECK (memory_points_applied >= 0)",
    ),
    (
        "prompt_updated",
        "INTEGER NOT NULL DEFAULT 0 CHECK (prompt_updated IN (0, 1))",
    ),
    (
        "prompt_decision_reason",
        "TEXT NOT NULL DEFAULT ''",
    ),
)


def _migrate_to_v8(conn: sqlite3.Connection, from_version: str) -> None:
    if from_version == "4":
        columns = _cursor_columns(conn)
        if "byte_offset" not in columns:
            conn.execute(
                "ALTER TABLE memory_ingest_cursors ADD COLUMN byte_offset "
                "INTEGER NOT NULL DEFAULT 0 CHECK (byte_offset >= 0)"
            )
        if "turn_counter" not in columns:
            conn.execute(
                "ALTER TABLE memory_ingest_cursors ADD COLUMN turn_counter "
                "INTEGER NOT NULL DEFAULT 0 CHECK (turn_counter >= 0)"
            )
    if from_version in ("4", "5"):
        conn.execute("DROP TABLE IF EXISTS memory_conversations_fts")
        conn.execute("DROP TABLE IF EXISTS memory_wiki_pages_fts")
    if from_version in ("4", "5", "6", "7"):
        columns = _extract_job_columns(conn)
        for name, definition in _REQUIRED_JOB_RESULT_COLUMNS:
            if name not in columns:
                conn.execute(
                    f"ALTER TABLE memory_extract_jobs ADD COLUMN {name} {definition}"
                )
    conn.execute(
        "UPDATE memory_meta SET value = ? WHERE key = 'schema_version'",
        (_LITERAL_SCHEMA_VERSION,),
    )


def ensure_schema(conn: sqlite3.Connection) -> None:
    """幂等建表/建索引并校验 memory_meta.schema_version。"""
    conn.execute("PRAGMA journal_mode = WAL")
    try:
        current_version = _read_schema_version(conn)
    except sqlite3.OperationalError:
        current_version = None
    if current_version not in (
        None,
        _LITERAL_SCHEMA_VERSION,
        *_MIGRATABLE_VERSIONS,
    ):
        raise MemoryConfigError("记忆库结构版本不受支持")
    conn.execute("BEGIN IMMEDIATE")
    try:
        try:
            current_version = _read_schema_version(conn)
        except sqlite3.OperationalError:
            current_version = None
        if current_version not in (
            None,
            _LITERAL_SCHEMA_VERSION,
            *_MIGRATABLE_VERSIONS,
        ):
            raise MemoryConfigError("记忆库结构版本不受支持")
        for statement in _TABLE_DDL:
            conn.execute(statement)
        for statement in _INDEX_DDL:
            conn.execute(statement)
        if current_version is None:
            conn.execute(
                "INSERT INTO memory_meta (key, value) VALUES (?, ?) "
                "ON CONFLICT (key) DO NOTHING",
                ("schema_version", _LITERAL_SCHEMA_VERSION),
            )
        elif current_version in _MIGRATABLE_VERSIONS:
            _migrate_to_v8(conn, current_version)
        elif current_version == _LITERAL_SCHEMA_VERSION:
            if not {"byte_offset", "turn_counter"} <= _cursor_columns(conn):
                raise MemoryConfigError("记忆库结构不完整")
            if not {
                name for name, _definition in _REQUIRED_JOB_RESULT_COLUMNS
            } <= _extract_job_columns(conn):
                raise MemoryConfigError("记忆库结构不完整")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")
    final_version = _read_schema_version(conn)
    if final_version != _LITERAL_SCHEMA_VERSION:
        raise MemoryConfigError("记忆库结构版本不受支持")


__all__ = ["db_connection", "db_path", "db_transaction", "ensure_schema"]
