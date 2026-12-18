from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from bookfriend.harness.domain import DomainPack
from bookfriend.harness.llm import (
    LlmRuntime,
    RetryPolicy,
    Route,
    RoutePlan,
)
from bookfriend.local.config import LocalSettings, ModelEndpoint
from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.server import create_app

from test_local_tools import _tool
from v1_04_helpers import ScriptedAdapter, text_script, tool_script


def _runtime(
    tmp_path: Path,
    scripts: list[object],
    calls: list[str],
) -> tuple[LocalRuntime, ScriptedAdapter]:
    writer = _tool("writer", read_only=False, calls=calls)
    pack = DomainPack(id="write", tools=(writer,))
    adapter = ScriptedAdapter(
        scripts, policy=RetryPolicy(max_retries=0, timeout_max_retries=0)
    )
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    settings = LocalSettings(
        data_dir=tmp_path,
        compact_enabled=False,
        jobs_enabled=False,
        subagents_enabled=False,
        primary=ModelEndpoint(
            provider="p",
            model="m",
            base_url="http://test.invalid",
            api_key="test-key",
            context_window=200_000,
            max_output_tokens=1024,
            max_retries=0,
            timeout_max_retries=0,
        ),
    )
    runtime = LocalRuntime(
        settings,
        llm=llm,
        route_plan=RoutePlan(routes=(Route("p", "m"),)),
        domains=(pack,),
    )
    return runtime, adapter


def _wait(runtime: LocalRuntime, session_id: str, predicate) -> dict:
    deadline = time.monotonic() + 5.0
    last: dict = {}
    while time.monotonic() < deadline:
        last = runtime.get_session(session_id)
        if predicate(last):
            return last
        time.sleep(0.01)
    raise AssertionError(f"timed out: {last}")


def _drain(queue) -> list[dict]:
    items: list[dict] = []
    while True:
        try:
            items.append(queue.get_nowait())
        except Exception:
            return items


def test_web_approval_allow_once_executes_tool_and_emits_events(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    runtime, _adapter = _runtime(
        tmp_path,
        [
            tool_script("call-w", "writer", json.dumps({"text": "hello"})),
            text_script("done"),
        ],
        calls,
    )
    app = create_app(runtime)
    try:
        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            queue, unsubscribe = runtime.subscribe(session_id)
            assert client.post(
                f"/api/sessions/{session_id}/messages",
                json={"text": "write it"},
            ).status_code == 202
            pending = _wait(
                runtime,
                session_id,
                lambda item: bool(item["pendingApprovals"]),
            )
            approval = pending["pendingApprovals"][0]
            assert approval["toolName"] == "writer"
            assert approval["sessionId"] == session_id
            assert approval["callId"] == "call-w"
            assert approval["arguments"] == {"text": "hello"}
            assert calls == []
            events = _drain(queue)
            assert any(
                item.get("type") == "approval"
                and item["approval"]["id"] == approval["id"]
                for item in events
            )
            response = client.post(
                f"/api/sessions/{session_id}/approvals/{approval['id']}",
                json={"decision": "allow"},
            )
            assert response.status_code == 200
            assert response.json() == {
                "resolved": True,
                "sessionId": session_id,
                "approvalId": approval["id"],
                "outcome": "allow_once",
            }
            duplicate = client.post(
                f"/api/sessions/{session_id}/approvals/{approval['id']}",
                json={"decision": "allow"},
            )
            assert duplicate.status_code == 409
            assert duplicate.json()["error"]["code"] == "APPROVAL_NOT_PENDING"
            invalid = client.post(
                f"/api/sessions/{session_id}/approvals/apr_missing",
                json={"decision": "maybe"},
            )
            assert invalid.status_code == 400
            view = _wait(
                runtime,
                session_id,
                lambda item: item["status"] == "idle"
                and any(
                    message.get("role") == "assistant"
                    for message in item["messages"]
                ),
            )
            assert calls == ["writer"]
            assert view["pendingApprovals"] == []
            assert view["messages"][-1]["content"][0]["text"] == "done"
            events = _drain(queue)
            resolved = [
                item
                for item in events
                if item.get("type") == "approval_resolved"
            ]
            assert resolved
            assert resolved[0]["outcome"] == "allow_once"
            unsubscribe()
    finally:
        runtime.close()


def test_cancel_while_approval_pending_cleans_up_and_aborts_tool(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    runtime, _adapter = _runtime(
        tmp_path,
        [
            tool_script("call-w", "writer", json.dumps({"text": "hello"})),
            text_script("should not run"),
        ],
        calls,
    )
    app = create_app(runtime)
    try:
        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            queue, unsubscribe = runtime.subscribe(session_id)
            client.post(
                f"/api/sessions/{session_id}/messages",
                json={"text": "write it"},
            )
            _wait(
                runtime,
                session_id,
                lambda item: bool(item["pendingApprovals"]),
            )
            cancelled = client.post(f"/api/sessions/{session_id}/cancel")
            assert cancelled.status_code == 200
            assert cancelled.json() == {"cancelled": True}
            view = _wait(
                runtime,
                session_id,
                lambda item: item["status"] == "idle",
            )
            assert view["pendingApprovals"] == []
            assert calls == []
            events = _drain(queue)
            assert any(
                item.get("type") == "approval_resolved"
                and item.get("outcome") == "cancelled"
                for item in events
            )
            unsubscribe()
    finally:
        runtime.close()


def test_delete_session_while_approval_pending_does_not_hang(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    runtime, _adapter = _runtime(
        tmp_path,
        [
            tool_script("call-w", "writer", json.dumps({"text": "hello"})),
            text_script("unused"),
        ],
        calls,
    )
    session_id = runtime.create_session()["id"]
    runtime.submit(session_id, "write it")
    _wait(runtime, session_id, lambda item: bool(item["pendingApprovals"]))
    started = time.monotonic()
    assert runtime.delete_session(session_id) is True
    assert time.monotonic() - started < 3.0
    assert calls == []
    assert runtime.approval_broker.pending(session_id) == []
    runtime.close()
