from __future__ import annotations

import threading

import pytest

from bookfriend.harness.subagent import (
    NameReservations,
    ROOT_AGENT_NAME,
    SubagentActivationSpec,
    SubagentError,
    is_agent_name,
)

from v1_08_helpers import (
    child_events,
    event_types,
    gated_text,
    make_env,
    make_root,
    wait_until,
)
from v1_04_helpers import text_script


def test_agent_name_rules():
    assert is_agent_name("agent-1")
    assert is_agent_name("a")
    assert not is_agent_name(ROOT_AGENT_NAME)
    assert not is_agent_name("Agent")
    assert not is_agent_name("-bad")
    assert not is_agent_name("a" * 33)
    assert not is_agent_name("bad_name")


def test_names_reserve_auto_and_duplicate():
    reservations = NameReservations()
    first, release_first = reservations.reserve("parent", set(), None)
    second, _ = reservations.reserve("parent", set(), None)
    assert (first, second) == ("agent-1", "agent-2")
    with pytest.raises(SubagentError) as duplicate:
        reservations.reserve("parent", set(), "agent-1")
    assert duplicate.value.code == "DUPLICATE_AGENT_NAME"
    release_first()
    reused, release_reused = reservations.reserve("parent", set(), "agent-1")
    assert reused == "agent-1"
    release_reused()
    with pytest.raises(SubagentError) as invalid:
        reservations.reserve("parent", set(), "lead")
    assert invalid.value.code == "INVALID_AGENT_NAME"


def test_spawn_settles_and_notifies_idle_parent(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path)
    parent, _handle = make_root(runtime, persistence)
    adapter.add("root", text_script("notice handled"))
    adapter.add_any(text_script("research done"))

    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="read-only research",
            prompt=({"type": "text", "text": "study the sources"},),
            parent=parent,
            name="researcher",
        )
    )
    assert activation.name == "researcher"
    assert activation.message_id
    result = activation.wait(timeout=15)
    assert result.stop_reason == "completed"
    assert result.output == ({"type": "text", "text": "research done"},)

    events = child_events(persistence, activation.child_id)
    types = event_types(events)
    assert types[0] == "subagent/descriptor"
    assert "subagent/start" in types
    assert types[-1] == "subagent/end"
    descriptor = events[0].data
    assert descriptor["mode"] == "continuable"
    assert descriptor["provider"] == "spawn"
    assert descriptor["label"] == "read-only research"
    start = next(event for event in events if event.type == "subagent/start")
    end = events[-1]
    assert start.data["runId"] == end.data["runId"] == activation.run_id
    assert end.data["stopReason"] == "completed"

    wait_until(lambda: any(event.type == "subagent/catalog" for event in parent.session.events))
    catalog = next(
        event for event in parent.session.events if event.type == "subagent/catalog"
    )
    assert catalog.data["name"] == "researcher"
    assert catalog.data["childId"] == activation.child_id

    wait_until(
        lambda: any(
            event.type == "user/message"
            and isinstance(event.data.get("source"), dict)
            and event.data["source"].get("kind") == "subagent-settled"
            for event in parent.session.events
        )
    )
    notice = next(
        event
        for event in parent.session.events
        if event.type == "user/message"
        and event.data.get("source", {}).get("kind") == "subagent-settled"
    )
    texts = [block["text"] for block in notice.data["content"]]
    assert any("Background subagent researcher finished" in text for text in texts)
    assert "Its closing message:" in texts
    assert "research done" in texts
    wait_until(lambda: any(event.type == "turn/start" for event in parent.session.events))


def test_parent_stays_busy_and_child_finishes_later(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path)
    parent, _handle = make_root(runtime, persistence)
    gate = threading.Event()
    adapter.add_any(gated_text(gate, "late result"))
    adapter.add("root", text_script("parent turn done"))

    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="slow research",
            prompt=({"type": "text", "text": "take your time"},),
            parent=parent,
            name="slowpoke",
        )
    )
    parent.followup(
        {"id": "m1", "role": "user", "content": [{"type": "text", "text": "hello"}]}
    )
    parent.when_idle()
    assert "parent turn done" in str(parent.session.events)
    adapter.add("root", text_script("notice handled"))
    gate.set()
    result = activation.wait(timeout=15)
    assert result.stop_reason == "completed"
    wait_until(
        lambda: any(
            event.type == "user/message"
            and event.data.get("source", {}).get("kind") == "subagent-settled"
            for event in parent.session.events
        )
    )


def test_duplicate_child_id_and_depth(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path, max_depth=1)
    parent, _handle = make_root(runtime, persistence)
    adapter.add("root", text_script("notice handled"), text_script("notice handled 2"))
    gate = threading.Event()
    adapter.add_any(gated_text(gate, "one"))
    first = runtime.start_activation(
        SubagentActivationSpec(
            label="first",
            prompt=({"type": "text", "text": "task"},),
            parent=parent,
            child_id="reserved-child",
        )
    )
    with pytest.raises(SubagentError) as duplicate:
        runtime.start_activation(
            SubagentActivationSpec(
                label="dup",
                prompt=({"type": "text", "text": "task"},),
                parent=parent,
                child_id="reserved-child",
            )
        )
    assert duplicate.value.code == "DUPLICATE_CHILD"
    child_agent = runtime.live_agent(first.child_id)
    assert child_agent is not None
    with pytest.raises(SubagentError) as depth:
        runtime.start_activation(
            SubagentActivationSpec(
                label="grandchild",
                prompt=({"type": "text", "text": "task"},),
                parent=child_agent,
            )
        )
    assert depth.value.code == "DEPTH_EXCEEDED"
    gate.set()
    first.wait(timeout=5)


def test_capacity_limit(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path, max_active=1)
    parent, _handle = make_root(runtime, persistence)
    adapter.add("root", text_script("notice handled"), text_script("notice handled 2"))
    gate = threading.Event()
    adapter.add_any(gated_text(gate, "one"))
    first = runtime.start_activation(
        SubagentActivationSpec(
            label="first",
            prompt=({"type": "text", "text": "task"},),
            parent=parent,
        )
    )
    with pytest.raises(SubagentError) as limit:
        runtime.start_activation(
            SubagentActivationSpec(
                label="second",
                prompt=({"type": "text", "text": "task"},),
                parent=parent,
            )
        )
    assert limit.value.code == "ACTIVATION_LIMIT_REACHED"
    gate.set()
    first.wait(timeout=5)
    second = runtime.start_activation(
        SubagentActivationSpec(
            label="second",
            prompt=({"type": "text", "text": "task"},),
            parent=parent,
        )
    )
    adapter.add_any(text_script("two"))
    assert second.wait(timeout=5).stop_reason == "completed"


def test_dispose_interrupts_child(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path)
    parent, _handle = make_root(runtime, persistence)
    adapter.add("root", text_script("notice handled"))
    gate = threading.Event()
    adapter.add_any(gated_text(gate, "never"))
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="cancel me",
            prompt=({"type": "text", "text": "task"},),
            parent=parent,
            name="cancelled-child",
        )
    )
    wait_until(
        lambda: any(
            event.type == "turn/start"
            for event in child_events(persistence, activation.child_id)
        )
    )
    activation.dispose()
    result = activation.wait(timeout=15)
    assert result.stop_reason == "aborted"
    events = child_events(persistence, activation.child_id)
    assert any(
        event.type == "turn/end"
        and event.data["reason"]["kind"] in {"interrupted", "aborted"}
        for event in events
    )
    assert events[-1].type == "subagent/end"
    assert events[-1].data["stopReason"] == "aborted"


def test_parent_turn_cancel_does_not_kill_child(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path)
    parent, _handle = make_root(runtime, persistence)
    adapter.add(
        "root",
        text_script("parent first"),
        text_script("notice handled"),
        text_script("notice handled 2"),
    )
    gate = threading.Event()
    adapter.add_any(gated_text(gate, "child survived"))
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="survivor",
            prompt=({"type": "text", "text": "task"},),
            parent=parent,
            name="survivor",
        )
    )
    parent.followup(
        {"id": "m-root", "role": "user", "content": [{"type": "text", "text": "hi"}]}
    )
    parent.when_idle()
    from bookfriend.harness.agent.types import AgentCancelCause

    parent.cancel(AgentCancelCause("user"))
    gate.set()
    result = activation.wait(timeout=15)
    assert result.stop_reason == "completed"
    assert runtime.live_agent(activation.child_id) is None
    adapter.add_any(text_script("second epoch"))
    message_id = runtime.send_message(
        parent, "survivor", ({"type": "text", "text": "follow up"},)
    )
    assert message_id
    wait_until(
        lambda: sum(
            1
            for event in child_events(persistence, activation.child_id)
            if event.type == "subagent/start"
        )
        == 2
    )
    wait_until(
        lambda: event_types(
            child_events(persistence, activation.child_id)
        ).count("subagent/end")
        == 2
    )
    events = child_events(persistence, activation.child_id)
    assert "second epoch" in str(events)
    wait_until(
        lambda: len(
            [
                event
                for event in parent.session.events
                if event.type == "user/message"
                and event.data.get("source", {}).get("kind")
                == "subagent-settled"
            ]
        )
        == 2,
        label="notice for the resumed epoch",
    )
