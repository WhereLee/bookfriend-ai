from __future__ import annotations

from pathlib import Path

from bookfriend.harness import (
    JsonlSessionPersistence,
    Session,
    SessionHeader,
    SurfaceOp,
    TOOL_NOT_STARTED,
    TOOL_OUTCOME_UNKNOWN,
    default_registry,
    open_turn_closers,
    text_message,
)


def make_session() -> Session:
    return Session(SessionHeader(id="s1", created_at=1))


def assistant_with_call(call_id: str) -> dict:
    return {
        "turn": 0,
        "step": 1,
        "message": {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "我先查一下。"},
                {
                    "type": "tool-call",
                    "id": call_id,
                    "name": "search_text",
                    "arguments": "{}",
                },
            ],
        },
        "stream": [{"kind": "text", "text": "我先查一下。", "time": 1}],
    }


def open_turn(call_id: str = "call-1", *, include_call: bool = True) -> Session:
    session = make_session()
    session.append("turn/start", {"turn": 0, "turn_id": "t1"})
    session.append("step/start", {"turn": 0, "step": 1})
    session.append("assistant/message", assistant_with_call(call_id))
    if include_call:
        session.append(
            "tool/call",
            {
                "turn": 0,
                "step": 1,
                "callId": call_id,
                "name": "search_text",
                "arguments": "{}",
            },
        )
    return session


def test_repair_closes_started_tool_call_with_unknown_outcome() -> None:
    session = open_turn(include_call=True)
    closers = open_turn_closers(session.events)
    assert [event.type for event in closers] == [
        "tool/result",
        "step/end",
        "turn/end",
    ]
    tool_result = closers[0]
    assert tool_result.data["error"]["code"] == TOOL_OUTCOME_UNKNOWN
    assert tool_result.surface_op == SurfaceOp("append")
    assert tool_result.source_event_seqs == (3,)
    assert closers[-1].data["reason"]["kind"] == "interrupted"
    assert [event.seq for event in closers] == [4, 5, 6]
    assert all(event.time == session.events[-1].time for event in closers)


def test_repair_closes_unstarted_tool_call_with_not_started() -> None:
    session = open_turn(include_call=False)
    closers = open_turn_closers(session.events)
    assert [event.type for event in closers] == [
        "tool/result",
        "step/end",
        "turn/end",
    ]
    assert closers[0].data["error"]["code"] == TOOL_NOT_STARTED
    assert closers[0].surface_op == SurfaceOp("append")
    assert closers[0].source_event_seqs == ()


def test_balanced_log_needs_no_closers() -> None:
    session = make_session()
    session.append("turn/start", {"turn": 0})
    session.append("user/message", text_message("user", "q"))
    session.append("turn/end", {"turn": 0, "reason": {"kind": "completed"}})
    assert open_turn_closers(session.events) == []


def test_writable_open_repairs_and_reopen_is_balanced(tmp_path: Path) -> None:
    persistence = JsonlSessionPersistence(tmp_path)
    handle = persistence.create(SessionHeader(id="s1", created_at=1))
    session = handle.session
    session.append("turn/start", {"turn": 0})
    session.append("step/start", {"turn": 0, "step": 1})
    session.append("assistant/message", assistant_with_call("call-1"))
    session.append(
        "tool/call",
        {
            "turn": 0,
            "step": 1,
            "callId": "call-1",
            "name": "search_text",
            "arguments": "{}",
        },
    )
    session.flush()
    handle.close()

    readonly = persistence.open("s1", access="read")
    assert [event.type for event in readonly.read()] == [
        "turn/start",
        "step/start",
        "assistant/message",
        "tool/call",
    ]
    assert [event.type for event in readonly.session.events][-3:] == [
        "tool/result",
        "step/end",
        "turn/end",
    ]
    assert readonly.session.persisted_event_count == 4
    projection = default_registry().snapshot(readonly.session)
    assert projection["activeTurn"] is None
    assert projection["latestTurn"]["status"] == "interrupted"
    readonly.close()

    repaired = persistence.open("s1", access="write")
    repaired_events = repaired.read()
    assert [event.type for event in repaired_events][-3:] == [
        "tool/result",
        "step/end",
        "turn/end",
    ]
    tool_result = next(event for event in repaired_events if event.type == "tool/result")
    assert tool_result.surface_op == SurfaceOp("append")
    assert tool_result.source_event_seqs == (3,)
    repaired.close()

    reopened = persistence.open("s1", access="write")
    assert [event.type for event in reopened.read()][-3:] == [
        "tool/result",
        "step/end",
        "turn/end",
    ]
    assert open_turn_closers(reopened.session.events) == []
    reopened.close()
