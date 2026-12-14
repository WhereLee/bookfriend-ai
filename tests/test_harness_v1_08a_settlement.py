from __future__ import annotations

import threading

from bookfriend.harness.llm import FinishChunk, MaxTokens
from bookfriend.harness.subagent import SubagentActivationSpec
from bookfriend.harness.subagent.runtime import _stop_reason

from v1_04_helpers import error_script, text_script, tool_script
from v1_08_helpers import make_env, make_root, wait_until
from bookfriend.harness.tools import ToolDefinition, ToolOutput
from bookfriend.harness.llm.types import TextBlock


def _notice_texts(parent):
    wait_until(
        lambda: any(
            event.type == "user/message"
            and event.data.get("source", {}).get("kind") == "subagent-settled"
            for event in parent.session.events
        )
    )
    events = [
        event
        for event in parent.session.events
        if event.type == "user/message"
        and event.data.get("source", {}).get("kind") == "subagent-settled"
    ]
    assert len(events) == 1
    return [block["text"] for block in events[0].data["content"]], events[0]


def test_stop_reason_mapping_covers_every_dsh_kind():
    assert _stop_reason({"kind": "completed"}, cleared=False) == "completed"
    assert _stop_reason({"kind": "completed"}, cleared=True) == "aborted"
    assert _stop_reason(None, cleared=False) == "completed"
    assert _stop_reason(None, cleared=True) == "aborted"
    assert _stop_reason({"kind": "max-tokens"}, cleared=False) == "max-tokens"
    assert _stop_reason({"kind": "aborted"}, cleared=False) == "aborted"
    assert _stop_reason({"kind": "interrupted"}, cleared=False) == "aborted"
    assert _stop_reason({"kind": "error"}, cleared=False) == "error"
    assert _stop_reason({"kind": "blocked"}, cleared=False) == "refusal"
    assert _stop_reason({"kind": "forked"}, cleared=False) == "error"


def test_error_child_notifies_parent_without_polluting_it(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path)
    parent, _handle = make_root(runtime, persistence)
    adapter.add("root", text_script("notice handled"), text_script("after notice"))
    adapter.add_any(error_script())
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="failing child",
            prompt=({"type": "text", "text": "fail"},),
            parent=parent,
            name="failure",
        )
    )
    result = activation.wait(timeout=5)
    assert result.stop_reason == "error"
    texts, notice = _notice_texts(parent)
    assert any("failed before it finished" in text for text in texts)
    assert notice.data["source"]["stopReason"] == "error"
    wait_until(lambda: parent.status == "idle")
    assert all(
        event.type != "turn/end"
        or event.data["reason"]["kind"] == "completed"
        for event in parent.session.events
    )


def test_max_tokens_stop_reason(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path)
    parent, _handle = make_root(runtime, persistence)
    adapter.add("root", text_script("notice handled"))
    adapter.add_any([FinishChunk(MaxTokens())])
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="truncated",
            prompt=({"type": "text", "text": "write a lot"},),
            parent=parent,
        )
    )
    assert activation.wait(timeout=5).stop_reason == "max-tokens"
    texts, _notice = _notice_texts(parent)
    assert any("ran out of room" in text for text in texts)


def test_structured_output_capture_and_missing_capture(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path)
    parent, _handle = make_root(runtime, persistence)
    adapter.add("root", text_script("notice 1"), text_script("notice 2"))
    schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
        "required": ["answer"],
        "additionalProperties": False,
    }
    adapter.add_any(
        tool_script("c1", "structured_output", '{"answer":"42"}'),
        text_script("done"),
        text_script("plain answer"),
    )
    captured = runtime.start_activation(
        SubagentActivationSpec(
            label="structured",
            prompt=({"type": "text", "text": "answer"},),
            parent=parent,
            output_schema=schema,
        )
    )
    result = captured.wait(timeout=5)
    assert result.stop_reason == "completed"
    assert result.structured == {"answer": "42"}
    texts, _notice = _notice_texts(parent)
    assert any('Structured result: {"answer":"42"}' in text for text in texts)

    missing = runtime.start_activation(
        SubagentActivationSpec(
            label="missing structured",
            prompt=({"type": "text", "text": "answer"},),
            parent=parent,
            output_schema=schema,
        )
    )
    missing_result = missing.wait(timeout=5)
    assert missing_result.stop_reason == "error"
    assert "structured output was not captured" in (
        missing_result.diagnostic or ""
    )


def test_busy_parent_receives_notice_as_steer(tmp_path):
    runtime, adapter, persistence, registry = make_env(tmp_path)
    parent, _handle = make_root(runtime, persistence)
    gate = threading.Event()
    entered = threading.Event()

    def block_execute(_args, _ctx):
        entered.set()
        assert gate.wait(5)
        return {"text": "unblocked"}

    registry.register(
        ToolDefinition(
            name="block",
            description="block",
            parameters={"type": "object", "properties": {}, "additionalProperties": False},
            output=ToolOutput(
                schema={"type": "object"},
                render=lambda _args, _value: (TextBlock("ok"),),
            ),
            execute=block_execute,
        )
    )
    adapter.add("root", tool_script("b1", "block", "{}"), text_script("parent done"))
    adapter.add_any(text_script("child done"))
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="child",
            prompt=({"type": "text", "text": "work"},),
            parent=parent,
        )
    )
    parent.followup(
        {"id": "m-busy", "role": "user", "content": [{"type": "text", "text": "go"}]}
    )
    assert entered.wait(5)
    assert activation.wait(timeout=5).stop_reason == "completed"
    gate.set()
    parent.when_idle()
    texts, notice = _notice_texts(parent)
    assert any("Background subagent" in text for text in texts)
    turn_starts = [e for e in parent.session.events if e.type == "turn/start"]
    assert len(turn_starts) == 1
    notice_seq = notice.seq
    turn_end = [e for e in parent.session.events if e.type == "turn/end"][-1]
    assert notice_seq < turn_end.seq
    assert turn_end.data["reason"]["kind"] == "completed"


def test_child_message_to_parent_omits_closing_text(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path, control_tools=True)
    parent, _handle = make_root(runtime, persistence)
    adapter.add("root", text_script("notice handled"))
    adapter.add_any(
        tool_script(
            "s1",
            "send_message",
            '{"agent":"lead","message":"intermediate finding"}',
        ),
        text_script("final closing text"),
    )
    activation = runtime.start_activation(
        SubagentActivationSpec(
            label="chatty",
            prompt=({"type": "text", "text": "work"},),
            parent=parent,
            name="chatty",
        )
    )
    assert activation.wait(timeout=5).stop_reason == "completed"
    texts, notice = _notice_texts(parent)
    assert any("sent you a message just before finishing" in text for text in texts)
    assert "final closing text" not in " ".join(texts)
    relayed = [
        event
        for event in parent.session.events
        if event.type == "user/message"
        and event.data.get("source", {}).get("kind") == "agent-message"
    ]
    assert relayed
    assert "intermediate finding" in str(relayed[0].data["content"])
