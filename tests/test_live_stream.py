from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from quota_helpers import FakeQuotaClient, make_runtime
from v1_04_helpers import text_script

from bookfriend.harness.api import HarnessSessionService, MuxConnection
from bookfriend.harness.api.fastapi import create_app
from bookfriend.harness.api.protocol import (
    ProtocolError,
    decode_client_frame,
    decode_server_frame,
)
from bookfriend.harness.session import JsonlSessionPersistence, SessionHeader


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
