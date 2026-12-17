from __future__ import annotations

from a5_journal_helpers import create_session, make_data_env, user_message
from quota_helpers import FakeQuotaClient, make_runtime

from bookfriend.harness import open_turn_closers


def test_bootstrap_repairs_crashed_open_turns_and_is_idempotent(tmp_path) -> None:
    record, harness = make_data_env(tmp_path)
    try:
        handle = create_session(harness, record, "sess-crashed")
        handle.session.append("turn/start", {"turn": 1, "turn_id": "t1"})
        handle.session.append("user/message", user_message("问", "u1"))
        handle.session.append("step/start", {"turn": 1, "step": 1})
        handle.close()
        result = harness.bootstrap()
        assert result["repaired_open_turns"] == 1
        read = harness.persistence.open("sess-crashed", access="read")
        try:
            events = list(read.read())
        finally:
            read.close()
        assert open_turn_closers(events) == []
        assert any(event.type == "turn/end" for event in events)
        second = harness.bootstrap()
        assert second["repaired_open_turns"] == 0
    finally:
        harness.close()


def test_runtime_subagent_wake_gate_respects_quota(tmp_path, monkeypatch) -> None:
    harness, record, _adapter = make_runtime(
        tmp_path / "quota-off", [], None
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        assert runtime._allow_subagent_wake(None) is True
        runtime.close()
        assert runtime._allow_subagent_wake(None) is False
    finally:
        harness.close()

    quota_harness, _record, _adapter = make_runtime(
        tmp_path / "quota-on", [], FakeQuotaClient()
    )
    try:
        session_id = quota_harness.create_session("book-1")["id"]
        runtime = quota_harness.open_runtime(session_id)
        assert runtime._allow_subagent_wake(None) is False
    finally:
        quota_harness.close()
