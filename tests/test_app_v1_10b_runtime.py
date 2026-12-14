from __future__ import annotations

import json
import threading
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from bookfriend.app.routes import create_production_router
from bookfriend.app.runtime import ProductionHarness
from bookfriend.harness.session.types import (
    CorruptSessionError,
    SessionAlreadyOwnedError,
    SessionNotFoundError,
)
from bookfriend.library import BookRecord


class StubLibrary:
    def __init__(self, record: BookRecord) -> None:
        self.record = record

    def list(self) -> list[BookRecord]:
        return [self.record]

    def get(self, book_id: str) -> BookRecord | None:
        return self.record if book_id == self.record.id else None


def make_harness(tmp_path: Path) -> tuple[ProductionHarness, BookRecord]:
    record = BookRecord(
        id="book-1",
        title="测试书",
        corpus_fingerprint="fp-1",
    ).bind(tmp_path / "library" / "book-1")
    record.sessions_dir.mkdir(parents=True, exist_ok=True)
    harness = ProductionHarness(StubLibrary(record), data_root=tmp_path / "data")
    return harness, record


def seed_turn(harness: ProductionHarness, session_id: str) -> None:
    handle = harness.persistence.open(session_id, access="write")
    try:
        handle.session.append("turn/start", {"turn": 1, "turn_id": "t1"})
        handle.session.append(
            "user/message",
            {
                "id": "u1",
                "role": "user",
                "content": [{"type": "text", "text": "洪七公是谁？"}],
            },
        )
        message = handle.session.append(
            "assistant/message",
            {
                "turn": 1,
                "step": 1,
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "丐帮帮主。"}],
                },
                "stream": [{"kind": "text", "text": "丐帮帮主。", "time": 1}],
            },
        )
        handle.session.append(
            "citation/attached",
            {
                "turn": 1,
                "messageSeq": message.seq,
                "citations": [
                    {
                        "chapter": 2,
                        "title": "第二回",
                        "line": 3,
                        "end": 5,
                        "text": "洪七公是丐帮帮主。",
                        "kind": "read",
                        "quote_hash": "abc",
                    }
                ],
                "observedSpans": 1,
            },
        )
        handle.session.append(
            "turn/end", {"turn": 1, "reason": {"kind": "completed"}}
        )
        handle.session.flush()
    finally:
        handle.close()


def test_create_list_journal_and_delete(tmp_path: Path) -> None:
    harness, record = make_harness(tmp_path)
    created = harness.create_session(record.id, "标题")
    session_id = created["id"]
    seed_turn(harness, session_id)

    rows = harness.book_sessions(record.id)
    assert rows[0]["id"] == session_id
    assert rows[0]["title"] == "标题"
    assert rows[0]["message_count"] == 2
    assert rows[0]["answered_count"] == 1
    assert rows[0]["turn_count"] == 1

    journal = harness.journal_entries(session_id)
    assert journal["count"] == 1
    entry = journal["entries"][0]
    assert entry["question"] == "洪七公是谁？"
    assert entry["answer_excerpt"] == "丐帮帮主。"
    assert entry["status"] == "ok"
    assert entry["citations"][0]["chapter"] == 2
    assert any("第 2 章" in line for line in journal["digest"])

    assert harness.delete_session(session_id) is True
    assert harness.book_sessions(record.id) == []


def test_journal_keeps_legacy_failed_status(tmp_path: Path) -> None:
    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    handle = harness.persistence.open(session_id, access="write")
    try:
        handle.session.append("turn/start", {"turn": 1, "turn_id": "t1"})
        handle.session.append(
            "user/message",
            {
                "id": "u1",
                "role": "user",
                "content": [{"type": "text", "text": "问1"}],
            },
        )
        handle.session.append(
            "assistant/message",
            {
                "turn": 1,
                "step": 1,
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "半截答"}],
                },
                "stream": [{"kind": "text", "text": "半截答", "time": 1}],
            },
        )
        handle.session.append(
            "legacy/turn",
            {
                "turn": 1,
                "status": "failed",
                "question": "问1",
                "answer": "半截答",
                "error": "boom",
            },
            ignorable=True,
        )
        handle.session.append(
            "turn/end",
            {"turn": 1, "reason": {"kind": "completed", "legacyStatus": "failed"}},
        )
        handle.session.flush()
    finally:
        handle.close()

    entry = harness.journal_entries(session_id)["entries"][0]
    assert entry["status"] == "failed"


def test_journal_digest_drops_stale_fingerprint(tmp_path: Path) -> None:
    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    seed_turn(harness, session_id)
    assert harness.journal_entries(session_id)["digest"]

    record.corpus_fingerprint = "fp-2"
    journal = harness.journal_entries(session_id)
    assert journal["count"] == 0
    assert journal["digest"] == []


def test_session_list_reflects_live_turn(tmp_path: Path) -> None:
    from types import SimpleNamespace

    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    handle = harness.persistence.open(session_id, access="write")
    handle.session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    handle.session.append("step/start", {"turn": 1, "step": 1})
    handle.session.flush()
    harness._runtimes[session_id] = SimpleNamespace(
        session=handle.session, handle=handle
    )

    rows = harness.book_sessions(record.id)
    assert rows[0]["status"] == "running"
    assert rows[0]["active_turn"] == 1

    handle.session.append(
        "turn/end", {"turn": 1, "reason": {"kind": "completed"}}
    )
    handle.session.flush()
    rows = harness.book_sessions(record.id)
    assert rows[0]["status"] == "completed"
    assert rows[0]["active_turn"] == 0

    harness._runtimes.pop(session_id)
    handle.close()


def test_delete_is_tombstoned_and_survives_bootstrap(tmp_path: Path) -> None:
    import json as jsonlib

    harness, record = make_harness(tmp_path)
    legacy_turn = {
        "type": "turn",
        "turn_id": "t1",
        "question": "旧问",
        "answer": "旧答",
        "status": "ok",
        "ts": "2026-12-11T00:00:00Z",
    }
    log_path = record.sessions_dir / "old-session.jsonl"
    log_path.write_text(
        jsonlib.dumps(legacy_turn, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (record.sessions_dir / "old-session.json").write_text(
        jsonlib.dumps(
            {
                "id": "old-session",
                "title": "旧会话",
                "created_at": "2026-12-11T00:00:00Z",
                "corpus_fingerprint": "fp-1",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    first = harness.bootstrap()
    assert first["imported"] == 1
    assert [row["id"] for row in harness.book_sessions(record.id)] == [
        "old-session"
    ]

    assert harness.delete_session("old-session") is True
    assert log_path.is_file()
    assert harness._tombstone_path("old-session").is_file()
    assert harness.book_sessions(record.id) == []

    second = harness.bootstrap()
    assert second["imported"] == 0
    assert harness.book_sessions(record.id) == []


def test_journal_keeps_hidden_turns_and_legacy_tools(tmp_path: Path) -> None:
    import json as jsonlib

    harness, record = make_harness(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "取消问",
            "answer": "取消答",
            "status": "cancelled",
            "tool_trace": [{"tool": "search_text"}],
            "ts": "2026-12-11T00:00:00Z",
        },
        {
            "type": "turn",
            "turn_id": "t2",
            "question": "正常问",
            "answer": "正常答",
            "status": "ok",
            "ts": "2026-12-11T00:00:01Z",
        },
    ]
    (record.sessions_dir / "j1.jsonl").write_text(
        "".join(jsonlib.dumps(item, ensure_ascii=False) + "\n" for item in records),
        encoding="utf-8",
    )
    (record.sessions_dir / "j1.json").write_text(
        jsonlib.dumps(
            {
                "id": "j1",
                "title": "日志会话",
                "created_at": "2026-12-11T00:00:00Z",
                "corpus_fingerprint": "fp-1",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    harness.bootstrap()
    journal = harness.journal_entries("j1")
    assert journal["count"] == 2
    cancelled, normal = journal["entries"]
    assert cancelled["question"] == "取消问"
    assert cancelled["answer_excerpt"] == "（已停止）"
    assert cancelled["status"] == "cancelled"
    assert cancelled["tool_names"] == ["search_text"]
    assert normal["question"] == "正常问"
    assert normal["status"] == "ok"


def test_submit_forwards_client_message_id(tmp_path: Path) -> None:
    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    captured: dict = {}

    class FakeRuntime:
        def __init__(self) -> None:
            self.record = record

        def submit(self, text, *, client_message_id=None):
            captured["text"] = text
            captured["clientMessageId"] = client_message_id

    harness._runtimes[session_id] = FakeRuntime()
    harness.submit(session_id, "你好", client_message_id="c-1")
    assert captured == {"text": "你好", "clientMessageId": "c-1"}
    harness._runtimes.pop(session_id)


def test_create_seed_is_atomic_on_failure(tmp_path: Path) -> None:
    import pytest

    from bookfriend.harness.session import SessionEvent, SessionHeader
    from bookfriend.harness.session.jsonl import JsonlSessionPersistence

    persistence = JsonlSessionPersistence(tmp_path / "sessions")
    header = SessionHeader(id="atomic", created_at=0)
    bad = SessionEvent(seq=0, time=0, type="bogus/event", data={})
    with pytest.raises(Exception):
        persistence.create(header, seed_events=[bad])
    assert not persistence.path("atomic").exists()
    assert not persistence.path("atomic").with_suffix(".jsonl.tmp").exists()
    assert persistence.list() == []


def test_clear_pending_asks_appends_resolution(tmp_path: Path) -> None:
    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    handle = harness.persistence.open(session_id, access="write")
    try:
        handle.session.append("turn/start", {"turn": 1, "turn_id": "t1"})
        handle.session.append(
            "ask/request", {"question": "你读到哪了？", "options": ["开头"]}
        )
        handle.session.flush()
    finally:
        handle.close()

    harness._register_read(session_id)
    snapshot = harness.service.snapshot(session_id)
    assert (
        snapshot["projections"]["pendingAsk"]["value"]["question"]
        == "你读到哪了？"
    )
    assert harness.clear_pending_asks(record.id) == 1
    snapshot = harness.service.snapshot(session_id)
    assert snapshot["projections"]["pendingAsk"]["value"] is None
    handle = harness.persistence.open(session_id, access="read")
    try:
        types = [event.type for event in handle.session.events]
    finally:
        handle.close()
    assert "ask/resolved" in types


def test_journal_imports_late_legacy_session(tmp_path: Path) -> None:
    import json as jsonlib

    harness, record = make_harness(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "晚到问",
            "answer": "晚到答",
            "status": "ok",
            "ts": "2026-12-11T00:00:00Z",
        }
    ]
    (record.sessions_dir / "late.jsonl").write_text(
        "".join(jsonlib.dumps(item, ensure_ascii=False) + "\n" for item in records),
        encoding="utf-8",
    )
    (record.sessions_dir / "late.json").write_text(
        jsonlib.dumps(
            {
                "id": "late",
                "title": "晚到会话",
                "created_at": "2026-12-11T00:00:00Z",
                "corpus_fingerprint": "fp-1",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    journal = harness.journal_entries("late")
    assert journal["count"] == 1
    assert journal["entries"][0]["question"] == "晚到问"


def test_routes_map_unknown_and_busy_sessions() -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from bookfriend.app.routes import create_production_router
    from bookfriend.app.runtime import SessionBusy
    from bookfriend.harness.session.types import SessionValidationError

    class FakeHarness:
        def submit(
            self, session_id: str, text: str, *, client_message_id=None
        ) -> None:
            from bookfriend.harness.session.types import (
                SessionAlreadyOwnedError,
            )

            raise SessionAlreadyOwnedError("owned")

        def cancel(self, session_id: str) -> bool:
            raise SessionValidationError("unknown")

        def create_session(self, book_id: str, title: str = "") -> dict:
            raise SessionBusy("busy")

        def delete_session(self, session_id: str) -> bool:
            raise SessionValidationError("unknown")

    app = FastAPI()
    app.include_router(create_production_router(FakeHarness()))
    client = TestClient(app)
    assert (
        client.post(
            "/api/harness/sessions/none/messages", json={"text": "hi"}
        ).status_code
        == 409
    )
    assert client.post("/api/harness/sessions/none/cancel").status_code == 404
    assert client.post("/api/harness/books/b/sessions").status_code == 409
    assert client.delete("/api/harness/sessions/none").status_code == 404


def test_replace_guard_blocks_sessions_and_resets_book_cache(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    import pytest

    from bookfriend.app.runtime import SessionBusy

    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    harness._runtimes[session_id] = SimpleNamespace(
        record=record, busy=True
    )
    assert "正在进行的对话" in harness.begin_replace(record.id)

    harness._runtimes.pop(session_id)
    assert harness.begin_replace(record.id) == ""
    with pytest.raises(SessionBusy):
        harness.create_session(record.id)
    with pytest.raises(SessionBusy):
        harness.open_runtime(session_id)

    harness._books[record.id] = record
    harness.end_replace(record.id)
    assert record.id not in harness._books
    assert harness.begin_replace(record.id) == ""
    harness.end_replace(record.id)


def test_book_sessions_preserves_legacy_answered_count(tmp_path: Path) -> None:
    import json as jsonlib

    harness, record = make_harness(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "取消问",
            "answer": "取消答",
            "status": "cancelled",
            "ts": "2026-12-11T00:00:00Z",
        }
    ]
    (record.sessions_dir / "legacy-answered.jsonl").write_text(
        "".join(jsonlib.dumps(item, ensure_ascii=False) + "\n" for item in records),
        encoding="utf-8",
    )
    (record.sessions_dir / "legacy-answered.json").write_text(
        jsonlib.dumps(
            {
                "id": "legacy-answered",
                "title": "旧会话",
                "created_at": "2026-12-11T00:00:00Z",
                "corpus_fingerprint": "fp-1",
                "answered_count": 1,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    harness.bootstrap()
    rows = harness.book_sessions(record.id)
    assert rows[0]["id"] == "legacy-answered"
    assert rows[0]["answered_count"] == 1


def test_submit_rejected_while_delete_closes_runtime(tmp_path: Path) -> None:
    import threading
    from types import SimpleNamespace

    import pytest

    from bookfriend.app.runtime import SessionBusy

    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    started = threading.Event()
    release = threading.Event()

    class SlowRuntime:
        busy = False

        def __init__(self) -> None:
            self.record = record
            self.session = SimpleNamespace(id=session_id)

        def close(self) -> None:
            started.set()
            release.wait(2)

    harness._runtimes[session_id] = SlowRuntime()
    worker = threading.Thread(target=harness.delete_session, args=(session_id,))
    worker.start()
    assert started.wait(2)
    try:
        with pytest.raises(SessionBusy):
            harness.submit(session_id, "删除中")
    finally:
        release.set()
        worker.join(5)
    assert not harness.persistence.path(session_id).is_file()
    assert harness.book_sessions(record.id) == []


def test_journal_missing_after_delete_race_raises_keyerror(
    tmp_path: Path, monkeypatch
) -> None:
    import pytest

    from bookfriend.harness.session.types import SessionNotFoundError

    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    original = harness.persistence.open

    def flaky_open(session_id_arg: str, *, access: str = "read"):
        if session_id_arg == session_id and access == "read":
            harness.persistence.path(session_id).unlink(missing_ok=True)
            raise SessionNotFoundError(session_id)
        return original(session_id_arg, access=access)

    monkeypatch.setattr(harness.persistence, "open", flaky_open)
    with pytest.raises(KeyError):
        harness.journal_entries(session_id)


def test_delete_unregisters_service_snapshot(tmp_path: Path) -> None:
    import pytest

    from bookfriend.harness.api import ServiceError

    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    handle = harness.persistence.open(session_id, access="write")
    try:
        harness.service.register(handle.session)
    finally:
        handle.close()
    assert harness.service.session(session_id).id == session_id

    assert harness.delete_session(session_id) is True
    with pytest.raises(ServiceError):
        harness.service.session(session_id)


def test_submit_rejected_while_replace_guard_held(tmp_path: Path) -> None:
    from types import SimpleNamespace

    import pytest

    from bookfriend.app.runtime import SessionBusy

    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    submitted: list[str] = []

    class IdleRuntime:
        busy = False

        def __init__(self) -> None:
            self.record = record
            self.session = SimpleNamespace(id=session_id)

        def submit(self, text: str, *, client_message_id=None) -> None:
            submitted.append(text)

        def close(self) -> None:
            pass

    harness._runtimes[session_id] = IdleRuntime()
    assert harness.begin_replace(record.id) == ""
    with pytest.raises(SessionBusy):
        harness.submit(session_id, "替换中")
    assert submitted == []
    harness.end_replace(record.id)
    reloaded = IdleRuntime()
    harness._runtimes[session_id] = reloaded
    harness.submit(session_id, "替换后")
    assert submitted == ["替换后"]
    harness._runtimes.pop(session_id)


def test_tombstone_hides_unlinked_session_row(tmp_path: Path) -> None:
    import json as jsonlib

    import pytest

    from bookfriend.harness.api import ServiceError

    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    handle = harness.persistence.open(session_id, access="write")
    try:
        harness.service.register(handle.session)
    finally:
        handle.close()
    tombstone = harness._tombstone_path(session_id)
    tombstone.write_text(
        jsonlib.dumps({"deletedAt": 1}) + "\n", encoding="utf-8"
    )
    assert harness.book_sessions(record.id) == []
    harness.bootstrap()
    with pytest.raises(ServiceError):
        harness.service.session(session_id)
    with pytest.raises(KeyError):
        harness.open_runtime(session_id)


def test_concurrent_journal_import_of_legacy(tmp_path: Path) -> None:
    import json as jsonlib
    from concurrent.futures import ThreadPoolExecutor

    harness, record = make_harness(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "并发问",
            "answer": "并发答",
            "status": "ok",
            "ts": "2026-12-11T00:00:00Z",
        }
    ]
    (record.sessions_dir / "race.jsonl").write_text(
        "".join(jsonlib.dumps(item, ensure_ascii=False) + "\n" for item in records),
        encoding="utf-8",
    )
    (record.sessions_dir / "race.json").write_text(
        jsonlib.dumps(
            {
                "id": "race",
                "title": "并发会话",
                "created_at": "2026-12-11T00:00:00Z",
                "corpus_fingerprint": "fp-1",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    with ThreadPoolExecutor(max_workers=6) as pool:
        counts = list(pool.map(lambda _: harness.journal_entries("race")["count"], range(6)))
    assert counts == [1] * 6


def test_delete_refuses_running_turn(tmp_path: Path) -> None:
    from types import SimpleNamespace

    import pytest

    from bookfriend.app.runtime import SessionBusy

    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    harness._runtimes[session_id] = SimpleNamespace(
        record=record, busy=True, session=SimpleNamespace(id=session_id)
    )
    with pytest.raises(SessionBusy):
        harness.delete_session(session_id)
    assert harness.persistence.path(session_id).is_file()
    harness._runtimes.pop(session_id)


def test_journal_uses_live_events_while_turn_runs(tmp_path: Path) -> None:
    from types import SimpleNamespace

    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    handle = harness.persistence.open(session_id, access="write")
    handle.session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    handle.session.flush()
    harness._runtimes[session_id] = SimpleNamespace(
        handle=handle, session=handle.session
    )
    try:
        journal = harness.journal_entries(session_id)
        assert journal["count"] == 0
    finally:
        harness._runtimes.pop(session_id)
        handle.close()


def test_deleting_gate_blocks_writers_and_clear(tmp_path: Path) -> None:
    import pytest

    from bookfriend.app.runtime import SessionBusy

    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    handle = harness.persistence.open(session_id, access="write")
    try:
        handle.session.append("turn/start", {"turn": 1, "turn_id": "t1"})
        handle.session.append(
            "ask/request", {"question": "你读到哪了？", "options": []}
        )
        handle.session.flush()
    finally:
        handle.close()

    harness._deleting.add(session_id)
    with pytest.raises(SessionBusy):
        harness.submit(session_id, "删除中")
    with pytest.raises(SessionBusy):
        harness.open_runtime(session_id)
    with pytest.raises(SessionBusy):
        harness.delete_session(session_id)
    assert harness.clear_pending_asks(record.id) == 0

    harness._deleting.discard(session_id)
    assert harness.clear_pending_asks(record.id) == 1
    handle = harness.persistence.open(session_id, access="read")
    try:
        types = [event.type for event in handle.session.events]
    finally:
        handle.close()
    assert types[-1] == "ask/resolved"


def test_end_replace_keeps_guard_until_close(tmp_path: Path) -> None:
    import threading

    import pytest

    from bookfriend.app.runtime import SessionBusy

    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    started = threading.Event()
    release = threading.Event()

    class SlowRuntime:
        def __init__(self) -> None:
            self.record = record
            self.session = type("Session", (), {"id": session_id})()

        def close(self) -> None:
            started.set()
            release.wait(2)

    harness._runtimes[session_id] = SlowRuntime()
    harness._replacing.add(record.id)
    worker = threading.Thread(target=harness.end_replace, args=(record.id,))
    worker.start()
    assert started.wait(2)
    try:
        assert record.id in harness._replacing
        with pytest.raises(SessionBusy):
            harness.create_session(record.id)
    finally:
        release.set()
        worker.join(5)
    assert record.id not in harness._replacing


def test_book_sessions_skips_session_removed_during_read(
    tmp_path: Path, monkeypatch
) -> None:
    harness, record = make_harness(tmp_path)
    first = harness.create_session(record.id, "one")["id"]
    second = harness.create_session(record.id, "two")["id"]
    seed_turn(harness, first)
    seed_turn(harness, second)
    original = harness.persistence.open

    def flaky_open(session_id: str, *, access: str = "read"):
        if session_id == first and access == "read":
            harness.persistence.path(first).unlink(missing_ok=True)
            raise SessionNotFoundError(first)
        return original(session_id, access=access)

    monkeypatch.setattr(harness.persistence, "open", flaky_open)
    rows = harness.book_sessions(record.id)
    assert [row["id"] for row in rows] == [second]


class _RaisingHarness:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def submit(self, *args, **kwargs) -> None:
        raise self.error

    def book_sessions(self, book_id: str) -> list:
        raise self.error


def _route_client(harness: _RaisingHarness) -> TestClient:
    app = FastAPI()
    app.include_router(create_production_router(harness))
    return TestClient(app)


def test_routes_distinguish_not_found_corrupt_and_busy() -> None:
    missing = _route_client(_RaisingHarness(SessionNotFoundError("gone")))
    assert (
        missing.post(
            "/api/harness/sessions/gone/messages", json={"text": "hi"}
        ).status_code
        == 404
    )

    corrupt = _route_client(_RaisingHarness(CorruptSessionError("bad log")))
    assert (
        corrupt.post(
            "/api/harness/sessions/bad/messages", json={"text": "hi"}
        ).status_code
        == 500
    )
    assert corrupt.get("/api/harness/books/book-1/sessions").status_code == 500

    owned = _route_client(_RaisingHarness(SessionAlreadyOwnedError("owned")))
    assert (
        owned.post(
            "/api/harness/sessions/busy/messages", json={"text": "hi"}
        ).status_code
        == 409
    )


def test_journal_filters_stale_fingerprint_entries(tmp_path: Path) -> None:
    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    seed_turn(harness, session_id)
    record.corpus_fingerprint = "fp-2"
    assert harness.journal_entries(session_id)["count"] == 0


def test_journal_uses_per_turn_fingerprint_after_corpus_change(
    tmp_path: Path,
) -> None:
    harness, record = make_harness(tmp_path)
    session_id = "fp-mixed"
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "旧问",
            "answer": "旧答",
            "status": "ok",
            "corpus_fingerprint": "fp-old",
        },
        {
            "type": "turn",
            "turn_id": "t2",
            "question": "新问",
            "answer": "新答",
            "status": "ok",
            "corpus_fingerprint": "fp-2",
        },
    ]
    (record.sessions_dir / f"{session_id}.jsonl").write_text(
        "".join(
            json.dumps(item, ensure_ascii=False) + "\n" for item in records
        ),
        encoding="utf-8",
    )
    (record.sessions_dir / f"{session_id}.json").write_text(
        json.dumps(
            {
                "id": session_id,
                "title": "换语料",
                "created_at": "2026-12-11T00:00:00Z",
                "corpus_fingerprint": "fp-old",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    record.corpus_fingerprint = "fp-2"
    harness.bootstrap()
    journal = harness.journal_entries(session_id)
    assert journal["count"] == 1
    assert [entry["turn"] for entry in journal["entries"]] == [2]
    assert journal["entries"][0]["question"] == "新问"


def test_journal_keeps_turn_meta_fingerprint_after_corpus_change(
    tmp_path: Path,
) -> None:
    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    seed_turn(harness, session_id)
    record.corpus_fingerprint = "fp-2"
    handle = harness.persistence.open(session_id, access="write")
    try:
        handle.session.append(
            "legacy/turn-meta",
            {"turn": 2, "corpus_fingerprint": "fp-2"},
            ignorable=True,
        )
        handle.session.append("turn/start", {"turn": 2, "turn_id": "t2"})
        handle.session.append(
            "user/message",
            {
                "id": "u2",
                "role": "user",
                "content": [{"type": "text", "text": "新问题"}],
            },
        )
        handle.session.append(
            "turn/end", {"turn": 2, "reason": {"kind": "completed"}}
        )
        handle.session.flush()
    finally:
        handle.close()
    journal = harness.journal_entries(session_id)
    assert journal["count"] == 1
    assert [entry["turn"] for entry in journal["entries"]] == [2]
    assert journal["entries"][0]["question"] == "新问题"


def test_journal_matches_old_cancelled_and_error_fields(
    tmp_path: Path,
) -> None:
    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    handle = harness.persistence.open(session_id, access="write")
    try:
        handle.session.append("turn/start", {"turn": 1, "turn_id": "t1"})
        handle.session.append(
            "user/message",
            {
                "id": "u1",
                "role": "user",
                "content": [{"type": "text", "text": "问1"}],
            },
        )
        handle.session.append(
            "legacy/turn",
            {
                "turn": 1,
                "status": "cancelled",
                "question": "问1",
                "answer": "取消答",
                "error": "boom",
            },
            ignorable=True,
        )
        handle.session.append(
            "turn/end",
            {"turn": 1, "reason": {"kind": "aborted", "reason": {"kind": "user"}}},
        )
        handle.session.flush()
    finally:
        handle.close()
    entry = harness.journal_entries(session_id)["entries"][0]
    assert entry["status"] == "cancelled"
    assert entry["answer_excerpt"] == "（已停止）"
    assert entry["error"] == "boom"


def test_clear_pending_asks_imports_unopened_legacy(tmp_path: Path) -> None:
    import json as jsonlib

    harness, record = make_harness(tmp_path)
    sid = "late-pending"
    (record.sessions_dir / f"{sid}.jsonl").write_text("", encoding="utf-8")
    (record.sessions_dir / f"{sid}.json").write_text(
        jsonlib.dumps(
            {
                "id": sid,
                "title": "晚到",
                "created_at": "2026-12-11T00:00:00Z",
                "corpus_fingerprint": "fp-1",
                "pending_ask": {"question": "追问", "options": []},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert harness.clear_pending_asks(record.id) == 1
    handle = harness.persistence.open(sid, access="read")
    try:
        types = [event.type for event in handle.session.events]
    finally:
        handle.close()
    assert types[-1] == "ask/resolved"


def test_clear_and_journal_import_serialize(
    tmp_path: Path, monkeypatch
) -> None:
    import bookfriend.app.runtime as runtime_module

    harness, record = make_harness(tmp_path)
    sid = "clear-import"
    (record.sessions_dir / f"{sid}.jsonl").write_text("", encoding="utf-8")
    (record.sessions_dir / f"{sid}.json").write_text(
        json.dumps(
            {
                "id": sid,
                "title": "并发",
                "created_at": "2026-12-11T00:00:00Z",
                "corpus_fingerprint": "fp-1",
                "pending_ask": {"question": "追问", "options": []},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    original = runtime_module.import_session
    started = threading.Event()
    release = threading.Event()
    calls: list[int] = []

    def slow_import(*args, **kwargs):
        calls.append(1)
        started.set()
        release.wait(2)
        return original(*args, **kwargs)

    monkeypatch.setattr(runtime_module, "import_session", slow_import)
    cleared: dict[str, int] = {}
    worker = threading.Thread(
        target=lambda: cleared.update(
            {"count": harness.clear_pending_asks(record.id)}
        )
    )
    worker.start()
    assert started.wait(2)
    journaled: dict = {}
    reader = threading.Thread(
        target=lambda: journaled.update(harness.journal_entries(sid))
    )
    reader.start()
    release.set()
    worker.join(5)
    reader.join(5)
    assert cleared["count"] == 1
    assert journaled["count"] == 0
    handle = harness.persistence.open(sid, access="read")
    try:
        types = [event.type for event in handle.session.events]
    finally:
        handle.close()
    assert types.count("legacy/import") == 1
    assert types.count("ask/request") == 1
    assert types.count("ask/resolved") == 1
    assert len(calls) == 1


def test_journal_refuses_import_while_session_deleting(
    tmp_path: Path, monkeypatch
) -> None:
    import json as jsonlib
    import threading

    import bookfriend.app.runtime as runtime_module

    harness, record = make_harness(tmp_path)
    sid = "late-delete"
    (record.sessions_dir / f"{sid}.jsonl").write_text("", encoding="utf-8")
    (record.sessions_dir / f"{sid}.json").write_text(
        jsonlib.dumps(
            {
                "id": sid,
                "title": "晚到",
                "created_at": "2026-12-11T00:00:00Z",
                "corpus_fingerprint": "fp-1",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    started = threading.Event()
    release = threading.Event()
    original = runtime_module.import_session

    def slow_import(*args, **kwargs):
        started.set()
        release.wait(2)
        return original(*args, **kwargs)

    monkeypatch.setattr(runtime_module, "import_session", slow_import)
    errors: list[BaseException] = []

    def read_journal() -> None:
        try:
            harness.journal_entries(sid)
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=read_journal)
    worker.start()
    assert started.wait(2)
    deleter = threading.Thread(target=harness.delete_session, args=(sid,))
    deleter.start()
    release.set()
    worker.join(5)
    deleter.join(5)
    assert not harness.persistence.path(sid).is_file()
    assert harness.persistence.path(sid).with_suffix(".deleted").is_file()
    assert not errors or isinstance(errors[0], KeyError)


def test_routes_hide_corrupt_session_details_in_500_body(caplog) -> None:
    import logging

    error = CorruptSessionError("bad log at C:/secret/book-1/session.jsonl")
    corrupt = _route_client(_RaisingHarness(error))
    with caplog.at_level(logging.WARNING):
        submitted = corrupt.post(
            "/api/harness/sessions/bad/messages", json={"text": "hi"}
        )
        listed = corrupt.get("/api/harness/books/book-1/sessions")
    assert submitted.status_code == 500
    assert listed.status_code == 500
    for response in (submitted, listed):
        assert "C:/secret" not in response.text
        assert "bad log" not in response.text
        assert "corrupted" in response.text
    assert any(record.exc_info for record in caplog.records)
