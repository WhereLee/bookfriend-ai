from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable, Sequence

from fastapi.testclient import TestClient

from bookfriend.harness.llm import (
    Error,
    FinishChunk,
    LlmFailure,
    LlmRuntime,
    RetryPolicy,
    Route,
    RoutePlan,
    TextDelta,
)
from bookfriend.harness.session import JsonlSessionPersistence, SessionHeader

from bookfriend.local.config import LocalSettings, ModelEndpoint
from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.server import create_app

from v1_04_helpers import ScriptedAdapter, text_script


def _settings(tmp_path: Path, **overrides) -> LocalSettings:
    values = {
        "data_dir": tmp_path,
        "primary": ModelEndpoint(
            provider="p",
            model="m",
            base_url="http://test.invalid",
            api_key="test-key",
            context_window=200_000,
            max_output_tokens=1024,
            max_retries=0,
            timeout_max_retries=0,
        ),
        "compact_enabled": True,
        "compact_retain_ratio": 0.0,
        "compact_summary_max_tokens": 256,
        "jobs_enabled": False,
        "subagents_enabled": False,
    }
    values.update(overrides)
    return LocalSettings(**values)


def _runtime(
    tmp_path: Path,
    scripts: Sequence[object],
    **overrides,
) -> tuple[LocalRuntime, ScriptedAdapter]:
    adapter = ScriptedAdapter(
        scripts, policy=RetryPolicy(max_retries=0, timeout_max_retries=0)
    )
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    runtime = LocalRuntime(
        _settings(tmp_path, **overrides),
        llm=llm,
        route_plan=RoutePlan(routes=(Route("p", "m"),)),
    )
    return runtime, adapter


def _wait_for(
    runtime: LocalRuntime,
    session_id: str,
    predicate: Callable[[dict], bool],
    *,
    timeout: float = 5.0,
) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        last = runtime.get_session(session_id)
        if predicate(last):
            return last
        time.sleep(0.01)
    raise AssertionError(f"timed out: {last}")


def test_create_session_build_failure_rolls_back_file_and_lease(
    tmp_path: Path, monkeypatch
) -> None:
    runtime, _adapter = _runtime(tmp_path, [])
    original = runtime._build_state

    def broken(_handle):
        raise RuntimeError("build failed")

    monkeypatch.setattr(runtime, "_build_state", broken)
    try:
        try:
            runtime.create_session("bad")
        except RuntimeError as exc:
            assert "build failed" in str(exc)
        else:
            raise AssertionError("create should fail")
        assert runtime.list_sessions() == []
        assert list((tmp_path / "sessions").glob("*.jsonl")) == []
    finally:
        monkeypatch.setattr(runtime, "_build_state", original)
    created = runtime.create_session("good")
    assert created["title"] == "good"
    runtime.close()


def test_get_session_build_failure_releases_handle(
    tmp_path: Path, monkeypatch
) -> None:
    persistence = JsonlSessionPersistence(tmp_path / "sessions")
    handle = persistence.create(SessionHeader(id="s1", created_at=0))
    handle.close()
    runtime, _adapter = _runtime(tmp_path, [])
    original = runtime._build_state
    called = {"count": 0}

    def broken(_handle):
        called["count"] += 1
        raise RuntimeError("build failed")

    monkeypatch.setattr(runtime, "_build_state", broken)
    try:
        try:
            runtime.get_session("s1")
        except RuntimeError:
            pass
        else:
            raise AssertionError("get should fail")
        assert called["count"] == 1
        # A second attempt must reach build again rather than fail on the lease.
        try:
            runtime.get_session("s1")
        except RuntimeError:
            pass
        assert called["count"] == 2
    finally:
        monkeypatch.setattr(runtime, "_build_state", original)
    assert runtime.get_session("s1")["id"] == "s1"
    runtime.close()


def test_compact_disabled_and_running_map_to_conflict_codes(
    tmp_path: Path,
) -> None:
    runtime, _adapter = _runtime(tmp_path, [], compact_enabled=False)
    app = create_app(runtime)
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        session_id = client.post("/api/sessions", json={}).json()["id"]
        response = client.post(f"/api/sessions/{session_id}/compact")
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "COMPACTION_DISABLED"
    runtime.close()

    started = threading.Event()

    def slow(_options):
        yield TextDelta(index=0, text="partial")
        started.set()
        _options.cancel.wait(2.0)

    runtime, _adapter = _runtime(tmp_path / "running", [slow])
    app = create_app(runtime)
    try:
        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            client.post(
                f"/api/sessions/{session_id}/messages", json={"text": "hello"}
            )
            assert started.wait(2.0)
            response = client.post(f"/api/sessions/{session_id}/compact")
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "AGENT_BUSY"
            assert client.post(f"/api/sessions/{session_id}/cancel").json() == {
                "cancelled": True
            }
            _wait_for(
                runtime,
                session_id,
                lambda item: item["status"] == "idle",
            )
    finally:
        runtime.close()


def test_compact_summary_failure_returns_structured_502(tmp_path: Path) -> None:
    runtime, _adapter = _runtime(
        tmp_path,
        [
            text_script("draft answer"),
            [FinishChunk(Error(LlmFailure(message="summary down", code="SERVER")))],
        ],
    )
    app = create_app(runtime)
    try:
        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            response = client.post(
                f"/api/sessions/{session_id}/messages",
                json={"text": "a question " + "material " * 300},
            )
            assert response.status_code == 202
            _wait_for(
                runtime,
                session_id,
                lambda item: item["status"] == "idle"
                and any(
                    message.get("role") == "assistant"
                    for message in item["messages"]
                ),
            )
            compact = client.post(f"/api/sessions/{session_id}/compact")
            assert compact.status_code == 502
            assert compact.json()["error"]["code"] == "COMPACTION_SUMMARY_FAILED"
            view = client.get(f"/api/sessions/{session_id}").json()
            assert "draft answer" in view["messages"][-1]["content"][0]["text"]
    finally:
        runtime.close()


def test_delete_during_compact_waits_for_maintenance(tmp_path: Path) -> None:
    started = threading.Event()

    def slow_summary(_options):
        started.set()
        _options.cancel.wait(2.0)
        yield FinishChunk(Error(LlmFailure(message="cancelled", code="SERVER")))

    runtime, _adapter = _runtime(
        tmp_path,
        [text_script("draft answer"), slow_summary],
    )
    session_id = runtime.create_session()["id"]
    runtime.submit(session_id, "question " + "material " * 300)
    _wait_for(
        runtime,
        session_id,
        lambda item: item["status"] == "idle"
        and any(
            message.get("role") == "assistant" for message in item["messages"]
        ),
    )
    failures: list[BaseException] = []

    def run_compact() -> None:
        try:
            runtime.compact(session_id)
        except BaseException as exc:
            failures.append(exc)

    worker = threading.Thread(target=run_compact)
    worker.start()
    assert started.wait(2.0)
    assert runtime.delete_session(session_id) is True
    worker.join(5.0)
    assert not worker.is_alive()
    assert failures
    assert not (tmp_path / "sessions" / f"{session_id}.jsonl").exists()
    runtime.close()


def test_compact_can_be_cancelled(tmp_path: Path) -> None:
    started = threading.Event()

    def slow_summary(_options):
        started.set()
        _options.cancel.wait(2.0)
        yield FinishChunk(Error(LlmFailure(message="cancelled", code="SERVER")))

    runtime, _adapter = _runtime(
        tmp_path,
        [text_script("draft answer"), slow_summary],
    )
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "question " + "material " * 300)
        _wait_for(
            runtime,
            session_id,
            lambda item: item["status"] == "idle"
            and any(
                message.get("role") == "assistant"
                for message in item["messages"]
            ),
        )
        failures: list[BaseException] = []

        def run_compact() -> None:
            try:
                runtime.compact(session_id)
            except BaseException as exc:
                failures.append(exc)

        worker = threading.Thread(target=run_compact)
        worker.start()
        assert started.wait(2.0)
        assert runtime.cancel(session_id) is True
        worker.join(5.0)
        assert not worker.is_alive()
        assert failures
        assert getattr(failures[0], "code", None) == "COMPACTION_CANCELLED"
        view = runtime.get_session(session_id)
        assert view["status"] == "idle"
        assert view["busy"] is False
        assert runtime.delete_session(session_id) is True
    finally:
        runtime.close()
