from __future__ import annotations

import json

from bookfriend.app.citations import TurnCitationsPolicy
from bookfriend.harness import Session, SessionHeader


def make_session() -> Session:
    return Session(SessionHeader(id="s-security", created_at=1_700_000_000_000))


def assistant(text: str, turn: int) -> dict:
    return {
        "turn": turn,
        "step": 1,
        "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": text}],
        },
        "stream": [{"kind": "text", "text": text, "time": 1}],
    }


def append_tool(
    session: Session,
    *,
    turn: int,
    call_id: str,
    name: str,
    args: dict,
    observation: dict,
) -> int:
    call = session.append(
        "tool/call",
        {
            "turn": turn,
            "step": 1,
            "callId": call_id,
            "name": name,
            "arguments": json.dumps(args, ensure_ascii=False),
        },
    )
    session.append(
        "tool/result",
        {
            "turn": turn,
            "step": 1,
            "message": {
                "role": "tool",
                "toolCallId": call_id,
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(observation, ensure_ascii=False),
                    }
                ],
            },
        },
        source_event_seqs=(call.seq,),
    )
    return call.seq


def last_attached(session: Session) -> dict:
    attached = [
        event for event in session.events if event.type == "citation/attached"
    ]
    assert attached, "expected a citation/attached event"
    return attached[-1].data


def read_obs(chapter: int, start: int, end: int, body: str) -> dict:
    return {
        "chapter": chapter,
        "title": f"第{chapter}章",
        "start": start,
        "end": end,
        "text": f"{start:5d}\t{body}",
        "truncated": False,
    }


def test_turn_without_turn_start_does_not_inherit_previous_turn_spans() -> None:
    session = make_session()
    policy = TurnCitationsPolicy(session)
    session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    append_tool(
        session,
        turn=1,
        call_id="c1",
        name="read_chapter",
        args={"chapter": 1, "start": 1, "end": 1},
        observation=read_obs(1, 1, 1, "郭靖走进房间。"),
    )
    session.append(
        "assistant/message",
        assistant("第一次：郭靖走进房间。", 1),
    )
    session.append(
        "assistant/message",
        assistant("第二次：郭靖走进房间。", 2),
    )

    policy.on_turn_stopping(session, 2)

    attached = [
        event
        for event in session.events
        if event.type == "citation/attached" and event.data.get("turn") == 2
    ]
    assert attached == []
    assert all(
        "郭靖走进房间" not in item["text"]
        for event in session.events
        if event.type == "citation/attached"
        for item in event.data.get("citations", [])
    )


def test_turn_stopping_ignores_events_from_later_turns() -> None:
    session = make_session()
    policy = TurnCitationsPolicy(session)
    session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    append_tool(
        session,
        turn=1,
        call_id="c1",
        name="read_chapter",
        args={"chapter": 1, "start": 1, "end": 1},
        observation=read_obs(1, 1, 1, "郭靖走进房间。"),
    )
    session.append("assistant/message", assistant("郭靖说：“郭靖走进房间。”", 1))

    session.append("turn/start", {"turn": 2, "turn_id": "t2"})
    append_tool(
        session,
        turn=2,
        call_id="c2",
        name="read_chapter",
        args={"chapter": 2, "start": 1, "end": 1},
        observation=read_obs(2, 1, 1, "黄蓉离开房间。"),
    )
    session.append("assistant/message", assistant("第二轮引用：黄蓉离开房间。", 2))

    policy.on_turn_stopping(session, 1)

    data = last_attached(session)
    assert data["turn"] == 1
    assert data["observedSpans"] == 1
    assert {item["chapter"] for item in data["citations"]} == {1}
    assert all("黄蓉离开房间" not in item["text"] for item in data["citations"])


def test_read_observation_with_mismatched_chapter_is_not_cited() -> None:
    session = make_session()
    policy = TurnCitationsPolicy(session)
    session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    append_tool(
        session,
        turn=1,
        call_id="c1",
        name="read_chapter",
        args={"chapter": 1, "start": 1, "end": 1},
        observation=read_obs(2, 1, 1, "黄蓉离开房间。"),
    )
    session.append("assistant/message", assistant("原文说：“黄蓉离开房间。”", 1))

    policy.on_turn_stopping(session, 1)

    data = last_attached(session)
    assert data["observedSpans"] == 0
    assert data["citations"] == []


def test_read_observation_outside_requested_range_is_not_cited() -> None:
    session = make_session()
    policy = TurnCitationsPolicy(session)
    session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    append_tool(
        session,
        turn=1,
        call_id="c1",
        name="read_chapter",
        args={"chapter": 1, "start": 5, "end": 5},
        observation=read_obs(1, 1, 5, "黄蓉离开房间。"),
    )
    session.append("assistant/message", assistant("原文说：“黄蓉离开房间。”", 1))

    policy.on_turn_stopping(session, 1)

    data = last_attached(session)
    assert data["observedSpans"] == 0
    assert data["citations"] == []


def test_numbered_lines_outside_observation_bounds_are_not_cited() -> None:
    session = make_session()
    policy = TurnCitationsPolicy(session)
    session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    observation = {
        "chapter": 1,
        "title": "第1章",
        "start": 1,
        "end": 1,
        "text": "    1\t郭靖走进房间。\n    2\t黄蓉离开房间。",
    }
    append_tool(
        session,
        turn=1,
        call_id="c1",
        name="read_chapter",
        args={"chapter": 1, "start": 1, "end": 1},
        observation=observation,
    )
    session.append("assistant/message", assistant("原文说：“黄蓉离开房间。”", 1))

    policy.on_turn_stopping(session, 1)

    data = last_attached(session)
    assert data["observedSpans"] == 0
    assert data["citations"] == []


def test_search_hit_outside_requested_chapter_is_not_cited() -> None:
    session = make_session()
    policy = TurnCitationsPolicy(session)
    session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    append_tool(
        session,
        turn=1,
        call_id="c1",
        name="search_text",
        args={"pattern": "黄蓉", "chapter": 1},
        observation={
            "pattern": "黄蓉",
            "total": 1,
            "hits": [
                {
                    "chapter": 2,
                    "title": "第2章",
                    "line": 3,
                    "read_hint": {
                        "chapter": 2,
                        "line": 3,
                        "start": 1,
                        "end": 4,
                    },
                    "text": "黄蓉离开房间。",
                }
            ],
            "truncated": False,
            "order": "relevance",
        },
    )
    session.append("assistant/message", assistant("原文说：“黄蓉离开房间。”", 1))

    policy.on_turn_stopping(session, 1)

    data = last_attached(session)
    assert data["observedSpans"] == 0
    assert data["citations"] == []


def test_duplicate_call_ids_bind_results_by_source_event_seq() -> None:
    session = make_session()
    policy = TurnCitationsPolicy(session)
    session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    call_one = session.append(
        "tool/call",
        {
            "turn": 1,
            "step": 1,
            "callId": "dup",
            "name": "read_chapter",
            "arguments": json.dumps(
                {"chapter": 1, "start": 1, "end": 1}
            ),
        },
    )
    call_two = session.append(
        "tool/call",
        {
            "turn": 1,
            "step": 1,
            "callId": "dup",
            "name": "read_chapter",
            "arguments": json.dumps(
                {"chapter": 2, "start": 1, "end": 1}
            ),
        },
    )
    session.append(
        "tool/result",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "tool",
                "toolCallId": "dup",
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            read_obs(2, 1, 1, "黄蓉离开房间。"),
                            ensure_ascii=False,
                        ),
                    }
                ],
            },
        },
        source_event_seqs=(call_two.seq,),
    )
    session.append(
        "tool/result",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "tool",
                "toolCallId": "dup",
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            read_obs(1, 1, 1, "郭靖走进房间。"),
                            ensure_ascii=False,
                        ),
                    }
                ],
            },
        },
        source_event_seqs=(call_one.seq,),
    )
    session.append(
        "assistant/message",
        assistant(
            "郭靖说：“郭靖走进房间。”黄蓉说：“黄蓉离开房间。”",
            1,
        ),
    )

    policy.on_turn_stopping(session, 1)

    data = last_attached(session)
    assert data["observedSpans"] == 2
    pairs = {(item["chapter"], item["text"]) for item in data["citations"]}
    assert (1, "    1\t郭靖走进房间。") in pairs
    assert (2, "    1\t黄蓉离开房间。") in pairs
    for chapter, text in pairs:
        if chapter == 1:
            assert "黄蓉" not in text
        if chapter == 2:
            assert "郭靖" not in text


def test_fabricated_quote_is_not_marked_as_quoted_citation() -> None:
    session = make_session()
    policy = TurnCitationsPolicy(session)
    session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    append_tool(
        session,
        turn=1,
        call_id="c1",
        name="read_chapter",
        args={"chapter": 1, "start": 1, "end": 1},
        observation=read_obs(1, 1, 1, "郭靖走进房间。"),
    )
    session.append(
        "assistant/message",
        assistant("原文说：“这是一句从未读过的伪造原文。”", 1),
    )

    policy.on_turn_stopping(session, 1)

    data = last_attached(session)
    assert all(item["kind"] != "quoted" for item in data["citations"])
