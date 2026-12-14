from __future__ import annotations

import threading

from bookfriend.harness.session import SessionHeader
from bookfriend.harness.subagent import (
    SubagentActivationSpec,
    subagent_registry,
)
from bookfriend.harness.subagent.runtime import (
    DESCRIPTOR_VERSION,
    _completed_turn_prefix,
)

from v1_04_helpers import error_script, text_script, tool_script
from v1_08_helpers import gated_text, make_env, make_root, wait_until
from v1_08_helpers import child_events


def _user(message_id: str, text: str) -> dict:
    return {
        "id": message_id,
        "role": "user",
        "content": [{"type": "text", "text": text}],
    }


def test_fork_seeds_completed_parent_prefix(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path)
    parent, _handle = make_root(runtime, persistence)
    adapter.add("root", text_script("parent answer"), text_script("notice handled"))
    parent.followup(_user("m-parent", "parent question"))
    parent.when_idle()
    prefix = _completed_turn_prefix(parent.session)
    assert prefix and prefix[-1].type == "turn/end"

    captured: dict = {}

    def fork_script(options):
        captured["messages"] = options.messages
        yield from text_script("fork result")

    adapter.add_any(fork_script)
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="forked",
            prompt=({"type": "text", "text": "continue"},),
            parent=parent,
            provider="fork",
            name="forked-child",
        )
    )
    assert activation.wait(timeout=5).stop_reason == "completed"
    events = child_events(persistence, activation.child_id)
    assert events[: len(prefix)] == prefix
    end_seed = events[len(prefix)]
    assert end_seed.type == "session/end-seed"
    assert end_seed.data["inherited"] is True
    assert "parent question" in str(captured["messages"])

    read = persistence.open(activation.child_id, access="read")
    try:
        header = read.session.header
    finally:
        read.close()
    assert header.origin == "subagent"
    assert header.parent_session == "root"
    assert header.is_seeded is True
    assert header.delegation_depth == 1


def test_recovery_marks_orphaned_child_and_projection(tmp_path):
    runtime, _adapter, persistence, _registry = make_env(tmp_path)
    parent, _handle = make_root(runtime, persistence)
    created_at = 1234
    handle = persistence.create(
        SessionHeader(
            id="orphan-child",
            created_at=created_at,
            parent_session="root",
            origin="subagent",
            delegation_depth=1,
        )
    )
    session = handle.session
    session.append(
        "subagent/descriptor",
        {
            "version": DESCRIPTOR_VERSION,
            "mode": "continuable",
            "provider": "spawn",
            "label": "orphan",
        },
    )
    session.append(
        "subagent/start",
        {
            "runId": "run-orphan",
            "provider": "spawn",
            "parentSessionId": "root",
            "id": "orphan-child",
            "local": True,
        },
    )
    session.append("turn/start", {"turn": 1})
    session.flush()
    handle.close()
    parent.session.append(
        "subagent/catalog",
        {
            "version": 3,
            "childId": "orphan-child",
            "childCreatedAt": created_at,
            "mode": "continuable",
            "label": "orphan",
            "name": "lost-child",
        },
    )

    assert runtime.recover("root") == 1
    events = child_events(persistence, "orphan-child")
    end = events[-1]
    assert end.type == "subagent/end"
    assert end.data["runId"] == "run-orphan"
    assert end.data["stopReason"] == "aborted"
    assert "orphaned" in end.data["diagnostic"]
    assert any(
        event.type == "turn/end"
        and event.data["reason"]["kind"] == "interrupted"
        for event in events
    )
    assert runtime.recover("root") == 0

    registry = subagent_registry()
    read = persistence.open("orphan-child", access="read")
    try:
        views = registry.snapshot(read.session)
    finally:
        read.close()
    run = views["subagentRun"]
    assert run["runId"] == "run-orphan"
    assert run["status"] == "aborted"
    assert run["stopReason"] == "aborted"
    assert run["interrupted"] is True
    parent_views = registry.snapshot(parent.session)
    catalog = parent_views["subagentCatalog"]
    assert [child["name"] for child in catalog["children"]] == ["lost-child"]


def test_default_registry_unchanged():
    from bookfriend.harness.projection import default_registry

    keys = {projection.key for projection in default_registry().projections}
    assert "subagentCatalog" not in keys
    assert "subagentRun" not in keys
    subagent_keys = {
        projection.key for projection in subagent_registry().projections
    }
    assert {"subagentCatalog", "subagentRun"} <= subagent_keys


def test_c09_nonfiction_research_conformance(tmp_path):
    runtime, adapter, persistence, registry = make_env(tmp_path, control_tools=True)
    parent, _handle = make_root(runtime, persistence)
    (tmp_path / "book.txt").write_text("chapter 1 evidence\n", encoding="utf-8")
    blocked = threading.Event()
    entered = threading.Event()

    from bookfriend.harness.llm.types import TextBlock
    from bookfriend.harness.tools import ToolDefinition, ToolOutput

    def read_execute(args, _ctx):
        entered.set()
        assert blocked.wait(5)
        return {"text": (tmp_path / "book.txt").read_text(encoding="utf-8")}

    registry.register(
        ToolDefinition(
            name="read_book",
            description="read the book",
            parameters={
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
                "additionalProperties": False,
            },
            output=ToolOutput(
                schema={"type": "object"},
                render=lambda _args, _value: (TextBlock("read"),),
            ),
            execute=read_execute,
        )
    )
    adapter.add(
        "root",
        tool_script("r1", "read_book", '{"path":"book.txt"}'),
        text_script("parent kept working"),
        text_script("notice handled"),
        text_script("notice handled 2"),
        text_script("notice handled 3"),
    )

    gate_a = threading.Event()
    adapter.add_any(gated_text(gate_a, "research A: chapter 1 evidence"))
    child_a = runtime.start_activation(
        SubagentActivationSpec(
            label="read-only research A",
            prompt=({"type": "text", "text": "find evidence in chapter 1"},),
            parent=parent,
            name="evidence-a",
        )
    )
    gate_b = threading.Event()
    adapter.add_any(gated_text(gate_b, "research B"))
    child_b = runtime.start_activation(
        SubagentActivationSpec(
            label="read-only research B",
            prompt=({"type": "text", "text": "find counter-evidence"},),
            parent=parent,
            name="evidence-b",
        )
    )
    parent.followup(_user("m-c09", "answer with research"))
    assert entered.wait(5)
    from bookfriend.harness.agent.types import AgentCancelCause

    parent.cancel(AgentCancelCause("user"))
    blocked.set()
    parent.when_idle()
    assert runtime.live_agent(child_a.child_id) is not None
    assert runtime.live_agent(child_b.child_id) is not None
    gate_a.set()
    assert child_a.wait(timeout=5).stop_reason == "completed"
    runtime.interrupt(child_b.child_id, {"kind": "ancestor", "agent": parent})
    gate_b.set()
    assert child_b.wait(timeout=5).stop_reason == "aborted"
    def settled_notices():
        return [
            event
            for event in parent.session.events
            if event.type == "user/message"
            and event.data.get("source", {}).get("kind") == "subagent-settled"
        ]

    wait_until(lambda: len(settled_notices()) == 2)
    wait_until(lambda: parent.status == "idle")
    notices = settled_notices()
    reasons = {event.data["source"]["stopReason"] for event in notices}
    assert reasons == {"completed", "aborted"}
    parent_aborts = [
        event
        for event in parent.session.events
        if event.type == "turn/end" and event.data["reason"]["kind"] == "aborted"
    ]
    assert parent_aborts
    adapter.add_any(error_script())
    error_child = runtime.start_activation(
        SubagentActivationSpec(
            label="failing research",
            prompt=({"type": "text", "text": "fail"},),
            parent=parent,
        )
    )
    assert error_child.wait(timeout=5).stop_reason == "error"
