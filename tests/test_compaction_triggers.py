from __future__ import annotations

from bookfriend.harness.agent import AgentOptions
from bookfriend.harness.compaction import (
    BasicCompactionEngine,
    CompactSpec,
    CompactionError,
    SummaryOutput,
)
from bookfriend.harness.context import SystemPrompt
from bookfriend.harness.meter import TokenMeter
from bookfriend.harness.session import Session, SessionHeader, SurfaceOp

from v1_04_helpers import (
    ScriptedAdapter,
    error_script,
    make_loop,
    text_script,
    user_text,
)


def _session(id_: str = "trigger") -> Session:
    return Session(SessionHeader(id=id_, created_at=0))


def _summary(_input) -> SummaryOutput:
    return SummaryOutput(
        blocks=({"type": "text", "text": "summary"},),
        provider="p",
        model="m",
    )


def _engine(spec: CompactSpec) -> BasicCompactionEngine:
    return BasicCompactionEngine(
        ask_model=_summary,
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
            raise CompactionError(
                "no range", code="MODEL_SWITCH_COMPACTION_FAILED"
            )
        return None


def test_pre_step_pressure_compacts_then_continues() -> None:
    adapter = ScriptedAdapter(
        [text_script("first"), text_script("short summary"), text_script("second")]
    )
    spec = CompactSpec(
        context_window=300, threshold_ratio=0.5, retain_tokens=0
    )
    loop = make_loop(adapter, compaction=_engine(spec))
    session = _session()
    agent = loop.create(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("one " + "a" * 2000))
    agent.when_idle()
    agent.followup(user_text("two"))
    agent.when_idle()
    assert any(e.type == "compaction/summary" for e in session.events)
    endings = [e for e in session.events if e.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "completed"
    assistant = [e for e in session.events if e.type == "assistant/message"]
    assert len(assistant) == 2


def test_model_switch_pressure_is_fail_closed() -> None:
    adapter = ScriptedAdapter([text_script("first")])
    loop = make_loop(adapter, compaction=None)
    session = _session()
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
    endings = [e for e in session.events if e.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "error"


def test_overflow_error_retries_only_after_generation_advance() -> None:
    adapter = ScriptedAdapter(
        [
            error_script("CONTEXT_WINDOW_EXCEEDED", "too big"),
            text_script("recovered"),
        ]
    )
    spec = CompactSpec(
        context_window=1_000_000, threshold_ratio=0.9, retain_tokens=0
    )
    loop = make_loop(
        adapter, system_prompt=SystemPrompt(default_text="sys"), compaction=_engine(spec)
    )
    session = _session()
    agent = loop.create(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("x" * 4000))
    agent.when_idle()
    assert len(adapter.calls) == 2
    assert any(e.type == "compaction/summary" for e in session.events)
    endings = [e for e in session.events if e.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "completed"
    assistant = [e for e in session.events if e.type == "assistant/message"]
    assert len(assistant) == 1


def test_overflow_without_generation_advance_keeps_original_error() -> None:
    class _Noop:
        spec = CompactSpec(context_window=1000)
        called = False

        def compact_if_needed(self, session, **kwargs):
            self.called = True
            return None

    adapter = ScriptedAdapter([error_script("CONTEXT_WINDOW_EXCEEDED", "too big")])
    engine = _Noop()
    loop = make_loop(adapter, compaction=engine)
    session = _session()
    agent = loop.create(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("hi"))
    agent.when_idle()
    assert engine.called is True
    endings = [e for e in session.events if e.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "error"
    assert "too big" in endings[-1].data["reason"]["error"]["message"]


def test_series_header_after_surface_replacement() -> None:
    adapter = ScriptedAdapter([text_script("one"), text_script("two")])
    loop = make_loop(adapter)
    session = _session("series")
    agent = loop.create(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("first"))
    agent.when_idle()
    user = [e for e in session.events if e.type == "user/message"][-1]
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "rewritten"}]},
        surface_op=SurfaceOp("replace", user.seq, user.seq),
        source_event_seqs=(user.seq,),
    )
    agent.followup(user_text("second"))
    agent.when_idle()
    reasons = [e.data["reason"] for e in session.events if e.type == "request/header"]
    assert reasons[:2] == ["initial", "series"]


def test_runtime_context_written_once_when_unchanged() -> None:
    prompt = SystemPrompt(default_text="sys")
    prompt.context("time-context", "fixed")
    adapter = ScriptedAdapter([text_script("one"), text_script("two")])
    loop = make_loop(adapter, system_prompt=prompt)
    session = _session("runtime-loop")
    agent = loop.create(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("first"))
    agent.when_idle()
    agent.followup(user_text("second"))
    agent.when_idle()
    runtime = [
        e
        for e in session.events
        if e.type == "user/message"
        and isinstance(e.data.get("source"), dict)
        and e.data["source"].get("kind") == "runtime-context"
    ]
    assert len(runtime) == 1
    assert runtime[0].data["source"]["sections"][0]["name"] == "time-context"


def test_system_rebuild_after_compaction_retry() -> None:
    prompt = SystemPrompt(default_text="stable prompt")
    adapter = ScriptedAdapter(
        [
            error_script("CONTEXT_WINDOW_EXCEEDED", "too big"),
            text_script("recovered"),
        ]
    )
    spec = CompactSpec(
        context_window=1_000_000, threshold_ratio=0.9, retain_tokens=0
    )
    loop = make_loop(
        adapter, system_prompt=prompt, compaction=_engine(spec)
    )
    session = _session("rebuild")
    agent = loop.create(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("x" * 2000))
    agent.when_idle()
    systems = [e for e in session.events if e.type == "system/message"]
    assert len(systems) == 2
    assert systems[-1].data["message"]["source"].get("reset") is True


def test_overflow_retries_again_after_a_rebuild() -> None:
    adapter = ScriptedAdapter(
        [
            error_script("CONTEXT_WINDOW_EXCEEDED", "too big"),
            text_script("recovered one"),
            error_script("CONTEXT_WINDOW_EXCEEDED", "too big again"),
            text_script("recovered two"),
        ]
    )
    spec = CompactSpec(
        context_window=1_000_000, threshold_ratio=0.9, retain_tokens=0
    )
    loop = make_loop(
        adapter,
        system_prompt=SystemPrompt(default_text="sys"),
        compaction=_engine(spec),
    )
    session = _session("overflow-twice")
    agent = loop.create(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("z" * 4000))
    agent.when_idle()
    agent.followup(user_text("y" * 4000))
    agent.when_idle()
    summaries = [e for e in session.events if e.type == "compaction/summary"]
    assert len(summaries) == 2
    endings = [e for e in session.events if e.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "completed"
    measurement = TokenMeter().measure(session)
    assert tuple(node.seq for node in measurement.nodes) == session.surface_nodes
