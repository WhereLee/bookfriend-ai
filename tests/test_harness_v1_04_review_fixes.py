from __future__ import annotations

import threading

import pytest

from bookfriend.harness.agent import (
    AgentCancelCause,
    AgentInbox,
    AgentOptions,
    new_user_message,
)
from bookfriend.harness.llm import (
    BlockStart,
    FinishChunk,
    ReplayEnvelope,
    Stop,
    TextDelta,
    ToolCallBlock,
    ToolCallDelta,
    ToolCalls,
)
from bookfriend.harness.session import Session, SessionHeader
from bookfriend.harness.tools import ToolRegistry

from v1_03_helpers import make_tool
from v1_04_helpers import (
    ScriptedAdapter,
    make_loop,
    make_session,
    text_script,
    tool_script,
    user_text,
)


class _FlakySink:
    def __init__(self, fail_at: int | None = None) -> None:
        self.fail_at = fail_at
        self.flushes = 0
        self.events: list[object] = []

    def append(self, events) -> None:
        self.events.extend(events)

    def flush(self) -> None:
        self.flushes += 1
        if self.fail_at is not None and self.flushes == self.fail_at:
            raise RuntimeError("disk full")

    def close(self) -> None:
        pass


def _multi_tool_script(calls: list[tuple[str, str, str]]) -> list[object]:
    script: list[object] = []
    for index, (call_id, name, arguments) in enumerate(calls):
        script.append(BlockStart(index=index, block_type="tool-call"))
        script.append(
            ToolCallDelta(
                index=index,
                id=call_id,
                name=name,
                arguments_delta=arguments,
            )
        )
    script.append(FinishChunk(ToolCalls()))
    return script


def test_cancel_with_prefetched_barrier_keeps_one_call_per_id() -> None:
    started = threading.Event()
    registry = ToolRegistry()

    def fast(_args, ctx):
        started.set()
        ctx.cancel.wait(2.0)
        return {"text": "late"}

    registry.register(make_tool("fast", fast, concurrency_safe=lambda _args: True))
    registry.register(make_tool("barrier", lambda _args, _ctx: {"text": "never"}))
    adapter = ScriptedAdapter(
        [
            _multi_tool_script(
                [
                    ("c1", "fast", '{"text":"x"}'),
                    ("c2", "barrier", '{"text":"y"}'),
                ]
            )
        ]
    )
    session = make_session("barrier-cancel")
    agent = make_loop(adapter, registry=registry).create(
        session, AgentOptions("p", "m")
    ).agent

    agent.followup(user_text("hi"))
    assert started.wait(2.0)
    agent.cancel(AgentCancelCause("user"))
    agent.when_idle()

    calls = [event for event in session.events if event.type == "tool/call"]
    assert [event.data["callId"] for event in calls] == ["c1", "c2"]
    call_seqs = {event.data["callId"]: event.seq for event in calls}
    results = [event for event in session.events if event.type == "tool/result"]
    assert [event.data["message"]["toolCallId"] for event in results] == [
        "c1",
        "c2",
    ]
    for event in results:
        call_id = event.data["message"]["toolCallId"]
        assert event.source_event_seqs == (call_seqs[call_id],)
    codes = {
        event.data["message"]["toolCallId"]: event.data["error"]["code"]
        for event in results
    }
    assert codes == {
        "c1": "TOOL_ABORTED",
        "c2": "TOOL_ABORTED_BEFORE_DISPATCH",
    }
    assert session.events[-1].data["reason"]["kind"] == "aborted"


def test_session_appends_are_serialized_across_threads() -> None:
    session = make_session("threaded-session")
    barrier = threading.Barrier(5)

    def worker(worker_id: int) -> None:
        barrier.wait(2.0)
        for index in range(200):
            session.append(
                "user/message",
                {
                    "id": f"m{worker_id}-{index}",
                    "role": "user",
                    "content": [{"type": "text", "text": "x"}],
                },
            )

    threads = [
        threading.Thread(target=worker, args=(worker_id,))
        for worker_id in range(4)
    ]
    for thread in threads:
        thread.start()
    barrier.wait(2.0)
    for thread in threads:
        thread.join(5.0)
    assert not any(thread.is_alive() for thread in threads)
    assert session.seq == 800
    assert [event.seq for event in session.events] == list(range(800))
    assert len({event.data["id"] for event in session.events}) == 800


def test_concurrent_steer_messages_survive_the_running_turn() -> None:
    entered = threading.Event()
    release = threading.Event()

    def slow(_options):
        yield TextDelta(index=0, text="partial")
        entered.set()
        release.wait(2.0)
        yield FinishChunk(Stop())

    adapter = ScriptedAdapter([slow, text_script("done")])
    session = make_session("steer-stress")
    agent = make_loop(adapter).create(session, AgentOptions("p", "m")).agent
    first = new_user_message("hi")
    agent.followup(first)
    assert entered.wait(2.0)
    sent = [
        [new_user_message(f"s{worker}-{index}") for index in range(10)]
        for worker in range(4)
    ]

    def sender(messages: list[dict]) -> None:
        for message in messages:
            agent.steer(message)

    threads = [threading.Thread(target=sender, args=(chunk,)) for chunk in sent]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5.0)
    release.set()
    agent.when_idle()

    ids = [
        event.data["id"]
        for event in session.events
        if event.type == "user/message"
    ]
    expected = [message["id"] for chunk in sent for message in chunk]
    assert len(ids) == 1 + len(expected)
    assert all(ids.count(message_id) == 1 for message_id in expected)
    assert first["id"] in ids
    assert [event.seq for event in session.events] == list(range(session.seq))
    assert session.events[-1].data["reason"] == {"kind": "completed"}


def test_replay_state_is_persisted_and_rehydrated() -> None:
    envelope = ReplayEnvelope(
        response={"id": "r1"},
        blocks=({"type": "thinking", "text": "plan"},),
    )
    registry = ToolRegistry()
    registry.register(
        make_tool("echo", lambda args, _ctx: {"text": args["text"]})
    )
    adapter = ScriptedAdapter(
        [
            [
                BlockStart(index=0, block_type="tool-call"),
                ToolCallDelta(
                    index=0,
                    id="c1",
                    name="echo",
                    arguments_delta='{"text":"x"}',
                ),
                FinishChunk(ToolCalls(), envelope),
            ],
            text_script("done"),
        ]
    )
    session = make_session("replay")
    agent = make_loop(adapter, registry=registry).create(
        session, AgentOptions("p", "m")
    ).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    assistant = [
        event for event in session.events if event.type == "assistant/message"
    ][0]
    assert assistant.data["message"]["source"]["replayState"] == envelope.to_record()
    rehydrated = [
        message for message in adapter.calls[1].messages if message.role == "assistant"
    ][0]
    assert rehydrated.source.replay_state == envelope.to_record()
    assert session.events[-1].data["reason"] == {"kind": "completed"}


def test_pre_step_checkpoint_failure_blocks_the_model_call() -> None:
    sink = _FlakySink(fail_at=1)
    session = Session(SessionHeader(id="checkpoint-pre", created_at=0), sink=sink)
    adapter = ScriptedAdapter([text_script("never")])
    agent = make_loop(adapter).create(session, AgentOptions("p", "m")).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    assert adapter.calls == []
    assert [event.type for event in session.events] == [
        "agent/inbox/spliced",
        "turn/start",
        "turn/end",
    ]
    assert session.events[-1].data["reason"]["kind"] == "error"


def test_request_checkpoint_failure_blocks_adapter_dispatch() -> None:
    sink = _FlakySink(fail_at=2)
    session = Session(SessionHeader(id="checkpoint-request", created_at=0), sink=sink)
    adapter = ScriptedAdapter([text_script("never")])
    agent = make_loop(adapter).create(session, AgentOptions("p", "m")).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    assert adapter.calls == []
    types = [event.type for event in session.events]
    assert "request/header" in types
    assert "assistant/message" not in types
    assert session.events[-1].data["reason"]["kind"] == "error"


def test_tool_checkpoint_failure_skips_the_body() -> None:
    executed: list[str] = []
    registry = ToolRegistry()
    registry.register(
        make_tool(
            "echo",
            lambda args, _ctx: executed.append("ran") or {"text": args["text"]},
        )
    )
    sink = _FlakySink(fail_at=3)
    session = Session(SessionHeader(id="checkpoint-tool", created_at=0), sink=sink)
    adapter = ScriptedAdapter(
        [tool_script("c1", "echo", '{"text":"x"}'), text_script("done")]
    )
    agent = make_loop(adapter, registry=registry).create(
        session, AgentOptions("p", "m")
    ).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    assert executed == []
    results = [event for event in session.events if event.type == "tool/result"]
    assert len(results) == 1
    assert results[0].data["error"]["code"] == "TOOL_ERROR"
    assert session.events[-1].data["reason"] == {"kind": "completed"}


def test_inbox_rejects_duplicate_ids_across_queues() -> None:
    session = make_session("duplicate-ids")
    inbox = AgentInbox(session)
    inbox.append("next-turn", new_user_message("first", message_id="dup"))
    with pytest.raises(ValueError, match="already pending"):
        inbox.append("next-step", new_user_message("second", message_id="dup"))
    session.append(
        "agent/inbox/spliced",
        {
            "target": "next-step",
            "start": 0,
            "inserted": [
                {
                    "id": "dup",
                    "role": "user",
                    "content": [{"type": "text", "text": "x"}],
                }
            ],
        },
    )
    with pytest.raises(ValueError, match="already pending"):
        AgentInbox(session).next_step


def test_first_request_after_resume_logs_resume_anchor() -> None:
    session = make_session("resume-header")
    session.append(
        "request/header",
        {"header": {"provider": "p", "model": "m"}, "reason": "initial"},
    )
    adapter = ScriptedAdapter([text_script("ok")])
    agent = make_loop(adapter).create(session, AgentOptions("p", "m")).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    reasons = [
        event.data["reason"]
        for event in session.events
        if event.type == "request/header"
    ]
    assert reasons == ["initial", "resume"]


def test_turn_stopping_hook_can_steer_another_step() -> None:
    holder: dict[str, object] = {}

    def hook(_session, _turn) -> None:
        agent = holder.get("agent")
        if agent is not None and "steered" not in holder:
            holder["steered"] = True
            agent.steer(new_user_message("again"))

    adapter = ScriptedAdapter([text_script("one"), text_script("two")])
    session = make_session("turn-stopping")
    agent = make_loop(adapter, turn_stopping_hook=hook).create(
        session, AgentOptions("p", "m")
    ).agent
    holder["agent"] = agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    texts = [
        event.data["content"][0]["text"]
        for event in session.events
        if event.type == "user/message"
    ]
    assert texts == ["hi", "again"]
    types = [event.type for event in session.events]
    assert types.count("step/start") == 2
    assert session.events[-1].data["reason"] == {"kind": "completed"}


def test_user_cancel_is_not_reported_as_driver_error() -> None:
    errors: list[BaseException] = []
    started = threading.Event()

    def slow(options):
        yield TextDelta(index=0, text="partial")
        started.set()
        options.cancel.wait(2.0)

    adapter = ScriptedAdapter([slow])
    session = make_session("cancel-no-error")
    agent = make_loop(adapter, error_listener=errors.append).create(
        session, AgentOptions("p", "m")
    ).agent

    agent.followup(user_text("hi"))
    assert started.wait(2.0)
    agent.cancel(AgentCancelCause("user"))
    agent.when_idle()

    assert errors == []
    assert session.events[-1].data["reason"]["kind"] == "aborted"


def test_batch_start_failure_is_fatal_not_unpaired_result() -> None:
    from bookfriend.harness.tools import ToolPipeline, execute_tool_batch

    registry = ToolRegistry()
    registry.register(make_tool("echo"))
    pipeline = ToolPipeline(registry)
    settled: list[object] = []

    def bad_start(_call) -> None:
        raise RuntimeError("log down")

    with pytest.raises(RuntimeError, match="log down"):
        execute_tool_batch(
            [ToolCallBlock("c1", "echo", '{"text":"x"}')],
            pipeline,
            on_start=bad_start,
            on_settle=settled.append,
        )
    assert settled == []


def test_barrier_candidate_starts_after_parallel_results() -> None:
    registry = ToolRegistry()
    registry.register(make_tool("fast", concurrency_safe=lambda _args: True))
    registry.register(make_tool("barrier"))
    adapter = ScriptedAdapter(
        [
            _multi_tool_script(
                [
                    ("c1", "fast", '{"text":"a"}'),
                    ("c2", "fast", '{"text":"b"}'),
                    ("c3", "barrier", '{"text":"c"}'),
                ]
            ),
            text_script("done"),
        ]
    )
    session = make_session("barrier-order")
    agent = make_loop(adapter, registry=registry).create(
        session, AgentOptions("p", "m")
    ).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    order = [
        (event.type, event.data.get("callId") or event.data["message"]["toolCallId"])
        for event in session.events
        if event.type in {"tool/call", "tool/result"}
    ]
    assert order == [
        ("tool/call", "c1"),
        ("tool/call", "c2"),
        ("tool/result", "c1"),
        ("tool/result", "c2"),
        ("tool/call", "c3"),
        ("tool/result", "c3"),
    ]
    assert session.events[-1].data["reason"] == {"kind": "completed"}


def test_recovery_append_survives_an_intervening_write() -> None:
    import bookfriend.harness.agent.loop as loop_module
    from bookfriend.harness.session.repair import ToolCallRecovery as RealRecovery

    class ToolResultFailSink(_FlakySink):
        def __init__(self) -> None:
            super().__init__()
            self.failed = False

        def append(self, events) -> None:
            for event in events:
                if event.type == "tool/result" and not self.failed:
                    self.failed = True
                    raise RuntimeError("tool result log down")
            super().append(events)

    sink = ToolResultFailSink()
    session = Session(SessionHeader(id="recovery-race", created_at=0), sink=sink)
    registry = ToolRegistry()
    registry.register(make_tool("echo"))
    adapter = ScriptedAdapter([tool_script("c1", "echo", '{"text":"x"}')])
    errors: list[BaseException] = []
    agent = make_loop(adapter, registry=registry, error_listener=errors.append).create(
        session, AgentOptions("p", "m")
    ).agent
    raced = {"done": False}

    class RacingRecovery(RealRecovery):
        def results(self):
            results = super().results()
            if results and not raced["done"]:
                raced["done"] = True
                session.append(
                    "user/message",
                    {
                        "id": "noise",
                        "role": "user",
                        "content": [{"type": "text", "text": "noise"}],
                    },
                )
            return results

    original = loop_module.ToolCallRecovery
    loop_module.ToolCallRecovery = RacingRecovery
    try:
        agent.followup(user_text("hi"))
        agent.when_idle()
    finally:
        loop_module.ToolCallRecovery = original

    assert raced["done"] is True
    calls = [event for event in session.events if event.type == "tool/call"]
    assert [event.data["callId"] for event in calls] == ["c1"]
    results = [event for event in session.events if event.type == "tool/result"]
    assert len(results) == 1
    assert results[0].data["message"]["toolCallId"] == "c1"
    assert results[0].data["error"]["code"] == "TOOL_OUTCOME_UNKNOWN"
    assert results[0].source_event_seqs == (calls[0].seq,)
    assert any(
        event.type == "user/message" and event.data["id"] == "noise"
        for event in session.events
    )
    assert [event.seq for event in session.events] == list(range(session.seq))
    reason = session.events[-1].data["reason"]
    assert reason["kind"] == "error"
    assert reason["error"]["message"] == "tool result log down"
    assert len(errors) == 1


def test_double_recovery_failure_keeps_step_error_primary() -> None:
    from bookfriend.harness.agent import AgentStepRecoveryError

    class DoubleFaultSink(_FlakySink):
        def __init__(self) -> None:
            super().__init__()
            self.failures = 0

        def append(self, events) -> None:
            for event in events:
                if event.type == "tool/result" and self.failures < 2:
                    self.failures += 1
                    message = (
                        "step result down"
                        if self.failures == 1
                        else "recovery append down"
                    )
                    raise RuntimeError(message)
            super().append(events)

    sink = DoubleFaultSink()
    session = Session(SessionHeader(id="double-fault", created_at=0), sink=sink)
    registry = ToolRegistry()
    registry.register(make_tool("echo"))
    adapter = ScriptedAdapter([tool_script("c1", "echo", '{"text":"x"}')])
    errors: list[BaseException] = []
    agent = make_loop(adapter, registry=registry, error_listener=errors.append).create(
        session, AgentOptions("p", "m")
    ).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    assert len(errors) == 1
    error = errors[0]
    assert isinstance(error, AgentStepRecoveryError)
    assert "step result down" in str(error)
    assert "recovery append down" in str(error)
    assert str(error.__cause__) == "step result down"
    calls = [event for event in session.events if event.type == "tool/call"]
    assert [event.data["callId"] for event in calls] == ["c1"]
    assert not any(event.type == "tool/result" for event in session.events)
    reason = session.events[-1].data["reason"]
    assert reason["kind"] == "error"
    assert "step result down" in reason["error"]["message"]
    assert "recovery append down" in reason["error"]["message"]
