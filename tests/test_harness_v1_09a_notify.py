from __future__ import annotations

import threading

from bookfriend.harness.jobs import (
    JobSpec,
    JobRegistry,
    JobsNotifier,
)
from bookfriend.harness.jobs.notify import (
    fit_completion_notice,
    inline_completion_notice,
    public_job,
    status_line,
)

from v1_09_helpers import (
    FakeAgent,
    gated_producer,
    instant_producer,
    user_message,
    wait_until,
)


def setup(agents):
    registry = JobRegistry(agents=agents)
    registry.attach_controller()
    notifier = JobsNotifier(registry, agents=agents)
    return registry, notifier


def start(registry, *, owner="root", **kwargs):
    return registry.start(
        JobSpec(kind="stats", label="count chapter 3", run=instant_producer(**kwargs), owner=owner)
    )


def test_idle_owner_is_woken_with_a_notice():
    agent = FakeAgent("root")
    def agents(sid):
        return agent if sid == "root" else None

    registry, notifier = setup(agents)
    job_id = start(registry, chunks=(("42 lines\n", None),), staged=True)
    wait_until(lambda: len(agent.followups) == 1)
    message = agent.followups[0]
    assert message["source"]["kind"] == "tool-jobs"
    assert message["source"]["form"] == "notice"
    assert job_id in message["content"][0]["text"]
    assert "Output:" in message["content"][0]["text"]
    assert notifier.take_pending(job_id) is not None


def test_busy_owner_is_injected():
    agent = FakeAgent("root", status="running")
    registry, _notifier = setup(lambda sid: agent if sid == "root" else None)
    start(registry)
    wait_until(lambda: len(agent.injects) == 1)
    assert agent.followups == []


def test_teardown_and_ownerless_settlements_skip_delivery():
    agent = FakeAgent("root")

    def agents(sid):
        return agent if sid == "root" else None

    registry, _notifier = setup(agents)
    gate = threading.Event()
    owned = registry.start(
        JobSpec(kind="t", label="x", run=gated_producer(gate), owner="root")
    )
    registry.dispose_owner(agent)
    unowned = registry.start(
        JobSpec(kind="t", label="x", run=instant_producer(), owner=None)
    )
    wait_until(lambda: registry.get(unowned).status == "completed")
    assert agent.followups == []
    assert agent.injects == []
    assert owned


def test_wake_budget_degrades_to_inject_and_resets_on_user_claim():
    agent = FakeAgent("root")
    registry = JobRegistry(agents=lambda sid: agent if sid == "root" else None)
    registry.attach_controller()
    notifier = JobsNotifier(
        registry,
        agents=lambda sid: agent if sid == "root" else None,
        max_consecutive_wakes=1,
    )
    notifier.watch_agent(agent)
    start(registry)
    wait_until(lambda: len(agent.followups) == 1)
    start(registry)
    wait_until(lambda: len(agent.injects) == 1)
    agent.inbox.append("next-turn", user_message("m-user", "new request"))
    agent.inbox.claim("next-turn", 1)
    agent.inbox.claim("next-turn", 1)
    start(registry)
    wait_until(lambda: len(agent.followups) == 2)


def test_model_kill_and_awaited_settlements_are_not_delivered():
    agent = FakeAgent("root")
    registry, notifier = setup(lambda sid: agent if sid == "root" else None)
    gate = threading.Event()
    killed = registry.start(
        JobSpec(kind="t", label="x", run=gated_producer(gate), owner="root")
    )
    notifier.note_model_kill(killed)
    registry.kill(killed, "root", "model asked")
    wait_until(lambda: registry.get(killed, "root").status == "killed")

    gate2 = threading.Event()
    awaited = registry.start(
        JobSpec(kind="t", label="x", run=gated_producer(gate2), owner="root")
    )
    result: list = []
    waiter = threading.Thread(
        target=lambda: result.append(registry.wait(awaited, 5000, "root"))
    )
    waiter.start()
    wait_until(lambda: bool(registry._store[awaited].waiters))
    gate2.set()
    waiter.join(timeout=5)
    assert result[0].status == "completed"
    wait_until(lambda: registry.get(awaited, "root").status == "completed")
    assert agent.followups == []
    assert agent.injects == []


def test_released_read_suppresses_then_delivers_when_uncommitted():
    agent = FakeAgent("root")
    registry, notifier = setup(lambda sid: agent if sid == "root" else None)
    gate = threading.Event()
    job_id = registry.start(
        JobSpec(kind="t", label="x", run=gated_producer(gate), owner="root")
    )
    release = notifier.begin_released_read(job_id)
    gate.set()
    wait_until(lambda: registry.get(job_id, "root").status == "completed")
    assert agent.followups == []
    release()
    wait_until(lambda: len(agent.followups) == 1)


def test_released_read_commit_consumes_settlement():
    agent = FakeAgent("root")
    registry, notifier = setup(lambda sid: agent if sid == "root" else None)
    gate = threading.Event()
    job_id = registry.start(
        JobSpec(kind="t", label="x", run=gated_producer(gate), owner="root")
    )
    release = notifier.begin_released_read(job_id)
    gate.set()
    wait_until(lambda: registry.get(job_id, "root").status == "completed")
    notifier.consume_released(job_id)
    release()
    assert agent.followups == []


def test_completion_text_fallbacks():
    snapshot = public_job(
        registry_view()
    )
    text = fit_completion_notice(snapshot)
    assert text.startswith(f"background job {snapshot['id']}")
    assert text.endswith("Read its output with job_output.")
    inline = inline_completion_notice(snapshot, "hello", 2048)
    assert inline is not None
    assert "Output:\nhello" in inline
    empty = inline_completion_notice(snapshot, "", 2048)
    assert empty is not None
    assert "No new output." in empty


def registry_view():
    registry = JobRegistry()
    registry.attach_controller()
    job_id = registry.start(
        JobSpec(kind="stats", label="count", run=instant_producer(), owner=None)
    )
    wait_until(lambda: registry.get(job_id).status == "completed")
    return registry.get(job_id)


def test_notice_message_shape_and_summary_bound():
    agent = FakeAgent("root")
    registry, _notifier = setup(lambda sid: agent if sid == "root" else None)
    start(registry)
    wait_until(lambda: len(agent.followups) == 1)
    message = agent.followups[0]
    assert message["role"] == "user"
    assert isinstance(message.get("id"), str) and message["id"]
    summary = message["source"]["summary"]
    assert "stats" in summary and "count chapter 3" in summary
    assert status_line({"status": "completed"}) == "[status: completed]"


def test_quiet_delivery_never_wakes():
    agent = FakeAgent("root")
    registry = JobRegistry(agents=lambda sid: agent if sid == "root" else None)
    registry.attach_controller()
    JobsNotifier(
        registry,
        agents=lambda sid: agent if sid == "root" else None,
        completion_delivery="quiet",
    )
    start(registry)
    wait_until(lambda: len(agent.injects) == 1)
    assert agent.followups == []


def test_awaited_settlement_is_not_suppressed_as_released_read():
    agent = FakeAgent("root")
    registry, notifier = setup(lambda sid: agent if sid == "root" else None)
    gate = threading.Event()
    job_id = registry.start(
        JobSpec(kind="t", label="x", run=gated_producer(gate), owner="root")
    )
    release = notifier.begin_released_read(job_id)
    result: list = []
    waiter = threading.Thread(
        target=lambda: result.append(registry.wait(job_id, 5000, "root"))
    )
    waiter.start()
    wait_until(lambda: bool(registry._store[job_id].waiters))
    gate.set()
    waiter.join(timeout=5)
    assert result[0].status == "completed"
    wait_until(lambda: registry.get(job_id, "root").status == "completed")
    assert agent.followups == [] and agent.injects == []
    release()
    assert agent.followups == [] and agent.injects == []


def test_notice_respects_producer_output_limit():
    agent = FakeAgent("root")
    registry = JobRegistry(agents=lambda sid: agent if sid == "root" else None)
    registry.attach_controller()
    JobsNotifier(
        registry,
        agents=lambda sid: agent if sid == "root" else None,
        inline_output_bytes=0,
    )
    registry.start(
        JobSpec(
            kind="stats",
            label="x" * 200,
            owner="root",
            output_limit_bytes=40,
            run=instant_producer(),
        )
    )
    wait_until(lambda: len(agent.followups) == 1)
    text = agent.followups[0]["content"][0]["text"]
    assert len(text.encode("utf-8")) <= 40
    assert "job_output" in text or "job_list" in text
