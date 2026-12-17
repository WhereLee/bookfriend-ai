from __future__ import annotations

import time

import pytest

from bookfriend.harness import (
    EventInput,
    Session,
    SessionEvent,
    SessionHeader,
    SessionValidationError,
    SurfaceOp,
    text_message,
)
from bookfriend.harness.agent.inbox import (
    AgentInbox,
    InboxProjection,
    new_user_message,
)


def make_session(session_id: str = "b4") -> Session:
    return Session(SessionHeader(id=session_id, created_at=1))


def make_events_session(count: int) -> Session:
    session = Session(SessionHeader(id="b4-events", created_at=1))
    body = text_message("user", "m")
    for index in range(count):
        session.append("user/message", {**body, "id": f"m{index}"})
    return session


def test_append_events_validates_sources_and_replace_batches() -> None:
    session = make_session()
    first = session.append("user/message", text_message("user", "q"))
    events = session.append_events(
        [
            EventInput(
                type="user/message",
                data=text_message("user", "same-batch"),
                surface_op=SurfaceOp("append"),
            ),
            EventInput(
                type="user/message",
                data=text_message("user", "summary"),
                surface_op=SurfaceOp("replace", 1, 1),
                source_event_seqs=(1,),
            ),
        ]
    )
    assert [event.seq for event in events] == [1, 2]
    assert session.surface_nodes == (first.seq, events[1].seq)

    with pytest.raises(
        SessionValidationError, match="must refer to earlier events"
    ):
        session.append_events(
            [
                EventInput(
                    type="user/message",
                    data=text_message("user", "bad"),
                    surface_op=SurfaceOp("append"),
                    source_event_seqs=(first.seq, 9),
                )
            ]
        )
    assert session.seq == 3

    with pytest.raises(
        SessionValidationError, match="must refer to earlier events"
    ):
        session.append_events(
            [
                EventInput(
                    type="user/message",
                    data=text_message("user", "bad-2"),
                    surface_op=SurfaceOp("append"),
                ),
                EventInput(
                    type="user/message",
                    data=text_message("user", "bad-3"),
                    surface_op=SurfaceOp("replace", 1, 1),
                    source_event_seqs=(1, 9),
                ),
            ]
        )
    assert session.seq == 3


def test_append_committed_validates_sources_and_replace_batches() -> None:
    session = make_session()
    user = session.append("user/message", text_message("user", "q"))
    replacement = SessionEvent(
        seq=1,
        time=2,
        type="user/message",
        data=text_message("user", "summary"),
        surface_op=SurfaceOp("replace", user.seq, user.seq),
        source_event_seqs=(user.seq,),
    )
    session.append_committed([replacement])
    assert session.surface_nodes == (replacement.seq,)

    bad = SessionEvent(
        seq=2,
        time=3,
        type="user/message",
        data=text_message("user", "bad"),
        surface_op=SurfaceOp("append"),
    )
    missing_later = SessionEvent(
        seq=3,
        time=4,
        type="user/message",
        data=text_message("user", "bad-src"),
        surface_op=SurfaceOp("replace", replacement.seq, replacement.seq),
        source_event_seqs=(replacement.seq, 9),
    )
    with pytest.raises(
        SessionValidationError, match="must refer to earlier events"
    ):
        session.append_committed([bad, missing_later])
    assert session.seq == 2
    assert session.surface_nodes == (replacement.seq,)


def test_append_events_without_sources_is_linear_on_long_session() -> None:
    session = make_session("b4-append")
    for index in range(10_000):
        session.append(
            "tool/call",
            {
                "turn": index,
                "step": 1,
                "callId": f"c{index}",
                "name": "stats",
                "arguments": "{}",
            },
        )
    started = time.perf_counter()
    for index in range(200):
        session.append(
            "tool/call",
            {
                "turn": index,
                "step": 2,
                "callId": f"x{index}",
                "name": "stats",
                "arguments": "{}",
            },
        )
    elapsed = time.perf_counter() - started
    assert session.seq == 10_200
    assert elapsed < 2.0, f"200 appends on 10k session took {elapsed:.3f}s"


def test_append_events_surface_appends_skip_probe_copy_on_long_session() -> None:
    session = Session(SessionHeader(id="b4-surface", created_at=1))
    body = text_message("user", "m")
    for index in range(10_000):
        session.append("user/message", {**body, "id": f"m{index}"})
    started = time.perf_counter()
    for index in range(200):
        session.append("user/message", {**body, "id": f"x{index}"})
    elapsed = time.perf_counter() - started
    assert session.seq == 10_200
    assert len(session.surface_nodes) == 10_200
    assert elapsed < 2.0, f"200 surface appends on 10k session took {elapsed:.3f}s"


def test_inbox_state_updates_incrementally_and_matches_full_fold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = make_events_session(2_000)
    inbox = AgentInbox(session)
    inbox.append("next-turn", new_user_message("first", message_id="m-first"))
    assert [message["id"] for message in inbox.next_turn] == ["m-first"]

    calls = {"count": 0}
    original_apply = InboxProjection.apply

    def counted_apply(self, state, event):
        calls["count"] += 1
        return original_apply(self, state, event)

    monkeypatch.setattr(InboxProjection, "apply", counted_apply)

    calls["count"] = 0
    assert [message["id"] for message in inbox.next_turn] == ["m-first"]
    assert calls["count"] == 0

    session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    assert [message["id"] for message in inbox.next_turn] == ["m-first"]
    assert calls["count"] == 1

    session.append("step/start", {"turn": 1, "step": 1})
    session.append("user/message", {"id": "m-first", "role": "user", "content": []})
    assert inbox.next_turn == ()
    assert calls["count"] == 3
    assert inbox._state() == AgentInbox(session)._state()

    second = new_user_message("second", message_id="m-second")
    inbox.append("next-step", second)
    assert [message["id"] for message in inbox.next_step] == ["m-second"]
    assert inbox._state() == AgentInbox(session)._state()


def test_inbox_incremental_claim_and_interrupted_restore_matches_full_fold() -> None:
    session = make_events_session(500)
    inbox = AgentInbox(session)
    crash = new_user_message("crash", message_id="m-crash")
    inbox.append("next-step", crash)
    session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    claimed = inbox.claim("next-turn", 1)
    assert [message["id"] for message in claimed] == ["m-crash"]
    session.append("turn/end", {"turn": 1, "reason": {"kind": "interrupted"}})

    assert inbox.next_turn == ()
    assert inbox._state() == AgentInbox(session)._state()

    inbox.restore_interrupted()
    assert [message["id"] for message in inbox.next_turn] == ["m-crash"]
    fresh = AgentInbox(session)
    assert inbox._state() == fresh._state()
    assert [message["id"] for message in fresh.next_turn] == ["m-crash"]

    inbox.claim("next-turn", 2)
    session.append("turn/end", {"turn": 2, "reason": {"kind": "completed"}})
    assert inbox.next_turn == ()
    assert inbox._state() == AgentInbox(session)._state()


def test_inbox_state_refresh_is_linear_on_long_session() -> None:
    session = make_events_session(10_000)
    inbox = AgentInbox(session)
    inbox.append("next-turn", new_user_message("first", message_id="m-first"))
    assert len(inbox.next_turn) == 1
    started = time.perf_counter()
    for index in range(200):
        session.append("turn/start", {"turn": index, "turn_id": f"t{index}"})
        assert len(inbox.next_turn) == 1
    elapsed = time.perf_counter() - started
    assert elapsed < 2.0, f"200 inbox refreshes on 10k session took {elapsed:.3f}s"
