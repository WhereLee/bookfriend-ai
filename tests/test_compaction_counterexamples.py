from __future__ import annotations

import threading

import pytest

from bookfriend.harness.compaction import (
    BasicCompactionEngine,
    CompactSpec,
    CompactionError,
    ManualCompactionError,
    SummaryOutput,
    compact_region,
    frame_summary,
    recover_stale_compaction,
    select_range,
    unmatched_compaction_start,
)
from bookfriend.harness.meter import TokenMeter
from bookfriend.harness.session import Session, SessionHeader


class _FailEndSink:
    def append(self, events) -> None:
        for event in events:
            if event.type == "compaction/end":
                raise RuntimeError("close down")

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass


def _session(id_: str = "counter", sink=None) -> Session:
    session = Session(SessionHeader(id=id_, created_at=0), sink=sink)
    session.append("turn/start", {"turn": 1})
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "a" * 400}]},
    )
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "b" * 400}]},
    )
    return session


def _summary(text: str = "short", blocks=None) -> SummaryOutput:
    return SummaryOutput(
        blocks=blocks or ({"type": "text", "text": text},),
        provider="p",
        model="m",
    )


def _range(session: Session, retain: int = 0):
    measurement = TokenMeter().measure(session)
    return select_range(session, measurement.nodes, retain_tokens=retain)


def test_image_summary_block_is_rejected() -> None:
    with pytest.raises(CompactionError):
        frame_summary(({"type": "image", "data": "x"},))
    session = _session()
    with pytest.raises(ManualCompactionError) as error:
        compact_region(
            session,
            _range(session),
            lambda _input: _summary(
                blocks=({"type": "image", "data": "x"},)
            ),
            owner=1,
        )
    assert error.value.code == "summary"


def test_system_only_surface_has_no_range() -> None:
    session = Session(SessionHeader(id="system-only", created_at=0))
    session.append(
        "system/message",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "system",
                "content": [{"type": "text", "text": "sys"}],
            },
        },
    )
    measurement = TokenMeter().measure(session)
    assert select_range(session, measurement.nodes, retain_tokens=0) is None


def test_close_failure_leaves_unmatched_start() -> None:
    session = _session("close-fail", sink=_FailEndSink())
    with pytest.raises(ManualCompactionError):
        compact_region(
            session,
            _range(session),
            lambda _input: _summary(),
            owner=1,
        )
    assert unmatched_compaction_start(session) is not None


def test_summary_error_closes_transaction_once() -> None:
    session = _session()

    def boom(_input):
        raise RuntimeError("model down")

    with pytest.raises(ManualCompactionError) as error:
        compact_region(session, _range(session), boom, owner=1)
    assert error.value.code == "commit"
    ends = [e for e in session.events if e.type == "compaction/end"]
    assert len(ends) == 1
    assert "model down" in ends[0].data["error"]
    assert unmatched_compaction_start(session) is None


def test_summary_smaller_counterexample_blocks_shrink_regression() -> None:
    session = _session()
    with pytest.raises(ManualCompactionError):
        compact_region(
            session,
            _range(session),
            lambda _input: _summary("b" * 2_000),
            owner=1,
        )
    summaries = [e for e in session.events if e.type == "compaction/summary"]
    assert summaries == []
    assert session.derive_messages()[0]["content"][0]["text"].startswith("a")
    assert len(session.derive_messages()) == 2


class _FailFirstEndSink:
    def __init__(self, failures: int = 2) -> None:
        self.failures_left = failures

    def append(self, events) -> None:
        for event in events:
            if event.type == "compaction/end" and self.failures_left > 0:
                self.failures_left -= 1
                raise RuntimeError("close down once")

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass


def test_failed_close_is_auto_recovered_by_the_next_compaction(
    caplog,
) -> None:
    import logging

    session = _session("close-recover", sink=_FailFirstEndSink())
    spec = CompactSpec(context_window=300, threshold_ratio=0.5, retain_tokens=0)
    engine = BasicCompactionEngine(
        ask_model=lambda _input: _summary(),
        meter=TokenMeter(),
        spec=spec,
    )
    with caplog.at_level(logging.WARNING):
        with pytest.raises(ManualCompactionError):
            engine.compact_if_needed(
                session, trigger="pre-step", owner=1
            )
    stale = unmatched_compaction_start(session)
    assert stale is not None
    assert any(
        "failed to append compaction/end" in record.getMessage()
        for record in caplog.records
    )
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "c" * 400}]},
    )

    with caplog.at_level(logging.WARNING):
        result = engine.compact_if_needed(
            session, trigger="pre-step", owner=1
        )
    assert result is not None
    assert result.compaction_id
    assert unmatched_compaction_start(session) is None
    assert any(
        "closed stale compaction" in record.getMessage()
        for record in caplog.records
    )


def test_auto_compaction_does_not_recover_a_live_compaction() -> None:
    session = _session("live-recover")
    entered = threading.Event()
    release = threading.Event()

    def summarize(_input):
        entered.set()
        assert release.wait(2.0)
        return _summary()

    spec = CompactSpec(context_window=300, threshold_ratio=0.5, retain_tokens=0)
    engine = BasicCompactionEngine(
        ask_model=summarize,
        meter=TokenMeter(),
        spec=spec,
    )
    outcome: list[object] = []

    def first() -> None:
        try:
            outcome.append(
                engine.compact_if_needed(
                    session, trigger="pre-step", owner=1
                )
            )
        except Exception as error:
            outcome.append(error)

    thread = threading.Thread(target=first, daemon=True)
    thread.start()
    assert entered.wait(2.0)
    live = unmatched_compaction_start(session)
    assert live is not None

    assert (
        engine.compact_if_needed(session, trigger="pre-step", owner=1)
        is None
    )
    assert recover_stale_compaction(session, owner=1) is None
    assert unmatched_compaction_start(session) == live
    release.set()
    thread.join(2.0)
    assert not isinstance(outcome[0], Exception)
    assert outcome[0] is not None
    assert unmatched_compaction_start(session) is None
