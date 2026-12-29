"""独立验收契约：书架/会话改名、画像与书本提示词反哺、压缩任务、删除清理、按书触发。"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest


def _default_settings(tmp_path: Path | None = None):
    from bookfriend.novel_app.memory.config import MemorySettings

    mapping = {"BOOKFRIEND_MEMORY_ENABLED": "true"}
    if tmp_path is not None:
        mapping["BOOKFRIEND_MEMORY_DB_PATH"] = str(tmp_path / "memory.sqlite3")
    return MemorySettings.from_mapping(mapping)


def _new_repo(tmp_path: Path, kind: str):
    if kind == "memory":
        from support.memory_inmemory import InMemoryMemoryRepo

        return InMemoryMemoryRepo()
    from bookfriend.novel_app.memory.db import db_connection, ensure_schema
    from bookfriend.novel_app.memory.sqlite_repo import SqliteMemoryRepo

    settings = _default_settings(tmp_path)
    with db_connection(settings) as conn:
        ensure_schema(conn)
    return SqliteMemoryRepo(settings)


def _commit_turn(repo, *, session_id="s1", book_id="book-A", turn=1, text="读者说：我喜欢先听结论", reply="书友正式回复"):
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


# ---------------------------------------------------------------------------
# A. 书架改书名/作者
# ---------------------------------------------------------------------------


def _novel_client(tmp_path: Path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from bookfriend.novel.service import NovelLibrary
    from bookfriend.novel_app.http import create_novel_router

    library = NovelLibrary(tmp_path)
    app = FastAPI()
    app.include_router(create_novel_router(library))
    return library, TestClient(app)


def test_book_metadata_patch_updates_title_and_author_keeping_id_and_chapters(tmp_path: Path) -> None:
    library, client = _novel_client(tmp_path)
    imported = library.import_upload(
        "第一回 初遇\n正文一行\n正文二行\n第二回 重逢\n正文三行\n".encode("utf-8"),
        "shediao.txt",
        title="射雕英雄传",
        author="金庸",
    )
    book_id = imported["book"]["id"]

    title_only = client.patch(f"/api/novel/books/{book_id}", json={"title": "射雕英雄传（修订本）"})
    assert title_only.status_code == 200
    body = title_only.json()["book"]
    assert body["id"] == book_id
    assert body["title"] == "射雕英雄传（修订本）"
    assert body["author"] == "金庸"

    both = client.patch(
        f"/api/novel/books/{book_id}", json={"title": "  射雕  英雄传  ", "author": "查良镛"}
    )
    assert both.status_code == 200
    updated = both.json()["book"]
    assert updated["title"] == "射雕 英雄传"
    assert updated["author"] == "查良镛"
    chapters = client.get(f"/api/novel/books/{book_id}/chapters")
    assert chapters.status_code == 200
    assert chapters.json()["book"]["title"] == "射雕 英雄传"
    assert chapters.json()["book"]["id"] == book_id
    meta = library.book_meta(book_id)
    assert meta["title"] == "射雕 英雄传" and meta["author"] == "查良镛"
    assert meta["chapterCount"] == 2
    client.close()


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"title": ""},
        {"title": "甲" * 201},
        {"author": "乙" * 121},
        {"unknown": "x"},
        {"title": 123},
    ],
)
def test_book_metadata_patch_rejects_invalid_input(tmp_path: Path, payload: dict) -> None:
    library, client = _novel_client(tmp_path)
    book_id = library.import_upload(
        "第一回 初遇\n正文一行\n第二回 重逢\n正文二行\n".encode("utf-8"), "a.txt", title="原标题", author="原作者"
    )["book"]["id"]
    response = client.patch(f"/api/novel/books/{book_id}", json=payload)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_ARGUMENTS"
    meta = library.book_meta(book_id)
    assert meta["title"] == "原标题" and meta["author"] == "原作者"
    client.close()


def test_book_metadata_patch_missing_book_returns_404(tmp_path: Path) -> None:
    _library, client = _novel_client(tmp_path)
    response = client.patch("/api/novel/books/missing-book", json={"title": "新书名"})
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "BOOK_NOT_FOUND"
    client.close()


def test_book_removed_listener_is_invoked_once_with_book_id(tmp_path: Path) -> None:
    from bookfriend.novel.service import NovelLibrary

    library = NovelLibrary(tmp_path)
    book_id = library.import_upload(
        "第一回 初遇\n正文一行\n第二回 重逢\n正文二行\n".encode("utf-8"), "a.txt", title="将被删除"
    )["book"]["id"]
    seen: list[str] = []
    disposer = library.add_book_removed_listener(seen.append)
    library.remove_book(book_id)
    assert seen == [book_id]
    disposer()


# ---------------------------------------------------------------------------
# B. 会话改名（持久化、校验、HTTP）
# ---------------------------------------------------------------------------


def test_session_rename_persists_across_reload_and_http_validation(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from bookfriend.local.server import create_app
    from support.local import make_runtime

    data_dir = tmp_path / "data"
    runtime, _adapter = make_runtime(data_dir)
    session_id = runtime.create_session("", metadata={"bookId": "book-A"})["id"]
    renamed = runtime.rename_session(session_id, "  周伯通  讨论  ")
    assert renamed["title"] == "周伯通 讨论"
    assert runtime.get_session(session_id)["title"] == "周伯通 讨论"
    listed = {item["id"]: item["title"] for item in runtime.list_sessions()}
    assert listed[session_id] == "周伯通 讨论"

    from bookfriend.local.errors import LocalValidationError

    for bad in ("   ", "字" * 81):
        with pytest.raises(LocalValidationError) as exc:
            runtime.rename_session(session_id, bad)
        assert exc.value.code == "INVALID_REQUEST"
    assert runtime.get_session(session_id)["title"] == "周伯通 讨论"

    client = TestClient(create_app(runtime), base_url="http://127.0.0.1:8000")
    try:
        ok = client.patch(f"/api/sessions/{session_id}", json={"title": "射雕线"})
        assert ok.status_code == 200 and ok.json()["title"] == "射雕线"
        bad = client.patch(f"/api/sessions/{session_id}", json={"title": "  "})
        assert bad.status_code == 400
        assert bad.json()["error"]["code"]
        missing = client.patch("/api/sessions/nope", json={"title": "x"})
        assert missing.status_code == 404
    finally:
        client.close()
    runtime.close()

    reopened, _ = make_runtime(data_dir)
    try:
        assert reopened.get_session(session_id)["title"] == "射雕线"
        listed = {item["id"]: item["title"] for item in reopened.list_sessions()}
        assert listed[session_id] == "射雕线"
    finally:
        reopened.close()


# ---------------------------------------------------------------------------
# C. 画像更新 / 书本提示词反哺（校验 + 仓储 + 抽取）
# ---------------------------------------------------------------------------


def _full_json(*, operations=None, profile_updates=None, feedback=None) -> str:
    payload: dict[str, Any] = {
        "schema_version": 1,
        "operations": operations or [],
        "profile_updates": profile_updates or [],
    }
    if feedback is not None:
        payload["prompt_feedback"] = feedback
    return json.dumps(payload, ensure_ascii=False)


@pytest.mark.parametrize("kind", ["memory", "sqlite"])
def test_apply_extraction_persists_profile_and_book_prompt_with_revisions(tmp_path: Path, kind: str) -> None:
    from bookfriend.novel_app.memory.repo import (
        MemoryOperationInput,
        ProfileUpdateInput,
        PromptFeedbackInput,
    )

    repo = _new_repo(tmp_path, kind)
    _commit_turn(repo)
    batch = repo.fetch_unprocessed_batch(
        book_id="book-A", max_messages=10, max_dialogue_chars=1000, context_per_message_chars=100
    )
    message_ids = [m.id for m in batch]
    pages = repo.apply_extraction_result(
        operations=[
            MemoryOperationInput(
                action="create", scope="book", book_id="book-A", title="阅读偏好",
                summary="读者偏好先结论", body_markdown="读者喜欢先听结论。",
                reason="test", evidence_message_ids=(message_ids[0],), importance=4,
            )
        ],
        expected_versions={},
        message_ids_to_mark=[],
        prompt_version="t",
        now_ms=5000,
        profile_updates=[
            ProfileUpdateInput(
                action="upsert", category="communication_style",
                content="回答时先给结论，再展开依据", importance=4,
                reason="读者明确偏好", evidence_message_ids=(message_ids[0],),
            )
        ],
        prompt_feedback=PromptFeedbackInput(
            should_update=True, book_id="book-A",
            new_prompt="本书读者喜欢先听结论，再听原文依据。",
            reason="本批显示读者偏好", evidence_message_ids=(message_ids[0],),
            expected_version=0,
        ),
    )
    assert len(pages) == 1
    items = repo.list_profile_items(status="active")
    assert len(items) == 1 and items[0].content.startswith("回答时先给结论") and items[0].version == 1
    prompt = repo.get_book_prompt("book-A")
    assert prompt is not None and prompt.version == 1 and prompt.updated_by == "auto_feedback"
    revisions = repo.list_book_prompt_revisions("book-A")
    assert [rev.version for rev in revisions] == [1]
    assert revisions[0].evidence_message_ids == (message_ids[0],)

    repo.apply_extraction_result(
        operations=[],
        expected_versions={},
        message_ids_to_mark=message_ids,
        prompt_version="t",
        now_ms=6000,
        profile_updates=[
            ProfileUpdateInput(
                action="upsert", target_item_id=items[0].id, category="communication_style",
                content="回答先给结论，尽量短，再展开原文依据", importance=5,
                reason="细化", evidence_message_ids=(message_ids[0],), expected_version=1,
            )
        ],
        prompt_feedback=PromptFeedbackInput(
            should_update=True, book_id="book-A",
            new_prompt="本书读者喜欢先听结论再听依据，回答尽量短。", reason="细化",
            evidence_message_ids=(message_ids[0],), expected_version=1,
        ),
    )
    updated_items = repo.list_profile_items(status="active")
    assert updated_items[0].version == 2 and updated_items[0].importance == 5
    assert repo.get_book_prompt("book-A").version == 2
    assert [rev.version for rev in repo.list_book_prompt_revisions("book-A")] == [2, 1]
    reverted = repo.revert_book_prompt("book-A", 1, now_ms=7000)
    assert reverted.version == 3 and reverted.updated_by == "manual"
    assert reverted.prompt.startswith("本书读者喜欢先听结论")


def test_apply_extraction_conflict_rolls_back_wiki_and_profile(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.repo import (
        MemoryOperationInput,
        MemoryRepoConflictError,
        ProfileUpdateInput,
        PromptFeedbackInput,
    )

    repo = _new_repo(tmp_path, "sqlite")
    _commit_turn(repo)
    msg_ids = [
        m.id
        for m in repo.fetch_unprocessed_batch(
            book_id="book-A", max_messages=10, max_dialogue_chars=1000, context_per_message_chars=100
        )
    ]
    repo.apply_extraction_result(
        operations=[], expected_versions={}, message_ids_to_mark=[], prompt_version="t", now_ms=1000,
        prompt_feedback=PromptFeedbackInput(
            should_update=True, book_id="book-A", new_prompt="v1", reason="r",
            evidence_message_ids=(msg_ids[0],), expected_version=0,
        ),
    )
    with pytest.raises(MemoryRepoConflictError):
        repo.apply_extraction_result(
            operations=[
                MemoryOperationInput(
                    action="create", scope="book", book_id="book-A", title="不应落库",
                    summary="s", body_markdown="b", reason="r", evidence_message_ids=(msg_ids[0],),
                )
            ],
            expected_versions={}, message_ids_to_mark=msg_ids, prompt_version="t", now_ms=2000,
            profile_updates=[
                ProfileUpdateInput(
                    action="upsert", category="reading_taste", content="x", importance=3,
                    evidence_message_ids=(msg_ids[0],),
                )
            ],
            prompt_feedback=PromptFeedbackInput(
                should_update=True, book_id="book-A", new_prompt="v2", reason="r",
                evidence_message_ids=(msg_ids[0],), expected_version=99,
            ),
        )
    pages, total = repo.list_wiki_pages(scope=None, status=None, limit=50, offset=0)
    assert total == 0 and pages == []
    assert repo.list_profile_items(status="active") == []
    assert repo.get_book_prompt("book-A").version == 1
    remaining = repo.fetch_unprocessed_batch(
        book_id="book-A", max_messages=10, max_dialogue_chars=1000, context_per_message_chars=100
    )
    assert len(remaining) == 2


def test_validate_extraction_output_profile_and_prompt_feedback_rules() -> None:
    from bookfriend.novel_app.memory.repo import MemoryValidationError, ProfileItem
    from bookfriend.novel_app.memory.validation import validate_extraction_output

    existing = ProfileItem(
        id=3, category="communication_style", content="旧偏好", importance=3,
        origin="auto", status="active", version=2, access_count=0,
        last_accessed_at_ms=None, created_at_ms=1, updated_at_ms=1,
    )
    base = dict(
        current_book_id="book-A",
        allowed_update_targets={},
        summary_max_chars=120,
        body_max_chars=6000,
        title_max_chars=40,
        batch_message_ids={1, 2},
        allowed_profile_items={3: existing},
    )
    good = _full_json(
        profile_updates=[{
            "action": "upsert", "target_item_id": 3, "category": "communication_style",
            "content": "新偏好", "importance": 4, "reason": "读者说过",
            "evidence_message_ids": [1],
        }],
        feedback={
            "should_update": True, "new_prompt": "本书提示词 v1", "reason": "新认识",
            "evidence_message_ids": [1],
        },
    )
    result = validate_extraction_output(good, **base)
    assert len(result.profile_updates) == 1
    update = result.profile_updates[0]
    assert update.target_item_id == 3 and update.expected_version == 2 and update.importance == 4
    assert result.prompt_feedback is not None and result.prompt_feedback.should_update
    assert result.prompt_feedback.expected_version == 0
    assert result.prompt_feedback.book_id == "book-A"

    invalid_payloads = [
        json.dumps({"schema_version": 1, "operations": [], "profile_updates": [{
            "action": "upsert", "target_item_id": 99, "category": "communication_style",
            "content": "x", "evidence_message_ids": [1],
        }]}),
        json.dumps({"schema_version": 1, "operations": [], "profile_updates": [{
            "action": "upsert", "category": "bad_category", "content": "x",
            "evidence_message_ids": [1],
        }]}),
        json.dumps({"schema_version": 1, "operations": [], "profile_updates": [{
            "action": "upsert", "category": "reading_taste", "content": "x",
            "evidence_message_ids": [999],
        }]}),
        json.dumps({
            "schema_version": 1, "operations": [], "profile_updates": [],
            "prompt_feedback": {
                "should_update": True, "new_prompt": "x", "reason": "r",
                "evidence_message_ids": [],
            },
        }),
        json.dumps({
            "schema_version": 1, "operations": [], "profile_updates": [],
            "prompt_feedback": {
                "should_update": False, "new_prompt": "x", "reason": "",
                "evidence_message_ids": [],
            },
        }),
    ]
    for raw in invalid_payloads:
        with pytest.raises(MemoryValidationError):
            validate_extraction_output(raw, **base)


def test_extractor_applies_profile_and_prompt_feedback_without_time_gate(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.extractor import MemoryExtractor
    from bookfriend.novel_app.memory.wiki_store import WikiStore

    repo = _new_repo(tmp_path, "sqlite")
    _commit_turn(repo, turn=1, text="我最喜欢你先给结论再讲理由", reply="好的")
    batch = repo.fetch_unprocessed_batch(
        book_id="book-A", max_messages=10, max_dialogue_chars=1000, context_per_message_chars=100
    )
    first_id = batch[0].id
    replies = [
        _full_json(
            profile_updates=[{
                "action": "upsert", "target_item_id": None, "category": "communication_style",
                "content": "希望先给结论再讲理由", "importance": 4, "reason": "读者原话",
                "evidence_message_ids": [first_id],
            }],
            feedback={
                "should_update": True, "new_prompt": "本书讨论偏好：先结论后依据。",
                "reason": "读者明确偏好", "evidence_message_ids": [first_id],
            },
        )
    ]
    calls: list[tuple[str, str]] = []

    def runner(system_prompt: str, user_prompt: str) -> str:
        calls.append((system_prompt, user_prompt))
        return replies.pop(0)

    clock = {"now": 1_700_000_000_000}
    extractor = MemoryExtractor(
        repo, WikiStore(repo), settings=_default_settings(tmp_path), llm_runner=runner,
        clock_ms=lambda: clock["now"],
    )
    report = extractor.run_once(manual=True)
    assert report.status == "ok"
    assert report.profile_updates_applied == 1
    assert report.prompt_updated is True
    assert report.prompt_decision_reason == "读者明确偏好"
    assert repo.get_book_prompt("book-A").version == 1
    assert len(calls) == 1
    assert "profile_updates" in calls[0][0] and "prompt_feedback" in calls[0][0]
    assert "memory_points" in calls[0][0] and "existing_memory_points" in calls[0][0]

    _commit_turn(repo, turn=2, text="以后也先给我结论", reply="明白")
    second_batch = repo.fetch_unprocessed_batch(
        book_id="book-A", max_messages=10, max_dialogue_chars=1000, context_per_message_chars=100
    )
    second_id = second_batch[0].id
    replies.append(
        _full_json(
            profile_updates=[],
            feedback={
                "should_update": True, "new_prompt": "本书讨论偏好：先结论后依据，并保持简短。",
                "reason": "读者补充要求保持简短", "evidence_message_ids": [second_id],
            },
        )
    )
    clock["now"] += 60_000
    updated = extractor.run_once(manual=True)
    assert updated.status == "ok"
    assert updated.prompt_updated is True
    assert updated.prompt_decision_reason == "读者补充要求保持简短"
    assert repo.get_book_prompt("book-A").version == 2

    _commit_turn(repo, turn=3, text="这段在哪一章", reply="第32章")
    replies.append(
        _full_json(
            profile_updates=[],
            feedback={
                "should_update": False, "new_prompt": None,
                "reason": "本段只是核对情节位置，无需调整提示词", "evidence_message_ids": [],
            },
        )
    )
    clock["now"] += 60_000
    unchanged = extractor.run_once(manual=True)
    assert unchanged.status == "ok" and unchanged.prompt_updated is False
    assert unchanged.prompt_decision_reason == "本段只是核对情节位置，无需调整提示词"
    assert repo.get_book_prompt("book-A").version == 2


def test_extractor_manual_scope_only_processes_selected_book(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.extractor import MemoryExtractor
    from bookfriend.novel_app.memory.wiki_store import WikiStore

    repo = _new_repo(tmp_path, "sqlite")
    _commit_turn(repo, session_id="sa", book_id="book-A", turn=1)
    _commit_turn(repo, session_id="sb", book_id="book-B", turn=1)
    calls: list[str] = []

    def runner(system_prompt: str, user_prompt: str) -> str:
        calls.append(user_prompt)
        return _full_json()

    extractor = MemoryExtractor(
        repo, WikiStore(repo), settings=_default_settings(tmp_path), llm_runner=runner
    )
    report = extractor.run_once(manual=True, book_id="book-A")
    assert report.status == "ok" and report.book_id == "book-A"
    remaining_a = repo.fetch_unprocessed_batch(
        book_id="book-A", max_messages=10, max_dialogue_chars=1000, context_per_message_chars=100
    )
    remaining_b = repo.fetch_unprocessed_batch(
        book_id="book-B", max_messages=10, max_dialogue_chars=1000, context_per_message_chars=100
    )
    assert remaining_a == [] and len(remaining_b) == 2
    assert len(calls) == 1 and "book-A" in calls[0]


def test_facade_trigger_extract_validates_book_scope(tmp_path: Path) -> None:
    from bookfriend.local.errors import LocalError
    from bookfriend.novel_app.memory.facade import MemoryServiceFacade

    class _Worker:
        def __init__(self):
            self.scopes: list[str | None] = []

        def request_manual_extract(self, book_id=None):
            self.scopes.append(book_id)

        def status_snapshot(self):
            return {"alive": False, "lastWorkerError": None, "cooldown": None, "cooldownError": None}

    class _Projector:
        def reconcile_all(self):
            return 0

        def last_errors(self):
            return []

    repo = _new_repo(tmp_path, "memory")
    worker = _Worker()
    facade = MemoryServiceFacade(
        settings=_default_settings(tmp_path),
        repo=repo,
        wiki_store=SimpleNamespace(),
        extractor=SimpleNamespace(cooldown_store=SimpleNamespace(clear=lambda: None)),
        worker=worker,
        search_engine=SimpleNamespace(),
        projector=_Projector(),
        list_session_ids=lambda: [],
        book_exists=lambda book_id: book_id == "book-A",
    )
    facade.trigger_extract("book-A")
    facade.trigger_extract()
    assert worker.scopes == ["book-A", None]
    with pytest.raises(LocalError) as exc:
        facade.trigger_extract("missing")
    assert exc.value.code == "BOOK_NOT_FOUND"
    assert worker.scopes == ["book-A", None]


# ---------------------------------------------------------------------------
# D. 上下文注入（书本提示词 + 用户画像）
# ---------------------------------------------------------------------------


def test_book_prompt_and_profile_prompt_contexts_scope_and_isolation(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.context import (
        build_book_prompt_context,
        build_user_profile_context,
    )
    from bookfriend.novel_app.memory.lifecycle import MemoryRuntimeBox

    class _Service:
        def book_prompt_for(self, book_id: str) -> str:
            return "本书读者关注周伯通的天真。" if book_id == "book-A" else ""

        def render_user_profile(self) -> str:
            return "以下是读者画像：喜欢先结论。"

    box = MemoryRuntimeBox(settings=_default_settings(None), service=_Service())

    def assembly(header):
        return SimpleNamespace(session=SimpleNamespace(header=header))

    book_header = SimpleNamespace(metadata={"bookId": "book-A"}, origin=None)
    other_header = SimpleNamespace(metadata={"bookId": "book-B"}, origin=None)
    no_book_header = SimpleNamespace(metadata={}, origin=None)
    subagent_header = SimpleNamespace(metadata={"bookId": "book-A"}, origin="subagent")

    book_ctx = build_book_prompt_context(box)
    profile_ctx = build_user_profile_context(box)
    assert "周伯通" in book_ctx.text(assembly(book_header))
    assert "周伯通" not in book_ctx.text(assembly(other_header))
    assert book_ctx.text(assembly(no_book_header)) == ""
    assert book_ctx.text(assembly(subagent_header)) == ""
    assert profile_ctx.text(assembly(subagent_header)) == ""
    assert "先结论" in profile_ctx.text(assembly(book_header))
    assert "先结论" in profile_ctx.text(assembly(no_book_header))


def test_render_user_profile_budget_explicit_truncation(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.facade import MemoryServiceFacade
    from bookfriend.novel_app.memory.repo import ProfileItem

    class _Repo:
        def __init__(self, items):
            self.items = items

        def list_profile_items(self, *, status="active"):
            return list(self.items) if status == "active" else []

        def get_book_prompt(self, book_id):
            return None

        def list_book_prompt_revisions(self, book_id):
            return []

    items = [
        ProfileItem(
            id=index, category="communication_style", content="偏好" + str(index),
            importance=5 - index % 5, origin="auto", status="active", version=1,
            access_count=0, last_accessed_at_ms=None, created_at_ms=1, updated_at_ms=1,
        )
        for index in range(1, 31)
    ]
    facade = MemoryServiceFacade(
        settings=_default_settings(tmp_path),
        repo=_Repo(items),
        wiki_store=SimpleNamespace(),
        extractor=SimpleNamespace(),
        worker=SimpleNamespace(),
        search_engine=SimpleNamespace(),
        projector=SimpleNamespace(),
        list_session_ids=lambda: [],
    )
    text = facade.render_user_profile()
    assert "偏好1" in text
    assert text.count("\n- [") <= 20
    assert "未展示" in text
    assert facade.profile_items_payload()["count"] == 30


# ---------------------------------------------------------------------------
# E. 删除清理（会话墓碑 + 删书事务清理）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["memory", "sqlite"])
def test_delete_session_tombstone_keeps_evidence_rows_and_hides_from_browse(tmp_path: Path, kind: str) -> None:
    from bookfriend.novel_app.memory.repo import MemoryOperationInput

    repo = _new_repo(tmp_path, kind)
    _commit_turn(repo, session_id="s-keep", book_id="book-A", turn=1, text="留下的会话")
    _commit_turn(repo, session_id="s-del", book_id="book-A", turn=1, text="要删除的会话")
    _commit_turn(repo, session_id="s-del", book_id="book-A", turn=2, text="要删除的第二轮")
    del_rows, _total = repo.browse_conversations(
        book_id_filter="book-A", restrict_to_book=True, session_id="s-del",
        role="user", kind=None, after_ms=None, before_ms=None, offset=0, limit=10,
    )
    evidence_id = del_rows[0].id
    repo.apply_extraction_result(
        operations=[
            MemoryOperationInput(
                action="create", scope="book", book_id="book-A", title="删除会话的证据页",
                summary="s", body_markdown="b", reason="r", evidence_message_ids=(evidence_id,),
            )
        ],
        expected_versions={},
        message_ids_to_mark=[],
        prompt_version="t",
        now_ms=3000,
    )
    result = repo.cleanup_deleted_session("s-del", now_ms=4000)
    assert result["removedMessages"] == 3
    assert result["keptEvidenceMessages"] == 1
    browse, total = repo.browse_conversations(
        book_id_filter="book-A", restrict_to_book=True, session_id=None,
        role=None, kind=None, after_ms=None, before_ms=None, offset=0, limit=20,
    )
    assert total == 2
    assert all(msg.session_id != "s-del" for msg in browse)
    pages, _total_pages = repo.list_wiki_pages(scope=None, status=None, limit=10, offset=0)
    evidence = repo.list_page_evidence(page_id=pages[0].id)
    assert any(ev.message_id == evidence_id for ev in evidence)


def test_delete_book_cleans_book_scoped_data_and_keeps_user_memory(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.repo import (
        MemoryOperationInput,
        ProfileUpdateInput,
        PromptFeedbackInput,
    )

    repo = _new_repo(tmp_path, "sqlite")
    _commit_turn(repo, session_id="sa", book_id="book-A", turn=1, text="A书对话")
    _commit_turn(repo, session_id="sb", book_id="book-B", turn=1, text="B书对话")
    batch_a, _ = repo.browse_conversations(
        book_id_filter="book-A", restrict_to_book=True, session_id=None, role=None,
        kind=None, after_ms=None, before_ms=None, offset=0, limit=10,
    )
    msg_a = batch_a[0].id
    repo.apply_extraction_result(
        operations=[
            MemoryOperationInput(
                action="create", scope="book", book_id="book-A", title="A书页",
                summary="a", body_markdown="a", reason="r", evidence_message_ids=(msg_a,),
            ),
            MemoryOperationInput(
                action="create", scope="user", book_id=None, title="跨书用户页",
                summary="u", body_markdown="u", reason="r", evidence_message_ids=(msg_a,),
            ),
        ],
        expected_versions={},
        message_ids_to_mark=[],
        prompt_version="t",
        now_ms=1000,
        profile_updates=[
            ProfileUpdateInput(
                action="upsert", category="communication_style", content="跨书偏好",
                importance=4, reason="r", evidence_message_ids=(msg_a,),
            )
        ],
        prompt_feedback=PromptFeedbackInput(
            should_update=True, book_id="book-A", new_prompt="A书提示词",
            reason="r", evidence_message_ids=(msg_a,), expected_version=0,
        ),
    )
    repo.create_extract_job(
        dedupe_key="job-a", book_id="book-A", session_id=None, trigger="manual",
        compaction_seq=None, now_ms=1000,
    )
    result = repo.cleanup_deleted_book("book-A", now_ms=2000)
    assert result["removedMessages"] >= 2
    assert repo.get_book_prompt("book-A") is None
    assert repo.list_book_prompt_revisions("book-A") == []
    pages, _total = repo.list_wiki_pages(scope=None, status=None, limit=50, offset=0)
    assert [page.scope for page in pages] == ["user"]
    remaining_profile = repo.list_profile_items(status="active")
    assert len(remaining_profile) == 1 and remaining_profile[0].content == "跨书偏好"
    book_a_messages, count_a = repo.browse_conversations(
        book_id_filter="book-A", restrict_to_book=True, session_id=None, role=None,
        kind=None, after_ms=None, before_ms=None, offset=0, limit=10,
    )
    assert book_a_messages == [] and count_a == 0
    book_b_messages, count_b = repo.browse_conversations(
        book_id_filter="book-B", restrict_to_book=True, session_id=None, role=None,
        kind=None, after_ms=None, before_ms=None, offset=0, limit=10,
    )
    assert count_b == 2 and len(book_b_messages) == 2
    assert repo.list_extract_jobs(limit=10) == []


# ---------------------------------------------------------------------------
# F. 压缩事件触发任务（去重 + 可观测 + 四产物落库）
# ---------------------------------------------------------------------------


class _EventRuntime:
    def __init__(self, llm: Any, route_plan: Any, persistence: Any) -> None:
        self.llm = llm
        self.route_plan = route_plan
        self.persistence = persistence
        self.event_listeners: list[Any] = []
        self.deleted_listeners: list[Any] = []

    def add_session_event_listener(self, listener: Any):
        self.event_listeners.append(listener)
        return lambda: None

    def add_session_deleted_listener(self, listener: Any):
        self.deleted_listeners.append(listener)
        return lambda: None


class _Persistence:
    def __init__(self, paths: dict[str, Path]) -> None:
        self._paths = paths

    def list_ids(self) -> list[str]:
        return list(self._paths.keys())

    def path(self, session_id: str) -> Path:
        return self._paths[session_id]

    def read_header(self, session_id: str) -> dict[str, Any]:
        return {"version": 1, "id": session_id, "metadata": {"bookId": "book-A"}}


def test_compaction_event_creates_deduped_job_and_pipeline_persists_products(tmp_path: Path) -> None:
    from support.loopback import Action, Provider, loopback_runtime

    from bookfriend.local.config import ModelEndpoint
    from bookfriend.novel_app.memory import build_memory_components
    from bookfriend.novel_app.memory.config import MemorySettings
    from bookfriend.novel_app.memory.db import db_connection

    output = json.dumps(
        {
            "schema_version": 1,
            "operations": [
                {
                    "action": "create", "target_page_id": None, "scope": "book",
                    "book_id": "book-A", "title": "对周伯通的整体态度",
                    "summary": "读者觉得周伯通纯得近乎赤子",
                    "body_markdown": "对周伯通的态度：纯得近乎赤子。",
                    "reason": "读者原话", "evidence_message_ids": [1], "importance": 4,
                }
            ],
            "profile_updates": [
                {
                    "action": "upsert", "target_item_id": None,
                    "category": "communication_style",
                    "content": "喜欢先听结论", "importance": 3,
                    "reason": "读者偏好", "evidence_message_ids": [1],
                }
            ],
            "prompt_feedback": {
                "should_update": True,
                "new_prompt": "本书读者关注周伯通的纯真与自由。",
                "reason": "首次形成本书讨论脉络",
                "evidence_message_ids": [1],
            },
        },
        ensure_ascii=False,
    )
    provider = Provider([Action.text(output)])
    endpoint = ModelEndpoint(
        provider="p", model="m", protocol="chat_completions",
        base_url=provider.url, api_key="p-key", context_window=200_000,
        max_output_tokens=65_536, request_timeout_s=5.0,
        stream_idle_timeout_s=5.0, max_retries=0, timeout_max_retries=0,
    )
    runtime = loopback_runtime(tmp_path, endpoint)
    session_path = tmp_path / "sess-compact.jsonl"
    records = [
        {"type": "session/header", "header": {
            "version": 1, "id": "sess-compact", "createdAt": 1_700_000_000_000,
            "metadata": {"bookId": "book-A"},
        }},
        {"seq": 0, "type": "turn/start", "data": {"turn": 1}, "time": 1_700_000_000_000},
        {"seq": 1, "type": "user/message", "data": {
            "role": "user", "content": [{"type": "text", "text": "你怎么看待周伯通。"}],
        }, "time": 1_700_000_000_001},
        {"seq": 2, "type": "assistant/message", "data": {
            "turn": 1, "step": 1,
            "message": {"role": "assistant", "content": [{"type": "text", "text": "周伯通纯得近乎赤子。"}]},
        }, "time": 1_700_000_000_002},
        {"seq": 3, "type": "turn/end", "data": {"turn": 1, "reason": "stop"}, "time": 1_700_000_000_003},
        {"seq": 4, "type": "compaction/summary", "data": {"summary": "摘要"}, "time": 1_700_000_000_004},
    ]
    session_path.write_bytes(
        ("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n").encode("utf-8")
    )
    settings = MemorySettings.from_mapping(
        {
            "BOOKFRIEND_MEMORY_ENABLED": "true",
            "BOOKFRIEND_MEMORY_DB_PATH": str(tmp_path / "memory.sqlite3"),
            "BOOKFRIEND_MEMORY_TURN_THRESHOLD": "50",
        }
    )
    persistence = _Persistence({"sess-compact": session_path})
    fake_runtime = _EventRuntime(runtime.llm, runtime.route_plan, persistence)
    components = build_memory_components(settings, library=None, data_dir=tmp_path)
    try:
        components.lifecycle.attach(fake_runtime)
        assert len(fake_runtime.event_listeners) == 1
        listener = fake_runtime.event_listeners[0]
        event = SimpleNamespace(type="compaction/summary", seq=4)
        listener("sess-compact", (event,))
        listener("sess-compact", (event,))

        def _jobs() -> list[dict[str, Any]]:
            return components.box.service.extract_jobs_payload()["jobs"]

        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            jobs = _jobs()
            if jobs and jobs[0]["status"] in ("applied", "failed"):
                break
            time.sleep(0.02)
        jobs = _jobs()
        assert len(jobs) == 1
        assert jobs[0]["trigger"] == "compaction"
        assert jobs[0]["compactionSeq"] == 4
        assert jobs[0]["status"] == "applied"
        assert jobs[0]["dedupeKey"] == "compaction:sess-compact:4"
        assert len(provider.requests) == 1
        with db_connection(components.box.settings) as conn:
            page = conn.execute("SELECT title FROM memory_wiki_pages").fetchone()
            profile = conn.execute(
                "SELECT content FROM memory_user_profile_items WHERE status = 'active'"
            ).fetchone()
            prompt = conn.execute(
                "SELECT prompt, version, updated_by FROM memory_book_prompts WHERE book_id = 'book-A'"
            ).fetchone()
        assert page["title"] == "对周伯通的整体态度"
        assert profile["content"] == "喜欢先听结论"
        assert prompt["prompt"] == "本书读者关注周伯通的纯真与自由。"
        assert prompt["version"] == 1 and prompt["updated_by"] == "auto_feedback"
    finally:
        components.lifecycle.close()
        runtime.close()
        provider.close()
