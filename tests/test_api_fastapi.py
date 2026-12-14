from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from bookfriend.harness.api import (
    HarnessSessionService,
    MuxConnection,
    ProjectionStream,
    StreamProtocolError,
    decode_server_frame,
)
from bookfriend.harness.api.fastapi import create_app
from bookfriend.harness.session import Session

from v1_06_helpers import live_session


def _app_with(session: Session):
    service = HarnessSessionService()
    service.register(session)
    return service, TestClient(create_app(service))


def test_unary_snapshot_and_missing_session() -> None:
    _service, client = _app_with(live_session())
    response = client.get("/api/harness/sessions/s1")
    assert response.status_code == 200
    payload = response.json()
    assert payload["seq"] == 2
    assert "transcript" in payload["projections"]
    assert client.get("/api/harness/sessions/missing").status_code == 404


def test_unary_page_stale_cursor_is_conflict() -> None:
    _service, client = _app_with(live_session())
    params = {"streamId": "st1", "generation": 1, "afterSeq": 0}
    response = client.get(
        "/api/harness/sessions/s1/pages", params=params
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["type"] == "item"
    assert payload["streamId"] == "st1"
    assert payload["generation"] == 1
    assert payload["seq"] == 2
    assert payload["repair"] is True
    assert client.get(
        "/api/harness/sessions/s1/pages",
        params={**params, "afterSeq": 99},
    ).status_code == 409
    assert client.get(
        "/api/harness/sessions/s1/pages",
        params={**params, "afterSeq": -1},
    ).status_code == 400
    assert client.get(
        "/api/harness/sessions/s1/pages",
        params={"afterSeq": 0},
    ).status_code == 422
    assert client.get(
        "/api/harness/sessions/s1/pages",
        params={**params, "keys": "bogus"},
    ).status_code == 400


def test_unary_page_repairs_a_gapped_stream() -> None:
    session = live_session()
    service, client = _app_with(session)
    connection = MuxConnection(service)
    opened = connection.handle(
        {"type": "open", "streamId": "st1", "sessionId": "s1"}
    )[0]
    stream = ProjectionStream("st1")
    stream.open(opened)
    stream.accept(
        {
            "type": "accept",
            "streamId": "st1",
            "generation": opened["generation"],
            "seq": opened["seq"],
        }
    )
    connection.handle(
        {
            "type": "accept",
            "streamId": "st1",
            "generation": opened["generation"],
            "seq": opened["seq"],
        }
    )
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "one"}]},
    )
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "two"}]},
    )
    items = connection.emit("s1")
    assert [item["seq"] for item in items] == [3, 4]
    assert stream.item(items[1]) == "repair:2"
    partial = client.get(
        "/api/harness/sessions/s1/pages",
        params={
            "streamId": "st1",
            "generation": opened["generation"],
            "afterSeq": stream.last_seq,
            "keys": "transcript",
        },
    )
    assert partial.status_code == 200
    with pytest.raises(StreamProtocolError) as error:
        stream.repair(decode_server_frame(partial.json()))
    assert error.value.code == "PROTOCOL_ERROR"
    assert stream.state == "gap"
    response = client.get(
        "/api/harness/sessions/s1/pages",
        params={
            "streamId": "st1",
            "generation": opened["generation"],
            "afterSeq": stream.last_seq,
        },
    )
    assert response.status_code == 200
    frame = decode_server_frame(response.json())
    assert len(frame["patches"]) == 5
    stream.repair(frame)
    assert stream.state == "live"
    assert stream.last_seq == session.seq
    messages = stream.applied["transcript"]["messages"]
    assert messages[-1]["message"]["content"][0]["text"] == "two"


def test_unary_read_denied_for_non_owner() -> None:
    service, _client = _app_with(live_session())
    denied = TestClient(create_app(service, http_principal="guest"))
    assert denied.get("/api/harness/sessions/s1").status_code == 403
    assert denied.get(
        "/api/harness/sessions/s1/pages",
        params={"streamId": "st1", "generation": 1, "afterSeq": 0},
    ).status_code == 403


def test_websocket_open_accept_push_cancel() -> None:
    session = live_session()
    _service, client = _app_with(session)
    with client.websocket_connect("/api/remote.mux") as websocket:
        websocket.send_json(
            {"type": "open", "streamId": "st1", "sessionId": "s1"}
        )
        opened = websocket.receive_json()
        assert opened["type"] == "open"
        generation = opened["generation"]
        websocket.send_json(
            {
                "type": "accept",
                "streamId": "st1",
                "generation": generation,
                "seq": opened["seq"],
            }
        )
        session.append(
            "assistant/message",
            {
                "turn": 1,
                "step": 1,
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "ok"}],
                    "source": {"kind": "model", "provider": "p", "model": "m"},
                },
                "stream": [],
            },
        )
        item = websocket.receive_json()
        assert item["type"] == "item"
        assert item["seq"] == session.seq
        assert {patch["key"] for patch in item["patches"]} >= {"transcript"}
        websocket.send_json({"type": "cancel", "streamId": "st1"})
        ended = websocket.receive_json()
        assert ended["type"] == "end"
        assert ended["reason"] == "cancelled"


def test_websocket_trace_hook_records_frames() -> None:
    session = live_session()
    service = HarnessSessionService()
    service.register(session)
    events: list[tuple[str, dict]] = []
    client = TestClient(
        create_app(
            service,
            trace=lambda direction, frame: events.append(
                (direction, dict(frame))
            ),
        )
    )
    with client.websocket_connect("/api/remote.mux") as websocket:
        websocket.send_json(
            {"type": "open", "streamId": "st1", "sessionId": "s1"}
        )
        opened = websocket.receive_json()
        websocket.send_json(
            {
                "type": "accept",
                "streamId": "st1",
                "generation": opened["generation"],
                "seq": opened["seq"],
            }
        )
        session.append(
            "user/message",
            {"role": "user", "content": [{"type": "text", "text": "hi"}]},
        )
        item = websocket.receive_json()
        assert item["type"] == "item"
        websocket.send_json({"type": "cancel", "streamId": "st1"})
        assert websocket.receive_json()["type"] == "end"
    seen = {(direction, frame["type"]) for direction, frame in events}
    assert ("in", "open") in seen
    assert ("in", "accept") in seen
    assert ("out", "open") in seen
    assert ("out", "item") in seen
    assert ("out", "end") in seen


def test_websocket_protocol_error_frame() -> None:
    _service, client = _app_with(live_session())
    with client.websocket_connect("/api/remote.mux") as websocket:
        websocket.send_json({"type": "bogus"})
        error = websocket.receive_json()
        assert error["type"] == "error"
        assert error["error"]["code"] == "PROTOCOL_ERROR"
