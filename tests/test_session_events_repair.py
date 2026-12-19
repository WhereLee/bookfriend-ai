from __future__ import annotations
from pathlib import Path
import pytest
from bookfriend.harness import UnknownSessionEventTypeError
from bookfriend.harness.session import (
    JsonlSessionPersistence,
    Session,
    SessionHeader,
    interrupted_draft_from_events,
)
from bookfriend.harness.session.jsonl import CorruptSessionError
from bookfriend.harness.session.types import SessionValidationError, SurfaceOp
USER_TEXT = {"role": "user", "content": [{"type": "text", "text": "hello"}]}

def _read_all(persistence: JsonlSessionPersistence, session_id: str):
    handle = persistence.open(session_id, access="read")
    try:
        return handle.read()
    finally:
        handle.close()

def test_append_only_sequence_and_derived_messages() -> None:
    session = Session(SessionHeader(id="seq", created_at=0))
    session.append("turn/start", {"turn": 1, "turn_id": "t1"})
    session.append("step/start", {"turn": 1, "step": 1})
    session.append("user/message", USER_TEXT)
    session.append(
        "assistant/message",
        {
            "turn": 1,
            "step": 1,
            "message": {"role": "assistant", "content": [{"type": "text", "text": "hi"}]},
            "stream": [],
            "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
        },
    )
    session.append("turn/end", {"turn": 1, "reason": {"kind": "completed"}})
    seqs = [event.seq for event in session.events]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert session.events[-1].type == "turn/end"
    messages = session.derive_messages()
    assert [message["role"] for message in messages] == ["user", "assistant"]
    assert messages[-1]["content"][0]["text"] == "hi"
    assert session.surface_nodes == tuple(
        event.seq for event in session.events if event.surface_op is not None
    )

def test_surface_replace_shadows_old_message() -> None:
    session = Session(SessionHeader(id="surface", created_at=0))
    session.append("turn/start", {"turn": 1})
    old = session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "old"}]},
    )
    replacement = session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "new"}]},
        surface_op=SurfaceOp("replace", old.seq, old.seq),
        source_event_seqs=(old.seq,),
    )
    assert replacement.surface_op == SurfaceOp("replace", old.seq, old.seq)
    texts = [
        block["text"]
        for message in session.derive_messages()
        for block in message.get("content", [])
        if block.get("type") == "text"
    ]
    assert "new" in texts
    assert "old" not in texts
    assert old.seq not in session.surface_nodes
    assert replacement.seq in session.surface_nodes

def test_b2a_legacy_events_and_origins_are_rejected() -> None:
    session = Session(SessionHeader(id="legacy", created_at=0))
    rejected = [
        ("ask/request", {"question": "q", "options": ["a"]}),
        ("ask/resolved", {"reason": "r"}),
        ("citation/attached", {"turn": 0, "messageSeq": 1, "citations": []}),
    ]
    for event_type, data in rejected:
        with pytest.raises(UnknownSessionEventTypeError):
            session.append(event_type, data)
    assert list(session.events) == []
    turn = Session(SessionHeader(id="forked", created_at=0))
    turn.append("turn/start", {"turn": 1})
    with pytest.raises(SessionValidationError, match="unsupported turn end kind"):
        turn.append("turn/end", {"turn": 1, "reason": {"kind": "forked"}})
    assert not any(event.type == "turn/end" for event in turn.events)
    with pytest.raises(SessionValidationError):
        SessionHeader(id="side", created_at=0, origin="side")
    assert SessionHeader(id="child", created_at=0, origin="subagent").origin == "subagent"

def test_jsonl_roundtrip_torn_tail_and_middle_corruption(tmp_path: Path) -> None:
    persistence = JsonlSessionPersistence(tmp_path / "sessions")
    handle = persistence.create(SessionHeader(id="ok", created_at=0))
    handle.session.append("turn/start", {"turn": 1})
    handle.session.append("user/message", USER_TEXT)
    handle.close()
    original = [event.seq for event in _read_all(persistence, "ok")]
    assert original == [0, 1]
    path = persistence.path("ok")
    with path.open("a", encoding="utf-8") as file:
        file.write('{"seq":2,"time":1,"type":"user/message"')
    assert [event.seq for event in _read_all(persistence, "ok")] == [0, 1]
    bad = persistence.create(SessionHeader(id="bad", created_at=0))
    bad.session.append("turn/start", {"turn": 1})
    bad.close()
    bad_path = persistence.path("bad")
    lines = bad_path.read_text(encoding="utf-8").splitlines()
    bad_path.write_text(
        "\n".join([lines[0], "not-json", *lines[1:]]) + "\n", encoding="utf-8"
    )
    with pytest.raises(CorruptSessionError):
        _read_all(persistence, "bad")

def test_open_turn_repair_reconstructs_interrupted_draft(tmp_path: Path) -> None:
    persistence = JsonlSessionPersistence(tmp_path / "sessions")
    handle = persistence.create(SessionHeader(id="crashed", created_at=0))
    session = handle.session
    session.append("turn/start", {"turn": 1})
    session.append("step/start", {"turn": 1, "step": 1})
    session.append("user/message", USER_TEXT)
    session.append(
        "assistant/stream", {"turn": 1, "step": 1, "kind": "text", "delta": "half"}
    )
    handle.close()
    repairs = persistence.repair_all_open_turns()
    assert repairs
    events = _read_all(persistence, "crashed")
    assert events[-1].type == "turn/end"
    assert events[-1].data["reason"]["kind"] == "interrupted"
    draft = interrupted_draft_from_events(events)
    assert draft is not None and draft["text"] == "half" and draft["reason"] == "interrupted"
    assert not any(repair.closers for repair in persistence.repair_all_open_turns())
