"""Real PostgreSQL acceptance contracts for memory PG schema and cursor semantics.

Contract anchors:
- docs/memory-coding-spec.md §5.1 连接与事务 / §5.2 完整 DDL / §6.2 对账与游标
- docs/memory-coding-spec.md §13.1 真实 PG 集成层 / §13.2 配置与 DDL（P1.1）
- docs/memory-development-plan.md §4 M0 第 10 点、P1.1/P1.2
- docs/memory-architecture-v3.md §2 Schema v2（新列/约束/索引/evidence 表）
- docs/memory-admin-architecture.md §3 Schema v3（schema_version='3'，v2 表/列/索引/证据表保持）

These tests run only through `pytest tests_pg` with BOOKFRIEND_TEST_PG_DSN pointing at
a dedicated test database; each test creates its own temporary database via the
`temp_pg_db` factory fixture (no skips, no production database).
"""

from __future__ import annotations

from typing import Any, Callable

import psycopg
import pytest
from psycopg.rows import dict_row

_REQUIRED_TABLES = {
    "memory_meta",
    "memory_conversations",
    "memory_wiki_pages",
    "memory_wiki_revisions",
    "memory_ingest_cursors",
    "memory_batches_state",
    "memory_wiki_evidence",
}


def _ensure_schema(dsn: str) -> None:
    from bookfriend.novel_app.memory.db import ensure_schema

    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        ensure_schema(conn)


def _execute(dsn: str, sql: str, params: tuple[Any, ...] | None = None) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(sql, params)


def _fetchall(dsn: str, sql: str, params: tuple[Any, ...] | None = None) -> list[dict[str, Any]]:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        return conn.execute(sql, params).fetchall()


def _message_input(
    session_id: str,
    seq: int,
    turn_index: int,
    role: str,
    kind: str,
    content: str,
    *,
    book_id: str | None,
    created_at_ms: int = 1_000,
):
    from bookfriend.novel_app.memory.repo import DialogueMessageInput

    return DialogueMessageInput(
        session_id=session_id,
        seq=seq,
        book_id=book_id,
        turn_index=turn_index,
        role=role,
        kind=kind,
        content=content,
        created_at_ms=created_at_ms,
    )


def _insert_conversation(
    dsn: str,
    *,
    session_id: str,
    seq: int,
    book_id: str | None,
    turn_index: int = 1,
    role: str = "user",
    kind: str = "user",
    content: str = "内容",
    memory_processed: int | None = None,
) -> None:
    columns = [
        "session_id",
        "seq",
        "book_id",
        "turn_index",
        "role",
        "kind",
        "content",
        "created_at_ms",
    ]
    values: list[Any] = [session_id, seq, book_id, turn_index, role, kind, content, 1_000]
    if memory_processed is not None:
        columns.append("memory_processed")
        values.append(memory_processed)
    placeholders = ", ".join(["%s"] * len(values))
    _execute(
        dsn,
        f"INSERT INTO memory_conversations ({', '.join(columns)}) VALUES ({placeholders})",
        tuple(values),
    )


def _insert_wiki_page(
    dsn: str,
    *,
    page_id: str,
    scope: str,
    book_id: str | None,
    title: str = "标题",
) -> None:
    _execute(
        dsn,
        "INSERT INTO memory_wiki_pages "
        "(id, scope, book_id, title, summary, body_markdown, created_at_ms, updated_at_ms) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (page_id, scope, book_id, title, "摘要", "正文", 1_000, 1_000),
    )


def test_ensure_schema_is_idempotent_and_creates_required_tables(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-coding-spec §5.1 / §5.2 + memory-architecture-v3 §2.3 + memory-admin-architecture §3（ensure_schema 连续两次幂等成功；七张 memory_* 表齐全含 memory_wiki_evidence；schema_version 为 '3'）。"""
    from bookfriend.novel_app.memory.db import ensure_schema

    db = temp_pg_db()
    with psycopg.connect(db.dsn, row_factory=dict_row) as conn:
        ensure_schema(conn)
        ensure_schema(conn)

    rows = _fetchall(
        db.dsn,
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'",
    )
    names = {row["table_name"] for row in rows}
    missing = sorted(_REQUIRED_TABLES - names)
    assert missing == []

    meta = _fetchall(
        db.dsn, "SELECT key, value FROM memory_meta WHERE key = 'schema_version'"
    )
    assert len(meta) == 1
    assert meta[0]["value"] == "3"


def test_conversations_schema_checks_unique_embedding_type_and_hnsw_index(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-coding-spec §5.2 DDL（memory_conversations：memory_processed CHECK IN (0,1)、UNIQUE(session_id, seq)、embedding vector(1792)、HNSW vector_cosine_ops 索引）。"""
    db = temp_pg_db()
    _ensure_schema(db.dsn)

    column_rows = _fetchall(
        db.dsn,
        "SELECT a.attname AS name, format_type(a.atttypid, a.atttypmod) AS coltype "
        "FROM pg_attribute a "
        "JOIN pg_class c ON c.oid = a.attrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relname = 'memory_conversations' "
        "AND a.attnum > 0 AND NOT a.attisdropped",
    )
    coltypes = {row["name"]: row["coltype"] for row in column_rows}
    assert coltypes["embedding"] == "vector(1792)"

    constraint_rows = _fetchall(
        db.dsn,
        "SELECT conname, pg_get_constraintdef(oid) AS def FROM pg_constraint "
        "WHERE conrelid = 'public.memory_conversations'::regclass",
    )
    constraint_defs = [row["def"] for row in constraint_rows]
    assert any("memory_processed" in d and "CHECK" in d for d in constraint_defs)
    assert any(
        "UNIQUE" in d and "session_id" in d and "seq" in d for d in constraint_defs
    )

    index_rows = _fetchall(
        db.dsn,
        "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' "
        "AND tablename = 'memory_conversations'",
    )
    hnsw_indexes = [
        row["indexdef"]
        for row in index_rows
        if "hnsw" in row["indexdef"].lower()
        and "vector_cosine_ops" in row["indexdef"]
        and "embedding" in row["indexdef"]
    ]
    assert len(hnsw_indexes) >= 1

    _insert_conversation(db.dsn, session_id="s1", seq=0, book_id="book-A")
    _insert_conversation(
        db.dsn, session_id="s1", seq=1, book_id="book-A", memory_processed=1
    )

    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_conversation(
            db.dsn, session_id="s1", seq=2, book_id="book-A", memory_processed=2
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_conversation(
            db.dsn, session_id="s1", seq=3, book_id="book-A", memory_processed=-1
        )
    with pytest.raises(psycopg.errors.UniqueViolation):
        _insert_conversation(db.dsn, session_id="s1", seq=0, book_id="book-A")

    counts = _fetchall(
        db.dsn, "SELECT COUNT(*) AS total FROM memory_conversations"
    )
    assert counts[0]["total"] == 2


def test_wiki_pages_scope_book_check_constraint_enforced(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-coding-spec §5.2 DDL（memory_wiki_pages：scope='user' 必须 book_id IS NULL；scope='book' 必须 book_id 非 NULL）。"""
    db = temp_pg_db()
    _ensure_schema(db.dsn)

    constraint_rows = _fetchall(
        db.dsn,
        "SELECT conname, pg_get_constraintdef(oid) AS def FROM pg_constraint "
        "WHERE conrelid = 'public.memory_wiki_pages'::regclass",
    )
    assert any(
        row["conname"] == "memory_wiki_scope_book_check"
        and "CHECK" in row["def"]
        for row in constraint_rows
    )

    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_wiki_page(
            db.dsn, page_id="p-user-bad", scope="user", book_id="book-A"
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_wiki_page(db.dsn, page_id="p-book-bad", scope="book", book_id=None)

    _insert_wiki_page(db.dsn, page_id="p-user-ok", scope="user", book_id=None)
    _insert_wiki_page(db.dsn, page_id="p-book-ok", scope="book", book_id="book-A")
    rows = _fetchall(
        db.dsn, "SELECT id, scope, book_id, origin, status, version FROM memory_wiki_pages"
    )
    by_id = {row["id"]: row for row in rows}
    assert set(by_id) == {"p-user-ok", "p-book-ok"}
    assert by_id["p-user-ok"]["origin"] == "auto"
    assert by_id["p-user-ok"]["status"] == "active"
    assert by_id["p-user-ok"]["version"] == 1


def test_schema_v2_adds_wiki_lifecycle_columns_indexes_evidence_and_allows_dormant_actions(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-architecture-v3 §2.1 / §2.2 / §8（v2 新建：页新列类型与默认值、HNSW/pending 索引、evidence 表与唯一约束、status='dormant' 与 revisions action dormant/revive、actor system_review 合法，非法值被 CHECK 拒绝）。"""
    db = temp_pg_db()
    _ensure_schema(db.dsn)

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

    _insert_wiki_page(
        db.dsn, page_id="p-v2-defaults", scope="book", book_id="book-A"
    )
    defaults = _fetchall(
        db.dsn,
        "SELECT importance, access_count, embedding_version, last_accessed_at_ms, "
        "embedding IS NULL AS embedding_is_null "
        "FROM memory_wiki_pages WHERE id = 'p-v2-defaults'",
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
        "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' "
        "AND tablename = 'memory_wiki_pages'",
    )
    index_defs = {row["indexname"]: row["indexdef"] for row in index_rows}
    assert "idx_memory_wiki_embedding_hnsw" in index_defs
    hnsw_def = index_defs["idx_memory_wiki_embedding_hnsw"]
    assert "using hnsw" in hnsw_def.lower()
    assert "(embedding vector_cosine_ops)" in hnsw_def
    assert "idx_memory_wiki_embed_pending" in index_defs
    assert (
        "(status, embedding_version, version, id)"
        in index_defs["idx_memory_wiki_embed_pending"]
    )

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

    _execute(
        db.dsn,
        "INSERT INTO memory_wiki_pages "
        "(id, scope, book_id, title, summary, body_markdown, status, version, "
        "created_at_ms, updated_at_ms) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        ("p-v2-dormant", "book", "book-A", "休眠页", "摘要", "正文", "dormant", 2, 1_000, 2_000),
    )
    with pytest.raises(psycopg.errors.CheckViolation):
        _execute(
            db.dsn,
            "INSERT INTO memory_wiki_pages "
            "(id, scope, book_id, title, summary, body_markdown, status, version, "
            "created_at_ms, updated_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            ("p-v2-bad-status", "book", "book-A", "坏", "摘要", "正文", "bad", 1, 1_000, 2_000),
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _execute(
            db.dsn,
            "INSERT INTO memory_wiki_pages "
            "(id, scope, book_id, title, summary, body_markdown, importance, "
            "created_at_ms, updated_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            ("p-v2-importance-0", "book", "book-A", "坏", "摘要", "正文", 0, 1_000, 2_000),
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _execute(
            db.dsn,
            "INSERT INTO memory_wiki_pages "
            "(id, scope, book_id, title, summary, body_markdown, access_count, "
            "created_at_ms, updated_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            ("p-v2-access-neg", "book", "book-A", "坏", "摘要", "正文", -1, 1_000, 2_000),
        )

    _insert_conversation(db.dsn, session_id="s-v2", seq=0, book_id="book-A")
    message_id = _fetchall(
        db.dsn, "SELECT id FROM memory_conversations WHERE session_id = 's-v2'"
    )[0]["id"]
    _execute(
        db.dsn,
        "INSERT INTO memory_wiki_evidence "
        "(page_id, version, message_id, quote, created_at_ms) "
        "VALUES (%s, %s, %s, %s, %s)",
        ("p-v2-dormant", 2, message_id, "原话依据", 2_000),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        _execute(
            db.dsn,
            "INSERT INTO memory_wiki_evidence "
            "(page_id, version, message_id, quote, created_at_ms) "
            "VALUES (%s, %s, %s, %s, %s)",
            ("p-v2-dormant", 2, message_id, "重复依据", 2_001),
        )

    for version, action, actor in ((2, "dormant", "system_review"), (3, "revive", "system_review")):
        _execute(
            db.dsn,
            "INSERT INTO memory_wiki_revisions "
            "(page_id, version, action, actor, snapshot_title, snapshot_summary, "
            "snapshot_body, reason, created_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            ("p-v2-dormant", version, action, actor, "休眠页", "摘要", "正文", "", 2_000 + version),
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _execute(
            db.dsn,
            "INSERT INTO memory_wiki_revisions "
            "(page_id, version, action, actor, snapshot_title, snapshot_summary, "
            "snapshot_body, reason, created_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            ("p-v2-dormant", 4, "archive", "system_review", "休眠页", "摘要", "正文", "", 2_004),
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        _execute(
            db.dsn,
            "INSERT INTO memory_wiki_revisions "
            "(page_id, version, action, actor, snapshot_title, snapshot_summary, "
            "snapshot_body, reason, created_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            ("p-v2-dormant", 5, "create", "human", "休眠页", "摘要", "正文", "", 2_005),
        )
    revisions = _fetchall(
        db.dsn,
        "SELECT version, action, actor FROM memory_wiki_revisions "
        "WHERE page_id = 'p-v2-dormant' ORDER BY version",
    )
    assert revisions == [
        {"version": 2, "action": "dormant", "actor": "system_review"},
        {"version": 3, "action": "revive", "actor": "system_review"},
    ]


def test_ingest_cursor_starts_minus_one_never_regresses_and_corpus_version_is_idempotent(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-coding-spec §6.2 1（无游标返回 -1；GREATEST 游标不倒退；重复 (session_id, seq) 幂等且 corpus_version 不递增）。"""
    from bookfriend.novel_app.memory.pg_repo import PgMemoryRepo

    db = temp_pg_db()
    _ensure_schema(db.dsn)
    repo = PgMemoryRepo(db.settings)

    assert repo.get_ingest_cursor("never-seen") == -1
    assert repo.get_corpus_version() == 0

    inserted = repo.insert_messages_and_advance_cursor(
        session_id="s1",
        book_id="book-A",
        rows=[
            _message_input("s1", 0, 1, "user", "user", "第一问", book_id="book-A"),
            _message_input("s1", 1, 1, "assistant", "reply", "第一答", book_id="book-A"),
        ],
        next_last_seq=10,
        now_ms=1_000,
    )
    assert inserted == 2
    assert repo.get_ingest_cursor("s1") == 10
    assert repo.get_corpus_version() == 1
    cursor_rows = _fetchall(
        db.dsn,
        "SELECT last_seq FROM memory_ingest_cursors WHERE session_id = %s",
        ("s1",),
    )
    assert len(cursor_rows) == 1
    assert cursor_rows[0]["last_seq"] == 10

    newer_row_older_cursor = repo.insert_messages_and_advance_cursor(
        session_id="s1",
        book_id="book-A",
        rows=[_message_input("s1", 2, 2, "user", "user", "第二问", book_id="book-A")],
        next_last_seq=3,
        now_ms=2_000,
    )
    assert newer_row_older_cursor == 1
    assert repo.get_ingest_cursor("s1") == 10
    assert repo.get_corpus_version() == 2

    duplicate_rows = repo.insert_messages_and_advance_cursor(
        session_id="s1",
        book_id="book-A",
        rows=[
            _message_input("s1", 0, 1, "user", "user", "重复问一", book_id="book-A"),
            _message_input("s1", 1, 1, "assistant", "reply", "重复答一", book_id="book-A"),
            _message_input("s1", 2, 2, "user", "user", "重复问二", book_id="book-A"),
        ],
        next_last_seq=20,
        now_ms=3_000,
    )
    assert duplicate_rows == 0
    assert repo.get_corpus_version() == 2
    assert repo.stats_snapshot()["total_conversations"] == 3

    inserted_s2 = repo.insert_messages_and_advance_cursor(
        session_id="s2",
        book_id="book-A",
        rows=[_message_input("s2", 0, 1, "user", "user", "s2 第一问", book_id="book-A")],
        next_last_seq=7,
        now_ms=4_000,
    )
    assert inserted_s2 == 1
    assert repo.get_ingest_cursor("s2") == 7
    older_cursor_s2 = repo.insert_messages_and_advance_cursor(
        session_id="s2",
        book_id="book-A",
        rows=[_message_input("s2", 1, 1, "assistant", "reply", "s2 第一答", book_id="book-A")],
        next_last_seq=4,
        now_ms=5_000,
    )
    assert older_cursor_s2 == 1
    assert repo.get_ingest_cursor("s2") == 7
    assert repo.get_ingest_cursor("s1") == 10
    assert repo.get_corpus_version() == 4


def test_ensure_schema_rejects_unsupported_schema_version_without_rebuilding_tables(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-coding-spec §5.1 + memory-architecture-v3 §2.3(5)（schema_version 不是受支持版本时抛 MemoryConfigError code=MEMORY_CONFIG_INVALID，禁止自动删表重建或清空既有数据）。"""
    from bookfriend.novel_app.memory.db import ensure_schema
    from bookfriend.novel_app.memory.repo import MemoryConfigError

    db = temp_pg_db()
    _ensure_schema(db.dsn)
    _insert_conversation(db.dsn, session_id="s-keep", seq=0, book_id="book-A")
    _insert_wiki_page(db.dsn, page_id="p-keep", scope="book", book_id="book-A")
    _execute(
        db.dsn,
        "UPDATE memory_meta SET value = '999' WHERE key = 'schema_version'",
    )
    with pytest.raises(MemoryConfigError) as exc_info:
        with psycopg.connect(db.dsn, row_factory=dict_row) as conn:
            ensure_schema(conn)
    assert exc_info.value.code == "MEMORY_CONFIG_INVALID"

    rows = _fetchall(
        db.dsn,
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'",
    )
    names = {row["table_name"] for row in rows}
    assert _REQUIRED_TABLES <= names
    meta = _fetchall(
        db.dsn, "SELECT value FROM memory_meta WHERE key = 'schema_version'"
    )
    assert len(meta) == 1
    assert meta[0]["value"] == "999"
    assert _fetchall(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_wiki_pages WHERE id = 'p-keep'",
    )[0]["total"] == 1
    assert _fetchall(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_conversations WHERE session_id = 's-keep'",
    )[0]["total"] == 1


def test_param_bound_sql_roundtrips_single_quotes_and_injection_text(
    temp_pg_db: Callable[[], Any],
) -> None:
    """锚点：memory-coding-spec §5.1 / §6.2 1（游标与插入 SQL 使用 %s 参数绑定：含引号、分号、SQL 片段的值原样往返，不发生注入或语句截断）。"""
    from bookfriend.novel_app.memory.pg_repo import PgMemoryRepo

    db = temp_pg_db()
    _ensure_schema(db.dsn)
    repo = PgMemoryRepo(db.settings)
    quoted_book = "book-'quoted'-A"
    tricky_content = "O'Brien 原话 100% 保留：%s'); DROP TABLE memory_conversations; --"
    session_id = "s-quote-'1'"

    inserted = repo.insert_messages_and_advance_cursor(
        session_id=session_id,
        book_id=quoted_book,
        rows=[
            _message_input(
                session_id,
                0,
                1,
                "user",
                "user",
                tricky_content,
                book_id=quoted_book,
            )
        ],
        next_last_seq=0,
        now_ms=1_000,
    )
    assert inserted == 1
    assert repo.get_ingest_cursor(session_id) == 0

    batch = repo.fetch_unprocessed_batch(
        book_id=quoted_book,
        max_messages=10,
        max_dialogue_chars=10_000,
        context_per_message_chars=6_000,
    )
    assert len(batch) == 1
    message = batch[0]
    assert message.session_id == session_id
    assert message.book_id == quoted_book
    assert message.content == tricky_content

    fetched = repo.get_conversations_by_ids([message.id])
    assert len(fetched) == 1
    assert fetched[0].content == tricky_content

    table_check = _fetchall(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_conversations",
    )
    assert table_check[0]["total"] == 1
    stats = repo.stats_snapshot()
    assert stats["total_conversations"] == 1
    assert stats["unprocessed_messages"] == 1
