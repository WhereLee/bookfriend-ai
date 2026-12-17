from __future__ import annotations

from bookfriend.harness.agent import AgentOptions
from bookfriend.harness.llm import (
    BlockStart,
    FinishChunk,
    RetryPolicy,
    TokenUsage,
    ToolCallDelta,
    ToolCalls,
    UsageChunk,
)
from bookfriend.harness.tools import ToolRegistry

from v1_03_helpers import make_tool
from v1_04_helpers import (
    ScriptedAdapter,
    error_script,
    make_loop,
    make_session,
    text_script,
    user_text,
)


def _tool_with_usage(text: str, *, prompt: int, completion: int) -> list[object]:
    return [
        BlockStart(index=0, block_type="tool-call"),
        ToolCallDelta(
            index=0,
            id=f"call-{text}",
            name="echo",
            arguments_delta=f'{{"text":"{text}"}}',
        ),
        UsageChunk(
            TokenUsage(input_tokens=prompt, output_tokens=completion)
        ),
        FinishChunk(ToolCalls()),
    ]


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(make_tool("echo"))
    return registry


def test_long_520k_tool_loop_with_fallback_fits_relaxed_budget() -> None:
    policy = RetryPolicy(
        max_retries=0,
        initial_delay_ms=1,
        max_delay_ms=1,
        jitter_ratio=0.0,
    )
    primary = ScriptedAdapter(
        [error_script("SERVER") for _ in range(10)], policy=policy
    )
    fallback = ScriptedAdapter(
        [
            _tool_with_usage(f"t{index}", prompt=520_000, completion=10)
            for index in range(9)
        ]
        + [text_script("done", usage=TokenUsage(520_000, 20))],
        policy=policy,
    )
    from bookfriend.harness.agent import AgentLoop
    from bookfriend.harness.llm import LlmRuntime, Route, RoutePlan

    runtime = LlmRuntime()
    runtime.register_adapter(["p1"], primary)
    runtime.register_adapter(["p2"], fallback)
    loop = AgentLoop(llm=runtime, tool_registry=_registry())
    plan = RoutePlan(
        routes=(
            Route("p1", "m1", retry_policy=policy),
            Route("p2", "m2", retry_policy=policy),
        )
    )
    session = make_session("large-context")
    agent = loop.create(
        session,
        AgentOptions(
            "p1",
            "m1",
            route_plan=plan,
            max_steps=12,
            max_tool_calls=16,
            turn_token_budget=24_000_000,
            turn_time_budget_s=60,
        ),
    ).agent
    agent.followup(user_text("long"))
    agent.when_idle()
    assert len(primary.calls) == 10
    assert len(fallback.calls) == 10
    assert agent._turn_tokens > 4_000_000
    endings = [event for event in session.events if event.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "completed"
    assert sum(
        event.type == "tool/call" for event in session.events
    ) == 9


def test_step_budget_aborts_infinite_tool_loop() -> None:
    from v1_04_helpers import tool_script

    adapter = ScriptedAdapter([tool_script(f"c{i}", "echo", '{"text":"x"}') for i in range(8)])
    loop = make_loop(adapter, registry=_registry())
    session = make_session("step-budget")
    agent = loop.create(
        session,
        AgentOptions(
            "p",
            "m",
            max_steps=3,
            max_tool_calls=64,
            turn_token_budget=24_000_000,
        ),
    ).agent
    agent.followup(user_text("loop"))
    agent.when_idle()
    assert agent.status == "idle"
    assert sum(event.type == "tool/call" for event in session.events) == 3
    endings = [event for event in session.events if event.type == "turn/end"]
    assert endings[-1].data["reason"] == {
        "kind": "aborted",
        "reason": {"kind": "hook", "reason": "turn-step-budget"},
    }


def test_4m_token_budget_cuts_520k_long_loop_confirming_relaxation() -> None:
    from bookfriend.harness.agent import AgentLoop
    from bookfriend.harness.llm import LlmRuntime, Route, RoutePlan

    policy = RetryPolicy(
        max_retries=0,
        initial_delay_ms=1,
        max_delay_ms=1,
        jitter_ratio=0.0,
    )
    primary = ScriptedAdapter(
        [error_script("SERVER") for _ in range(10)], policy=policy
    )
    fallback = ScriptedAdapter(
        [
            _tool_with_usage(f"t{index}", prompt=520_000, completion=10)
            for index in range(9)
        ]
        + [text_script("done", usage=TokenUsage(520_000, 20))],
        policy=policy,
    )
    runtime = LlmRuntime()
    runtime.register_adapter(["p1"], primary)
    runtime.register_adapter(["p2"], fallback)
    loop = AgentLoop(llm=runtime, tool_registry=_registry())
    plan = RoutePlan(
        routes=(
            Route("p1", "m1", retry_policy=policy),
            Route("p2", "m2", retry_policy=policy),
        )
    )
    session = make_session("large-context-4m")
    agent = loop.create(
        session,
        AgentOptions(
            "p1",
            "m1",
            route_plan=plan,
            max_steps=12,
            max_tool_calls=16,
            turn_token_budget=4_000_000,
            turn_time_budget_s=60,
        ),
    ).agent
    agent.followup(user_text("long"))
    agent.when_idle()
    endings = [event for event in session.events if event.type == "turn/end"]
    assert endings[-1].data["reason"] == {
        "kind": "aborted",
        "reason": {"kind": "hook", "reason": "turn-token-budget"},
    }


def test_tool_call_budget_aborts_before_exceeding_cap() -> None:
    from v1_04_helpers import tool_script

    adapter = ScriptedAdapter([tool_script(f"c{i}", "echo", '{"text":"x"}') for i in range(8)])
    loop = make_loop(adapter, registry=_registry())
    session = make_session("tool-budget")
    agent = loop.create(
        session,
        AgentOptions(
            "p",
            "m",
            max_steps=10,
            max_tool_calls=2,
            turn_token_budget=24_000_000,
        ),
    ).agent
    agent.followup(user_text("loop"))
    agent.when_idle()
    assert agent.status == "idle"
    assert sum(event.type == "tool/call" for event in session.events) == 2
    endings = [event for event in session.events if event.type == "turn/end"]
    assert endings[-1].data["reason"] == {
        "kind": "aborted",
        "reason": {"kind": "hook", "reason": "turn-tool-call-budget"},
    }


def test_runtime_turn_budget_defaults_and_env_override(tmp_path, monkeypatch) -> None:
    from test_app_model_switch import make_harness

    for name in (
        "BOOKFRIEND_TURN_TOKEN_BUDGET",
        "BOOKFRIEND_MAX_STEPS_PER_TURN",
        "BOOKFRIEND_MAX_TOOL_CALLS_PER_TURN",
    ):
        monkeypatch.delenv(name, raising=False)
    harness, _record = make_harness(
        tmp_path, monkeypatch, fallback_alias="deepseek-flash"
    )
    try:
        assert harness.turn_token_budget == 24_000_000
        assert harness.max_steps_per_turn == 32
        assert harness.max_tool_calls_per_turn == 64
    finally:
        harness.close()

    monkeypatch.setenv("BOOKFRIEND_TURN_TOKEN_BUDGET", "4000000")
    monkeypatch.setenv("BOOKFRIEND_MAX_STEPS_PER_TURN", "5")
    monkeypatch.setenv("BOOKFRIEND_MAX_TOOL_CALLS_PER_TURN", "7")
    harness2, _record2 = make_harness(
        tmp_path, monkeypatch, fallback_alias="deepseek-flash"
    )
    try:
        assert harness2.turn_token_budget == 4_000_000
        assert harness2.max_steps_per_turn == 5
        assert harness2.max_tool_calls_per_turn == 7
    finally:
        harness2.close()
