from __future__ import annotations

from typing import Any, Callable

from bookfriend.novel_app.memory.db import db_connection, ensure_schema
from bookfriend.novel_app.memory.pg_repo import PgMemoryRepo
from bookfriend.novel_app.memory.repo import DialogueMessageInput


def _init_repo(db: Any) -> PgMemoryRepo:
    with db_connection(db.settings) as conn:
        ensure_schema(conn)
    return PgMemoryRepo(db.settings)


def _message(session_id: str, seq: int, role: str, kind: str, content: str) -> DialogueMessageInput:
    return DialogueMessageInput(
        session_id=session_id,
        seq=seq,
        book_id="book-A",
        turn_index=1,
        role=role,
        kind=kind,
        content=content,
        created_at_ms=1_000,
    )


def test_pg_stats_unembedded_excludes_progress_rows(
    temp_pg_db: Callable[[], Any],
) -> None:
    """记忆真实问题回归：stats.unembedded_messages 只统计 user/reply，不把永不向量化的 progress 计入积压。"""
    db = temp_pg_db()
    repo = _init_repo(db)
    repo.insert_messages_and_advance_cursor(
        session_id="s1",
        book_id="book-A",
        rows=[
            _message("s1", 0, "user", "user", "问"),
            _message("s1", 1, "assistant", "progress", "播报"),
            _message("s1", 2, "assistant", "reply", "答"),
        ],
        next_last_seq=2,
        now_ms=1_000,
    )
    assert repo.stats_snapshot()["unembedded_messages"] == 2
    pending = repo.fetch_pending_embeddings(limit=10)
    assert [content for _, content in pending] == ["问", "答"]
    repo.save_embeddings(
        items=[(message_id, [1.0] + [0.0] * 1791) for message_id, _ in pending]
    )
    assert repo.stats_snapshot()["unembedded_messages"] == 0
