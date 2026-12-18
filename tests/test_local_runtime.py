from __future__ import annotations

import time
from pathlib import Path
from typing import Callable, Iterator, Sequence

import pytest

from bookfriend.harness.agent import AgentOptions
from bookfriend.harness.llm import (
    BlockStart,
    LlmRuntime,
    Route,
    RoutePlan,
    TextDelta,
)
from bookfriend.harness.session.types import SessionNotFoundError

from bookfriend.local.config import LocalSettings, ModelEndpoint
from bookfriend.local.runtime import LocalRuntime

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
        ),
        "compact_enabled": False,
        "jobs_enabled": False,
        "subagents_enabled": False,
    }
    values.update(overrides)
    return LocalSettings(**values)


def _runtime(
    tmp_path: Path, scripts: Sequence[object], **overrides
) -> tuple[LocalRuntime, ScriptedAdapter]:
    adapter = ScriptedAdapter(scripts)
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    plan = RoutePlan(routes=(Route("p", "m"),))
    runtime = LocalRuntime(
        _settings(tmp_path, **overrides),
        llm=llm,
        route_plan=plan,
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
    raise AssertionError(f"timed out waiting for session state: {last}")


def _has_assistant(view: dict) -> bool:
    return any(
        message.get("role") == "assistant"
        for message in view.get("messages", [])
    )


def test_turn_runs_and_session_reloads_from_disk(tmp_path: Path) -> None:
    runtime, adapter = _runtime(tmp_path, [text_script("hello local")])
    created = runtime.create_session("demo")
    session_id = created["id"]

    assert runtime.submit(session_id, "hi") == {
        "accepted": True,
        "sessionId": session_id,
    }
    view = _wait_for(
        runtime,
        session_id,
        lambda item: item["status"] == "idle" and _has_assistant(item),
    )
    assert len(adapter.calls) == 1
    assert view["title"] == "demo"
    assert view["messages"][-2]["role"] == "user"
    assert view["messages"][-1]["role"] == "assistant"
    assert view["contextTokens"] is not None
    assert view["contextWindow"] == 200_000
    runtime.close()

    reopened = LocalRuntime(LocalSettings(data_dir=tmp_path, compact_enabled=False))
    try:
        assert reopened.model_configured is False
        loaded = reopened.get_session(session_id)
        assert loaded["title"] == "demo"
        assert loaded["messages"][-1]["role"] == "assistant"
        assert [item["id"] for item in reopened.list_sessions()] == [session_id]
        with pytest.raises(RuntimeError):
            reopened.submit(session_id, "more")
    finally:
        reopened.close()


def test_agent_options_have_no_default_turn_budgets() -> None:
    options = AgentOptions("p", "m")
    assert options.max_steps is None
    assert options.max_tool_calls is None
    assert options.turn_time_budget_s is None
    assert not hasattr(options, "turn_token_budget")


def test_cancel_aborts_running_turn(tmp_path: Path) -> None:
    def slow(options) -> Iterator[object]:
        options.cancel.wait(2.0)

    runtime, _adapter = _runtime(tmp_path, [slow])
    session_id = runtime.create_session()["id"]
    runtime.submit(session_id, "wait")
    _wait_for(runtime, session_id, lambda item: item["status"] == "running")

    assert runtime.cancel(session_id) is True
    view = _wait_for(runtime, session_id, lambda item: item["status"] == "idle")
    events = runtime._states[session_id].handle.session.events
    ending = events[-1]
    assert ending.type == "turn/end"
    assert ending.data["reason"]["kind"] == "aborted"
    assert view["status"] == "idle"
    runtime.close()


def test_delete_session_removes_state_and_file(tmp_path: Path) -> None:
    runtime, _adapter = _runtime(tmp_path, [])
    session_id = runtime.create_session()["id"]
    assert runtime.delete_session(session_id) is True
    with pytest.raises(SessionNotFoundError):
        runtime.get_session(session_id)
    with pytest.raises(SessionNotFoundError):
        runtime.delete_session(session_id)
    runtime.close()


def test_running_turn_persists_live_text_for_reconnect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HARNESS_STREAM_PROGRESS_MS", "50")

    def slow(options) -> Iterator[object]:
        yield BlockStart(index=0, block_type="text")
        yield TextDelta(index=0, text="partial text")
        options.cancel.wait(2.0)

    runtime, _adapter = _runtime(tmp_path, [slow])
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "stream please")
        view = _wait_for(
            runtime,
            session_id,
            lambda item: item["status"] == "running"
            and item["liveText"] == "partial text",
        )
        events = runtime._states[session_id].handle.session.events
        assert any(
            event.type == "assistant/stream"
            and event.data.get("delta") == "partial text"
            for event in events
        )
        assert not any(
            message.get("role") == "assistant" for message in view["messages"]
        )
        assert runtime.cancel(session_id) is True
        idle = _wait_for(runtime, session_id, lambda item: item["status"] == "idle")
        assert idle["liveText"] == ""
        assert any(
            event.type == "assistant/stream"
            and event.data.get("delta") == "partial text"
            for event in runtime._states[session_id].handle.session.events
        )
    finally:
        runtime.close()


def test_subscribe_receives_session_events_and_status(tmp_path: Path) -> None:
    runtime, _adapter = _runtime(tmp_path, [text_script("ok")])
    session_id = runtime.create_session()["id"]
    subscriber, unsubscribe = runtime.subscribe(session_id)
    runtime.submit(session_id, "hi")
    _wait_for(
        runtime,
        session_id,
        lambda item: item["status"] == "idle" and _has_assistant(item),
    )
    unsubscribe()
    payloads: list[dict] = []
    while True:
        try:
            payloads.append(subscriber.get_nowait())
        except Exception:
            break
    types = {payload["type"] for payload in payloads}
    assert {"event", "status"} <= types
    assert any(
        payload["type"] == "event"
        and payload["event"]["type"] == "assistant/message"
        for payload in payloads
    )
    runtime.close()


def test_injected_llm_requires_route_plan(tmp_path: Path) -> None:
    llm = LlmRuntime()
    with pytest.raises(ValueError):
        LocalRuntime(_settings(tmp_path), llm=llm)


def test_manual_compaction_runs_through_local_runtime(tmp_path: Path) -> None:
    adapter = ScriptedAdapter(
        [
            text_script("draft one"),
            text_script("summary text"),
            text_script("after"),
        ]
    )
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    settings = LocalSettings(
        data_dir=tmp_path,
        primary=ModelEndpoint(
            provider="p",
            model="m",
            base_url="http://test.invalid",
            api_key="test-key",
            context_window=200_000,
            max_output_tokens=512,
        ),
        compact_enabled=True,
        compact_headroom_tokens=0,
        compact_retain_ratio=0.0,
        compact_threshold_ratio=0.9,
        compact_summary_max_tokens=512,
    )
    runtime = LocalRuntime(
        settings,
        llm=llm,
        route_plan=RoutePlan(routes=(Route("p", "m"),)),
    )
    session_id = runtime.create_session()["id"]
    runtime.submit(
        session_id,
        "Working title: Tide Tables. Setting: a harbor town, 1932. "
        "Narrate through the lighthouse keeper. " + "context " * 600,
    )
    _wait_for(
        runtime,
        session_id,
        lambda item: item["status"] == "idle" and _has_assistant(item),
    )

    assert runtime.compact(session_id) == {
        "compacted": True,
        "sessionId": session_id,
    }
    view = runtime.get_session(session_id)
    assert any(
        message.get("source", {}).get("kind") == "compact-checkpoint"
        for message in view["messages"]
    )
    assert [getattr(call, "purpose", None) for call in adapter.calls] == [
        "agent",
        "compaction",
    ]

    runtime.submit(session_id, "Continue with the opening paragraph.")
    _wait_for(
        runtime,
        session_id,
        lambda item: item["status"] == "idle"
        and _has_assistant(item)
        and item["messages"][-1]["role"] == "assistant",
    )
    assert [getattr(call, "purpose", None) for call in adapter.calls] == [
        "agent",
        "compaction",
        "agent",
    ]
    runtime.close()
