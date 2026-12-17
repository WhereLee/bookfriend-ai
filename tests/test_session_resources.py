from __future__ import annotations

import json
import threading
import time

import pytest

from quota_helpers import make_runtime
from v1_04_helpers import text_script
from v1_08_helpers import gated_text

from bookfriend.harness.api import (
    HarnessSessionService,
    ServiceError,
)
from bookfriend.harness.session import Session, SessionHeader
from bookfriend.harness.subagent import SubagentActivationSpec


def _harness(
    tmp_path,
    monkeypatch,
    *,
    runtimes: int = 4,
    reads: int = 4,
    scripts: list | None = None,
):
    monkeypatch.setenv("BOOKFRIEND_MAX_CACHED_RUNTIMES", str(runtimes))
    monkeypatch.setenv("BOOKFRIEND_MAX_CACHED_READS", str(reads))
    if scripts is None:
        scripts = [text_script("答") for _ in range(64)]
    return make_runtime(tmp_path, scripts, None)


def _table_keys(harness) -> dict[str, set[str]]:
    service = harness.service
    return {
        "runtimes": set(harness._runtimes),
        "reads": set(harness._read_handles),
        "runtime_used": set(harness._runtime_last_used),
        "read_used": set(harness._read_last_used),
        "users": set(harness._session_users),
        "books": set(harness._session_books),
        "models": set(harness._session_models),
        "sessions": set(service._sessions),
        "listeners": set(service._session_listeners),
        "fold": set(service._fold_cache),
        "epochs": set(service._cache_epochs),
        "interests": set(service._interests),
    }


def _assert_cache_invariants(harness, *, runtimes: int, reads: int) -> None:
    keys = _table_keys(harness)
    assert len(keys["runtimes"]) <= runtimes
    assert len(keys["reads"]) <= reads
    assert keys["runtime_used"] <= keys["runtimes"]
    assert keys["read_used"] <= keys["reads"]
    assert keys["sessions"] <= keys["runtimes"] | keys["reads"]
    assert keys["listeners"] <= keys["sessions"]
    assert keys["epochs"] == keys["sessions"]
    assert keys["fold"] <= keys["sessions"]


def test_snapshot_burst_keeps_read_cache_and_service_bounded(
    tmp_path, monkeypatch
):
    harness, record, _adapter = _harness(
        tmp_path, monkeypatch, runtimes=3, reads=3
    )
    try:
        sids = [
            harness.create_session(record.id, f"s{i}")["id"]
            for i in range(10)
        ]
        for sid in sids:
            snapshot = harness.service.snapshot(sid)
            assert snapshot["seq"] >= 0
            _assert_cache_invariants(harness, runtimes=3, reads=3)
    finally:
        harness.close()
    assert harness.service.session_ids() == ()


def test_open_runtime_burst_keeps_runtime_cache_bounded(tmp_path, monkeypatch):
    harness, record, _adapter = _harness(
        tmp_path, monkeypatch, runtimes=2, reads=3
    )
    try:
        sids = [
            harness.create_session(record.id, f"s{i}")["id"]
            for i in range(8)
        ]
        for sid in sids:
            runtime = harness.open_runtime(sid)
            assert runtime is harness._runtimes.get(sid)
            _assert_cache_invariants(harness, runtimes=2, reads=3)
    finally:
        harness.close()


def test_delete_session_cleans_registries_and_persisted_model_choice(
    tmp_path, monkeypatch
):
    harness, record, _adapter = _harness(tmp_path, monkeypatch)
    try:
        first = harness.create_session(record.id, "first")["id"]
        second = harness.create_session(record.id, "second")["id"]
        harness._providers["mimo"] = object()
        runtime = harness.open_runtime(first)
        harness.submit(
            first, "第一个问题", client_message_id="msg-first", user_id=11
        )
        runtime._agent.when_idle()
        harness._set_session_model("mimo-flash", first)
        other_runtime = harness.open_runtime(second)
        harness.submit(
            second, "第二个问题", client_message_id="msg-second", user_id=22
        )
        other_runtime._agent.when_idle()

        assert first in harness._session_models
        assert first in harness._session_books
        assert second in harness._session_users
        assert first in harness.service.session_ids()
        settings_path = tmp_path / "data" / "settings.json"
        saved_before = json.loads(settings_path.read_text(encoding="utf-8"))
        assert first in saved_before.get("sessionModels", {})

        assert harness.delete_session(first) is True
        keys = _table_keys(harness)
        for name in (
            "runtimes",
            "reads",
            "runtime_used",
            "read_used",
            "users",
            "books",
            "models",
            "sessions",
            "listeners",
            "fold",
            "epochs",
            "interests",
        ):
            assert first not in keys[name], name
        saved_after = json.loads(settings_path.read_text(encoding="utf-8"))
        assert first not in saved_after.get("sessionModels", {})
        assert second in harness.service.session_ids()

        assert harness.delete_session(second) is True
        keys = _table_keys(harness)
        for name in ("runtimes", "reads", "users", "books", "models", "sessions"):
            assert keys[name] == set(), name
        assert harness.service.session_ids() == ()
    finally:
        harness.close()


def test_model_switches_clean_last_used_and_session_users(tmp_path, monkeypatch):
    harness, record, _adapter = _harness(tmp_path, monkeypatch)
    try:
        sids = [
            harness.create_session(record.id, f"s{i}")["id"]
            for i in range(3)
        ]
        harness._providers["mimo"] = object()
        for index, sid in enumerate(sids):
            runtime = harness.open_runtime(sid)
            harness.submit(
                sid,
                f"问{index}",
                client_message_id=f"msg-{index}",
                user_id=100 + index,
            )
            runtime._agent.when_idle()
        assert set(harness._session_users) == set(sids)
        assert set(harness._runtime_last_used) == set(harness._runtimes)

        harness.set_model("mimo-flash")
        assert harness._runtimes == {}
        assert harness._runtime_last_used == {}
        assert harness._session_users == {}
        assert set(harness._read_last_used) <= set(harness._read_handles)
        assert set(harness.service._sessions) == set(harness._read_handles)
        assert set(harness.service._cache_epochs) == set(
            harness.service._sessions
        )

        harness._set_session_model("mimo-flash", sids[0])
        assert sids[0] not in harness._session_users
        assert set(harness._runtime_last_used) <= set(harness._runtimes)
        assert set(harness._read_last_used) <= set(harness._read_handles)
        assert set(harness._session_models) == {sids[0]}
    finally:
        harness.close()


def test_close_clears_session_tables_and_service_state(tmp_path, monkeypatch):
    harness, record, _adapter = _harness(tmp_path, monkeypatch)
    try:
        first = harness.create_session(record.id, "first")["id"]
        second = harness.create_session(record.id, "second")["id"]
        harness._providers["mimo"] = object()
        runtime = harness.open_runtime(first)
        harness.submit(
            first, "问", client_message_id="msg-close", user_id=7
        )
        runtime._agent.when_idle()
        harness._set_session_model("mimo-flash", second)
        harness.service.snapshot(second)
        release = harness.service.retain_session(first)
        assert harness.service.is_retained(first)
    finally:
        harness.close()
    assert harness._runtimes == {}
    assert harness._read_handles == {}
    assert harness._runtime_last_used == {}
    assert harness._read_last_used == {}
    assert harness._session_users == {}
    assert harness._session_books == {}
    assert harness._books == {}
    assert harness._session_models == {second: "mimo-flash"}
    assert not hasattr(harness, "_session_locks")
    assert len(harness._session_stripes) == harness._session_stripe_count
    assert harness.service._sessions == {}
    assert harness.service._session_listeners == {}
    assert harness.service._fold_cache == {}
    assert harness.service._cache_epochs == {}
    assert harness.service._interests == {}
    assert harness.service._loader is None
    assert harness.service.session_ids() == ()
    with pytest.raises(ServiceError):
        harness.service.session(first)
    release()


def test_striped_session_locks_are_fixed_and_do_not_take_global_lock(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("BOOKFRIEND_SESSION_LOCK_STRIPES", "8")
    harness, _record, _adapter = _harness(tmp_path, monkeypatch)
    try:
        assert not hasattr(harness, "_session_locks")
        assert len(harness._session_stripes) == 8
        assert set(
            id(harness._session_lock(f"s{i}")) for i in range(64)
        ) == {id(lock) for lock in harness._session_stripes}
        assert harness._session_lock("same") is harness._session_lock("same")

        held = threading.Event()
        release = threading.Event()

        def holder() -> None:
            with harness._lock:
                held.set()
                release.wait(2.0)

        worker = threading.Thread(target=holder, daemon=True)
        worker.start()
        assert held.wait(2.0)
        started = time.monotonic()
        try:
            with harness._session_lock("any"):
                pass
        finally:
            release.set()
            worker.join(5.0)
        assert time.monotonic() - started < 0.5
        assert not worker.is_alive()
    finally:
        harness.close()


def test_bootstrap_prunes_tombstoned_session_residue(tmp_path, monkeypatch):
    harness, record, _adapter = _harness(tmp_path, monkeypatch)
    try:
        session_id = harness.create_session(record.id, "stale")["id"]
        harness._providers["mimo"] = object()
        harness._set_session_model("mimo-flash", session_id)
        harness.book_sessions(record.id)
        settings_path = tmp_path / "data" / "settings.json"
        assert session_id in json.loads(
            settings_path.read_text(encoding="utf-8")
        ).get("sessionModels", {})
    finally:
        harness.close()

    harness.persistence.path(session_id).unlink(missing_ok=True)
    harness._tombstone_path(session_id).write_text(
        json.dumps({"deletedAt": 1}) + "\n", encoding="utf-8"
    )
    restarted, _record, _adapter = _harness(tmp_path, monkeypatch)
    try:
        assert session_id in restarted._session_models
        assert session_id in restarted._session_books
        restarted.bootstrap()
        assert session_id not in restarted._session_models
        assert session_id not in restarted._session_books
        saved = json.loads(settings_path.read_text(encoding="utf-8"))
        assert session_id not in saved.get("sessionModels", {})
        assert restarted.service.session_ids() == ()
    finally:
        restarted.close()


def test_subagent_child_session_unregistered_after_settle_and_parent_close(
    tmp_path, monkeypatch
):
    gate = threading.Event()
    harness, record, _adapter = _harness(
        tmp_path, monkeypatch, scripts=[gated_text(gate, "child answer")]
    )
    try:
        session_id = harness.create_session(record.id, "root")["id"]
        runtime = harness.open_runtime(session_id)
        activation = runtime._subagents.start_activation(
            SubagentActivationSpec(
                label="child",
                prompt=({"type": "text", "text": "task"},),
                parent=runtime._agent,
                delivery="caller",
                name="child",
            )
        )
        child_id = activation.child_id
        assert child_id in harness.service.session_ids()
        assert child_id in harness.service._session_listeners
        assert session_id in harness.service.session_ids()
        gate.set()
        result = activation.wait(timeout=10)
        assert result.stop_reason == "completed"

        assert child_id not in harness.service.session_ids()
        assert child_id not in harness.service._session_listeners
        assert child_id not in harness.service._fold_cache
        assert child_id not in harness.service._cache_epochs
        assert harness.service._interests.get(child_id, 0) == 0
        assert session_id in harness.service.session_ids()

        handle = harness.persistence.open(child_id, access="read")
        try:
            events = list(handle.session.events)
        finally:
            handle.close()
        assert events[-1].type == "subagent/end"
        assert events[-1].data["stopReason"] == "completed"

        harness.close()
        assert harness.service._sessions == {}
        assert harness.service._session_listeners == {}
        assert harness.service._interests == {}
        assert harness.service._cache_epochs == {}
        assert harness.service._fold_cache == {}
    finally:
        gate.set()
        harness.close()


def test_long_run_churn_keeps_session_registries_bounded(
    tmp_path, monkeypatch
):
    harness, record, _adapter = _harness(
        tmp_path,
        monkeypatch,
        runtimes=2,
        reads=2,
        scripts=[text_script("答") for _ in range(30)],
    )
    try:
        for index in range(20):
            session_id = harness.create_session(
                record.id, f"s{index}"
            )["id"]
            runtime = harness.open_runtime(session_id)
            harness.submit(
                session_id,
                f"问{index}",
                client_message_id=f"msg-{index}",
                user_id=7,
            )
            runtime._agent.when_idle()
            assert len(harness._runtimes) <= 2
            assert len(harness._read_handles) <= 2
            assert len(harness._session_users) <= 2
            _assert_cache_invariants(harness, runtimes=2, reads=2)
            assert harness.delete_session(session_id) is True
            keys = _table_keys(harness)
            for name in (
                "runtimes",
                "reads",
                "runtime_used",
                "read_used",
                "users",
                "books",
                "models",
                "sessions",
                "listeners",
                "fold",
                "epochs",
                "interests",
            ):
                assert session_id not in keys[name], name
            assert keys["users"] == set()
            assert keys["models"] == set()
            assert keys["sessions"] == keys["runtimes"] | keys["reads"]
    finally:
        harness.close()


def test_concurrent_snapshot_create_delete_evict_stays_consistent(
    tmp_path, monkeypatch
):
    harness, record, _adapter = _harness(
        tmp_path,
        monkeypatch,
        runtimes=2,
        reads=2,
        scripts=[text_script("答") for _ in range(64)],
    )
    errors: list[BaseException] = []
    try:
        base = [
            harness.create_session(record.id, f"base{i}")["id"]
            for i in range(5)
        ]
        barrier = threading.Barrier(4)

        def reader() -> None:
            barrier.wait()
            for index in range(30):
                session_id = base[index % len(base)]
                try:
                    harness.service.snapshot(session_id)
                except ServiceError:
                    pass
                except BaseException as error:
                    errors.append(error)

        def deleter() -> None:
            barrier.wait()
            for session_id in base:
                try:
                    harness.delete_session(session_id)
                except BaseException as error:
                    errors.append(error)

        def creator() -> None:
            barrier.wait()
            for index in range(15):
                try:
                    harness.create_session(record.id, f"new{index}")
                except BaseException as error:
                    errors.append(error)

        def evictor() -> None:
            barrier.wait()
            for _ in range(20):
                try:
                    harness._evict_caches()
                except BaseException as error:
                    errors.append(error)

        threads = [
            threading.Thread(target=target, daemon=True)
            for target in (reader, deleter, creator, evictor)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10.0)
        assert not any(thread.is_alive() for thread in threads)
        assert errors == []
        harness._evict_caches()
        _assert_cache_invariants(harness, runtimes=2, reads=2)
    finally:
        harness.close()


def test_service_unregister_drops_cache_epoch_and_close_clears_state():
    service = HarnessSessionService()
    session = Session(SessionHeader(id="s1", created_at=0))
    session.append("turn/start", {"turn": 1})
    service.register(session)
    assert service._cache_epochs == {"s1": 1}
    service.snapshot("s1")
    assert "s1" in service._fold_cache

    service.unregister("s1")
    assert service._cache_epochs == {}
    assert service._fold_cache == {}
    assert service._sessions == {}
    assert service._session_listeners == {}

    service.register(session)
    assert service._cache_epochs["s1"] > 1
    release = service.retain_session("s1")
    assert service.is_retained("s1")
    service.close()
    assert service._sessions == {}
    assert service._session_listeners == {}
    assert service._fold_cache == {}
    assert service._cache_epochs == {}
    assert service._interests == {}
    assert service._loader is None
    release()


def test_unregister_can_skip_listener_notification():
    service = HarnessSessionService()
    session = Session(SessionHeader(id="s1", created_at=0))
    service.register(session)
    seen: list[str] = []
    service.subscribe(seen.append)
    service.unregister("s1", notify=False)
    assert seen == []
    service.register(session)
    seen.clear()
    service.unregister("s1")
    assert seen == ["s1"]
