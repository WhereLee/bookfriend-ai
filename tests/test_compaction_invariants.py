from __future__ import annotations
import pytest
from bookfriend.harness.agent import AgentOptions
from bookfriend.harness.compaction import (
    BasicCompactionEngine,
    CompactSpec,
    CompactionError,
    ManualCompactionError,
    SummaryOutput,
    compact_region,
    select_range,
    unmatched_compaction_start,
)
from bookfriend.harness.meter import TokenMeter
from bookfriend.harness.session import Session, SessionHeader
from support.scripted import (
    ScriptedAdapter,
    make_loop,
    text_script,
    user_text,
)

def _session(session_id: str = "compact") -> Session:
    session = Session(SessionHeader(id=session_id, created_at=0))
    session.append("turn/start", {"turn": 1})
    session.append("user/message", {"role": "user", "content": [{"type": "text", "text": "one " + "a" * 300}]})
    session.append("user/message", {"role": "user", "content": [{"type": "text", "text": "two " + "b" * 300}]})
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

def _engine(spec: CompactSpec) -> BasicCompactionEngine:
    return BasicCompactionEngine(
        ask_model=lambda _input: _summary("summary"),
        meter=TokenMeter(),
        spec=spec,
        provider="p",
        model="m",
    )

class _SwitchEngine:
    spec = CompactSpec(context_window=1000)
    def __init__(self) -> None:
        self.calls: list[dict] = []
    def compact_if_needed(self, session, **kwargs):
        self.calls.append(kwargs)
        if kwargs.get("require_below_threshold"):
            raise CompactionError("no range", code="MODEL_SWITCH_COMPACTION_FAILED")
        return None

def test_compaction_transaction_appends_start_summary_replace_end() -> None:
    session = _session("txn")
    result = compact_region(
        session,
        _range(session),
        lambda _input: _summary(),
        owner=1,
        stability="whole-surface",
    )
    types = [event.type for event in session.events]
    assert types[-4:] == ["compaction/start", "compaction/summary", "user/message", "compaction/end"]
    checkpoint = session.events[-2]
    assert checkpoint.data["source"]["kind"] == "compact-checkpoint"
    assert checkpoint.surface_op.op == "replace"
    assert result.shadowed_seqs
    assert session.derive_messages()[-1]["source"]["kind"] == "compact-checkpoint"
    assert unmatched_compaction_start(session) is None

def test_summary_must_be_strictly_smaller_than_replaced_region() -> None:
    session = _session("shrink")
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
    assert not any(event.type == "compaction/summary" for event in session.events)
    assert len(session.derive_messages()) == 2

def test_changed_surface_rejects_before_summary_commit() -> None:
    session = _session("changed")
    def summarize(_input):
        session.append(
            "user/message",
            {"role": "user", "content": [{"type": "text", "text": "late"}]},
        )
        return _summary()
    with pytest.raises(ManualCompactionError) as error:
        compact_region(session, _range(session), summarize, owner=1)
    assert error.value.code == "changed"
    assert not any(event.type == "compaction/summary" for event in session.events)
    assert any(event.type == "user/message" and event.data["content"][0]["text"] == "late" for event in session.events)

def test_summary_failure_closes_transaction_once_and_records_error() -> None:
    session = _session("close")
    def boom(_input):
        raise RuntimeError("model down")
    with pytest.raises(ManualCompactionError) as error:
        compact_region(session, _range(session), boom, owner=1)
    assert error.value.code == "commit"
    ends = [event for event in session.events if event.type == "compaction/end"]
    assert len(ends) == 1
    assert "model down" in ends[0].data["error"]
    assert unmatched_compaction_start(session) is None

def test_pre_step_pressure_compacts_then_continues() -> None:
    adapter = ScriptedAdapter(
        [text_script("first"), text_script("short summary"), text_script("second")]
    )
    spec = CompactSpec(context_window=300, threshold_ratio=0.5, retain_tokens=0)
    loop = make_loop(adapter, compaction=_engine(spec))
    session = Session(SessionHeader(id="trigger", created_at=0))
    agent = loop.create(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("one " + "a" * 2000))
    agent.when_idle()
    agent.followup(user_text("two"))
    agent.when_idle()
    assert any(event.type == "compaction/summary" for event in session.events)
    endings = [event for event in session.events if event.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "completed"
    assert len([event for event in session.events if event.type == "assistant/message"]) == 2

def test_model_switch_pressure_is_fail_closed() -> None:
    adapter = ScriptedAdapter([text_script("first")])
    loop = make_loop(adapter, compaction=None)
    session = Session(SessionHeader(id="switch", created_at=0))
    agent = loop.create(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("hello"))
    agent.when_idle()
    engine = _SwitchEngine()
    loop.compaction = engine
    agent2 = loop.create(session, AgentOptions("q", "m2")).agent
    agent2.followup(user_text("again"))
    agent2.when_idle()
    assert engine.calls
    assert engine.calls[0]["header"]["provider"] == "p"
    assert engine.calls[0]["require_below_threshold"] is True
    endings = [event for event in session.events if event.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "error"
