from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from bookfriend.harness.agent import (
    AgentCancelCause,
    AgentInbox,
    AgentOptions,
    PreStepDecision,
    ToolStep,
)
from bookfriend.harness.compaction import (
    BasicCompactionEngine,
    CompactSpec,
    CompactionError,
    LlmSummarizer,
    PruneConfig,
    SummaryInput,
    prune_session,
)
from bookfriend.harness.jobs.ring import OutputRing
from bookfriend.harness.llm import (
    AttemptChunk,
    AttemptEnd,
    AttemptRun,
    AttemptStart,
    BlockStart,
    CancelReason,
    CancelToken,
    CircuitConfig,
    FallbackExecutor,
    FinishChunk,
    LlmRuntime,
    ProviderCircuitBreaker,
    RetryPolicy,
    RetryState,
    Route,
    RoutePlan,
    Stop,
    SuccessOutcome,
    TextDelta,
    TokenUsage,
    UsageChunk,
    ToolCallBlock,
)
from bookfriend.harness.meter import TokenMeter, estimate_message, estimate_messages, estimate_tools
from bookfriend.harness.session import (
    JsonlSessionPersistence,
    Session,
    SessionHeader,
    SurfaceOp,
    interrupted_draft_from_events,
)
from bookfriend.harness.subagent import (
    SubagentActivationSpec,
    SubagentRuntime,
    register_control_tools,
)
from bookfriend.harness.tools import (
    TOOL_ABORTED,
    ToolPipeline,
    ToolRegistry,
    ToolResult,
)

from support.scripted import (
    RouterAdapter,
    ScriptedAdapter,
    error_script,
    make_loop,
    make_session,
    text_script,
    tool_script,
    user_text,
)
from support.tools import call, make_tool


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def _user_texts(session: Session) -> list[str]:
    texts: list[str] = []
    for event in session.events:
        if event.type != "user/message":
            continue
        content = event.data.get("content")
        if not isinstance(content, list):
            continue
        texts.append(
            "".join(
                str(block.get("text") or "")
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            )
        )
    return texts


def _assistant_texts(session: Session) -> list[str]:
    texts: list[str] = []
    for event in session.events:
        if event.type != "assistant/message":
            continue
        message = event.data.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        texts.append(
            "".join(
                str(block.get("text") or "")
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            )
        )
    return texts


def _subagent_runtime(
    tmp_path: Path, adapter: object, *, allow_idle_wake: bool = False
):
    loop = make_loop(adapter)
    runtime = SubagentRuntime(
        loop=loop,
        persistence=JsonlSessionPersistence(tmp_path / "sessions"),
        allow_idle_wake=lambda _: allow_idle_wake,
    )
    parent = loop.create(
        Session(SessionHeader(id="parent", created_at=0)),
        AgentOptions("p", "m"),
    ).agent
    runtime.register(parent)
    return runtime, parent


def _read_session_events(
    runtime: SubagentRuntime, session_id: str
):
    handle = runtime.persistence.open(session_id, access="read")
    try:
        return handle.read()
    finally:
        handle.close()


def test_pre_step_reject_keeps_pending_and_resumes_without_wake_loop() -> None:
    state = {"reject": True, "calls": 0}

    def hook(claimed, turn, step, session):
        state["calls"] += 1
        if state["reject"]:
            return PreStepDecision("reject")
        return PreStepDecision("enter")

    adapter = ScriptedAdapter(
        [text_script("answer one"), text_script("answer two")]
    )
    session = make_session("reject")
    agent = make_loop(adapter, pre_step_hook=hook).create(
        session, AgentOptions("p", "m")
    ).agent
    try:
        agent.followup(user_text("please answer"))
        assert _wait_until(
            lambda: agent.status == "idle"
            and not agent.busy
            and state["calls"] == 1
        )
        time.sleep(0.05)
        assert state["calls"] == 1
        assert adapter.calls == []
        assert agent.inbox.has_pending
        assert _user_texts(session) == []
        assert [
            event.data["reason"]["kind"]
            for event in session.events
            if event.type == "turn/end"
        ] == ["blocked"]
        assert sum(
            1 for event in session.events if event.type == "turn/start"
        ) == 1

        agent.followup(user_text("second"))
        assert _wait_until(
            lambda: agent.status == "idle"
            and not agent.busy
            and state["calls"] == 2
        )
        time.sleep(0.05)
        assert adapter.calls == []
        assert agent.inbox.has_pending
        assert sum(
            1 for event in session.events if event.type == "turn/start"
        ) == 2

        state["reject"] = False
        assert agent.resume_pending() is True
        assert _wait_until(
            lambda: agent.status == "idle"
            and not agent.busy
            and not agent.inbox.has_pending
            and len(adapter.calls) == 2
        )
        assert _user_texts(session) == ["please answer", "second"]
        assert _assistant_texts(session) == ["answer one", "answer two"]
        assert sum(
            1 for event in session.events if event.type == "turn/start"
        ) == 4
    finally:
        if agent.busy or agent._activity is not None:
            agent.cancel(AgentCancelCause("user"))
            agent.when_idle()
    state = {"empty": True}

    def hook(claimed, turn, step, session):
        if state["empty"]:
            return PreStepDecision("enter", messages=())
        return PreStepDecision("enter")

    adapter = ScriptedAdapter([text_script("answered")])
    session = make_session("empty")
    agent = make_loop(adapter, pre_step_hook=hook).create(
        session, AgentOptions("p", "m")
    ).agent
    try:
        agent.followup(user_text("keep me"))
        assert _wait_until(
            lambda: agent.status == "idle" and not agent.busy
        )
        time.sleep(0.05)
        assert adapter.calls == []
        assert agent.inbox.has_pending
        assert _user_texts(session) == []
        assert [
            event.data["reason"]["kind"]
            for event in session.events
            if event.type == "turn/end"
        ] == ["blocked"]

        state["empty"] = False
        assert agent.resume_pending() is True
        assert _wait_until(
            lambda: agent.status == "idle"
            and not agent.busy
            and not agent.inbox.has_pending
            and len(adapter.calls) == 1
        )
        assert _user_texts(session) == ["keep me"]
        assert _assistant_texts(session) == ["answered"]
    finally:
        if agent.busy or agent._activity is not None:
            agent.cancel(AgentCancelCause("user"))
            agent.when_idle()
    state = {"cancel": True}
    holder: dict[str, object] = {}

    def hook(claimed, turn, step, session):
        if state["cancel"]:
            state["cancel"] = False
            holder["agent"].cancel(AgentCancelCause("user"))
            return PreStepDecision("reject")
        return PreStepDecision("enter")

    adapter = ScriptedAdapter([text_script("after cancel")])
    session = make_session("cancel")
    agent = make_loop(adapter, pre_step_hook=hook).create(
        session, AgentOptions("p", "m")
    ).agent
    holder["agent"] = agent
    try:
        agent.followup(user_text("survive cancel"))
        assert _wait_until(
            lambda: agent.status == "idle" and not agent.busy
        )
        assert adapter.calls == []
        assert agent.inbox.has_pending
        assert _user_texts(session) == []
        assert [
            event.data["reason"]["kind"]
            for event in session.events
            if event.type == "turn/end"
        ] == ["aborted"]

        assert agent.resume_pending() is True
        assert _wait_until(
            lambda: agent.status == "idle"
            and not agent.busy
            and not agent.inbox.has_pending
            and len(adapter.calls) == 1
        )
        assert _user_texts(session) == ["survive cancel"]
        assert _assistant_texts(session) == ["after cancel"]
    finally:
        if agent.busy or agent._activity is not None:
            agent.cancel(AgentCancelCause("user"))
            agent.when_idle()


def test_subagent_interrupt_processes_queued_input_without_spin(
    tmp_path: Path,
) -> None:
    started = threading.Event()

    def slow(options):
        yield TextDelta(index=0, text="partial")
        started.set()
        options.cancel.wait(5.0)

    adapter = ScriptedAdapter([slow, text_script("queued done")])
    runtime, parent = _subagent_runtime(tmp_path, adapter)
    try:
        activation = runtime.start_activation(
            SubagentActivationSpec(
                label="interrupt queue",
                prompt=({"type": "text", "text": "work"},),
                parent=parent,
                name="child",
                child_id="child-interrupt",
            )
        )
        assert started.wait(3.0)
        runtime.send_message(
            parent,
            "child",
            ({"type": "text", "text": "queued"},),
            delivery="queue",
        )
        started_at = time.monotonic()
        runtime.interrupt(
            "child-interrupt",
            {"kind": "ancestor", "agent": parent},
        )
        result = activation.wait(timeout=5)
        elapsed = time.monotonic() - started_at
        assert result.stop_reason == "completed"
        output = "".join(
            str(block.get("text") or "")
            for block in result.output
            if isinstance(block, dict) and block.get("type") == "text"
        )
        assert "queued done" in output
        assert elapsed < 3.0
        assert runtime.live_agent("child-interrupt") is None
        assert runtime.active_total() == 0
        persisted_texts = _user_texts(
            Session(
                SessionHeader(id="child-interrupt", created_at=0),
                _read_session_events(runtime, "child-interrupt"),
            )
        )
        assert any("queued" in text for text in persisted_texts)
    finally:
        parent.dispose()
        runtime.shutdown()


def test_subagent_send_message_recovers_after_interrupt(
    tmp_path: Path,
) -> None:
    first_started = threading.Event()
    second_started = threading.Event()
    gate = threading.Event()

    def slow(options):
        yield TextDelta(index=0, text="partial")
        first_started.set()
        options.cancel.wait(5.0)

    def second(options):
        yield BlockStart(index=0, block_type="text")
        yield TextDelta(index=0, text="recovered")
        second_started.set()
        gate.wait(3.0)
        yield UsageChunk(TokenUsage(input_tokens=1, output_tokens=1))
        yield FinishChunk(Stop())

    adapter = ScriptedAdapter([slow, second])
    runtime, parent = _subagent_runtime(tmp_path, adapter)
    try:
        activation = runtime.start_activation(
            SubagentActivationSpec(
                label="recover",
                prompt=({"type": "text", "text": "work"},),
                parent=parent,
                name="child",
                child_id="recover-child",
            )
        )
        assert first_started.wait(3.0)
        runtime.interrupt("recover-child", {"kind": "user"})
        result = activation.wait(timeout=5)
        assert result.stop_reason == "aborted"
        assert runtime.live_agent("recover-child") is None

        runtime.send_message(
            parent,
            "child",
            ({"type": "text", "text": "continue"},),
            delivery="steer",
        )
        assert second_started.wait(5)
        assert runtime.live_agent("recover-child") is not None
        gate.set()
        assert _wait_until(
            lambda: runtime.live_agent("recover-child") is None,
            timeout=5.0,
        )
        events = _read_session_events(runtime, "recover-child")
        texts = [
            "".join(
                str(block.get("text") or "")
                for block in (event.data.get("message") or {}).get(
                    "content", []
                )
                if isinstance(block, dict)
                and block.get("type") == "text"
            )
            for event in events
            if event.type == "assistant/message"
        ]
        assert any("recovered" in text for text in texts)
    finally:
        gate.set()
        parent.dispose()
        runtime.shutdown()


def test_subagent_parent_cancel_settles_child_without_notice(
    tmp_path: Path,
) -> None:
    parent_started = threading.Event()
    child_started = threading.Event()

    def parent_slow(options):
        yield TextDelta(index=0, text="parent")
        parent_started.set()
        options.cancel.wait(5.0)

    def child_slow(options):
        yield TextDelta(index=0, text="child")
        child_started.set()
        options.cancel.wait(5.0)

    adapter = RouterAdapter()
    adapter.add("parent", parent_slow)
    adapter.add("child-cancel", child_slow)
    runtime, parent = _subagent_runtime(tmp_path, adapter)
    try:
        parent.followup(user_text("parent work"))
        assert parent_started.wait(3.0)
        activation = runtime.start_activation(
            SubagentActivationSpec(
                label="cancel",
                prompt=({"type": "text", "text": "child work"},),
                parent=parent,
                name="child",
                child_id="child-cancel",
            )
        )
        assert child_started.wait(3.0)
        parent.cancel(AgentCancelCause("user"))
        parent.when_idle()
        result = activation.wait(timeout=5)
        assert result.stop_reason == "aborted"
        assert runtime.active_total() == 0
        assert runtime.live_agent("child-cancel") is None
        notices = [
            event
            for event in parent.session.events
            if event.type == "user/message"
            and isinstance(event.data.get("source"), dict)
            and event.data["source"].get("kind") == "subagent-settled"
        ]
        assert notices == []
        assert not parent.inbox.has_pending
    finally:
        parent.dispose()
        runtime.shutdown()


def test_subagent_shutdown_settles_running_child(tmp_path: Path) -> None:
    started = threading.Event()

    def slow(options):
        yield TextDelta(index=0, text="partial")
        started.set()
        options.cancel.wait(10.0)

    adapter = ScriptedAdapter([slow])
    runtime, parent = _subagent_runtime(tmp_path, adapter)
    try:
        activation = runtime.start_activation(
            SubagentActivationSpec(
                label="shutdown",
                prompt=({"type": "text", "text": "work"},),
                parent=parent,
                name="child",
                child_id="shutdown-child",
            )
        )
        assert started.wait(3.0)
        activation_ref = runtime._resident["shutdown-child"]
        started_at = time.monotonic()
        runtime.shutdown()
        assert time.monotonic() - started_at < 3.0
        result = activation.wait(timeout=1)
        assert result.stop_reason == "aborted"
        assert runtime.active_total() == 0
        assert not runtime._resident
        assert (
            activation_ref.watcher is not None
            and not activation_ref.watcher.is_alive()
        )
    finally:
        parent.dispose()


def _append_dialogue(
    session: Session,
    user_text: str,
    assistant_text: str,
    *,
    usage_total: int | None = None,
    header: dict | None = None,
) -> tuple[int, int]:
    session.append("turn/start", {"turn": 1})
    if header is not None:
        session.append(
            "request/header", {"header": header, "reason": "initial"}
        )
    user = {"role": "user", "content": [{"type": "text", "text": user_text}]}
    assistant = {
        "role": "assistant",
        "content": [{"type": "text", "text": assistant_text}],
    }
    user_event = session.append("user/message", user)
    payload = {
        "turn": 1,
        "step": 1,
        "message": assistant,
        "stream": [],
    }
    if usage_total is not None:
        payload["usage"] = {
            "inputTokens": usage_total - 1,
            "outputTokens": 1,
            "totalTokens": usage_total,
        }
    assistant_event = session.append("assistant/message", payload)
    session.append(
        "turn/end",
        {"turn": 1, "reason": {"kind": "completed"}},
    )
    return user_event.seq, assistant_event.seq


def _direct_run_factory(chunks):
    def factory(route):
        def make(_state):
            return AttemptRun(route.provider, route.model, iter(chunks))

        return make

    return factory


def _assert_token_meter_regressions() -> None:
    empty = Session(SessionHeader(id="meter-empty", created_at=0))
    tools = [{"name": "t", "description": "d", "parameters": {"type": "object"}}]
    assert TokenMeter().measure(empty).total == 0
    assert TokenMeter().measure(empty, tools=tools).total == estimate_tools(tools)

    session = Session(SessionHeader(id="meter", created_at=0))
    _append_dialogue(
        session,
        "hello",
        "world",
        usage_total=150,
        header={"provider": "p", "model": "m"},
    )
    assistant_message = {
        "role": "assistant",
        "content": [{"type": "text", "text": "world"}],
    }
    expected_surface = (
        estimate_message(
            {"role": "user", "content": [{"type": "text", "text": "hello"}]}
        )
        + estimate_message(assistant_message)
    )
    measurement = TokenMeter().measure(
        session, header={"provider": "p", "model": "m"}
    )
    assert measurement.surface_tokens == expected_surface
    assert measurement.total == 150
    assert measurement.baseline == 150
    assert measurement.surface_delta == 0
    switched = TokenMeter().measure(
        session, header={"provider": "q", "model": "m2"}
    )
    assert switched.total == expected_surface
    assert switched.baseline == expected_surface

    tool_session = Session(SessionHeader(id="meter-tools", created_at=0))
    _append_dialogue(tool_session, "hello", "world", usage_total=500)
    tool_message = {
        "role": "tool",
        "toolCallId": "c1",
        "content": [{"type": "text", "text": "result text"}],
    }
    tool_session.append(
        "tool/result",
        {"turn": 1, "step": 1, "message": tool_message},
    )
    tool_measure = TokenMeter().measure(tool_session, tools=tools)
    assert tool_measure.total == 500 + estimate_message(tool_message)
    assert tool_measure.surface_delta == estimate_message(tool_message)

    no_usage = Session(SessionHeader(id="meter-no-usage", created_at=0))
    _append_dialogue(no_usage, "hello", "world")
    expected_no_usage = (
        estimate_message(
            {"role": "user", "content": [{"type": "text", "text": "hello"}]}
        )
        + estimate_message(assistant_message)
    )
    no_usage_measure = TokenMeter().measure(no_usage)
    assert no_usage_measure.total == expected_no_usage
    assert no_usage_measure.baseline == expected_no_usage
    assert no_usage_measure.surface_delta == 0

    compacted = Session(SessionHeader(id="meter-compact", created_at=0))
    user_seq, assistant_seq = _append_dialogue(
        compacted, "long " + "a" * 200, "reply " + "b" * 200, usage_total=300
    )
    anchor_surface = TokenMeter().measure(compacted).surface_tokens
    summary = {
        "role": "user",
        "content": [{"type": "text", "text": "summary"}],
    }
    compacted.append(
        "compaction/summary",
        {
            "compactionId": "c1",
            "summary": [{"type": "text", "text": "summary"}],
            "shadowedRange": {"start": user_seq, "end": assistant_seq},
            "shadowedSeqs": [user_seq, assistant_seq],
            "shadowedTokenCount": anchor_surface,
            "provider": "p",
            "model": "m",
        },
    )
    compacted.append(
        "user/message",
        summary,
        surface_op=SurfaceOp("replace", user_seq, assistant_seq),
        source_event_seqs=(user_seq, assistant_seq),
    )
    compacted_measure = TokenMeter().measure(compacted)
    summary_tokens = estimate_message(summary)
    assert compacted_measure.surface_tokens == summary_tokens
    assert compacted_measure.total == max(
        0, 300 + summary_tokens - anchor_surface
    )
    session = Session(SessionHeader(id="meter-threshold", created_at=0))
    _append_dialogue(
        session,
        "hello",
        "assistant " + "x" * 200,
        usage_total=490,
    )
    spec = CompactSpec(
        context_window=1000,
        reserved_completion=0,
        headroom=0,
        threshold_ratio=0.5,
        retain_tokens=0,
    )
    calls: list[object] = []

    def ask(_input):
        calls.append(_input)
        raise AssertionError("compaction should not run below threshold")

    engine = BasicCompactionEngine(
        ask_model=ask,
        meter=TokenMeter(),
        spec=spec,
        provider="p",
        model="m",
    )
    assert TokenMeter().measure(session).total == 490
    assert spec.threshold == 500
    assert engine.compact_if_needed(session, trigger="pre-step") is None
    assert calls == []
    assert not any(
        event.type == "compaction/summary" for event in session.events
    )


def _assert_circuit_probe_regressions() -> None:
    now = [0.0]
    circuit = ProviderCircuitBreaker(
        CircuitConfig(failure_threshold=1, cooldown_s=10.0),
        clock=lambda: now[0],
    )
    circuit.record_failure("p")
    assert circuit.snapshot()["p"]["state"] == "open"
    now[0] = 11.0
    plan = RoutePlan((Route("p", "m"),))
    executor = FallbackExecutor()
    policy = RetryPolicy(max_retries=0)
    token = CancelToken()
    gen = executor.stream(
        plan,
        _direct_run_factory(
            [BlockStart(index=0, block_type="text"), TextDelta(index=0, text="abc")]
        ),
        policy,
        lambda _route, _policy: RetryState(),
        token,
        circuit=circuit,
        clock=lambda: 0,
    )
    frames = []
    for frame in gen:
        frames.append(frame)
        if isinstance(frame, AttemptChunk):
            break
    assert any(isinstance(frame, AttemptStart) for frame in frames)
    assert any(isinstance(frame, AttemptChunk) for frame in frames)
    gen.close()
    assert circuit.snapshot()["p"]["state"] == "half-open"
    assert circuit.allow("p") is True
    circuit.record_success("p")
    assert circuit.snapshot()["p"]["state"] == "closed"

    now[0] = 21.0
    circuit.record_failure("p")
    assert circuit.snapshot()["p"]["state"] == "open"
    now[0] = 32.0
    token2 = CancelToken()
    gen2 = executor.stream(
        plan,
        _direct_run_factory(
            [BlockStart(index=0, block_type="text"), TextDelta(index=0, text="abc")]
        ),
        policy,
        lambda _route, _policy: RetryState(),
        token2,
        circuit=circuit,
        clock=lambda: 0,
    )
    for frame in gen2:
        if isinstance(frame, AttemptChunk):
            break
    token2.cancel(CancelReason.USER)
    gen2.close()
    assert circuit.snapshot()["p"]["state"] == "half-open"
    assert circuit.allow("p") is True
    circuit.record_success("p")
    assert circuit.snapshot()["p"]["state"] == "closed"

    now[0] = 43.0
    circuit.record_failure("p")
    now[0] = 54.0
    frames = list(
        executor.stream(
            plan,
            _direct_run_factory(text_script("ok")),
            policy,
            lambda _route, _policy: RetryState(),
            CancelToken(),
            circuit=circuit,
            clock=lambda: 0,
        )
    )
    assert any(
        isinstance(frame, AttemptEnd)
        and isinstance(frame.outcome, SuccessOutcome)
        for frame in frames
    )
    assert circuit.snapshot()["p"]["state"] == "closed"


def test_token_meter_and_circuit_probe_regressions() -> None:
    _assert_token_meter_regressions()
    _assert_circuit_probe_regressions()


def test_summarizer_cancel_closes_fallback_stream(monkeypatch) -> None:
    import bookfriend.harness.compaction.summarizer as summarizer_module

    streams: list[object] = []

    class TrackedStream:
        def __init__(self, cancel: CancelToken) -> None:
            self.cancel = cancel
            self.step = 0
            self.closed = False

        def __iter__(self):
            return self

        def __next__(self):
            if self.step == 0:
                self.step = 1
                return object()
            if self.step == 1:
                self.step = 2
                self.cancel.cancel()
                return object()
            raise StopIteration

        def close(self) -> None:
            self.closed = True
            self.step = 3

    class FakeExecutor:
        def stream(
            self,
            plan,
            attempt_factory,
            default_policy,
            state_for_route,
            cancel,
            **kwargs,
        ):
            stream = TrackedStream(cancel)
            streams.append(stream)
            return stream

    monkeypatch.setattr(summarizer_module, "FallbackExecutor", FakeExecutor)
    summarizer = LlmSummarizer(llm=object(), provider="p", model="m")
    input_ = SummaryInput(
        messages=(
            {
                "role": "user",
                "content": [{"type": "text", "text": "hello"}],
            },
        )
    )
    with pytest.raises(CompactionError) as error:
        summarizer(input_)
    assert error.value.code == "cancelled"
    assert len(streams) == 1
    assert streams[0].closed is True


def test_tool_cancellation_self_exception_maps_to_aborted(tmp_path: Path) -> None:
    started = threading.Event()

    def execute(_args, context):
        started.set()
        context.cancel.wait(2.0)
        raise RuntimeError("tool failed after cancellation")

    tool = make_tool("selfabort", execute=execute, timeout_s=5.0)
    registry = ToolRegistry()
    registry.register(tool)
    pipeline = ToolPipeline(registry)
    cancel = CancelToken()
    prepared = pipeline.prepare(call("x", call_id="selfabort-1", name="selfabort"), cancel)
    assert not isinstance(prepared, ToolResult)
    results: list[ToolResult] = []
    worker = threading.Thread(
        target=lambda: results.append(pipeline.dispatch(prepared, cancel)),
        daemon=True,
    )
    worker.start()
    assert started.wait(2.0)
    cancel.cancel(CancelReason.USER)
    worker.join(5.0)
    assert not worker.is_alive()
    assert results and results[0].error is not None
    assert results[0].error.code == TOOL_ABORTED

    loop = make_loop(ScriptedAdapter([]))
    parent = loop.create(
        Session(SessionHeader(id="wait-parent", created_at=0)),
        AgentOptions("p", "m"),
    ).agent
    runtime = SubagentRuntime(
        loop=loop,
        persistence=JsonlSessionPersistence(tmp_path / "wait-sessions"),
    )
    runtime.register(parent)
    wait_registry = ToolRegistry()
    disposers = register_control_tools(wait_registry, runtime)
    try:
        wait_pipeline = ToolPipeline(wait_registry, agent=parent)
        wait_cancel = CancelToken()
        wait_prepared = wait_pipeline.prepare(
            ToolCallBlock("wait-call", "wait_agent", '{"timeout_ms":10000}'),
            wait_cancel,
        )
        assert not isinstance(wait_prepared, ToolResult)
        timer = threading.Timer(
            0.1, lambda: wait_cancel.cancel(CancelReason.USER)
        )
        timer.start()
        wait_result = wait_pipeline.dispatch(wait_prepared, wait_cancel)
        timer.join(2.0)
        assert wait_result.error is not None
        assert wait_result.error.code == TOOL_ABORTED
    finally:
        for dispose in disposers:
            dispose()
        parent.dispose()
        runtime.shutdown()
    session = Session(SessionHeader(id="prune", created_at=0))
    session.append("turn/start", {"turn": 1})
    original = {
        "role": "tool",
        "toolCallId": "call-prune",
        "content": [{"type": "text", "text": "Z" * 5000}],
    }
    session.append(
        "tool/result",
        {
            "turn": 1,
            "step": 1,
            "message": original,
            "meta": {"kind": "big"},
            "callView": {"title": "call"},
            "resultView": {"title": "result"},
            "truncated": True,
            "originalTokens": 1234,
            "omittedChars": 42,
            "spillPath": "/tmp/spill.txt",
        },
    )
    results = prune_session(session, PruneConfig(max_tokens=120))
    assert len(results) == 1
    pruned_event = next(
        event for event in reversed(session.events) if event.type == "tool/result"
    )
    data = pruned_event.data
    assert data["truncated"] is True
    assert data["originalTokens"] == 1234
    assert data["omittedChars"] == 42
    assert data["spillPath"] == "/tmp/spill.txt"
    assert data["meta"] == {"kind": "big"}
    assert data["callView"] == {"title": "call"}
    assert data["resultView"] == {"title": "result"}
    content = data["message"]["content"]
    assert content and content[0]["type"] == "text"
    assert len(content[0]["text"]) < len(original["content"][0]["text"])
    assert "truncated" in content[0]["text"]
    ring = OutputRing()
    assert ring.append("abcdef", channel="stdout", cap=100)
    chunks, lossy = ring.read_from(3)
    assert not lossy
    assert len(chunks) == 1
    assert (chunks[0].at, chunks[0].text, chunks[0].channel) == (
        3,
        "def",
        "stdout",
    )
    chunks, lossy = ring.read_from(6)
    assert chunks == () and not lossy

    multi = OutputRing()
    multi.append("abc", cap=100)
    multi.append("def", channel="log", cap=100)
    chunks, lossy = multi.read_from(2)
    assert not lossy
    assert [
        (chunk.at, chunk.text, chunk.channel) for chunk in chunks
    ] == [(2, "c", None), (3, "def", "log")]

    trimmed = OutputRing()
    trimmed.append("abcdef", cap=3)
    chunks, lossy = trimmed.read_from(0)
    assert lossy
    assert len(chunks) == 1
    assert chunks[0].at == 3 and chunks[0].text == "def"
    assert chunks[0].gap_before is True
    chunks, lossy = trimmed.read_from(3)
    assert not lossy
    assert chunks[0].at == 3 and chunks[0].text == "def"
    chunks, lossy = trimmed.read_from(4)
    assert not lossy
    assert chunks[0].at == 4 and chunks[0].text == "ef"

    dropped = OutputRing()
    dropped.append("abc", cap=5)
    dropped.append("def", cap=5)
    dropped.append("ghi", cap=5)
    chunks, lossy = dropped.read_from(2)
    assert lossy
    assert [(chunk.at, chunk.text) for chunk in chunks] == [(6, "ghi")]
    chunks, lossy = dropped.read_from(6)
    assert not lossy
    assert [(chunk.at, chunk.text) for chunk in chunks] == [(6, "ghi")]

    unicode_ring = OutputRing()
    unicode_ring.append("你好", cap=100)
    chunks, lossy = unicode_ring.read_from(3)
    assert not lossy
    assert (chunks[0].at, chunks[0].text) == (3, "好")
    chunks, lossy = unicode_ring.read_from(1)
    assert lossy
    assert (chunks[0].at, chunks[0].text) == (3, "好")


def test_interrupted_draft_clears_on_new_turn_direct_and_snapshot(
    tmp_path: Path,
) -> None:
    session = Session(SessionHeader(id="draft", created_at=0))
    session.append("turn/start", {"turn": 1})
    session.append("step/start", {"turn": 1, "step": 1})
    session.append(
        "assistant/stream",
        {"turn": 1, "step": 1, "kind": "text", "delta": "half"},
    )
    session.append(
        "turn/end", {"turn": 1, "reason": {"kind": "interrupted"}}
    )
    draft = interrupted_draft_from_events(session.events)
    assert draft is not None
    assert draft["text"] == "half" and draft["turn"] == 1
    session.append("turn/start", {"turn": 2})
    assert interrupted_draft_from_events(session.events) is None

    from bookfriend.local.runtime import LocalRuntime
    from support.local import local_settings

    runtime = LocalRuntime(local_settings(tmp_path))
    try:
        session_id = runtime.create_session()["id"]
        runtime.get_session(session_id)
        raw = runtime._states[session_id].handle.session
        raw.append("turn/start", {"turn": 1})
        raw.append("step/start", {"turn": 1, "step": 1})
        raw.append(
            "assistant/stream",
            {"turn": 1, "step": 1, "kind": "text", "delta": "half"},
        )
        raw.append(
            "turn/end", {"turn": 1, "reason": {"kind": "interrupted"}}
        )
        view = runtime.get_session(session_id)
        assert view["interruptedDraft"] is not None
        assert view["interruptedDraft"]["text"] == "half"
        raw.append("turn/start", {"turn": 2})
        view = runtime.get_session(session_id)
        assert view["interruptedDraft"] is None
    finally:
        runtime.close()


def test_pre_step_transform_discards_original_claim_on_abort_and_error() -> None:
    state = {"mode": "cancel"}
    holder: dict[str, object] = {}

    def hook(claimed, turn, step, session):
        mode = state["mode"]
        state["mode"] = "done"
        if mode == "cancel":
            holder["agent"].cancel(AgentCancelCause("user"))
        if mode in {"cancel", "tool"}:
            return PreStepDecision(
                "enter",
                messages=(
                    {
                        "id": f"transformed-{turn}",
                        "role": "user",
                        "content": [{"type": "text", "text": "TRANSFORMED"}],
                    },
                ),
            )
        return PreStepDecision("enter")

    registry = ToolRegistry()
    registry.register(make_tool("echo"))
    adapter = ScriptedAdapter(
        [
            tool_script("c1", "echo", '{"text":"x"}'),
            error_script("AUTH", "boom"),
        ]
    )
    session = make_session("transform")
    agent = make_loop(adapter, registry=registry, pre_step_hook=hook).create(
        session, AgentOptions("p", "m")
    ).agent
    holder["agent"] = agent
    try:
        agent.followup(user_text("ORIGINAL"))
        assert _wait_until(lambda: agent.status == "idle" and not agent.busy)
        time.sleep(0.05)
        assert _user_texts(session) == ["TRANSFORMED"]
        assert not agent.inbox.has_pending and agent.resume_pending() is False
        assert adapter.calls == []
        assert [e.data["reason"]["kind"] for e in session.events if e.type == "turn/end"] == ["aborted"]
        prefix = list(session.events)
        cut = next(i for i, e in enumerate(prefix) if e.type == "turn/end")
        rebuilt = Session(session.header, prefix[:cut])
        rebuilt.append("turn/end", {"turn": 1, "reason": {"kind": "interrupted"}})
        reopened = AgentInbox(rebuilt)
        reopened.restore_interrupted()
        assert not reopened.has_pending and reopened.next_turn == ()
        assert _user_texts(rebuilt) == ["TRANSFORMED"]

        state["mode"] = "tool"
        agent.followup(user_text("ORIGINAL"))
        assert _wait_until(
            lambda: agent.status == "idle"
            and not agent.busy
            and len(adapter.calls) == 2
        )
        time.sleep(0.05)
        assert _user_texts(session) == ["TRANSFORMED", "TRANSFORMED"]
        assert not agent.inbox.has_pending and agent.resume_pending() is False
        assert [e.data["reason"]["kind"] for e in session.events if e.type == "turn/end"] == ["aborted", "error"]
    finally:
        if agent.busy or agent._activity is not None:
            agent.cancel(AgentCancelCause("user"))
            agent.when_idle()


def test_parent_cancel_during_watcher_resume_settles_aborted(
    tmp_path: Path, monkeypatch
) -> None:
    from bookfriend.harness.agent import Agent

    parent_started, child_started = threading.Event(), threading.Event()
    resuming, release = threading.Event(), threading.Event()

    def parent_slow(options):
        yield TextDelta(index=0, text="parent")
        parent_started.set()
        options.cancel.wait(5.0)

    def child_slow(options):
        yield TextDelta(index=0, text="child")
        child_started.set()
        options.cancel.wait(5.0)

    adapter = RouterAdapter()
    adapter.add("parent", parent_slow)
    adapter.add("cancel-race-child", child_slow)
    runtime, parent = _subagent_runtime(tmp_path, adapter)
    original_wake = Agent._wake_driver

    def gated_wake(agent, wake_after_abort=False):
        if (
            agent.id == "cancel-race-child"
            and threading.current_thread().name.startswith("subagent-watch")
        ):
            resuming.set()
            assert release.wait(5.0)
        return original_wake(agent, wake_after_abort)

    monkeypatch.setattr(Agent, "_wake_driver", gated_wake)
    try:
        parent.followup(user_text("parent work"))
        assert parent_started.wait(3.0)
        activation = runtime.start_activation(
            SubagentActivationSpec(
                label="cancel race",
                prompt=({"type": "text", "text": "child work"},),
                parent=parent,
                name="child",
                child_id="cancel-race-child",
            )
        )
        assert child_started.wait(3.0)
        runtime.send_message(
            parent,
            "child",
            ({"type": "text", "text": "queued"},),
            delivery="queue",
        )
        runtime.interrupt(
            "cancel-race-child", {"kind": "ancestor", "agent": parent}
        )
        assert resuming.wait(3.0)
        parent.cancel(AgentCancelCause("user"))
        parent.when_idle()
        release.set()
        result = activation.wait(timeout=5)
        assert result.stop_reason == "aborted"
        assert runtime.live_agent("cancel-race-child") is None
        events = _read_session_events(runtime, "cancel-race-child")
        assert [e.data["reason"]["kind"] for e in events if e.type == "turn/end"] == ["aborted", "completed"]
        texts = _user_texts(
            Session(
                SessionHeader(id="cancel-race-child", created_at=0), events
            )
        )
        assert all("queued" not in text for text in texts)
    finally:
        release.set()
        if parent.busy or parent._activity is not None:
            parent.cancel(AgentCancelCause("user"))
            parent.when_idle()
        parent.dispose()
        runtime.shutdown()


def test_subagent_closing_window_send_and_parent_cancel(tmp_path: Path) -> None:
    adapter = ScriptedAdapter([text_script("done"), text_script("again")])
    runtime, parent = _subagent_runtime(tmp_path / "send", adapter)
    original = runtime._settle
    entered, release = threading.Event(), threading.Event()

    def gated(act, failure=None):
        entered.set()
        release.wait(5.0)
        return original(act, failure)

    runtime._settle = gated
    timer = threading.Timer(0.15, release.set)
    try:
        activation = runtime.start_activation(SubagentActivationSpec(label="closing", prompt=({"type": "text", "text": "work"},), parent=parent, name="child", child_id="closing-send"))
        assert entered.wait(3.0)
        timer.start()
        assert runtime.send_message(parent, "child", ({"type": "text", "text": "more"},))
        assert activation.wait(timeout=5).stop_reason == "completed"
        assert _wait_until(lambda: runtime.live_agent("closing-send") is None)
    finally:
        release.set()
        timer.cancel()
        parent.dispose()
        runtime.shutdown()

    runtime, parent = _subagent_runtime(tmp_path / "cancel", ScriptedAdapter([text_script("done")]))
    original = runtime._settle
    entered, release = threading.Event(), threading.Event()

    def gated_cancel(act, failure=None):
        entered.set()
        release.wait(5.0)
        return original(act, failure)

    runtime._settle = gated_cancel
    try:
        activation = runtime.start_activation(SubagentActivationSpec(label="closing", prompt=({"type": "text", "text": "work"},), parent=parent, name="child", child_id="closing-cancel"))
        assert entered.wait(3.0)
        runtime._cancel_for_parent(runtime._resident["closing-cancel"])
        release.set()
        assert activation.wait(timeout=5).stop_reason == "aborted"
    finally:
        release.set()
        parent.dispose()
        runtime.shutdown()


def test_context_tokens_follow_visible_tool_schemas(tmp_path: Path) -> None:
    from bookfriend.local.runtime import LocalRuntime
    from support.local import local_settings, wait_view

    registry = ToolRegistry()
    registry.register(make_tool("lookup"))
    adapter = ScriptedAdapter([text_script("tool answer")])
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    runtime = LocalRuntime(
        local_settings(tmp_path),
        llm=llm,
        route_plan=RoutePlan(routes=(Route("p", "m"),)),
        tools=registry,
    )
    try:
        session_id = runtime.create_session()["id"]
        state = runtime._states[session_id]
        agent = state.agent
        session = state.handle.session
        expected = TokenMeter().measure(
            session,
            tools=ToolStep.capture(
                agent.registry, agent.options.tool_filter
            ).tool_schemas(),
        ).total
        assert (
            runtime.get_session(session_id)["contextTokens"]
            == expected
            > TokenMeter().measure(session).total
        )
        pending = user_text("queued pending")
        agent.inject(pending)
        assert runtime.get_session(session_id)["contextTokens"] == expected + estimate_messages([pending])
        agent.inbox.clear()
        runtime.submit(session_id, "hi")
        view = wait_view(
            runtime,
            session_id,
            lambda item: item["status"] == "idle"
            and any(m.get("role") == "assistant" for m in item["messages"]),
        )
        expected = TokenMeter().measure(
            session,
            tools=ToolStep.capture(
                agent.registry, agent.options.tool_filter
            ).tool_schemas(),
        ).total
        assert view["contextTokens"] == expected > TokenMeter().measure(session).total
        registry.register(make_tool("second"))
        expected = TokenMeter().measure(
            session,
            tools=ToolStep.capture(
                agent.registry, agent.options.tool_filter
            ).tool_schemas(),
        ).total
        widened = runtime.get_session(session_id)
        assert widened["contextTokens"] == expected
        assert runtime.get_session(session_id)["contextTokens"] == expected
    finally:
        runtime.close()
