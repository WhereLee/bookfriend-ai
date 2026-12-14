from __future__ import annotations

import pytest

from bookfriend.harness import (
    Session,
    SessionHeader,
    default_registry,
    text_message,
)
from bookfriend.harness.session.types import (
    SessionValidationError,
    UnknownSessionEventTypeError,
)

CITATION = {
    "chapter": 2,
    "title": "第二回",
    "line": 10,
    "end": 12,
    "text": "原文引用",
    "kind": "quoted",
    "quote_hash": "abc",
}


def make_session() -> Session:
    return Session(
        SessionHeader(
            id="s1",
            created_at=1_700_000_000_000,
            metadata={"title": "测试书"},
        )
    )


def assistant(text: str, turn: int = 1) -> dict:
    return {
        "turn": turn,
        "step": 1,
        "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": text}],
        },
        "stream": [{"kind": "text", "text": text, "time": 1}],
    }


def test_citation_attached_merges_into_transcript_view() -> None:
    session = make_session()
    session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    session.append("user/message", text_message("user", "问题"))
    message = session.append("assistant/message", assistant("答案"))
    session.append(
        "citation/attached",
        {
            "turn": 1,
            "messageSeq": message.seq,
            "citations": [CITATION],
            "observedSpans": 1,
        },
    )
    session.append("turn/end", {"turn": 1, "reason": {"kind": "completed"}})

    view = default_registry().snapshot(session)
    entries = view["transcript"]["messages"]
    assert entries[-1]["message"]["citations"] == [CITATION]
    assert entries[-1]["message"]["observedSpans"] == 1


def test_transcript_skips_system_and_runtime_context() -> None:
    session = make_session()
    session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    system = {
        "role": "system",
        "content": [{"type": "text", "text": "系统提示"}],
    }
    session.append("system/message", {"turn": 1, "step": 1, "message": system})
    context = text_message("user", "运行时上下文")
    context["source"] = {
        "kind": "runtime-context",
        "form": "snapshot",
        "sections": [{"name": "ctx", "text": "运行时上下文"}],
    }
    session.append("user/message", context)
    session.append("user/message", text_message("user", "真正的问题"))
    session.append("assistant/message", assistant("答案"))
    session.append("turn/end", {"turn": 1, "reason": {"kind": "completed"}})

    entries = default_registry().snapshot(session)["transcript"]["messages"]
    texts = [
        entry["message"]["content"][0]["text"]
        for entry in entries
        if entry["message"]["content"]
    ]
    assert texts == ["真正的问题", "答案"]


def test_citation_attached_requires_complete_citation() -> None:
    session = make_session()
    session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    with pytest.raises(SessionValidationError):
        session.append(
            "citation/attached",
            {"turn": 1, "messageSeq": 2, "citations": [{"chapter": 1}]},
        )


def test_unknown_event_type_fails_closed() -> None:
    session = make_session()
    with pytest.raises(UnknownSessionEventTypeError):
        session.append("citation/unknown", {})
