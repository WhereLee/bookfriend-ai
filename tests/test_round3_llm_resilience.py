from __future__ import annotations

import time
import threading

from bookfriend.harness.agent import AgentLoop, AgentOptions
from bookfriend.harness.agent.types import AgentCancelCause
from bookfriend.harness.compaction import CompactSpec, CompactionError
from bookfriend.harness.llm import (
    CircuitConfig,
    LlmRuntime,
    ProviderCircuitBreaker,
    RetryPolicy,
    Route,
    RoutePlan,
)
from bookfriend.harness.llm.cancel import CancelToken
from bookfriend.harness.llm.errors import LlmError
from bookfriend.harness.llm.transport import TransportError, _UrllibResponse
from bookfriend.harness.tools import ToolRegistry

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


class _FailClosedEngine:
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


def test_fallback_tool_step_is_not_treated_as_model_switch() -> None:
    no_retry = RetryPolicy(
        max_retries=0, initial_delay_ms=1, max_delay_ms=1, jitter_ratio=0.0
    )
    runtime = LlmRuntime()
    runtime.register_adapter(
        ["p1"],
        ScriptedAdapter(
            [error_script("SERVER"), text_script("primary recovered")],
            policy=no_retry,
        ),
    )
    runtime.register_adapter(
        ["p2"],
        ScriptedAdapter(
            [tool_script("call-1", "echo", '{"text":"hi"}')],
            policy=no_retry,
        ),
    )
    registry = ToolRegistry()
    registry.register(make_tool("echo"))
    engine = _FailClosedEngine()
    loop = AgentLoop(
        llm=runtime,
        tool_registry=registry,
        compaction=engine,
    )
    plan = RoutePlan(
        routes=(
            Route("p1", "m1", retry_policy=no_retry),
            Route("p2", "m2", retry_policy=no_retry),
        )
    )
    session = make_session("fallback-tool")
    agent = loop.create(
        session,
        AgentOptions("p1", "m1", route_plan=plan),
    ).agent
    agent.followup(user_text("please use echo"))
    agent.when_idle()

    assert engine.calls
    assert all(call["require_below_threshold"] is False for call in engine.calls)
    endings = [event for event in session.events if event.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "completed"
    headers = [
        event.data["header"]
        for event in session.events
        if event.type == "request/header"
    ]
    assert [(item["provider"], item["model"]) for item in headers] == [
        ("p1", "m1"),
        ("p2", "m2"),
        ("p1", "m1"),
    ]
    assistant = [
        event for event in session.events if event.type == "assistant/message"
    ]
    assert len(assistant) == 2


def test_real_model_switch_is_still_fail_closed() -> None:
    adapter = ScriptedAdapter([text_script("first")])
    loop = make_loop(adapter, compaction=None)
    session = make_session("switch-real")
    agent = loop.create(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("hello"))
    agent.when_idle()

    engine = _FailClosedEngine()
    loop.compaction = engine
    changed = loop.create(session, AgentOptions("q", "m2")).agent
    changed.followup(user_text("again"))
    changed.when_idle()
    assert engine.calls
    assert engine.calls[0]["header"]["provider"] == "p"
    assert engine.calls[0]["require_below_threshold"] is True
    endings = [event for event in session.events if event.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "error"


def test_fallback_below_threshold_never_forces_compaction() -> None:
    no_retry = RetryPolicy(
        max_retries=0, initial_delay_ms=1, max_delay_ms=1, jitter_ratio=0.0
    )
    runtime = LlmRuntime()
    runtime.register_adapter(
        ["p1"],
        ScriptedAdapter(
            [error_script("SERVER"), text_script("primary recovered")],
            policy=no_retry,
        ),
    )
    runtime.register_adapter(
        ["p2"],
        ScriptedAdapter(
            [tool_script("call-1", "echo", '{"text":"hi"}')],
            policy=no_retry,
        ),
    )
    registry = ToolRegistry()
    registry.register(make_tool("echo"))
    engine = _FailClosedEngine()
    loop = AgentLoop(
        llm=runtime,
        tool_registry=registry,
        compaction=engine,
    )
    plan = RoutePlan(
        routes=(
            Route("p1", "m1", retry_policy=no_retry),
            Route("p2", "m2", retry_policy=no_retry),
        )
    )
    session = make_session("fallback-threshold")
    agent = loop.create(session, AgentOptions("p1", "m1", route_plan=plan)).agent
    agent.followup(user_text("please use echo"))
    agent.when_idle()
    assert engine.calls
    assert all(call.get("header") is None for call in engine.calls)
    assert all(call["require_below_threshold"] is False for call in engine.calls)


class _ClosingRaw:
    status = 200
    headers: dict[str, str] = {}

    def __init__(self) -> None:
        self.fp = None
        self.closed = False

    def read1(self, _size: int):
        return self.fp.read1(_size)

    def close(self) -> None:
        self.closed = True
        self.fp = None


def test_closed_response_maps_read_race_to_transport_cancelled() -> None:
    raw = _ClosingRaw()
    token = CancelToken()
    response = _UrllibResponse(raw, token)
    token.cancel()
    try:
        list(response.iter_bytes())
    except TransportError as error:
        assert error.kind == "cancelled"
    else:
        raise AssertionError("closed response must fail as cancelled transport")
    response.close()
    response.close()
    assert raw.closed is True


def test_closed_response_read_attribute_error_is_not_leaked() -> None:
    raw = _ClosingRaw()
    response = _UrllibResponse(raw, CancelToken())
    response.close()
    try:
        list(response.iter_bytes())
    except TransportError as error:
        assert error.kind == "cancelled"
    else:
        raise AssertionError("closed response must fail as cancelled transport")


def _fast_policy(**kwargs) -> RetryPolicy:
    values = {
        "initial_delay_ms": 1,
        "max_delay_ms": 2,
        "jitter_ratio": 0.0,
    }
    values.update(kwargs)
    return RetryPolicy(**values)


def _loop_with_routes(primary, fallback, *, circuit=None, registry=None):
    runtime = LlmRuntime()
    runtime.register_adapter(["p1"], primary)
    runtime.register_adapter(["p2"], fallback)
    return AgentLoop(
        llm=runtime,
        tool_registry=registry or ToolRegistry(),
        circuit_breaker=circuit,
    )


def _route_plan(policy: RetryPolicy) -> RoutePlan:
    return RoutePlan(
        routes=(
            Route("p1", "m1", retry_policy=policy),
            Route("p2", "m2", retry_policy=policy),
        )
    )


def test_slow_primary_times_out_within_budget_and_reaches_fallback() -> None:
    policy = _fast_policy(max_retries=5, timeout_max_retries=1)
    primary_timeouts: list[float | None] = []

    def slow_primary(options):
        primary_timeouts.append(options.request_timeout_s)
        options.cancel.wait(options.request_timeout_s or 0.01)
        raise LlmError.create("simulated primary timeout", "TIMEOUT")
        yield

    primary = ScriptedAdapter([slow_primary, slow_primary], policy=policy)
    fallback = ScriptedAdapter([text_script("fallback ok")], policy=policy)
    loop = _loop_with_routes(primary, fallback)
    session = make_session("budget-timeout")
    agent = loop.create(
        session,
        AgentOptions(
            "p1",
            "m1",
            route_plan=_route_plan(policy),
            turn_time_budget_s=0.6,
        ),
    ).agent
    started = time.monotonic()
    agent.followup(user_text("hello"))
    agent.when_idle()
    elapsed = time.monotonic() - started

    assert elapsed < 0.6
    assert len(primary_timeouts) == 2
    assert all(value is not None and 0 < value < 0.4 for value in primary_timeouts)
    assert len(primary.calls) == 2
    assert len(fallback.calls) == 1
    endings = [event for event in session.events if event.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "completed"
    headers = [
        event.data["header"]
        for event in session.events
        if event.type == "request/header"
    ]
    assert headers[-1]["provider"] == "p2"


def test_fast_failures_still_retry_five_times_then_fallback() -> None:
    policy = _fast_policy(max_retries=5, timeout_max_retries=1)
    primary = ScriptedAdapter(
        [error_script("SERVER") for _ in range(6)], policy=policy
    )
    fallback = ScriptedAdapter([text_script("fallback ok")], policy=policy)
    loop = _loop_with_routes(primary, fallback)
    session = make_session("five-retries")
    agent = loop.create(
        session,
        AgentOptions(
            "p1", "m1", route_plan=_route_plan(policy), turn_time_budget_s=10
        ),
    ).agent
    agent.followup(user_text("hello"))
    agent.when_idle()

    assert len(primary.calls) == 6
    assert len(fallback.calls) == 1
    endings = [event for event in session.events if event.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "completed"


def test_timeout_retries_are_capped_separately_from_fast_retries() -> None:
    policy = _fast_policy(max_retries=5, timeout_max_retries=1)
    primary = ScriptedAdapter(
        [error_script("TIMEOUT") for _ in range(2)], policy=policy
    )
    fallback = ScriptedAdapter([text_script("fallback ok")], policy=policy)
    loop = _loop_with_routes(primary, fallback)
    session = make_session("timeout-retry-cap")
    agent = loop.create(
        session,
        AgentOptions(
            "p1", "m1", route_plan=_route_plan(policy), turn_time_budget_s=10
        ),
    ).agent
    agent.followup(user_text("hello"))
    agent.when_idle()

    assert len(primary.calls) == 2
    assert len(fallback.calls) == 1
    endings = [event for event in session.events if event.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "completed"


def test_circuit_opens_only_after_exhausted_calls_and_skips_primary() -> None:
    policy = _fast_policy(max_retries=5, timeout_max_retries=1)
    breaker = ProviderCircuitBreaker(
        CircuitConfig(failure_threshold=2, cooldown_s=30.0),
        clock=lambda: 100.0,
    )
    primary = ScriptedAdapter(
        [error_script("SERVER") for _ in range(12)], policy=policy
    )
    fallback = ScriptedAdapter(
        [text_script(f"fallback {index}") for index in range(32)],
        policy=policy,
    )
    loop = _loop_with_routes(primary, fallback, circuit=breaker)
    plan = _route_plan(policy)
    for index in range(32):
        session = make_session(f"circuit-{index}")
        agent = loop.create(
            session,
            AgentOptions(
                "p1", "m1", route_plan=plan, turn_time_budget_s=10
            ),
        ).agent
        agent.followup(user_text("hello"))
        agent.when_idle()
        endings = [
            event for event in session.events if event.type == "turn/end"
        ]
        assert endings[-1].data["reason"]["kind"] == "completed"

    assert len(primary.calls) == 12
    assert len(fallback.calls) == 32
    counters = breaker.counters()
    assert counters["circuit_open"] == 1
    assert counters["circuit_failures"] == 2
    assert counters["circuit_skips"] >= 30
    snapshot = breaker.snapshot()
    assert snapshot["p1"]["state"] == "open"
    assert snapshot["p1"]["consecutiveFailures"] == 2


def test_non_provider_failures_do_not_open_circuit() -> None:
    policy = _fast_policy(max_retries=5, timeout_max_retries=1)
    breaker = ProviderCircuitBreaker(
        CircuitConfig(failure_threshold=1, cooldown_s=30.0),
        clock=lambda: 100.0,
    )
    primary = ScriptedAdapter(
        [error_script("CONTENT_REFUSED")], policy=policy
    )
    fallback = ScriptedAdapter([text_script("unused")], policy=policy)
    loop = _loop_with_routes(primary, fallback, circuit=breaker)
    session = make_session("content-refused")
    agent = loop.create(
        session,
        AgentOptions(
            "p1", "m1", route_plan=_route_plan(policy), turn_time_budget_s=10
        ),
    ).agent
    agent.followup(user_text("hello"))
    agent.when_idle()
    endings = [event for event in session.events if event.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "error"
    assert len(fallback.calls) == 0
    assert breaker.counters()["circuit_open"] == 0
    assert breaker.counters()["circuit_failures"] == 0


def test_circuit_half_open_probe_recovers_primary() -> None:
    policy = _fast_policy(max_retries=0, timeout_max_retries=1)
    now = [10.0]
    breaker = ProviderCircuitBreaker(
        CircuitConfig(failure_threshold=1, cooldown_s=5.0),
        clock=lambda: now[0],
    )
    primary = ScriptedAdapter(
        [error_script("SERVER"), text_script("primary recovered")],
        policy=policy,
    )
    fallback = ScriptedAdapter([text_script("fallback")], policy=policy)
    loop = _loop_with_routes(primary, fallback, circuit=breaker)
    plan = _route_plan(policy)

    first = loop.create(
        make_session("half-open-1"),
        AgentOptions("p1", "m1", route_plan=plan, turn_time_budget_s=10),
    ).agent
    first.followup(user_text("one"))
    first.when_idle()
    assert len(primary.calls) == 1
    assert breaker.snapshot()["p1"]["state"] == "open"

    second = loop.create(
        make_session("half-open-2"),
        AgentOptions("p1", "m1", route_plan=plan, turn_time_budget_s=10),
    ).agent
    second.followup(user_text("two"))
    second.when_idle()
    assert len(primary.calls) == 1
    assert len(fallback.calls) == 2

    now[0] += 6.0
    third = loop.create(
        make_session("half-open-3"),
        AgentOptions("p1", "m1", route_plan=plan, turn_time_budget_s=10),
    ).agent
    third.followup(user_text("three"))
    third.when_idle()
    assert len(primary.calls) == 2
    snapshot = breaker.snapshot()
    assert snapshot["p1"]["state"] == "closed"
    assert snapshot["p1"]["recoveries"] == 1


def test_all_circuits_open_fails_fast_without_calling_providers() -> None:
    policy = _fast_policy(max_retries=0, timeout_max_retries=1)
    breaker = ProviderCircuitBreaker(
        CircuitConfig(failure_threshold=1, cooldown_s=30.0),
        clock=lambda: 50.0,
    )
    primary = ScriptedAdapter([error_script("SERVER")], policy=policy)
    fallback = ScriptedAdapter([error_script("SERVER")], policy=policy)
    loop = _loop_with_routes(primary, fallback, circuit=breaker)
    plan = _route_plan(policy)
    first = loop.create(
        make_session("all-open-1"),
        AgentOptions("p1", "m1", route_plan=plan),
    ).agent
    first.followup(user_text("one"))
    first.when_idle()
    assert len(primary.calls) == 1
    assert len(fallback.calls) == 1
    assert breaker.counters()["circuit_open"] == 2

    second_session = make_session("all-open-2")
    second = loop.create(
        second_session,
        AgentOptions("p1", "m1", route_plan=plan),
    ).agent
    second.followup(user_text("two"))
    second.when_idle()
    assert len(primary.calls) == 1
    assert len(fallback.calls) == 1
    assert breaker.counters()["circuit_skips"] == 2
    endings = [
        event for event in second_session.events if event.type == "turn/end"
    ]
    assert endings[-1].data["reason"]["kind"] == "error"
    assert (
        endings[-1].data["reason"]["error"]["code"]
        == "PROVIDER_CIRCUIT_OPEN"
    )


def test_circuit_config_from_env(monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_LLM_CIRCUIT_ENABLED", "off")
    monkeypatch.setenv("BOOKFRIEND_LLM_CIRCUIT_THRESHOLD", "7")
    monkeypatch.setenv("BOOKFRIEND_LLM_CIRCUIT_COOLDOWN_S", "12.5")
    config = CircuitConfig.from_env()
    assert config.enabled is False
    assert config.failure_threshold == 7
    assert config.cooldown_s == 12.5
    breaker = ProviderCircuitBreaker.from_env()
    for _ in range(10):
        breaker.record_failure("p1")
    assert breaker.allow("p1") is True
    assert breaker.counters()["circuit_open"] == 0


def test_metrics_store_exposes_bound_circuit_counters() -> None:
    from bookfriend.metrics import MetricsStore

    store = MetricsStore()
    breaker = ProviderCircuitBreaker(
        CircuitConfig(failure_threshold=1, cooldown_s=30.0),
        clock=lambda: 5.0,
    )
    store.bind_circuit(breaker)
    breaker.record_failure("p1")
    snapshot = store.snapshot()
    assert snapshot["circuits"]["p1"]["state"] == "open"
    assert snapshot["llm"]["circuit_open"] == 1
    assert snapshot["llm"]["circuit_failures"] == 1


def test_runtime_retry_policy_is_wired_from_provider_env(tmp_path, monkeypatch) -> None:
    from test_app_model_switch import make_harness

    monkeypatch.delenv("MIMO_MAX_RETRIES", raising=False)
    monkeypatch.delenv("DEEPSEEK_MAX_RETRIES", raising=False)
    monkeypatch.delenv("BOOKFRIEND_LLM_TIMEOUT_RETRIES", raising=False)
    harness, _record = make_harness(
        tmp_path, monkeypatch, fallback_alias="deepseek-flash"
    )
    try:
        routes = harness.route_plan.routes
        assert [(route.provider, route.model) for route in routes] == [
            ("mimo-chat", "mimo-v2.6-flash"),
            ("deepseek-chat", "deepseek-flash"),
        ]
        assert [route.retry_policy.max_retries for route in routes] == [5, 5]
        assert [
            route.retry_policy.timeout_max_retries for route in routes
        ] == [1, 1]
    finally:
        harness.close()

    monkeypatch.setenv("MIMO_MAX_RETRIES", "0")
    monkeypatch.setenv("DEEPSEEK_MAX_RETRIES", "7")
    monkeypatch.setenv("BOOKFRIEND_LLM_TIMEOUT_RETRIES", "0")
    harness2, _record2 = make_harness(
        tmp_path, monkeypatch, fallback_alias="deepseek-flash"
    )
    try:
        routes = harness2.route_plan.routes
        assert [route.retry_policy.max_retries for route in routes] == [0, 7]
        assert [
            route.retry_policy.timeout_max_retries for route in routes
        ] == [0, 0]
    finally:
        harness2.close()


def test_compaction_summarizer_cancellation_aborts_turn_and_closes_transaction() -> None:
    from bookfriend.harness.agent import AgentLoop
    from bookfriend.harness.compaction import (
        BasicCompactionEngine,
        CompactSpec,
        LlmSummarizer,
    )
    from bookfriend.harness.meter import TokenMeter
    from bookfriend.harness.tools import ToolRegistry

    started = threading.Event()

    def blocked(options):
        started.set()
        options.cancel.wait(2.0)
        return
        yield

    adapter = ScriptedAdapter([text_script("first answer"), blocked])
    runtime = LlmRuntime()
    runtime.register_adapter(["p"], adapter)
    summarizer = LlmSummarizer(runtime, provider="p", model="m")
    engine = BasicCompactionEngine(
        ask_model=summarizer,
        meter=TokenMeter(),
        spec=CompactSpec(
            context_window=300, threshold_ratio=0.5, retain_tokens=0
        ),
        provider="p",
        model="m",
    )
    loop = AgentLoop(
        llm=runtime,
        tool_registry=ToolRegistry(),
        compaction=engine,
    )
    session = make_session("compaction-cancel")
    agent = loop.create(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("a" * 2000))
    agent.when_idle()
    agent.followup(user_text("next"))
    assert started.wait(2.0)
    agent.cancel(AgentCancelCause("user"))
    started_at = time.monotonic()
    agent.when_idle()
    assert time.monotonic() - started_at < 1.0
    assert agent.status == "idle"
    endings = [event for event in session.events if event.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "aborted"
    starts = [
        event for event in session.events if event.type == "compaction/start"
    ]
    ends = [event for event in session.events if event.type == "compaction/end"]
    assert len(starts) == len(ends) == 1
