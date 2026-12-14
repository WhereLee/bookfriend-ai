from __future__ import annotations

import threading

import pytest

from bookfriend.harness.compaction import (
    BasicCompactionEngine,
    CompactSpec,
    ManualCompactionError,
    SummaryOutput,
    compact_region,
    select_range,
    unmatched_compaction_start,
    validate_region,
)
from bookfriend.harness.meter import TokenMeter
from bookfriend.harness.session import Session, SessionHeader


def _session() -> Session:
    session = Session(SessionHeader(id="txn", created_at=0))
    session.append("turn/start", {"turn": 1})
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "one " + "a" * 300}]},
    )
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "two " + "b" * 300}]},
    )
    return session


def _summary(text: str = "short") -> SummaryOutput:
    return SummaryOutput(
        blocks=({"type": "text", "text": text},),
        provider="p",
        model="m",
    )


def _range(session: Session, retain: int = 0):
    measurement = TokenMeter().measure(session)
    return select_range(session, measurement.nodes, retain_tokens=retain)


def test_transaction_appends_start_summary_replace_end() -> None:
    session = _session()
    result = compact_region(
        session,
        _range(session),
        lambda _input: _summary(),
        owner=1,
        stability="whole-surface",
    )
    types = [event.type for event in session.events]
    assert types[-4:] == [
        "compaction/start",
        "compaction/summary",
        "user/message",
        "compaction/end",
    ]
    checkpoint = session.events[-2]
    assert checkpoint.data["source"]["kind"] == "compact-checkpoint"
    assert checkpoint.surface_op.op == "replace"
    assert result.shadowed_seqs
    assert session.derive_messages()[-1]["source"]["kind"] == "compact-checkpoint"
    assert unmatched_compaction_start(session) is None


def test_summary_must_be_strictly_smaller() -> None:
    session = _session()
    with pytest.raises(ManualCompactionError) as error:
        compact_region(
            session,
            _range(session),
            lambda _input: _summary("x" * 20_000),
            owner=1,
        )
    assert error.value.code == "summary"
    assert session.events[-1].type == "compaction/end"
    assert session.events[-1].data["error"]


def test_changed_surface_rejects_before_summary_commit() -> None:
    session = _session()
    range_ = _range(session)
    with pytest.raises(ManualCompactionError) as error:
        compact_region(
            session,
            range_,
            lambda _input: (
                session.append(
                    "user/message",
                    {"role": "user", "content": [{"type": "text", "text": "late"}]},
                )
                and _summary()
            ),
            owner=1,
        )
    assert error.value.code == "changed"
    assert not any(
        event.type == "compaction/summary" for event in session.events
    )


def test_unmatched_start_blocks_second_compaction() -> None:
    session = _session()
    range_ = _range(session)
    entered = threading.Event()
    release = threading.Event()

    def summarize(_input):
        entered.set()
        release.wait(2.0)
        return _summary()

    first_result: list[object] = []

    def first() -> None:
        try:
            first_result.append(
                compact_region(session, range_, summarize, owner=1)
            )
        except Exception as error:
            first_result.append(error)

    thread = threading.Thread(target=first, daemon=True)
    thread.start()
    assert entered.wait(2.0)
    second_range = _range(session)
    with pytest.raises(ManualCompactionError) as error:
        compact_region(session, second_range, lambda _input: _summary(), owner=1)
    assert error.value.code == "busy"
    release.set()
    thread.join(2.0)
    assert not isinstance(first_result[0], Exception)


def test_flush_failure_reports_persistence_after_commit() -> None:
    session = _session()
    with pytest.raises(ManualCompactionError) as error:
        compact_region(
            session,
            _range(session),
            lambda _input: _summary(),
            owner=1,
            flush=lambda: (_ for _ in ()).throw(RuntimeError("disk")),
        )
    assert error.value.code == "persistence"
    assert session.events[-1].type == "compaction/end"


def test_manual_compaction_requires_idle_and_range() -> None:
    session = _session()
    engine = BasicCompactionEngine(
        ask_model=lambda _input: _summary(),
        meter=TokenMeter(),
        spec=CompactSpec(context_window=10_000, retain_tokens=0),
    )
    with pytest.raises(ManualCompactionError) as error:
        engine.compact_now(session)
    assert error.value.code == "busy"
    session.append("turn/end", {"turn": 1, "reason": {"kind": "completed"}})
    assert engine.compact_now(session) is not None


def test_selected_span_stability_allows_outside_growth() -> None:
    session = _session()
    range_ = _range(session)
    balance = validate_region(session, range_.start_seq, range_.end_seq)
    result = compact_region(
        session,
        balance,
        lambda _input: (
            session.append(
                "user/message",
                {"role": "user", "content": [{"type": "text", "text": "new"}]},
            )
            and _summary()
        ),
        owner=1,
        stability="selected-span",
    )
    assert result.compaction_id
