from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from fastapi.testclient import TestClient

from bookfriend.harness.domain import DomainPack
from bookfriend.harness.jobs import JobOutcome, JobSpec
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
from v1_08_helpers import RouterAdapter
from v1_09_helpers import gated_producer, instant_producer


def _model_endpoint() -> ModelEndpoint:
    return ModelEndpoint(
        provider="p",
        model="m",
        base_url="http://test.invalid",
        api_key="test-key",
        context_window=128_000,
        max_output_tokens=1024,
        max_retries=0,
        timeout_max_retries=0,
    )


def _settings(tmp_path: Path, **overrides) -> LocalSettings:
    values = {
        "data_dir": tmp_path,
        "compact_enabled": False,
        "jobs_enabled": False,
        "subagents_enabled": False,
        "primary": _model_endpoint(),
    }
    values.update(overrides)
    return LocalSettings(**values)


def _wait(runtime: LocalRuntime, session_id: str, predicate) -> dict:
    deadline = time.monotonic() + 8.0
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


def _assistant_texts(view: dict) -> list[str]:
    return [
        block.get("text", "")
        for message in view["messages"]
        if message.get("role") == "assistant"
        for block in message.get("content", [])
        if block.get("type") == "text"
    ]


def test_jobs_http_view_kill_and_dispose(tmp_path: Path) -> None:
    runtime = LocalRuntime(
        _settings(
            tmp_path,
            jobs_enabled=True,
            subagents_enabled=False,
        )
    )
    app = create_app(runtime)
    try:
        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            queue, unsubscribe = runtime.subscribe(session_id)
            assert runtime.jobs is not None
            gate = threading.Event()
            job_id = runtime.jobs.start(
                JobSpec(
                    kind="stats",
                    label="count chapters",
                    run=gated_producer(
                        gate,
                        chunks=(("42 lines\n", None),),
                        progress="counting",
                    ),
                )
            )
            view = _wait(
                runtime,
                session_id,
                lambda item: any(
                    job["id"] == job_id and job["status"] == "running"
                    for job in item["jobs"]["jobs"]
                ),
            )
            assert view["jobs"]["enabled"] is True
            listed = client.get(f"/api/sessions/{session_id}/jobs")
            assert listed.status_code == 200
            assert listed.json()["jobs"][0]["id"] == job_id
            assert listed.json()["jobs"][0]["label"] == "count chapters"
            killed = client.post(
                f"/api/sessions/{session_id}/jobs/{job_id}/kill",
                json={"reason": "no longer needed"},
            )
            assert killed.status_code == 200
            assert killed.json()["outcome"] in {
                "requested",
                "cancellation-requested",
            }
            assert killed.json()["job"]["id"] == job_id
            view = _wait(
                runtime,
                session_id,
                lambda item: any(
                    job["id"] == job_id and job["status"] == "killed"
                    for job in item["jobs"]["jobs"]
                ),
            )
            completed = runtime.jobs.start(
                JobSpec(
                    kind="stats",
                    label="chapter count",
                    run=instant_producer(
                        outcome=JobOutcome(
                            status="completed",
                            result="42",
                        ),
                        chunks=(("42\n", None),),
                        staged=True,
                    ),
                )
            )
            view = _wait(
                runtime,
                session_id,
                lambda item: any(
                    job["id"] == completed and job["status"] == "completed"
                    for job in item["jobs"]["jobs"]
                ),
            )
            assert {job["id"] for job in view["jobs"]["jobs"]} == {
                job_id,
                completed,
            }
            events = _drain(queue)
            assert any(
                item.get("type") == "job_event"
                and item.get("job")
                and item["job"]["id"] in {job_id, completed}
                for item in events
            )
            missing = client.post(
                f"/api/sessions/{session_id}/jobs/job-missing/kill",
                json={},
            )
            assert missing.status_code == 404
            assert missing.json()["error"]["code"] == "JOB_NOT_FOUND"
            unsubscribe()
    finally:
        runtime.close()
    assert runtime.jobs is None


def test_job_tools_are_registered_and_listed(tmp_path: Path) -> None:
    adapter = ScriptedAdapter(
        [tool_script("call-jl", "job_list", "{}"), text_script("done")],
        policy=RetryPolicy(max_retries=0, timeout_max_retries=0),
    )
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    runtime = LocalRuntime(
        _settings(tmp_path, jobs_enabled=True, subagents_enabled=False),
        llm=llm,
        route_plan=RoutePlan(routes=(Route("p", "m"),)),
    )
    try:
        names = [tool.name for tool in runtime.tools.get_all()]
        assert {"job_output", "job_list", "job_kill"} <= set(names)
        assert "subagent" not in names
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "list jobs")
        view = _wait(
            runtime,
            session_id,
            lambda item: item["status"] == "idle"
            and any(_assistant_texts(item)),
        )
        assert view["pendingApprovals"] == []
        tool_messages = [
            message
            for message in view["messages"]
            if message.get("role") == "tool"
        ]
        assert tool_messages
        assert "(no background jobs)" in tool_messages[-1]["content"][0]["text"]
        assert view["jobs"] == {"enabled": True, "jobs": []}
    finally:
        runtime.close()


def test_subagent_delegation_http_detail_and_events(tmp_path: Path) -> None:
    adapter = RouterAdapter()
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    runtime = LocalRuntime(
        _settings(tmp_path, jobs_enabled=False, subagents_enabled=True),
        llm=llm,
        route_plan=RoutePlan(routes=(Route("p", "m"),)),
    )
    app = create_app(runtime)
    try:
        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            parent_id = client.post("/api/sessions", json={}).json()["id"]
            assert runtime.tools.get("subagent") is not None
            assert runtime.tools.get("send_message") is not None
            assert runtime.tools.get("job_list") is None
            queue, unsubscribe = runtime.subscribe(parent_id)
            adapter.add(
                parent_id,
                tool_script(
                    "call-sub",
                    "subagent",
                    json.dumps(
                        {
                            "description": "research topic",
                            "prompt": "find the answer",
                        }
                    ),
                ),
                text_script("started"),
                text_script("parent final"),
            )
            adapter.add_any(text_script("child result"))
            accepted = client.post(
                f"/api/sessions/{parent_id}/messages",
                json={"text": "delegate please"},
            )
            assert accepted.status_code == 202
            view = _wait(
                runtime,
                parent_id,
                lambda item: item["status"] == "idle"
                and "parent final" in _assistant_texts(item)
                and bool(item["subagents"]["subagents"])
                and item["subagents"]["subagents"][0]["status"] == "completed",
            )
            subs = view["subagents"]
            assert subs["enabled"] is True
            assert subs["capacity"]["active"] == 0
            assert subs["capacity"]["forSession"] == 0
            child = subs["subagents"][0]
            assert child["name"] == "agent-1"
            assert child["label"] == "research topic"
            assert child["mode"] == "continuable"
            assert child["stopReason"] == "completed"
            assert child["resultText"] == "child result"
            assert "started" in _assistant_texts(view)
            child_id = child["childId"]
            listed = client.get(f"/api/sessions/{parent_id}/subagents")
            assert listed.status_code == 200
            assert listed.json()["subagents"][0]["childId"] == child_id
            detail = client.get(
                f"/api/sessions/{parent_id}/subagents/{child_id}"
            )
            assert detail.status_code == 200
            detail_body = detail.json()
            assert detail_body["childId"] == child_id
            assert detail_body["run"]["status"] == "completed"
            assert any(
                "child result" in block.get("text", "")
                for message in detail_body["messages"]
                for block in message.get("content", [])
                if block.get("type") == "text"
            )
            direct = client.get(f"/api/sessions/{child_id}")
            assert direct.status_code == 409
            assert direct.json()["error"]["code"] == "SUBAGENT_SESSION_READ_ONLY"
            sessions = client.get("/api/sessions").json()["sessions"]
            assert [item["id"] for item in sessions] == [parent_id]
            events = _drain(queue)
            assert any(
                item.get("type") == "subagent_event"
                and item.get("childId") == child_id
                for item in events
            )
            assert any(
                item.get("type") == "event"
                and item["event"]["type"] == "subagent/catalog"
                for item in events
            )
            health = client.get("/api/health").json()
            assert health["orchestration"]["subagents"]["enabled"] is True
            assert health["orchestration"]["jobs"]["enabled"] is False
            unsubscribe()
    finally:
        runtime.close()


def test_child_approval_routes_to_parent_and_survives_parent_idle(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    pack = DomainPack(id="write", tools=(_tool("writer", read_only=False, calls=calls),))
    adapter = RouterAdapter()
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    runtime = LocalRuntime(
        _settings(tmp_path, jobs_enabled=False, subagents_enabled=True),
        llm=llm,
        route_plan=RoutePlan(routes=(Route("p", "m"),)),
        domains=(pack,),
    )
    try:
        parent_id = runtime.create_session()["id"]
        adapter.add(
            parent_id,
            tool_script(
                "call-sub",
                "subagent",
                json.dumps(
                    {
                        "description": "write note",
                        "prompt": "write the note",
                    }
                ),
            ),
            text_script("started"),
            text_script("parent final"),
        )
        adapter.add_any(
            tool_script("child-w", "writer", json.dumps({"text": "x"})),
            text_script("child done"),
        )
        runtime.submit(parent_id, "delegate write")
        pending_view = _wait(
            runtime,
            parent_id,
            lambda item: bool(item["pendingApprovals"]),
        )
        approval = pending_view["pendingApprovals"][0]
        assert approval["sessionId"] == parent_id
        assert approval["toolName"] == "writer"
        assert approval["callId"] == "child-w"
        assert approval["arguments"] == {"text": "x"}
        assert calls == []
        idle_view = _wait(
            runtime,
            parent_id,
            lambda item: item["status"] == "idle",
        )
        assert [item["id"] for item in idle_view["pendingApprovals"]] == [
            approval["id"]
        ]
        assert runtime.resolve_approval(
            parent_id, approval["id"], "allow"
        )["outcome"] == "allow_once"
        view = _wait(
            runtime,
            parent_id,
            lambda item: item["status"] == "idle"
            and "parent final" in _assistant_texts(item)
            and bool(item["subagents"]["subagents"])
            and item["subagents"]["subagents"][0]["status"] == "completed",
        )
        assert calls == ["writer"]
        assert view["pendingApprovals"] == []
        child = view["subagents"]["subagents"][0]
        detail = runtime.get_subagent(parent_id, child["childId"])
        assert any(
            "child done" in block.get("text", "")
            for message in detail["messages"]
            for block in message.get("content", [])
            if block.get("type") == "text"
        )
    finally:
        runtime.close()
