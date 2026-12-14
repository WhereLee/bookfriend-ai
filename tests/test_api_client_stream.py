from __future__ import annotations

import pytest

from bookfriend.harness.api import (
    ProjectionStream,
    StreamProtocolError,
    item_frame,
    open_frame,
)

from v1_06_helpers import client_snapshot


def _open(stream: ProjectionStream, generation: int, seq: int) -> None:
    stream.open(
        open_frame(
            "st1",
            generation,
            seq,
            client_snapshot(seq, transcript=[seq]),
        )
    )


def _accept(stream: ProjectionStream, generation: int, seq: int) -> None:
    stream.accept(
        {
            "type": "accept",
            "streamId": "st1",
            "generation": generation,
            "seq": seq,
        }
    )


def test_baseline_is_pending_until_accept() -> None:
    stream = ProjectionStream("st1")
    _open(stream, 1, 4)
    assert stream.state == "awaiting_accept"
    assert stream.applied == {}
    with pytest.raises(StreamProtocolError) as error:
        stream.item(item_frame("st1", 1, 5, []))
    assert error.value.code == "PROTOCOL_ERROR"
    _accept(stream, 1, 4)
    assert stream.state == "live"
    assert stream.last_seq == 4
    assert stream.applied["transcript"] == [4]


def test_new_generation_keeps_old_values_until_accept() -> None:
    stream = ProjectionStream("st1")
    _open(stream, 1, 4)
    _accept(stream, 1, 4)
    assert stream.applied["transcript"] == [4]
    _open(stream, 2, 9)
    assert stream.state == "awaiting_accept"
    assert stream.applied["transcript"] == [4]
    _accept(stream, 2, 9)
    assert stream.applied["transcript"] == [9]
    assert stream.generation == 2


def test_stale_generation_items_are_ignored() -> None:
    stream = ProjectionStream("st1")
    _open(stream, 2, 4)
    _accept(stream, 2, 4)
    result = stream.item(
        item_frame("st1", 1, 5, [{"key": "transcript", "value": ["old"]}])
    )
    assert result == "stale_generation"
    assert stream.applied["transcript"] == [4]
    with pytest.raises(StreamProtocolError) as error:
        stream.open(open_frame("st1", 1, 1, client_snapshot(1)))
    assert error.value.code == "STALE_GENERATION"


def test_awaiting_accept_compares_against_the_pending_generation() -> None:
    stream = ProjectionStream("st1")
    _open(stream, 1, 4)
    _accept(stream, 1, 4)
    _open(stream, 2, 9)
    stale = stream.item(item_frame("st1", 1, 5, []))
    assert stale == "stale_generation"
    assert stream.state == "awaiting_accept"
    assert stream.applied["transcript"] == [4]
    with pytest.raises(StreamProtocolError) as error:
        stream.item(item_frame("st1", 2, 10, []))
    assert error.value.code == "PROTOCOL_ERROR"
    with pytest.raises(StreamProtocolError) as error:
        stream.item(item_frame("st1", 3, 10, []))
    assert error.value.code == "PROTOCOL_ERROR"


def test_patch_contract_is_enforced_on_items_and_repairs() -> None:
    stream = ProjectionStream("st1")
    _open(stream, 1, 4)
    _accept(stream, 1, 4)
    for patches in (
        [{"key": "bogus", "value": 1}],
        [{"key": "transcript"}],
    ):
        with pytest.raises(StreamProtocolError) as error:
            stream.item(item_frame("st1", 1, 5, patches))
        assert error.value.code == "PROTOCOL_ERROR"
    assert stream.last_seq == 4
    assert stream.item(item_frame("st1", 1, 6, [])) == "repair:4"
    full_page = [
        {"key": "transcript", "value": ["ok"]},
        {"key": "sessionList", "value": {}},
        {"key": "activeTurn", "value": None},
        {"key": "latestTurn", "value": None},
        {"key": "pendingAsk", "value": None},
    ]
    malformed_pages = (
        full_page + [{"key": "bogus", "value": 1}],
        [
            full_page[0],
            full_page[1],
            full_page[2],
            full_page[3],
            {"key": "pendingAsk"},
        ],
    )
    for patches in malformed_pages:
        with pytest.raises(StreamProtocolError) as error:
            stream.repair(item_frame("st1", 1, 6, patches))
        assert error.value.code == "PROTOCOL_ERROR"
    assert stream.state == "gap"
    assert stream.last_seq == 4
    assert stream.applied["transcript"] == [4]


def test_future_generation_control_frames_are_protocol_errors() -> None:
    stream = ProjectionStream("st1")
    _open(stream, 1, 4)
    _accept(stream, 1, 4)
    with pytest.raises(StreamProtocolError) as error:
        stream.end(
            {"type": "end", "streamId": "st1", "generation": 7, "reason": "x"}
        )
    assert error.value.code == "PROTOCOL_ERROR"
    with pytest.raises(StreamProtocolError) as error:
        stream.error(
            {
                "type": "error",
                "streamId": "st1",
                "generation": 7,
                "error": {"code": "ACCESS_DENIED", "message": "x"},
            }
        )
    assert error.value.code == "PROTOCOL_ERROR"
    assert stream.state == "live"
    with pytest.raises(StreamProtocolError) as error:
        stream.error(
            {
                "type": "error",
                "streamId": "st1",
                "generation": 1,
                "error": {"message": "no code"},
            }
        )
    assert error.value.code == "PROTOCOL_ERROR"


def test_open_rejects_malformed_snapshots() -> None:
    stream = ProjectionStream("st1")
    for snapshot in (
        None,
        {"seq": 4},
        {"seq": -1, "projections": {}},
        {"seq": 4, "projections": []},
        {"seq": 4, "projections": {"bogus": {"value": 1}}},
        {"seq": 4, "projections": {"transcript": {}}},
    ):
        with pytest.raises(StreamProtocolError) as error:
            stream.open(
                {
                    "type": "open",
                    "streamId": "st1",
                    "generation": 1,
                    "snapshot": snapshot,
                }
            )
        assert error.value.code == "PROTOCOL_ERROR"
    assert stream.state == "idle"


def test_ended_stream_requires_a_new_generation() -> None:
    stream = ProjectionStream("st1")
    _open(stream, 1, 4)
    _accept(stream, 1, 4)
    stream.end(
        {"type": "end", "streamId": "st1", "generation": 1, "reason": "done"}
    )
    with pytest.raises(StreamProtocolError) as error:
        _open(stream, 1, 9)
    assert error.value.code == "PROTOCOL_ERROR"
    _open(stream, 2, 9)
    assert stream.state == "awaiting_accept"


def test_items_and_repairs_require_a_baseline() -> None:
    stream = ProjectionStream("st1")
    with pytest.raises(StreamProtocolError) as error:
        stream.item(item_frame("st1", 0, 1, []))
    assert error.value.code == "PROTOCOL_ERROR"
    _open(stream, 1, 4)
    _accept(stream, 1, 4)
    with pytest.raises(StreamProtocolError) as error:
        stream.repair(item_frame("st1", 1, 4, []))
    assert error.value.code == "PROTOCOL_ERROR"


def test_seq_gap_requires_repair_before_more_items() -> None:
    stream = ProjectionStream("st1")
    _open(stream, 1, 4)
    _accept(stream, 1, 4)
    result = stream.item(item_frame("st1", 1, 6, []))
    assert result == "repair:4"
    assert stream.state == "gap"
    with pytest.raises(StreamProtocolError) as error:
        stream.item(item_frame("st1", 1, 7, []))
    assert error.value.code == "SEQ_GAP"
    stream.repair(
        {
            "type": "item",
            "streamId": "st1",
            "generation": 1,
            "seq": 6,
            "patches": [
                {"key": "transcript", "value": ["repair"]},
                {"key": "sessionList", "value": {}},
                {"key": "activeTurn", "value": None},
                {"key": "latestTurn", "value": None},
                {"key": "pendingAsk", "value": None},
            ],
        }
    )
    assert stream.state == "live"
    assert stream.last_seq == 6
    assert stream.applied["transcript"] == ["repair"]


def test_repair_page_must_cover_applied_projections() -> None:
    stream = ProjectionStream("st1")
    _open(stream, 1, 4)
    _accept(stream, 1, 4)
    assert stream.item(item_frame("st1", 1, 6, [])) == "repair:4"
    with pytest.raises(StreamProtocolError) as error:
        stream.repair(
            {
                "type": "item",
                "streamId": "st1",
                "generation": 1,
                "seq": 6,
                "patches": [{"key": "transcript", "value": ["partial"]}],
            }
        )
    assert error.value.code == "PROTOCOL_ERROR"
    assert stream.state == "gap"
    assert stream.last_seq == 4


def test_stale_end_and_error_keep_the_pending_baseline() -> None:
    stream = ProjectionStream("st1")
    _open(stream, 1, 4)
    _accept(stream, 1, 4)
    _open(stream, 2, 9)
    stream.end(
        {"type": "end", "streamId": "st1", "generation": 1, "reason": "old"}
    )
    assert stream.state == "awaiting_accept"
    stream.error(
        {
            "type": "error",
            "streamId": "st1",
            "generation": 1,
            "error": {"code": "ACCESS_DENIED", "message": "old"},
        }
    )
    assert stream.state == "awaiting_accept"
    _accept(stream, 2, 9)
    assert stream.state == "live"
    assert stream.last_seq == 9


def test_higher_seq_wins_over_late_items() -> None:
    stream = ProjectionStream("st1")
    _open(stream, 1, 4)
    _accept(stream, 1, 4)
    assert (
        stream.item(
            item_frame("st1", 1, 5, [{"key": "transcript", "value": ["new"]}])
        )
        == "applied"
    )
    assert (
        stream.item(
            item_frame("st1", 1, 4, [{"key": "transcript", "value": ["late"]}])
        )
        == "stale"
    )
    assert stream.applied["transcript"] == ["new"]


def test_error_frame_sets_error_state() -> None:
    stream = ProjectionStream("st1")
    _open(stream, 1, 4)
    _accept(stream, 1, 4)
    with pytest.raises(StreamProtocolError) as error:
        stream.error(
            {
                "type": "error",
                "streamId": "st1",
                "generation": 1,
                "error": {"code": "ACCESS_DENIED", "message": "denied"},
            }
        )
    assert error.value.code == "ACCESS_DENIED"
    assert stream.state == "error"
