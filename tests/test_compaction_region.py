from __future__ import annotations

import pytest

from bookfriend.harness.compaction import (
    UnbalancedSurfaceError,
    balance_profile,
    select_range,
    surface_entries,
    validate_region,
)
from bookfriend.harness.compaction.region import RangeChangedError
from bookfriend.harness.meter import TokenMeter
from bookfriend.harness.session import Session, SessionHeader


def _session() -> Session:
    return Session(SessionHeader(id="region", created_at=0))


def _user(session: Session, text: str) -> int:
    return session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": text}]},
    ).seq


def _call(session: Session, call_id: str) -> int:
    return session.append(
        "assistant/message",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool-call",
                        "id": call_id,
                        "name": "t",
                        "arguments": "{}",
                    }
                ],
                "source": {"kind": "model", "provider": "p", "model": "m"},
            },
            "stream": [],
        },
    ).seq


def _result(session: Session, call_id: str) -> int:
    return session.append(
        "tool/result",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "tool",
                "toolCallId": call_id,
                "content": [{"type": "text", "text": "r"}],
            },
        },
    ).seq


def _system(session: Session) -> int:
    return session.append(
        "system/message",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "system",
                "content": [{"type": "text", "text": "sys"}],
            },
        },
    ).seq


def test_negative_balance_is_corrupt() -> None:
    session = _session()
    _result(session, "missing")
    with pytest.raises(UnbalancedSurfaceError):
        balance_profile(surface_entries(session))


def test_selection_protects_system_head() -> None:
    session = _session()
    _system(session)
    _user(session, "a" * 100)
    _user(session, "b" * 100)
    measurement = TokenMeter().measure(session)
    selected = select_range(session, measurement.nodes, retain_tokens=0)
    assert selected is not None
    assert selected.start_seq != session.surface_nodes[0]
    assert all(
        entry.event.type != "system/message" for entry in selected.entries
    )


def test_selection_returns_none_when_retain_covers_surface() -> None:
    session = _session()
    _system(session)
    _user(session, "a" * 40)
    measurement = TokenMeter().measure(session)
    assert select_range(session, measurement.nodes, retain_tokens=1_000) is None


def test_selection_extends_end_to_close_tool_pair() -> None:
    session = _session()
    _system(session)
    _user(session, "small")
    _call(session, "c1")
    _result(session, "c1")
    _user(session, "tail")
    measurement = TokenMeter().measure(session)
    selected = select_range(session, measurement.nodes, retain_tokens=0)
    assert selected is not None
    seqs = selected.shadowed_seqs
    call_seq = session.surface_nodes[-3]
    result_seq = session.surface_nodes[-2]
    assert (call_seq in seqs) == (result_seq in seqs)
    if call_seq in seqs:
        assert result_seq in seqs


def test_validate_region_rejects_split_pairs_and_system() -> None:
    session = _session()
    system_seq = _system(session)
    _user(session, "a")
    call_seq = _call(session, "c1")
    result_seq = _result(session, "c1")
    with pytest.raises(UnbalancedSurfaceError):
        validate_region(session, result_seq, result_seq)
    with pytest.raises(UnbalancedSurfaceError):
        validate_region(session, call_seq, call_seq)
    with pytest.raises(RangeChangedError):
        validate_region(session, system_seq, system_seq)
    balanced = validate_region(session, session.surface_nodes[1], result_seq)
    assert balanced.shadowed_seqs[-2:] == (call_seq, result_seq)


def test_stale_measurement_is_rejected() -> None:
    session = _session()
    _system(session)
    _user(session, "a")
    measurement = TokenMeter().measure(session)
    _user(session, "b")
    with pytest.raises(RangeChangedError):
        select_range(session, measurement.nodes, retain_tokens=0)
