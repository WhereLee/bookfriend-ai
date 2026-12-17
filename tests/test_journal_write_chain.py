from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient

from a5_journal_helpers import (
    append_seeded_turn,
    attach_scripted,
    citation,
    create_session,
    make_cli_environment,
    make_data_env,
    seed_turn,
)
from bookfriend import journal_cli, server
from bookfriend.harness.agent.types import PreStepDecision
from bookfriend.harness.llm.compat import LLMResponse
from bookfriend.journal import JournalStore
from bookfriend.journal_projector import (
    JOURNAL_ARCHIVE_DIR,
    JOURNAL_FILE_NAME,
    JOURNAL_STATE_NAME,
)
from bookfriend.knowledge_db import KnowledgeDB
from bookfriend.library import Library
from test_librarian import valid_payload, valid_verification
from v1_04_helpers import error_script, text_script

JOURNAL = JOURNAL_FILE_NAME
STATE = JOURNAL_STATE_NAME


def journal_entries(record: Any) -> list[Any]:
    return JournalStore(record.knowledge_root / JOURNAL).entries()


def read_state(record: Any) -> dict[str, Any]:
    return json.loads(
        (record.knowledge_root / STATE).read_text(encoding="utf-8")
    )


def test_completed_turn_is_projected_after_idle(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        adapter = attach_scripted(harness, [text_script("一阳指。")])
        session_id = harness.create_session(record.id, "标题")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(session_id, "一灯用什么功夫替黄蓉疗伤？")
        runtime._agent.when_idle()
        assert harness.journal_projector.wait_idle(5.0)

        journal_path = record.knowledge_root / JOURNAL
        assert journal_path.is_file()
        entries = journal_entries(record)
        assert [entry.id for entry in entries] == [f"{session_id}:1"]
        entry = entries[0]
        assert entry.question == "一灯用什么功夫替黄蓉疗伤？"
        assert entry.answer_excerpt == "一阳指。"
        assert entry.status == "ok"
        assert entry.corpus_fingerprint == "fp-1"
        assert adapter.calls
        assert harness.journal_entries(session_id)["entries"] == [
            entry.to_dict()
        ]
        assert (
            KnowledgeDB(record.knowledge_root).overview(record.id)["journal"]
            == 1
        )
        state = read_state(record)
        cursor = state["sessions"][session_id]
        assert cursor["last_turn"] == 1
        assert cursor["fingerprint"] == "fp-1"
        assert (
            cursor["byte_offset"]
            == harness.persistence.path(session_id).stat().st_size
        )
    finally:
        harness.close()


def test_cancelled_turn_is_projected_with_cancelled_status(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    release = threading.Event()
    entered = threading.Event()
    try:
        attach_scripted(harness, [text_script("半截回答")])
        session_id = harness.create_session(record.id, "标题")["id"]
        runtime = harness.open_runtime(session_id)

        def blocking_pre_step(*_args: Any, **_kwargs: Any) -> PreStepDecision:
            entered.set()
            assert release.wait(5.0)
            return PreStepDecision("enter")

        runtime._loop.pre_step_hook = blocking_pre_step
        harness.submit(session_id, "请回答")
        assert entered.wait(3.0)
        assert harness.cancel(session_id) is True
        release.set()
        runtime._agent.when_idle()
        assert harness.journal_projector.wait_idle(5.0)

        entries = journal_entries(record)
        assert [entry.id for entry in entries] == [f"{session_id}:1"]
        entry = entries[0]
        assert entry.status == "cancelled"
        assert entry.answer_excerpt == "（已停止）"
        assert entry.question == "请回答"
        assert harness.journal_entries(session_id)["entries"] == [
            entry.to_dict()
        ]
    finally:
        release.set()
        harness.close()


def test_error_turn_is_projected_with_error_status(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        attach_scripted(
            harness,
            [error_script("CONTEXT_WINDOW_EXCEEDED", "too big")],
        )
        session_id = harness.create_session(record.id, "标题")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(session_id, "会失败的问题")
        runtime._agent.when_idle()
        assert harness.journal_projector.wait_idle(5.0)

        entries = journal_entries(record)
        assert [entry.id for entry in entries] == [f"{session_id}:1"]
        entry = entries[0]
        assert entry.status == "error"
        assert entry.answer_excerpt == ""
        assert entry.question == "会失败的问题"
        assert harness.journal_entries(session_id)["entries"] == [
            entry.to_dict()
        ]
    finally:
        harness.close()


def test_get_journal_and_overview_do_not_write_projection(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    data_root, library, record, harness = make_cli_environment(tmp_path)
    try:
        handle = create_session(harness, record, "sess-get", created_at=1000)
        try:
            seed_turn(
                handle,
                turn=1,
                question="一灯用什么功夫？",
                answer="一阳指。",
                citations=(citation(1, 2, "一灯大师用一阳指替黄蓉疗伤。"),),
            )
        finally:
            handle.close()
    finally:
        harness.close()
    monkeypatch.setattr(server, "library", library)
    server_harness = _make_harness_for_library(library, data_root)
    monkeypatch.setattr(server, "production_harness", server_harness)
    try:
        client = TestClient(server.app)
        assert (
            client.get("/api/sessions/sess-get/journal").status_code == 200
        )
        overview = client.get(
            f"/api/books/{record.id}/knowledge/overview"
        )
        assert overview.status_code == 200
        assert overview.json()["journal"] == 0
        assert not (record.knowledge_root / JOURNAL).exists()
        assert not (record.knowledge_root / STATE).exists()
        assert not (record.knowledge_root / JOURNAL_ARCHIVE_DIR).exists()
        assert not (record.knowledge_root / "librarian.json").exists()
    finally:
        server_harness.close()


def test_consolidate_reconciles_projects_and_filters_statuses(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    monkeypatch.setenv("BOOKFRIEND_AUTO_PROFILE", "off")
    data_root, library, record, harness = make_cli_environment(tmp_path)
    try:
        handle = create_session(harness, record, "sess-1", created_at=1000)
        try:
            seed_turn(
                handle,
                turn=1,
                question="一灯用什么功夫替黄蓉疗伤？",
                answer="一阳指。",
                citations=(citation(1, 1, "一灯大师用一阳指替黄蓉疗伤。"),),
            )
            seed_turn(
                handle,
                turn=2,
                question="取消的问题",
                answer="取消答",
                citations=(citation(2, 1, "郭靖离开了桃花岛。"),),
                end_reason={"kind": "aborted", "reason": {"kind": "user"}},
            )
            seed_turn(
                handle,
                turn=3,
                question="报错的问题",
                answer="报错答",
                citations=(citation(2, 1, "郭靖离开了桃花岛。"),),
                end_reason={
                    "kind": "error",
                    "message": "模型错误",
                    "error": {"code": "SERVER"},
                },
            )
        finally:
            handle.close()
        handle = create_session(harness, record, "sess-2", created_at=2000)
        try:
            seed_turn(
                handle,
                turn=1,
                question="郭靖离开了哪里？",
                answer="桃花岛。",
                citations=(citation(2, 1, "郭靖离开了桃花岛。"),),
            )
        finally:
            handle.close()

        class FakeProvider:
            name = "fake"
            api_key = "test-key"
            max_output_tokens = 65536
            base_url = ""

        fake_client = _FakeClient(
            [
                valid_payload(),
                valid_verification(),
                valid_payload(),
                valid_verification(),
            ]
        )
        monkeypatch.setattr(server, "library", library)
        monkeypatch.setattr(server, "production_harness", harness)
        monkeypatch.setattr(
            server,
            "get_model",
            lambda _alias: SimpleNamespace(provider="fake", alias="fake"),
        )
        monkeypatch.setattr(
            server,
            "get_provider_config",
            lambda _provider: FakeProvider(),
        )
        monkeypatch.setattr(
            server,
            "make_client",
            lambda *_args, **_kwargs: fake_client,
        )
        client = TestClient(server.app)

        assert not (record.knowledge_root / JOURNAL).exists()
        before = client.get(
            f"/api/books/{record.id}/knowledge/overview"
        ).json()
        assert before["journal"] == 0
        assert not (record.knowledge_root / JOURNAL).exists()
        assert not (record.knowledge_root / STATE).exists()

        response = client.post(
            f"/api/books/{record.id}/knowledge/consolidate",
            json={"max_entries": 12},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "ok"
        assert body["processed_entries"] == 4
        assert body["wiki_created"] == 1
        assert body["priors_created"] == 1
        assert len(fake_client.calls) == 2
        prompt = _prompt_text(fake_client.calls[0])
        assert "一灯用什么功夫替黄蓉疗伤？" in prompt
        assert "郭靖离开了哪里？" in prompt
        assert "取消的问题" not in prompt
        assert "报错的问题" not in prompt

        entries = journal_entries(record)
        assert [entry.id for entry in entries] == [
            "sess-1:1",
            "sess-1:2",
            "sess-1:3",
            "sess-2:1",
        ]
        assert [entry.status for entry in entries] == [
            "ok",
            "cancelled",
            "error",
            "ok",
        ]
        assert (record.knowledge_root / STATE).is_file()
        assert read_state(record)["sessions"]["sess-1"]["last_turn"] == 3
        librarian = json.loads(
            (record.knowledge_root / "librarian.json").read_text(
                encoding="utf-8"
            )
        )
        assert librarian["last_journal_id"] == "sess-2:1"
        overview = client.get(
            f"/api/books/{record.id}/knowledge/overview"
        ).json()
        assert overview["journal"] == 4
        assert overview["wiki"] == {"candidate": 1}
        assert overview["priors"] == {"candidate": 1}

        second = client.post(
            f"/api/books/{record.id}/knowledge/consolidate",
            json={"max_entries": 12},
        )
        assert second.status_code == 200
        second_body = second.json()
        assert second_body["status"] == "noop"
        assert second_body["processed_entries"] == 0
        assert len(fake_client.calls) == 2
        assert any(
            "没有新的 Journal 记录" in warning
            for warning in second_body["warnings"]
        )

        append_seeded_turn(
            harness,
            "sess-1",
            turn=4,
            question="黄蓉在哪里疗伤？",
            answer="一灯大师处。",
            fp_meta=record.corpus_fingerprint,
            citations=(citation(1, 1, "一灯大师用一阳指替黄蓉疗伤。"),),
        )
        third = client.post(
            f"/api/books/{record.id}/knowledge/consolidate",
            json={"max_entries": 12},
        )
        assert third.status_code == 200, third.text
        third_body = third.json()
        assert third_body["status"] == "ok"
        assert third_body["processed_entries"] == 1
        assert len(fake_client.calls) == 4
        assert [entry.id for entry in journal_entries(record)] == [
            "sess-1:1",
            "sess-1:2",
            "sess-1:3",
            "sess-2:1",
            "sess-1:4",
        ]
        librarian = json.loads(
            (record.knowledge_root / "librarian.json").read_text(
                encoding="utf-8"
            )
        )
        assert librarian["last_journal_id"] == "sess-1:4"
    finally:
        harness.close()


def test_replace_book_archives_old_corpus_and_rebuilds_after_runtimes_closed(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    monkeypatch.setenv("BOOKFRIEND_AUTO_PROFILE", "off")
    data_root, library, record, harness = make_cli_environment(tmp_path)
    try:
        handle = create_session(harness, record, "sess-replace", created_at=1000)
        try:
            seed_turn(
                handle,
                turn=1,
                question="旧问",
                answer="旧答",
                fp_meta=record.corpus_fingerprint,
            )
        finally:
            handle.close()
        old_fingerprint = record.corpus_fingerprint
        harness.journal_projector.reconcile_book(record)
        assert [entry.id for entry in journal_entries(record)] == [
            "sess-replace:1"
        ]
        librarian_path = record.knowledge_root / "librarian.json"
        librarian_path.write_text(
            json.dumps(
                {"last_journal_id": "sess-replace:1", "runs": []},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    finally:
        harness.close()

    harness = _make_harness_for_library(library, data_root)
    monkeypatch.setattr(server, "library", library)
    monkeypatch.setattr(server, "production_harness", harness)
    client = TestClient(server.app)
    new_text = (
        "第一章 新开端\n"
        "郭靖去了桃花岛。\n"
        "第二章 新章\n"
        "黄蓉在桃花岛养伤。\n"
    ).encode("utf-8")
    try:
        response = client.post(
            f"/api/books/{record.id}/replace",
            files={"file": ("新版.txt", new_text, "text/plain")},
            data={"title": record.title, "author": record.author},
        )
        assert response.status_code == 200, response.text
        updated = library.get(record.id)
        assert updated is not None
        new_fingerprint = updated.corpus_fingerprint
        assert new_fingerprint != old_fingerprint
        archive_old = (
            updated.knowledge_root
            / JOURNAL_ARCHIVE_DIR
            / f"{old_fingerprint}.jsonl"
        )
        assert archive_old.is_file()
        archived = JournalStore(archive_old).entries()
        assert [entry.id for entry in archived] == ["sess-replace:1"]
        assert [entry.corpus_fingerprint for entry in archived] == [
            old_fingerprint
        ]
        assert journal_entries(updated) == []
        librarian = json.loads(
            (updated.knowledge_root / "librarian.json").read_text(
                encoding="utf-8"
            )
        )
        assert librarian["last_journal_id"] == ""
        state = read_state(updated)
        assert state["sessions"]["sess-replace"]["fingerprint"] == new_fingerprint
        assert (
            KnowledgeDB(updated.knowledge_root).overview(updated.id)["journal"]
            == 0
        )

        append_seeded_turn(
            harness,
            "sess-replace",
            turn=2,
            question="新问",
            answer="新答",
            fp_meta=new_fingerprint,
        )
        harness.journal_projector.reconcile_book(updated)
        assert [entry.id for entry in journal_entries(updated)] == [
            "sess-replace:2"
        ]
        assert [entry.corpus_fingerprint for entry in journal_entries(updated)] == [
            new_fingerprint
        ]

        restored = client.post(
            f"/api/books/{record.id}/replace",
            files={
                "file": (
                    "旧版.txt",
                    (
                        "第一章 开端\n"
                        "一灯大师用一阳指替黄蓉疗伤。\n"
                        "第二章 其他\n"
                        "郭靖离开了桃花岛。\n"
                    ).encode("utf-8"),
                    "text/plain",
                )
            },
            data={"title": record.title, "author": record.author},
        )
        assert restored.status_code == 200, restored.text
        final_record = library.get(record.id)
        assert final_record is not None
        assert final_record.corpus_fingerprint == old_fingerprint
        assert [entry.id for entry in journal_entries(final_record)] == [
            "sess-replace:1"
        ]
        assert [entry.corpus_fingerprint for entry in journal_entries(final_record)] == [
            old_fingerprint
        ]
        archive_new = (
            final_record.knowledge_root
            / JOURNAL_ARCHIVE_DIR
            / f"{new_fingerprint}.jsonl"
        )
        assert [entry.id for entry in JournalStore(archive_new).entries()] == [
            "sess-replace:2"
        ]
        assert [entry.id for entry in JournalStore(archive_old).entries()] == [
            "sess-replace:1"
        ]
    finally:
        harness.close()


class _FakeClient:
    def __init__(self, contents: list[str]) -> None:
        self.contents = list(contents)
        self.calls: list[dict[str, Any]] = []

    def chat(
        self,
        messages: list[dict[str, Any]],
        **kwargs: Any,
    ) -> LLMResponse:
        self.calls.append({"messages": messages, **kwargs})
        content = self.contents.pop(0)
        return LLMResponse(
            content=content,
            tool_calls=[],
            annotations=[],
            prompt_tokens=100,
            completion_tokens=50,
            finish_reason="stop",
        )


def _prompt_text(call: dict[str, Any]) -> str:
    return "\n".join(
        str(message.get("content") or "") for message in call["messages"]
    )


def _make_harness_for_library(library: Library, data_root: Path) -> Any:
    from bookfriend.app.runtime import ProductionHarness

    return ProductionHarness(library, data_root=data_root)


def test_backfill_cli_in_process_uses_only_runtime_dependencies(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    data_root, library, record, harness = make_cli_environment(tmp_path)
    try:
        handle = create_session(harness, record, "sess-cli", created_at=1000)
        try:
            seed_turn(
                handle,
                turn=1,
                question="问",
                answer="答",
                citations=(citation(1, 2, "一灯大师用一阳指替黄蓉疗伤。"),),
            )
        finally:
            handle.close()
    finally:
        harness.close()
    rc = journal_cli.main(
        [
            "backfill",
            "--library-root",
            str(library.root),
            "--dry-run",
            "--json",
        ]
    )
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["totals"]["entries_new"] == 1
    assert not (record.knowledge_root / JOURNAL).exists()
