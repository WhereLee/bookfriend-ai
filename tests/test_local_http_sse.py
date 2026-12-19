from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from bookfriend.harness.domain import DomainPack
from bookfriend.harness.llm import BlockStart, FinishChunk, Stop, TextBlock, TextDelta, TokenUsage, UsageChunk
from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.server import create_app

from support.local import drain, local_settings, make_runtime, serve, wait_view
from support.scripted import text_script, tool_script
from support.tools import make_tool

BASE = "http://127.0.0.1:8000"


def _writer_pack(calls: list[str]) -> DomainPack:
    writer = make_tool(
        "writer",
        execute=lambda args, _ctx: calls.append("writer") or {"text": args["text"]},
        render=lambda _args, value: (TextBlock(value["text"]),),
        read_only=False,
    )
    return DomainPack(id="write", tools=(writer,))


def _parse(stream):
    for line in stream:
        if line.startswith("data: "):
            yield json.loads(line[6:])


def test_web_approval_allow_once_duplicate_and_cancel_cleanup(tmp_path: Path) -> None:
    calls: list[str] = []
    runtime, _adapter = make_runtime(
        tmp_path / "allow",
        [tool_script("call-w", "writer", json.dumps({"text": "hello"})), text_script("done")],
        domains=(_writer_pack(calls),),
    )
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            queue, unsubscribe = runtime.subscribe(session_id)
            sent = client.post(f"/api/sessions/{session_id}/messages", json={"text": "write it"})
            assert sent.status_code == 202
            pending = wait_view(runtime, session_id, lambda item: bool(item["pendingApprovals"]))
            approval = pending["pendingApprovals"][0]
            assert approval["toolName"] == "writer" and approval["sessionId"] == session_id
            assert approval["callId"] == "call-w" and approval["arguments"] == {"text": "hello"}
            assert calls == []
            events = drain(queue)
            assert any(
                item.get("type") == "approval" and item["approval"]["id"] == approval["id"]
                for item in events
            )
            resolved = client.post(
                f"/api/sessions/{session_id}/approvals/{approval['id']}",
                json={"decision": "allow"},
            )
            assert resolved.status_code == 200
            assert resolved.json() == {
                "resolved": True, "sessionId": session_id,
                "approvalId": approval["id"], "outcome": "allow_once",
            }
            duplicate = client.post(
                f"/api/sessions/{session_id}/approvals/{approval['id']}",
                json={"decision": "allow"},
            )
            assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "APPROVAL_NOT_PENDING"
            invalid = client.post(
                f"/api/sessions/{session_id}/approvals/apr_missing", json={"decision": "maybe"}
            )
            assert invalid.status_code == 400 and invalid.json()["error"]["code"] == "INVALID_REQUEST"
            view = wait_view(
                runtime, session_id,
                lambda item: item["status"] == "idle"
                and any(message.get("role") == "assistant" for message in item["messages"]),
            )
            assert calls == ["writer"] and view["pendingApprovals"] == []
            assert view["messages"][-1]["content"][0]["text"] == "done"
            resolved_events = [
                item for item in drain(queue) if item.get("type") == "approval_resolved"
            ]
            assert resolved_events and resolved_events[0]["outcome"] == "allow_once"
            unsubscribe()
    finally:
        runtime.close()

    calls2: list[str] = []
    runtime2, _adapter = make_runtime(
        tmp_path / "cancel",
        [tool_script("call-w", "writer", json.dumps({"text": "hello"})), text_script("never")],
        domains=(_writer_pack(calls2),),
    )
    try:
        with TestClient(create_app(runtime2), base_url=BASE) as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            queue, unsubscribe = runtime2.subscribe(session_id)
            assert client.post(
                f"/api/sessions/{session_id}/messages", json={"text": "write it"}
            ).status_code == 202
            wait_view(runtime2, session_id, lambda item: bool(item["pendingApprovals"]))
            cancelled = client.post(f"/api/sessions/{session_id}/cancel")
            assert cancelled.status_code == 200 and cancelled.json() == {"cancelled": True}
            view = wait_view(runtime2, session_id, lambda item: item["status"] == "idle")
            assert view["pendingApprovals"] == [] and calls2 == []
            assert any(
                item.get("type") == "approval_resolved" and item.get("outcome") == "cancelled"
                for item in drain(queue)
            )
            unsubscribe()
    finally:
        runtime2.close()


def test_real_sse_streams_snapshot_seq_and_reconnect(tmp_path: Path) -> None:
    runtime, _adapter = make_runtime(tmp_path, [text_script("sse answer")])
    try:
        with serve(runtime) as base:
            created = httpx.post(f"{base}/api/sessions", json={}, timeout=5.0)
            assert created.status_code == 201
            session_id = created.json()["id"]
            got_snapshot = threading.Event()

            def send() -> None:
                assert got_snapshot.wait(3.0)
                response = httpx.post(
                    f"{base}/api/sessions/{session_id}/messages",
                    json={"text": "hello sse"}, timeout=5.0,
                )
                assert response.status_code == 202

            sender = threading.Thread(target=send, daemon=True)
            sender.start()
            payloads: list[dict] = []
            raw_lines: list[str] = []
            timeout = httpx.Timeout(connect=2.0, read=8.0, write=2.0, pool=2.0)
            with httpx.Client(timeout=timeout) as client:
                with client.stream("GET", f"{base}/api/sessions/{session_id}/events") as response:
                    assert response.status_code == 200
                    assert response.headers["content-type"].startswith("text/event-stream")
                    snapshot_seen = False
                    for line in response.iter_lines():
                        raw_lines.append(line)
                        if not line.startswith("data: "):
                            continue
                        payload = json.loads(line[6:])
                        payloads.append(payload)
                        if payload.get("type") == "snapshot":
                            snapshot_seen = True
                            got_snapshot.set()
                            assert payload["streamSeq"] >= 0 and payload["messages"] == []
                        if (
                            snapshot_seen and payload.get("type") == "status"
                            and payload.get("status") == "idle"
                            and any(
                                item.get("type") == "event"
                                and item.get("event", {}).get("type") == "assistant/message"
                                for item in payloads
                            )
                        ):
                            break
            sender.join(3.0)
            assert not sender.is_alive() and payloads[0]["type"] == "snapshot"
            seqs = [p["seq"] for p in payloads if isinstance(p.get("seq"), int)]
            assert seqs == sorted(seqs) and len(seqs) == len(set(seqs))
            assert any(p.get("type") == "live" for p in payloads)
            statuses = [p for p in payloads if p.get("type") == "status"]
            assert [item["status"] for item in statuses] == ["running", "idle"]
            assert any(line.startswith("id: ") for line in raw_lines)
            with httpx.Client(timeout=timeout) as client:
                with client.stream("GET", f"{base}/api/sessions/{session_id}/events") as response:
                    snapshot = next(_parse(response.iter_lines()))
                    assert snapshot["type"] == "snapshot"
                    assert snapshot["messages"][-1]["role"] == "assistant"
                    assert snapshot["messages"][-1]["content"][0]["text"] == "sse answer"
                    assert snapshot["needsResume"] is False
                    assert snapshot["streamSeq"] >= max(seqs)
    finally:
        runtime.close()


def test_real_sse_overflow_emits_canonical_frame(tmp_path: Path) -> None:
    runtime = LocalRuntime(local_settings(tmp_path, sse_queue_max_events=1))
    try:
        with serve(runtime) as base:
            sid = httpx.post(f"{base}/api/sessions", json={}, timeout=5.0).json()["id"]
            frames: list[dict] = []
            got_snapshot = threading.Event()

            def reader() -> None:
                timeout = httpx.Timeout(connect=2.0, read=10.0, write=2.0, pool=2.0)
                with httpx.Client(timeout=timeout) as client:
                    with client.stream("GET", f"{base}/api/sessions/{sid}/events") as response:
                        for line in response.iter_lines():
                            if not line.startswith("data: "):
                                continue
                            payload = json.loads(line[6:])
                            frames.append(payload)
                            if payload.get("type") == "snapshot":
                                got_snapshot.set()
                            if payload.get("code") == "SSE_OVERFLOW":
                                break

            read_thread = threading.Thread(target=reader, daemon=True)
            read_thread.start()
            assert got_snapshot.wait(5.0)
            time.sleep(0.1)
            for name in ("one", "two", "three", "four", "five"):
                runtime._publish(sid, {"type": name})
            read_thread.join(10.0)
            assert not read_thread.is_alive()
            overflow = [frame for frame in frames if frame.get("code") == "SSE_OVERFLOW"]
            assert len(overflow) == 1
            frame = overflow[0]
            assert frame["type"] == "error" and frame["sessionId"] == sid
            assert frame["severity"] == "error" and frame["retryable"] is True
            assert "overflow" in frame["message"] and "reconnect" in frame["message"]
            assert set(frame) == {"type", "sessionId", "code", "message", "retryable", "severity"}
    finally:
        runtime.close()


def test_compact_disabled_and_running_map_to_conflict_codes(tmp_path: Path) -> None:
    disabled, _adapter = make_runtime(tmp_path / "disabled", compact_enabled=False)
    try:
        with TestClient(create_app(disabled), base_url=BASE) as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            response = client.post(f"/api/sessions/{session_id}/compact")
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "COMPACTION_DISABLED"
            assert response.json()["error"]["retryable"] is False
    finally:
        disabled.close()

    started = threading.Event()

    def slow(options):
        yield TextDelta(index=0, text="partial")
        started.set()
        options.cancel.wait(2.0)

    running, _adapter = make_runtime(tmp_path / "running", [slow], compact_enabled=True)
    try:
        with TestClient(create_app(running), base_url=BASE) as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            client.post(f"/api/sessions/{session_id}/messages", json={"text": "hello"})
            assert started.wait(2.0)
            response = client.post(f"/api/sessions/{session_id}/compact")
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "AGENT_BUSY"
            assert response.json()["error"]["retryable"] is True
            assert client.post(f"/api/sessions/{session_id}/cancel").json() == {"cancelled": True}
            wait_view(running, session_id, lambda item: item["status"] == "idle")
    finally:
        running.close()


def test_real_sse_midstream_snapshot_and_first_frame_floor(tmp_path: Path) -> None:
    early_ready, release_second = threading.Event(), threading.Event()

    def slow(options):
        yield BlockStart(index=0, block_type="text")
        yield TextDelta(index=0, text="early")
        early_ready.set()
        assert release_second.wait(5.0)
        yield TextDelta(index=0, text="late")
        yield UsageChunk(TokenUsage(input_tokens=1, output_tokens=1))
        yield FinishChunk(Stop())

    runtime, _adapter = make_runtime(tmp_path / "mid", [slow])
    timeout = httpx.Timeout(connect=2.0, read=8.0, write=2.0, pool=2.0)
    try:
        with serve(runtime) as base:
            sid = httpx.post(f"{base}/api/sessions", json={}, timeout=5.0).json()["id"]
            assert httpx.post(f"{base}/api/sessions/{sid}/messages", json={"text": "go"}, timeout=5.0).status_code == 202
            assert early_ready.wait(5.0)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and runtime.get_session(sid)["liveText"] != "early":
                time.sleep(0.01)
            assert runtime.get_session(sid)["liveText"] == "early"
            payloads = []
            with httpx.Client(timeout=timeout) as client:
                with client.stream("GET", f"{base}/api/sessions/{sid}/events") as response:
                    assert response.status_code == 200
                    snapshot = None
                    for line in response.iter_lines():
                        if not line.startswith("data: "):
                            continue
                        payload = json.loads(line[6:])
                        payloads.append(payload)
                        if payload.get("type") == "snapshot":
                            snapshot = payload
                            release_second.set()
                        elif snapshot is not None and payload.get("type") == "status" and payload.get("status") == "idle":
                            break
            assert snapshot is not None and payloads[0]["type"] == "snapshot"
            assert snapshot["status"] == "running" and snapshot["liveText"] == "early"
            assert all(m.get("role") != "assistant" for m in snapshot["messages"])
            floor = snapshot["streamSeq"]
            later = payloads[1:]
            assert all(isinstance(p.get("seq"), int) and p["seq"] > floor for p in later)
            seqs = [p["seq"] for p in later]
            assert seqs == sorted(seqs) and len(seqs) == len(set(seqs))
            deltas = "".join(p["delta"].get("delta", "") for p in later if p.get("type") == "live" and p["delta"].get("kind") == "text")
            assert deltas == "late"
            assert any(p.get("type") == "event" and p["event"]["type"] == "assistant/message" for p in later)
            final = runtime.get_session(sid)
            assert final["status"] == "idle" and final["liveText"] == ""
            assistants = [m for m in final["messages"] if m.get("role") == "assistant"]
            assert len(assistants) == 1 and assistants[0]["content"][0]["text"] == "earlylate"
            idle_frames = [p for p in later if p.get("type") == "status" and p.get("status") == "idle"]
            assert idle_frames and final["streamSeq"] >= idle_frames[0]["seq"]
            sid2 = httpx.post(f"{base}/api/sessions", json={}, timeout=5.0).json()["id"]
            original_get = runtime.get_session
            hooked = {}

            def hooked_get(session_id):
                if session_id == sid2 and not hooked:
                    hooked["armed"] = True
                    runtime._publish(sid2, {"type": "ping", "tag": "old-1"})
                    runtime._publish(sid2, {"type": "ping", "tag": "old-2"})
                    snap = original_get(session_id)
                    runtime._publish(sid2, {"type": "ping", "tag": "after-snapshot"})
                    return snap
                return original_get(session_id)

            runtime.get_session = hooked_get
            try:
                seen = []
                with httpx.Client(timeout=timeout) as client:
                    with client.stream("GET", f"{base}/api/sessions/{sid2}/events") as response:
                        for line in response.iter_lines():
                            if not line.startswith("data: "):
                                continue
                            payload = json.loads(line[6:])
                            seen.append(payload)
                            if payload.get("tag") == "after-snapshot":
                                break
                assert seen and seen[0]["type"] == "snapshot"
                assert any(p.get("tag") == "after-snapshot" and p["seq"] > seen[0]["streamSeq"] for p in seen)
                assert not any(p.get("tag") in {"old-1", "old-2"} for p in seen)
                assert all(p["seq"] > seen[0]["streamSeq"] for p in seen[1:])
            finally:
                runtime.get_session = original_get
    finally:
        runtime.close()
