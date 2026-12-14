from __future__ import annotations

import pytest

from bookfriend.harness import (
    Session,
    SessionEvent,
    SessionHeader,
    SurfaceOp,
    default_registry,
    json_value,
    text_message,
)
from bookfriend.harness.session.types import (
    EventInput,
    SessionValidationError,
    UnknownSessionEventTypeError,
)


def make_session() -> Session:
    return Session(
        SessionHeader(
            id="s1",
            created_at=1_700_000_000_000,
            metadata={"book_id": "book-1", "title": "测试书"},
        )
    )


def assistant_v1(text: str, *, tool_id: str | None = None) -> dict:
    content: list[dict] = [{"type": "text", "text": text}]
    if tool_id is not None:
        content.append(
            {
                "type": "tool-call",
                "id": tool_id,
                "name": "search_text",
                "arguments": "{}",
            }
        )
    return {
        "turn": 0,
        "step": 1,
        "message": {"role": "assistant", "content": content},
        "stream": [{"kind": "text", "text": text, "time": 1}],
    }


def test_append_assigns_contiguous_seq_and_time() -> None:
    session = make_session()
    first = session.append("turn/start", {"turn": 0, "turn_id": "t1"})
    second = session.append("user/message", text_message("user", "你好"))
    third = session.append("assistant/message", assistant_v1("你好"))
    session.append("turn/end", {"turn": 0, "reason": {"kind": "completed"}})

    assert [event.seq for event in session.events] == [0, 1, 2, 3]
    assert first.time <= second.time <= third.time
    assert session.seq == 4
    assert session.surface_nodes == (1, 2)
    assert [message["role"] for message in session.derive_messages()] == [
        "user",
        "assistant",
    ]


def test_json_value_is_lossless_and_rejects_non_json() -> None:
    assert json_value({"a": (1, 2)}) == {"a": [1, 2]}
    with pytest.raises(TypeError):
        json_value({"bad": {1, 2}})
    with pytest.raises(TypeError):
        json_value({"bad": float("nan")})
    with pytest.raises(TypeError):
        json_value({"bad": -0.0})
    with pytest.raises(TypeError):
        json_value({1: "non-string key"})


def test_unknown_event_type_fails_closed_unless_ignorable() -> None:
    session = make_session()
    with pytest.raises(UnknownSessionEventTypeError):
        session.append("future/required", {})
    session.append("future/optional", {"note": "ok"}, ignorable=True)
    assert session.events[0].ignorable is True
    assert session.events[0].type == "future/optional"


def test_surface_replace_must_cover_existing_nodes() -> None:
    session = make_session()
    session.append("user/message", text_message("user", "旧问题"))
    with pytest.raises(SessionValidationError):
        session.append(
            "user/message",
            text_message("user", "摘要"),
            surface_op=SurfaceOp("replace", 99, 99),
            source_event_seqs=(0,),
        )


def test_non_surface_event_rejects_surface_metadata() -> None:
    session = make_session()
    with pytest.raises(SessionValidationError):
        session.append(
            "turn/start",
            {"turn": 0},
            surface_op=SurfaceOp("append"),
        )


def test_batch_validation_is_atomic() -> None:
    session = make_session()
    with pytest.raises(SessionValidationError):
        session.append_events(
            [
                EventInput(
                    type="user/message",
                    data=text_message("user", "good"),
                    surface_op=SurfaceOp("append"),
                ),
                EventInput(
                    type="assistant/message",
                    data={"turn": 0, "step": 1, "message": {"role": "user"}},
                    surface_op=SurfaceOp("append"),
                ),
            ]
        )
    assert session.seq == 0


def test_model_history_and_human_transcript_diverge_after_replace() -> None:
    session = make_session()
    session.append("turn/start", {"turn": 0})
    user = session.append("user/message", text_message("user", "旧问题"))
    assert user.to_record()["surfaceOp"] == "append"
    assistant = session.append("assistant/message", assistant_v1("旧回答"))
    session.append("turn/end", {"turn": 0, "reason": {"kind": "completed"}})
    replacement = session.compact(
        message=text_message("user", "之前聊过旧问题。"),
        start_seq=user.seq,
        end_seq=assistant.seq,
    )
    record = replacement.to_record()
    assert record["surfaceOp"] == {
        "op": "replace",
        "startSeq": user.seq,
        "endSeq": assistant.seq,
    }
    assert record["sourceEventSeqs"] == [user.seq, assistant.seq]

    assert session.derive_messages() == [text_message("user", "之前聊过旧问题。")]
    transcript = default_registry().snapshot(session)["transcript"]["messages"]
    assert [item["message"]["content"][0]["text"] for item in transcript] == [
        "旧问题",
        "旧回答",
    ]


def test_replace_requires_every_shadowed_node() -> None:
    session = make_session()
    session.append("user/message", text_message("user", "u"))
    session.append("assistant/message", assistant_v1("a"))
    with pytest.raises(SessionValidationError):
        session.append(
            "user/message",
            text_message("user", "summary"),
            surface_op=SurfaceOp("replace", 0, 1),
            source_event_seqs=(0,),
        )


def test_assistant_message_cannot_cite_source_events() -> None:
    session = make_session()
    session.append("user/message", text_message("user", "u"))
    with pytest.raises(SessionValidationError):
        session.append(
            "assistant/message",
            assistant_v1("a"),
            source_event_seqs=(0,),
        )


def test_session_event_rejects_surface_type_without_op() -> None:
    with pytest.raises(SessionValidationError):
        SessionEvent(
            seq=0,
            time=1,
            type="user/message",
            data=text_message("user", "hi"),
        )


def test_committed_event_data_is_deeply_frozen() -> None:
    session = make_session()
    event = session.append("user/message", text_message("user", "hi"))
    with pytest.raises(TypeError):
        event.data["role"] = "assistant"
    with pytest.raises(TypeError):
        event.data["content"][0]["text"] = "changed"
    with pytest.raises(TypeError):
        event.data.__ior__({"x": 1})


def test_header_metadata_must_be_json() -> None:
    with pytest.raises(TypeError):
        SessionHeader(id="s1", created_at=1, metadata={"bad": {1, 2}})


def test_surface_op_and_ignorable_are_type_checked() -> None:
    with pytest.raises(SessionValidationError):
        SessionEvent(
            seq=0,
            time=1,
            type="user/message",
            data=text_message("user", "hi"),
            surface_op={"op": "append"},
        )
    with pytest.raises(SessionValidationError):
        SessionEvent(
            seq=0,
            time=1,
            type="future/required",
            data={},
            ignorable="yes",
        )


def test_append_committed_validates_surface_before_memory() -> None:
    session = make_session()
    session.append("user/message", text_message("user", "old"))
    bad = SessionEvent(
        seq=1,
        time=2,
        type="user/message",
        data=text_message("user", "bad"),
        surface_op=SurfaceOp("replace", 99, 99),
        source_event_seqs=(0,),
    )
    with pytest.raises(SessionValidationError):
        session.append_committed([bad])
    assert session.seq == 1
