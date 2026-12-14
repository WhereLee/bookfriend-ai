from __future__ import annotations

from bookfriend.harness import (
    ProjectionRegistry,
    Session,
    SessionHeader,
    default_registry,
    text_message,
)


def make_session() -> Session:
    return Session(
        SessionHeader(
            id="s1",
            created_at=1_700_000_000_000,
            metadata={"title": "测试书"},
        )
    )


def assistant(text: str) -> dict:
    return {
        "turn": 0,
        "step": 1,
        "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": text}],
        },
        "stream": [
            {"kind": "reasoning", "text": "想一想", "time": 1},
            {"kind": "text", "text": text, "time": 2},
        ],
    }


def test_active_latest_and_session_list() -> None:
    session = make_session()
    session.append("turn/start", {"turn": 0, "turn_id": "t1"})
    session.append("user/message", text_message("user", "问题"))
    session.append("step/start", {"turn": 0, "step": 1})
    session.append(
        "assistant/attempt",
        {"turn": 0, "step": 1, "stream": [{"kind": "text", "text": "半", "time": 1}]},
    )

    view = default_registry().snapshot(session)
    assert view["activeTurn"]["text"] == "半"
    assert view["activeTurn"]["status"] == "running"
    assert view["latestTurn"]["text"] == "半"
    assert view["sessionList"]["user_message_count"] == 1
    assert view["sessionList"]["active_turn"] == 0
    assert view["sessionList"]["status"] == "running"

    session.append("assistant/message", assistant("完整回答"))
    session.append("turn/end", {"turn": 0, "reason": {"kind": "completed"}})
    view = default_registry().snapshot(session)
    assert view["activeTurn"] is None
    assert view["latestTurn"]["status"] == "completed"
    assert view["latestTurn"]["text"] == "完整回答"
    assert view["latestTurn"]["reasoning"] == "想一想"
    assert (
        view["latestTurn"]["ended_at"] >= view["latestTurn"]["started_at"]
    )
    assert view["sessionList"]["assistant_message_count"] == 1
    assert view["sessionList"]["active_turn"] == 0
    assert view["sessionList"]["status"] == "completed"


def test_stream_progress_feeds_active_and_latest_turn() -> None:
    session = make_session()
    session.append("turn/start", {"turn": 0, "turn_id": "t1"})
    session.append("step/start", {"turn": 0, "step": 1})
    session.append(
        "assistant/stream",
        {"turn": 0, "step": 1, "kind": "reasoning", "delta": "先想"},
    )
    session.append(
        "assistant/stream",
        {"turn": 0, "step": 1, "kind": "text", "delta": "半"},
    )
    session.append(
        "assistant/stream",
        {"turn": 0, "step": 1, "kind": "text", "delta": "句"},
    )
    view = default_registry().snapshot(session)
    assert view["activeTurn"]["reasoning"] == "先想"
    assert view["activeTurn"]["text"] == "半句"
    assert view["latestTurn"]["text"] == "半句"

    session.append("step/start", {"turn": 0, "step": 2})
    view = default_registry().snapshot(session)
    assert view["activeTurn"]["text"] == ""
    assert view["activeTurn"]["reasoning"] == ""


def test_pending_ask_sets_and_clears() -> None:
    session = make_session()
    session.append("turn/start", {"turn": 0})
    session.append(
        "ask/request",
        {"question": "你想聊谁？", "options": ["郭靖", "黄蓉"]},
    )
    view = default_registry().snapshot(session)
    assert view["pendingAsk"] == {
        "question": "你想聊谁？",
        "options": ["郭靖", "黄蓉"],
    }

    session.append("ask/resolved", {"reason": "answered"})
    assert default_registry().snapshot(session)["pendingAsk"] is None

    session.append("ask/request", {"question": "再问一次"})
    session.append("user/message", text_message("user", "郭靖"))
    assert default_registry().snapshot(session)["pendingAsk"] is None


def test_interrupted_latest_keeps_partial() -> None:
    session = make_session()
    session.append("turn/start", {"turn": 0, "turn_id": "t1"})
    session.append("user/message", text_message("user", "继续讲"))
    session.append("assistant/message", assistant("写到一半"))
    session.append("turn/end", {"turn": 0, "reason": {"kind": "interrupted"}})
    view = default_registry().snapshot(session)
    assert view["activeTurn"] is None
    assert view["latestTurn"]["status"] == "interrupted"
    assert view["latestTurn"]["text"] == "写到一半"
    assert view["sessionList"]["status"] == "interrupted"


def test_projection_snapshot_is_deterministic() -> None:
    session = make_session()
    session.append("turn/start", {"turn": 0})
    session.append("user/message", text_message("user", "q"))
    session.append("assistant/message", assistant("a"))
    session.append("turn/end", {"turn": 0, "reason": {"kind": "completed"}})
    registry = default_registry()
    assert registry.snapshot(session) == registry.snapshot(session)
    assert "transcript" in registry.snapshot(session)
    assert "sessionList" in registry.snapshot(session)
    assert "activeTurn" in registry.snapshot(session)
    assert "latestTurn" in registry.snapshot(session)
    assert "pendingAsk" in registry.snapshot(session)


def test_registry_rejects_duplicate_keys() -> None:
    registry = ProjectionRegistry([])
    first = default_registry().projections[0]
    registry.register(first)
    try:
        registry.register(first)
    except ValueError as exc:
        assert "already registered" in str(exc)
    else:
        raise AssertionError("duplicate projection key was accepted")


class _BrokenProjection:
    key = "broken"
    state_version = 1

    def __init__(self, fail_on: str = "apply") -> None:
        self.fail_on = fail_on

    def init(self, header, inherited_event_count):
        if self.fail_on == "init":
            raise RuntimeError("init exploded")
        return {"count": 0}

    def apply(self, state, event):
        if self.fail_on == "apply" and event.type == "user/message":
            raise RuntimeError("apply exploded")
        return {"count": state["count"] + 1}

    def view(self, state):
        if self.fail_on == "view":
            raise RuntimeError("view exploded")
        return dict(state)


def test_one_broken_projection_does_not_break_the_snapshot(caplog) -> None:
    import logging

    session = make_session()
    session.append("turn/start", {"turn": 0})
    session.append("user/message", text_message("user", "q"))
    registry = default_registry()
    registry.register(_BrokenProjection("apply"))
    with caplog.at_level(logging.WARNING):
        views = registry.snapshot(session)
    assert "transcript" in views and views["transcript"] is not None
    assert views["sessionList"] is not None
    assert views["broken"] == {"count": 1}
    assert any(
        "broken" in record.getMessage() and "failed to apply" in record.getMessage()
        for record in caplog.records
    )


def test_projection_init_or_view_failure_is_isolated_as_null() -> None:
    for fail_on in ("init", "view"):
        registry = ProjectionRegistry([_BrokenProjection(fail_on)])
        assert registry.snapshot(make_session()) == {"broken": None}
