"""Real PostgreSQL acceptance contracts for PgMemoryRepo SQL semantics (P1.2).

Contract anchors:
- docs/memory-coding-spec.md §5.1 连接与事务 / §5.2 完整 DDL / §6.1 数据类 / §6.2 MemoryRepo 全部方法语义
- docs/memory-coding-spec.md §13.1 真实 PG 集成层 / §13.2 事务与 wiki（P1.2）
- docs/memory-development-plan.md §4 M0 第 10 点、P1.2

Hard rules:
- Only public interfaces and temporary databases created by the `temp_pg_db` fixture are used;
  the production database `bookfriend_memory` is never touched.
- Forbidden: skipping, expected-failure markers, weak assertions; expected values are
  independent literals.
- Every repository result must be mapped to dataclasses (DialogueMessage / WikiPage / WikiRevision).
"""

from __future__ import annotations

import json
from typing import Any, Callable

import psycopg
import pytest
from psycopg.rows import dict_row


# ---------------------------------------------------------------------------
# Database / SQL helpers (temporary test database only)
# ---------------------------------------------------------------------------


def _init_repo(db: Any) -> Any:
    from bookfriend.novel_app.memory.db import db_connection, ensure_schema
    from bookfriend.novel_app.memory.pg_repo import PgMemoryRepo

    with db_connection(db.settings) as conn:
        ensure_schema(conn)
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


def _fetch_page_row(dsn: str, page_id: str) -> dict[str, Any] | None:
    rows = _fetchall(
        dsn,
        "SELECT id, scope, book_id, title, summary, body_markdown, origin, status, "
        "version, created_at_ms, updated_at_ms FROM memory_wiki_pages WHERE id = %s",
        (page_id,),
    )
    return rows[0] if rows else None


def _fetch_revisions(dsn: str, page_id: str) -> list[dict[str, Any]]:
    return _fetchall(
        dsn,
        "SELECT id, page_id, version, action, actor, snapshot_title, snapshot_summary, "
        "snapshot_body, reason, created_at_ms FROM memory_wiki_revisions "
        "WHERE page_id = %s ORDER BY version ASC",
        (page_id,),
    )


def _processed_by_id(dsn: str) -> dict[int, int]:
    rows = _fetchall(dsn, "SELECT id, memory_processed FROM memory_conversations")
    return {int(row["id"]): int(row["memory_processed"]) for row in rows}


# ---------------------------------------------------------------------------
# Repository input / query helpers
# ---------------------------------------------------------------------------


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
) -> Any:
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


def _seed_messages(
    repo: Any,
    *,
    session_id: str,
    book_id: str | None,
    turn_index: int,
    start_seq: int,
    items: list[tuple[str, str]],
    now_ms: int = 1_000,
) -> int:
    rows = []
    for offset, (kind, content) in enumerate(items):
        role = "user" if kind == "user" else "assistant"
        rows.append(
            _message_input(
                session_id,
                start_seq + offset,
                turn_index,
                role,
                kind,
                content,
                book_id=book_id,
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
    return int(inserted)


def _op(
    action: str,
    *,
    scope: str,
    book_id: str | None,
    target_page_id: str | None = None,
    title: str | None = None,
    summary: str | None = None,
    body_markdown: str | None = None,
    reason: str | None = None,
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
        prompt_version="memory-b-v0.1",
        now_ms=now_ms,
    )


def _fetch_batch(repo: Any, book_id: str | None) -> list[Any]:
    return repo.fetch_unprocessed_batch(
        book_id=book_id,
        max_messages=80,
        max_dialogue_chars=48_000,
        context_per_message_chars=6_000,
    )


# ---------------------------------------------------------------------------
# Vector helpers (EMBEDDING_DIM literal = 1792, independent of production code)
# ---------------------------------------------------------------------------


def _basis_vector_1792(index: int) -> list[float]:
    values = [0.0] * 1792
    values[index] = 1.0
    return values


def _oblique_vector_1792() -> list[float]:
    values = [0.0] * 1792
    values[0] = 0.6
    values[1] = 0.8
    return values


def _vector_text(values: list[float]) -> str:
    return "[" + ",".join(f"{float(value):.7f}" for value in values) + "]"


# ---------------------------------------------------------------------------
# 1) 对账与游标
# ---------------------------------------------------------------------------


def test_cursor_and_corpus_version_idempotency_and_greatest(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 1 对账与游标 / §13.1（P1.1–P1.2）：初始游标 -1、版本 0；重复 (session_id, seq) 返回 0 不新增行且版本不递增；游标 GREATEST 不倒退；不同 session 游标独立。"""
    db = temp_pg_db()
    repo = _init_repo(db)

    assert repo.get_ingest_cursor("s") == -1
    assert repo.get_corpus_version() == 0

    first = repo.insert_messages_and_advance_cursor(
        session_id="s",
        book_id="book-A",
        rows=[
            _message_input("s", 0, 1, "user", "user", "原始问题零", book_id="book-A"),
            _message_input("s", 1, 1, "assistant", "reply", "原始回答一", book_id="book-A"),
        ],
        next_last_seq=1,
        now_ms=1_000,
    )
    assert first == 2
    assert repo.get_ingest_cursor("s") == 1
    assert repo.get_corpus_version() == 1

    duplicate_same = repo.insert_messages_and_advance_cursor(
        session_id="s",
        book_id="book-A",
        rows=[
            _message_input("s", 0, 1, "user", "user", "原始问题零", book_id="book-A"),
            _message_input("s", 1, 1, "assistant", "reply", "原始回答一", book_id="book-A"),
        ],
        next_last_seq=1,
        now_ms=2_000,
    )
    assert duplicate_same == 0
    assert repo.get_ingest_cursor("s") == 1
    assert repo.get_corpus_version() == 1
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_conversations") == 2

    duplicate_changed = repo.insert_messages_and_advance_cursor(
        session_id="s",
        book_id="book-A",
        rows=[
            _message_input("s", 0, 1, "user", "user", "被篡改的不同内容", book_id="book-A"),
        ],
        next_last_seq=1,
        now_ms=3_000,
    )
    assert duplicate_changed == 0
    assert repo.get_ingest_cursor("s") == 1
    assert repo.get_corpus_version() == 1
    stored = _fetchall(
        db.dsn,
        "SELECT seq, content FROM memory_conversations WHERE session_id = %s ORDER BY seq",
        ("s",),
    )
    assert stored == [
        {"seq": 0, "content": "原始问题零"},
        {"seq": 1, "content": "原始回答一"},
    ]

    next_new = repo.insert_messages_and_advance_cursor(
        session_id="s",
        book_id="book-A",
        rows=[_message_input("s", 2, 2, "user", "user", "第二问", book_id="book-A")],
        next_last_seq=2,
        now_ms=4_000,
    )
    assert next_new == 1
    assert repo.get_ingest_cursor("s") == 2
    assert repo.get_corpus_version() == 2

    regress = repo.insert_messages_and_advance_cursor(
        session_id="s",
        book_id="book-A",
        rows=[_message_input("s", 3, 2, "assistant", "reply", "第二答", book_id="book-A")],
        next_last_seq=0,
        now_ms=5_000,
    )
    assert regress == 1
    assert repo.get_ingest_cursor("s") == 2
    assert repo.get_corpus_version() == 3

    advance = repo.insert_messages_and_advance_cursor(
        session_id="s",
        book_id="book-A",
        rows=[_message_input("s", 4, 3, "user", "user", "第三问", book_id="book-A")],
        next_last_seq=10,
        now_ms=6_000,
    )
    assert advance == 1
    assert repo.get_ingest_cursor("s") == 10

    other_session = repo.insert_messages_and_advance_cursor(
        session_id="s2",
        book_id="book-B",
        rows=[_message_input("s2", 0, 1, "user", "user", "另一会话", book_id="book-B")],
        next_last_seq=0,
        now_ms=7_000,
    )
    assert other_session == 1
    assert repo.get_ingest_cursor("s2") == 0
    assert repo.get_ingest_cursor("s") == 10
    assert repo.get_corpus_version() == 5
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_conversations") == 6

    cursor_rows = _fetchall(
        db.dsn,
        "SELECT session_id, last_seq FROM memory_ingest_cursors ORDER BY session_id",
    )
    assert cursor_rows == [
        {"session_id": "s", "last_seq": 10},
        {"session_id": "s2", "last_seq": 0},
    ]
    version_rows = _fetchall(
        db.dsn,
        "SELECT value FROM memory_meta WHERE key = %s",
        ("corpus_version",),
    )
    assert len(version_rows) == 1
    assert int(version_rows[0]["value"]) == 5


def test_insert_messages_preserves_special_characters_via_parameter_binding(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§5.1 / §6.2 1（P1.1–P1.2）：含单引号、双引号、反斜杠、换行、中文与 %s 的内容经 %s 参数绑定原样入库，不发生 SQL 拼接注入。"""
    from bookfriend.novel_app.memory.repo import DialogueMessage

    db = temp_pg_db()
    repo = _init_repo(db)
    special = "O'Brien 说：\"单引号' 和 \\ 反斜杠\"\n第二行 100% 原样；%s 不是占位符"
    book_id = "book-'A'"
    session_id = "session-'s'"

    inserted = repo.insert_messages_and_advance_cursor(
        session_id=session_id,
        book_id=book_id,
        rows=[_message_input(session_id, 0, 1, "user", "user", special, book_id=book_id)],
        next_last_seq=0,
        now_ms=1_000,
    )
    assert inserted == 1
    assert repo.get_ingest_cursor(session_id) == 0

    fetched = repo.fetch_unprocessed_batch(
        book_id=book_id,
        max_messages=10,
        max_dialogue_chars=100_000,
        context_per_message_chars=6_000,
    )
    assert len(fetched) == 1
    assert isinstance(fetched[0], DialogueMessage)
    assert fetched[0].content == special
    assert fetched[0].book_id == book_id
    assert fetched[0].session_id == session_id
    assert fetched[0].seq == 0
    assert fetched[0].turn_index == 1
    assert fetched[0].role == "user"
    assert fetched[0].kind == "user"
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_conversations") == 1


# ---------------------------------------------------------------------------
# 2) 组批读取
# ---------------------------------------------------------------------------


def test_count_unprocessed_closed_turns_groups_by_book_and_ignores_progress_only(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 2 count_unprocessed_closed_turns（P1.2）：按 book_id 分组统计未处理闭合回合数，None 书保留 None 键，仅 progress 的回合不计入。"""
    db = temp_pg_db()
    repo = _init_repo(db)

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A1问"), ("reply", "A1答"), ("progress", "A1过程")],
        now_ms=1_000,
    )
    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=2,
        start_seq=3,
        items=[("user", "A2问"), ("reply", "A2答")],
        now_ms=2_000,
    )
    _seed_messages(
        repo,
        session_id="s-b",
        book_id="book-B",
        turn_index=1,
        start_seq=0,
        items=[("user", "B1问"), ("reply", "B1答")],
        now_ms=3_000,
    )
    _seed_messages(
        repo,
        session_id="s-n",
        book_id=None,
        turn_index=1,
        start_seq=0,
        items=[("user", "N1问"), ("reply", "N1答")],
        now_ms=4_000,
    )

    counts = repo.count_unprocessed_closed_turns()
    assert isinstance(counts, dict)
    assert counts == {"book-A": 2, "book-B": 1, None: 1}
    assert all(
        isinstance(value, int) and not isinstance(value, bool)
        for value in counts.values()
    )

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=3,
        start_seq=10,
        items=[("progress", "只翻书不回复")],
        now_ms=5_000,
    )
    _seed_messages(
        repo,
        session_id="s-b",
        book_id="book-B",
        turn_index=2,
        start_seq=10,
        items=[("progress", "B 只翻书")],
        now_ms=6_000,
    )
    counts_after = repo.count_unprocessed_closed_turns()
    assert counts_after == {"book-A": 2, "book-B": 1, None: 1}


def test_fetch_unprocessed_batch_orders_by_turn_and_keeps_turns_whole(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 2 fetch_unprocessed_batch（P1.2）：按 (turn_index, session_id, seq) 排序，含同回合 progress，严格按完整回合贪心切分，book_id=None 只取无书消息。"""
    from bookfriend.novel_app.memory.repo import DialogueMessage

    db = temp_pg_db()
    repo = _init_repo(db)

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A1Q"), ("reply", "A1R"), ("progress", "A1P")],
        now_ms=1_000,
    )
    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=2,
        start_seq=3,
        items=[("user", "A2Q"), ("reply", "A2R")],
        now_ms=2_000,
    )
    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=3,
        start_seq=5,
        items=[("user", "A3Q"), ("reply", "A3R")],
        now_ms=3_000,
    )
    _seed_messages(
        repo,
        session_id="s-b",
        book_id="book-B",
        turn_index=1,
        start_seq=0,
        items=[("user", "B1Q"), ("reply", "B1R")],
        now_ms=4_000,
    )
    _seed_messages(
        repo,
        session_id="s-n",
        book_id=None,
        turn_index=1,
        start_seq=0,
        items=[("user", "N1Q"), ("reply", "N1R")],
        now_ms=5_000,
    )

    full = _fetch_batch(repo, "book-A")
    assert all(isinstance(message, DialogueMessage) for message in full)
    assert [(m.turn_index, m.session_id, m.seq) for m in full] == [
        (1, "s-a", 0),
        (1, "s-a", 1),
        (1, "s-a", 2),
        (2, "s-a", 3),
        (2, "s-a", 4),
        (3, "s-a", 5),
        (3, "s-a", 6),
    ]
    assert [m.content for m in full] == ["A1Q", "A1R", "A1P", "A2Q", "A2R", "A3Q", "A3R"]
    assert [m.kind for m in full] == [
        "user",
        "reply",
        "progress",
        "user",
        "reply",
        "user",
        "reply",
    ]
    assert [m.role for m in full] == [
        "user",
        "assistant",
        "assistant",
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    assert [m.created_at_ms for m in full] == [
        1_000,
        1_000,
        1_000,
        2_000,
        2_000,
        3_000,
        3_000,
    ]
    assert all(m.book_id == "book-A" for m in full)
    assert all(m.memory_processed == 0 for m in full)
    assert all(
        isinstance(m.id, int) and not isinstance(m.id, bool) and m.id > 0 for m in full
    )
    assert "B1Q" not in [m.content for m in full]
    assert _count(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_conversations WHERE memory_processed = 1",
    ) == 0

    # 首个完整回合本身超过 max_messages 时仍单独成批，不拆回合、不返回空列表
    first_turn_only = repo.fetch_unprocessed_batch(
        book_id="book-A",
        max_messages=2,
        max_dialogue_chars=48_000,
        context_per_message_chars=6_000,
    )
    assert [m.content for m in first_turn_only] == ["A1Q", "A1R", "A1P"]
    assert [m.turn_index for m in first_turn_only] == [1, 1, 1]
    assert all(isinstance(m, DialogueMessage) for m in first_turn_only)

    # 3 + 2 = 5 <= 6，加入第 3 回合会到 7 > 6，因此只取前两个完整回合
    two_turns = repo.fetch_unprocessed_batch(
        book_id="book-A",
        max_messages=6,
        max_dialogue_chars=48_000,
        context_per_message_chars=6_000,
    )
    assert [m.content for m in two_turns] == ["A1Q", "A1R", "A1P", "A2Q", "A2R"]
    assert [m.turn_index for m in two_turns] == [1, 1, 1, 2, 2]

    # max_dialogue_chars 极小（5）时首回合仍单独成批且不截断原文
    tiny_chars = repo.fetch_unprocessed_batch(
        book_id="book-A",
        max_messages=80,
        max_dialogue_chars=5,
        context_per_message_chars=6_000,
    )
    assert [m.content for m in tiny_chars] == ["A1Q", "A1R", "A1P"]
    assert [m.turn_index for m in tiny_chars] == [1, 1, 1]

    b_batch = _fetch_batch(repo, "book-B")
    assert all(isinstance(m, DialogueMessage) for m in b_batch)
    assert [m.content for m in b_batch] == ["B1Q", "B1R"]
    assert all(m.book_id == "book-B" for m in b_batch)

    none_batch = _fetch_batch(repo, None)
    assert all(isinstance(m, DialogueMessage) for m in none_batch)
    assert [m.content for m in none_batch] == ["N1Q", "N1R"]
    assert all(m.book_id is None for m in none_batch)
    assert all(m.session_id == "s-n" for m in none_batch)


# ---------------------------------------------------------------------------
# 3) apply_extraction_result 事务原子性与乐观锁
# ---------------------------------------------------------------------------


def test_apply_extraction_create_writes_page_revision_marks_messages_and_clears_cooldown(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 2 apply_extraction_result / §13.2 事务与 wiki（P1.2）：create 在单事务内建页 + create 修订，仅把本批消息翻 1，其他消息保持 0，并清除 cooldown。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A1问"), ("reply", "A1答")],
        now_ms=1_000,
    )
    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=2,
        start_seq=2,
        items=[("user", "A2问"), ("reply", "A2答")],
        now_ms=2_000,
    )
    _seed_messages(
        repo,
        session_id="s-b",
        book_id="book-B",
        turn_index=1,
        start_seq=0,
        items=[("user", "B1问"), ("reply", "B1答")],
        now_ms=3_000,
    )
    book_a_ids = [m.id for m in _fetch_batch(repo, "book-A")]
    book_b_ids = [m.id for m in _fetch_batch(repo, "book-B")]
    assert len(book_a_ids) == 4
    assert len(book_b_ids) == 2

    _execute(
        db.dsn,
        "INSERT INTO memory_batches_state (state_key, payload, updated_at_ms) "
        "VALUES (%s, %s::jsonb, %s)",
        (
            "cooldown",
            json.dumps({"until_ms": 9_999_999_999_999, "last_error": "此前批次失败"}),
            1_000,
        ),
    )
    assert _count(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_batches_state WHERE state_key = 'cooldown'",
    ) == 1

    title = "周伯通"
    summary = "周伯通天真烂漫、嗜武成痴"
    body = "## 周伯通\n\n- 老顽童，爱玩"
    result = _apply(
        repo,
        [_op("create", scope="book", book_id="book-A", title=title, summary=summary, body_markdown=body)],
        message_ids_to_mark=book_a_ids,
        now_ms=1_000_000,
    )

    assert isinstance(result, list)
    assert len(result) == 1
    page = result[0]
    assert isinstance(page, WikiPage)
    assert isinstance(page.id, str) and len(page.id) > 0
    assert page.scope == "book"
    assert page.book_id == "book-A"
    assert page.title == title
    assert page.summary == summary
    assert page.body_markdown == body
    assert page.origin == "auto"
    assert page.status == "active"
    assert page.version == 1
    assert page.created_at_ms == 1_000_000
    assert page.updated_at_ms == 1_000_000

    stored = _fetch_page_row(db.dsn, page.id)
    assert stored == {
        "id": page.id,
        "scope": "book",
        "book_id": "book-A",
        "title": title,
        "summary": summary,
        "body_markdown": body,
        "origin": "auto",
        "status": "active",
        "version": 1,
        "created_at_ms": 1_000_000,
        "updated_at_ms": 1_000_000,
    }

    revisions = _fetch_revisions(db.dsn, page.id)
    assert len(revisions) == 1
    revision = revisions[0]
    assert revision["page_id"] == page.id
    assert revision["version"] == 1
    assert revision["action"] == "create"
    assert revision["actor"] == "b_auto"
    assert revision["snapshot_title"] == title
    assert revision["snapshot_summary"] == summary
    assert revision["snapshot_body"] == body
    assert revision["created_at_ms"] == 1_000_000

    processed = _processed_by_id(db.dsn)
    assert [processed[message_id] for message_id in book_a_ids] == [1, 1, 1, 1]
    assert [processed[message_id] for message_id in book_b_ids] == [0, 0]
    assert _count(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_batches_state WHERE state_key = 'cooldown'",
    ) == 0
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_pages") == 1
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_revisions") == 1

    fetched = repo.get_page(page.id, current_book_id="book-A")
    assert isinstance(fetched, WikiPage)
    assert fetched.id == page.id
    assert fetched.version == 1
    assert fetched.body_markdown == body


def test_apply_extraction_update_increments_version_and_snapshots_new_body(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 2 apply_extraction_result（P1.2）：update 乐观锁命中后 version+1、updated_at_ms 更新，修订记录 action='update' 与新正文快照。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A1问"), ("reply", "A1答")],
        now_ms=1_000,
    )
    first_batch = _fetch_batch(repo, "book-A")
    created = _apply(
        repo,
        [_op("create", scope="book", book_id="book-A", title="周伯通", summary="旧摘要", body_markdown="旧正文")],
        message_ids_to_mark=[m.id for m in first_batch],
        now_ms=1_000_000,
    )
    assert len(created) == 1
    assert isinstance(created[0], WikiPage)
    page_id = created[0].id

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=2,
        start_seq=2,
        items=[("user", "A2问"), ("reply", "A2答")],
        now_ms=2_000,
    )
    second_batch = _fetch_batch(repo, "book-A")
    assert [m.content for m in second_batch] == ["A2问", "A2答"]
    second_ids = [m.id for m in second_batch]

    updated = _apply(
        repo,
        [
            _op(
                "update",
                scope="book",
                book_id="book-A",
                target_page_id=page_id,
                title="周伯通（补充）",
                summary="新摘要",
                body_markdown="## 新正文\n\n补充内容",
            )
        ],
        expected_versions={page_id: 1},
        message_ids_to_mark=second_ids,
        now_ms=2_000_000,
    )
    assert isinstance(updated, list)
    assert len(updated) == 1
    page = updated[0]
    assert isinstance(page, WikiPage)
    assert page.id == page_id
    assert page.scope == "book"
    assert page.book_id == "book-A"
    assert page.title == "周伯通（补充）"
    assert page.summary == "新摘要"
    assert page.body_markdown == "## 新正文\n\n补充内容"
    assert page.origin == "auto"
    assert page.status == "active"
    assert page.version == 2
    assert page.created_at_ms == 1_000_000
    assert page.updated_at_ms == 2_000_000

    revisions = _fetch_revisions(db.dsn, page_id)
    assert [r["version"] for r in revisions] == [1, 2]
    assert [r["action"] for r in revisions] == ["create", "update"]
    assert [r["actor"] for r in revisions] == ["b_auto", "b_auto"]
    assert revisions[1]["snapshot_title"] == "周伯通（补充）"
    assert revisions[1]["snapshot_summary"] == "新摘要"
    assert revisions[1]["snapshot_body"] == "## 新正文\n\n补充内容"
    assert revisions[1]["created_at_ms"] == 2_000_000

    processed = _processed_by_id(db.dsn)
    assert [processed[m.id] for m in first_batch] == [1, 1]
    assert [processed[m.id] for m in second_batch] == [1, 1]


def test_apply_extraction_retire_soft_deletes_and_hides_page(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 2 apply_extraction_result / get_page（P1.2）：retire 软废止 version+1、status='retired'，修订记录当前正文与 reason；废止后 get_page 抛 MemoryPageNotFoundError、不在 active 列表、可在 retired 列表查到。"""
    from bookfriend.novel_app.memory.repo import (
        MemoryPageNotFoundError,
        WikiPage,
        WikiRevision,
    )

    db = temp_pg_db()
    repo = _init_repo(db)

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A1问"), ("reply", "A1答")],
        now_ms=1_000,
    )
    first_batch = _fetch_batch(repo, "book-A")
    created = _apply(
        repo,
        [_op("create", scope="book", book_id="book-A", title="周伯通", summary="原摘要", body_markdown="原正文")],
        message_ids_to_mark=[m.id for m in first_batch],
        now_ms=1_000_000,
    )
    assert isinstance(created[0], WikiPage)
    page_id = created[0].id

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=2,
        start_seq=2,
        items=[("user", "A2问"), ("reply", "A2答")],
        now_ms=2_000,
    )
    second_batch = _fetch_batch(repo, "book-A")
    second_ids = [m.id for m in second_batch]

    retired = _apply(
        repo,
        [
            _op(
                "retire",
                scope="book",
                book_id="book-A",
                target_page_id=page_id,
                reason="读者已澄清",
            )
        ],
        expected_versions={page_id: 1},
        message_ids_to_mark=second_ids,
        now_ms=3_000_000,
    )
    assert isinstance(retired, list)
    assert len(retired) == 1
    page = retired[0]
    assert isinstance(page, WikiPage)
    assert page.id == page_id
    assert page.scope == "book"
    assert page.book_id == "book-A"
    assert page.title == "周伯通"
    assert page.summary == "原摘要"
    assert page.body_markdown == "原正文"
    assert page.origin == "auto"
    assert page.status == "retired"
    assert page.version == 2
    assert page.created_at_ms == 1_000_000
    assert page.updated_at_ms == 3_000_000

    stored = _fetch_page_row(db.dsn, page_id)
    assert stored is not None
    assert stored["status"] == "retired"
    assert stored["version"] == 2

    revisions = _fetch_revisions(db.dsn, page_id)
    assert [r["version"] for r in revisions] == [1, 2]
    assert [r["action"] for r in revisions] == ["create", "retire"]
    assert [r["actor"] for r in revisions] == ["b_auto", "b_auto"]
    assert revisions[1]["snapshot_title"] == "周伯通"
    assert revisions[1]["snapshot_summary"] == "原摘要"
    assert revisions[1]["snapshot_body"] == "原正文"
    assert revisions[1]["reason"] == "读者已澄清"
    assert revisions[1]["created_at_ms"] == 3_000_000

    recent = repo.list_recent_revisions(page_id=page_id, limit=1)
    assert len(recent) == 1
    assert isinstance(recent[0], WikiRevision)
    assert recent[0].version == 2
    assert recent[0].action == "retire"
    assert recent[0].reason == "读者已澄清"
    assert recent[0].snapshot_body == "原正文"

    with pytest.raises(MemoryPageNotFoundError):
        repo.get_page(page_id, current_book_id="book-A")
    assert repo.list_active_pages(scope="book", book_id="book-A") == []
    retired_pages, retired_total = repo.list_wiki_pages(
        scope=None, status="retired", limit=50, offset=0
    )
    assert retired_total == 1
    assert len(retired_pages) == 1
    assert isinstance(retired_pages[0], WikiPage)
    assert retired_pages[0].id == page_id
    assert retired_pages[0].status == "retired"

    processed = _processed_by_id(db.dsn)
    assert [processed[message_id] for message_id in second_ids] == [1, 1]


def test_apply_extraction_protects_explicit_page_on_update_and_rolls_back_whole_batch(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 2 / §13.2 事务与 wiki（P1.2）：批内 update explicit 页抛 MemoryRepoProtectedError，整批回滚——同批合法 create 不建页、explicit 页不变、消息仍 0、无新增修订。"""
    from bookfriend.novel_app.memory.repo import MemoryRepoProtectedError, WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)

    explicit_page, created_flag = repo.explicit_upsert(
        scope="user",
        book_id=None,
        target_page_id=None,
        title="读者偏好",
        summary="偏爱慢节奏",
        body_markdown="读者偏爱慢节奏的叙事",
        now_ms=500_000,
    )
    assert isinstance(explicit_page, WikiPage)
    assert created_flag is True
    assert explicit_page.origin == "explicit"
    assert explicit_page.version == 1
    before = _fetch_page_row(db.dsn, explicit_page.id)
    assert before is not None

    _seed_messages(
        repo,
        session_id="s-p",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "P问"), ("reply", "P答")],
        now_ms=1_000,
    )
    batch_ids = [m.id for m in _fetch_batch(repo, "book-A")]
    assert len(batch_ids) == 2

    operations = [
        _op(
            "create",
            scope="book",
            book_id="book-A",
            title="不应存在的新页",
            summary="新页摘要",
            body_markdown="新页正文",
        ),
        _op(
            "update",
            scope="user",
            book_id=None,
            target_page_id=explicit_page.id,
            title="被篡改的标题",
            summary="被篡改摘要",
            body_markdown="被篡改正文",
        ),
    ]
    with pytest.raises(MemoryRepoProtectedError) as exc_info:
        _apply(
            repo,
            operations,
            expected_versions={explicit_page.id: 1},
            message_ids_to_mark=batch_ids,
            now_ms=2_000_000,
        )
    assert exc_info.value.code == "MEMORY_CONFLICT"

    after = _fetch_page_row(db.dsn, explicit_page.id)
    assert after == before
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_pages") == 1
    assert _count(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_wiki_pages WHERE title = %s",
        ("不应存在的新页",),
    ) == 0
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_revisions") == 1
    revisions = _fetch_revisions(db.dsn, explicit_page.id)
    assert len(revisions) == 1
    assert revisions[0]["action"] == "create"
    processed = _processed_by_id(db.dsn)
    assert [processed[message_id] for message_id in batch_ids] == [0, 0]


def test_apply_extraction_protects_explicit_page_on_retire_and_rolls_back(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 2 / §13.2 事务与 wiki（P1.2）：批内 retire explicit 页同样抛 MemoryRepoProtectedError 并整批回滚。"""
    from bookfriend.novel_app.memory.repo import MemoryRepoProtectedError, WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)

    explicit_page, created_flag = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="用户锁定页",
        summary="用户摘要",
        body_markdown="用户正文",
        now_ms=500_000,
    )
    assert isinstance(explicit_page, WikiPage)
    assert created_flag is True
    before = _fetch_page_row(db.dsn, explicit_page.id)
    assert before is not None
    assert before["status"] == "active"

    _seed_messages(
        repo,
        session_id="s-r",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "R问"), ("reply", "R答")],
        now_ms=1_000,
    )
    batch_ids = [m.id for m in _fetch_batch(repo, "book-A")]
    assert len(batch_ids) == 2

    operations = [
        _op(
            "create",
            scope="book",
            book_id="book-A",
            title="另一不应存在的新页",
            summary="摘要",
            body_markdown="正文",
        ),
        _op(
            "retire",
            scope="book",
            book_id="book-A",
            target_page_id=explicit_page.id,
            reason="试图废止显式页",
        ),
    ]
    with pytest.raises(MemoryRepoProtectedError):
        _apply(
            repo,
            operations,
            expected_versions={explicit_page.id: 1},
            message_ids_to_mark=batch_ids,
            now_ms=2_000_000,
        )

    assert _fetch_page_row(db.dsn, explicit_page.id) == before
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_pages") == 1
    assert _count(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_wiki_pages WHERE title = %s",
        ("另一不应存在的新页",),
    ) == 0
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_revisions") == 1
    processed = _processed_by_id(db.dsn)
    assert [processed[message_id] for message_id in batch_ids] == [0, 0]


def test_apply_extraction_optimistic_lock_missing_and_retired_target_conflicts_roll_back(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 2 apply_extraction_result（P1.2）：乐观锁版本不符、目标页不存在、目标页已 retired 均抛 MemoryRepoConflictError 并整批回滚（消息保持 0、页面与修订不变）。"""
    from bookfriend.novel_app.memory.repo import (
        MemoryRepoConflictError,
        MemoryRepoProtectedError,
        WikiPage,
    )

    db = temp_pg_db()
    repo = _init_repo(db)

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A1问"), ("reply", "A1答")],
        now_ms=1_000,
    )
    first_batch = _fetch_batch(repo, "book-A")
    created = _apply(
        repo,
        [_op("create", scope="book", book_id="book-A", title="待更新页", summary="初始摘要", body_markdown="初始正文")],
        message_ids_to_mark=[m.id for m in first_batch],
        now_ms=1_000_000,
    )
    assert len(created) == 1
    assert isinstance(created[0], WikiPage)
    page = created[0]
    before = _fetch_page_row(db.dsn, page.id)
    assert before is not None
    assert before["version"] == 1

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=2,
        start_seq=2,
        items=[("user", "A2问"), ("reply", "A2答")],
        now_ms=2_000,
    )
    batch2_ids = [m.id for m in _fetch_batch(repo, "book-A")]
    assert len(batch2_ids) == 2
    update_op = _op(
        "update",
        scope="book",
        book_id="book-A",
        target_page_id=page.id,
        title="版本冲突标题",
        summary="冲突摘要",
        body_markdown="冲突正文",
    )

    with pytest.raises(MemoryRepoConflictError) as exc_info:
        _apply(
            repo,
            [update_op],
            expected_versions={page.id: 99},
            message_ids_to_mark=batch2_ids,
            now_ms=2_000_000,
        )
    assert not isinstance(exc_info.value, MemoryRepoProtectedError)
    assert _fetch_page_row(db.dsn, page.id) == before
    processed = _processed_by_id(db.dsn)
    assert [processed[message_id] for message_id in batch2_ids] == [0, 0]
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_revisions") == 1

    missing_id = "missing-page-id-xyz"
    with pytest.raises(MemoryRepoConflictError):
        _apply(
            repo,
            [
                _op(
                    "update",
                    scope="book",
                    book_id="book-A",
                    target_page_id=missing_id,
                    title="给不存在目标",
                    summary="摘要",
                    body_markdown="正文",
                )
            ],
            expected_versions={missing_id: 1},
            message_ids_to_mark=batch2_ids,
            now_ms=2_100_000,
        )
    assert _fetch_page_row(db.dsn, page.id) == before
    processed = _processed_by_id(db.dsn)
    assert [processed[message_id] for message_id in batch2_ids] == [0, 0]
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_pages") == 1
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_revisions") == 1

    retired = _apply(
        repo,
        [
            _op(
                "retire",
                scope="book",
                book_id="book-A",
                target_page_id=page.id,
                reason="正常废止",
            )
        ],
        expected_versions={page.id: 1},
        message_ids_to_mark=batch2_ids,
        now_ms=3_000_000,
    )
    assert isinstance(retired[0], WikiPage)
    assert retired[0].status == "retired"
    assert retired[0].version == 2
    retired_row = _fetch_page_row(db.dsn, page.id)
    assert retired_row is not None

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=3,
        start_seq=4,
        items=[("user", "A3问"), ("reply", "A3答")],
        now_ms=3_000,
    )
    batch3_ids = [m.id for m in _fetch_batch(repo, "book-A")]
    assert len(batch3_ids) == 2
    with pytest.raises(MemoryRepoConflictError):
        _apply(
            repo,
            [
                _op(
                    "update",
                    scope="book",
                    book_id="book-A",
                    target_page_id=page.id,
                    title="修改已废止页",
                    summary="摘要",
                    body_markdown="正文",
                )
            ],
            expected_versions={page.id: 2},
            message_ids_to_mark=batch3_ids,
            now_ms=4_000_000,
        )
    assert _fetch_page_row(db.dsn, page.id) == retired_row
    processed = _processed_by_id(db.dsn)
    assert [processed[message_id] for message_id in batch3_ids] == [0, 0]
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_revisions") == 2


def test_apply_extraction_update_rejects_scope_or_book_mismatch(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 2 apply_extraction_result（P1.2）：update 传入 scope/book_id 与目标页不一致抛 MemoryRepoConflictError 并整批回滚。"""
    from bookfriend.novel_app.memory.repo import MemoryRepoConflictError, WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A1问"), ("reply", "A1答")],
        now_ms=1_000,
    )
    first_batch = _fetch_batch(repo, "book-A")
    created = _apply(
        repo,
        [_op("create", scope="book", book_id="book-A", title="书页", summary="摘要", body_markdown="正文")],
        message_ids_to_mark=[m.id for m in first_batch],
        now_ms=1_000_000,
    )
    assert isinstance(created[0], WikiPage)
    page = created[0]
    before = _fetch_page_row(db.dsn, page.id)
    assert before is not None

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=2,
        start_seq=2,
        items=[("user", "A2问"), ("reply", "A2答")],
        now_ms=2_000,
    )
    batch2_ids = [m.id for m in _fetch_batch(repo, "book-A")]
    assert len(batch2_ids) == 2

    with pytest.raises(MemoryRepoConflictError):
        _apply(
            repo,
            [
                _op(
                    "update",
                    scope="user",
                    book_id=None,
                    target_page_id=page.id,
                    title="改成用户页",
                    summary="摘要",
                    body_markdown="正文",
                )
            ],
            expected_versions={page.id: 1},
            message_ids_to_mark=batch2_ids,
            now_ms=2_000_000,
        )
    assert _fetch_page_row(db.dsn, page.id) == before
    processed = _processed_by_id(db.dsn)
    assert [processed[message_id] for message_id in batch2_ids] == [0, 0]

    with pytest.raises(MemoryRepoConflictError):
        _apply(
            repo,
            [
                _op(
                    "update",
                    scope="book",
                    book_id="book-B",
                    target_page_id=page.id,
                    title="改成别的书",
                    summary="摘要",
                    body_markdown="正文",
                )
            ],
            expected_versions={page.id: 1},
            message_ids_to_mark=batch2_ids,
            now_ms=2_100_000,
        )
    assert _fetch_page_row(db.dsn, page.id) == before
    processed = _processed_by_id(db.dsn)
    assert [processed[message_id] for message_id in batch2_ids] == [0, 0]
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_revisions") == 1


def test_apply_extraction_rejects_unknown_message_id_and_rolls_back(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 2 e)（P1.2）：message_ids_to_mark 含不存在的 id 时抛 MemoryRepoConflictError，整批回滚（合法 create 也不生效、合法消息不翻 1）。"""
    from bookfriend.novel_app.memory.repo import MemoryRepoConflictError

    db = temp_pg_db()
    repo = _init_repo(db)

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A1问"), ("reply", "A1答")],
        now_ms=1_000,
    )
    batch_ids = [m.id for m in _fetch_batch(repo, "book-A")]
    assert len(batch_ids) == 2
    missing_id = max(batch_ids) + 999_999

    with pytest.raises(MemoryRepoConflictError):
        _apply(
            repo,
            [_op("create", scope="book", book_id="book-A", title="不应落库的页", summary="摘要", body_markdown="正文")],
            message_ids_to_mark=[*batch_ids, missing_id],
            now_ms=1_000_000,
        )

    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_pages") == 0
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_revisions") == 0
    processed = _processed_by_id(db.dsn)
    assert [processed[message_id] for message_id in batch_ids] == [0, 0]


def test_apply_extraction_allows_empty_operations_and_empty_message_ids(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 2 / §8.3（P1.2–P1.3）：operations=[] 且 message_ids_to_mark=[] 合法返回 []；空 operations 配真实消息 id 时仍把整批消息翻 1 并返回 []。"""
    db = temp_pg_db()
    repo = _init_repo(db)

    empty_result = _apply(repo, [], expected_versions={}, message_ids_to_mark=[], now_ms=1_000_000)
    assert isinstance(empty_result, list)
    assert empty_result == []
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_pages") == 0

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A1问"), ("reply", "A1答")],
        now_ms=1_000,
    )
    batch_ids = [m.id for m in _fetch_batch(repo, "book-A")]
    assert len(batch_ids) == 2
    result = _apply(repo, [], message_ids_to_mark=batch_ids, now_ms=2_000_000)
    assert isinstance(result, list)
    assert result == []
    processed = _processed_by_id(db.dsn)
    assert [processed[message_id] for message_id in batch_ids] == [1, 1]
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_pages") == 0
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_revisions") == 0


# ---------------------------------------------------------------------------
# 4) explicit_upsert
# ---------------------------------------------------------------------------


def test_explicit_upsert_creates_then_merges_same_scope_book_title(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 3 explicit_upsert / §13.2（P1.2）：首次新建返回 (page, True)、origin='explicit'、version=1，修订 actor='explicit_tool' action='create'；同 (scope, book_id, title) 再次调用合并为同一 id、version=2、created=False、修订 action='update'。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)

    page1, created1 = repo.explicit_upsert(
        scope="user",
        book_id=None,
        target_page_id=None,
        title="阅读偏好",
        summary="偏爱武侠",
        body_markdown="读者偏爱金庸武侠",
        now_ms=1_000_000,
    )
    assert isinstance(page1, WikiPage)
    assert created1 is True
    assert isinstance(page1.id, str) and len(page1.id) > 0
    assert page1.scope == "user"
    assert page1.book_id is None
    assert page1.title == "阅读偏好"
    assert page1.summary == "偏爱武侠"
    assert page1.body_markdown == "读者偏爱金庸武侠"
    assert page1.origin == "explicit"
    assert page1.status == "active"
    assert page1.version == 1
    assert page1.created_at_ms == 1_000_000
    assert page1.updated_at_ms == 1_000_000

    revisions = _fetch_revisions(db.dsn, page1.id)
    assert len(revisions) == 1
    assert revisions[0]["version"] == 1
    assert revisions[0]["action"] == "create"
    assert revisions[0]["actor"] == "explicit_tool"
    assert revisions[0]["snapshot_title"] == "阅读偏好"
    assert revisions[0]["snapshot_summary"] == "偏爱武侠"
    assert revisions[0]["snapshot_body"] == "读者偏爱金庸武侠"
    assert revisions[0]["created_at_ms"] == 1_000_000

    page2, created2 = repo.explicit_upsert(
        scope="user",
        book_id=None,
        target_page_id=None,
        title="阅读偏好",
        summary="更偏爱古龙",
        body_markdown="读者后来又爱古龙",
        now_ms=2_000_000,
    )
    assert isinstance(page2, WikiPage)
    assert created2 is False
    assert page2.id == page1.id
    assert page2.scope == "user"
    assert page2.book_id is None
    assert page2.title == "阅读偏好"
    assert page2.summary == "更偏爱古龙"
    assert page2.body_markdown == "读者后来又爱古龙"
    assert page2.origin == "explicit"
    assert page2.status == "active"
    assert page2.version == 2
    assert page2.created_at_ms == 1_000_000
    assert page2.updated_at_ms == 2_000_000

    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_pages") == 1
    revisions_after = _fetch_revisions(db.dsn, page1.id)
    assert [r["version"] for r in revisions_after] == [1, 2]
    assert [r["action"] for r in revisions_after] == ["create", "update"]
    assert [r["actor"] for r in revisions_after] == ["explicit_tool", "explicit_tool"]
    assert revisions_after[1]["snapshot_title"] == "阅读偏好"
    assert revisions_after[1]["snapshot_summary"] == "更偏爱古龙"
    assert revisions_after[1]["snapshot_body"] == "读者后来又爱古龙"
    assert revisions_after[1]["created_at_ms"] == 2_000_000


def test_explicit_upsert_with_target_upgrades_auto_page_to_explicit(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 3 explicit_upsert（P1.2）：指定 target_page_id 更新 auto 页时 origin 升级为 explicit、version+1、返回 created=False，修订 actor='explicit_tool' action='update'。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A1问"), ("reply", "A1答")],
        now_ms=1_000,
    )
    first_batch = _fetch_batch(repo, "book-A")
    created = _apply(
        repo,
        [_op("create", scope="book", book_id="book-A", title="周伯通", summary="自动摘要", body_markdown="自动正文")],
        message_ids_to_mark=[m.id for m in first_batch],
        now_ms=1_000_000,
    )
    assert isinstance(created[0], WikiPage)
    auto_page = created[0]
    assert auto_page.origin == "auto"
    assert auto_page.version == 1

    page, created_flag = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=auto_page.id,
        title="周伯通",
        summary="用户更正摘要",
        body_markdown="用户说：周伯通不是负心汉",
        now_ms=2_000_000,
    )
    assert isinstance(page, WikiPage)
    assert created_flag is False
    assert page.id == auto_page.id
    assert page.scope == "book"
    assert page.book_id == "book-A"
    assert page.title == "周伯通"
    assert page.summary == "用户更正摘要"
    assert page.body_markdown == "用户说：周伯通不是负心汉"
    assert page.origin == "explicit"
    assert page.status == "active"
    assert page.version == 2
    assert page.created_at_ms == 1_000_000
    assert page.updated_at_ms == 2_000_000

    revisions = _fetch_revisions(db.dsn, auto_page.id)
    assert [r["version"] for r in revisions] == [1, 2]
    assert [r["action"] for r in revisions] == ["create", "update"]
    assert [r["actor"] for r in revisions] == ["b_auto", "explicit_tool"]
    assert revisions[1]["snapshot_body"] == "用户说：周伯通不是负心汉"
    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_pages") == 1

    fetched = repo.get_page(auto_page.id, current_book_id="book-A")
    assert isinstance(fetched, WikiPage)
    assert fetched.id == auto_page.id
    assert fetched.origin == "explicit"
    assert fetched.version == 2


def test_explicit_upsert_target_errors_and_same_title_isolation_across_scopes(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 3 explicit_upsert（P1.2）：target 不存在或已 retired 抛 MemoryPageNotFoundError；scope/book_id 不一致抛 MemoryRepoConflictError；同标题不同 scope/book_id 各自新建不合并。"""
    from bookfriend.novel_app.memory.repo import (
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
        WikiPage,
    )

    db = temp_pg_db()
    repo = _init_repo(db)

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A1问"), ("reply", "A1答")],
        now_ms=1_000,
    )
    first_batch = _fetch_batch(repo, "book-A")
    created = _apply(
        repo,
        [_op("create", scope="book", book_id="book-A", title="会被废止的自动页", summary="摘要", body_markdown="正文")],
        message_ids_to_mark=[m.id for m in first_batch],
        now_ms=1_000_000,
    )
    assert isinstance(created[0], WikiPage)
    auto_page = created[0]

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=2,
        start_seq=2,
        items=[("user", "A2问"), ("reply", "A2答")],
        now_ms=2_000,
    )
    second_batch = _fetch_batch(repo, "book-A")
    retired = _apply(
        repo,
        [_op("retire", scope="book", book_id="book-A", target_page_id=auto_page.id, reason="已过期")],
        expected_versions={auto_page.id: 1},
        message_ids_to_mark=[m.id for m in second_batch],
        now_ms=2_000_000,
    )
    assert isinstance(retired[0], WikiPage)
    assert retired[0].status == "retired"

    with pytest.raises(MemoryPageNotFoundError):
        repo.explicit_upsert(
            scope="book",
            book_id="book-A",
            target_page_id="missing-page-id",
            title="目标不存在",
            summary="摘要",
            body_markdown="正文",
            now_ms=3_000_000,
        )
    with pytest.raises(MemoryPageNotFoundError):
        repo.explicit_upsert(
            scope="book",
            book_id="book-A",
            target_page_id=auto_page.id,
            title="目标已废止",
            summary="摘要",
            body_markdown="正文",
            now_ms=3_000_000,
        )

    user_page, user_created = repo.explicit_upsert(
        scope="user",
        book_id=None,
        target_page_id=None,
        title="同名主题",
        summary="用户摘要",
        body_markdown="用户正文",
        now_ms=3_000_000,
    )
    assert isinstance(user_page, WikiPage)
    assert user_created is True
    user_before = _fetch_page_row(db.dsn, user_page.id)
    assert user_before is not None

    with pytest.raises(MemoryRepoConflictError):
        repo.explicit_upsert(
            scope="book",
            book_id="book-A",
            target_page_id=user_page.id,
            title="同名主题",
            summary="冲突",
            body_markdown="冲突",
            now_ms=4_000_000,
        )
    assert _fetch_page_row(db.dsn, user_page.id) == user_before

    book_a_page, book_a_created = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="同名主题",
        summary="书A摘要",
        body_markdown="书A正文",
        now_ms=4_000_000,
    )
    assert isinstance(book_a_page, WikiPage)
    assert book_a_created is True
    assert book_a_page.id != user_page.id
    assert book_a_page.scope == "book"
    assert book_a_page.book_id == "book-A"
    assert book_a_page.version == 1
    book_a_before = _fetch_page_row(db.dsn, book_a_page.id)

    book_b_page, book_b_created = repo.explicit_upsert(
        scope="book",
        book_id="book-B",
        target_page_id=None,
        title="同名主题",
        summary="书B摘要",
        body_markdown="书B正文",
        now_ms=4_000_000,
    )
    assert isinstance(book_b_page, WikiPage)
    assert book_b_created is True
    assert book_b_page.id not in (user_page.id, book_a_page.id)
    assert book_b_page.book_id == "book-B"
    assert book_b_page.version == 1

    with pytest.raises(MemoryRepoConflictError):
        repo.explicit_upsert(
            scope="user",
            book_id=None,
            target_page_id=book_a_page.id,
            title="同名主题",
            summary="冲突",
            body_markdown="冲突",
            now_ms=5_000_000,
        )
    assert _fetch_page_row(db.dsn, book_a_page.id) == book_a_before

    with pytest.raises(MemoryRepoConflictError):
        repo.explicit_upsert(
            scope="book",
            book_id="book-A",
            target_page_id=book_b_page.id,
            title="同名主题",
            summary="冲突",
            body_markdown="冲突",
            now_ms=5_000_000,
        )

    # 同 scope 同标题再次调用仍然合并
    user_merged, user_merged_created = repo.explicit_upsert(
        scope="user",
        book_id=None,
        target_page_id=None,
        title="同名主题",
        summary="用户摘要二",
        body_markdown="用户正文二",
        now_ms=5_000_000,
    )
    assert isinstance(user_merged, WikiPage)
    assert user_merged_created is False
    assert user_merged.id == user_page.id
    assert user_merged.version == 2
    assert user_merged.summary == "用户摘要二"
    assert user_merged.body_markdown == "用户正文二"

    assert _count(db.dsn, "SELECT COUNT(*) AS total FROM memory_wiki_pages") == 4


# ---------------------------------------------------------------------------
# 5) get_page / 列表 / 修订历史 / 统计
# ---------------------------------------------------------------------------


def test_get_page_scope_visibility_and_retired_page_not_found(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 2 get_page（P1.2）：active user 页任意 current_book_id 可读；active book 页仅匹配 current_book_id 可读（其他书或 None 抛 MemoryPageNotFoundError）；retired 页与不存在页抛 MemoryPageNotFoundError。"""
    from bookfriend.novel_app.memory.repo import MemoryPageNotFoundError, WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)

    user_page, user_created = repo.explicit_upsert(
        scope="user",
        book_id=None,
        target_page_id=None,
        title="跨书偏好",
        summary="用户摘要",
        body_markdown="用户正文",
        now_ms=1_000_000,
    )
    assert isinstance(user_page, WikiPage)
    assert user_created is True
    book_page, book_created = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="本书看法",
        summary="书摘要",
        body_markdown="书正文",
        now_ms=2_000_000,
    )
    assert isinstance(book_page, WikiPage)
    assert book_created is True

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A1问"), ("reply", "A1答")],
        now_ms=1_000,
    )
    first_batch = _fetch_batch(repo, "book-A")
    created = _apply(
        repo,
        [_op("create", scope="book", book_id="book-A", title="已废止页", summary="摘要", body_markdown="正文")],
        message_ids_to_mark=[m.id for m in first_batch],
        now_ms=3_000_000,
    )
    assert isinstance(created[0], WikiPage)
    auto_page = created[0]

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=2,
        start_seq=2,
        items=[("user", "A2问"), ("reply", "A2答")],
        now_ms=2_000,
    )
    second_batch = _fetch_batch(repo, "book-A")
    retired = _apply(
        repo,
        [_op("retire", scope="book", book_id="book-A", target_page_id=auto_page.id, reason="过期")],
        expected_versions={auto_page.id: 1},
        message_ids_to_mark=[m.id for m in second_batch],
        now_ms=4_000_000,
    )
    assert isinstance(retired[0], WikiPage)
    assert retired[0].status == "retired"

    fetched_user_a = repo.get_page(user_page.id, current_book_id="book-A")
    assert isinstance(fetched_user_a, WikiPage)
    assert fetched_user_a.id == user_page.id
    assert fetched_user_a.scope == "user"
    assert fetched_user_a.book_id is None
    fetched_user_none = repo.get_page(user_page.id, current_book_id=None)
    assert isinstance(fetched_user_none, WikiPage)
    assert fetched_user_none.id == user_page.id
    fetched_user_b = repo.get_page(user_page.id, current_book_id="book-B")
    assert isinstance(fetched_user_b, WikiPage)
    assert fetched_user_b.id == user_page.id

    fetched_book = repo.get_page(book_page.id, current_book_id="book-A")
    assert isinstance(fetched_book, WikiPage)
    assert fetched_book.id == book_page.id
    assert fetched_book.scope == "book"
    assert fetched_book.book_id == "book-A"
    assert fetched_book.title == "本书看法"
    assert fetched_book.summary == "书摘要"
    assert fetched_book.body_markdown == "书正文"
    assert fetched_book.origin == "explicit"
    assert fetched_book.status == "active"
    assert fetched_book.version == 1
    assert fetched_book.created_at_ms == 2_000_000
    assert fetched_book.updated_at_ms == 2_000_000

    with pytest.raises(MemoryPageNotFoundError):
        repo.get_page(book_page.id, current_book_id="book-B")
    with pytest.raises(MemoryPageNotFoundError):
        repo.get_page(book_page.id, current_book_id=None)
    with pytest.raises(MemoryPageNotFoundError):
        repo.get_page(auto_page.id, current_book_id="book-A")
    with pytest.raises(MemoryPageNotFoundError):
        repo.get_page(auto_page.id, current_book_id=None)
    with pytest.raises(MemoryPageNotFoundError):
        repo.get_page("no-such-page-id", current_book_id=None)
    with pytest.raises(MemoryPageNotFoundError):
        repo.get_page("no-such-page-id", current_book_id="book-A")


def test_list_active_pages_and_list_pages_for_index_order_and_limits(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 2 预筛候选页辅助查询（P1.2）：list_active_pages 按 scope/book_id 过滤、排除 retired、按 updated_at_ms DESC, id ASC 排序；list_pages_for_index 返回 (user 组, book 组) 各自限量且 current_book_id=None 时 book 组为空。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)

    user1, c1 = repo.explicit_upsert(
        scope="user", book_id=None, target_page_id=None, title="U1",
        summary="s", body_markdown="b", now_ms=1_000_000,
    )
    user2, _ = repo.explicit_upsert(
        scope="user", book_id=None, target_page_id=None, title="U2",
        summary="s", body_markdown="b", now_ms=2_000_000,
    )
    user3, _ = repo.explicit_upsert(
        scope="user", book_id=None, target_page_id=None, title="U3",
        summary="s", body_markdown="b", now_ms=3_000_000,
    )
    assert c1 is True
    a1, _ = repo.explicit_upsert(
        scope="book", book_id="book-A", target_page_id=None, title="A1",
        summary="s", body_markdown="b", now_ms=1_000_000,
    )
    a2, _ = repo.explicit_upsert(
        scope="book", book_id="book-A", target_page_id=None, title="A2",
        summary="s", body_markdown="b", now_ms=2_000_000,
    )
    a3, _ = repo.explicit_upsert(
        scope="book", book_id="book-A", target_page_id=None, title="A3",
        summary="s", body_markdown="b", now_ms=3_000_000,
    )
    b1, _ = repo.explicit_upsert(
        scope="book", book_id="book-B", target_page_id=None, title="B1",
        summary="s", body_markdown="b", now_ms=1_000_000,
    )
    for page in (user1, user2, user3, a1, a2, a3, b1):
        assert isinstance(page, WikiPage)

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A1问"), ("reply", "A1答")],
        now_ms=1_000,
    )
    first_batch = _fetch_batch(repo, "book-A")
    created = _apply(
        repo,
        [_op("create", scope="book", book_id="book-A", title="A-retired", summary="s", body_markdown="b")],
        message_ids_to_mark=[m.id for m in first_batch],
        now_ms=4_000_000,
    )
    assert isinstance(created[0], WikiPage)
    auto_page = created[0]

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=2,
        start_seq=2,
        items=[("user", "A2问"), ("reply", "A2答")],
        now_ms=2_000,
    )
    second_batch = _fetch_batch(repo, "book-A")
    retired = _apply(
        repo,
        [_op("retire", scope="book", book_id="book-A", target_page_id=auto_page.id, reason="r")],
        expected_versions={auto_page.id: 1},
        message_ids_to_mark=[m.id for m in second_batch],
        now_ms=5_000_000,
    )
    assert isinstance(retired[0], WikiPage)
    assert retired[0].status == "retired"

    user_pages = repo.list_active_pages(scope="user", book_id=None)
    assert all(isinstance(page, WikiPage) for page in user_pages)
    assert [page.id for page in user_pages] == [user3.id, user2.id, user1.id]
    assert all(
        page.scope == "user" and page.book_id is None and page.status == "active"
        for page in user_pages
    )

    a_pages = repo.list_active_pages(scope="book", book_id="book-A")
    assert all(isinstance(page, WikiPage) for page in a_pages)
    assert [page.id for page in a_pages] == [a3.id, a2.id, a1.id]
    assert all(
        page.scope == "book" and page.book_id == "book-A" and page.status == "active"
        for page in a_pages
    )

    b_pages = repo.list_active_pages(scope="book", book_id="book-B")
    assert [page.id for page in b_pages] == [b1.id]
    assert repo.list_active_pages(scope="book", book_id="book-C") == []

    tie1, _ = repo.explicit_upsert(
        scope="user", book_id=None, target_page_id=None, title="T1",
        summary="s", body_markdown="b", now_ms=6_000_000,
    )
    tie2, _ = repo.explicit_upsert(
        scope="user", book_id=None, target_page_id=None, title="T2",
        summary="s", body_markdown="b", now_ms=6_000_000,
    )
    assert isinstance(tie1, WikiPage)
    assert isinstance(tie2, WikiPage)
    tie_order = sorted([tie1.id, tie2.id])
    user_pages_tied = repo.list_active_pages(scope="user", book_id=None)
    assert [page.id for page in user_pages_tied[:2]] == tie_order
    assert [page.id for page in user_pages_tied[2:]] == [user3.id, user2.id, user1.id]

    user_group, book_group = repo.list_pages_for_index(
        current_book_id="book-A", max_user=2, max_book=2
    )
    assert all(isinstance(page, WikiPage) for page in user_group)
    assert all(isinstance(page, WikiPage) for page in book_group)
    assert [page.id for page in user_group] == tie_order
    assert all(page.scope == "user" and page.book_id is None for page in user_group)
    assert [page.id for page in book_group] == [a3.id, a2.id]
    assert all(
        page.scope == "book" and page.book_id == "book-A" for page in book_group
    )

    none_user, none_book = repo.list_pages_for_index(
        current_book_id=None, max_user=2, max_book=2
    )
    assert [page.id for page in none_user] == tie_order
    assert none_book == []

    all_user, all_book = repo.list_pages_for_index(
        current_book_id="book-B", max_user=10, max_book=10
    )
    assert len(all_user) == 5
    assert [page.id for page in all_user] == [*tie_order, user3.id, user2.id, user1.id]
    assert [page.id for page in all_book] == [b1.id]


def test_list_wiki_pages_filters_pagination_and_totals(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 5 list_wiki_pages（P1.2）：返回 (pages, 精确 total)；limit/offset 分页不重不漏；scope 与 status 过滤生效。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)

    u1, _ = repo.explicit_upsert(
        scope="user", book_id=None, target_page_id=None, title="用户页一",
        summary="s", body_markdown="b", now_ms=1_000_000,
    )
    u2, _ = repo.explicit_upsert(
        scope="user", book_id=None, target_page_id=None, title="用户页二",
        summary="s", body_markdown="b", now_ms=2_000_000,
    )
    a1, _ = repo.explicit_upsert(
        scope="book", book_id="book-A", target_page_id=None, title="书页一",
        summary="s", body_markdown="b", now_ms=3_000_000,
    )
    assert all(isinstance(page, WikiPage) for page in (u1, u2, a1))

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A1问"), ("reply", "A1答")],
        now_ms=1_000,
    )
    first_batch = _fetch_batch(repo, "book-A")
    created = _apply(
        repo,
        [_op("create", scope="book", book_id="book-A", title="待废止自动页", summary="s", body_markdown="b")],
        message_ids_to_mark=[m.id for m in first_batch],
        now_ms=3_500_000,
    )
    assert isinstance(created[0], WikiPage)
    auto_page = created[0]

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=2,
        start_seq=2,
        items=[("user", "A2问"), ("reply", "A2答")],
        now_ms=2_000,
    )
    second_batch = _fetch_batch(repo, "book-A")
    retired_result = _apply(
        repo,
        [_op("retire", scope="book", book_id="book-A", target_page_id=auto_page.id, reason="过期")],
        expected_versions={auto_page.id: 1},
        message_ids_to_mark=[m.id for m in second_batch],
        now_ms=4_500_000,
    )
    assert isinstance(retired_result[0], WikiPage)
    retired_page = retired_result[0]
    assert retired_page.status == "retired"
    all_ids = {u1.id, u2.id, a1.id, retired_page.id}

    first_page, total_first = repo.list_wiki_pages(
        scope=None, status=None, limit=2, offset=0
    )
    second_page, total_second = repo.list_wiki_pages(
        scope=None, status=None, limit=2, offset=2
    )
    assert total_first == 4
    assert total_second == 4
    assert len(first_page) == 2
    assert len(second_page) == 2
    assert all(
        isinstance(page, WikiPage) for page in [*first_page, *second_page]
    )
    first_ids = {page.id for page in first_page}
    second_ids = {page.id for page in second_page}
    assert first_ids.isdisjoint(second_ids)
    assert first_ids | second_ids == all_ids

    third_page, total_third = repo.list_wiki_pages(
        scope=None, status=None, limit=2, offset=4
    )
    assert total_third == 4
    assert third_page == []

    user_list, user_total = repo.list_wiki_pages(
        scope="user", status=None, limit=50, offset=0
    )
    assert user_total == 2
    assert len(user_list) == 2
    assert {page.id for page in user_list} == {u1.id, u2.id}
    assert all(
        isinstance(page, WikiPage) and page.scope == "user" and page.book_id is None
        for page in user_list
    )

    book_list, book_total = repo.list_wiki_pages(
        scope="book", status=None, limit=50, offset=0
    )
    assert book_total == 2
    assert len(book_list) == 2
    assert {page.id for page in book_list} == {a1.id, retired_page.id}
    assert all(
        isinstance(page, WikiPage) and page.scope == "book" and page.book_id == "book-A"
        for page in book_list
    )

    retired_list, retired_total = repo.list_wiki_pages(
        scope=None, status="retired", limit=50, offset=0
    )
    assert retired_total == 1
    assert len(retired_list) == 1
    assert isinstance(retired_list[0], WikiPage)
    assert retired_list[0].id == retired_page.id
    assert retired_list[0].status == "retired"

    active_book, active_book_total = repo.list_wiki_pages(
        scope="book", status="active", limit=50, offset=0
    )
    assert active_book_total == 1
    assert len(active_book) == 1
    assert isinstance(active_book[0], WikiPage)
    assert active_book[0].id == a1.id

    retired_user, retired_user_total = repo.list_wiki_pages(
        scope="user", status="retired", limit=50, offset=0
    )
    assert retired_user_total == 0
    assert retired_user == []


def test_list_recent_revisions_page_history_and_global_limit(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 5 list_recent_revisions（P1.2）：按 version DESC 返回指定页最近 limit 条 WikiRevision（字段与快照值完整）；page_id=None 返回全局最近 limit 条。"""
    from bookfriend.novel_app.memory.repo import WikiPage, WikiRevision

    db = temp_pg_db()
    repo = _init_repo(db)

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A1问"), ("reply", "A1答")],
        now_ms=1_000,
    )
    first_batch = _fetch_batch(repo, "book-A")
    created = _apply(
        repo,
        [_op("create", scope="book", book_id="book-A", title="标题V1", summary="摘要S1", body_markdown="正文B1")],
        message_ids_to_mark=[m.id for m in first_batch],
        now_ms=1_000_000,
    )
    assert isinstance(created[0], WikiPage)
    page = created[0]

    _apply(
        repo,
        [_op("update", scope="book", book_id="book-A", target_page_id=page.id, title="标题V2", summary="摘要S2", body_markdown="正文B2")],
        expected_versions={page.id: 1},
        now_ms=2_000_000,
    )
    _apply(
        repo,
        [_op("update", scope="book", book_id="book-A", target_page_id=page.id, title="标题V3", summary="摘要S3", body_markdown="正文B3")],
        expected_versions={page.id: 2},
        now_ms=3_000_000,
    )
    _apply(
        repo,
        [_op("update", scope="book", book_id="book-A", target_page_id=page.id, title="标题V4", summary="摘要S4", body_markdown="正文B4")],
        expected_versions={page.id: 3},
        now_ms=4_000_000,
    )

    recent_two = repo.list_recent_revisions(page_id=page.id, limit=2)
    assert isinstance(recent_two, list)
    assert len(recent_two) == 2
    assert all(isinstance(revision, WikiRevision) for revision in recent_two)
    assert [revision.version for revision in recent_two] == [4, 3]
    assert recent_two[0].page_id == page.id
    assert recent_two[0].action == "update"
    assert recent_two[0].actor == "b_auto"
    assert recent_two[0].snapshot_title == "标题V4"
    assert recent_two[0].snapshot_summary == "摘要S4"
    assert recent_two[0].snapshot_body == "正文B4"
    assert recent_two[0].created_at_ms == 4_000_000
    assert isinstance(recent_two[0].reason, str)
    assert recent_two[1].version == 3
    assert recent_two[1].snapshot_title == "标题V3"
    assert recent_two[1].snapshot_summary == "摘要S3"
    assert recent_two[1].snapshot_body == "正文B3"
    assert recent_two[1].created_at_ms == 3_000_000

    all_revisions = repo.list_recent_revisions(page_id=page.id, limit=10)
    assert [revision.version for revision in all_revisions] == [4, 3, 2, 1]
    assert [revision.action for revision in all_revisions] == [
        "update",
        "update",
        "update",
        "create",
    ]
    assert all_revisions[3].snapshot_title == "标题V1"
    assert all_revisions[3].snapshot_summary == "摘要S1"
    assert all_revisions[3].snapshot_body == "正文B1"
    assert all_revisions[3].created_at_ms == 1_000_000

    other = _apply(
        repo,
        [_op("create", scope="user", book_id=None, title="另一页", summary="摘要", body_markdown="正文")],
        now_ms=5_000_000,
    )
    assert isinstance(other[0], WikiPage)
    other_page = other[0]

    global_recent = repo.list_recent_revisions(page_id=None, limit=3)
    assert len(global_recent) == 3
    assert all(isinstance(revision, WikiRevision) for revision in global_recent)
    assert {revision.created_at_ms for revision in global_recent} == {
        5_000_000,
        4_000_000,
        3_000_000,
    }
    assert any(
        revision.page_id == other_page.id
        and revision.action == "create"
        and revision.created_at_ms == 5_000_000
        for revision in global_recent
    )
    assert {revision.page_id for revision in global_recent} <= {page.id, other_page.id}


def test_stats_snapshot_returns_exact_seven_counts(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 5 stats_snapshot（P1.2）：恰好 7 个键且为精确计数：total_conversations / unprocessed_messages / unembedded_messages 与 active/user/book/explicit 页数。"""
    from bookfriend.novel_app.memory.repo import WikiPage

    db = temp_pg_db()
    repo = _init_repo(db)

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A1问"), ("reply", "A1答")],
        now_ms=1_000,
    )
    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=2,
        start_seq=2,
        items=[("user", "A2问"), ("reply", "A2答")],
        now_ms=2_000,
    )
    _seed_messages(
        repo,
        session_id="s-b",
        book_id="book-B",
        turn_index=1,
        start_seq=0,
        items=[("user", "B1问"), ("reply", "B1答")],
        now_ms=3_000,
    )

    initial = repo.stats_snapshot()
    assert isinstance(initial, dict)
    assert set(initial.keys()) == {
        "total_conversations",
        "unprocessed_messages",
        "unembedded_messages",
        "active_wiki_pages",
        "user_wiki_pages",
        "book_wiki_pages",
        "explicit_wiki_pages",
    }
    assert initial == {
        "total_conversations": 6,
        "unprocessed_messages": 6,
        "unembedded_messages": 6,
        "active_wiki_pages": 0,
        "user_wiki_pages": 0,
        "book_wiki_pages": 0,
        "explicit_wiki_pages": 0,
    }
    assert all(
        isinstance(value, int) and not isinstance(value, bool)
        for value in initial.values()
    )

    book_a_batch = _fetch_batch(repo, "book-A")
    assert len(book_a_batch) == 4
    auto_book = _apply(
        repo,
        [_op("create", scope="book", book_id="book-A", title="自动书页", summary="s", body_markdown="b")],
        message_ids_to_mark=[m.id for m in book_a_batch],
        now_ms=1_000_000,
    )
    assert isinstance(auto_book[0], WikiPage)

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=3,
        start_seq=4,
        items=[("user", "A3问"), ("reply", "A3答")],
        now_ms=4_000,
    )
    third_batch = _fetch_batch(repo, "book-A")
    assert [m.content for m in third_batch] == ["A3问", "A3答"]
    auto_user = _apply(
        repo,
        [_op("create", scope="user", book_id=None, title="自动用户页", summary="s", body_markdown="b")],
        message_ids_to_mark=[m.id for m in third_batch],
        now_ms=2_000_000,
    )
    assert isinstance(auto_user[0], WikiPage)

    explicit_user, explicit_user_created = repo.explicit_upsert(
        scope="user", book_id=None, target_page_id=None, title="显式用户页",
        summary="s", body_markdown="b", now_ms=3_000_000,
    )
    explicit_book, explicit_book_created = repo.explicit_upsert(
        scope="book", book_id="book-A", target_page_id=None, title="显式书页",
        summary="s", body_markdown="b", now_ms=4_000_000,
    )
    assert explicit_user_created is True
    assert explicit_book_created is True
    assert isinstance(explicit_user, WikiPage)
    assert isinstance(explicit_book, WikiPage)

    retired = _apply(
        repo,
        [_op("retire", scope="book", book_id="book-A", target_page_id=auto_book[0].id, reason="测试废止")],
        expected_versions={auto_book[0].id: 1},
        now_ms=5_000_000,
    )
    assert isinstance(retired[0], WikiPage)
    assert retired[0].status == "retired"

    stats = repo.stats_snapshot()
    assert stats == {
        "total_conversations": 8,
        "unprocessed_messages": 2,
        "unembedded_messages": 8,
        "active_wiki_pages": 3,
        "user_wiki_pages": 2,
        "book_wiki_pages": 1,
        "explicit_wiki_pages": 2,
    }

    _seed_messages(
        repo,
        session_id="s-b",
        book_id="book-B",
        turn_index=2,
        start_seq=10,
        items=[("progress", "仅过程播报")],
        now_ms=5_000,
    )
    stats_with_progress = repo.stats_snapshot()
    assert stats_with_progress["total_conversations"] == 9
    assert stats_with_progress["unprocessed_messages"] == 3
    assert stats_with_progress["active_wiki_pages"] == 3
    assert stats_with_progress["user_wiki_pages"] == 2
    assert stats_with_progress["book_wiki_pages"] == 1
    assert stats_with_progress["explicit_wiki_pages"] == 2


# ---------------------------------------------------------------------------
# 6) 向量、pgvector SQL 与按 id 批量读取
# ---------------------------------------------------------------------------


def test_save_embeddings_validates_dimension_atomically_and_is_idempotent(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 4 save_embeddings / fetch_pending_embeddings（P1.2）：向量维度必须 1792（任一不符抛 ValueError 且零写入）；返回更新行数；重复写入同一 id 不覆盖（AND embedding IS NULL）；pending 只取未向量 user/reply 按 id ASC 且 limit 生效。"""
    db = temp_pg_db()
    repo = _init_repo(db)

    _seed_messages(
        repo,
        session_id="s-va",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A原话一"), ("reply", "A回复一"), ("progress", "A过程播报")],
        now_ms=1_000,
    )
    _seed_messages(
        repo,
        session_id="s-vb",
        book_id="book-B",
        turn_index=1,
        start_seq=0,
        items=[("user", "B原话一"), ("reply", "B回复一")],
        now_ms=2_000,
    )
    _seed_messages(
        repo,
        session_id="s-vn",
        book_id=None,
        turn_index=1,
        start_seq=0,
        items=[("user", "N原话一"), ("reply", "N回复一")],
        now_ms=3_000,
    )

    rows = _fetchall(
        db.dsn, "SELECT id, kind, content FROM memory_conversations ORDER BY id ASC"
    )
    assert len(rows) == 7
    embeddable = [row for row in rows if row["kind"] in ("user", "reply")]
    assert len(embeddable) == 6
    expected_pending = [(row["id"], row["content"]) for row in embeddable]
    expected_ids = [row["id"] for row in embeddable]
    progress_ids = [row["id"] for row in rows if row["kind"] == "progress"]
    assert len(progress_ids) == 1

    pending = repo.fetch_pending_embeddings(limit=10)
    assert isinstance(pending, list)
    assert len(pending) == 6
    assert all(isinstance(item, tuple) and len(item) == 2 for item in pending)
    assert all(
        isinstance(item[0], int) and not isinstance(item[0], bool)
        for item in pending
    )
    assert all(isinstance(item[1], str) for item in pending)
    assert [item[0] for item in pending] == expected_ids
    assert [(item[0], item[1]) for item in pending] == expected_pending
    assert progress_ids[0] not in [item[0] for item in pending]

    limited_three = repo.fetch_pending_embeddings(limit=3)
    assert [item[0] for item in limited_three] == expected_ids[:3]
    assert [(item[0], item[1]) for item in limited_three] == expected_pending[:3]

    vec_a = _basis_vector_1792(0)
    vec_b = _oblique_vector_1792()
    vec_other = _basis_vector_1792(2)

    with pytest.raises(ValueError):
        repo.save_embeddings(
            items=[(expected_ids[0], vec_a), (expected_ids[1], [0.1, 0.2, 0.3])]
        )
    assert _count(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_conversations WHERE embedding IS NOT NULL",
    ) == 0
    assert repo.fetch_pending_embeddings(limit=10) == pending

    written = repo.save_embeddings(
        items=[(expected_ids[0], vec_a), (expected_ids[1], vec_b)]
    )
    assert written == 2
    assert _count(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_conversations WHERE embedding IS NOT NULL",
    ) == 2
    assert _count(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_conversations WHERE id = %s AND embedding IS NOT NULL",
        (expected_ids[0],),
    ) == 1
    assert _count(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_conversations WHERE id = %s AND embedding IS NOT NULL",
        (expected_ids[1],),
    ) == 1
    assert _count(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_conversations WHERE id = %s AND embedding IS NULL",
        (progress_ids[0],),
    ) == 1

    rewritten = repo.save_embeddings(
        items=[(expected_ids[0], vec_other), (expected_ids[1], vec_other)]
    )
    assert rewritten == 0
    distance_same = _fetchall(
        db.dsn,
        "SELECT (embedding <=> %s::vector)::float8 AS dist "
        "FROM memory_conversations WHERE id = %s",
        (_vector_text(vec_a), expected_ids[0]),
    )[0]["dist"]
    assert distance_same == pytest.approx(0.0, abs=1e-6)
    distance_other = _fetchall(
        db.dsn,
        "SELECT (embedding <=> %s::vector)::float8 AS dist "
        "FROM memory_conversations WHERE id = %s",
        (_vector_text(vec_other), expected_ids[0]),
    )[0]["dist"]
    assert distance_other == pytest.approx(1.0, abs=1e-6)

    remaining_three = repo.fetch_pending_embeddings(limit=3)
    assert [item[0] for item in remaining_three] == expected_ids[2:5]
    remaining_all = repo.fetch_pending_embeddings(limit=10)
    assert [item[0] for item in remaining_all] == expected_ids[2:]
    assert [(item[0], item[1]) for item in remaining_all] == expected_pending[2:]

    saved_remaining = repo.save_embeddings(
        items=[(item[0], vec_a) for item in remaining_all]
    )
    assert saved_remaining == 4
    assert repo.fetch_pending_embeddings(limit=10) == []
    assert _count(
        db.dsn,
        "SELECT COUNT(*) AS total FROM memory_conversations WHERE embedding IS NOT NULL",
    ) == 6


def test_search_vector_conversations_similarity_order_scopes_and_excludes_progress(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 4 search_vector_conversations / §5.2 pgvector（P1.2）：余弦相似度降序 + id ASC 决胜；restrict_to_book=True 按 book_id_filter 精确过滤（None 只匹配无书行）；False 跨书召回且不含 progress；返回 (DialogueMessage, float)。"""
    from bookfriend.novel_app.memory.repo import DialogueMessage

    db = temp_pg_db()
    repo = _init_repo(db)

    _seed_messages(
        repo,
        session_id="s-sa",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[
            ("user", "A1 与查询同向"),
            ("reply", "A2 余弦零点六"),
            ("progress", "P 过程播报同向"),
        ],
        now_ms=1_000,
    )
    _seed_messages(
        repo,
        session_id="s-sb",
        book_id="book-B",
        turn_index=1,
        start_seq=0,
        items=[("user", "B 书向量同向")],
        now_ms=2_000,
    )
    _seed_messages(
        repo,
        session_id="s-sn",
        book_id=None,
        turn_index=1,
        start_seq=0,
        items=[("user", "N 无书向量")],
        now_ms=3_000,
    )

    rows = _fetchall(db.dsn, "SELECT id, content FROM memory_conversations")
    assert len(rows) == 5
    id_by_content = {row["content"]: row["id"] for row in rows}
    id_a1 = id_by_content["A1 与查询同向"]
    id_a2 = id_by_content["A2 余弦零点六"]
    id_b = id_by_content["B 书向量同向"]
    id_n = id_by_content["N 无书向量"]
    id_p = id_by_content["P 过程播报同向"]

    vec_query = _basis_vector_1792(0)
    vec_same = _basis_vector_1792(0)
    vec_06 = _oblique_vector_1792()

    saved = repo.save_embeddings(
        items=[
            (id_a1, vec_same),
            (id_a2, vec_06),
            (id_b, vec_same),
            (id_n, vec_06),
        ]
    )
    assert saved == 4
    _execute(
        db.dsn,
        "UPDATE memory_conversations SET embedding = %s::vector WHERE id = %s",
        (_vector_text(vec_same), id_p),
    )

    book_a_hits = repo.search_vector_conversations(
        query_vector=vec_query,
        book_id_filter="book-A",
        restrict_to_book=True,
        limit=10,
    )
    assert isinstance(book_a_hits, list)
    assert len(book_a_hits) == 2
    assert all(isinstance(hit, tuple) and len(hit) == 2 for hit in book_a_hits)
    assert all(isinstance(hit[0], DialogueMessage) for hit in book_a_hits)
    assert all(
        isinstance(hit[1], float) and not isinstance(hit[1], bool)
        for hit in book_a_hits
    )
    assert [hit[0].id for hit in book_a_hits] == [id_a1, id_a2]
    assert [hit[0].content for hit in book_a_hits] == ["A1 与查询同向", "A2 余弦零点六"]
    assert [hit[0].kind for hit in book_a_hits] == ["user", "reply"]
    assert all(hit[0].book_id == "book-A" for hit in book_a_hits)
    assert book_a_hits[0][1] == pytest.approx(1.0, abs=1e-6)
    assert book_a_hits[1][1] == pytest.approx(0.6, abs=1e-6)
    assert id_p not in [hit[0].id for hit in book_a_hits]

    limited_book_a = repo.search_vector_conversations(
        query_vector=vec_query,
        book_id_filter="book-A",
        restrict_to_book=True,
        limit=1,
    )
    assert len(limited_book_a) == 1
    assert limited_book_a[0][0].id == id_a1
    assert limited_book_a[0][1] == pytest.approx(1.0, abs=1e-6)

    book_b_hits = repo.search_vector_conversations(
        query_vector=vec_query,
        book_id_filter="book-B",
        restrict_to_book=True,
        limit=10,
    )
    assert len(book_b_hits) == 1
    assert book_b_hits[0][0].id == id_b
    assert book_b_hits[0][0].book_id == "book-B"
    assert book_b_hits[0][1] == pytest.approx(1.0, abs=1e-6)

    none_book_hits = repo.search_vector_conversations(
        query_vector=vec_query,
        book_id_filter=None,
        restrict_to_book=True,
        limit=10,
    )
    assert len(none_book_hits) == 1
    assert none_book_hits[0][0].id == id_n
    assert none_book_hits[0][0].book_id is None
    assert none_book_hits[0][1] == pytest.approx(0.6, abs=1e-6)

    expected_ties_high = sorted([id_a1, id_b])
    expected_ties_low = sorted([id_a2, id_n])
    expected_order = [*expected_ties_high, *expected_ties_low]
    all_hits = repo.search_vector_conversations(
        query_vector=vec_query,
        book_id_filter=None,
        restrict_to_book=False,
        limit=10,
    )
    assert len(all_hits) == 4
    assert all(isinstance(hit[0], DialogueMessage) for hit in all_hits)
    assert [hit[0].id for hit in all_hits] == expected_order
    assert [hit[1] for hit in all_hits] == pytest.approx(
        [1.0, 1.0, 0.6, 0.6], abs=1e-6
    )
    assert id_p not in [hit[0].id for hit in all_hits]
    assert "P 过程播报同向" not in [hit[0].content for hit in all_hits]
    assert {hit[0].book_id for hit in all_hits} == {"book-A", "book-B", None}

    top_two = repo.search_vector_conversations(
        query_vector=vec_query,
        book_id_filter=None,
        restrict_to_book=False,
        limit=2,
    )
    assert len(top_two) == 2
    assert [hit[0].id for hit in top_two] == expected_ties_high
    assert [hit[1] for hit in top_two] == pytest.approx([1.0, 1.0], abs=1e-6)
    assert id_p not in [hit[0].id for hit in top_two]


def test_get_conversations_by_ids_preserves_first_seen_order_and_skips_missing(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 4 get_conversations_by_ids（P1.2）：按传入 ids 首次出现顺序返回 DialogueMessage，不存在的 id 跳过，ids=[] 返回 []。"""
    from bookfriend.novel_app.memory.repo import DialogueMessage

    db = temp_pg_db()
    repo = _init_repo(db)

    _seed_messages(
        repo,
        session_id="s-a",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A问"), ("reply", "A答")],
        now_ms=1_000,
    )
    _seed_messages(
        repo,
        session_id="s-b",
        book_id="book-B",
        turn_index=1,
        start_seq=0,
        items=[("user", "B问"), ("reply", "B答")],
        now_ms=2_000,
    )
    rows = _fetchall(db.dsn, "SELECT id, content FROM memory_conversations")
    id_by_content = {row["content"]: row["id"] for row in rows}
    id_a_ask = id_by_content["A问"]
    id_a_reply = id_by_content["A答"]
    id_b_reply = id_by_content["B答"]
    missing_id = max(id_by_content.values()) + 1_000_000

    fetched = repo.get_conversations_by_ids(
        [id_b_reply, id_a_reply, missing_id, id_a_ask]
    )
    assert isinstance(fetched, list)
    assert len(fetched) == 3
    assert all(isinstance(item, DialogueMessage) for item in fetched)
    assert [item.id for item in fetched] == [id_b_reply, id_a_reply, id_a_ask]
    assert [item.content for item in fetched] == ["B答", "A答", "A问"]

    first = fetched[0]
    assert first.session_id == "s-b"
    assert first.seq == 1
    assert first.book_id == "book-B"
    assert first.turn_index == 1
    assert first.role == "assistant"
    assert first.kind == "reply"
    assert first.content == "B答"
    assert first.created_at_ms == 2_000
    assert first.memory_processed == 0

    assert repo.get_conversations_by_ids([]) == []
    assert repo.get_conversations_by_ids([missing_id, missing_id + 5]) == []

    single = repo.get_conversations_by_ids([id_a_ask])
    assert len(single) == 1
    assert isinstance(single[0], DialogueMessage)
    assert single[0].id == id_a_ask
    assert single[0].session_id == "s-a"
    assert single[0].seq == 0
    assert single[0].book_id == "book-A"
    assert single[0].role == "user"
    assert single[0].kind == "user"
    assert single[0].memory_processed == 0


def test_fetch_bm25_corpus_returns_user_and_reply_rows_with_book_id(
    temp_pg_db: Callable[[], Any],
) -> None:
    """§6.2 4 fetch_bm25_corpus（P1.2）：返回全库 kind IN ('user','reply') 行的 (id, book_id, content) 元组，不含 progress。"""
    db = temp_pg_db()
    repo = _init_repo(db)

    _seed_messages(
        repo,
        session_id="s-ca",
        book_id="book-A",
        turn_index=1,
        start_seq=0,
        items=[("user", "A原话"), ("reply", "A回复"), ("progress", "A过程")],
        now_ms=1_000,
    )
    _seed_messages(
        repo,
        session_id="s-cb",
        book_id="book-B",
        turn_index=1,
        start_seq=0,
        items=[("user", "B原话")],
        now_ms=2_000,
    )
    _seed_messages(
        repo,
        session_id="s-cn",
        book_id=None,
        turn_index=1,
        start_seq=0,
        items=[("user", "N原话")],
        now_ms=3_000,
    )

    rows = _fetchall(
        db.dsn, "SELECT id, book_id, kind, content FROM memory_conversations"
    )
    expected = {
        (row["id"], row["book_id"], row["content"])
        for row in rows
        if row["kind"] in ("user", "reply")
    }
    assert len(rows) == 5
    assert len(expected) == 4

    corpus = repo.fetch_bm25_corpus()
    assert isinstance(corpus, list)
    assert len(corpus) == 4
    assert all(isinstance(item, tuple) and len(item) == 3 for item in corpus)
    assert {tuple(item) for item in corpus} == expected
    assert all(
        isinstance(item[0], int) and not isinstance(item[0], bool)
        for item in corpus
    )
    assert "A过程" not in [item[2] for item in corpus]
    assert {item[1] for item in corpus} == {"book-A", "book-B", None}
