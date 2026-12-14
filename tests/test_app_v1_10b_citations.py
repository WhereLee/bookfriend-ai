from __future__ import annotations

import json
from types import SimpleNamespace

from bookfriend.app.citations import TurnCitationsPolicy, quoted_texts
from bookfriend.harness import Session, SessionHeader

ANSWER = "郭靖说：“侠之大者，为国为民。”这就是他的选择。"
OBSERVATION = {
    "chapter": 1,
    "start": 1,
    "end": 3,
    "title": "第一回",
    "text": "郭靖说：“侠之大者，为国为民。”",
}


def make_session() -> Session:
    return Session(SessionHeader(id="s1", created_at=1_700_000_000_000))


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


def test_quoted_texts_extracts_chinese_quotes() -> None:
    assert quoted_texts(ANSWER) == ["侠之大者，为国为民。"]
    assert quoted_texts("短“引”不算") == []


def test_turn_policy_attaches_citations_and_ask() -> None:
    session = make_session()
    policy = TurnCitationsPolicy(session)
    session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    session.append(
        "tool/call",
        {
            "turn": 1,
            "step": 1,
            "callId": "c1",
            "name": "read_chapter",
            "arguments": json.dumps({"chapter": 1, "start": 1, "end": 3}),
        },
    )
    session.append(
        "tool/result",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "tool",
                "toolCallId": "c1",
                "content": [
                    {"type": "text", "text": json.dumps(OBSERVATION, ensure_ascii=False)}
                ],
            },
        },
    )
    message = session.append("assistant/message", assistant(ANSWER, 1))
    policy.on_turn_stopping(session, 1)

    attached = [event for event in session.events if event.type == "citation/attached"]
    assert len(attached) == 1
    data = attached[0].data
    assert data["turn"] == 1
    assert data["messageSeq"] == message.seq
    assert data["observedSpans"] >= 1
    assert data["citations"]
    assert any(item["kind"] == "quoted" for item in data["citations"])

    session.append("turn/start", {"turn": 2, "turn_id": "t2"})
    decision = policy.post_execute(
        SimpleNamespace(),
        SimpleNamespace(value={"ask": {"question": "你读到哪了？", "options": ["开头"]}}),
    )
    assert decision is not None and decision.concludes_turn is True
    policy.on_turn_stopping(session, 2)
    asks = [event for event in session.events if event.type == "ask/request"]
    assert asks[0].data == {"question": "你读到哪了？", "options": ["开头"]}
