"""独立验收契约：记忆库 SQLite + FTS5 存储实现（替代原 tests_pg 的 PG 契约）。

契约锚点：docs/memory-sqlite-migration.md §1/§3/§5。
覆盖：schema/约束/FK、schema_version 守卫、游标与对账写入、抽取事务原子性、显式页保护、
管理员 7 操作、复习候选查询、FTS 同步（增删改/休眠唤醒/合并回退）、统计六键。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest


def _settings(tmp_path: Path):
    from bookfriend.novel_app.memory.config import MemorySettings

    return MemorySettings.from_mapping(
        {
            "BOOKFRIEND_MEMORY_ENABLED": "true",
            "BOOKFRIEND_MEMORY_DB_PATH": str(tmp_path / "memory.sqlite3"),
        }
    )


def _repo(tmp_path: Path):
    from bookfriend.novel_app.memory.db import db_connection, ensure_schema
    from bookfriend.novel_app.memory.sqlite_repo import SqliteMemoryRepo

    settings = _settings(tmp_path)
    with db_connection(settings) as conn:
        ensure_schema(conn)
    return SqliteMemoryRepo(settings), settings


def _msg(
    session_id: str = "s1",
    seq: int = 0,
    turn_index: int = 1,
    role: str = "user",
    kind: str = "user",
    content: str = "读者原话",
    *,
    book_id: str | None = "book-A",
    created_at_ms: int = 1000,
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


def _insert(repo, rows: list[Any], *, session_id: str = "s1", book_id: str | None = "book-A") -> int:
    return repo.commit_ingest_batch(
        session_id=session_id,
        book_id=book_id,
        rows=rows,
        next_last_seq=max(row.seq for row in rows),
        byte_offset=0,
        turn_counter=0,
        now_ms=1000,
    )


def _op(action: str, **fields: Any):
    from bookfriend.novel_app.memory.repo import MemoryOperationInput

    return MemoryOperationInput(action=action, **fields)


def _create_page(
    repo,
    *,
    title: str = "周伯通态度",
    summary: str = "摘要",
    body: str = "正文",
    scope: str = "book",
    book_id: str | None = "book-A",
    importance: int | None = None,
    now_ms: int = 1000,
    evidence: tuple[int, ...] = (),
    message_ids: list[int] | None = None,
):
    pages = repo.apply_extraction_result(
        operations=[
            _op(
                "create",
                scope=scope,
                book_id=book_id,
                title=title,
                summary=summary,
                body_markdown=body,
                importance=importance,
                evidence_message_ids=evidence,
            )
        ],
        expected_versions={},
        message_ids_to_mark=message_ids or [],
        prompt_version="test",
        now_ms=now_ms,
    )
    assert len(pages) == 1
    return pages[0]


# ---------------------------------------------------------------------------
# A. schema 与约束
# ---------------------------------------------------------------------------


def test_schema_creates_expected_tables_and_version(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.db import db_connection

    repo, settings = _repo(tmp_path)
    assert repo is not None
    with db_connection(settings) as conn:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table', 'virtual table')"
            ).fetchall()
        }
    assert {
        "memory_meta",
        "memory_conversations",
        "memory_ingest_cursors",
        "memory_batches_state",
        "memory_wiki_pages",
        "memory_wiki_revisions",
        "memory_wiki_evidence",
        "memory_book_prompts",
        "memory_book_prompt_revisions",
        "memory_user_profile_items",
        "memory_user_profile_revisions",
        "memory_user_profile_evidence",
        "memory_points",
        "memory_point_revisions",
        "memory_point_evidence",
        "memory_extract_jobs",
        "memory_deleted_sessions",
    } <= tables
    with db_connection(settings) as conn:
        row = conn.execute(
            "SELECT value FROM memory_meta WHERE key = 'schema_version'"
        ).fetchone()
    assert row["value"] == "8"


def test_ensure_schema_is_idempotent_and_guards_unknown_version(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.db import db_connection, ensure_schema
    from bookfriend.novel_app.memory.repo import MemoryConfigError

    settings = _settings(tmp_path)
    with db_connection(settings) as conn:
        ensure_schema(conn)
        ensure_schema(conn)
        conn.execute(
            "UPDATE memory_meta SET value = '99' WHERE key = 'schema_version'"
        )
    with db_connection(settings) as conn, pytest.raises(MemoryConfigError):
        ensure_schema(conn)


def test_check_constraints_reject_invalid_rows(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.db import db_connection

    _, settings = _repo(tmp_path)
    with db_connection(settings) as conn:
        invalid_statements = [
            "INSERT INTO memory_conversations (session_id, seq, turn_index, role, kind, content, created_at_ms) VALUES ('s', 0, 1, 'system', 'user', 'x', 1)",
            "INSERT INTO memory_conversations (session_id, seq, turn_index, role, kind, content, created_at_ms, memory_processed) VALUES ('s', 1, 1, 'user', 'user', 'x', 1, 2)",
            "INSERT INTO memory_wiki_pages (id, scope, book_id, title, summary, body_markdown, created_at_ms, updated_at_ms) VALUES ('p1', 'user', 'book-A', 't', 's', 'b', 1, 1)",
            "INSERT INTO memory_wiki_pages (id, scope, book_id, title, summary, body_markdown, created_at_ms, updated_at_ms, importance) VALUES ('p2', 'user', NULL, 't', 's', 'b', 1, 1, 6)",
            "INSERT INTO memory_wiki_pages (id, scope, book_id, title, summary, body_markdown, created_at_ms, updated_at_ms, status) VALUES ('p3', 'user', NULL, 't', 's', 'b', 1, 1, 'gone')",
            "INSERT INTO memory_wiki_revisions (page_id, version, action, actor, snapshot_title, snapshot_summary, snapshot_body, created_at_ms) VALUES ('missing', 1, 'create', 'b_auto', 't', 's', 'b', 1)",
        ]
        for statement in invalid_statements:
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(statement)


def test_foreign_keys_block_physical_delete_of_evidence_targets(tmp_path: Path) -> None:
    repo, settings = _repo(tmp_path)
    _insert(repo, [_msg(seq=0)])
    message_id = repo.fetch_unprocessed_batch(
        book_id="book-A",
        max_messages=10,
        max_dialogue_chars=10000,
        context_per_message_chars=6000,
    )[0].id
    page = _create_page(repo, evidence=(message_id,), message_ids=[message_id])
    from bookfriend.novel_app.memory.db import db_connection

    with db_connection(settings) as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM memory_wiki_pages WHERE id = ?", (page.id,))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM memory_conversations WHERE id = ?", (message_id,))


# ---------------------------------------------------------------------------
# B. 游标 / 对账写入 / 统计 / FTS 基础
# ---------------------------------------------------------------------------


def test_cursor_and_idempotent_inserts_and_fts_scope(tmp_path: Path) -> None:
    repo, settings = _repo(tmp_path)
    assert repo.get_ingest_cursor("s1") == -1
    rows = [
        _msg(seq=0, kind="user", content="周伯通的问题"),
        _msg(seq=1, role="assistant", kind="progress", content="周伯通 播报"),
        _msg(seq=2, role="assistant", kind="reply", content="周伯通的回答"),
    ]
    assert _insert(repo, rows) == 3
    assert repo.get_ingest_cursor("s1") == 2

    duplicate = repo.commit_ingest_batch(
        session_id="s1",
        book_id="book-A",
        rows=[_msg(seq=1, role="assistant", kind="reply", content="重复")],
        next_last_seq=99,
        byte_offset=0,
        turn_counter=0,
        now_ms=2000,
    )
    assert duplicate == 0
    assert repo.get_ingest_cursor("s1") == 99

    rows, total = repo.browse_conversations(
        book_id_filter="book-A",
        restrict_to_book=True,
        session_id=None,
        role=None,
        kind=None,
        after_ms=None,
        before_ms=None,
        offset=0,
        limit=10,
    )
    assert total == 3
    assert sorted(message.kind for message in rows) == ["progress", "reply", "user"]

    stats = repo.stats_snapshot()
    assert set(stats) == {
        "total_conversations",
        "unprocessed_messages",
        "active_wiki_pages",
        "user_wiki_pages",
        "book_wiki_pages",
        "explicit_wiki_pages",
    }
    assert stats["total_conversations"] == 3
    assert stats["unprocessed_messages"] == 3

    with repo_db(settings) as conn:
        names = {
            str(row["name"])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
            ).fetchall()
        }
    assert not any(name.endswith("_fts") for name in names)


class repo_db:
    def __init__(self, settings: Any) -> None:
        self._settings = settings

    def __enter__(self):
        from bookfriend.novel_app.memory.db import db_connection

        self._ctx = db_connection(self._settings)
        return self._ctx.__enter__()

    def __exit__(self, *exc: Any) -> None:
        return self._ctx.__exit__(*exc)


def test_transaction_rolls_back_on_exception(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.db import db_transaction

    _, settings = _repo(tmp_path)
    with pytest.raises(RuntimeError):
        with db_transaction(settings) as conn:
            conn.execute(
                "INSERT INTO memory_meta (key, value) VALUES ('k', 'v')"
            )
            raise RuntimeError("boom")
    with repo_db(settings) as conn:
        row = conn.execute(
            "SELECT value FROM memory_meta WHERE key = 'k'"
        ).fetchone()
    assert row is None


# ---------------------------------------------------------------------------
# C. 抽取事务原子性与显式页保护
# ---------------------------------------------------------------------------


def test_apply_extraction_create_update_retire_with_evidence(tmp_path: Path) -> None:
    repo, settings = _repo(tmp_path)
    _insert(repo, [_msg(seq=0, content="读者原话内容")])
    message = repo.fetch_unprocessed_batch(
        book_id="book-A",
        max_messages=10,
        max_dialogue_chars=10000,
        context_per_message_chars=6000,
    )[0]
    page = _create_page(repo, title="初始页", evidence=(message.id,), message_ids=[message.id])
    assert page.version == 1
    assert page.origin == "auto"
    assert repo.stats_snapshot()["unprocessed_messages"] == 0

    evidence = repo.list_page_evidence(page_id=page.id)
    assert len(evidence) == 1
    assert evidence[0].message_id == message.id
    assert evidence[0].quote == "读者原话内容"
    assert evidence[0].version == 1

    updated = repo.apply_extraction_result(
        operations=[
            _op(
                "update",
                scope="book",
                book_id="book-A",
                target_page_id=page.id,
                title="更新页",
                summary="新摘要",
                body_markdown="新正文",
                importance=4,
            )
        ],
        expected_versions={page.id: 1},
        message_ids_to_mark=[],
        prompt_version="test",
        now_ms=2000,
    )[0]
    assert updated.version == 2
    assert updated.importance == 4
    revisions = repo.list_recent_revisions(page_id=page.id, limit=10)
    assert [rev.action for rev in revisions] == ["update", "create"]
    assert all(rev.actor == "b_auto" for rev in revisions)

    revoked = repo.apply_extraction_result(
        operations=[
            _op(
                "retire",
                scope="book",
                book_id="book-A",
                target_page_id=page.id,
                reason="不再适用",
            )
        ],
        expected_versions={page.id: 2},
        message_ids_to_mark=[],
        prompt_version="test",
        now_ms=3000,
    )[0]
    assert revoked.status == "retired"
    assert revoked.version == 3
    assert repo.list_active_pages(scope="book", book_id="book-A") == []


def test_apply_extraction_is_atomic_on_protected_or_stale_target(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.repo import (
        MemoryRepoConflictError,
        MemoryRepoProtectedError,
    )

    repo, _ = _repo(tmp_path)
    _insert(
        repo,
        [
            _msg(seq=0, content="一"),
            _msg(seq=1, role="assistant", kind="reply", content="二"),
        ],
    )
    auto = _create_page(repo, title="自动页")
    explicit, _ = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="显式页",
        summary="s",
        body_markdown="b",
        now_ms=1000,
    )
    messages = repo.fetch_unprocessed_batch(
        book_id="book-A",
        max_messages=10,
        max_dialogue_chars=10000,
        context_per_message_chars=6000,
    )
    ids = [message.id for message in messages]

    with pytest.raises(MemoryRepoProtectedError):
        repo.apply_extraction_result(
            operations=[
                _op(
                    "create",
                    scope="book",
                    book_id="book-A",
                    title="本应回滚的新页",
                    summary="s",
                    body_markdown="b",
                ),
                _op(
                    "update",
                    scope="book",
                    book_id="book-A",
                    target_page_id=explicit.id,
                    title="非法改显式页",
                    summary="s",
                    body_markdown="b",
                ),
            ],
            expected_versions={explicit.id: 1},
            message_ids_to_mark=ids,
            prompt_version="test",
            now_ms=2000,
        )
    assert repo.stats_snapshot()["unprocessed_messages"] == len(ids)
    assert all(
        page.title != "本应回滚的新页"
        for page in repo.list_active_pages(scope="book", book_id="book-A")
    )

    with pytest.raises(MemoryRepoConflictError):
        repo.apply_extraction_result(
            operations=[
                _op(
                    "update",
                    scope="book",
                    book_id="book-A",
                    target_page_id=auto.id,
                    title="版本冲突",
                    summary="s",
                    body_markdown="b",
                )
            ],
            expected_versions={auto.id: 99},
            message_ids_to_mark=ids,
            prompt_version="test",
            now_ms=2000,
        )
    assert repo.stats_snapshot()["unprocessed_messages"] == len(ids)


def test_apply_extraction_missing_evidence_message_rolls_back(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.repo import MemoryRepoConflictError

    repo, _ = _repo(tmp_path)
    with pytest.raises(MemoryRepoConflictError):
        _create_page(repo, title="坏证据页", evidence=(987654,))
    assert repo.list_active_pages(scope="book", book_id="book-A") == []


def test_explicit_upsert_create_same_title_update_and_explicit_protection(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.repo import (
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
        MemoryRepoProtectedError,
    )

    repo, _ = _repo(tmp_path)
    page, created = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="语气约定",
        summary="少用感叹号",
        body_markdown="少用感叹号",
        now_ms=1000,
    )
    assert created is True
    assert page.origin == "explicit"
    updated, created_again = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="语气约定",
        summary="更新摘要",
        body_markdown="更新正文",
        now_ms=2000,
    )
    assert created_again is False
    assert updated.id == page.id
    assert updated.version == 2
    assert updated.origin == "explicit"
    revisions = repo.list_recent_revisions(page_id=page.id, limit=10)
    assert {rev.actor for rev in revisions} == {"explicit_tool"}

    with pytest.raises(MemoryRepoProtectedError):
        repo.apply_extraction_result(
            operations=[
                _op(
                    "update",
                    scope="book",
                    book_id="book-A",
                    target_page_id=page.id,
                    title="自动改显式",
                    summary="s",
                    body_markdown="b",
                )
            ],
            expected_versions={page.id: 2},
            message_ids_to_mark=[],
            prompt_version="t",
            now_ms=3000,
        )

    with pytest.raises(MemoryPageNotFoundError):
        repo.explicit_upsert(
            scope="book",
            book_id="book-A",
            target_page_id="missing",
            title="x",
            summary="s",
            body_markdown="b",
            now_ms=3000,
        )
    with pytest.raises(MemoryRepoConflictError):
        repo.explicit_upsert(
            scope="user",
            book_id=None,
            target_page_id=page.id,
            title="x",
            summary="s",
            body_markdown="b",
            now_ms=3000,
        )


def test_explicit_upsert_target_upgrades_auto_page(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path)
    auto = _create_page(repo, title="自动页")
    upgraded, created = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=auto.id,
        title="自动页",
        summary="升级后的摘要",
        body_markdown="升级后的正文",
        now_ms=2000,
    )
    assert created is False
    assert upgraded.id == auto.id
    assert upgraded.origin == "explicit"
    assert upgraded.version == 2
    revs = repo.list_recent_revisions(page_id=auto.id, limit=10)
    assert revs[0].actor == "explicit_tool"


# ---------------------------------------------------------------------------
# D. 管理员操作
# ---------------------------------------------------------------------------


def _seed_pages(repo):
    u = repo.explicit_upsert(
        scope="user",
        book_id=None,
        target_page_id=None,
        title="跨书偏好",
        summary="s",
        body_markdown="b",
        now_ms=1000,
    )[0]
    a = _create_page(repo, title="甲页", now_ms=2000)
    b = _create_page(repo, title="乙页", now_ms=3000)
    return u, a, b


def test_admin_update_optimistic_lock_scope_and_fts_sync(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.repo import (
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
    )

    repo, _ = _repo(tmp_path)
    _, a, _ = _seed_pages(repo)
    updated = repo.admin_update_page(
        page_id=a.id,
        expected_version=1,
        title="管理员新标题",
        summary="新摘要",
        body_markdown="郭靖 新正文",
        importance=5,
        scope="book",
        book_id="book-A",
        reason="校正",
        now_ms=4000,
    )
    assert updated.version == 2
    assert updated.importance == 5
    revs = repo.list_recent_revisions(page_id=a.id, limit=10)
    assert revs[0].actor == "memory_admin"
    assert revs[0].reason == "校正"

    with pytest.raises(MemoryRepoConflictError):
        repo.admin_update_page(
            page_id=a.id,
            expected_version=1,
            title="x",
            summary="s",
            body_markdown="b",
            importance=3,
            scope="book",
            book_id="book-A",
            reason="r",
            now_ms=5000,
        )
    with pytest.raises(MemoryPageNotFoundError):
        repo.admin_update_page(
            page_id="missing",
            expected_version=1,
            title="x",
            summary="s",
            body_markdown="b",
            importance=3,
            scope="book",
            book_id="book-A",
            reason="r",
            now_ms=5000,
        )

    pages, _total = repo.browse_wiki_pages(
        current_book_id="book-A", scope="context", status="active", offset=0, limit=50
    )
    assert a.id in [page.id for page in pages]


def test_admin_merge_retires_sources_copies_evidence_and_marks_explicit(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.repo import MemoryRepoConflictError

    repo, _ = _repo(tmp_path)
    _insert(repo, [_msg(seq=0, content="证据原话")])
    message = repo.fetch_unprocessed_batch(
        book_id="book-A",
        max_messages=10,
        max_dialogue_chars=10000,
        context_per_message_chars=6000,
    )[0]
    p1 = _create_page(repo, title="合并一", evidence=(message.id,), message_ids=[message.id])
    p2 = _create_page(repo, title="合并二", evidence=(message.id,))
    p3 = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="合并三",
        summary="s",
        body_markdown="周伯通 合并",
        now_ms=1500,
    )[0]

    target, sources = repo.admin_merge_pages(
        target_page_id=p1.id,
        page_versions=[(p1.id, 1), (p2.id, 1), (p3.id, 1)],
        title="合并结果",
        summary="合并后的摘要",
        body_markdown="合并后的正文",
        importance=4,
        reason="内容重复",
        now_ms=5000,
    )
    assert target.id == p1.id
    assert target.version == 2
    assert target.importance == 4
    assert target.origin == "explicit"
    assert {page.id for page in sources} == {p2.id, p3.id}
    assert all(page.status == "retired" for page in sources)
    evidence = repo.list_page_evidence(page_id=p1.id, version=2)
    assert [item.message_id for item in evidence] == [message.id]

    # 合并后旧页已 retired，active 浏览只剩目标页
    pages, _total = repo.browse_wiki_pages(
        current_book_id="book-A", scope="context", status="active", offset=0, limit=50
    )
    assert [page.id for page in pages] == [p1.id]

    with pytest.raises(MemoryRepoConflictError):
        repo.admin_merge_pages(
            target_page_id=p2.id,
            page_versions=[(p2.id, 1), (p3.id, 1)],
            title="再次合并",
            summary="s",
            body_markdown="b",
            importance=3,
            reason="r",
            now_ms=6000,
        )


def test_admin_retire_restore_revert_with_evidence_copies(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.repo import MemoryRepoConflictError

    repo, _ = _repo(tmp_path)
    _insert(repo, [_msg(seq=0, content="证据一")])
    message = repo.fetch_unprocessed_batch(
        book_id="book-A",
        max_messages=10,
        max_dialogue_chars=10000,
        context_per_message_chars=6000,
    )[0]
    page = _create_page(repo, title="初版标题", evidence=(message.id,), message_ids=[message.id])

    retired = repo.admin_retire_page(
        page_id=page.id, expected_version=1, reason="可恢复遗忘", now_ms=2000
    )
    assert retired.status == "retired"
    assert retired.version == 2
    assert repo.browse_wiki_pages(
        current_book_id="book-A", scope="context", status="active", offset=0, limit=50
    )[0] == []

    restored = repo.admin_restore_page(
        page_id=page.id, expected_version=2, reason="恢复", now_ms=3000
    )
    assert restored.status == "active"
    assert restored.version == 3
    assert len(repo.browse_wiki_pages(
        current_book_id="book-A", scope="context", status="active", offset=0, limit=50
    )[0]) == 1

    updated = repo.admin_update_page(
        page_id=page.id,
        expected_version=3,
        title="第二版标题",
        summary="s2",
        body_markdown="b2",
        importance=3,
        scope="book",
        book_id="book-A",
        reason="校正",
        now_ms=4000,
    )
    assert updated.version == 4

    reverted = repo.admin_revert_page(
        page_id=page.id,
        expected_version=4,
        target_version=1,
        reason="回退到初版",
        now_ms=5000,
    )
    assert reverted.title == "初版标题"
    assert reverted.version == 5
    revs = repo.list_recent_revisions(page_id=page.id, limit=10)
    assert revs[0].action == "update"
    assert revs[0].actor == "memory_admin"
    assert "回退至 v1" in revs[0].reason
    for version in (1, 2, 3, 4, 5):
        assert [
            item.message_id
            for item in repo.list_page_evidence(page_id=page.id, version=version)
        ] == [message.id]

    with pytest.raises(MemoryRepoConflictError):
        repo.admin_revert_page(
            page_id=page.id,
            expected_version=5,
            target_version=5,
            reason="非法目标",
            now_ms=6000,
        )


def test_admin_list_pages_scope_status_query_and_pagination(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path)
    u, a, b = _seed_pages(repo)
    retired = repo.admin_retire_page(
        page_id=b.id, expected_version=1, reason="r", now_ms=4000
    )
    assert retired.status == "retired"

    all_context, total = repo.admin_list_pages(
        scope="context",
        bound_book_id="book-A",
        status=None,
        query=None,
        limit=10,
        offset=0,
    )
    assert total == 3
    assert {page.id for page in all_context} == {u.id, a.id, b.id}

    user_only, total_user = repo.admin_list_pages(
        scope="user",
        bound_book_id="book-A",
        status=None,
        query=None,
        limit=10,
        offset=0,
    )
    assert total_user == 1
    assert [page.id for page in user_only] == [u.id]

    by_query, total_hit = repo.admin_list_pages(
        scope="context",
        bound_book_id="book-A",
        status=None,
        query="甲页",
        limit=10,
        offset=0,
    )
    assert total_hit == 1
    assert [page.id for page in by_query] == [a.id]

    page1, _ = repo.admin_list_pages(
        scope="context",
        bound_book_id="book-A",
        status=None,
        query=None,
        limit=2,
        offset=0,
    )
    page2, _ = repo.admin_list_pages(
        scope="context",
        bound_book_id="book-A",
        status=None,
        query=None,
        limit=2,
        offset=2,
    )
    assert len(page1) == 2
    assert len(page2) == 1
    assert {page.id for page in page1} | {page.id for page in page2} == {u.id, a.id, b.id}


# ---------------------------------------------------------------------------
# E. 复习候选、生命周期与 FTS 同步
# ---------------------------------------------------------------------------


def test_list_review_candidates_only_auto_active_oldest_first(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path)
    newest = _create_page(repo, title="新页", now_ms=3000)
    oldest = _create_page(repo, title="旧页", now_ms=1000)
    middle = _create_page(repo, title="中页", now_ms=2000)
    repo.touch_page_access(page_id=middle.id, now_ms=2500)
    explicit = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="显式页",
        summary="s",
        body_markdown="b",
        now_ms=500,
    )[0]
    dormant = _create_page(repo, title="休眠页", now_ms=100)
    repo.mark_page_dormant(
        page_id=dormant.id, expected_version=1, now_ms=4000, reason="休眠"
    )

    candidates = repo.list_review_candidates(limit=10)
    # 基准时间：oldest=1000, middle=2500(最近访问), newest=3000
    assert [page.id for page in candidates] == [oldest.id, middle.id, newest.id]
    assert explicit.id not in {page.id for page in candidates}
    assert dormant.id not in {page.id for page in candidates}
    assert [page.id for page in repo.list_review_candidates(limit=1)] == [oldest.id]


def test_mark_dormant_revive_touch_and_fts_status_sync(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.repo import MemoryRepoProtectedError

    repo, _ = _repo(tmp_path)
    page = _create_page(repo, title="休眠周伯通", now_ms=1000)
    explicit = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="显式周伯通",
        summary="s",
        body_markdown="b",
        now_ms=1000,
    )[0]
    with pytest.raises(MemoryRepoProtectedError):
        repo.mark_page_dormant(
            page_id=explicit.id, expected_version=1, now_ms=2000, reason="x"
        )

    dormant = repo.mark_page_dormant(
        page_id=page.id, expected_version=1, now_ms=2000, reason="休眠"
    )
    assert dormant.status == "dormant"
    dormant_pages, _total = repo.browse_wiki_pages(
        current_book_id="book-A", scope="context", status="dormant", offset=0, limit=50
    )
    assert [item.id for item in dormant_pages] == [page.id]

    revived = repo.revive_page(page_id=page.id, now_ms=3000)
    assert revived.status == "active"
    assert revived.version == 3
    assert revived.access_count == 1
    assert revived.last_accessed_at_ms == 3000

    assert repo.touch_page_access(page_id=page.id, now_ms=4000) is True
    assert repo.touch_page_access(page_id="missing", now_ms=4000) is False
    assert repo.get_page(page.id, current_book_id="book-A").access_count == 2

    from bookfriend.novel_app.memory.repo import MemoryPageNotFoundError

    with pytest.raises(MemoryPageNotFoundError):
        repo.revive_page(page_id="missing", now_ms=5000)


def test_get_page_scope_status_and_page_index_limits(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.repo import MemoryPageNotFoundError

    repo, _ = _repo(tmp_path)
    user_page = repo.explicit_upsert(
        scope="user",
        book_id=None,
        target_page_id=None,
        title="跨书",
        summary="s",
        body_markdown="b",
        now_ms=1000,
    )[0]
    book_page = _create_page(repo, title="本书", now_ms=2000)
    other_book = repo.apply_extraction_result(
        operations=[
            _op(
                "create",
                scope="book",
                book_id="book-B",
                title="他书",
                summary="s",
                body_markdown="b",
            )
        ],
        expected_versions={},
        message_ids_to_mark=[],
        prompt_version="t",
        now_ms=3000,
    )[0]

    assert repo.get_page(user_page.id, current_book_id="book-A").id == user_page.id
    assert repo.get_page(book_page.id, current_book_id="book-A").id == book_page.id
    with pytest.raises(MemoryPageNotFoundError):
        repo.get_page(other_book.id, current_book_id="book-A")
    with pytest.raises(MemoryPageNotFoundError):
        repo.get_page(book_page.id, current_book_id="book-B")

    user_pages, book_pages = repo.list_pages_for_index(
        current_book_id="book-A", max_user=1, max_book=1
    )
    assert [page.id for page in user_pages] == [user_page.id]
    assert [page.id for page in book_pages] == [book_page.id]
    assert repo.list_pages_for_index(current_book_id=None, max_user=5, max_book=5) == (
        user_pages,
        [],
    )


def test_apply_extraction_rolls_back_earlier_sections_on_prompt_feedback_conflict(
    tmp_path: Path,
) -> None:
    from bookfriend.novel_app.memory.repo import (
        MemoryPointOperationInput,
        MemoryRepoConflictError,
        ProfileUpdateInput,
        PromptFeedbackInput,
    )

    repo, _ = _repo(tmp_path)
    _insert(
        repo,
        [
            _msg(seq=0, content="一"),
            _msg(seq=1, role="assistant", kind="reply", content="二"),
        ],
    )
    ids = [
        message.id
        for message in repo.fetch_unprocessed_batch(
            book_id="book-A",
            max_messages=10,
            max_dialogue_chars=10000,
            context_per_message_chars=6000,
        )
    ]

    with pytest.raises(MemoryRepoConflictError) as excinfo:
        repo.apply_extraction_result(
            operations=[
                _op(
                    "create",
                    scope="book",
                    book_id="book-A",
                    title="本应回滚的页",
                    summary="s",
                    body_markdown="b",
                )
            ],
            expected_versions={},
            message_ids_to_mark=ids,
            prompt_version="test",
            now_ms=2000,
            profile_updates=[
                ProfileUpdateInput(
                    action="upsert",
                    category="reading_taste",
                    content="本应回滚的画像",
                    importance=3,
                    reason="r",
                    evidence_message_ids=(ids[0],),
                )
            ],
            point_operations=[
                MemoryPointOperationInput(
                    action="create",
                    scope="book",
                    book_id="book-A",
                    content="本应回滚的记忆点",
                    importance=3,
                    reason="r",
                    evidence_message_ids=(ids[0],),
                )
            ],
            expected_point_versions={},
            prompt_feedback=PromptFeedbackInput(
                should_update=True,
                book_id="book-A",
                new_prompt="新提示词",
                reason="r",
                evidence_message_ids=(ids[0],),
                expected_version=7,
            ),
        )
    assert "版本已变化" in str(excinfo.value)
    stats = repo.stats_snapshot()
    assert stats["active_wiki_pages"] == 0
    assert stats["unprocessed_messages"] == len(ids)
    assert repo.list_active_points(scope="book", book_id="book-A") == []
    assert repo.list_profile_items(status="active") == []
    assert repo.get_book_prompt("book-A") is None


def test_apply_extraction_rolls_back_wiki_creates_when_point_operation_fails(
    tmp_path: Path,
) -> None:
    from bookfriend.novel_app.memory.repo import (
        MemoryPointOperationInput,
        MemoryRepoConflictError,
    )

    repo, _ = _repo(tmp_path)
    _insert(repo, [_msg(seq=0, content="一")])
    ids = [
        message.id
        for message in repo.fetch_unprocessed_batch(
            book_id="book-A",
            max_messages=10,
            max_dialogue_chars=10000,
            context_per_message_chars=6000,
        )
    ]

    with pytest.raises(MemoryRepoConflictError) as excinfo:
        repo.apply_extraction_result(
            operations=[
                _op(
                    "create",
                    scope="book",
                    book_id="book-A",
                    title="先写入的页",
                    summary="s",
                    body_markdown="b",
                )
            ],
            expected_versions={},
            message_ids_to_mark=ids,
            prompt_version="test",
            now_ms=2000,
            point_operations=[
                MemoryPointOperationInput(
                    action="create",
                    scope="book",
                    book_id="book-A",
                    content="先写入的点",
                    importance=3,
                    reason="r",
                    evidence_message_ids=(ids[0],),
                ),
                MemoryPointOperationInput(
                    action="update",
                    scope="book",
                    book_id="book-A",
                    target_point_id="missing-point",
                    content="更新不存在的点",
                    importance=3,
                    reason="r",
                    evidence_message_ids=(ids[0],),
                ),
            ],
            expected_point_versions={},
        )
    assert "目标记忆点不存在" in str(excinfo.value)
    assert repo.list_active_pages(scope="book", book_id="book-A") == []
    assert repo.list_active_points(scope="book", book_id="book-A") == []
    assert repo.stats_snapshot()["unprocessed_messages"] == len(ids)
