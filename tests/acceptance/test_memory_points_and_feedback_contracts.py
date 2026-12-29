"""独立验收契约：独立记忆点（memory_points）与书本提示词反哺去时间门槛（Schema v8）。

期望全部使用独立字面量，不导入生产常量作为期望值。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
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


def _new_repo(tmp_path: Path, kind: str):
    if kind == "memory":
        from support.memory_inmemory import InMemoryMemoryRepo

        return InMemoryMemoryRepo()
    from bookfriend.novel_app.memory.db import db_connection, ensure_schema
    from bookfriend.novel_app.memory.sqlite_repo import SqliteMemoryRepo

    settings = _settings(tmp_path)
    with db_connection(settings) as conn:
        ensure_schema(conn)
    return SqliteMemoryRepo(settings)


def _commit_turn(
    repo,
    *,
    session_id: str = "s1",
    book_id: str = "book-A",
    turn: int = 1,
    text: str = "读者说：我对周伯通在大理旧事里的做法颇有微词。",
    reply: str = "书友正式回复：我们一起核对原文。",
):
    from bookfriend.novel_app.memory.repo import DialogueMessageInput

    rows = [
        DialogueMessageInput(session_id, turn * 10, book_id, turn, "user", "user", text, 1000 + turn),
        DialogueMessageInput(session_id, turn * 10 + 1, book_id, turn, "assistant", "reply", reply, 1100 + turn),
    ]
    return repo.commit_ingest_batch(
        session_id=session_id,
        book_id=book_id,
        rows=rows,
        next_last_seq=turn * 10 + 1,
        byte_offset=0,
        turn_counter=turn,
        now_ms=2000,
    )


def _point_op(action: str, **fields: Any):
    from bookfriend.novel_app.memory.repo import MemoryPointOperationInput

    return MemoryPointOperationInput(action=action, **fields)


def _json_doc(
    *,
    operations: list[dict[str, Any]] | None = None,
    profile_updates: list[dict[str, Any]] | None = None,
    memory_points: list[dict[str, Any]] | None = None,
    feedback: dict[str, Any] | None = None,
    include_feedback: bool = True,
) -> str:
    payload: dict[str, Any] = {
        "schema_version": 1,
        "operations": operations or [],
        "profile_updates": profile_updates or [],
    }
    if memory_points is not None:
        payload["memory_points"] = memory_points
    if include_feedback:
        payload["prompt_feedback"] = (
            feedback
            if feedback is not None
            else {
                "should_update": False,
                "new_prompt": None,
                "reason": "本段只是核对具体情节，无需调整书本提示词。",
                "evidence_message_ids": [],
            }
        )
    return json.dumps(payload, ensure_ascii=False)


def _facade(repo, tmp_path: Path):
    from bookfriend.novel_app.memory.facade import MemoryServiceFacade

    return MemoryServiceFacade(
        settings=_settings(tmp_path),
        repo=repo,
        wiki_store=SimpleNamespace(),
        extractor=SimpleNamespace(),
        worker=SimpleNamespace(),
        search_engine=SimpleNamespace(),
        projector=SimpleNamespace(),
        list_session_ids=lambda: [],
    )


# ---------------------------------------------------------------------------
# A. Schema v8 与迁移
# ---------------------------------------------------------------------------


def test_schema_v8_tables_job_result_columns_and_version(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.db import db_connection

    repo = _new_repo(tmp_path, "sqlite")
    assert repo is not None
    with db_connection(_settings(tmp_path)) as conn:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table', 'virtual table')"
            ).fetchall()
        }
        assert {
            "memory_points",
            "memory_point_revisions",
            "memory_point_evidence",
        } <= tables
        job_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(memory_extract_jobs)").fetchall()
        }
        assert {
            "applied_operations",
            "profile_updates_applied",
            "memory_points_applied",
            "prompt_updated",
            "prompt_decision_reason",
        } <= job_cols
        version = conn.execute(
            "SELECT value FROM memory_meta WHERE key = 'schema_version'"
        ).fetchone()["value"]
    assert version == "8"


def test_schema_migrates_v7_database_adding_points_and_job_columns(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.db import db_connection, ensure_schema

    settings = _settings(tmp_path)
    db_file = Path(settings.db_path)
    raw = sqlite3.connect(str(db_file))
    try:
        raw.execute("CREATE TABLE memory_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        raw.execute("INSERT INTO memory_meta (key, value) VALUES ('schema_version', '7')")
        raw.execute(
            "CREATE TABLE memory_extract_jobs ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, dedupe_key TEXT NOT NULL UNIQUE, "
            "book_id TEXT, session_id TEXT, trigger TEXT NOT NULL, compaction_seq INTEGER, "
            "status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0, "
            "last_error TEXT, created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL)"
        )
        raw.execute(
            "INSERT INTO memory_extract_jobs (dedupe_key, book_id, session_id, trigger, "
            "compaction_seq, status, attempts, last_error, created_at_ms, updated_at_ms) "
            "VALUES ('old-job', 'book-A', 's1', 'compaction', 5, 'applied', 1, NULL, 10, 20)"
        )
        raw.commit()
    finally:
        raw.close()

    with db_connection(settings) as conn:
        ensure_schema(conn)
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(memory_extract_jobs)").fetchall()
        }
        assert {
            "applied_operations",
            "profile_updates_applied",
            "memory_points_applied",
            "prompt_updated",
            "prompt_decision_reason",
        } <= cols
        row = conn.execute(
            "SELECT * FROM memory_extract_jobs WHERE dedupe_key = 'old-job'"
        ).fetchone()
        assert row["status"] == "applied" and row["book_id"] == "book-A"
        assert row["applied_operations"] == 0
        assert row["memory_points_applied"] == 0
        assert row["prompt_updated"] == 0
        assert row["prompt_decision_reason"] == ""
        version = conn.execute(
            "SELECT value FROM memory_meta WHERE key = 'schema_version'"
        ).fetchone()["value"]
        assert version == "8"
        assert conn.execute(
            "SELECT COUNT(*) AS c FROM sqlite_master WHERE type='table' AND name='memory_points'"
        ).fetchone()["c"] == 1


# ---------------------------------------------------------------------------
# B. 记忆点仓储：独立存储、证据、修订、版本、专科清理
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["memory", "sqlite"])
def test_memory_points_create_update_retire_with_evidence_and_revisions(
    tmp_path: Path, kind: str
) -> None:
    from bookfriend.novel_app.memory.repo import MemoryRepoConflictError

    repo = _new_repo(tmp_path, kind)
    _commit_turn(repo, turn=1)
    batch = repo.fetch_unprocessed_batch(
        book_id="book-A", max_messages=10, max_dialogue_chars=4000, context_per_message_chars=500
    )
    user_msg = next(m for m in batch if m.kind == "user")
    repo.apply_extraction_result(
        operations=[],
        point_operations=[
            _point_op(
                action="create",
                scope="book",
                book_id="book-A",
                content="对周伯通在大理旧事中的做法颇有微词，认为他难辞其咎。",
                importance=4,
                reason="读者明确表态",
                evidence_message_ids=(user_msg.id,),
            )
        ],
        expected_versions={},
        expected_point_versions={},
        message_ids_to_mark=[user_msg.id],
        prompt_version="test",
        now_ms=3000,
    )
    points = repo.list_active_points(scope="book", book_id="book-A")
    assert len(points) == 1
    point = points[0]
    assert point.content.startswith("对周伯通在大理旧事")
    assert point.importance == 4 and point.version == 1 and point.status == "active"
    assert point.scope == "book" and point.book_id == "book-A"
    evidence = repo.list_point_evidence(point_id=point.id)
    assert len(evidence) == 1
    assert evidence[0].message_id == user_msg.id
    assert evidence[0].quote.startswith("读者说：我对周伯通")
    revisions = repo.list_recent_point_revisions(point_id=point.id, limit=10)
    assert [(r.version, r.action, r.actor) for r in revisions] == [(1, "create", "b_auto")]

    _commit_turn(repo, turn=2, text="我补充：他被困桃花岛十五年也很值得琢磨。")
    batch2 = repo.fetch_unprocessed_batch(
        book_id="book-A", max_messages=10, max_dialogue_chars=4000, context_per_message_chars=500
    )
    msg2 = next(m for m in batch2 if m.kind == "user")
    repo.apply_extraction_result(
        operations=[],
        point_operations=[
            _point_op(
                action="update",
                scope="book",
                book_id="book-A",
                target_point_id=point.id,
                content="对周伯通大理旧事颇有微词，同时把桃花岛十五年视为值得继续琢磨的问题。",
                importance=5,
                reason="读者补充关注点",
                evidence_message_ids=(msg2.id,),
            )
        ],
        expected_versions={},
        expected_point_versions={point.id: 1},
        message_ids_to_mark=[msg2.id],
        prompt_version="test",
        now_ms=4000,
    )
    updated = repo.list_active_points(scope="book", book_id="book-A")[0]
    assert updated.version == 2 and updated.importance == 5
    assert "桃花岛" in updated.content
    assert len(repo.list_point_evidence(point_id=point.id, version=1)) == 1
    assert len(repo.list_point_evidence(point_id=point.id, version=2)) == 1
    revisions = repo.list_recent_point_revisions(point_id=point.id, limit=10)
    assert [(r.version, r.action, r.actor) for r in revisions] == [
        (2, "update", "b_auto"),
        (1, "create", "b_auto"),
    ]

    # stale version rejected
    with pytest.raises(MemoryRepoConflictError):
        repo.apply_extraction_result(
            operations=[],
            point_operations=[
                _point_op(
                    action="update",
                    scope="book",
                    book_id="book-A",
                    target_point_id=point.id,
                    content="过期版本不应写入。",
                    evidence_message_ids=(msg2.id,),
                )
            ],
            expected_versions={},
            expected_point_versions={point.id: 1},
            message_ids_to_mark=[],
            prompt_version="test",
            now_ms=5000,
        )

    repo.apply_extraction_result(
        operations=[],
        point_operations=[
            _point_op(
                action="retire",
                scope="book",
                book_id="book-A",
                target_point_id=point.id,
                reason="读者改口，不再坚持该判断",
                evidence_message_ids=(),
            )
        ],
        expected_versions={},
        expected_point_versions={point.id: 2},
        message_ids_to_mark=[],
        prompt_version="test",
        now_ms=6000,
    )
    assert repo.list_active_points(scope="book", book_id="book-A") == []
    revisions = repo.list_recent_point_revisions(point_id=point.id, limit=10)
    assert [(r.version, r.action, r.actor) for r in revisions] == [
        (3, "retire", "b_auto"),
        (2, "update", "b_auto"),
        (1, "create", "b_auto"),
    ]


def test_memory_points_apply_is_atomic_and_isolated_by_book(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.repo import MemoryRepoConflictError

    repo = _new_repo(tmp_path, "sqlite")
    _commit_turn(repo, book_id="book-A", turn=1)
    _commit_turn(repo, session_id="s2", book_id="book-B", turn=1, text="B 书读者原话")
    batch = repo.fetch_unprocessed_batch(
        book_id="book-A", max_messages=10, max_dialogue_chars=4000, context_per_message_chars=500
    )
    msg = next(m for m in batch if m.kind == "user")
    with pytest.raises(MemoryRepoConflictError):
        repo.apply_extraction_result(
            operations=[],
            point_operations=[
                _point_op(
                    action="create",
                    scope="book",
                    book_id="book-A",
                    content="合法的新点",
                    evidence_message_ids=(msg.id,),
                ),
                _point_op(
                    action="update",
                    scope="book",
                    book_id="book-A",
                    target_point_id="missing-point",
                    content="不存在的目标",
                    evidence_message_ids=(msg.id,),
                ),
            ],
            expected_versions={},
            expected_point_versions={},
            message_ids_to_mark=[msg.id],
            prompt_version="test",
            now_ms=3000,
        )
    assert repo.list_active_points(scope="book", book_id="book-A") == []
    # message not marked processed on rollback
    remaining = repo.fetch_unprocessed_batch(
        book_id="book-A", max_messages=10, max_dialogue_chars=4000, context_per_message_chars=500
    )
    assert any(item.id == msg.id for item in remaining)

    repo.apply_extraction_result(
        operations=[],
        point_operations=[
            _point_op(
                action="create",
                scope="book",
                book_id="book-A",
                content="A 书专属记忆点",
                evidence_message_ids=(msg.id,),
            ),
            _point_op(
                action="create",
                scope="user",
                book_id=None,
                content="跨书通用记忆点",
                evidence_message_ids=(msg.id,),
            ),
        ],
        expected_versions={},
        expected_point_versions={},
        message_ids_to_mark=[msg.id],
        prompt_version="test",
        now_ms=3100,
    )
    assert [p.content for p in repo.list_active_points(scope="book", book_id="book-A")] == ["A 书专属记忆点"]
    assert [p.content for p in repo.list_active_points(scope="book", book_id="book-B")] == []
    assert [p.content for p in repo.list_active_points(scope="user", book_id=None)] == ["跨书通用记忆点"]


# ---------------------------------------------------------------------------
# C. 校验器：memory_points 规则
# ---------------------------------------------------------------------------


def test_validate_memory_points_rejects_bad_output(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.repo import MemoryPoint, MemoryValidationError
    from bookfriend.novel_app.memory.validation import validate_extraction_output

    existing = MemoryPoint(
        id="pt-existing",
        scope="book",
        book_id="book-A",
        content="已有记忆点",
        importance=3,
        status="active",
        version=1,
        created_at_ms=1,
        updated_at_ms=1,
    )

    def run(doc: str):
        return validate_extraction_output(
            doc,
            current_book_id="book-A",
            allowed_update_targets={},
            allowed_point_targets={"pt-existing": existing},
            summary_max_chars=120,
            body_max_chars=6000,
            title_max_chars=40,
            batch_message_ids={101},
            allowed_profile_items={},
            current_book_prompt=None,
        )

    bad_cases = [
        # create 缺证据
        {"action": "create", "target_point_id": None, "scope": "book", "book_id": "book-A", "content": "x", "reason": "r", "evidence_message_ids": []},
        # 证据不在本批
        {"action": "create", "target_point_id": None, "scope": "book", "book_id": "book-A", "content": "x", "reason": "r", "evidence_message_ids": [999]},
        # update 目标不在允许列表
        {"action": "update", "target_point_id": "pt-missing", "scope": "book", "book_id": "book-A", "content": "x", "reason": "r", "evidence_message_ids": [101]},
        # scope/book 与目标不一致
        {"action": "update", "target_point_id": "pt-existing", "scope": "user", "book_id": None, "content": "x", "reason": "r", "evidence_message_ids": [101]},
        # content 为空
        {"action": "create", "target_point_id": None, "scope": "book", "book_id": "book-A", "content": "   ", "reason": "r", "evidence_message_ids": [101]},
        # importance 越界
        {"action": "create", "target_point_id": None, "scope": "book", "book_id": "book-A", "content": "x", "reason": "r", "evidence_message_ids": [101], "importance": 9},
        # retire 无 reason
        {"action": "retire", "target_point_id": "pt-existing", "scope": "book", "book_id": "book-A", "content": "", "reason": "", "evidence_message_ids": []},
    ]
    for case in bad_cases:
        with pytest.raises(MemoryValidationError):
            run(_json_doc(memory_points=[case]))

    ok = run(
        _json_doc(
            memory_points=[
                {
                    "action": "update",
                    "target_point_id": "pt-existing",
                    "scope": "book",
                    "book_id": "book-A",
                    "content": "更新后的记忆点",
                    "importance": 4,
                    "reason": "读者补充",
                    "evidence_message_ids": [101],
                }
            ]
        )
    )
    assert len(ok.memory_points) == 1
    assert ok.memory_points[0].action == "update"
    assert ok.memory_points[0].target_point_id == "pt-existing"


# ---------------------------------------------------------------------------
# D. 反哺去时间门槛 + 任务结果可观测
# ---------------------------------------------------------------------------


def test_prompt_feedback_has_no_time_gate_and_reason_is_recorded(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory import constants
    from bookfriend.novel_app.memory.extractor import MemoryExtractor
    from bookfriend.novel_app.memory.wiki_store import WikiStore

    assert not hasattr(constants, "BOOK_PROMPT_AUTO_MIN_INTERVAL_S")
    repo = _new_repo(tmp_path, "sqlite")
    _commit_turn(repo, turn=1, text="我最看重人物复杂性，别简单洗白或抹黑。")
    batch1 = repo.fetch_unprocessed_batch(
        book_id="book-A", max_messages=10, max_dialogue_chars=2000, context_per_message_chars=500
    )
    msg1 = next(m for m in batch1 if m.kind == "user")
    replies = [
        _json_doc(
            feedback={
                "should_update": True,
                "new_prompt": "本书讨论时请先呈现人物复杂性，不做单向定性。",
                "reason": "读者明确要求评价人物保留复杂性。",
                "evidence_message_ids": [msg1.id],
            }
        )
    ]
    calls: list[tuple[str, str]] = []

    def runner(system_prompt: str, user_prompt: str) -> str:
        calls.append((system_prompt, user_prompt))
        return replies.pop(0)

    clock = {"now": 1_700_000_000_000}
    extractor = MemoryExtractor(
        repo,
        WikiStore(repo),
        settings=_settings(tmp_path),
        llm_runner=runner,
        clock_ms=lambda: clock["now"],
    )
    first = extractor.run_once(manual=True)
    assert first.status == "ok" and first.prompt_updated is True
    assert "复杂性" in first.prompt_decision_reason
    assert repo.get_book_prompt("book-A").version == 1

    # same 6h window: model decides yes again -> must still update (no time gate)
    _commit_turn(repo, turn=2, text="再补一句：评人物别抹黑也别洗白。")
    batch2 = repo.fetch_unprocessed_batch(
        book_id="book-A", max_messages=10, max_dialogue_chars=2000, context_per_message_chars=500
    )
    msg2 = next(m for m in batch2 if m.kind == "user")
    clock["now"] += 60_000
    replies.append(
        _json_doc(
            feedback={
                "should_update": True,
                "new_prompt": "本书讨论时请先呈现人物复杂性、保留多面证据，不做单向定性或洗白抹黑。",
                "reason": "读者再次补充同一讨论要求。",
                "evidence_message_ids": [msg2.id],
            }
        )
    )
    second = extractor.run_once(manual=True)
    assert second.status == "ok" and second.prompt_updated is True
    assert repo.get_book_prompt("book-A").version == 2
    assert "再次补充" in second.prompt_decision_reason

    # model decides no update -> reason still recorded
    _commit_turn(repo, turn=3, text="这段情节在哪一章？")
    clock["now"] += 60_000
    replies.append(
        _json_doc(
            feedback={
                "should_update": False,
                "new_prompt": None,
                "reason": "本段只是核对情节位置，不需要调整书本提示词。",
                "evidence_message_ids": [],
            }
        )
    )
    third = extractor.run_once(manual=True)
    assert third.status == "ok" and third.prompt_updated is False
    assert third.prompt_decision_reason == "本段只是核对情节位置，不需要调整书本提示词。"
    assert repo.get_book_prompt("book-A").version == 2


def test_extract_job_persists_result_fields_and_surfaces_them_in_api(tmp_path: Path) -> None:
    repo = _new_repo(tmp_path, "sqlite")
    job, created = repo.create_extract_job(
        dedupe_key="compaction:s1:9",
        book_id="book-A",
        session_id="s1",
        trigger="compaction",
        compaction_seq=9,
        now_ms=1000,
    )
    assert created is True
    updated = repo.update_extract_job(
        job.id,
        status="applied",
        attempts=1,
        applied_operations=2,
        profile_updates_applied=1,
        memory_points_applied=3,
        prompt_updated=True,
        prompt_decision_reason="读者补充了长期讨论约定。",
        now_ms=2000,
    )
    assert updated.applied_operations == 2
    assert updated.profile_updates_applied == 1
    assert updated.memory_points_applied == 3
    assert updated.prompt_updated is True
    assert updated.prompt_decision_reason == "读者补充了长期讨论约定。"
    payload = _facade(repo, tmp_path).extract_jobs_payload()["jobs"][0]
    assert payload["appliedOperations"] == 2
    assert payload["profileUpdatesApplied"] == 1
    assert payload["memoryPointsApplied"] == 3
    assert payload["promptUpdated"] is True
    assert payload["promptDecisionReason"] == "读者补充了长期讨论约定。"


# ---------------------------------------------------------------------------
# E. 让书友 Agent 读到记忆点：上下文 + 翻阅工具
# ---------------------------------------------------------------------------


def _seed_points(repo):
    _commit_turn(repo, book_id="book-A", session_id="sA", turn=1, text="A 书读者：周伯通大理旧事做得不对。")
    _commit_turn(repo, book_id="book-B", session_id="sB", turn=1, text="B 书读者：喜欢郭靖的笨拙。")
    batch_a = repo.fetch_unprocessed_batch(
        book_id="book-A", max_messages=10, max_dialogue_chars=4000, context_per_message_chars=500
    )
    msg_a = next(m for m in batch_a if m.kind == "user")
    repo.apply_extraction_result(
        operations=[],
        point_operations=[
            _point_op(
                action="create",
                scope="book",
                book_id="book-A",
                content="对周伯通大理旧事很有意见",
                importance=5,
                evidence_message_ids=(msg_a.id,),
            ),
            _point_op(
                action="create",
                scope="user",
                book_id=None,
                content="评价人物最看重担当与责任",
                importance=4,
                evidence_message_ids=(msg_a.id,),
            ),
            _point_op(
                action="create",
                scope="book",
                book_id="book-B",
                content="觉得郭靖的笨拙很可爱",
                importance=3,
                evidence_message_ids=(msg_a.id,),
            ),
        ],
        expected_versions={},
        expected_point_versions={},
        message_ids_to_mark=[],
        prompt_version="test",
        now_ms=3000,
    )


def test_memory_points_prompt_context_injects_user_and_current_book_only(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.context import build_memory_points_context
    from bookfriend.novel_app.memory.lifecycle import MemoryRuntimeBox

    repo = _new_repo(tmp_path, "sqlite")
    _seed_points(repo)
    facade = _facade(repo, tmp_path)
    box = MemoryRuntimeBox(settings=_settings(tmp_path), service=facade)
    ctx = build_memory_points_context(box)
    assert ctx.name == "memory-points"
    assert ctx.order == 24

    def assembly(header):
        return SimpleNamespace(session=SimpleNamespace(header=header))

    text = ctx.text(assembly(SimpleNamespace(metadata={"bookId": "book-A"}, origin=None)))
    assert "对周伯通大理旧事很有意见" in text
    assert "评价人物最看重担当与责任" in text
    assert "觉得郭靖的笨拙很可爱" not in text
    assert "重要度 5" in text and "重要度 4" in text
    assert "长期记忆点" in text

    other = ctx.text(assembly(SimpleNamespace(metadata={"bookId": "book-B"}, origin=None)))
    assert "觉得郭靖的笨拙很可爱" in other
    assert "对周伯通大理旧事很有意见" not in other

    assert ctx.text(assembly(SimpleNamespace(metadata={"bookId": "book-A"}, origin="subagent"))) == ""
    admin = SimpleNamespace(metadata={"bookId": "book-A", "agentKind": "memory_admin"}, origin=None)
    assert ctx.text(assembly(admin)) == ""

    disabled_box = MemoryRuntimeBox(settings=_settings(tmp_path), service=facade)
    disabled_box.settings = SimpleNamespace(enabled=False)
    assert build_memory_points_context(disabled_box).text(
        assembly(SimpleNamespace(metadata={"bookId": "book-A"}, origin=None))
    ) == ""


def test_memory_points_context_budget_marks_omissions_and_read_failure_is_explicit(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.context import build_memory_points_context
    from bookfriend.novel_app.memory.lifecycle import MemoryRuntimeBox

    class _ManyPointsService:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail

        def render_memory_points(self, current_book_id: str | None) -> str:
            if self.fail:
                raise RuntimeError("boom")
            lines = ["以下为关于这位读者的长期记忆点（从读者原话中整理，不是原著事实依据）："]
            for index in range(1, 26):
                lines.append(f"- [重要度 3] 记忆点内容 {index}")
            return "\n".join(lines)

    assembly = SimpleNamespace(
        session=SimpleNamespace(header=SimpleNamespace(metadata={"bookId": "book-A"}, origin=None))
    )
    box = MemoryRuntimeBox(settings=_settings(tmp_path), service=_ManyPointsService())
    text = build_memory_points_context(box).text(assembly)
    assert "记忆点内容" in text

    failing = MemoryRuntimeBox(settings=_settings(tmp_path), service=_ManyPointsService(fail=True))
    failed_text = build_memory_points_context(failing).text(assembly)
    assert "读取失败" in failed_text
    assert "记忆点内容" not in failed_text


def test_facade_render_memory_points_respects_budget(tmp_path: Path) -> None:
    repo = _new_repo(tmp_path, "sqlite")
    _commit_turn(repo, book_id="book-A", turn=1)
    batch = repo.fetch_unprocessed_batch(
        book_id="book-A", max_messages=10, max_dialogue_chars=4000, context_per_message_chars=500
    )
    msg = next(m for m in batch if m.kind == "user")
    ops = [
        _point_op(
            action="create",
            scope="user",
            book_id=None,
            content=f"记忆点 {index}：" + "很长的记忆内容" * 20,
            importance=3,
            evidence_message_ids=(msg.id,),
        )
        for index in range(1, 26)
    ]
    repo.apply_extraction_result(
        operations=[],
        point_operations=ops,
        expected_versions={},
        expected_point_versions={},
        message_ids_to_mark=[],
        prompt_version="test",
        now_ms=3000,
    )
    text = _facade(repo, tmp_path).render_memory_points("book-A")
    assert text.count("\n- [") <= 20
    assert "未展示" in text


def test_search_memory_points_tool_browses_with_evidence_and_scope(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.lifecycle import MemoryRuntimeBox
    from bookfriend.novel_app.memory.tools import build_memory_tools

    repo = _new_repo(tmp_path, "sqlite")
    _seed_points(repo)
    facade = _facade(repo, tmp_path)
    box = MemoryRuntimeBox(settings=_settings(tmp_path), service=facade)
    tools = build_memory_tools(box)
    assert isinstance(tools, tuple) and len(tools) == 5
    names = [tool.name for tool in tools]
    assert "search_memory_points" in names
    tool = next(item for item in tools if item.name == "search_memory_points")

    context = SimpleNamespace(
        agent=SimpleNamespace(
            session=SimpleNamespace(header=SimpleNamespace(metadata={"bookId": "book-A"}, origin=None))
        )
    )
    result = tool.execute({"scope": "context", "status": "active", "limit": 10}, context)
    assert result["count"] == 2 and result["totalCount"] == 2
    contents = [hit["content"] for hit in result["points"]]
    assert "对周伯通大理旧事很有意见" in contents
    assert "评价人物最看重担当与责任" in contents
    assert "觉得郭靖的笨拙很可爱" not in contents
    hit = next(h for h in result["points"] if "周伯通" in h["content"])
    assert hit["importance"] == 5
    assert hit["evidence"] and hit["evidence"][0]["quote"].startswith("A 书读者：")
    # structured browsing has no keyword query param
    from bookfriend.harness.tools import ToolRuntimeError

    with pytest.raises(ToolRuntimeError) as exc:
        tool.execute({"query": "周伯通"}, context)
    assert exc.value.code == "INVALID_ARGS"


def test_review_dormants_points_and_browse_revives(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.facade import MemoryServiceFacade
    from bookfriend.novel_app.memory.review import MemoryReviewEngine

    day_ms = 86_400_000
    base = 1_700_000_000_000
    repo = _new_repo(tmp_path, "sqlite")
    _commit_turn(repo, book_id="book-A", turn=1)
    batch = repo.fetch_unprocessed_batch(
        book_id="book-A", max_messages=10, max_dialogue_chars=4000, context_per_message_chars=500
    )
    msg = next(m for m in batch if m.kind == "user")
    repo.apply_extraction_result(
        operations=[],
        point_operations=[
            _point_op(
                action="create",
                scope="book",
                book_id="book-A",
                content="很久以前的低重要度记忆点",
                importance=1,
                evidence_message_ids=(msg.id,),
            )
        ],
        expected_versions={},
        expected_point_versions={},
        message_ids_to_mark=[],
        prompt_version="test",
        now_ms=base,
    )
    point = repo.list_active_points(scope="book", book_id="book-A")[0]
    engine = MemoryReviewEngine(repo, clock_ms=lambda: base + 150 * day_ms)
    report = engine.run_once()
    assert point.id in report.dormant_point_ids
    assert repo.list_active_points(scope="book", book_id="book-A") == []
    # browsing dormant revives it
    facade = MemoryServiceFacade(
        settings=_settings(tmp_path),
        repo=repo,
        wiki_store=SimpleNamespace(),
        extractor=SimpleNamespace(),
        worker=SimpleNamespace(),
        search_engine=SimpleNamespace(),
        projector=SimpleNamespace(),
        list_session_ids=lambda: [],
        clock_ms=lambda: base + 150 * day_ms,
    )
    outcome = facade.search_memory_points(
        current_book_id="book-A", scope="context", status="dormant", limit=10
    )
    assert outcome.total == 1
    revived = repo.list_active_points(scope="book", book_id="book-A")
    assert len(revived) == 1 and revived[0].status == "active"
    assert revived[0].version >= 2


def test_extractor_reads_point_catalog_creates_then_updates_points(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.extractor import MemoryExtractor
    from bookfriend.novel_app.memory.wiki_store import WikiStore

    repo = _new_repo(tmp_path, "sqlite")
    _commit_turn(repo, turn=1, text="我其实对周伯通在大理旧事里的做法颇有微词。")
    batch1 = repo.fetch_unprocessed_batch(
        book_id="book-A", max_messages=10, max_dialogue_chars=2000, context_per_message_chars=500
    )
    msg1 = next(m for m in batch1 if m.kind == "user")
    replies = [
        _json_doc(
            memory_points=[
                {
                    "action": "create",
                    "target_point_id": None,
                    "scope": "book",
                    "book_id": "book-A",
                    "content": "对周伯通大理旧事中的做法颇有微词",
                    "importance": 4,
                    "reason": "读者明确表态",
                    "evidence_message_ids": [msg1.id],
                }
            ]
        )
    ]
    prompts: list[str] = []

    def runner(system_prompt: str, user_prompt: str) -> str:
        prompts.append(user_prompt)
        return replies.pop(0)

    extractor = MemoryExtractor(
        repo,
        WikiStore(repo),
        settings=_settings(tmp_path),
        llm_runner=runner,
        clock_ms=lambda: 1_700_000_000_000,
    )
    first = extractor.run_once(manual=True)
    assert first.status == "ok" and first.memory_points_applied == 1
    assert "<existing_memory_points>" in prompts[0]
    assert "（当前没有任何已有记忆点）" in prompts[0]
    points = repo.list_active_points(scope="book", book_id="book-A")
    assert len(points) == 1
    point_id = points[0].id

    _commit_turn(repo, turn=2, text="补充一句：他被困桃花岛十五年我也一直放不下。")
    batch2 = repo.fetch_unprocessed_batch(
        book_id="book-A", max_messages=10, max_dialogue_chars=2000, context_per_message_chars=500
    )
    msg2 = next(m for m in batch2 if m.kind == "user")
    replies.append(
        _json_doc(
            memory_points=[
                {
                    "action": "update",
                    "target_point_id": point_id,
                    "scope": "book",
                    "book_id": "book-A",
                    "content": "对周伯通大理旧事颇有微词，也一直放不下他被困桃花岛十五年这件事",
                    "importance": 5,
                    "reason": "读者补充关注点",
                    "evidence_message_ids": [msg2.id],
                }
            ]
        )
    )
    second = extractor.run_once(manual=True)
    assert second.status == "ok" and second.memory_points_applied == 1
    assert f"point_id={point_id}" in prompts[1]
    updated = repo.list_active_points(scope="book", book_id="book-A")[0]
    assert updated.version == 2 and updated.importance == 5
    assert "桃花岛" in updated.content


def test_admin_point_tools_manage_scope_evidence_and_revisions(tmp_path: Path) -> None:
    from bookfriend.harness.tools import ToolRuntimeError
    from bookfriend.novel_app.memory_admin.tools import build_memory_admin_tools
    from bookfriend.novel_app.memory.lifecycle import MemoryRuntimeBox

    repo = _new_repo(tmp_path, "sqlite")
    _seed_points(repo)
    facade = _facade(repo, tmp_path)
    box = MemoryRuntimeBox(settings=_settings(tmp_path), service=facade)
    tools = {tool.name: tool for tool in build_memory_admin_tools(box)}
    context = SimpleNamespace(
        agent=SimpleNamespace(
            session=SimpleNamespace(
                header=SimpleNamespace(
                    metadata={"agentKind": "memory_admin", "bookId": "book-A"},
                    origin=None,
                )
            )
        )
    )

    listed = tools["list_memory_points"].execute({"scope": "context"}, context)
    assert listed["total"] == 2  # book-A + user point
    assert all(
        point["bookId"] in ("book-A", None) for point in listed["points"]
    )
    point = next(p for p in listed["points"] if p["scope"] == "book")
    point_id = point["pointId"]

    detail = tools["read_memory_point"].execute({"point_id": point_id}, context)
    assert detail["content"] == "对周伯通大理旧事很有意见"
    assert detail["evidence"] and detail["evidence"][0]["quote"].startswith("A 书读者：")

    updated = tools["update_memory_point"].execute(
        {
            "point_id": point_id,
            "base_version": 1,
            "content": "对周伯通大理旧事很有意见（修订）",
            "importance": 4,
            "reason": "读者说这条记偏了",
        },
        context,
    )
    assert updated["version"] == 2 and updated["importance"] == 4
    # stale base version rejected
    with pytest.raises(ToolRuntimeError) as exc:
        tools["update_memory_point"].execute(
            {
                "point_id": point_id,
                "base_version": 1,
                "content": "过期版本不应写入",
                "reason": "冲突测试",
            },
            context,
        )
    assert exc.value.code == "MEMORY_CONFLICT"

    reverted = tools["revert_memory_point"].execute(
        {
            "point_id": point_id,
            "base_version": 2,
            "target_version": 1,
            "reason": "回退测试",
        },
        context,
    )
    assert reverted["version"] == 3
    assert reverted["content"] == "对周伯通大理旧事很有意见"
    assert reverted["importance"] == 5

    retired = tools["retire_memory_point"].execute(
        {"point_id": point_id, "base_version": 3, "reason": "想看遗忘效果"},
        context,
    )
    assert retired["status"] == "retired" and retired["version"] == 4
    active = repo.list_active_points(scope="book", book_id="book-A")
    assert all(p.id != point_id for p in active)

    restored = tools["restore_memory_point"].execute(
        {"point_id": point_id, "base_version": 4, "reason": "恢复测试"},
        context,
    )
    assert restored["status"] == "active" and restored["version"] == 5

    # cross-book isolation: book-B point is invisible to book-A admin session
    other = repo.list_active_points(scope="book", book_id="book-B")[0]
    with pytest.raises(ToolRuntimeError) as exc:
        tools["read_memory_point"].execute({"point_id": other.id}, context)
    assert exc.value.code == "MEMORY_POINT_NOT_FOUND"


def test_prompt_feedback_requires_reason_when_present(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.repo import MemoryValidationError
    from bookfriend.novel_app.memory.validation import validate_extraction_output

    doc = _json_doc(
        feedback={
            "should_update": False,
            "new_prompt": None,
            "reason": "   ",
            "evidence_message_ids": [],
        }
    )
    with pytest.raises(MemoryValidationError):
        validate_extraction_output(
            doc,
            current_book_id="book-A",
            allowed_update_targets={},
            summary_max_chars=120,
            body_max_chars=6000,
            title_max_chars=40,
            batch_message_ids=set(),
            allowed_profile_items={},
            allowed_point_targets={},
            current_book_prompt=None,
        )


def test_worker_finish_run_job_persists_report_fields(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.worker import MemoryWorker

    repo = _new_repo(tmp_path, "sqlite")
    job, _created = repo.create_extract_job(
        dedupe_key="manual:test",
        book_id="book-A",
        session_id=None,
        trigger="manual",
        compaction_seq=None,
        now_ms=1000,
    )
    worker = MemoryWorker(None, None, repo, settings=_settings(tmp_path))
    report = SimpleNamespace(
        applied_operations=2,
        profile_updates_applied=1,
        memory_points_applied=3,
        prompt_updated=True,
        prompt_decision_reason="读者补充了新的讨论约定",
        error=None,
    )
    worker._finish_run_job(job.id, report=report, ok=True)
    saved = repo.list_extract_jobs(limit=1)[0]
    assert saved.status == "applied"
    assert saved.applied_operations == 2
    assert saved.profile_updates_applied == 1
    assert saved.memory_points_applied == 3
    assert saved.prompt_updated is True
    assert saved.prompt_decision_reason == "读者补充了新的讨论约定"
