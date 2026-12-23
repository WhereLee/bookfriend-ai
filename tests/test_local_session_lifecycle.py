from __future__ import annotations

import threading
import time
from pathlib import Path

from fastapi.testclient import TestClient

from bookfriend.harness.session.types import SessionNotFoundError
from bookfriend.local.config import LocalSettings
from bookfriend.local.errors import LocalError
from bookfriend.local.server import create_app

from support.local import make_runtime, wait_view
from support.scripted import text_script, user_text

BASE = "http://127.0.0.1:8000"


def test_delete_waits_for_inflight_lease_and_rejects_new_access(tmp_path: Path) -> None:
    runtime, _adapter = make_runtime(tmp_path, compact_enabled=True)
    entered = threading.Event()
    release = threading.Event()
    delete_done = threading.Event()
    errors: list[BaseException] = []
    results: list[object] = []
    try:
        session_id = runtime.create_session()["id"]
        state = runtime._states[session_id]
        assert state.agent is not None

        def blocking_compact() -> None:
            entered.set()
            assert release.wait(5.0)
            return None

        state.agent.compact_now = blocking_compact

        def run_compact() -> None:
            try:
                results.append(runtime.compact(session_id))
            except BaseException as exc:
                errors.append(exc)

        def run_delete() -> None:
            try:
                runtime.delete_session(session_id)
            except BaseException as exc:
                errors.append(exc)
            finally:
                delete_done.set()

        compact_thread = threading.Thread(target=run_compact, daemon=True)
        compact_thread.start()
        assert entered.wait(5.0)
        delete_thread = threading.Thread(target=run_delete, daemon=True)
        delete_thread.start()
        time.sleep(0.15)
        assert not delete_done.is_set() and delete_thread.is_alive()
        try:
            runtime.get_session(session_id)
        except SessionNotFoundError:
            pass
        else:
            raise AssertionError("deleting session accepted a new lease")
        release.set()
        compact_thread.join(5.0)
        delete_thread.join(5.0)
        assert not compact_thread.is_alive() and not delete_thread.is_alive()
        assert errors == []
        assert results == [{"compacted": False, "sessionId": session_id}]
        assert session_id not in runtime._states
        assert session_id not in runtime._deleting
        assert not runtime.persistence.path(session_id).is_file()
    finally:
        release.set()
        runtime.close()


def test_idle_session_eviction_reloads_equivalent_view(tmp_path: Path) -> None:
    runtime, _adapter = make_runtime(
        tmp_path, [text_script("first answer")], session_max_loaded=1,
        session_idle_unload_s=0.0,
    )
    try:
        first_id = runtime.create_session()["id"]
        runtime.submit(first_id, "first question")
        first_view = wait_view(
            runtime, first_id,
            lambda item: item["status"] == "idle"
            and any(m.get("role") == "assistant" for m in item["messages"]),
        )
        second_id = runtime.create_session()["id"]
        assert first_id not in runtime._states
        assert second_id in runtime._states
        assert runtime.persistence.path(first_id).is_file()
        reloaded = runtime.get_session(first_id)
        assert reloaded["title"] == first_view["title"]
        assert reloaded["eventCount"] == first_view["eventCount"]
        assert reloaded["messages"] == first_view["messages"]
        assert reloaded["needsResume"] is False
    finally:
        runtime.close()


def test_eviction_skips_subscribed_or_pending_sessions(tmp_path: Path) -> None:
    runtime, _adapter = make_runtime(
        tmp_path, session_max_loaded=1, session_idle_unload_s=0.0,
    )
    try:
        first_id = runtime.create_session()["id"]
        _queue, unsubscribe = runtime.subscribe(first_id)
        try:
            runtime.create_session()
            assert first_id in runtime._states
        finally:
            unsubscribe()
        runtime.get_session(first_id)
        runtime.create_session()
        assert first_id not in runtime._states

        pinned_id = runtime.create_session()["id"]
        state = runtime._states[pinned_id]
        assert state.agent is not None
        state.agent.inject(user_text("queued"))
        runtime.create_session()
        assert pinned_id in runtime._states
    finally:
        runtime.close()


def test_lightweight_endpoints_do_not_load_or_create_slots(tmp_path: Path) -> None:
    runtime, _adapter = make_runtime(
        tmp_path, session_max_loaded=1, session_idle_unload_s=0.0,
        jobs_enabled=True, subagents_enabled=False,
    )
    try:
        first_id = runtime.create_session()["id"]
        runtime.create_session()
        assert first_id not in runtime._states
        try:
            runtime.resolve_approval(first_id, "apr_missing", "allow")
        except LocalError as exc:
            assert exc.code == "APPROVAL_NOT_PENDING"
        else:
            raise AssertionError("missing approval resolved")
        assert first_id not in runtime._states
        with TestClient(create_app(runtime), base_url=BASE) as client:
            jobs = client.get(f"/api/sessions/{first_id}/jobs")
            assert jobs.status_code == 200
            subagents = client.get(f"/api/sessions/{first_id}/subagents")
            assert subagents.status_code == 200
            approval = client.post(
                f"/api/sessions/{first_id}/approvals/apr_missing",
                json={"decision": "allow"},
            )
            assert approval.status_code == 409
            assert approval.json()["error"]["code"] == "APPROVAL_NOT_PENDING"
            assert first_id not in runtime._states
            missing = client.get("/api/sessions/missing-session/jobs")
            assert missing.status_code == 404
            assert missing.json()["error"]["code"] == "SESSION_NOT_FOUND"
        assert first_id not in runtime._states
    finally:
        runtime.close()


def test_session_unload_settings_validate_and_env_example() -> None:
    settings = LocalSettings.from_env({})
    assert settings.session_max_loaded == 16
    assert settings.session_idle_unload_s == 1800.0
    overridden = LocalSettings.from_env(
        {
            "HARNESS_SESSION_MAX_LOADED": "0",
            "HARNESS_SESSION_IDLE_UNLOAD_S": "0",
        }
    )
    assert (overridden.session_max_loaded, overridden.session_idle_unload_s) == (0, 0.0)
    for bad in (
        {"HARNESS_SESSION_MAX_LOADED": "-1"},
        {"HARNESS_SESSION_IDLE_UNLOAD_S": "-1"},
        {"HARNESS_SESSION_IDLE_UNLOAD_S": "nan"},
    ):
        try:
            LocalSettings.from_env(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid settings accepted: {bad}")
    example = (
        Path(__file__).resolve().parents[1] / ".env.example"
    ).read_text(encoding="utf-8")
    assert "HARNESS_SESSION_MAX_LOADED=16" in example
    assert "HARNESS_SESSION_IDLE_UNLOAD_S=1800" in example
