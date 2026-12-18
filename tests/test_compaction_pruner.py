from __future__ import annotations

import pytest

from bookfriend.harness.compaction import (
    MARKER,
    PruneConfig,
    prune_content,
    prune_session,
    surface_entries,
)
from bookfriend.harness.meter import estimate_message, fold_surface
from bookfriend.harness.session import Session, SessionHeader


def _session() -> Session:
    return Session(SessionHeader(id="prune", created_at=0))


def _tool_result(session: Session, call_id: str, text: str) -> int:
    return session.append(
        "tool/result",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "tool",
                "toolCallId": call_id,
                "content": [{"type": "text", "text": text}],
            },
        },
    ).seq


def test_prune_content_keeps_head_and_tail() -> None:
    config = PruneConfig(max_tokens=40, head_ratio=0.5, tail_ratio=0.25)
    content = [{"type": "text", "text": "H" * 200 + "T" * 50}]
    pruned = prune_content(content, config)
    assert pruned is not None
    text = pruned[0]["text"]
    assert text.startswith("H" * 40)
    assert text.endswith("T" * 10)
    assert MARKER in text
    from bookfriend.harness.meter import estimate_text

    assert estimate_text(text) <= config.max_tokens
    assert "chars omitted" in text
    assert prune_content([{"type": "text", "text": "short"}], config) is None


def test_prune_content_preserves_non_text_blocks() -> None:
    config = PruneConfig(max_tokens=40, head_ratio=0.5, tail_ratio=0.25)
    content = [
        {"type": "text", "text": "x" * 100},
        {"type": "text", "text": "y" * 100},
    ]
    pruned = prune_content(content, config)
    assert pruned is not None
    assert len([b for b in pruned if b["type"] == "text"]) == 1


def test_prune_config_rejects_impossible_budget() -> None:
    with pytest.raises(ValueError):
        PruneConfig(max_tokens=5)
    with pytest.raises(ValueError):
        PruneConfig(max_tokens=40, head_ratio=0.8, tail_ratio=0.4)


def test_prune_session_shadows_old_tool_result_and_keeps_pairing() -> None:
    session = _session()
    seq = _tool_result(session, "c1", "z" * 500)
    before = estimate_message(session.event_at(seq).data["message"])
    results = prune_session(
        session,
        PruneConfig(max_tokens=40, head_ratio=0.5, tail_ratio=0.25),
    )
    assert len(results) == 1
    assert results[0].shadowed_seq == seq
    replacement = session.surface_nodes[-1]
    assert replacement != seq
    message = session.derive_messages()[-1]
    assert message["toolCallId"] == "c1"
    assert MARKER in message["content"][0]["text"]
    prune_event = [
        event for event in session.events if event.type == "compaction/prune"
    ][0]
    assert prune_event.data["shadowedTokenCount"] == before
    assert prune_event.data["omittedChars"] > 0
    assert fold_surface(session.events).total > 0
    assert all(
        entry.message is not None for entry in surface_entries(session)
    )
    assert session.surface_generation == 1
    assert replacement in session.surface_nodes
