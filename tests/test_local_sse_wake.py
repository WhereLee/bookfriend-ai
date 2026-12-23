from __future__ import annotations

import json
import queue
import threading
import time
from pathlib import Path

import httpx

from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.sse import SubscriptionBuffer

from support.local import local_settings, serve


def test_subscription_buffer_wake_and_runtime_overflow_notify(tmp_path: Path) -> None:
    buffer = SubscriptionBuffer(maxsize=1)
    wakes: list[int] = []
    buffer.set_wake(lambda: wakes.append(1))
    buffer.put_nowait({"seq": 1})
    assert wakes == [1]
    try:
        buffer.put_nowait({"seq": 2})
    except queue.Full:
        pass
    else:
        raise AssertionError("overflowing put did not raise")
    assert wakes == [1]
    runtime = LocalRuntime(
        local_settings(tmp_path, sse_queue_max_events=1, subagents_enabled=False)
    )
    try:
        sid = runtime.create_session()["id"]
        subscriber, unsubscribe = runtime.subscribe(sid)
        notified = threading.Event()
        subscriber.set_wake(notified.set)
        runtime._publish(sid, {"type": "one"})
        runtime._publish(sid, {"type": "two"})
        assert subscriber.overflow is True
        assert notified.is_set()
        assert sid not in runtime._subscribers
        unsubscribe()
    finally:
        runtime.close()


def test_real_sse_wakes_immediately_without_waiting_for_poll_interval(
    tmp_path: Path,
) -> None:
    runtime = LocalRuntime(
        local_settings(
            tmp_path,
            sse_poll_s=5.0,
            sse_heartbeat_s=30.0,
            subagents_enabled=False,
        )
    )
    try:
        with serve(runtime) as base:
            sid = httpx.post(f"{base}/api/sessions", json={}, timeout=5.0).json()["id"]
            seen: list[dict] = []
            got_snapshot = threading.Event()

            def reader() -> None:
                timeout = httpx.Timeout(connect=2.0, read=4.0, write=2.0, pool=2.0)
                with httpx.Client(timeout=timeout) as client:
                    with client.stream(
                        "GET", f"{base}/api/sessions/{sid}/events"
                    ) as response:
                        for line in response.iter_lines():
                            if not line.startswith("data: "):
                                continue
                            payload = json.loads(line[6:])
                            seen.append(payload)
                            if payload.get("type") == "snapshot":
                                got_snapshot.set()
                            if payload.get("tag") == "after":
                                break

            thread = threading.Thread(target=reader, daemon=True)
            thread.start()
            assert got_snapshot.wait(3.0)
            started = time.monotonic()
            runtime._publish(sid, {"type": "ping", "tag": "after"})
            thread.join(3.0)
            assert not thread.is_alive()
            assert time.monotonic() - started < 2.0
            assert any(
                frame.get("type") == "ping" and frame.get("tag") == "after"
                for frame in seen
            )
    finally:
        runtime.close()
