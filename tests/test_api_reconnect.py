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
