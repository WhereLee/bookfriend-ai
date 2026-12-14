from __future__ import annotations

import threading
import time
from pathlib import Path

from fastapi.testclient import TestClient

from bookfriend.app.runtime import ProductionHarness
from bookfriend.harness.api.fastapi import create_app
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
        id="book-1", title="通知测试书", corpus_fingerprint="fp-notify"
    ).bind(tmp_path / "library" / "book-1")
    record.sessions_dir.mkdir(parents=True, exist_ok=True)
    harness = ProductionHarness(StubLibrary(record), data_root=tmp_path / "data")
    harness.bootstrap()
    return harness, record


def seed_pending_ask(harness: ProductionHarness, session_id: str) -> None:
    handle = harness.persistence.open(session_id, access="write")
    try:
        handle.session.append(
            "ask/request",
            {"question": "你想聊谁？", "options": ["张三", "李四"]},
        )
        handle.session.flush()
    finally:
        handle.close()
    harness._register_read(session_id)


def test_end_replace_re_registers_read_models_for_mux(tmp_path: Path) -> None:
    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    handle = harness.persistence.open(session_id, access="write")
    handle.session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    handle.session.append(
        "turn/end", {"turn": 1, "reason": {"kind": "completed"}}
    )
    handle.session.flush()
    handle.close()

    harness.end_replace(record.id)

    assert session_id in harness.service.session_ids()
    snapshot = harness.service.snapshot(session_id)
    assert snapshot["seq"] >= 2
    rows = harness.book_sessions(record.id)
    assert [row["id"] for row in rows] == [session_id]
    journal = harness.journal_entries(session_id)
    assert journal["entries"]

    app = create_app(harness.service)
    with TestClient(app) as client:
        with client.websocket_connect("/api/remote.mux") as ws:
            ws.send_json(
                {
                    "type": "open",
                    "streamId": "st1",
                    "sessionId": session_id,
                    "afterSeq": 0,
                }
            )
            opened = ws.receive_json()
            assert opened["type"] == "open"
            assert opened["snapshot"]["seq"] >= 2
    harness.close()


def test_end_replace_does_not_clobber_concurrent_runtime(
    tmp_path: Path, monkeypatch
) -> None:
    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    handle = harness.persistence.open(session_id, access="write")
    handle.session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    handle.session.flush()
    handle.close()

    original = harness._register_read
    paused = threading.Event()
    release = threading.Event()
    seen = {"calls": 0}

    def slow_register(target: str) -> None:
        seen["calls"] += 1
        if seen["calls"] == 1:
            paused.set()
            release.wait(2)
        original(target)

    monkeypatch.setattr(harness, "_register_read", slow_register)
    worker = threading.Thread(target=harness.end_replace, args=(record.id,))
    worker.start()
    assert paused.wait(2)

    takeover: dict = {}

    def emulated_submit() -> None:
        with harness._lock:
            writer = harness.persistence.open(session_id, access="write")
            writer.session.append(
                "ask/request", {"question": "替换后还在吗？", "options": ["在"]}
            )
            writer.session.flush()
            harness.service.register(writer.session)
            takeover["handle"] = writer
            takeover["session"] = writer.session

    submitter = threading.Thread(target=emulated_submit)
    submitter.start()
    time.sleep(0.2)
    release.set()
    worker.join(5)
    submitter.join(5)
    assert not worker.is_alive() and not submitter.is_alive()
    try:
        assert harness.service.session(session_id) is takeover["session"]
        assert harness.service.snapshot(session_id)["seq"] == takeover["session"].seq
    finally:
        takeover["handle"].close()
    harness.close()


def test_delete_during_end_replace_keeps_other_sessions_registered(
    tmp_path: Path, monkeypatch
) -> None:
    harness, record = make_harness(tmp_path)
    kept = harness.create_session(record.id)["id"]
    doomed = harness.create_session(record.id)["id"]
    for session_id in (kept, doomed):
        handle = harness.persistence.open(session_id, access="write")
        handle.session.append("turn/start", {"turn": 1, "turn_id": "t1"})
        handle.session.flush()
        handle.close()

    original = harness._register_read
    paused = threading.Event()
    release = threading.Event()
    seen = {"calls": 0}

    def slow_register(target: str) -> None:
        seen["calls"] += 1
        if seen["calls"] == 1:
            paused.set()
            release.wait(2)
        original(target)

    monkeypatch.setattr(harness, "_register_read", slow_register)
    errors: list[Exception] = []

    def replace() -> None:
        try:
            harness.end_replace(record.id)
        except Exception as error:
            errors.append(error)

    worker = threading.Thread(target=replace)
    worker.start()
    assert paused.wait(2)
    completed = threading.Event()

    def delete() -> None:
        try:
            harness.delete_session(doomed)
        except Exception as error:
            errors.append(error)
        completed.set()

    deleter = threading.Thread(target=delete)
    deleter.start()
    release.set()
    worker.join(5)
    deleter.join(5)
    assert not errors
    assert completed.is_set()
    assert kept in harness.service.session_ids()
    assert doomed not in harness.service.session_ids()
    harness.close()


def test_end_replace_keeps_accepted_mux_stream_alive(tmp_path: Path) -> None:
    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    handle = harness.persistence.open(session_id, access="write")
    handle.session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    handle.session.append(
        "turn/end", {"turn": 1, "reason": {"kind": "completed"}}
    )
    handle.session.flush()
    handle.close()
    harness._register_read(session_id)

    app = create_app(harness.service)
    with TestClient(app) as client:
        with client.websocket_connect("/api/remote.mux") as ws:
            ws.send_json(
                {
                    "type": "open",
                    "streamId": "st1",
                    "sessionId": session_id,
                    "afterSeq": 0,
                }
            )
            opened = ws.receive_json()
            assert opened["type"] == "open"
            ws.send_json(
                {
                    "type": "accept",
                    "streamId": "st1",
                    "generation": opened["generation"],
                    "seq": opened["seq"],
                }
            )
            stray: dict = {}

            def read_ws() -> None:
                try:
                    stray["frame"] = ws.receive_json()
                except Exception:
                    pass

            reader = threading.Thread(target=read_ws, daemon=True)
            reader.start()
            harness.end_replace(record.id)
            reader.join(timeout=0.6)
            assert "frame" not in stray
            snapshot = harness.service.snapshot(session_id)
            assert snapshot["seq"] == opened["snapshot"]["seq"]
    harness.close()


def test_idle_clear_pending_asks_notifies_subscribers(tmp_path: Path) -> None:
    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    seed_pending_ask(harness, session_id)
    seen: list[str] = []
    harness.service.subscribe(lambda sid: seen.append(sid))

    cleared = harness.clear_pending_asks(record.id)

    assert cleared == 1
    assert seen == [session_id]
    snapshot = harness.service.snapshot(session_id)
    assert snapshot["projections"]["pendingAsk"]["value"] is None
    harness.close()


def test_idle_clear_pending_asks_pushes_to_accepted_mux_clients(
    tmp_path: Path,
) -> None:
    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id)["id"]
    seed_pending_ask(harness, session_id)

    app = create_app(harness.service)
    with TestClient(app) as client:
        with client.websocket_connect("/api/remote.mux") as tab_a, \
                client.websocket_connect("/api/remote.mux") as tab_b, \
                client.websocket_connect("/api/remote.mux") as tab_c:
            frames = []
            for ws in (tab_a, tab_b):
                ws.send_json(
                    {
                        "type": "open",
                        "streamId": "st1",
                        "sessionId": session_id,
                        "afterSeq": 0,
                    }
                )
                opened = ws.receive_json()
                assert opened["type"] == "open"
                assert (
                    opened["snapshot"]["projections"]["pendingAsk"]["value"]
                    is not None
                )
                ws.send_json(
                    {
                        "type": "accept",
                        "streamId": "st1",
                        "generation": opened["generation"],
                        "seq": opened["seq"],
                    }
                )
                frames.append(opened)
            tab_c.send_json(
                {
                    "type": "open",
                    "streamId": "st9",
                    "sessionId": session_id,
                    "afterSeq": 0,
                }
            )
            assert tab_c.receive_json()["type"] == "open"
            stray: dict = {}

            def read_c() -> None:
                try:
                    stray["frame"] = tab_c.receive_json()
                except Exception:
                    pass

            reader = threading.Thread(target=read_c, daemon=True)
            reader.start()

            cleared = harness.clear_pending_asks(record.id)
            assert cleared == 1
            item_a = tab_a.receive_json()
            item_b = tab_b.receive_json()
            assert item_a["type"] == "item"
            assert item_b["type"] == "item"
            assert item_a["seq"] == item_b["seq"]
            keys_a = [(p["key"], p["value"]) for p in item_a["patches"]]
            keys_b = [(p["key"], p["value"]) for p in item_b["patches"]]
            assert keys_a == keys_b
            assert any(
                patch["key"] == "pendingAsk" and patch["value"] is None
                for patch in item_a["patches"]
            )

            reader.join(timeout=0.5)
            assert reader.is_alive() or "frame" not in stray
            assert "frame" not in stray
    harness.close()
