from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable, Sequence

import pytest

from bookfriend.harness.agent import new_user_message
from bookfriend.harness.agent.inbox import AgentInbox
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
from bookfriend.harness.session.titles import title_from_events

from bookfriend.local.config import LocalSettings, ModelEndpoint
from bookfriend.local.errors import PendingInputsError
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
            max_retries=0,
            timeout_max_retries=0,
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
    raise AssertionError(f"timed out waiting for session state: {last}")


def test_startup_repairs_open_turn_and_exposes_pending_resume(
    tmp_path: Path,
) -> None:
    persistence = JsonlSessionPersistence(tmp_path / "sessions")
    handle = persistence.create(SessionHeader(id="crashed", created_at=0))
    session = handle.session
    session.append("turn/start", {"turn": 1})
    inbox = AgentInbox(session)
    inbox.append("next-turn", new_user_message("recovered question"))
    inbox.claim("next-turn", 1)
    handle.close()

    runtime, adapter = _runtime(tmp_path, [text_script("recovered answer")])
    try:
        view = runtime.get_session("crashed")
        assert view["status"] == "idle"
        assert view["needsResume"] is True
        assert [item["text"] for item in view["pendingInputs"]] == [
            "recovered question"
        ]
        assert view["messages"] == []
        with pytest.raises(PendingInputsError):
            runtime.submit("crashed", "new question")
        assert runtime.resume("crashed") == {
            "resumed": True,
            "sessionId": "crashed",
        }
        done = _wait_for(
            runtime,
            "crashed",
            lambda item: item["status"] == "idle"
            and any(
                message.get("role") == "assistant"
                for message in item["messages"]
            ),
        )
        assert done["needsResume"] is False
        assert [call.messages[-1].content[0].text for call in adapter.calls] == [
            "recovered question"
        ]
        assert [
            m["role"] for m in done["messages"] if m["role"] != "system"
        ] == ["user", "assistant"]
        assert done["title"] == "recovered question"
        events = runtime.get_session("crashed")
        assert events["messages"][-1]["content"][0]["text"] == "recovered answer"
    finally:
        runtime.close()


def test_graceful_close_keeps_queued_input_for_resume(tmp_path: Path) -> None:
    started = threading.Event()

    def slow(_options):
        yield TextDelta(index=0, text="partial")
        started.set()
        _options.cancel.wait(2.0)

    runtime, _adapter = _runtime(tmp_path, [slow])
    created = runtime.create_session()
    session_id = created["id"]
    runtime.submit(session_id, "first")
    assert started.wait(2.0)
    runtime.submit(session_id, "second")
    runtime.close()

    runtime2, adapter2 = _runtime(tmp_path, [text_script("resumed second")])
    try:
        view = runtime2.get_session(session_id)
        assert view["status"] == "idle"
        assert view["needsResume"] is True
        assert [item["text"] for item in view["pendingInputs"]] == ["second"]
        assert runtime2.resume(session_id)["resumed"] is True
        done = _wait_for(
            runtime2,
            session_id,
            lambda item: item["status"] == "idle"
            and any(
                message.get("role") == "assistant"
                for message in item["messages"]
            ),
        )
        assert done["needsResume"] is False
        assert len(adapter2.calls) == 1
        texts = [
            message.content[0].text
            for message in adapter2.calls[0].messages
            if message.role == "user"
        ]
        assert texts == ["first", "second"]
        assert done["title"] == "first"
    finally:
        runtime2.close()


def test_turn_error_leaves_queued_followup_visible_and_resumable(
    tmp_path: Path,
) -> None:
    started = threading.Event()

    def fail(_options):
        yield TextDelta(index=0, text="partial")
        started.set()
        time.sleep(0.05)
        yield FinishChunk(Error(LlmFailure(message="boom", code="SERVER")))

    runtime, adapter = _runtime(
        tmp_path,
        [fail, text_script("queued answer")],
    )
    try:
        created = runtime.create_session("queue")
        session_id = created["id"]
        runtime.submit(session_id, "first")
        assert started.wait(2.0)
        runtime.submit(session_id, "queued")
        failed = _wait_for(
            runtime,
            session_id,
            lambda item: item["status"] == "idle" and item["pendingInputs"],
        )
        assert failed["needsResume"] is True
        assert [item["text"] for item in failed["pendingInputs"]] == ["queued"]
        with pytest.raises(PendingInputsError):
            runtime.submit(session_id, "third")
        assert runtime.resume(session_id)["resumed"] is True
        done = _wait_for(
            runtime,
            session_id,
            lambda item: item["status"] == "idle"
            and not item["pendingInputs"]
            and any(
                message.get("role") == "assistant"
                for message in item["messages"]
            ),
        )
        assert len(adapter.calls) == 2
        assert done["messages"][-1]["content"][0]["text"] == "queued answer"
    finally:
        runtime.close()


def test_title_from_events_ignores_context_and_compaction_checkpoints() -> None:
    from bookfriend.harness.session import Session

    session = Session(SessionHeader(id="title", created_at=0))
    session.append(
        "user/message",
        {
            "id": "ctx",
            "role": "user",
            "content": [{"type": "text", "text": "runtime context"}],
            "source": {
                "kind": "runtime-context",
                "form": "snapshot",
                "sections": [],
            },
        },
    )
    session.append(
        "user/message",
        {
            "id": "q",
            "role": "user",
            "content": [{"type": "text", "text": "  First real question  "}],
        },
    )
    session.append(
        "user/message",
        {
            "id": "cp",
            "role": "user",
            "content": [{"type": "text", "text": "summary checkpoint"}],
            "source": {
                "kind": "compact-checkpoint",
                "compactionId": "c1",
            },
        },
    )
    assert title_from_events(session.events, max_chars=80) == "First real question"
