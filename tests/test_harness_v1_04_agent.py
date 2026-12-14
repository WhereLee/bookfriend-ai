from __future__ import annotations

import threading

from bookfriend.harness.agent import (
    AgentCancelCause,
    AgentInbox,
    AgentOptions,
    new_user_message,
)
from bookfriend.harness.llm import (
    FinishChunk,
    MaxTokens,
    TextDelta,
    TokenUsage,
    ToolCallBlock,
)
from bookfriend.harness.tools import (
    ApprovalRequest,
    PostToolDecision,
    PreToolDecision,
    ToolRegistry,
)

from v1_03_helpers import make_tool
from v1_04_helpers import (
    ScriptedAdapter,
    error_script,
    make_loop,
    make_session,
    text_script,
    tool_script,
    user_text,
)


def _types(session) -> list[str]:
    return [event.type for event in session.events]


def test_turn_completes_without_tools_and_writes_bounded_events() -> None:
    adapter = ScriptedAdapter([text_script("ok")])
    session = make_session()
    agent = make_loop(adapter).create(session, AgentOptions("p", "m")).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    types = _types(session)
    assert types.index("turn/start") < types.index("step/start")
    assert "step/start" in types and "step/end" in types
    assert types[-1] == "turn/end"
    assert session.events[-1].data["reason"] == {"kind": "completed"}
    messages = session.derive_messages()
    assert [message["role"] for message in messages] == ["user", "assistant"]
    assert messages[1]["content"][0]["text"] == "ok"
    assert agent.status == "idle"


def test_tool_call_pair_and_additional_context_join_next_step() -> None:
    registry = ToolRegistry()
    registry.register(make_tool("echo", lambda args, _ctx: {"text": args["text"]}))
    adapter = ScriptedAdapter(
        [
            tool_script("c1", "echo", '{"text":"x"}'),
            text_script("done"),
        ]
    )
    session = make_session()
    agent = make_loop(
        adapter,
        registry=registry,
        post_execute=lambda _execution, _result: PostToolDecision(
            additional_contexts=(new_user_message("ctx"),)
        ),
    ).create(session, AgentOptions("p", "m")).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    calls = [event for event in session.events if event.type == "tool/call"]
    results = [event for event in session.events if event.type == "tool/result"]
    assert len(calls) == 1 and len(results) == 1
    assert results[0].source_event_seqs == (calls[0].seq,)
    assert results[0].data["message"]["toolCallId"] == "c1"
    user_texts = [
        event.data["content"][0]["text"]
        for event in session.events
        if event.type == "user/message"
    ]
    assert user_texts == ["hi", "ctx"]
    assert _types(session).count("step/start") == 2
    assert any(message.role == "tool" for message in adapter.calls[1].messages)
    assert adapter.calls[1].messages[-1].role == "user"
    assert session.events[-1].data["reason"] == {"kind": "completed"}


def test_steer_is_consumed_at_the_next_step_boundary() -> None:
    holder: dict[str, object] = {}
    registry = ToolRegistry()

    def execute(_args, _ctx):
        holder["agent"].steer(new_user_message("steer"))
        return {"text": "ok"}

    registry.register(make_tool("echo", execute))
    adapter = ScriptedAdapter(
        [
            tool_script("c1", "echo", '{"text":"x"}'),
            text_script("after"),
        ]
    )
    session = make_session()
    agent = make_loop(adapter, registry=registry).create(
        session, AgentOptions("p", "m")
    ).agent
    holder["agent"] = agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    user_texts = [
        event.data["content"][0]["text"]
        for event in session.events
        if event.type == "user/message"
    ]
    assert user_texts == ["hi", "steer"]
    assert _types(session).count("step/start") == 2
    assert session.events[-1].data["reason"] == {"kind": "completed"}


def test_stream_progress_is_throttled_and_precedes_settlement() -> None:
    import time as time_module

    def slow(options):
        yield TextDelta(index=0, text="一")
        time_module.sleep(0.18)
        yield TextDelta(index=0, text="二")
        time_module.sleep(0.18)
        yield TextDelta(index=0, text="三")

    adapter = ScriptedAdapter([slow])
    session = make_session()
    agent = make_loop(adapter).create(session, AgentOptions("p", "m")).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    streams = [
        event for event in session.events if event.type == "assistant/stream"
    ]
    assert streams
    assert "".join(event.data["delta"] for event in streams) == "一二三"
    assert all(event.data["kind"] == "text" for event in streams)
    types = _types(session)
    assert types.index("assistant/stream") < types.index("assistant/message")
    assert types[-1] == "turn/end"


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

    assistant = [
        event for event in session.events if event.type == "assistant/message"
    ]
    assert len(assistant) == 1
    assert assistant[0].data["interrupted"] is True
    assert assistant[0].data["message"]["content"][0]["text"] == "partial"
    reason = session.events[-1].data["reason"]
    assert reason["kind"] == "aborted"
    assert reason["reason"] == {"kind": "user"}


def test_retry_is_durable_before_and_after_the_wait() -> None:
    from bookfriend.harness.llm import RetryPolicy

    policy = RetryPolicy(
        max_retries=1,
        initial_delay_ms=1,
        max_delay_ms=1,
        jitter_ratio=0.0,
    )
    adapter = ScriptedAdapter(
        [error_script("SERVER"), text_script("recovered")],
        policy=policy,
    )
    session = make_session()
    agent = make_loop(adapter).create(session, AgentOptions("p", "m")).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    types = _types(session)
    assert types.index("llm/retry") < types.index("llm/retry-started")
    assert "assistant/attempt" in types
    assert "assistant/message" in types
    assert session.events[-1].data["reason"] == {"kind": "completed"}


class _Approval:
    def __init__(self, outcome: str) -> None:
        self.outcome = outcome
        self.requests: list[ApprovalRequest] = []

    def request(self, request: ApprovalRequest) -> str:
        self.requests.append(request)
        return self.outcome


def test_approval_audit_pair_is_turn_enclosed_and_fail_closed() -> None:
    executed: list[str] = []
    registry = ToolRegistry()
    registry.register(
        make_tool("echo", lambda _args, _ctx: executed.append("ran") or {"text": "ok"})
    )
    approval = _Approval("allow_once")
    adapter = ScriptedAdapter(
        [
            tool_script("c1", "echo", '{"text":"x"}'),
            text_script("done"),
        ]
    )
    session = make_session()
    agent = make_loop(
        adapter,
        registry=registry,
        approval=approval,
        pre_execute=lambda _execution: PreToolDecision("ask", reason="danger"),
    ).create(session, AgentOptions("p", "m")).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    asked = [event for event in session.events if event.type == "approval/asked"]
    decided = [event for event in session.events if event.type == "approval/decided"]
    assert len(asked) == 1 and len(decided) == 1
    assert asked[0].data["id"] == decided[0].data["id"]
    assert decided[0].data["outcome"] == "allowed-once"
    assert asked[0].data["toolName"] == "echo"
    assert executed == ["ran"]


def test_token_budget_aborts_with_named_hook_reason() -> None:
    adapter = ScriptedAdapter(
        [text_script("big", usage=TokenUsage(input_tokens=5, output_tokens=5))]
    )
    session = make_session()
    agent = make_loop(adapter).create(
        session, AgentOptions("p", "m", turn_token_budget=1)
    ).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    reason = session.events[-1].data["reason"]
    assert reason["kind"] == "aborted"
    assert reason["reason"] == {
        "kind": "hook",
        "reason": "turn-token-budget",
    }


def test_max_tokens_is_sticky_at_turn_end() -> None:
    registry = ToolRegistry()
    registry.register(make_tool("echo", lambda _args, _ctx: {"text": "ok"}))
    adapter = ScriptedAdapter(
        [
            tool_script("c1", "echo", '{"text":"x"}'),
            [FinishChunk(MaxTokens())],
        ]
    )
    session = make_session()
    agent = make_loop(adapter, registry=registry).create(
        session, AgentOptions("p", "m")
    ).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    assert session.events[-1].data["reason"] == {"kind": "max-tokens"}
    assert _types(session).count("step/start") == 2


def test_inbox_claim_returns_and_interrupted_restore() -> None:
    session = make_session()
    inbox = AgentInbox(session)
    first = new_user_message("a")
    second = new_user_message("b")
    inbox.append("next-step", first)
    inbox.append("next-turn", second)

    claimed = inbox.claim("next-turn", 1)
    assert [message["id"] for message in claimed] == [first["id"], second["id"]]
    assert not inbox.has_pending
    inbox.return_claims()
    assert [message["id"] for message in inbox.next_turn] == [
        first["id"],
        second["id"],
    ]
    inbox.clear()
    assert not inbox.has_pending

    crash = new_user_message("crash")
    inbox.append("next-step", crash)
    session.append("turn/start", {"turn": 1})
    inbox.claim("next-turn", 1)
    session.append("turn/end", {"turn": 1, "reason": {"kind": "interrupted"}})
    resumed = AgentInbox(session)
    resumed.restore_interrupted()
    assert [message["id"] for message in resumed.next_turn] == [crash["id"]]


def test_no_step_hard_limit() -> None:
    registry = ToolRegistry()
    registry.register(make_tool("echo", lambda _args, _ctx: {"text": "ok"}))
    scripts = [
        tool_script(f"c{index}", "echo", '{"text":"x"}') for index in range(13)
    ]
    scripts.append(text_script("done"))
    adapter = ScriptedAdapter(scripts)
    session = make_session()
    agent = make_loop(adapter, registry=registry).create(
        session, AgentOptions("p", "m")
    ).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    assert _types(session).count("step/start") == 14
    assert session.events[-1].data["reason"] == {"kind": "completed"}


def test_unknown_tool_still_pairs_call_and_error_result() -> None:
    adapter = ScriptedAdapter(
        [
            tool_script("c1", "missing", "{}"),
            text_script("done"),
        ]
    )
    session = make_session()
    agent = make_loop(adapter).create(session, AgentOptions("p", "m")).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    calls = [event for event in session.events if event.type == "tool/call"]
    results = [event for event in session.events if event.type == "tool/result"]
    assert len(calls) == 1 and len(results) == 1
    assert results[0].source_event_seqs == (calls[0].seq,)
    assert results[0].data["error"]["code"] == "UNKNOWN_TOOL"
    assert results[0].data["message"]["isError"] is True


def test_cancel_during_tool_body_pairs_aborted_result() -> None:
    started = threading.Event()
    registry = ToolRegistry()

    def execute(_args, ctx):
        started.set()
        ctx.cancel.wait(2.0)
        return {"text": "late"}

    registry.register(make_tool("slow", execute))
    adapter = ScriptedAdapter([tool_script("c1", "slow", '{"text":"x"}')])
    session = make_session()
    agent = make_loop(adapter, registry=registry).create(
        session, AgentOptions("p", "m")
    ).agent

    agent.followup(user_text("hi"))
    assert started.wait(2.0)
    agent.cancel(AgentCancelCause("user"))
    agent.when_idle()

    calls = [event for event in session.events if event.type == "tool/call"]
    results = [event for event in session.events if event.type == "tool/result"]
    assert len(calls) == 1 and len(results) == 1
    assert results[0].source_event_seqs == (calls[0].seq,)
    assert results[0].data["error"]["code"] == "TOOL_ABORTED"
    assert session.events[-1].data["reason"]["kind"] == "aborted"


def test_maintenance_latches_wake_until_maintenance_ends() -> None:
    adapter = ScriptedAdapter([text_script("ok")])
    session = make_session()
    agent = make_loop(adapter).create(session, AgentOptions("p", "m")).agent
    entered = threading.Event()
    release = threading.Event()

    def job(_token):
        entered.set()
        release.wait(2.0)

    worker = threading.Thread(target=lambda: agent.run_maintenance(job))
    worker.start()
    assert entered.wait(2.0)
    agent.followup(user_text("hi"))
    assert adapter.calls == []
    release.set()
    worker.join(2.0)
    agent.when_idle()

    assert session.events[-1].data["reason"] == {"kind": "completed"}
    assert len(adapter.calls) == 1


def test_resume_restores_interrupted_claim_into_next_turn() -> None:
    session = make_session()
    crash = new_user_message("crash")
    inbox = AgentInbox(session)
    inbox.append("next-step", crash)
    session.append("turn/start", {"turn": 1})
    inbox.claim("next-turn", 1)
    session.append("turn/end", {"turn": 1, "reason": {"kind": "interrupted"}})

    adapter = ScriptedAdapter([text_script("one"), text_script("two")])
    loop = make_loop(adapter)
    agent = loop.resume(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("next"))
    agent.when_idle()

    first_call = [
        message.content[0].text
        for message in adapter.calls[0].messages
        if message.role == "user"
    ]
    last_call = [
        message.content[0].text
        for message in adapter.calls[-1].messages
        if message.role == "user"
    ]
    assert first_call == ["crash"]
    assert last_call[-1] == "next"
    assert _types(session).count("turn/start") == 3


def test_time_budget_aborts_named_reason() -> None:
    def slow(options):
        options.cancel.wait(2.0)

    adapter = ScriptedAdapter([slow])
    session = make_session()
    agent = make_loop(adapter).create(
        session, AgentOptions("p", "m", turn_time_budget_s=0.05)
    ).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    reason = session.events[-1].data["reason"]
    assert reason["kind"] == "aborted"
    assert reason["reason"] == {
        "kind": "hook",
        "reason": "turn-time-budget",
    }


def test_dispatch_identity_recheck_after_source_replacement() -> None:
    from bookfriend.harness.tools import ToolPipeline, ToolResult

    step_registry = ToolRegistry()
    original = make_tool("echo")
    step_registry.register(original)
    source = ToolRegistry()
    dispose = source.register(original)
    pipeline = ToolPipeline(step_registry, source_registry=source)
    prepared = pipeline.prepare(ToolCallBlock("c1", "echo", '{"text":"x"}'))
    assert not isinstance(prepared, ToolResult)
    dispose()
    source.register(make_tool("echo", lambda _args, _ctx: {"text": "new"}))
    result = pipeline.dispatch(prepared)
    assert result.is_error
    assert result.error is not None
    assert result.error.code == "UNKNOWN_TOOL"


def test_approval_audit_failure_is_fail_closed() -> None:
    from bookfriend.harness.tools import (
        APPROVAL_UNAVAILABLE,
        ToolPipeline,
        ToolResult,
    )

    executed: list[str] = []
    registry = ToolRegistry()
    registry.register(
        make_tool("echo", lambda _args, _ctx: executed.append("ran") or {"text": "ok"})
    )

    class BrokenAudit:
        def asked(self, tool_name, call_id, reason):
            raise RuntimeError("audit down")

        def decided(self, request_id, outcome):
            raise AssertionError("must not decide without asking")

    pipeline = ToolPipeline(
        registry,
        approval=_Approval("allow_once"),
        pre_execute=lambda _execution: PreToolDecision("ask"),
        approval_audit=BrokenAudit(),
    )
    call = ToolCallBlock("c1", "echo", '{"text":"x"}')
    prepared = pipeline.prepare(call)
    assert isinstance(prepared, ToolResult)
    assert prepared.error is not None
    assert prepared.error.code == APPROVAL_UNAVAILABLE
    assert executed == []
