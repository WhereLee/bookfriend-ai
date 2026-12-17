from __future__ import annotations

import threading
import time
from concurrent.futures import Future
from typing import Any

import pytest

from bookfriend.harness.agent.types import AgentCancelCause
from bookfriend.harness.jobs import (
    DEFAULT_MAX_CONCURRENT_TOTAL,
    JobError,
    JobOutcome,
    JobRegistry,
    JobRun,
    JobSpec,
)
from bookfriend.harness.llm.cancel import CancelToken
from bookfriend.harness.subagent import (
    SubagentActivationSpec,
    SubagentError,
    SubagentRuntime,
)

from quota_helpers import make_runtime
from v1_08_helpers import make_env, make_root, text_script, wait_until

USER_MESSAGE = {
    "id": "m1",
    "role": "user",
    "content": [{"type": "text", "text": "hello"}],
}


def blocking_script(started: threading.Event):
    def script(options):
        started.set()
        while not options.cancel.cancelled:
            time.sleep(0.005)
        return
        yield

    return script


def prompt(text: str = "task") -> tuple[dict[str, str], ...]:
    return ({"type": "text", "text": text},)


def notice_events(agent) -> list[Any]:
    return [
        event
        for event in agent.session.events
        if event.type == "user/message"
        and isinstance(event.data.get("source"), dict)
        and event.data["source"].get("kind") == "subagent-settled"
    ]


def test_global_subagent_cap_across_roots(tmp_path) -> None:
    runtime, adapter, persistence, _registry = make_env(
        tmp_path, max_active=4, max_active_total=2
    )
    root_a, _ = make_root(runtime, persistence, session_id="root-a")
    root_b, _ = make_root(runtime, persistence, session_id="root-b")
    gate = threading.Event()
    adapter.add_any(
        gated_child(gate),
        gated_child(gate),
        gated_child(gate),
        text_script("third done"),
    )
    a1 = runtime.start_activation(
        SubagentActivationSpec(
            label="a1",
            prompt=prompt(),
            parent=root_a,
            delivery="caller",
        )
    )
    a2 = runtime.start_activation(
        SubagentActivationSpec(
            label="a2",
            prompt=prompt(),
            parent=root_a,
            delivery="caller",
        )
    )
    assert runtime.active_total() == 2
    assert runtime.capacity_snapshot() == {
        "active": 2,
        "limit": 2,
        "byRoot": {"root-a": 2},
    }
    try:
        with pytest.raises(SubagentError) as caught:
            runtime.start_activation(
                SubagentActivationSpec(
                    label="b1",
                    prompt=prompt(),
                    parent=root_b,
                    delivery="caller",
                )
            )
        assert caught.value.code == "ACTIVATION_LIMIT_REACHED"
        assert "global" in caught.value.message
        assert "2" in caught.value.message
    finally:
        gate.set()
    assert a1.wait(timeout=5).stop_reason == "completed"
    assert a2.wait(timeout=5).stop_reason == "completed"
    wait_until(lambda: runtime.active_total() == 0, label="slots released")

    b1 = runtime.start_activation(
        SubagentActivationSpec(
            label="b1",
            prompt=prompt(),
            parent=root_b,
            delivery="caller",
        )
    )
    assert b1.wait(timeout=5).stop_reason == "completed"
    wait_until(lambda: runtime.active_total() == 0, label="global slot released")


def gated_child(gate: threading.Event):
    from v1_08_helpers import gated_text

    return gated_text(gate, "child done")


def test_parent_cancel_cancels_background_child_without_notice(tmp_path) -> None:
    runtime, adapter, persistence, _registry = make_env(tmp_path)
    parent, _ = make_root(runtime, persistence)
    parent_started = threading.Event()
    child_started = threading.Event()
    adapter.add("root", blocking_script(parent_started))
    adapter.add_any(blocking_script(child_started))
    parent.followup(USER_MESSAGE)
    assert parent_started.wait(5)
    wait_until(
        lambda: any(event.type == "turn/start" for event in parent.session.events),
        label="parent turn started",
    )
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="background",
            prompt=prompt(),
            parent=parent,
            delivery="parent",
        )
    )
    assert child_started.wait(5)
    assert runtime.active_total() == 1
    at = time.monotonic()
    parent.cancel(AgentCancelCause("user"))
    parent.when_idle()
    result = activation.wait(timeout=5)
    elapsed = time.monotonic() - at
    assert result.stop_reason == "aborted"
    assert elapsed < 2.0
    wait_until(lambda: runtime.active_total() == 0, label="slot released")
    assert notice_events(parent) == []
    assert any(
        event.type == "turn/end"
        and event.data.get("reason", {}).get("kind") == "aborted"
        for event in parent.session.events
    )


def test_research_style_caller_wait_returns_on_parent_cancel(tmp_path) -> None:
    runtime, adapter, persistence, _registry = make_env(tmp_path)
    parent, _ = make_root(runtime, persistence)
    parent_started = threading.Event()
    child_started = threading.Event()
    adapter.add("root", blocking_script(parent_started))
    adapter.add_any(blocking_script(child_started))
    parent.followup(USER_MESSAGE)
    assert parent_started.wait(5)
    wait_until(
        lambda: any(event.type == "turn/start" for event in parent.session.events),
        label="parent turn started",
    )
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="research",
            prompt=prompt("research question"),
            parent=parent,
            delivery="caller",
        )
    )
    assert child_started.wait(5)
    outcome: dict[str, Any] = {}

    def waiter() -> None:
        try:
            outcome["result"] = activation.wait(timeout=10)
        except BaseException as error:  # noqa: BLE001
            outcome["error"] = error

    thread = threading.Thread(target=waiter, daemon=True)
    thread.start()
    wait_until(lambda: runtime.active_total() == 1, label="child active")
    at = time.monotonic()
    parent.cancel(AgentCancelCause("user"))
    thread.join(timeout=2)
    elapsed = time.monotonic() - at
    assert not thread.is_alive()
    assert elapsed < 2.0
    assert "error" not in outcome, outcome.get("error")
    result = outcome["result"]
    assert result.stop_reason == "aborted"
    parent.when_idle()
    wait_until(lambda: runtime.active_total() == 0, label="research slot released")
    assert notice_events(parent) == []


def test_activation_wait_cancel_disposes_child_and_releases_slot(tmp_path) -> None:
    runtime, adapter, persistence, _registry = make_env(tmp_path)
    parent, _ = make_root(runtime, persistence)
    started = threading.Event()
    adapter.add_any(blocking_script(started))
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="background",
            prompt=prompt(),
            parent=parent,
            delivery="caller",
        )
    )
    assert started.wait(5)
    cancel = CancelToken()
    outcome: dict[str, Any] = {}

    def waiter() -> None:
        outcome["result"] = activation.wait(timeout=10, cancel=cancel)

    thread = threading.Thread(target=waiter, daemon=True)
    thread.start()
    wait_until(lambda: runtime.active_total() == 1, label="child active")
    at = time.monotonic()
    cancel.cancel()
    thread.join(timeout=2)
    elapsed = time.monotonic() - at
    assert not thread.is_alive()
    assert elapsed < 2.0
    assert outcome["result"].stop_reason == "aborted"
    wait_until(lambda: runtime.active_total() == 0, label="slot released")


def test_cancel_descendants_cancels_children_and_suppresses_notice(tmp_path) -> None:
    runtime, adapter, persistence, _registry = make_env(tmp_path)
    parent, _ = make_root(runtime, persistence)
    parent_started = threading.Event()
    child_started = threading.Event()
    adapter.add("root", blocking_script(parent_started))
    adapter.add_any(blocking_script(child_started))
    parent.followup(USER_MESSAGE)
    assert parent_started.wait(5)
    wait_until(
        lambda: any(event.type == "turn/start" for event in parent.session.events),
        label="parent turn started",
    )
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="background",
            prompt=prompt(),
            parent=parent,
            delivery="parent",
        )
    )
    assert child_started.wait(5)
    assert runtime.cancel_descendants(parent) == 1
    assert activation.wait(timeout=5).stop_reason == "aborted"
    wait_until(lambda: runtime.active_total() == 0, label="slot released")
    assert parent.status == "running"
    assert notice_events(parent) == []
    parent.cancel(AgentCancelCause("user"))
    parent.when_idle()


def test_idle_wake_gate_queues_notice_without_bypassing_turn_start(tmp_path) -> None:
    runtime, adapter, persistence, _registry = make_env(
        tmp_path, allow_idle_wake=lambda _parent: False
    )
    parent, _ = make_root(runtime, persistence)
    adapter.add_any(text_script("child done"))
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="background",
            prompt=prompt(),
            parent=parent,
            delivery="parent",
        )
    )
    assert activation.wait(timeout=5).stop_reason == "completed"
    wait_until(lambda: len(parent.inbox.next_step) == 1, label="notice queued")
    assert parent.status == "idle"
    assert len(parent.inbox.next_step) == 1
    assert not notice_events(parent)
    assert not any(event.type == "turn/start" for event in parent.session.events)

    adapter.add("root", text_script("notice handled"))
    parent.followup(USER_MESSAGE)
    parent.when_idle()
    assert any(event.type == "turn/start" for event in parent.session.events)
    assert parent.inbox.next_step == ()
    assert notice_events(parent)


def test_subagent_runtime_global_limit_env_and_default(tmp_path, monkeypatch) -> None:
    from v1_08_helpers import RouterAdapter

    from bookfriend.harness.agent import AgentLoop
    from bookfriend.harness.llm import LlmRuntime
    from bookfriend.harness.session import JsonlSessionPersistence
    from bookfriend.harness.tools import ToolRegistry

    def build(dirname: str) -> SubagentRuntime:
        llm = LlmRuntime()
        llm.register_adapter(["p"], RouterAdapter())
        loop = AgentLoop(llm=llm, tool_registry=ToolRegistry())
        return SubagentRuntime(
            loop=loop,
            persistence=JsonlSessionPersistence(tmp_path / dirname),
        )

    monkeypatch.setenv("BOOKFRIEND_MAX_ACTIVE_SUBAGENTS", "7")
    configured = build("env-sessions")
    assert configured.max_active_total == 7
    assert configured.max_active_subagents == 8
    monkeypatch.delenv("BOOKFRIEND_MAX_ACTIVE_SUBAGENTS", raising=False)
    defaulted = build("default-sessions")
    assert defaulted.max_active_total == 64


def test_runtime_subagent_wiring_keeps_per_root_and_global_defaults(tmp_path) -> None:
    harness, _record, _adapter = make_runtime(tmp_path, [], None)
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        assert runtime._subagents is not None
        assert runtime._subagents.max_active_subagents == 4
        assert runtime._subagents.max_active_total == 64
    finally:
        harness.close()


def test_runtime_subagent_global_limit_env(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_MAX_ACTIVE_SUBAGENTS", "7")
    harness, _record, _adapter = make_runtime(tmp_path, [], None)
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        assert runtime._subagents is not None
        assert runtime._subagents.max_active_subagents == 4
        assert runtime._subagents.max_active_total == 7
    finally:
        harness.close()


class FakeOwner:
    def __init__(self, owner_id: str) -> None:
        self.id = owner_id
        self.session = None
        self.disposed = False


def gated_job_producer(gate: threading.Event):
    def run(_handle):
        done: Future[JobOutcome] = Future()

        def work() -> None:
            gate.wait(5)
            done.set_result(JobOutcome(status="completed"))

        threading.Thread(target=work, daemon=True).start()
        return JobRun(done=done, cancel=lambda _reason: gate.set())

    return run


def test_job_global_limit_across_owners() -> None:
    owners = {name: FakeOwner(name) for name in ("a", "b", "c")}
    registry = JobRegistry(
        agents=owners.get,
        max_concurrent_per_owner=2,
        max_concurrent_total=2,
    )
    detach = registry.attach_controller()
    gate = threading.Event()
    try:
        registry.start(
            JobSpec(kind="t", label="a1", owner="a", run=gated_job_producer(gate))
        )
        registry.start(
            JobSpec(kind="t", label="b1", owner="b", run=gated_job_producer(gate))
        )
        with pytest.raises(JobError) as caught:
            registry.start(
                JobSpec(
                    kind="t", label="c1", owner="c", run=gated_job_producer(gate)
                )
            )
        assert caught.value.code == "JOB_LIMIT_REACHED"
        assert "global" in str(caught.value)
        assert registry.capacity() == {
            "active": 2,
            "limit": 2,
            "perOwnerLimit": 2,
            "unownedLimit": 2,
        }
    finally:
        gate.set()
        detach()
        registry.dispose_all()


def test_job_unowned_and_owned_share_global_limit() -> None:
    owners = {name: FakeOwner(name) for name in ("a", "b")}
    registry = JobRegistry(
        agents=owners.get,
        max_concurrent_per_owner=5,
        max_concurrent_unowned=2,
        max_concurrent_total=3,
    )
    detach = registry.attach_controller()
    gate = threading.Event()
    try:
        registry.start(
            JobSpec(kind="t", label="u1", run=gated_job_producer(gate))
        )
        registry.start(
            JobSpec(kind="t", label="u2", run=gated_job_producer(gate))
        )
        registry.start(
            JobSpec(kind="t", label="o1", owner="a", run=gated_job_producer(gate))
        )
        with pytest.raises(JobError) as global_limit:
            registry.start(
                JobSpec(
                    kind="t", label="o2", owner="b", run=gated_job_producer(gate)
                )
            )
        assert global_limit.value.code == "JOB_LIMIT_REACHED"
        assert "global" in str(global_limit.value)
        assert registry.capacity()["unownedLimit"] == 2
        assert registry.capacity()["active"] == 3
    finally:
        gate.set()
        detach()
        registry.dispose_all()


def test_job_limits_defaults_and_env_override(monkeypatch) -> None:
    monkeypatch.delenv("BOOKFRIEND_JOB_GLOBAL_LIMIT", raising=False)
    registry = JobRegistry()
    capacity = registry.capacity()
    assert capacity["limit"] == DEFAULT_MAX_CONCURRENT_TOTAL == 64
    assert capacity["perOwnerLimit"] == 10
    assert capacity["unownedLimit"] == 10
    registry.dispose_all()

    monkeypatch.setenv("BOOKFRIEND_JOB_GLOBAL_LIMIT", "12")
    assert JobRegistry().capacity()["limit"] == 12

    monkeypatch.delenv("BOOKFRIEND_JOB_GLOBAL_LIMIT", raising=False)
    explicit = JobRegistry(max_concurrent_total=None)
    assert explicit.capacity()["limit"] is None
    explicit.dispose_all()


def test_runtime_job_registry_keeps_legacy_unowned_limit(tmp_path) -> None:
    harness, _record, _adapter = make_runtime(tmp_path, [], None)
    try:
        capacity = harness.jobs.capacity()
        assert capacity["limit"] == 64
        assert capacity["unownedLimit"] == 64
        assert capacity["perOwnerLimit"] >= 1
    finally:
        harness.close()


def test_runtime_job_env_limits(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOB_LIMIT", "7")
    monkeypatch.setenv("BOOKFRIEND_JOB_GLOBAL_LIMIT", "9")
    harness, _record, _adapter = make_runtime(tmp_path, [], None)
    try:
        capacity = harness.jobs.capacity()
        assert capacity["unownedLimit"] == 7
        assert capacity["limit"] == 9
    finally:
        harness.close()
