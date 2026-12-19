from __future__ import annotations

import threading
import time

from bookfriend.harness.agent import AgentCancelCause, AgentOptions
from bookfriend.harness.llm import Error, FinishChunk, LlmFailure, Stop, TextDelta, TokenUsage, UsageChunk
from bookfriend.harness.tools import ToolRegistry

from support.scripted import ScriptedAdapter, make_loop, make_session, text_script, tool_script, user_text
from support.tools import make_tool


def _types(session) -> list[str]:
    return [event.type for event in session.events]


def _assistant_texts(session) -> list[str]:
    return [
        block.get("text", "")
        for event in session.events
        if event.type == "assistant/message"
        for block in event.data.get("message", {}).get("content", [])
        if block.get("type") == "text"
    ]


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_turn_step_tool_pairing_and_completion() -> None:
    registry = ToolRegistry()
    registry.register(make_tool("echo", lambda args, _ctx: {"text": args["text"]}))
    adapter = ScriptedAdapter([tool_script("c1", "echo", '{"text":"x"}'), text_script("done")])
    session = make_session()
    agent = make_loop(adapter, registry=registry).create(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("hi"))
    agent.when_idle()
    types = _types(session)
    assert types.index("turn/start") < types.index("step/start") < types.index("turn/end")
    assert types[-1] == "turn/end" and session.events[-1].data["reason"] == {"kind": "completed"}
    calls = [event for event in session.events if event.type == "tool/call"]
    results = [event for event in session.events if event.type == "tool/result"]
    assert len(calls) == 1 and len(results) == 1
    assert results[0].source_event_seqs == (calls[0].seq,)
    assert results[0].data["message"]["toolCallId"] == "c1" and agent.status == "idle"


def test_steer_is_consumed_at_next_step_boundary() -> None:
    holder: dict[str, object] = {}
    registry = ToolRegistry()

    def execute(_args, _ctx):
        holder["agent"].steer(user_text("steer"))
        return {"text": "ok"}

    registry.register(make_tool("echo", execute))
    adapter = ScriptedAdapter([tool_script("c1", "echo", '{"text":"x"}'), text_script("after")])
    session = make_session()
    agent = make_loop(adapter, registry=registry).create(session, AgentOptions("p", "m")).agent
    holder["agent"] = agent
    agent.followup(user_text("hi"))
    agent.when_idle()
    user_texts = [event.data["content"][0]["text"] for event in session.events if event.type == "user/message"]
    assert user_texts == ["hi", "steer"] and _types(session).count("step/start") == 2
    assert session.events[-1].data["reason"] == {"kind": "completed"}


def test_followup_while_running_runs_as_the_next_turn() -> None:
    started, gate = threading.Event(), threading.Event()

    def slow(_options):
        yield TextDelta(index=0, text="first")
        started.set()
        gate.wait(2.0)
        yield UsageChunk(TokenUsage(input_tokens=1, output_tokens=1))
        yield FinishChunk(Stop())

    adapter = ScriptedAdapter([slow, text_script("second answer")])
    session = make_session()
    agent = make_loop(adapter).create(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("first"))
    assert started.wait(2.0)
    agent.followup(user_text("second"))
    gate.set()
    agent.when_idle()
    user_texts = [event.data["content"][0]["text"] for event in session.events if event.type == "user/message"]
    assert user_texts == ["first", "second"] and _types(session).count("turn/start") == 2
    assert session.events[-1].data["reason"] == {"kind": "completed"}


def test_cancel_mid_stream_settles_interrupted_prefix_and_aborted_turn() -> None:
    started = threading.Event()

    def slow(options):
        yield TextDelta(index=0, text="partial")
        started.set()
        options.cancel.wait(2.0)

    adapter = ScriptedAdapter([slow])
    session = make_session()
    agent = make_loop(adapter).create(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("hi"))
    assert started.wait(2.0)
    agent.cancel(AgentCancelCause("user"))
    agent.when_idle()
    assistant = [event for event in session.events if event.type == "assistant/message"]
    assert len(assistant) == 1 and assistant[0].data["interrupted"] is True
    assert assistant[0].data["message"]["content"][0]["text"] == "partial"
    assert session.events[-1].data["reason"] == {"kind": "aborted", "reason": {"kind": "user"}}
    assert not any(event.type == "assistant/message" and not event.data.get("interrupted") for event in session.events)


def test_optional_time_budget_aborts_with_named_reason_and_defaults_off() -> None:
    defaults = AgentOptions("p", "m")
    assert (defaults.max_steps, defaults.max_tool_calls, defaults.turn_time_budget_s) == (None, None, None)

    def slow(options):
        options.cancel.wait(2.0)

    adapter = ScriptedAdapter([slow])
    session = make_session()
    agent = make_loop(adapter).create(session, AgentOptions("p", "m", turn_time_budget_s=0.05)).agent
    agent.followup(user_text("hi"))
    agent.when_idle()
    assert session.events[-1].data["reason"] == {"kind": "aborted", "reason": {"kind": "hook", "reason": "turn-time-budget"}}


def test_r1_clean_end_queued_steer_wakes_agent() -> None:
    adapter = ScriptedAdapter([text_script("started"), text_script("late answer")])
    session = make_session()
    agent = make_loop(adapter).create(session, AgentOptions("p", "m")).agent
    original_turn = agent._turn
    paused, release = threading.Event(), threading.Event()
    state = {"paused": False}

    def wrapped_turn():
        result = original_turn()
        if not result and not state["paused"]:
            state["paused"] = True
            paused.set()
            if not release.wait(8.0):
                raise AssertionError("release not signaled")
        return result

    agent._turn = wrapped_turn
    try:
        agent.followup(user_text("hi"))
        assert paused.wait(8.0), "clean turn end was not reached"
        assert agent.status == "running" and not agent.inbox.has_pending
        assert _assistant_texts(session) == ["started"]
        agent.steer(user_text("late"))
        assert agent.inbox.has_pending
        release.set()
        assert _wait_until(
            lambda: agent.status == "idle" and not agent.busy
            and "late answer" in _assistant_texts(session) and not agent.inbox.has_pending
        ), "queued steer was not woken after a clean turn end"
        assert _assistant_texts(session) == ["started", "late answer"]
        assert sum(1 for event in session.events if event.type == "turn/start") == 2
        assert session.events[-1].data["reason"] == {"kind": "completed"}
    finally:
        release.set()
        if agent.busy or agent._activity is not None:
            agent.cancel(AgentCancelCause("user"))
            agent.when_idle()
        agent._turn = original_turn


def test_r1_error_keeps_pending_for_resume_and_abort_semantics() -> None:
    entered, release = threading.Event(), threading.Event()

    def failing(options):
        yield TextDelta(index=0, text="partial")
        entered.set()
        if not release.wait(8.0):
            raise AssertionError("error gate was not opened")
        yield FinishChunk(Error(LlmFailure(message="boom", code="SERVER")))

    error_session = make_session("error")
    error_agent = make_loop(ScriptedAdapter([failing, text_script("queued answer")])).create(
        error_session, AgentOptions("p", "m")
    ).agent
    started = threading.Event()

    def slow(options):
        yield TextDelta(index=0, text="partial")
        started.set()
        options.cancel.wait(2.0)

    abort_session = make_session("abort")
    abort_agent = make_loop(ScriptedAdapter([slow, text_script("after abort")])).create(
        abort_session, AgentOptions("p", "m")
    ).agent
    try:
        error_agent.followup(user_text("hi"))
        assert entered.wait(8.0)
        error_agent.followup(user_text("queued"))
        release.set()
        assert _wait_until(
            lambda: error_agent.status == "idle" and not error_agent.busy and error_agent.inbox.has_pending
        ), "error path did not leave queued input pending"
        assert error_agent.status == "idle" and error_agent.inbox.has_pending
        assert _assistant_texts(error_session) == []
        assert [e.data["reason"]["kind"] for e in error_session.events if e.type == "turn/end"] == ["error"]
        assert error_agent.resume_pending() is True
        assert _wait_until(
            lambda: error_agent.status == "idle" and not error_agent.busy
            and "queued answer" in _assistant_texts(error_session) and not error_agent.inbox.has_pending
        ), "explicit resume did not process the pending input"
        assert _assistant_texts(error_session) == ["queued answer"]
        assert sum(1 for e in error_session.events if e.type == "turn/start") == 2

        abort_agent.followup(user_text("first"))
        assert started.wait(8.0)
        abort_agent.followup(user_text("queued"))
        abort_agent.cancel(AgentCancelCause("user"))
        abort_agent.followup(user_text("after abort"))
        assert _wait_until(
            lambda: abort_agent.status == "idle" and not abort_agent.busy
            and not abort_agent.inbox.has_pending and "after abort" in _assistant_texts(abort_session)
        ), "after-abort followup was not handled"
        texts = _assistant_texts(abort_session)
        assert texts == ["partial", "after abort"] and "queued" not in texts
        assert sum(1 for e in abort_session.events if e.type == "turn/start") == 2
        assert [e.data["reason"]["kind"] for e in abort_session.events if e.type == "turn/end"] == ["aborted", "completed"]
    finally:
        release.set()
        for agent in (error_agent, abort_agent):
            if agent.busy or agent._activity is not None:
                agent.cancel(AgentCancelCause("user"))
                agent.when_idle()
