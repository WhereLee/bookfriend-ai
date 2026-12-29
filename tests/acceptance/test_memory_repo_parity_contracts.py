"""契约：内存参考实现与 SQLite 仓储在核心业务语义上必须一致（H-2 后续护栏）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _sqlite_repo(tmp_path: Path) -> Any:
    from bookfriend.novel_app.memory.config import MemorySettings
    from bookfriend.novel_app.memory.db import db_connection, ensure_schema
    from bookfriend.novel_app.memory.sqlite_repo import SqliteMemoryRepo

    settings = MemorySettings.from_mapping(
        {
            "BOOKFRIEND_MEMORY_ENABLED": "true",
            "BOOKFRIEND_MEMORY_DB_PATH": str(tmp_path / "memory.sqlite3"),
        }
    )
    with db_connection(settings) as conn:
        ensure_schema(conn)
    return SqliteMemoryRepo(settings)


def _inmemory_repo() -> Any:
    from support.memory_inmemory import InMemoryMemoryRepo

    return InMemoryMemoryRepo()


def _rows() -> list[Any]:
    from bookfriend.novel_app.memory.repo import DialogueMessageInput

    return [
        DialogueMessageInput(
            session_id="s1",
            seq=0,
            book_id="book-A",
            turn_index=1,
            role="user",
            kind="user",
            content="第一问",
            created_at_ms=1000,
        ),
        DialogueMessageInput(
            session_id="s1",
            seq=1,
            book_id="book-A",
            turn_index=1,
            role="assistant",
            kind="reply",
            content="第一答",
            created_at_ms=1001,
        ),
    ]


def _first_apply(repo: Any, batch_ids: list[int]) -> list[Any]:
    from bookfriend.novel_app.memory.repo import (
        MemoryOperationInput,
        MemoryPointOperationInput,
        ProfileUpdateInput,
        PromptFeedbackInput,
    )

    return repo.apply_extraction_result(
        operations=[
            MemoryOperationInput(
                action="create",
                scope="book",
                book_id="book-A",
                title="对周伯通的态度",
                summary="觉得他天真",
                body_markdown="正文",
                reason="读者原话",
                evidence_message_ids=(batch_ids[0],),
                importance=4,
            )
        ],
        expected_versions={},
        message_ids_to_mark=batch_ids,
        prompt_version="parity",
        now_ms=2000,
        profile_updates=[
            ProfileUpdateInput(
                action="upsert",
                category="reading_taste",
                content="看重人物复杂性",
                importance=4,
                reason="原话",
                evidence_message_ids=(batch_ids[0],),
            )
        ],
        prompt_feedback=PromptFeedbackInput(
            should_update=True,
            book_id="book-A",
            new_prompt="更关注周伯通",
            reason="新立场",
            evidence_message_ids=(batch_ids[0],),
            expected_version=0,
        ),
        point_operations=[
            MemoryPointOperationInput(
                action="create",
                scope="book",
                book_id="book-A",
                content="对周伯通持同情态度",
                reason="原话",
                evidence_message_ids=(batch_ids[0],),
                importance=3,
            )
        ],
        expected_point_versions={},
    )


def _snapshot(tmp_path: Path | None) -> dict[str, Any]:
    from bookfriend.novel_app.memory.repo import (
        MemoryOperationInput,
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
    )

    repo = _sqlite_repo(tmp_path) if tmp_path is not None else _inmemory_repo()
    inserted = repo.commit_ingest_batch(
        session_id="s1",
        book_id="book-A",
        rows=_rows(),
        next_last_seq=1,
        byte_offset=10,
        turn_counter=1,
        now_ms=1000,
    )
    batch = repo.fetch_unprocessed_batch(
        book_id="book-A",
        max_messages=10,
        max_dialogue_chars=10000,
        context_per_message_chars=6000,
    )
    batch_ids = [message.id for message in batch]
    pages = _first_apply(repo, batch_ids)
    page = pages[0]

    stale_conflict = None
    updated = repo.admin_update_page(
        page_id=page.id,
        expected_version=1,
        title="对周伯通的态度（修订）",
        summary="觉得他天真又通透",
        body_markdown="修订正文",
        importance=2,
        scope="book",
        book_id="book-A",
        reason="补充",
        now_ms=3000,
    )
    try:
        repo.admin_update_page(
            page_id=page.id,
            expected_version=1,
            title="过期更新",
            summary="过期",
            body_markdown="过期",
            importance=2,
            scope="book",
            book_id="book-A",
            reason="过期",
            now_ms=3001,
        )
    except MemoryRepoConflictError as exc:
        stale_conflict = type(exc).__name__

    retired = repo.admin_retire_page(
        page_id=page.id,
        expected_version=updated.version,
        reason="读者改口",
        now_ms=4000,
    )
    restored = repo.admin_restore_page(
        page_id=page.id,
        expected_version=retired.version,
        reason="撤销遗忘",
        now_ms=5000,
    )

    cross_book = None
    try:
        repo.get_page(page.id, current_book_id="book-B")
    except MemoryPageNotFoundError as exc:
        cross_book = type(exc).__name__

    atomic_failure = None
    try:
        repo.apply_extraction_result(
            operations=[
                MemoryOperationInput(
                    action="create",
                    scope="user",
                    book_id=None,
                    title="不应落库",
                    summary="不应落库",
                    body_markdown="不应落库",
                    evidence_message_ids=(),
                ),
                MemoryOperationInput(
                    action="update",
                    scope="book",
                    book_id="book-A",
                    target_page_id=page.id,
                    title="冲突更新",
                    summary="冲突",
                    body_markdown="冲突",
                    reason="冲突",
                    evidence_message_ids=(),
                ),
            ],
            expected_versions={page.id: 1},
            message_ids_to_mark=[],
            prompt_version="parity",
            now_ms=6000,
        )
    except MemoryRepoConflictError as exc:
        atomic_failure = type(exc).__name__

    active_pages = repo.list_active_pages(scope="book", book_id="book-A")
    profile = repo.list_profile_items(status="active")
    points = repo.list_active_points(scope="book", book_id="book-A")
    prompt = repo.get_book_prompt("book-A")
    stats = repo.stats_snapshot()
    state = repo.get_ingest_cursor_state("s1")

    return {
        "inserted": inserted,
        "batch_contents": [message.content for message in batch],
        "page_after_apply": (
            page.title,
            page.summary,
            page.body_markdown,
            page.scope,
            page.book_id,
            page.origin,
            page.status,
            page.version,
            page.importance,
        ),
        "stale_conflict": stale_conflict,
        "updated": (
            updated.title,
            updated.summary,
            updated.version,
            updated.status,
        ),
        "retired": (retired.status, retired.version),
        "restored": (restored.status, restored.version),
        "cross_book": cross_book,
        "atomic_failure": atomic_failure,
        "active_titles": sorted(item.title for item in active_pages),
        "profile": [
            (item.category, item.content, item.importance, item.origin, item.status)
            for item in profile
        ],
        "points": sorted(
            (item.scope, item.content, item.importance, item.status, item.version)
            for item in points
        ),
        "prompt": (
            prompt.prompt,
            prompt.version,
            prompt.updated_by,
        )
        if prompt is not None
        else None,
        "stats": stats,
        "cursor": (state.last_seq, state.byte_offset, state.turn_counter, state.book_id),
    }


def test_inmemory_and_sqlite_repos_produce_same_semantic_snapshot(tmp_path: Path) -> None:
    memory = _snapshot(None)
    sqlite = _snapshot(tmp_path)

    assert memory == sqlite


def test_parity_snapshot_pins_expected_business_values(tmp_path: Path) -> None:
    snapshot = _snapshot(tmp_path)

    assert snapshot["inserted"] == 2
    assert snapshot["batch_contents"] == ["第一问", "第一答"]
    assert snapshot["page_after_apply"] == (
        "对周伯通的态度",
        "觉得他天真",
        "正文",
        "book",
        "book-A",
        "auto",
        "active",
        1,
        4,
    )
    assert snapshot["stale_conflict"] == "MemoryRepoConflictError"
    assert snapshot["updated"] == (
        "对周伯通的态度（修订）",
        "觉得他天真又通透",
        2,
        "active",
    )
    assert snapshot["retired"] == ("retired", 3)
    assert snapshot["restored"] == ("active", 4)
    assert snapshot["cross_book"] == "MemoryPageNotFoundError"
    assert snapshot["atomic_failure"] == "MemoryRepoConflictError"
    assert snapshot["active_titles"] == ["对周伯通的态度（修订）"]
    assert snapshot["profile"] == [("reading_taste", "看重人物复杂性", 4, "auto", "active")]
    assert snapshot["points"] == [("book", "对周伯通持同情态度", 3, "active", 1)]
    assert snapshot["prompt"] == ("更关注周伯通", 1, "auto_feedback")
    assert snapshot["stats"]["active_wiki_pages"] == 1
    assert snapshot["stats"]["unprocessed_messages"] == 0
    assert snapshot["cursor"] == (1, 10, 1, "book-A")
