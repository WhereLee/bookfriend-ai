from __future__ import annotations

import json
from pathlib import Path
from typing import Iterator

from fastapi.testclient import TestClient

from bookfriend.harness.agent import new_user_message
from bookfriend.harness.domain import DomainPack
from bookfriend.harness.llm import (
    BlockStart,
    LlmRuntime,
    RetryPolicy,
    Route,
    RoutePlan,
    TextDelta,
)
from bookfriend.harness.llm.circuit import CircuitConfig, ProviderCircuitBreaker
from bookfriend.harness.session import JsonlSessionPersistence, SessionHeader
from bookfriend.harness.tools import (
    DiffResultView,
    FileDiff,
    FileLocation,
    GenericCallView,
    ToolDefinition,
    ToolOutput,
)
from bookfriend.local.config import LocalSettings, ModelEndpoint
from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.server import create_app

from test_local_tools import _wait_for
from v1_04_helpers import ScriptedAdapter, error_script, text_script, tool_script


def _settings(tmp_path: Path, **overrides) -> LocalSettings:
    values = {
        "data_dir": tmp_path,
        "compact_enabled": False,
        "jobs_enabled": False,
        "subagents_enabled": False,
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
    }
    values.update(overrides)
    return LocalSettings(**values)


def _runtime(
    tmp_path: Path,
    scripts: list[object],
    *,
    domains: tuple[DomainPack, ...] = (),
    **overrides,
) -> tuple[LocalRuntime, ScriptedAdapter]:
    breaker = overrides.pop("circuit_breaker", None)
    adapter = ScriptedAdapter(
        scripts, policy=RetryPolicy(max_retries=0, timeout_max_retries=0)
    )
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    runtime = LocalRuntime(
        _settings(tmp_path, **overrides),
        llm=llm,
        route_plan=RoutePlan(routes=(Route("p", "m"),)),
        domains=domains,
        circuit_breaker=breaker,
    )
    return runtime, adapter


def _presentation_tool() -> ToolDefinition:
    def execute(args, _ctx):
        return {"text": "updated"}

    def render(_args, value):
        from bookfriend.harness.llm import TextBlock

        return (TextBlock(value["text"]),)

    def present_call(args):
        return GenericCallView(
            title="Edit notes.txt",
            kind="edit",
            raw_input=args,
            locations=(FileLocation("notes.txt", 3),),
        )

    def present_result(_args, _result):
        return DiffResultView(
            title="Updated notes.txt",
            diffs=(FileDiff("notes.txt", "old line", "new line"),),
        )

    return ToolDefinition(
        name="edit_note",
        description="edit a note",
        parameters={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        },
        output=ToolOutput(
            schema={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
                "additionalProperties": False,
            },
            render=render,
            presentation_meta=lambda args, _value: {
                "change": "edit",
                "path": "notes.txt",
                "length": len(args["text"]),
            },
        ),
        execute=execute,
        read_only=True,
        idempotent=True,
        present_call=present_call,
        present_result=present_result,
    )


def test_view_exposes_tool_presentations_usage_and_circuit(
    tmp_path: Path,
) -> None:
    pack = DomainPack(id="notes", tools=(_presentation_tool(),))
    runtime, _adapter = _runtime(
        tmp_path,
        [
            tool_script("call-edit", "edit_note", json.dumps({"text": "hello"})),
            text_script("done"),
        ],
        domains=(pack,),
    )
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "edit a note")
        view = _wait_for(
            runtime,
            session_id,
            lambda item: item["status"] == "idle"
            and any(
                message.get("role") == "assistant"
                for message in item["messages"]
            ),
        )
        assert len(view["presentations"]) == 1
        card = view["presentations"][0]
        assert card["callId"] == "call-edit"
        assert card["name"] == "edit_note"
        assert card["status"] == "done"
        assert card["isError"] is False
        assert card["callView"]["title"] == "Edit notes.txt"
        assert card["callView"]["kind"] == "edit"
        assert card["callView"]["locations"][0]["path"] == "notes.txt"
        assert card["resultView"]["title"] == "Updated notes.txt"
        assert card["resultView"]["diffs"][0]["path"] == "notes.txt"
        assert card["meta"] == {
            "change": "edit",
            "path": "notes.txt",
            "length": 5,
        }
        assert card["sideEffects"]["readOnly"] is True
        usage = view["usage"]
        assert usage["calls"] == 2
        assert usage["totalTokens"] >= 2
        assert view["circuit"]["config"]["failureThreshold"] == 3
        with TestClient(
            create_app(runtime), base_url="http://127.0.0.1:8000"
        ) as client:
            health = client.get("/api/health").json()
            assert health["circuit"]["config"]["failureThreshold"] == 3
            assert health["instructions"]["files"] == []
    finally:
        runtime.close()


def test_view_reports_circuit_open_after_provider_failure(
    tmp_path: Path,
) -> None:
    breaker = ProviderCircuitBreaker(CircuitConfig(failure_threshold=1))
    runtime, adapter = _runtime(
        tmp_path,
        [error_script("SERVER", "provider down")],
        circuit_breaker=breaker,
    )
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "hello")
        view = _wait_for(
            runtime,
            session_id,
            lambda item: len(adapter.calls) >= 1
            and item["status"] == "idle",
        )
        providers = view["circuit"]["providers"]
        assert "p" in providers
        assert providers["p"]["state"] == "open"
        assert providers["p"]["consecutiveFailures"] >= 1
        assert view["circuit"]["counters"]["circuit_failures"] >= 1
    finally:
        runtime.close()


def test_graceful_close_persists_partial_stream_as_interrupted_message(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("HARNESS_STREAM_PROGRESS_MS", "50")

    def slow(options) -> Iterator[object]:
        yield BlockStart(index=0, block_type="text")
        yield TextDelta(index=0, text="partial text")
        options.cancel.wait(2.0)

    runtime, _adapter = _runtime(tmp_path, [slow])
    session_id = runtime.create_session()["id"]
    runtime.submit(session_id, "stream please")
    _wait_for(
        runtime,
        session_id,
        lambda item: item["status"] == "running"
        and item["liveText"] == "partial text",
    )
    runtime.close()

    reopened, _adapter2 = _runtime(tmp_path, [])
    try:
        view = reopened.get_session(session_id)
        assert view["liveText"] == ""
        assert view["interruptedDraft"] is None
        assistant = [
            message
            for message in view["messages"]
            if message.get("role") == "assistant"
        ]
        assert assistant
        assert assistant[-1]["content"][0]["text"] == "partial text"
        assert assistant[-1]["interrupted"] is True
        assert view["title"] == "stream please"
    finally:
        reopened.close()


def test_crash_repair_keeps_stream_draft_for_replay(tmp_path: Path) -> None:
    persistence = JsonlSessionPersistence(tmp_path / "sessions")
    handle = persistence.create(SessionHeader(id="crashed", created_at=0))
    session = handle.session
    session.append("turn/start", {"turn": 1})
    session.append("user/message", new_user_message("half question"))
    session.append(
        "assistant/stream",
        {"turn": 1, "step": 1, "kind": "text", "delta": "half answer"},
    )
    handle.close()

    runtime, _adapter = _runtime(tmp_path, [])
    try:
        view = runtime.get_session("crashed")
        assert view["interruptedDraft"] == {
            "text": "half answer",
            "turn": 1,
            "reason": "interrupted",
        }
        assert view["title"] == "half question"
        assert view["needsResume"] is False
    finally:
        runtime.close()
