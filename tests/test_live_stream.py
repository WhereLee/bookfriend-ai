from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from quota_helpers import FakeQuotaClient, make_runtime
from starlette.websockets import WebSocketDisconnect
from v1_04_helpers import text_script

from bookfriend.harness.api import (
    HarnessSessionService,
    MuxConnection,
    Outbox,
    OutboxOverflow,
    outbox_metrics,
)
from bookfriend.harness.api.fastapi import create_app, create_router
from bookfriend.harness.api.protocol import (
    ProtocolError,
    decode_client_frame,
    decode_server_frame,
)
from bookfriend.harness.session import (
    JsonlSessionPersistence,
    Session,
    SessionHeader,
)


def _service(tmp_path: Path) -> tuple[HarnessSessionService, object]:
    persistence = JsonlSessionPersistence(tmp_path / "sessions")
    handle = persistence.create(
        SessionHeader(
            id="s1", created_at=0, metadata={"bookId": "b1", "title": "直播"}
        )
    )
    handle.session.append("turn/start", {"turn": 1})
    handle.session.append("user/message", {"id": "u1", "role": "user", "content": []})
    handle.session.flush()
    read = persistence.open("s1", access="read")
    service = HarnessSessionService()
    service.register(read.session)
    return service, read


def test_live_frame_protocol_round_trip():
    frame = {
        "type": "live",
        "streamId": "st1",
        "generation": 2,
        "sessionId": "s1",
        "turn": 1,
        "step": 2,
        "kind": "reasoning",
        "delta": "想",
    }
    assert decode_server_frame(frame) == frame
    with pytest.raises(ProtocolError):
        decode_server_frame({**frame, "kind": "tool"})
    with pytest.raises(ProtocolError):
        decode_server_frame({**frame, "delta": ""})
    with pytest.raises(ProtocolError):
        decode_client_frame(
            {
                "type": "open",
                "streamId": "st1",
                "sessionId": "s1",
                "live": "yes",
            }
        )


def test_mux_live_only_reaches_accepted_streams(tmp_path):
    service, read = _service(tmp_path)
    try:
        connection = MuxConnection(service)
        opened = connection.handle(
            {
                "type": "open",
                "streamId": "st1",
                "sessionId": "s1",
                "live": True,
            }
        )[0]
        payload = {"turn": 1, "step": 1, "kind": "text", "delta": "流"}
        assert connection.live("s1", payload) == []
        connection.handle(
            {
                "type": "accept",
                "streamId": "st1",
                "generation": opened["generation"],
                "seq": opened["seq"],
            }
        )
        live = connection.live("s1", payload)
        assert len(live) == 1
        assert decode_server_frame(live[0]) == live[0]
        assert connection.live("s1", {**payload, "delta": ""}) == []
        assert connection.live("other", payload) == []

        legacy = MuxConnection(service)
        legacy_open = legacy.handle(
            {"type": "open", "streamId": "legacy", "sessionId": "s1"}
        )[0]
        legacy.handle(
            {
                "type": "accept",
                "streamId": "legacy",
                "generation": legacy_open["generation"],
                "seq": legacy_open["seq"],
            }
        )
        assert legacy.live("s1", payload) == []
        legacy.close()

        narrowed = MuxConnection(service)
        narrowed_open = narrowed.handle(
            {
                "type": "open",
                "streamId": "st2",
                "sessionId": "s1",
                "keys": ["transcript"],
                "live": True,
            }
        )[0]
        narrowed.handle(
            {
                "type": "accept",
                "streamId": "st2",
                "generation": narrowed_open["generation"],
                "seq": narrowed_open["seq"],
            }
        )
        assert narrowed.live("s1", payload) == []
        narrowed.close()
        connection.close()
    finally:
        service.unregister("s1")
        read.close()


def test_websocket_forwards_live_frames(tmp_path):
    service, read = _service(tmp_path)
    app = create_app(service)
    try:
        with TestClient(app) as client:
            with client.websocket_connect("/api/remote.mux") as ws:
                ws.send_json(
                    {
                        "type": "open",
                        "streamId": "st1",
                        "sessionId": "s1",
                        "live": True,
                    }
                )
                opened = ws.receive_json()
                assert opened["type"] == "open"
                ws.send_json(
                    {
                        "type": "accept",
                        "streamId": "st1",
                        "generation": opened["generation"],
                        "seq": opened["seq"],
                    }
                )
                service.publish_live(
                    "s1",
                    {"turn": 1, "step": 1, "kind": "text", "delta": "流"},
                )
                frame = ws.receive_json()
                assert frame["type"] == "live"
                assert frame["delta"] == "流"
                assert frame["streamId"] == "st1"
                assert frame["sessionId"] == "s1"
    finally:
        service.unregister("s1")
        read.close()


def test_production_turn_keeps_stream_transient(tmp_path):
    harness, _record, _adapter = make_runtime(
        tmp_path, [text_script("答")], FakeQuotaClient()
    )
    live: list[tuple[str, dict]] = []
    unsubscribe = harness.service.subscribe_live(
        lambda session_id, payload: live.append((session_id, payload))
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(
            session_id, "问", client_message_id="live-1", user_id=7
        )
        runtime._agent.when_idle()
        events = list(runtime.session.events)
        assert not [event for event in events if event.type == "assistant/stream"]
        assert [event for event in events if event.type == "assistant/message"]
        text = "".join(
            payload["delta"]
            for _session_id, payload in live
            if payload["kind"] == "text"
        )
        assert text == "答"
    finally:
        unsubscribe()
        harness.close()


def _mux_endpoint(service: HarnessSessionService):
    router = create_router(service)
    return next(
        route.endpoint
        for route in router.routes
        if getattr(route, "path", "") == "/api/remote.mux"
    )


def _live_service() -> HarnessSessionService:
    session = Session(SessionHeader(id="s1", created_at=0))
    session.append("turn/start", {"turn": 1})
    session.append(
        "user/message", {"id": "u1", "role": "user", "content": []}
    )
    service = HarnessSessionService()
    service.register(session)
    return service


def _assistant_event(text: str) -> dict:
    return {
        "turn": 1,
        "step": 1,
        "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": text}],
            "source": {"kind": "model", "provider": "p", "model": "m"},
        },
        "stream": [],
    }


class ControlledWebSocket:
    def __init__(self) -> None:
        self.incoming: asyncio.Queue[dict | None] = asyncio.Queue()
        self.sent: list[dict] = []
        self.in_flight: list[dict] = []
        self.receive_calls = 0
        self.accepted = False
        self.closed = False
        self.release = asyncio.Event()
        self.release.set()

    async def accept(self) -> None:
        self.accepted = True

    async def receive_json(self) -> dict:
        self.receive_calls += 1
        frame = await self.incoming.get()
        if frame is None:
            raise WebSocketDisconnect()
        return frame

    async def send_json(self, item: dict) -> None:
        self.in_flight.append(item)
        await self.release.wait()
        self.sent.append(item)

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.release.set()
        await self.incoming.put(None)

    def block_sends(self) -> None:
        self.release.clear()

    def unblock_sends(self) -> None:
        self.release.set()


async def _yield_once() -> None:
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    loop.call_soon(future.set_result, None)
    await future


async def _until(predicate, attempts: int = 500) -> None:
    for _ in range(attempts):
        if predicate():
            return
        await _yield_once()
    raise AssertionError("mux test condition was not reached")


async def _open_mux(
    endpoint,
    *,
    after_seq: int = 0,
    live: bool = True,
) -> tuple[ControlledWebSocket, asyncio.Task, dict]:
    sock = ControlledWebSocket()
    task = asyncio.create_task(endpoint(sock))
    await _until(lambda: sock.receive_calls >= 1)
    open_frame: dict = {
        "type": "open",
        "streamId": "st1",
        "sessionId": "s1",
        "afterSeq": after_seq,
    }
    if live:
        open_frame["live"] = True
    await sock.incoming.put(open_frame)
    await _until(lambda: any(frame["type"] == "open" for frame in sock.sent))
    opened = next(frame for frame in sock.sent if frame["type"] == "open")
    await _until(lambda: sock.receive_calls >= 2)
    await sock.incoming.put(
        {
            "type": "accept",
            "streamId": "st1",
            "generation": opened["generation"],
            "seq": opened["seq"],
        }
    )
    await _until(lambda: sock.receive_calls >= 3)
    return sock, task, opened


async def _close_mux(sock: ControlledWebSocket, task: asyncio.Task) -> None:
    if not sock.closed:
        await sock.incoming.put(None)
    await _until(task.done)
    await task


def test_mux_coalesces_adjacent_live_deltas(monkeypatch):
    monkeypatch.setenv("BOOKFRIEND_MUX_OUTBOX_MAX", "8")
    monkeypatch.setenv("BOOKFRIEND_MUX_LIVE_OUTBOX_MAX", "8")
    service = _live_service()

    async def scenario():
        endpoint = _mux_endpoint(service)
        sock, task, _opened = await _open_mux(endpoint)
        sock.block_sends()
        for delta in ("流", "式", "答"):
            service.publish_live(
                "s1",
                {"turn": 1, "step": 1, "kind": "text", "delta": delta},
            )
        await _yield_once()
        sock.unblock_sends()
        await _until(
            lambda: any(frame["type"] == "live" for frame in sock.sent)
        )
        await _close_mux(sock, task)
        return [
            frame["delta"] for frame in sock.sent if frame["type"] == "live"
        ]

    assert asyncio.run(scenario()) == ["流式答"]


def test_mux_keeps_durable_items_under_live_flood(monkeypatch):
    monkeypatch.setenv("BOOKFRIEND_MUX_OUTBOX_MAX", "2")
    monkeypatch.setenv("BOOKFRIEND_MUX_LIVE_OUTBOX_MAX", "2")
    service = _live_service()
    before = outbox_metrics()

    async def scenario():
        endpoint = _mux_endpoint(service)
        sock, task, _opened = await _open_mux(endpoint)
        sock.block_sends()
        for kind, delta in (
            ("reasoning", "r1"),
            ("text", "t1"),
            ("reasoning", "r2"),
            ("text", "t2"),
        ):
            service.publish_live(
                "s1",
                {"turn": 1, "step": 1, "kind": kind, "delta": delta},
            )
        await _yield_once()
        service.session("s1").append(
            "assistant/message", _assistant_event("FINAL")
        )
        await _yield_once()
        for kind, delta in (
            ("reasoning", "r3"),
            ("text", "t3"),
            ("reasoning", "r4"),
            ("text", "t4"),
        ):
            service.publish_live(
                "s1",
                {"turn": 1, "step": 1, "kind": kind, "delta": delta},
            )
        await _yield_once()
        sock.unblock_sends()
        await _until(
            lambda: any(frame["type"] == "item" for frame in sock.sent)
            and len(sock.sent) >= 5
        )
        sent = list(sock.sent)
        await _close_mux(sock, task)
        return sent

    sent = asyncio.run(scenario())
    after = outbox_metrics()
    assert [frame["type"] for frame in sent] == [
        "open",
        "live",
        "item",
        "live",
        "live",
    ]
    item = next(frame for frame in sent if frame["type"] == "item")
    transcript = next(
        patch for patch in item["patches"] if patch["key"] == "transcript"
    )
    assert (
        transcript["value"]["messages"][-1]["message"]["content"][0]["text"]
        == "FINAL"
    )
    assert (
        after["live_dropped_overflow"] - before["live_dropped_overflow"] == 5
    )
    assert after["durable_dropped"] - before["durable_dropped"] == 0
    assert after["durable_overflows"] - before["durable_overflows"] == 0


def test_mux_durable_overflow_disconnects_slow_consumer(
    monkeypatch, caplog
):
    monkeypatch.setenv("BOOKFRIEND_MUX_OUTBOX_MAX", "1")
    monkeypatch.setenv("BOOKFRIEND_MUX_LIVE_OUTBOX_MAX", "1")
    service = _live_service()
    before = outbox_metrics()

    async def scenario():
        endpoint = _mux_endpoint(service)
        sock, task, _opened = await _open_mux(endpoint)
        sock.block_sends()
        session = service.session("s1")
        session.append("assistant/message", _assistant_event("one"))
        await _until(lambda: len(sock.in_flight) >= 2)
        session.append("assistant/message", _assistant_event("two"))
        await _yield_once()
        assert sock.closed is False
        session.append("assistant/message", _assistant_event("three"))
        await _until(lambda: sock.closed)
        await _until(task.done)
        await task
        assert [frame["type"] for frame in sock.sent] == ["open"]
        recovered, recovered_task, opened = await _open_mux(
            endpoint, after_seq=2
        )
        transcript = opened["snapshot"]["projections"]["transcript"]["value"][
            "messages"
        ]
        assert [
            entry["message"]["content"][0]["text"]
            for entry in transcript
            if entry["type"] == "assistant/message"
        ] == ["one", "two", "three"]
        await _close_mux(recovered, recovered_task)

    with caplog.at_level(logging.WARNING):
        asyncio.run(scenario())
    after = outbox_metrics()
    assert after["durable_overflows"] - before["durable_overflows"] == 1
    assert after["durable_dropped"] - before["durable_dropped"] == 2
    assert any(
        "outbox overflow" in record.getMessage() for record in caplog.records
    )


def test_mux_overflow_while_closing_shuts_down_cleanly(monkeypatch, caplog):
    monkeypatch.setenv("BOOKFRIEND_MUX_OUTBOX_MAX", "1")
    monkeypatch.setenv("BOOKFRIEND_MUX_LIVE_OUTBOX_MAX", "1")
    service = _live_service()
    before = outbox_metrics()

    async def scenario():
        endpoint = _mux_endpoint(service)
        sock, task, _opened = await _open_mux(endpoint)
        sock.block_sends()
        session = service.session("s1")
        session.append("assistant/message", _assistant_event("one"))
        await _until(lambda: len(sock.in_flight) >= 2)
        session.append("assistant/message", _assistant_event("two"))
        await _yield_once()
        assert sock.closed is False
        await sock.incoming.put(None)
        await _until(task.done)
        await task
        assert sock.closed is True
        assert [frame["type"] for frame in sock.sent] == ["open"]

    with caplog.at_level(logging.WARNING):
        asyncio.run(scenario())
    after = outbox_metrics()
    assert after["durable_overflows"] - before["durable_overflows"] == 1
    assert any(
        "outbox overflow" in record.getMessage() for record in caplog.records
    )


def test_slow_consumer_overflow_does_not_affect_other_connection(
    monkeypatch,
):
    monkeypatch.setenv("BOOKFRIEND_MUX_OUTBOX_MAX", "2")
    monkeypatch.setenv("BOOKFRIEND_MUX_LIVE_OUTBOX_MAX", "2")
    service = _live_service()

    async def scenario():
        endpoint = _mux_endpoint(service)
        slow, slow_task, _slow_opened = await _open_mux(endpoint)
        fast, fast_task, _fast_opened = await _open_mux(endpoint)
        slow.block_sends()
        session = service.session("s1")
        session.append("assistant/message", _assistant_event("one"))
        service.publish_live(
            "s1",
            {"turn": 1, "step": 1, "kind": "text", "delta": "x"},
        )
        await _until(
            lambda: any(frame["type"] == "item" for frame in fast.sent)
        )
        await _until(
            lambda: any(frame["type"] == "live" for frame in fast.sent)
        )
        for text in ("two", "three", "four"):
            session.append("assistant/message", _assistant_event(text))
            await _yield_once()
        await _until(lambda: slow.closed)
        await _until(slow_task.done)
        await slow_task
        session.append("assistant/message", _assistant_event("five"))
        await _until(
            lambda: sum(frame["type"] == "item" for frame in fast.sent) == 5
        )
        await _close_mux(fast, fast_task)
        return fast.sent

    sent = asyncio.run(scenario())
    assert sum(frame["type"] == "item" for frame in sent) == 5
    assert any(frame["type"] == "live" for frame in sent)


def _drain(outbox: Outbox) -> list[dict]:
    async def run() -> list[dict]:
        outbox.close()
        frames: list[dict] = []
        while True:
            frame = await outbox.get()
            if frame is None:
                return frames
            frames.append(frame)

    return asyncio.run(run())


def _live_delta(
    kind: str,
    delta: str,
    *,
    stream_id: str = "st1",
    step: int = 1,
) -> dict:
    return {
        "type": "live",
        "streamId": stream_id,
        "generation": 1,
        "sessionId": "s1",
        "turn": 1,
        "step": step,
        "kind": kind,
        "delta": delta,
    }


def _durable(kind: str, seq: int = 5, stream_id: str = "st1") -> dict:
    if kind == "open":
        return {
            "type": "open",
            "streamId": stream_id,
            "generation": 1,
            "seq": seq,
            "snapshot": {},
        }
    if kind == "item":
        return {
            "type": "item",
            "streamId": stream_id,
            "generation": 1,
            "seq": seq,
            "patches": [],
        }
    if kind == "end":
        return {
            "type": "end",
            "streamId": stream_id,
            "generation": 1,
            "reason": "cancelled",
        }
    return {
        "type": "error",
        "streamId": stream_id,
        "generation": 1,
        "error": {"code": "NOT_FOUND", "message": "unknown stream"},
    }


def test_outbox_coalesces_adjacent_same_key_live_deltas_and_keeps_order():
    outbox = Outbox(max_durable=4, max_live=8)
    outbox.enqueue(_live_delta("text", "a"))
    outbox.enqueue(_live_delta("text", "b"))
    outbox.enqueue(_live_delta("reasoning", "想"))
    outbox.enqueue(_live_delta("text", "c"))
    outbox.enqueue(_live_delta("text", "d"))
    outbox.enqueue(_live_delta("text", "e", step=2))
    frames = _drain(outbox)
    assert [
        (frame["kind"], frame["delta"], frame["step"]) for frame in frames
    ] == [
        ("text", "ab", 1),
        ("reasoning", "想", 1),
        ("text", "cd", 1),
        ("text", "e", 2),
    ]
    stats = outbox.snapshot()
    assert stats["live_enqueued"] == 6
    assert stats["live_coalesced"] == 2
    assert stats["live_sent"] == 4
    assert stats["live_dropped"] == 0


def test_outbox_durable_frames_take_priority_and_break_coalescing():
    outbox = Outbox(max_durable=4, max_live=8)
    outbox.enqueue(_live_delta("text", "a"))
    outbox.enqueue(_live_delta("text", "b"))
    outbox.enqueue(_durable("item"))
    outbox.enqueue(_live_delta("text", "c"))
    outbox.enqueue(_live_delta("text", "d"))
    frames = _drain(outbox)
    assert [
        (frame["type"], frame.get("delta")) for frame in frames
    ] == [
        ("item", None),
        ("live", "ab"),
        ("live", "cd"),
    ]
    stats = outbox.snapshot()
    assert stats["durable_sent"] == 1
    assert stats["live_coalesced"] == 2
    assert stats["live_sent"] == 2


def test_outbox_live_overflow_drops_oldest_live_only():
    outbox = Outbox(max_durable=4, max_live=2)
    outbox.enqueue(_durable("open", seq=4))
    outbox.enqueue(_durable("item", seq=5))
    outbox.enqueue(_durable("end"))
    outbox.enqueue(_durable("error"))
    outbox.enqueue(_live_delta("reasoning", "r1"))
    outbox.enqueue(_live_delta("text", "t1"))
    outbox.enqueue(_live_delta("reasoning", "r2"))
    outbox.enqueue(_live_delta("text", "t2"))
    frames = _drain(outbox)
    assert [
        (frame["type"], frame.get("delta")) for frame in frames
    ] == [
        ("open", None),
        ("item", None),
        ("end", None),
        ("error", None),
        ("live", "r2"),
        ("live", "t2"),
    ]
    stats = outbox.snapshot()
    assert stats["live_enqueued"] == 4
    assert stats["durable_sent"] == 4
    assert stats["live_dropped"] == 2
    assert stats["live_dropped_overflow"] == 2
    assert stats["durable_dropped"] == 0
    assert stats["durable_overflows"] == 0


def test_outbox_stream_end_discards_pending_live_for_that_stream():
    outbox = Outbox(max_durable=4, max_live=4)
    outbox.enqueue(_live_delta("text", "a"))
    outbox.enqueue(_live_delta("reasoning", "r"))
    outbox.enqueue(_durable("end"))
    outbox.enqueue(_live_delta("text", "keep", stream_id="st2"))
    outbox.enqueue(_durable("error"))
    frames = _drain(outbox)
    assert [
        (frame["type"], frame.get("delta")) for frame in frames
    ] == [
        ("end", None),
        ("error", None),
        ("live", "keep"),
    ]
    stats = outbox.snapshot()
    assert stats["live_dropped"] == 2
    assert stats["live_dropped_stale"] == 2
    assert stats["live_sent"] == 1


def test_outbox_durable_overflow_degrades_explicitly():
    overflows: list[str] = []
    outbox = Outbox(
        max_durable=2,
        max_live=2,
        on_overflow=lambda: overflows.append("overflow"),
    )
    outbox.enqueue(_durable("open", seq=4))
    outbox.enqueue(_live_delta("text", "a"))
    outbox.enqueue(_durable("item", seq=5))
    outbox.enqueue(_durable("item", seq=6))
    assert overflows == ["overflow"]
    stats = outbox.snapshot()
    assert stats["overflowed"] is True
    assert stats["durable_enqueued"] == 3
    assert stats["durable_dropped"] == 3
    assert stats["durable_overflows"] == 1
    assert stats["live_dropped"] == 1
    assert stats["live_dropped_on_overflow"] == 1
    assert stats["pending_durable"] == 0
    assert stats["pending_live"] == 0
    outbox.enqueue(_durable("end"))
    assert outbox.snapshot()["ignored_after_overflow"] == 1
    with pytest.raises(OutboxOverflow):
        asyncio.run(outbox.get())
    outbox.close()
    outbox.close()
    outbox.enqueue(_durable("end"))
    assert outbox.snapshot()["ignored_after_close"] == 1


def test_outbox_from_env_defaults_and_limits(monkeypatch):
    monkeypatch.delenv("BOOKFRIEND_MUX_OUTBOX_MAX", raising=False)
    monkeypatch.delenv("BOOKFRIEND_MUX_LIVE_OUTBOX_MAX", raising=False)
    default = Outbox.from_env()
    assert default.snapshot()["max_durable"] == 256
    assert default.snapshot()["max_live"] == 64
    default.close()
    monkeypatch.setenv("BOOKFRIEND_MUX_OUTBOX_MAX", "3")
    monkeypatch.setenv("BOOKFRIEND_MUX_LIVE_OUTBOX_MAX", "2")
    configured = Outbox.from_env()
    assert configured.snapshot()["max_durable"] == 3
    assert configured.snapshot()["max_live"] == 2
    configured.close()
