from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from bookfriend.local.config import LocalSettings
from bookfriend.local.runtime import LocalRuntime, view_derived_fields
from bookfriend.local.server import create_app

from support.local import make_runtime, wait_view
from support.loopback import Action, Provider, loopback_endpoint, loopback_runtime
from support.scripted import text_script

BASE = "http://127.0.0.1:8000"
VIEW_KEYS = {
    "id", "title", "status", "messages", "presentations", "usage", "contextTokens",
    "contextWindow", "compactEnabled", "compactThresholdTokens", "compactRetainTokens",
    "compactSummaryMaxTokens", "headroomTokens", "modelConfigured", "needsResume",
    "pendingInputs", "pendingApprovals", "liveText", "interruptedDraft", "jobs",
    "subagents", "streamSeq", "eventCount",
}


def test_health_view_profile_fallbacks_for_unconfigured_and_configured(tmp_path: Path) -> None:
    fake_settings = SimpleNamespace(
        primary=SimpleNamespace(context_window=128_000, max_output_tokens=4096),
        compact_enabled=True,
        compact_headroom_tokens=0,
    )
    fallback = view_derived_fields(
        fake_settings, None, model_configured=False, fallback_to_primary=True
    )
    assert (fallback["contextWindow"], fallback["maxOutputTokens"]) == (128_000, 4096)
    assert fallback["compactEnabled"] is False
    assert fallback["compactThresholdTokens"] is None and fallback["compactRetainTokens"] is None
    direct = view_derived_fields(fake_settings, None, model_configured=False)
    assert direct["contextWindow"] is None and direct["maxOutputTokens"] is None

    unconfigured = LocalRuntime(LocalSettings(data_dir=tmp_path / "unconfigured"))
    try:
        with TestClient(create_app(unconfigured), base_url=BASE) as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            view = client.get(f"/api/sessions/{session_id}").json()
            assert view["modelConfigured"] is False and view["contextWindow"] is None
            assert view["compactEnabled"] is False and view["compactThresholdTokens"] is None
            assert view["compactRetainTokens"] is None and view["compactSummaryMaxTokens"] is None
            health = client.get("/api/health")
            assert health.status_code == 200
            body = health.json()
            assert body["ok"] is True and body["modelConfigured"] is False
            assert body["contextWindow"] is None and body["maxOutputTokens"] is None
            assert body["compactEnabled"] is False and body["compactThresholdTokens"] is None
            assert body["routes"] == []
            assert str(tmp_path) not in health.text and "test-key" not in health.text
            unconfigured_switch = client.put(
                "/api/model", json={"provider": "p", "model": "m"}
            )
            assert unconfigured_switch.status_code == 503
            assert unconfigured_switch.json()["error"]["code"] == "MODEL_NOT_CONFIGURED"
    finally:
        unconfigured.close()

    configured, _adapter = make_runtime(tmp_path / "configured", compact_enabled=True)
    try:
        with TestClient(create_app(configured), base_url=BASE) as client:
            body = client.get("/api/health").json()
            assert body["modelConfigured"] is True
            assert (body["contextWindow"], body["maxOutputTokens"]) == (200_000, 1_024)
            assert body["compactEnabled"] is True
            assert (body["compactThresholdTokens"], body["compactRetainTokens"]) == (160_000, 31_836)
            assert body["compactSummaryMaxTokens"] == 1_024 and body["headroomTokens"] == 0
            assert body["routes"] == [{"provider": "p", "model": "m", "protocol": "chat_completions", "contextWindow": 200_000, "maxOutputTokens": 1_024}]
    finally:
        configured.close()


def test_session_view_derives_once_and_agrees_with_list_and_health(tmp_path: Path) -> None:
    runtime, _adapter = make_runtime(
        tmp_path, [text_script("hello answer")], compact_enabled=True
    )
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            accepted = client.post(
                f"/api/sessions/{session_id}/messages", json={"text": "Hi there"}
            )
            assert accepted.status_code == 202
            view = wait_view(
                runtime, session_id,
                lambda item: item["status"] == "idle"
                and any(message.get("role") == "assistant" for message in item["messages"]),
            )
            assert VIEW_KEYS <= set(view)
            assert view["id"] == session_id and view["title"] == "Hi there"
            assert view["status"] == "idle"
            assert view["messages"][-1]["content"][0]["text"] == "hello answer"
            assert view["usage"] == {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2, "cacheReadTokens": 0, "cacheWriteTokens": 0, "reasoningTokens": 0, "calls": 1, "estimatedCalls": 0}
            assert view["contextTokens"] > 0 and view["contextWindow"] == 200_000
            assert view["compactEnabled"] is True and view["modelConfigured"] is True
            assert (view["compactThresholdTokens"], view["compactRetainTokens"]) == (160_000, 31_836)
            assert view["compactSummaryMaxTokens"] == 1_024
            assert view["needsResume"] is False
            assert view["pendingInputs"] == [] and view["pendingApprovals"] == []
            assert view["interruptedDraft"] is None and view["liveText"] == ""
            assert isinstance(view["presentations"], list)
            assert view["jobs"] == {"enabled": False, "jobs": []}
            assert view["subagents"]["enabled"] is False
            assert view["subagents"]["subagents"] == []
            events = runtime._states[session_id].handle.session.events
            assert view["eventCount"] == len(events)
            entry = client.get("/api/sessions").json()["sessions"][0]
            assert entry["id"] == view["id"] and entry["title"] == view["title"]
            assert entry["status"] == view["status"] and entry["eventCount"] == view["eventCount"]
            assert entry["needsResume"] == view["needsResume"]
            health = client.get("/api/health").json()
            for key in ("modelConfigured", "contextWindow", "compactEnabled", "compactThresholdTokens", "compactRetainTokens", "compactSummaryMaxTokens", "headroomTokens"):
                assert view[key] == health[key], key
            repeat = client.get(f"/api/sessions/{session_id}").json()
            for key in VIEW_KEYS:
                assert repeat[key] == view[key], key
    finally:
        runtime.close()


def test_manual_model_switch_rewires_session_falls_back_and_persists(tmp_path: Path) -> None:
    primary = Provider([Action.text("primary recovered")])
    fallback = Provider([Action.text("fallback ok"), Action.error(500, "fallback down")])
    runtime = loopback_runtime(
        tmp_path,
        loopback_endpoint(primary.url),
        fallback=loopback_endpoint(fallback.url, provider="q", model="m2"),
    )
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            initial = client.get("/api/health").json()
            assert (initial["provider"], initial["model"]) == ("p", "m")
            assert [(item["provider"], item["model"]) for item in initial["routes"]] == [
                ("p", "m"),
                ("q", "m2"),
            ]
            switched = client.put(
                "/api/model",
                json={"provider": "q", "model": "m2", "protocol": "chat_completions"},
            )
            assert switched.status_code == 200
            body = switched.json()
            assert (body["provider"], body["model"], body["protocol"]) == (
                "q",
                "m2",
                "chat_completions",
            )
            invalid = client.put(
                "/api/model", json={"provider": "missing", "model": "m"}
            )
            assert invalid.status_code == 400
            assert invalid.json()["error"]["code"] == "INVALID_REQUEST"
            assert client.put("/api/model", json={"provider": "q"}).status_code == 400
            assert client.post(
                f"/api/sessions/{session_id}/messages", json={"text": "first"}
            ).status_code == 202
            first = wait_view(
                runtime,
                session_id,
                lambda item: item["status"] == "idle"
                and any(m.get("role") == "assistant" for m in item["messages"]),
            )
            assert first["messages"][-1]["content"][0]["text"] == "fallback ok"
            assert primary.requests == [] and len(fallback.requests) == 1
            assert client.post(
                f"/api/sessions/{session_id}/messages", json={"text": "second"}
            ).status_code == 202
            second = wait_view(
                runtime,
                session_id,
                lambda item: item["status"] == "idle"
                and len(
                    [m for m in item["messages"] if m.get("role") == "assistant"]
                )
                == 2,
            )
            assert second["messages"][-1]["content"][0]["text"] == "primary recovered"
            assert len(primary.requests) == 1 and len(fallback.requests) == 2
            selection = (tmp_path / "model-selection.json").read_text(
                encoding="utf-8"
            )
            selection_payload = json.loads(selection)
            assert selection_payload == {
                "provider": "q",
                "model": "m2",
                "protocol": "chat_completions",
            }
            assert "p-key" not in selection
    finally:
        runtime.close()
        primary.close()
        fallback.close()
    restored = loopback_runtime(
        tmp_path,
        loopback_endpoint("http://127.0.0.1:9/v1"),
        fallback=loopback_endpoint(
            "http://127.0.0.1:9/v1", provider="q", model="m2"
        ),
    )
    try:
        assert restored.active_endpoint.provider == "q"
        assert restored.route_plan is not None
        assert restored.route_plan.routes[0].model == "m2"
    finally:
        restored.close()


def test_manual_model_switch_defers_until_running_turn_completes(tmp_path: Path) -> None:
    hold = threading.Event()
    primary = Provider([Action.held("streaming", hold)])
    fallback = Provider([Action.text("fallback next")])
    runtime = loopback_runtime(
        tmp_path,
        loopback_endpoint(primary.url, max_retries=0),
        fallback=loopback_endpoint(fallback.url, provider="q", model="m2"),
    )
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            assert client.post(
                f"/api/sessions/{session_id}/messages", json={"text": "hello"}
            ).status_code == 202
            wait_view(
                runtime,
                session_id,
                lambda item: item["status"] == "running"
                and item["liveText"] == "streaming",
            )
            switched = client.put(
                "/api/model",
                json={"provider": "q", "model": "m2", "protocol": "chat_completions"},
            )
            assert switched.status_code == 200
            assert switched.json()["provider"] == "q"
            hold.set()
            wait_view(runtime, session_id, lambda item: item["status"] == "idle")
            assert client.post(
                f"/api/sessions/{session_id}/messages", json={"text": "second"}
            ).status_code == 202
            second = wait_view(
                runtime,
                session_id,
                lambda item: item["status"] == "idle"
                and any(m.get("role") == "assistant" for m in item["messages"]),
            )
            assert second["messages"][-1]["content"][0]["text"] == "fallback next"
            assert len(primary.requests) == 1 and len(fallback.requests) == 1
    finally:
        hold.set()
        runtime.close()
        primary.close()
        fallback.close()


def test_reopened_session_view_title_and_list_agree(tmp_path: Path) -> None:
    first, _adapter = make_runtime(tmp_path, [text_script("persisted answer")])
    try:
        session_id = first.create_session()["id"]
        first.submit(session_id, "Persisted question")
        original = wait_view(
            first, session_id,
            lambda item: item["status"] == "idle"
            and any(message.get("role") == "assistant" for message in item["messages"]),
        )
    finally:
        first.close()

    second, _unused = make_runtime(tmp_path, [])
    try:
        view = second.get_session(session_id)
        assert view["title"] == "Persisted question"
        assert view["status"] == "idle" and view["needsResume"] is False
        assert [m["role"] for m in view["messages"] if m["role"] != "system"] == ["user", "assistant"]
        assert view["messages"][-1]["content"][0]["text"] == "persisted answer"
        assert view["eventCount"] == original["eventCount"]
        listed = {item["id"]: item for item in second.list_sessions()}
        assert listed[session_id]["title"] == view["title"]
        assert listed[session_id]["status"] == view["status"]
        assert listed[session_id]["eventCount"] == view["eventCount"]
        empty = second.create_session()["id"]
        listed = {item["id"]: item for item in second.list_sessions()}
        assert listed[empty]["title"] == "New chat"
    finally:
        second.close()


def test_snapshot_at_prefix_replay_compaction_and_read_only() -> None:
    from bookfriend.harness.compaction import SummaryOutput, compact_region, select_range
    from bookfriend.harness.meter import TokenMeter
    from bookfriend.harness.session import Session, SessionHeader, interrupted_draft_from_events
    from bookfriend.harness.session.types import SurfaceOp

    def texts(messages):
        return [b["text"] for m in messages for b in m.get("content", []) if b.get("type") == "text"]

    session = Session(SessionHeader(id="snap", created_at=0))
    session.append("turn/start", {"turn": 1})
    old = session.append("user/message", {"role": "user", "content": [{"type": "text", "text": "hello"}]})
    session.append("assistant/stream", {"kind": "text", "delta": "par", "turn": 1, "step": 1})
    session.append("turn/end", {"turn": 1, "reason": {"kind": "error"}})
    before = (session.seq, session.snapshot(), session.derive_messages())
    assert texts(session.snapshot_at(2)[2]) == ["hello"] and texts(session.snapshot_at(1)[2]) == []
    assert session.snapshot_at(0)[:2] == (0, ()) and session.snapshot_at(-5)[0] == 0
    count, events, messages = session.snapshot_at(99)
    assert (count, len(events), texts(messages)) == (4, 4, ["hello"])
    assert interrupted_draft_from_events(events) == {"text": "par", "turn": 1, "reason": "error"}
    assert interrupted_draft_from_events(session.snapshot_at(3)[1]) is None
    assert (session.seq, session.snapshot(), session.derive_messages()) == before
    prefix_count = len(session.events)
    session.append("user/message", {"role": "user", "content": [{"type": "text", "text": "replacement"}]}, surface_op=SurfaceOp("replace", old.seq, old.seq), source_event_seqs=(old.seq,))
    assert texts(session.snapshot_at(prefix_count)[2]) == ["hello"]
    assert texts(session.snapshot_at(prefix_count + 1)[2]) == ["replacement"]
    assert "replacement" in texts(session.derive_messages()) and "hello" not in texts(session.derive_messages())
    compacted = Session(SessionHeader(id="snap-compact", created_at=0))
    compacted.append("turn/start", {"turn": 1})
    compacted.append("user/message", {"role": "user", "content": [{"type": "text", "text": "one " + "a" * 300}]})
    compacted.append("user/message", {"role": "user", "content": [{"type": "text", "text": "two " + "b" * 300}]})
    before_count = len(compacted.events)
    measure = TokenMeter().measure(compacted)
    compact_region(compacted, select_range(compacted, measure.nodes, retain_tokens=0), lambda _input: SummaryOutput(blocks=({"type": "text", "text": "summary"},), provider="p", model="m"), owner=1, stability="whole-surface")
    assert len(compacted.events) == before_count + 4
    assert texts(compacted.snapshot_at(before_count)[2]) == ["one " + "a" * 300, "two " + "b" * 300]
    assert texts(compacted.snapshot_at(before_count + 2)[2]) == ["one " + "a" * 300, "two " + "b" * 300]
    full = compacted.snapshot_at(len(compacted.events))
    assert full[0] == len(compacted.events) and full[2] == compacted.derive_messages()
    assert len(full[2]) == 1 and "summary" in texts(full[2])[0] and "compacted-summary" in texts(full[2])[0]


def test_r2_controlled_commit_and_live_snapshots_match_frames(tmp_path: Path) -> None:
    import threading
    from bookfriend.harness.llm import BlockStart, FinishChunk, Stop, TextDelta, TokenUsage, UsageChunk
    from support.local import drain

    runtime, _adapter = make_runtime(tmp_path / "commit", [text_script("complete answer")])
    entered, release = threading.Event(), threading.Event()
    original_events = runtime._on_events

    def blocked_events(session_id, events):
        if not entered.is_set() and any(event.type == "assistant/message" for event in events):
            entered.set()
            assert release.wait(5.0)
        original_events(session_id, events)

    runtime._on_events = blocked_events
    try:
        sid = runtime.create_session()["id"]
        queue, unsub = runtime.subscribe(sid)
        runtime.submit(sid, "hello")
        assert entered.wait(5.0)
        session_events = runtime._states[sid].handle.session.events
        mid = runtime.get_session(sid)
        assert mid["status"] == "running" and mid["liveText"] == "complete answer"
        assert any(event.type == "assistant/message" for event in session_events)
        assert all(message["role"] != "assistant" for message in mid["messages"])
        assert mid["eventCount"] == len(session_events) - 1
        release.set()
        final = wait_view(runtime, sid, lambda item: item["status"] == "idle" and any(m.get("role") == "assistant" for m in item["messages"]))
        assert final["liveText"] == "" and final["eventCount"] == len(runtime._states[sid].handle.session.events)
        assert [m["content"][0]["text"] for m in final["messages"] if m["role"] == "assistant"] == ["complete answer"]
        frames = drain(queue)
        commit_frame = next(f for f in frames if f.get("type") == "event" and f["event"]["type"] == "assistant/message")
        idle_frames = [f for f in frames if f.get("type") == "status" and f.get("status") == "idle"]
        assert commit_frame["seq"] > mid["streamSeq"]
        assert idle_frames and idle_frames[0]["seq"] > commit_frame["seq"] and final["streamSeq"] >= idle_frames[0]["seq"]
        repeat = runtime.get_session(sid)
        assert repeat["eventCount"] == final["eventCount"] and repeat["messages"] == final["messages"]
        unsub()
    finally:
        runtime.close()

    def slow(options):
        yield BlockStart(index=0, block_type="text")
        yield TextDelta(index=0, text="flow")
        yield TextDelta(index=0, text="ing")
        yield UsageChunk(TokenUsage(input_tokens=1, output_tokens=1))
        yield FinishChunk(Stop())

    runtime2, _adapter2 = make_runtime(tmp_path / "live", [slow])
    live_entered, live_release = threading.Event(), threading.Event()
    original_live = runtime2._on_live

    def blocked_live(session_id, payload):
        if not live_entered.is_set() and payload.get("kind") == "text" and payload.get("delta") == "flow":
            live_entered.set()
            assert live_release.wait(5.0)
        original_live(session_id, payload)

    runtime2._on_live = blocked_live
    try:
        sid2 = runtime2.create_session()["id"]
        queue2, unsub2 = runtime2.subscribe(sid2)
        runtime2.submit(sid2, "hello")
        assert live_entered.wait(5.0)
        live_events = runtime2._states[sid2].handle.session.events
        mid2 = runtime2.get_session(sid2)
        assert mid2["status"] == "running" and mid2["liveText"] == "" and mid2["eventCount"] == len(live_events)
        assert any(e.type == "assistant/stream" and e.data.get("delta") == "flow" for e in live_events)
        live_release.set()
        final2 = wait_view(runtime2, sid2, lambda item: item["status"] == "idle" and any(m.get("role") == "assistant" for m in item["messages"]))
        assert final2["liveText"] == "" and [m["content"][0]["text"] for m in final2["messages"] if m["role"] == "assistant"] == ["flowing"]
        frames2 = drain(queue2)
        floor = mid2["streamSeq"]
        kept = [f for f in frames2 if f["seq"] > floor]
        text_live = [f for f in kept if f.get("type") == "live" and f["delta"].get("kind") == "text"]
        assert "".join(f["delta"]["delta"] for f in text_live) == "flowing"
        assert all(f["seq"] > floor for f in frames2 if f.get("type") == "live")
        assert len([m for m in final2["messages"] if m["role"] == "assistant"]) == 1
        unsub2()
    finally:
        runtime2.close()


def test_tool_progress_live_frames_follow_partial_tool_arguments_and_clear() -> None:
    import threading
    import time
    from bookfriend.harness.agent import AgentOptions
    from bookfriend.harness.llm import (
        BlockEnd,
        BlockStart,
        FinishChunk,
        TextDelta,
        ToolCallBlock,
        ToolCallDelta,
        ToolCalls,
    )
    from bookfriend.harness.tools import ToolRegistry
    from support.scripted import ScriptedAdapter, make_loop, make_session, text_script, user_text
    from support.tools import make_tool

    gate = threading.Event()
    started = threading.Event()

    def slow_tool(_options):
        yield BlockStart(index=0, block_type="text")
        yield TextDelta(index=0, text="我先查")
        yield BlockStart(index=1, block_type="tool-call")
        yield ToolCallDelta(
            index=1,
            id="call-1",
            name="echo",
            arguments_delta='{"description":"查证早期',
        )
        started.set()
        assert gate.wait(3.0)
        yield ToolCallDelta(
            index=1,
            id="call-1",
            name="echo",
            arguments_delta='培育线","prompt":"细节"}',
        )
        yield BlockStart(index=2, block_type="tool-call")
        yield ToolCallDelta(
            index=2,
            id="call-2",
            name="echo",
            arguments_delta='{"query":"郭靖 帮助"}',
        )
        yield BlockEnd(
            index=1,
            block=ToolCallBlock(
                id="call-1",
                name="echo",
                arguments='{"description":"查证早期培育线","prompt":"细节"}',
            ),
        )
        yield BlockEnd(
            index=2,
            block=ToolCallBlock(
                id="call-2",
                name="echo",
                arguments='{"query":"郭靖 帮助"}',
            ),
        )
        yield FinishChunk(ToolCalls())

    registry = ToolRegistry()
    registry.register(
        make_tool(
            "echo",
            lambda args, _ctx: {"text": str(args.get("description") or args.get("query") or "")},
            parameters={
                "type": "object",
                "properties": {
                    "description": {"type": "string"},
                    "prompt": {"type": "string"},
                    "query": {"type": "string"},
                },
            },
        )
    )
    live: list[dict] = []

    def listener(_session_id, payload):
        live.append(payload)

    adapter = ScriptedAdapter([slow_tool, text_script("done")])
    session = make_session()
    agent = make_loop(
        adapter, registry=registry, live_stream_listener=listener
    ).create(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("hi"))
    assert started.wait(3.0)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and not any(
        payload.get("kind") == "tool" and payload.get("index") == 1 for payload in live
    ):
        time.sleep(0.01)
    first = [payload for payload in live if payload.get("kind") == "tool" and payload.get("index") == 1]
    assert first and first[0]["phase"] == "preparing"
    assert first[0]["callId"] == "call-1" and first[0]["name"] == "echo"
    assert first[0]["detail"] == "查证早期" and first[0]["argsComplete"] is False
    assert first[0]["argsChars"] > 0 and first[0]["turn"] == 1 and first[0]["step"] == 1
    gate.set()
    agent.when_idle()
    tool_frames = [payload for payload in live if payload.get("kind") == "tool"]
    ready = [payload for payload in tool_frames if payload.get("index") == 1 and payload.get("phase") == "ready"]
    assert ready and ready[-1]["detail"] == "查证早期培育线"
    assert ready[-1]["argsComplete"] is True and ready[-1]["argsChars"] > len('{"description":"查证早期')
    second = [payload for payload in tool_frames if payload.get("index") == 2]
    assert second and second[0]["callId"] == "call-2" and second[0]["detail"] == "郭靖 帮助"
    assert tool_frames[-1] == {"turn": 1, "step": 1, "kind": "tool", "phase": "clear"}
    stream_events = [event for event in session.events if event.type == "assistant/stream"]
    assert all(event.data.get("kind") in {"text", "reasoning"} for event in stream_events)
    assistant_events = [event for event in session.events if event.type == "assistant/message"]
    assert len(assistant_events) == 2


def test_three_configured_routes_health_and_switch(tmp_path: Path) -> None:
    primary = Provider([Action.text("primary")])
    fallback = Provider([Action.text("fallback")])
    third = Provider([Action.text("third")])
    runtime = LocalRuntime(
        LocalSettings(
            data_dir=tmp_path,
            compact_enabled=False,
            jobs_enabled=False,
            subagents_enabled=False,
            primary=loopback_endpoint(primary.url),
            fallback=loopback_endpoint(fallback.url, provider="q", model="m2"),
            third=loopback_endpoint(third.url, provider="r", model="m3"),
        )
    )
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            health = client.get("/api/health").json()
            assert [(item["provider"], item["model"]) for item in health["routes"]] == [
                ("p", "m"),
                ("q", "m2"),
                ("r", "m3"),
            ]
            switched = client.put(
                "/api/model",
                json={"provider": "r", "model": "m3", "protocol": "chat_completions"},
            )
            assert switched.status_code == 200
            body = switched.json()
            assert (body["provider"], body["model"]) == ("r", "m3")
            assert runtime.route_plan is not None
            assert [(route.provider, route.model) for route in runtime.route_plan.routes] == [
                ("r-chat", "m3"),
                ("p-chat", "m"),
                ("q-chat", "m2"),
            ]
    finally:
        runtime.close()
        primary.close()
        fallback.close()
        third.close()
