from __future__ import annotations

import pytest

from bookfriend.harness.api import (
    HarnessSessionService,
    MuxConnection,
    ProjectionStream,
    ProtocolError,
    decode_client_frame,
    decode_server_frame,
    error_frame,
)

from v1_06_helpers import live_session


def test_protocol_rejects_bad_client_frames() -> None:
    for frame in (
        {},
        {"type": "bogus"},
        {"type": "open"},
        {"type": "open", "streamId": "s", "sessionId": ""},
        {"type": "open", "streamId": "s", "sessionId": "x", "afterSeq": -1},
        {"type": "open", "streamId": "s", "sessionId": "x", "keys": ["bogus"]},
        {"type": "open", "streamId": "s", "sessionId": "x", "keys": "transcript"},
        {"type": "accept", "streamId": "s", "generation": True, "seq": 0},
        {"type": "cancel", "streamId": ""},
    ):
        with pytest.raises(ProtocolError):
            decode_client_frame(frame)


def test_protocol_server_frame_validation() -> None:
    decoded = decode_server_frame(
        error_frame("st1", 1, "ACCESS_DENIED", "no")
    )
    assert decoded["error"]["code"] == "ACCESS_DENIED"
    with pytest.raises(ProtocolError):
        decode_server_frame(
            {
                "type": "error",
                "streamId": "st1",
                "generation": 1,
                "error": {"code": "WHAT", "message": "x"},
            }
        )
    with pytest.raises(ProtocolError):
        decode_server_frame(
            {"type": "open", "streamId": "st1", "generation": 1, "seq": 1}
        )
    for error in (
        {
            "type": "error",
            "streamId": "st1",
            "generation": "1",
            "error": {"code": "ACCESS_DENIED", "message": "x"},
        },
        {
            "type": "error",
            "streamId": "st1",
            "error": {"code": "ACCESS_DENIED", "message": "x"},
        },
    ):
        with pytest.raises(ProtocolError):
            decode_server_frame(error)


def test_reconnect_generation_switch_preserves_and_refreshes_state() -> None:
    session = live_session()
    service = HarnessSessionService()
    service.register(session)
    stream = ProjectionStream("st1")
    first = MuxConnection(service)
    opened = first.handle(
        {"type": "open", "streamId": "st1", "sessionId": "s1"}
    )[0]
    stream.open(opened)
    stream.accept(
        {
            "type": "accept",
            "streamId": "st1",
            "generation": opened["generation"],
            "seq": opened["seq"],
        }
    )
    first.handle(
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
    for frame in first.emit("s1"):
        assert stream.item(frame) == "applied"
    live_seq = stream.last_seq
    first.close()

    second = MuxConnection(service)
    reopened = second.handle(
        {"type": "open", "streamId": "st1", "sessionId": "s1"}
    )[0]
    stream.open(reopened)
    assert stream.last_seq == live_seq
    stream.accept(
        {
            "type": "accept",
            "streamId": "st1",
            "generation": reopened["generation"],
            "seq": reopened["seq"],
        }
    )
    second.handle(
        {
            "type": "accept",
            "streamId": "st1",
            "generation": reopened["generation"],
            "seq": reopened["seq"],
        }
    )
    assert stream.generation == second.generation
    assert stream.last_seq == session.seq
    assert stream.applied["sessionList"]["message_count"] >= 1
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "two"}]},
    )
    frames = second.emit("s1")
    assert frames
    assert stream.item(frames[0]) == "applied"


def test_reconnect_mid_turn_skips_live_replay_and_keeps_durable_fallback() -> None:
    session = live_session()
    service = HarnessSessionService()
    service.register(session)
    first = MuxConnection(service)
    opened = first.handle(
        {
            "type": "open",
            "streamId": "st1",
            "sessionId": "s1",
            "live": True,
        }
    )[0]
    first.handle(
        {
            "type": "accept",
            "streamId": "st1",
            "generation": opened["generation"],
            "seq": opened["seq"],
        }
    )
    payload = {"turn": 1, "step": 1, "kind": "text", "delta": "半"}
    assert len(first.live("s1", payload)) == 1
    first.close()

    second = MuxConnection(service)
    reopened = second.handle(
        {
            "type": "open",
            "streamId": "st1",
            "sessionId": "s1",
            "afterSeq": 2,
            "live": True,
        }
    )
    assert [frame["type"] for frame in reopened] == ["open"]
    baseline = reopened[0]
    assert baseline["seq"] == 2
    active = baseline["snapshot"]["projections"]["activeTurn"]["value"]
    assert active["status"] == "running"
    assert active["text"] == ""
    assert second.handle(
        {
            "type": "accept",
            "streamId": "st1",
            "generation": baseline["generation"],
            "seq": baseline["seq"],
        }
    ) == []

    resumed = second.live("s1", {**payload, "delta": "继"})
    assert [frame["delta"] for frame in resumed] == ["继"]

    session.append(
        "assistant/message",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "一半答案"}],
                "source": {"kind": "model", "provider": "p", "model": "m"},
            },
            "stream": [],
        },
    )
    items = second.emit("s1")
    assert items
    patches = {
        patch["key"]: patch["value"] for patch in items[0]["patches"]
    }
    assert patches["activeTurn"]["text"] == "一半答案"
    assert patches["transcript"]["messages"][-1]["message"]["content"][0][
        "text"
    ] == "一半答案"
    assert not [
        event for event in session.events if event.type == "assistant/stream"
    ]
    second.close()
