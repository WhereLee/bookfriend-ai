from __future__ import annotations

import threading
import time

from quota_helpers import make_runtime
from v1_04_helpers import text_script, tool_script
from v1_08_helpers import wait_until


def blocking_script(started: threading.Event):
    def script(options):
        started.set()
        while not options.cancel.cancelled:
            time.sleep(0.01)
        return
        yield

    return script


def child_id_of(events) -> str:
    for event in events:
        if event.type == "subagent/catalog":
            return str(event.data["childId"])
    raise AssertionError("no subagent catalog entry found")


def read_child_events(harness, child_id: str):
    handle = harness.persistence.open(child_id, access="read")
    try:
        return list(handle.session.events)
    finally:
        handle.close()


def test_research_enabled_default_off_controls_tool_filter(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("BOOKFRIEND_ENABLE_RESEARCH", raising=False)
    monkeypatch.setenv("BOOKFRIEND_ENABLE_WEB_SEARCH", "on")
    harness, _record, _adapter = make_runtime(tmp_path / "off", [], None)
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        names = [tool.name for tool in runtime.tools.get_all()]
        assert "research" in names
        options = runtime._options()
        assert options.tool_filter is not None
        assert "research" not in options.tool_filter
        assert "web_search" in options.tool_filter
    finally:
        harness.close()

    monkeypatch.setenv("BOOKFRIEND_ENABLE_RESEARCH", "on")
    harness, _record, _adapter = make_runtime(tmp_path / "on", [], None)
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        assert runtime._options().tool_filter is None
    finally:
        harness.close()


def test_parent_cancel_stops_research_child_and_releases_slot(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("BOOKFRIEND_ENABLE_RESEARCH", "on")
    monkeypatch.delenv("BOOKFRIEND_RESEARCH_TIMEOUT_S", raising=False)
    child_started = threading.Event()
    harness, _record, adapter = make_runtime(
        tmp_path,
        [
            tool_script("call-1", "research", '{"question":"梳理第三到五章"}'),
            blocking_script(child_started),
        ],
        None,
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(session_id, "帮我研究一下")
        assert child_started.wait(5)
        wait_until(
            lambda: runtime._subagents is not None
            and runtime._subagents.active_total() == 1,
            label="research child active",
        )
        at = time.monotonic()
        assert harness.cancel(session_id) is True
        wait_until(lambda: not runtime.busy, label="runtime busy released")
        elapsed = time.monotonic() - at
        assert elapsed < 2.5
        wait_until(
            lambda: runtime._subagents is not None
            and runtime._subagents.active_total() == 0,
            label="research slot released",
        )
        parent_events = list(runtime.session.events)
        assert any(
            event.type == "turn/end"
            and event.data.get("reason", {}).get("kind") == "aborted"
            for event in parent_events
        )
        child_events = read_child_events(harness, child_id_of(parent_events))
        end = next(
            event for event in reversed(child_events) if event.type == "subagent/end"
        )
        assert end.data["stopReason"] == "aborted"
    finally:
        harness.close()


def test_research_tool_timeout_cancels_child_and_turn_continues(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("BOOKFRIEND_ENABLE_RESEARCH", "on")
    monkeypatch.setenv("BOOKFRIEND_RESEARCH_TIMEOUT_S", "0.25")
    child_started = threading.Event()
    harness, _record, adapter = make_runtime(
        tmp_path,
        [
            tool_script("call-1", "research", '{"question":"q"}'),
            blocking_script(child_started),
            text_script("父 Agent 继续回答"),
        ],
        None,
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        at = time.monotonic()
        harness.submit(session_id, "研究一下")
        assert child_started.wait(5)
        wait_until(lambda: not runtime.busy, label="turn settled after tool timeout")
        elapsed = time.monotonic() - at
        assert elapsed < 4.0
        wait_until(
            lambda: runtime._subagents is not None
            and runtime._subagents.active_total() == 0,
            label="research slot released",
        )
        parent_events = list(runtime.session.events)
        assert any(event.type == "turn/end" for event in parent_events)
        assert any(
            event.type == "tool/result"
            and event.data.get("error", {}).get("code") == "TOOL_TIMEOUT"
            for event in parent_events
        )
        child_events = read_child_events(harness, child_id_of(parent_events))
        end = next(
            event for event in reversed(child_events) if event.type == "subagent/end"
        )
        assert end.data["stopReason"] == "aborted"
        assert len(adapter.calls) >= 3
    finally:
        harness.close()
