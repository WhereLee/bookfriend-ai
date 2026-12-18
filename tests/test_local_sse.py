from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path
from typing import Iterator

import httpx
import uvicorn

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


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _parse(stream: Iterator[str]) -> Iterator[dict]:
    for line in stream:
        if not line.startswith("data: "):
            continue
        yield json.loads(line[6:])


def _serve(
    tmp_path: Path,
    scripts: list[object],
    *,
    domains: tuple[DomainPack, ...] = (),
) -> tuple[uvicorn.Server, threading.Thread, LocalRuntime, int]:
    adapter = ScriptedAdapter(
        scripts, policy=RetryPolicy(max_retries=0, timeout_max_retries=0)
    )
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    settings = LocalSettings(
        data_dir=tmp_path,
        host="127.0.0.1",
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
        compact_enabled=False,
        jobs_enabled=False,
        subagents_enabled=False,
    )
    runtime = LocalRuntime(
        settings,
        llm=llm,
        route_plan=RoutePlan(routes=(Route("p", "m"),)),
        domains=domains,
    )
    app = create_app(runtime)
    port = _free_port()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 8.0
    url = f"http://127.0.0.1:{port}"
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{url}/api/health", timeout=0.5).status_code == 200:
                return server, thread, runtime, port
        except httpx.HTTPError:
            time.sleep(0.05)
    raise AssertionError("uvicorn did not start")


def _stop(server: uvicorn.Server, thread: threading.Thread) -> None:
    server.should_exit = True
    thread.join(8.0)
    assert not thread.is_alive()


def test_real_sse_streams_snapshot_events_and_reconnect(tmp_path: Path) -> None:
    server, thread, runtime, port = _serve(
        tmp_path, [text_script("sse answer")]
    )
    base = f"http://127.0.0.1:{port}"
    try:
        created = httpx.post(f"{base}/api/sessions", json={}, timeout=5.0)
        assert created.status_code == 201
        session_id = created.json()["id"]
        got_snapshot = threading.Event()

        def send() -> None:
            assert got_snapshot.wait(3.0)
            response = httpx.post(
                f"{base}/api/sessions/{session_id}/messages",
                json={"text": "hello sse"},
                timeout=5.0,
            )
            assert response.status_code == 202

        sender = threading.Thread(target=send, daemon=True)
        sender.start()
        payloads: list[dict] = []
        raw_lines: list[str] = []
        timeout = httpx.Timeout(connect=2.0, read=8.0, write=2.0, pool=2.0)
        with httpx.Client(timeout=timeout) as client:
            with client.stream(
                "GET", f"{base}/api/sessions/{session_id}/events"
            ) as response:
                assert response.status_code == 200
                assert response.headers["content-type"].startswith(
                    "text/event-stream"
                )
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
                        assert payload["streamSeq"] >= 0
                        assert payload["messages"] == []
                    if (
                        snapshot_seen
                        and payload.get("type") == "status"
                        and payload.get("status") == "idle"
                        and any(
                            item.get("type") == "event"
                            and item.get("event", {}).get("type")
                            == "assistant/message"
                            for item in payloads
                        )
                    ):
                        break
        sender.join(3.0)
        assert not sender.is_alive()
        assert payloads[0]["type"] == "snapshot"
        seqs = [
            payload["seq"]
            for payload in payloads
            if isinstance(payload.get("seq"), int)
        ]
        assert seqs == sorted(seqs)
        assert len(seqs) == len(set(seqs))
        assert any(payload.get("type") == "live" for payload in payloads)
        status_events = [
            payload for payload in payloads if payload.get("type") == "status"
        ]
        assert [item["status"] for item in status_events] == ["running", "idle"]
        # The stream uses SSE ids and the snapshot carries the watermark.
        assert any(line.startswith("id: ") for line in raw_lines)

        with httpx.Client(timeout=timeout) as client:
            with client.stream(
                "GET", f"{base}/api/sessions/{session_id}/events"
            ) as response:
                snapshot = next(_parse(response.iter_lines()))
                assert snapshot["type"] == "snapshot"
                assert snapshot["messages"][-1]["role"] == "assistant"
                assert snapshot["messages"][-1]["content"][0]["text"] == (
                    "sse answer"
                )
                assert snapshot["needsResume"] is False
                assert snapshot["streamSeq"] >= max(seqs)
    finally:
        _stop(server, thread)
        runtime.close()


def test_subscriber_overflow_is_bounded_and_marks_overflow(
    tmp_path: Path,
) -> None:
    settings = LocalSettings(
        data_dir=tmp_path,
        compact_enabled=False,
        jobs_enabled=False,
        subagents_enabled=False,
        sse_queue_max_events=1,
    )
    runtime = LocalRuntime(settings)
    try:
        session_id = runtime.create_session()["id"]
        subscriber, unsubscribe = runtime.subscribe(session_id)
        runtime._publish(session_id, {"type": "one"})
        runtime._publish(session_id, {"type": "two"})
        assert subscriber.overflow is True
        assert subscriber.get_nowait()["seq"] == 1
        assert session_id not in runtime._subscribers
        unsubscribe()
    finally:
        runtime.close()


def test_real_sse_approval_flow_and_snapshot_presentations(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    pack = DomainPack(id="write", tools=(_tool("writer", read_only=False, calls=calls),))
    server, thread, runtime, port = _serve(
        tmp_path,
        [
            tool_script("call-w", "writer", json.dumps({"text": "x"})),
            text_script("done"),
        ],
        domains=(pack,),
    )
    base = f"http://127.0.0.1:{port}"
    try:
        created = httpx.post(f"{base}/api/sessions", json={}, timeout=5.0)
        assert created.status_code == 201
        session_id = created.json()["id"]
        got_snapshot = threading.Event()

        def send() -> None:
            assert got_snapshot.wait(3.0)
            response = httpx.post(
                f"{base}/api/sessions/{session_id}/messages",
                json={"text": "write sse"},
                timeout=5.0,
            )
            assert response.status_code == 202

        sender = threading.Thread(target=send, daemon=True)
        sender.start()
        payloads: list[dict] = []
        timeout = httpx.Timeout(connect=2.0, read=10.0, write=2.0, pool=2.0)
        with httpx.Client(timeout=timeout) as client:
            with client.stream(
                "GET", f"{base}/api/sessions/{session_id}/events"
            ) as response:
                assert response.status_code == 200
                for line in response.iter_lines():
                    if not line.startswith("data: "):
                        continue
                    payload = json.loads(line[6:])
                    payloads.append(payload)
                    if payload.get("type") == "snapshot":
                        got_snapshot.set()
                        assert payload["pendingApprovals"] == []
                    if payload.get("type") == "approval":
                        approval = payload["approval"]
                        assert approval["toolName"] == "writer"
                        assert approval["arguments"] == {"text": "x"}
                        resolved = httpx.post(
                            f"{base}/api/sessions/{session_id}/approvals/{approval['id']}",
                            json={"decision": "allow"},
                            timeout=5.0,
                        )
                        assert resolved.status_code == 200
                        assert resolved.json()["outcome"] == "allow_once"
                    if (
                        any(
                            item.get("type") == "approval_resolved"
                            and item.get("outcome") == "allow_once"
                            for item in payloads
                        )
                        and payload.get("type") == "status"
                        and payload.get("status") == "idle"
                    ):
                        break
        sender.join(3.0)
        assert not sender.is_alive()
        assert calls == ["writer"]
        assert any(
            item.get("type") == "approval"
            and item["approval"]["toolName"] == "writer"
            for item in payloads
        )
        assert any(
            item.get("type") == "approval_resolved"
            and item.get("outcome") == "allow_once"
            for item in payloads
        )
        with httpx.Client(timeout=timeout) as client:
            with client.stream(
                "GET", f"{base}/api/sessions/{session_id}/events"
            ) as response:
                snapshot = next(_parse(response.iter_lines()))
                assert snapshot["type"] == "snapshot"
                assert snapshot["pendingApprovals"] == []
                assert snapshot["presentations"][0]["callId"] == "call-w"
                assert snapshot["presentations"][0]["status"] == "done"
                assert snapshot["presentations"][0]["isError"] is False
                assert snapshot["messages"][-1]["role"] == "assistant"
                assert snapshot["messages"][-1]["content"][0]["text"] == "done"
    finally:
        _stop(server, thread)
        runtime.close()
