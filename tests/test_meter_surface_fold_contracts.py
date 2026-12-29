from __future__ import annotations

from bookfriend.harness.meter import TokenMeter, fold_surface
from bookfriend.harness.meter.surface_fold import SurfaceFold, apply_surface_event
from bookfriend.harness.session import Session, SessionHeader
from bookfriend.harness.session.types import SurfaceOp


def _dialogue(session: Session, user_text: str, assistant_text: str) -> tuple[int, int]:
    session.append("turn/start", {"turn": 1})
    user = {"role": "user", "content": [{"type": "text", "text": user_text}]}
    assistant = {
        "role": "assistant",
        "content": [{"type": "text", "text": assistant_text}],
    }
    user_event = session.append("user/message", user)
    assistant_event = session.append(
        "assistant/message",
        {"turn": 1, "step": 1, "message": assistant, "stream": []},
    )
    session.append("turn/end", {"turn": 1, "reason": {"kind": "completed"}})
    return user_event.seq, assistant_event.seq


def _compacted_session() -> tuple[Session, int, int]:
    session = Session(SessionHeader(id="fold-contract", created_at=0))
    first_user, first_assistant = _dialogue(session, "first question", "first answer")
    _dialogue(session, "second question", "second answer")
    session.append(
        "compaction/summary",
        {
            "compactionId": "c1",
            "summary": [{"type": "text", "text": "短摘要"}],
            "shadowedRange": {"start": first_user, "end": first_assistant},
            "shadowedSeqs": [first_user, first_assistant],
            "shadowedTokenCount": 1,
            "provider": "p",
            "model": "m",
        },
    )
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "短摘要"}]},
        surface_op=SurfaceOp("replace", first_user, first_assistant),
        source_event_seqs=(first_user, first_assistant),
    )
    return session, first_user, first_assistant


def test_apply_surface_event_matches_fold_surface_and_meter() -> None:
    session, _first_user, _first_assistant = _compacted_session()

    folded = fold_surface(session.events)
    incremental = SurfaceFold()
    for event in session.events:
        apply_surface_event(incremental, event)
    measured = TokenMeter().measure(session)

    assert [node.seq for node in incremental.nodes()] == [
        node.seq for node in folded.nodes()
    ]
    assert incremental.total == folded.total
    assert [node.seq for node in measured.nodes] == [
        node.seq for node in folded.nodes()
    ]
    assert measured.surface_tokens == folded.total
    assert incremental.pending_shadows == {}


def test_apply_surface_event_replaces_shadowed_range_with_summary_price() -> None:
    session, first_user, first_assistant = _compacted_session()
    replace_event = session.events[-1]

    fold = SurfaceFold()
    pending_at_summary: dict[frozenset[int], int] | None = None
    for event in session.events:
        apply_surface_event(fold, event)
        if event.type == "compaction/summary":
            pending_at_summary = dict(fold.pending_shadows)

    assert pending_at_summary == {frozenset({first_user, first_assistant}): 1}
    assert fold.pending_shadows == {}
    assert replace_event.seq in {node.seq for node in fold.nodes()}
    assert {node.seq for node in fold.nodes()}.isdisjoint(
        {first_user, first_assistant}
    )
    assert fold.total == sum(node.heuristic for node in fold.nodes())
