from __future__ import annotations

from bookfriend.harness.agent import AgentOptions
from bookfriend.harness.api import HarnessSessionService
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


def test_tool_views_are_durable_and_reach_the_projection_api() -> None:
    registry = ToolRegistry()
    registry.register(make_tool("echo"))
    adapter = ScriptedAdapter(
        [
            tool_script("c1", "echo", '{"text":"x"}'),
            text_script("done"),
        ]
    )
    session = make_session()
    agent = make_loop(adapter, registry=registry).create(
        session, AgentOptions("p", "m")
    ).agent

    agent.followup(user_text("hi"))
    agent.when_idle()

    results = [event for event in session.events if event.type == "tool/result"]
    assert len(results) == 1
    data = results[0].data
    assert data["callView"]["card"] == "generic"
    assert data["callView"]["title"] == "echo: x"
    assert data["resultView"]["title"] == "echo done"

    service = HarnessSessionService()
    service.register(session)
    transcript = service.snapshot(session.id)["projections"]["transcript"]
    assert transcript["stateVersion"] == 2
    entries = [
        entry
        for entry in transcript["value"]["messages"]
        if entry["type"] == "tool/result"
    ]
    assert entries
    assert entries[-1]["callView"] == data["callView"]
    assert entries[-1]["resultView"] == data["resultView"]
    assert isinstance(data["callView"]["content"], list)
    assert isinstance(data["resultView"]["content"], list)
