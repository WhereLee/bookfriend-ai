from __future__ import annotations

import threading

import pytest

from bookfriend.harness.llm.types import TextBlock
from bookfriend.harness.session.types import SessionEvent, SurfaceOp
from bookfriend.harness.subagent import SubagentActivationSpec, SubagentError
from bookfriend.harness.subagent.runtime import _tool_call_outcome
from bookfriend.harness.tools import ToolDefinition, ToolOutput

from v1_04_helpers import text_script, tool_script
from v1_08_helpers import (
    child_events,
    gated_text,
    make_env,
    make_root,
    wait_until,
)


def _user(message_id: str, text: str) -> dict:
    return {
        "id": message_id,
        "role": "user",
        "content": [{"type": "text", "text": text}],
    }


def _echo_tool() -> ToolDefinition:
    return ToolDefinition(
        name="echo_text",
        description="echo",
        parameters={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        },
        output=ToolOutput(
            schema={"type": "object"},
            render=lambda _args, _value: (TextBlock("echoed"),),
        ),
        execute=lambda args, _ctx: {"text": args.get("text", "")},
    )


def test_tool_using_child_reports_final_text_not_tool_call(tmp_path):
    runtime, adapter, persistence, registry = make_env(tmp_path)
    registry.register(_echo_tool())
    parent, _handle = make_root(runtime, persistence)
    adapter.add("root", text_script("notice handled"))
    adapter.add_any(
        tool_script("e1", "echo_text", '{"text":"lookup"}'),
        text_script("FINAL ANSWER"),
    )
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="tool user",
            prompt=({"type": "text", "text": "use a tool then answer"},),
            parent=parent,
            name="tool-user",
        )
    )
    result = activation.wait(timeout=5)
    assert result.stop_reason == "completed"
    assert result.output == ({"type": "text", "text": "FINAL ANSWER"},)
    end = [
        event
        for event in child_events(persistence, activation.child_id)
        if event.type == "subagent/end"
    ][-1]
    assert end.data["lastAssistantMessage"] == [
        {"type": "text", "text": "FINAL ANSWER"}
    ]
    wait_until(
        lambda: any(
            event.type == "user/message"
            and event.data.get("source", {}).get("kind") == "subagent-settled"
            and "FINAL ANSWER" in str(event.data.get("content"))
            for event in parent.session.events
        ),
        label="closing text in notice",
    )


def test_steer_admitted_while_running_survives_settlement(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path)
    parent, _handle = make_root(runtime, persistence)
    adapter.add("root", text_script("notice handled"))
    gate = threading.Event()
    adapter.add_any(gated_text(gate, "first turn"), text_script("second turn"))
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="steered",
            prompt=({"type": "text", "text": "work"},),
            parent=parent,
            name="steered-child",
        )
    )
    wait_until(
        lambda: any(
            event.type == "step/start"
            for event in child_events(persistence, activation.child_id)
        )
    )
    runtime.send_message(
        parent, "steered-child", ({"type": "text", "text": "keep going"},)
    )
    gate.set()
    result = activation.wait(timeout=5)
    assert result.stop_reason == "completed"
    assert result.output == ({"type": "text", "text": "second turn"},)
    events = child_events(persistence, activation.child_id)
    assert [
        event.data["reason"]["kind"]
        for event in events
        if event.type == "turn/end"
    ] == ["completed"]
    assistant_texts = [
        str(event.data["message"]["content"])
        for event in events
        if event.type == "assistant/message"
    ]
    assert any("first turn" in text for text in assistant_texts)
    assert any("second turn" in text for text in assistant_texts)
    def settled_notices():
        return [
            event
            for event in parent.session.events
            if event.type == "user/message"
            and event.data.get("source", {}).get("kind") == "subagent-settled"
        ]

    wait_until(lambda: len(settled_notices()) == 1)
    assert settled_notices()[0].data["source"]["stopReason"] == "completed"


def test_dispose_idle_completed_child_stays_completed(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path)
    parent, _handle = make_root(runtime, persistence)
    adapter.add("root", text_script("notice handled"))
    adapter.add_any(text_script("already done"))
    runtime._watch = lambda act: None
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="finished",
            prompt=({"type": "text", "text": "work"},),
            parent=parent,
            name="finished-child",
        )
    )
    wait_until(
        lambda: any(
            event.type == "turn/end"
            and event.data["reason"]["kind"] == "completed"
            for event in child_events(persistence, activation.child_id)
        )
    )
    activation.dispose()
    assert activation.wait(timeout=5).stop_reason == "completed"


def test_restored_tool_filter_keeps_empty_allow_list(tmp_path):
    runtime, adapter, persistence, registry = make_env(tmp_path)
    registry.register(_echo_tool())
    parent, _handle = make_root(runtime, persistence)
    adapter.add("root", text_script("notice handled"), text_script("notice handled 2"))
    captured: list = []

    def first(options):
        captured.append(options.tools)
        yield from text_script("first epoch")

    def second(options):
        captured.append(options.tools)
        yield from text_script("second epoch")

    adapter.add_any(first)
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="filtered",
            prompt=({"type": "text", "text": "work"},),
            parent=parent,
            name="filtered-child",
            tool_filter=(),
        )
    )
    activation.wait(timeout=5)
    adapter.add_any(second)
    runtime.send_message(
        parent, "filtered-child", ({"type": "text", "text": "again"},)
    )
    wait_until(lambda: len(captured) == 2)
    assert captured[0] is None or captured[0] == ()
    assert captured[1] is None or captured[1] == ()


def test_tool_call_outcome_uses_last_matching_result():
    def result(seq: int, is_error: bool) -> SessionEvent:
        message = {
            "role": "tool",
            "toolCallId": "c1",
            "content": [{"type": "text", "text": "x"}],
        }
        if is_error:
            message["isError"] = True
        return SessionEvent(
            seq=seq,
            time=seq,
            type="tool/result",
            surface_op=SurfaceOp("append"),
            data={
                "turn": 1,
                "step": 1,
                "message": message,
                **({"error": {"name": "E", "code": "X", "message": "x"}} if is_error else {}),
            },
        )

    assert _tool_call_outcome([result(0, False), result(1, True)], "c1") == "error"
    assert _tool_call_outcome([result(0, True), result(1, False)], "c1") == "success"
    assert _tool_call_outcome([result(0, False)], "other") is None


def test_interrupt_after_settlement_is_a_no_op(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path)
    parent, _handle = make_root(runtime, persistence)
    adapter.add("root", text_script("notice handled"))
    adapter.add_any(text_script("done"))
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="done",
            prompt=({"type": "text", "text": "work"},),
            parent=parent,
        )
    )
    activation.wait(timeout=5)
    runtime.interrupt(activation.child_id, {"kind": "user"})
    runtime.interrupt(activation.child_id, {"kind": "ancestor", "agent": parent})


def _notices(parent):
    return [
        event
        for event in parent.session.events
        if event.type == "user/message"
        and event.data.get("source", {}).get("kind") == "subagent-settled"
    ]


def test_send_to_sibling_clears_closing_text_omission(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path, control_tools=True)
    parent, _handle = make_root(runtime, persistence)
    adapter.add(
        "root",
        text_script("parent saw message"),
        text_script("parent saw notice"),
    )
    gate_b = threading.Event()
    adapter.add(
        "probe-b-child",
        gated_text(gate_b, "B done"),
        text_script("B after steer"),
    )
    sibling = runtime.start_activation(
        SubagentActivationSpec(
            label="sibling",
            prompt=({"type": "text", "text": "wait"},),
            parent=parent,
            name="probe-b",
            child_id="probe-b-child",
        )
    )
    adapter.add(
        "probe-a-child",
        tool_script("s1", "send_message", '{"agent":"lead","message":"first"}'),
        tool_script("s2", "send_message", '{"agent":"probe-b","message":"second"}'),
        text_script("FINAL ANSWER A"),
    )
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="reporter",
            prompt=({"type": "text", "text": "report"},),
            parent=parent,
            name="probe-a",
            child_id="probe-a-child",
        )
    )
    result = activation.wait(timeout=5)
    assert result.stop_reason == "completed"
    assert result.output == ({"type": "text", "text": "FINAL ANSWER A"},)
    wait_until(
        lambda: any(
            "FINAL ANSWER A" in str(event.data.get("content"))
            for event in _notices(parent)
        ),
        label="sibling-send keeps the closing text in the notice",
    )
    gate_b.set()
    assert sibling.wait(timeout=5).stop_reason == "completed"


def test_claimed_input_after_send_keeps_closing_text(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path, control_tools=True)
    parent, _handle = make_root(runtime, persistence)
    adapter.add(
        "root",
        text_script("parent heard question"),
        text_script("parent read notice"),
    )
    entered = threading.Event()
    gate = threading.Event()

    def pause(_options):
        entered.set()
        if not gate.wait(5):
            raise AssertionError("gate was not opened")
        yield from text_script("first answer")

    adapter.add(
        "probe-r-child",
        tool_script("r1", "send_message", '{"agent":"lead","message":"question"}'),
        pause,
        text_script("REPLY ANSWER"),
    )
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="correspondent",
            prompt=({"type": "text", "text": "report then answer"},),
            parent=parent,
            name="probe-r",
            child_id="probe-r-child",
        )
    )
    wait_until(entered.is_set, label="second attempt in flight")
    runtime.send_message(
        parent, "probe-r", ({"type": "text", "text": "follow-up"},)
    )
    gate.set()
    result = activation.wait(timeout=5)
    assert result.stop_reason == "completed"
    assert result.output == ({"type": "text", "text": "REPLY ANSWER"},)
    wait_until(
        lambda: any(
            "REPLY ANSWER" in str(event.data.get("content"))
            for event in _notices(parent)
        ),
        label="claimed input keeps the closing text in the notice",
    )


def test_unknown_agent_name_is_typed_error(tmp_path):
    runtime, _adapter, persistence, _registry = make_env(tmp_path)
    parent, _handle = make_root(runtime, persistence)
    with pytest.raises(SubagentError) as info:
        runtime.send_message(parent, "ghost", ({"type": "text", "text": "x"},))
    assert info.value.code == "AGENT_NAME_NOT_FOUND"


def _fake_session(events):
    class _Session:
        inherited_event_count = 0

        def __init__(self, rows):
            self.events = rows

    return _Session(events)


def test_descriptor_fold_is_strict(tmp_path):
    runtime, _adapter, _persistence, _registry = make_env(tmp_path)

    def descriptor(seq: int, data: dict) -> SessionEvent:
        return SessionEvent(
            seq=seq,
            time=seq,
            type="subagent/descriptor",
            data=data,
        )

    valid = {"version": 3, "mode": "continuable", "provider": "spawn", "label": "x"}
    older = descriptor(0, {**valid, "version": 2})
    unknown = descriptor(1, {**valid, "extra": True})
    for session in (_fake_session([older]), _fake_session([unknown])):
        with pytest.raises(SubagentError) as info:
            runtime._descriptor_of(session)
        assert info.value.code == "NOT_RESUMABLE"
    assert runtime._descriptor_of(_fake_session([descriptor(0, valid)])) == valid
    assert runtime._descriptor_of(_fake_session([])) is None


def test_send_while_settling_times_out_with_retryable_error(tmp_path, monkeypatch):
    from bookfriend.harness.subagent import runtime as runtime_module

    runtime, adapter, persistence, _registry = make_env(tmp_path)
    parent, _handle = make_root(runtime, persistence)
    adapter.add("root", text_script("notice handled"))
    adapter.add_any(text_script("settled"))
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="finished",
            prompt=({"type": "text", "text": "work"},),
            parent=parent,
        )
    )
    activation.wait(timeout=5)
    monkeypatch.setattr(runtime_module, "SETTLE_WAIT_SECONDS", 0.05)
    with runtime._lock:
        runtime._settling[activation.child_id] = threading.Event()
    try:
        with pytest.raises(SubagentError) as info:
            runtime.send_message(
                parent, activation.child_id, ({"type": "text", "text": "x"},)
            )
        assert info.value.code == "ACTIVATION_CLOSING"
        assert "retry" in info.value.message
    finally:
        with runtime._lock:
            runtime._settling.pop(activation.child_id, None)
