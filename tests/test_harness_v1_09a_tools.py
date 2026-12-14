from __future__ import annotations

import threading
import time

import pytest

from bookfriend.harness.jobs import (
    JobOutcome,
    JobSpec,
    JobRegistry,
    JobsNotifier,
    register_job_tools,
)
from bookfriend.harness.llm.cancel import CancelToken
from bookfriend.harness.tools import ToolRegistry, ToolRunContext, ToolRuntimeError

from v1_09_helpers import (
    FakeAgent,
    gated_producer,
    instant_producer,
    user_message,
    wait_until,
)


def setup(*, inline_output_bytes=None):
    agent = FakeAgent("root")
    def agents(sid):
        return agent if sid == "root" else None

    registry = JobRegistry(agents=agents)
    registry.attach_controller()
    notifier = (
        JobsNotifier(registry, agents=agents)
        if inline_output_bytes is None
        else JobsNotifier(
            registry, agents=agents, inline_output_bytes=inline_output_bytes
        )
    )
    tools = ToolRegistry()
    register_job_tools(registry, tools, notifier=notifier)
    return agent, registry, notifier, tools


def run_tool(tools, name, arguments, agent, token=None):
    tool = tools.get(name)
    context = ToolRunContext(
        call_id="call-1",
        tool_name=name,
        arguments=arguments,
        cancel=token or CancelToken(),
        agent=agent,
    )
    return tool.execute(arguments, context)


def test_job_output_reads_delta_then_result_and_renders_status():
    agent, registry, notifier, tools = setup(inline_output_bytes=0)
    job_id = registry.start(
        JobSpec(
            kind="stats",
            label="count",
            run=instant_producer(
                chunks=(("one ", None), ("err\n", "stderr")),
                outcome=JobOutcome(status="completed", result="RESULT"),
                staged=True,
            ),
            owner="root",
        )
    )
    wait_until(lambda: registry.get(job_id, "root").status == "completed")
    notifier.take_pending(job_id)
    tool = tools.get("job_output")
    value = run_tool(tools, "job_output", {"job_id": job_id}, agent)
    assert "one " in value["text"]
    assert "[stderr]\nerr" in value["text"]
    assert "RESULT" in value["text"]
    text = tool.output.render({"job_id": job_id}, value)[0].text
    assert text.endswith("[status: completed]")
    second = run_tool(tools, "job_output", {"job_id": job_id}, agent)
    assert second["text"] == ""


def test_job_output_wait_timeout_returns_running_state():
    agent, registry, notifier, tools = setup()
    gate = threading.Event()
    job_id = registry.start(
        JobSpec(kind="t", label="x", run=gated_producer(gate), owner="root")
    )
    try:
        started = time.monotonic()
        value = run_tool(
            tools,
            "job_output",
            {"job_id": job_id, "wait": True, "timeout_ms": 50},
            agent,
        )
        assert value["job"]["status"] in ("running", "stopping")
        assert time.monotonic() - started < 2
    finally:
        gate.set()
        wait_until(lambda: registry.get(job_id, "root").status == "completed")


def test_user_steer_releases_wait_and_marks_detail():
    agent, registry, notifier, tools = setup()
    gate = threading.Event()
    job_id = registry.start(
        JobSpec(kind="t", label="x", run=gated_producer(gate), owner="root")
    )
    try:
        agent.inbox.append("next-step", user_message("m-steer", "hurry"))
        started = time.monotonic()
        value = run_tool(
            tools,
            "job_output",
            {"job_id": job_id, "wait": True, "timeout_ms": 5000},
            agent,
        )
        assert time.monotonic() - started < 2
        assert "user steered" in value["job"]["detail"]
        assert value["job"]["status"] in ("running", "stopping")
    finally:
        gate.set()
        wait_until(lambda: registry.get(job_id, "root").status == "completed")


def test_job_output_withdraws_pending_notice():
    agent, registry, notifier, tools = setup()
    job_id = registry.start(
        JobSpec(
            kind="stats",
            label="count",
            run=instant_producer(
                chunks=(("inline output\n", None),),
                outcome=JobOutcome(status="completed"),
                staged=True,
            ),
            owner="root",
        )
    )
    wait_until(lambda: len(agent.followups) == 1)
    notice_id = agent.followups[0]["id"]
    value = run_tool(tools, "job_output", {"job_id": job_id}, agent)
    assert notice_id not in [message["id"] for message in agent.inbox.next_turn]
    assert "inline output" in value["text"]


def test_job_list_and_kill_outcomes():
    agent, registry, notifier, tools = setup()
    job_id = registry.start(
        JobSpec(kind="stats", label="count chapter 3", run=instant_producer(), owner="root")
    )
    wait_until(lambda: registry.get(job_id, "root").status == "completed")
    listed = run_tool(tools, "job_list", {}, agent)
    assert listed[0]["id"] == job_id
    render = tools.get("job_list").output.render({}, listed)[0].text
    assert f"{job_id} [stats] completed — count chapter 3" == render
    already = run_tool(tools, "job_kill", {"job_id": job_id}, agent)
    assert already["outcome"] == "already-finished"
    notice_count = len(agent.followups) + len(agent.injects)

    gate = threading.Event()
    running = registry.start(
        JobSpec(kind="t", label="x", run=gated_producer(gate), owner="root")
    )
    requested = run_tool(
        tools, "job_kill", {"job_id": running, "reason": "not needed"}, agent
    )
    assert requested["outcome"] == "cancellation-requested"
    wait_until(lambda: registry.get(running, "root").status == "killed")
    assert len(agent.followups) + len(agent.injects) == notice_count


def test_foreign_and_invalid_arguments():
    agent, registry, _notifier, tools = setup()
    other = FakeAgent("other")
    gate = threading.Event()
    job_id = registry.start(
        JobSpec(kind="t", label="x", run=gated_producer(gate), owner="root")
    )
    try:
        with pytest.raises(ToolRuntimeError) as caught:
            run_tool(tools, "job_output", {"job_id": job_id}, other)
        assert caught.value.code == "JOB_FOREIGN_SESSION"
        with pytest.raises(ToolRuntimeError) as caught:
            run_tool(tools, "job_output", {"job_id": ""}, agent)
        assert caught.value.code == "INVALID_ARGS"
        with pytest.raises(ToolRuntimeError) as caught:
            run_tool(
                tools,
                "job_output",
                {"job_id": job_id, "wait": True, "timeout_ms": -1},
                agent,
            )
        assert caught.value.code == "INVALID_ARGS"
    finally:
        gate.set()
        wait_until(lambda: registry.get(job_id, "root").status == "completed")


def test_missing_agent_context_is_rejected():
    _agent, registry, _notifier, tools = setup()
    job_id = registry.start(
        JobSpec(kind="t", label="x", run=instant_producer(), owner=None)
    )
    wait_until(lambda: registry.get(job_id).status == "completed")
    with pytest.raises(ToolRuntimeError) as caught:
        run_tool(tools, "job_list", {}, None)
    assert caught.value.code == "TOOL_ERROR"
