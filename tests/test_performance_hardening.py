from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from quota_helpers import FakeQuotaClient, make_runtime
from v1_04_helpers import text_script

from bookfriend.app.compose import compose_app
from bookfriend.app.runtime import AdmissionBusy, ProductionHarness, SessionBusy
from bookfriend.app.routes import create_production_router
from bookfriend.harness.api.fastapi import create_app
from bookfriend.harness.llm import (
    BlockStart,
    FinishChunk,
    Stop,
    TextDelta,
    TokenUsage,
    UsageChunk,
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
        id="book-1", title="性能测试书", corpus_fingerprint="fp-1"
    ).bind(tmp_path / "library" / "book-1")
    record.sessions_dir.mkdir(parents=True, exist_ok=True)
    return ProductionHarness(StubLibrary(record), data_root=tmp_path / "data"), record


def seed_turn(harness: ProductionHarness, session_id: str, text: str = "问") -> None:
    handle = harness.persistence.open(session_id, access="write")
    try:
        handle.session.append("turn/start", {"turn": 1})
        handle.session.append(
            "user/message",
            {
                "id": "u1",
                "role": "user",
                "content": [{"type": "text", "text": text}],
            },
        )
        handle.session.append(
            "assistant/message",
            {
                "turn": 1,
                "step": 1,
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "答"}],
                },
                "stream": [{"kind": "text", "text": "答", "time": 1}],
            },
        )
        handle.session.append(
            "turn/end", {"turn": 1, "reason": {"kind": "completed"}}
        )
        handle.session.flush()
    finally:
        handle.close()


def slow_script(started: threading.Event, release: threading.Event):
    def script(options):
        started.set()
        release.wait(5.0)
        yield BlockStart(index=0, block_type="text")
        yield TextDelta(index=0, text="慢答")
        yield UsageChunk(usage=TokenUsage(input_tokens=4, output_tokens=2))
        yield FinishChunk(Stop())

    return script


def test_bootstrap_is_lazy_and_book_sessions_uses_catalog(tmp_path, monkeypatch):
    harness, record = make_harness(tmp_path)
    first = harness.create_session(record.id, "一")["id"]
    second = harness.create_session(record.id, "二")["id"]
    seed_turn(harness, first)
    seed_turn(harness, second)
    harness.close()

    cold, cold_record = make_harness(tmp_path)
    assert cold.bootstrap()["imported"] == 0
    assert cold.service.session_ids() == ()

    rows = cold.book_sessions(cold_record.id)
    assert {row["id"] for row in rows} == {first, second}
    assert cold.service.session_ids() == ()

    original = cold.persistence.open
    opened: list[tuple[str, str]] = []

    def counting_open(session_id: str, *, access: str = "read"):
        opened.append((session_id, access))
        return original(session_id, access=access)

    monkeypatch.setattr(cold.persistence, "open", counting_open)
    rows_again = cold.book_sessions(cold_record.id)
    assert {row["id"] for row in rows_again} == {first, second}
    assert opened == []
    cold.close()


def test_cold_session_loads_on_demand_for_mux(tmp_path):
    harness, record = make_harness(tmp_path)
    session_id = harness.create_session(record.id, "冷会话")["id"]
    seed_turn(harness, session_id)
    harness.close()

    cold, _record = make_harness(tmp_path)
    cold.bootstrap()
    assert cold.service.session_ids() == ()
    app = create_app(cold.service)
    try:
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
                assert opened["snapshot"]["seq"] >= 4
    finally:
        cold.close()


def test_session_cache_evicts_lru_and_respects_retention(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOKFRIEND_MAX_CACHED_READS", "2")
    harness, record = make_harness(tmp_path)
    first = harness.create_session(record.id, "一")["id"]
    second = harness.create_session(record.id, "二")["id"]
    release_first = harness.service.retain_session(first)
    third = harness.create_session(record.id, "三")["id"]
    assert first in harness._read_handles
    assert second not in harness._read_handles
    assert third in harness._read_handles
    release_first()
    assert first in harness.service.session_ids()
    harness.close()

    monkeypatch.setenv("BOOKFRIEND_MAX_CACHED_RUNTIMES", "1")
    cold, _record = make_harness(tmp_path)
    closed: list[str] = []

    class FakeRuntime:
        busy = False

        def __init__(self, session_id: str) -> None:
            self.session_id = session_id
            self.record = SimpleNamespace(id="book-1")

        def close(self) -> None:
            closed.append(self.session_id)

    cold._runtimes["old"] = FakeRuntime("old")
    cold._runtimes["new"] = FakeRuntime("new")
    cold._evict_caches()
    assert "old" not in cold._runtimes
    assert "new" in cold._runtimes
    assert closed == ["old"]
    cold.close()


def test_quota_reserve_does_not_block_other_sessions(tmp_path):
    entered = threading.Event()
    release = threading.Event()

    class BlockingQuota(FakeQuotaClient):
        def reserve(self, **kwargs):
            entered.set()
            assert release.wait(5.0)
            return super().reserve(**kwargs)

    quota = BlockingQuota()
    harness, record, _adapter = make_runtime(
        tmp_path, [text_script("答")], quota
    )
    errors: list[BaseException] = []
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)

        def submit() -> None:
            try:
                harness.submit(
                    session_id, "问", client_message_id="msg-1", user_id=7
                )
            except BaseException as error:
                errors.append(error)

        worker = threading.Thread(target=submit)
        worker.start()
        assert entered.wait(3.0)
        started_at = time.monotonic()
        other = harness.create_session("book-1")
        assert other["bookId"] == "book-1"
        assert time.monotonic() - started_at < 0.5
        release.set()
        worker.join(5.0)
        assert not worker.is_alive()
        assert errors == []
        runtime._agent.when_idle()
    finally:
        release.set()
        harness.close()


def test_admission_limit_rejects_extra_active_turn(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOKFRIEND_MAX_ACTIVE_TURNS", "1")
    started = threading.Event()
    release = threading.Event()
    harness, record, _adapter = make_runtime(
        tmp_path, [slow_script(started, release)], FakeQuotaClient()
    )
    errors: list[BaseException] = []
    try:
        first = harness.create_session("book-1")["id"]
        second = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(first)

        def submit() -> None:
            try:
                harness.submit(
                    first, "长任务", client_message_id="msg-1", user_id=7
                )
            except BaseException as error:
                errors.append(error)

        worker = threading.Thread(target=submit)
        worker.start()
        assert started.wait(3.0)
        with pytest.raises(AdmissionBusy):
            harness.submit(second, "第二条", client_message_id="msg-2", user_id=7)
        release.set()
        worker.join(5.0)
        assert not worker.is_alive()
        assert errors == []
        runtime._agent.when_idle()
    finally:
        release.set()
        harness.close()


def test_admission_busy_maps_to_429(tmp_path):
    class BusyHarness:
        def submit(self, *args, **kwargs):
            raise AdmissionBusy("并发已满")

    app = FastAPI()
    app.include_router(create_production_router(BusyHarness()))
    client = TestClient(app)
    response = client.post("/api/harness/sessions/s1/messages", json={"text": "问"})
    assert response.status_code == 429
    assert response.headers.get("retry-after") == "2"


def test_turn_metrics_are_recorded(tmp_path):
    harness, _record, _adapter = make_runtime(
        tmp_path, [text_script("答")], FakeQuotaClient()
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(
            session_id, "问", client_message_id="msg-1", user_id=7
        )
        runtime._agent.when_idle()
        snapshot = harness.metrics.snapshot()
        assert snapshot["totals"]["turns"] == 1
        assert snapshot["recent"][-1]["session_id"] == session_id
        assert snapshot["recent"][-1]["status"] == "completed"
    finally:
        harness.close()


def test_composed_service_exposes_extension_projections(tmp_path):
    components = compose_app(tmp_path)
    try:
        keys = {
            projection.key
            for projection in components.harness.service.registry.projections
        }
        assert {"jobCatalog", "subagentCatalog", "subagentRun"} <= keys
        assert components.harness.metrics is components.metrics
    finally:
        components.harness.close()


def test_running_runtime_registers_subagent_control(tmp_path):
    harness, _record, _adapter = make_runtime(
        tmp_path, [text_script("答")], FakeQuotaClient()
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        harness.open_runtime(session_id)
        view = harness.subagent_control.list_view(session_id)
        assert view["agents"] == []
        assert view["limit"] >= 0
    finally:
        harness.close()


def test_duplicate_client_message_id_is_rejected(tmp_path):
    quota = FakeQuotaClient()
    harness, _record, _adapter = make_runtime(
        tmp_path, [text_script("一"), text_script("二")], quota
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(
            session_id, "第一次", client_message_id="msg-1", user_id=7
        )
        runtime._agent.when_idle()
        with pytest.raises(SessionBusy):
            harness.submit(
                session_id, "重复", client_message_id="msg-1", user_id=7
            )
        assert len(quota.named("reserve")) == 1
        harness.submit(
            session_id, "第二次", client_message_id="msg-2", user_id=7
        )
        runtime._agent.when_idle()
        assert len(quota.named("reserve")) == 2
    finally:
        harness.close()
