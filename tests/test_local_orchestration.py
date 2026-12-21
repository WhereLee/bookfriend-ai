from __future__ import annotations

import json
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from bookfriend.harness.agent import AgentCancelCause, AgentOptions
from bookfriend.harness.jobs import JobOutcome, JobRun, JobSpec
from bookfriend.harness.session import JsonlSessionPersistence, Session, SessionHeader
from bookfriend.harness.subagent import SubagentActivationSpec, SubagentRuntime
from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.server import create_app

from support.local import assistant_texts, drain, local_settings, make_runtime, wait_view
from support.scripted import RouterAdapter, make_loop, text_script, tool_script

BASE = "http://127.0.0.1:8000"


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def _gated_producer(gate: threading.Event, *, chunks=(), progress: str | None = None):
    def run(handle):
        reason: dict[str, str | None] = {"value": None}
        stop: threading.Event = threading.Event()
        done: Future[JobOutcome] = Future()

        def cancel(value: str | None) -> None:
            reason["value"] = value
            stop.set()

        def work() -> None:
            try:
                for text, channel in chunks:
                    handle.append(text, channel=channel)
                if progress is not None:
                    handle.update_progress(progress)
                while not gate.is_set() and not stop.is_set():
                    stop.wait(0.01)
                done.set_result(
                    JobOutcome(status="killed", detail="signal: SIGTERM", exit_code=-15)
                    if reason["value"] is not None else JobOutcome(status="completed")
                )
            except BaseException as error:  # noqa: BLE001
                if not done.done():
                    done.set_exception(error)

        threading.Thread(target=work, daemon=True).start()
        return JobRun(done=done, cancel=cancel)

    return run


def _instant_producer(*, outcome: JobOutcome | None = None, chunks=(), staged: bool = False):
    def run(handle):
        if staged:
            for text, channel in chunks:
                handle.append(text, channel=channel)
        done: Future[JobOutcome] = Future()
        done.set_result(outcome or JobOutcome(status="completed"))
        return JobRun(done=done, cancel=lambda _reason: None)

    return run


def test_job_tools_are_registered_and_listed(tmp_path: Path) -> None:
    runtime, _adapter = make_runtime(
        tmp_path,
        [tool_script("call-jl", "job_list", "{}"), text_script("done")],
        jobs_enabled=True, subagents_enabled=False,
    )
    try:
        names = {tool.name for tool in runtime.tools.get_all()}
        assert {"job_output", "job_list", "job_kill"} <= names and "subagent" not in names
        session_id = runtime.create_session(mode="research")["id"]
        runtime.submit(session_id, "list jobs")
        view = wait_view(runtime, session_id, lambda item: item["status"] == "idle" and bool(assistant_texts(item)))
        tool_messages = [m for m in view["messages"] if m.get("role") == "tool"]
        assert view["pendingApprovals"] == [] and tool_messages
        assert "(no background jobs)" in tool_messages[-1]["content"][0]["text"]
        assert view["jobs"] == {"enabled": True, "jobs": []}
    finally:
        runtime.close()


def test_jobs_http_view_kill_and_dispose(tmp_path: Path) -> None:
    runtime = LocalRuntime(local_settings(tmp_path, jobs_enabled=True, subagents_enabled=False))
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            queue, unsubscribe = runtime.subscribe(session_id)
            assert runtime.jobs is not None
            gate = threading.Event()
            job_id = runtime.jobs.start(JobSpec(
                kind="stats", label="count chapters",
                run=_gated_producer(gate, chunks=(("42 lines\n", None),), progress="counting"),
            ))
            wait_view(runtime, session_id, lambda item: any(job["id"] == job_id and job["status"] == "running" for job in item["jobs"]["jobs"]))
            listed = client.get(f"/api/sessions/{session_id}/jobs")
            assert listed.status_code == 200
            assert listed.json()["jobs"][0]["id"] == job_id and listed.json()["jobs"][0]["label"] == "count chapters"
            killed = client.post(f"/api/sessions/{session_id}/jobs/{job_id}/kill", json={"reason": "no longer needed"})
            assert killed.status_code == 200 and killed.json()["outcome"] in {"requested", "cancellation-requested"}
            assert killed.json()["job"]["id"] == job_id
            wait_view(runtime, session_id, lambda item: any(job["id"] == job_id and job["status"] == "killed" for job in item["jobs"]["jobs"]))
            completed = runtime.jobs.start(JobSpec(
                kind="stats", label="chapter count",
                run=_instant_producer(outcome=JobOutcome(status="completed", result="42"), chunks=(("42\n", None),), staged=True),
            ))
            view = wait_view(runtime, session_id, lambda item: any(job["id"] == completed and job["status"] == "completed" for job in item["jobs"]["jobs"]))
            assert {job["id"] for job in view["jobs"]["jobs"]} == {job_id, completed}
            assert any(item.get("type") == "job_event" and item.get("job") and item["job"]["id"] in {job_id, completed} for item in drain(queue))
            missing = client.post(f"/api/sessions/{session_id}/jobs/job-missing/kill", json={})
            assert missing.status_code == 404 and missing.json()["error"]["code"] == "JOB_NOT_FOUND"
            unsubscribe()
    finally:
        runtime.close()
    assert runtime.jobs is None


def test_subagent_delegation_read_only_detail_and_events(tmp_path: Path) -> None:
    runtime, adapter = make_runtime(tmp_path, router=True, jobs_enabled=False, subagents_enabled=True)
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            parent_id = client.post("/api/sessions", json={"mode": "research"}).json()["id"]
            assert runtime.tools.get("subagent") is not None and runtime.tools.get("send_message") is not None
            assert runtime.tools.get("job_list") is None
            queue, unsubscribe = runtime.subscribe(parent_id)
            adapter.add(
                parent_id,
                tool_script("call-sub", "subagent", json.dumps({"description": "research topic", "prompt": "find the answer"})),
                text_script("started"), text_script("parent final"), text_script("notice handled"), text_script("extra"),
            )
            adapter.add_any(text_script("child result"), text_script("child extra"), text_script("child extra 2"))
            accepted = client.post(f"/api/sessions/{parent_id}/messages", json={"text": "delegate please"})
            assert accepted.status_code == 202
            view = wait_view(
                runtime, parent_id,
                lambda item: bool(item["subagents"]["subagents"]) and item["subagents"]["subagents"][0]["status"] == "completed",
                timeout=8.0,
            )
            subs = view["subagents"]
            child = subs["subagents"][0]
            assert subs["enabled"] is True and subs["capacity"]["active"] == 0 and subs["capacity"]["forSession"] == 0
            assert (child["name"], child["label"], child["mode"], child["stopReason"], child["resultText"]) == (
                "agent-1", "research topic", "continuable", "completed", "child result",
            )
            child_id = child["childId"]
            listed = client.get(f"/api/sessions/{parent_id}/subagents")
            assert listed.status_code == 200 and listed.json()["subagents"][0]["childId"] == child_id
            detail = client.get(f"/api/sessions/{parent_id}/subagents/{child_id}")
            assert detail.status_code == 200
            detail_body = detail.json()
            assert detail_body["childId"] == child_id and detail_body["run"]["status"] == "completed"
            assert any("child result" in block.get("text", "") for message in detail_body["messages"] for block in message.get("content", []) if block.get("type") == "text")
            direct = client.get(f"/api/sessions/{child_id}")
            assert direct.status_code == 409 and direct.json()["error"]["code"] == "SUBAGENT_SESSION_READ_ONLY"
            assert [item["id"] for item in client.get("/api/sessions").json()["sessions"]] == [parent_id]
            events = drain(queue)
            assert any(item.get("type") == "subagent_event" and item.get("childId") == child_id for item in events)
            assert any(item.get("type") == "event" and item["event"]["type"] == "subagent/catalog" for item in events)
            health = client.get("/api/health").json()
            assert health["orchestration"]["subagents"]["enabled"] is True and health["orchestration"]["jobs"]["enabled"] is False
            unsubscribe()
    finally:
        runtime.close()


def test_orchestration_tools_and_views_follow_settings(tmp_path: Path) -> None:
    disabled, _adapter = make_runtime(tmp_path / "disabled")
    try:
        names = {tool.name for tool in disabled.tools.get_all()}
        assert "job_list" not in names and "subagent" not in names
        assert disabled.jobs is None and disabled.subagents is None
        view = disabled.get_session(disabled.create_session()["id"])
        assert view["jobs"] == {"enabled": False, "jobs": []}
        assert view["subagents"]["enabled"] is False and view["subagents"]["subagents"] == []
    finally:
        disabled.close()
    enabled, _adapter = make_runtime(tmp_path / "enabled", jobs_enabled=True, subagents_enabled=True)
    try:
        names = {tool.name for tool in enabled.tools.get_all()}
        assert {"job_output", "job_list", "job_kill", "subagent", "send_message"} <= names
        assert enabled.jobs is not None and enabled.subagents is not None
        view = enabled.get_session(enabled.create_session()["id"])
        assert view["jobs"] == {"enabled": True, "jobs": []} and view["subagents"]["enabled"] is True
        info = enabled.orchestration_info()
        assert info["jobs"]["enabled"] is True and info["subagents"]["enabled"] is True
    finally:
        enabled.close()


def test_r1_clean_end_subagent_notice_wakes_parent(tmp_path: Path) -> None:
    runtime, adapter = make_runtime(tmp_path, router=True, jobs_enabled=False, subagents_enabled=True)
    parent = None
    original_turn = None
    paused, release, child_gate = threading.Event(), threading.Event(), threading.Event()
    state = {"paused": False}

    def gated_child(_options):
        if not child_gate.wait(8.0):
            raise AssertionError("child gate was not opened")
        yield from text_script("child result")

    try:
        parent_id = runtime.create_session(mode="research")["id"]
        parent = runtime._states[parent_id].agent
        original_turn = parent._turn

        def wrapped_turn():
            result = original_turn()
            if not result and not state["paused"]:
                state["paused"] = True
                paused.set()
                if not release.wait(8.0):
                    raise AssertionError("release not signaled")
            return result

        parent._turn = wrapped_turn
        adapter.add(
            parent_id,
            tool_script("call-sub", "subagent", json.dumps({"description": "r1 race", "prompt": "find the answer"})),
            text_script("started"), text_script("parent final"),
        )
        adapter.add_any(gated_child)
        runtime.submit(parent_id, "delegate please")
        assert paused.wait(8.0), "parent did not reach clean turn end"
        assert parent.status == "running" and not parent.inbox.has_pending
        child_gate.set()
        assert _wait_until(lambda: parent.inbox.has_pending, timeout=8.0), "child notice was not queued at clean end"
        assert parent.status == "running" and parent.busy
        release.set()
        view = wait_view(
            runtime, parent_id,
            lambda item: item["status"] == "idle" and not item["needsResume"]
            and not item["pendingInputs"] and "parent final" in assistant_texts(item),
            timeout=8.0,
        )
        notices = [
            event for event in parent.session.events
            if event.type == "user/message" and isinstance(event.data.get("source"), dict)
            and event.data["source"].get("kind") == "subagent-settled"
        ]
        assert len(notices) == 1 and sum(1 for event in parent.session.events if event.type == "turn/start") == 2
        child = view["subagents"]["subagents"][0]
        assert child["status"] == "completed" and child["resultText"] == "child result"
    finally:
        child_gate.set()
        release.set()
        if parent is not None:
            if parent.busy or parent._activity is not None:
                parent.cancel(AgentCancelCause("user"))
                parent.when_idle()
            if original_turn is not None:
                parent._turn = original_turn
        runtime.close()


def test_maintenance_child_notice_is_woken_after_maintenance(tmp_path: Path) -> None:
    runtime, adapter = make_runtime(tmp_path, router=True, jobs_enabled=False, subagents_enabled=True)
    maintenance = None
    release = threading.Event()
    holder: dict[str, object] = {}
    try:
        parent_id = runtime.create_session()["id"]
        parent = runtime._states[parent_id].agent
        adapter.add(parent_id, text_script("maintenance handled"))
        adapter.add_any(text_script("child result"))
        entered = threading.Event()

        def job(token):
            entered.set()
            release.wait(8.0)
            holder["done"] = True
            return "compacted"

        maintenance = threading.Thread(target=lambda: holder.setdefault("value", parent.run_maintenance(job)), daemon=True)
        maintenance.start()
        assert entered.wait(5.0), "maintenance did not start"
        activation = runtime.subagents.start_activation(SubagentActivationSpec(
            label="maintenance child", prompt=({"type": "text", "text": "work"},), parent=parent, name="m-child",
        ))
        assert activation.wait(timeout=5).stop_reason == "completed"
        assert _wait_until(lambda: parent.inbox.has_pending, timeout=5.0), "notice was not queued during maintenance"
        assert parent.status == "idle" and parent.busy
        release.set()
        maintenance.join(8.0)
        assert not maintenance.is_alive() and holder == {"done": True, "value": "compacted"}
        view = wait_view(
            runtime, parent_id,
            lambda item: item["status"] == "idle" and not item["needsResume"]
            and not item["pendingInputs"] and "maintenance handled" in assistant_texts(item),
            timeout=8.0,
        )
        notices = [
            event for event in parent.session.events
            if event.type == "user/message" and isinstance(event.data.get("source"), dict)
            and event.data["source"].get("kind") == "subagent-settled"
        ]
        assert len(notices) == 1
        assert sum(1 for event in parent.session.events if event.type == "turn/start") == 1
        assert "maintenance handled" in assistant_texts(view)
    finally:
        release.set()
        if maintenance is not None:
            maintenance.join(8.0)
        runtime.close()


def test_custom_idle_wake_gate_and_missing_state_stay_closed(tmp_path: Path) -> None:
    adapter = RouterAdapter()
    loop = make_loop(adapter)
    subagents = SubagentRuntime(
        loop=loop,
        persistence=JsonlSessionPersistence(tmp_path / "gate-sessions"),
        allow_idle_wake=lambda _: False,
    )
    parent = loop.create(Session(SessionHeader(id="idle-parent", created_at=0)), AgentOptions("p", "m")).agent
    adapter.add_any(text_script("child result"))
    try:
        subagents.register(parent)
        activation = subagents.start_activation(SubagentActivationSpec(
            label="idle child", prompt=({"type": "text", "text": "work"},), parent=parent, name="gate-child",
        ))
        assert activation.wait(timeout=5).stop_reason == "completed"
        assert _wait_until(lambda: parent.inbox.has_pending, timeout=5.0), "gated notice was not injected"
        assert parent.status == "idle" and not parent.busy and parent.inbox.has_pending
        assert not any(event.type == "turn/start" for event in parent.session.events)
    finally:
        parent.dispose()
        subagents.shutdown()
    runtime = LocalRuntime(local_settings(tmp_path / "state"))
    try:
        assert runtime._allow_subagent_wake(SimpleNamespace(id="missing")) is False
        session_id = runtime.create_session()["id"]
        real = runtime._states[session_id].agent
        assert runtime._allow_subagent_wake(SimpleNamespace(id=session_id)) is False
        assert runtime._allow_subagent_wake(real) is True
    finally:
        runtime.close()


def test_brief_delegation_prompt_and_subagent_tool_are_enabled(tmp_path: Path) -> None:
    from bookfriend.harness.subagent.control import register_delegate_tool
    from bookfriend.harness.tools import ToolRegistry
    from bookfriend.local.novel_domain import (
        NOVEL_BRIEF_DELEGATION_GUIDANCE,
        create_novel_domain,
    )
    from bookfriend.novel.service import NovelLibrary

    library = NovelLibrary(tmp_path / "library")
    assembly = SimpleNamespace(
        session=Session(SessionHeader(id="brief", created_at=0))
    )
    pack = create_novel_domain(library, orchestration_enabled=True)
    render = pack.prompt_contexts[0].text
    assert callable(render)
    prompt = render(assembly)
    assert NOVEL_BRIEF_DELEGATION_GUIDANCE in prompt
    assert "不要重复小说背景、书友准则或完整用户问题" in prompt
    assert "直接实际调用 subagent" in prompt

    registry = ToolRegistry()
    register_delegate_tool(registry, object())
    tool = registry.get("subagent")
    assert tool is not None
    schema = tool.tool_schema()
    assert "Keep description short" in schema.description
    prompt_arg = schema.parameters["properties"]["prompt"]["description"]
    assert "do not repeat" in prompt_arg

    runtime, _ = make_runtime(tmp_path / "brief-on", subagents_enabled=True)
    try:
        runtime_tool = runtime.tools.get("subagent")
        assert runtime_tool is not None
        assert "Keep description short" in runtime_tool.description
    finally:
        runtime.close()


def test_subagent_summary_cache_preview_and_full_detail(tmp_path: Path) -> None:
    from bookfriend.local.config import SUBAGENT_RESULT_PREVIEW_CHARS

    runtime, adapter = make_runtime(
        tmp_path, router=True, jobs_enabled=False, subagents_enabled=True
    )
    try:
        parent_id = runtime.create_session(mode="research")["id"]
        long_result = "长结论" * 200
        adapter.add(
            parent_id,
            tool_script(
                "call-sub",
                "subagent",
                json.dumps({"description": "long result", "prompt": "find"}),
            ),
            text_script("started"),
            text_script("parent final"),
            text_script("notice handled"),
        )
        adapter.add_any(text_script(long_result))
        runtime.submit(parent_id, "delegate")
        view = wait_view(
            runtime,
            parent_id,
            lambda item: bool(item["subagents"]["subagents"])
            and item["subagents"]["subagents"][0]["status"] == "completed"
            and bool(item["subagents"]["subagents"][0]["resultText"]),
            timeout=8.0,
        )
        child = view["subagents"]["subagents"][0]
        child_id = child["childId"]
        assert len(child["resultText"]) == SUBAGENT_RESULT_PREVIEW_CHARS
        assert child["resultText"].endswith("…")

        detail = runtime.get_subagent(parent_id, child_id)
        assert detail["run"]["resultText"] == long_result

        original_open = runtime.persistence.open
        child_opens: list[str] = []

        def counting_open(session_id: str, *, access: str = "read"):
            if session_id == child_id:
                child_opens.append(session_id)
            return original_open(session_id, access=access)

        runtime.persistence.open = counting_open
        try:
            runtime.subagents_info(parent_id)
            runtime.subagents_info(parent_id)
            runtime.get_session(parent_id)
            assert child_opens == []

            runtime._on_child_events(
                parent_id,
                child_id,
                [SimpleNamespace(type="tool/call")],
            )
            runtime.subagents_info(parent_id)
            assert child_opens == []

            runtime._on_child_events(
                parent_id,
                child_id,
                [SimpleNamespace(type="assistant/message")],
            )
            runtime.subagents_info(parent_id)
            assert len(child_opens) == 1
            runtime.subagents_info(parent_id)
            assert len(child_opens) == 1
        finally:
            runtime.persistence.open = original_open
    finally:
        runtime.close()
