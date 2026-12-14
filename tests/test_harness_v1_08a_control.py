from __future__ import annotations

import threading

import pytest

from bookfriend.harness.llm.cancel import CancelToken
from bookfriend.harness.tools import ToolRuntimeError

from v1_04_helpers import text_script, tool_script
from v1_08_helpers import gated_text, make_env, make_root, wait_until


def _user(text: str) -> dict:
    return {"id": f"m-{text}", "role": "user", "content": [{"type": "text", "text": text}]}


def test_delegate_tool_returns_immediately_and_parent_continues(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path, control_tools=True)
    parent, _handle = make_root(runtime, persistence)
    gate = threading.Event()
    adapter.add(
        "root",
        tool_script(
            "d1",
            "subagent",
            '{"description":"research","prompt":"study","name":"researcher"}',
        ),
        text_script("parent continued"),
        text_script("notice handled"),
    )
    adapter.add_any(gated_text(gate, "child result"))
    parent.followup(_user("go"))
    parent.when_idle()
    assert "parent continued" in str(parent.session.events)
    catalog = [
        event for event in parent.session.events if event.type == "subagent/catalog"
    ]
    assert len(catalog) == 1
    child_id = catalog[0].data["childId"]
    assert runtime.live_agent(child_id) is not None
    delegate_results = [
        event
        for event in parent.session.events
        if event.type == "tool/result"
        and event.data["message"]["toolCallId"] == "d1"
    ]
    assert delegate_results and "error" not in delegate_results[0].data
    assert "started subagent" in str(delegate_results[0].data["message"]["content"])
    gate.set()
    wait_until(lambda: runtime.live_agent(child_id) is None)
    wait_until(
        lambda: any(
            "researcher finished" in str(event.data)
            for event in parent.session.events
            if event.type == "user/message"
        )
    )


def test_interrupt_authority_matrix(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path, control_tools=True)
    parent, _handle = make_root(runtime, persistence)
    adapter.add(
        "root",
        tool_script("i1", "interrupt_agent", '{"agent":"sibling-a"}'),
        text_script("parent stopped a"),
        text_script("notice handled"),
    )
    from bookfriend.harness.subagent import SubagentActivationSpec

    gate_c = threading.Event()
    gate_b = threading.Event()
    gate_a = threading.Event()
    adapter.add_any(gated_text(gate_c, "c survived"))
    child_c = runtime.start_activation(
        SubagentActivationSpec(
            label="c", prompt=({"type": "text", "text": "c"},), parent=parent, name="sibling-c"
        )
    )
    wait_until(lambda: runtime.live_agent(child_c.child_id) is not None)
    adapter.add_any(gated_text(gate_b, "b survived"))
    child_b = runtime.start_activation(
        SubagentActivationSpec(
            label="b", prompt=({"type": "text", "text": "b"},), parent=parent, name="sibling-b"
        )
    )
    wait_until(lambda: runtime.live_agent(child_b.child_id) is not None)
    with pytest.raises(Exception) as sibling_interrupt:
        runtime.interrupt(
            child_c.child_id,
            {"kind": "ancestor", "agent": runtime.live_agent(child_b.child_id)},
        )
    assert getattr(sibling_interrupt.value, "code", None) == "UNAUTHORIZED"
    with pytest.raises(Exception) as self_interrupt:
        runtime.interrupt(
            child_c.child_id,
            {"kind": "ancestor", "agent": runtime.live_agent(child_c.child_id)},
        )
    assert getattr(self_interrupt.value, "code", None) == "UNAUTHORIZED"
    adapter.add_any(gated_text(gate_a, "a stopped"))
    child_a = runtime.start_activation(
        SubagentActivationSpec(
            label="a", prompt=({"type": "text", "text": "a"},), parent=parent, name="sibling-a"
        )
    )
    wait_until(lambda: runtime.live_agent(child_a.child_id) is not None)
    parent.followup(_user("stop a"))
    parent.when_idle()
    gate_b.set()
    gate_c.set()
    gate_a.set()
    assert child_a.wait(timeout=5).stop_reason == "aborted"
    interrupt_result = next(
        event
        for event in parent.session.events
        if event.type == "tool/result" and event.data["message"]["toolCallId"] == "i1"
    )
    assert "error" not in interrupt_result.data
    assert child_c.wait(timeout=5).stop_reason == "completed"
    child_b.wait(timeout=5)


def test_wait_for_input_timeout_and_new_input(tmp_path):
    runtime, _adapter, persistence, _registry = make_env(tmp_path)
    parent, _handle = make_root(runtime, persistence)
    import time

    started = time.monotonic()
    assert runtime.wait_for_input(parent, timeout_ms=100, root_call_id="w1") is True
    assert time.monotonic() - started >= 0.09

    def send_later() -> None:
        time.sleep(0.05)
        parent.inbox.append(
            "next-step",
            {"id": "wake-1", "role": "user", "content": [{"type": "text", "text": "hi"}]},
        )

    threading.Thread(target=send_later, daemon=True).start()
    assert runtime.wait_for_input(parent, timeout_ms=2000, root_call_id="w2") is False


def test_wait_tool_rejects_out_of_range_timeout(tmp_path):
    runtime, _adapter, persistence, registry = make_env(tmp_path, control_tools=True)
    parent, _handle = make_root(runtime, persistence)
    tool = registry.get("wait_agent")
    assert tool is not None
    context = type(
        "Context",
        (),
        {"agent": parent, "cancel": CancelToken(), "call_id": "c1"},
    )()
    with pytest.raises(ToolRuntimeError) as invalid:
        tool.execute({"timeout_ms": 5000}, context)
    assert invalid.value.code == "INVALID_ARGS"
