from __future__ import annotations

import json
import time
from pathlib import Path

from bookfriend.harness.context import PromptSection
from bookfriend.harness.domain import DomainPack, DomainPolicies
from bookfriend.harness.llm import (
    LlmRuntime,
    RetryPolicy,
    Route,
    RoutePlan,
    TextBlock,
)
from bookfriend.harness.tools import (
    ToolDefinition,
    ToolGuidance,
    ToolOutput,
)
from bookfriend.local.config import LocalSettings, ModelEndpoint
from bookfriend.local.runtime import LocalRuntime

from v1_04_helpers import ScriptedAdapter, text_script, tool_script


def _wait_idle(
    runtime: LocalRuntime,
    session_id: str,
    *,
    min_assistants: int = 1,
    timeout: float = 5.0,
) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        last = runtime.get_session(session_id)
        assistants = [
            message
            for message in last["messages"]
            if message.get("role") == "assistant"
        ]
        if last["status"] == "idle" and len(assistants) >= min_assistants:
            return last
        time.sleep(0.01)
    raise AssertionError(f"timed out: {last}")


def _wait_for(runtime: LocalRuntime, session_id: str, predicate) -> dict:
    deadline = time.monotonic() + 5.0
    last: dict = {}
    while time.monotonic() < deadline:
        last = runtime.get_session(session_id)
        if predicate(last):
            return last
        time.sleep(0.01)
    raise AssertionError(f"timed out: {last}")


def _tool(
    name: str,
    *,
    text: str | None = None,
    read_only: bool = True,
    guidance: ToolGuidance | None = None,
    calls: list[str] | None = None,
    delay_s: float = 0.0,
) -> ToolDefinition:
    def execute(args, _ctx):
        if calls is not None:
            calls.append(name)
        if delay_s:
            time.sleep(delay_s)
        return {"text": text if text is not None else f"{name}:{args['text']}"}

    def render(_args, value):
        return (TextBlock(value["text"]),)

    return ToolDefinition(
        name=name,
        description=f"{name} tool",
        parameters={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        },
        output=ToolOutput(
            schema={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
                "additionalProperties": False,
            },
            render=render,
        ),
        execute=execute,
        read_only=read_only,
        idempotent=read_only,
        guidance=guidance,
        concurrency_safe=lambda _args: True,
    )


def _runtime(
    tmp_path: Path,
    scripts: list[object],
    *,
    domains: tuple[DomainPack, ...] = (),
    **overrides,
) -> tuple[LocalRuntime, ScriptedAdapter]:
    adapter = ScriptedAdapter(
        scripts, policy=RetryPolicy(max_retries=0, timeout_max_retries=0)
    )
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    values = {
        "data_dir": tmp_path,
        "compact_enabled": False,
        "jobs_enabled": False,
        "subagents_enabled": False,
        "primary": ModelEndpoint(
            provider="p",
            model="m",
            base_url="http://test.invalid",
            api_key="test-key",
            context_window=200_000,
            max_output_tokens=1024,
            max_retries=0,
            timeout_max_retries=0,
        ),
    }
    values.update(overrides)
    runtime = LocalRuntime(
        LocalSettings(**values),
        llm=llm,
        route_plan=RoutePlan(routes=(Route("p", "m"),)),
        domains=domains,
    )
    return runtime, adapter


def test_local_domain_guidance_order_and_read_only_tool(tmp_path: Path) -> None:
    calls: list[str] = []
    alpha = _tool(
        "alpha",
        calls=calls,
        guidance=ToolGuidance(text="Use alpha for lookups.", order=5),
    )
    beta = _tool("beta", calls=calls)
    pack = DomainPack(
        id="demo",
        order=1,
        tools=(beta, alpha),
        prompt_sections=(
            PromptSection(
                name="demo-contract",
                text="DOMAIN CONTRACT: cite the source for every claim.",
                order=10,
            ),
        ),
        policies=DomainPolicies(tool_order=("alpha", "beta")),
    )
    runtime, adapter = _runtime(
        tmp_path,
        [
            tool_script("call-1", "alpha", json.dumps({"text": "hello"})),
            text_script("done"),
        ],
        domains=(pack,),
    )
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "use alpha")
        view = _wait_idle(runtime, session_id)
        assert calls == ["alpha"]
        first_request = adapter.calls[0]
        assert [schema.name for schema in first_request.tools] == [
            "alpha",
            "beta",
        ]
        system_text = "\n".join(
            "\n".join(
                block.text
                for block in message.content
                if getattr(block, "text", None)
            )
            for message in first_request.messages
        )
        assert "DOMAIN CONTRACT" in system_text
        assert "Use alpha for lookups." in system_text
        assert view["messages"][-1]["content"][0]["text"] == "done"
        events = runtime._states[session_id].handle.session.events
        call_event = next(event for event in events if event.type == "tool/call")
        assert call_event.data["sideEffects"] == {
            "readOnly": True,
            "idempotent": True,
            "destructive": False,
            "openWorld": False,
            "requiresApproval": False,
        }
        tool_result = next(
            event for event in events if event.type == "tool/result"
        )
        assert tool_result.data["message"]["content"][0]["text"] == (
            "alpha:hello"
        )
    finally:
        runtime.close()


def test_local_tool_output_budget_spills_full_output(tmp_path: Path) -> None:
    big = _tool("big", text="Z" * 5000)
    pack = DomainPack(id="big", tools=(big,))
    runtime, adapter = _runtime(
        tmp_path,
        [
            tool_script("call-big", "big", json.dumps({"text": "ignored"})),
            text_script("done"),
        ],
        domains=(pack,),
        tool_output_max_tokens=128,
    )
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "run big")
        view = _wait_idle(runtime, session_id)
        events = runtime._states[session_id].handle.session.events
        result_event = next(
            event for event in events if event.type == "tool/result"
        )
        data = result_event.data
        assert data["truncated"] is True
        assert data["originalTokens"] > 128
        assert data["omittedChars"] > 0
        spill_path = Path(data["spillPath"])
        assert spill_path.is_file()
        assert spill_path.parent == tmp_path / "artifacts"
        assert spill_path.read_text(encoding="utf-8") == "Z" * 5000
        text = data["message"]["content"][0]["text"]
        assert "tool output truncated" in text
        assert "full output:" in text
        assert len(text) < 5000
        assert view["messages"][-1]["content"][0]["text"] == "done"
        tool_messages = [
            message
            for message in adapter.calls[1].messages
            if message.role == "tool"
        ]
        assert len(tool_messages) == 1
        assert tool_messages[0].content[0].text == text
    finally:
        runtime.close()


def test_local_non_read_only_tool_requires_approval(tmp_path: Path) -> None:
    calls: list[str] = []
    writer = _tool("writer", read_only=False, calls=calls)
    pack = DomainPack(id="write", tools=(writer,))
    runtime, adapter = _runtime(
        tmp_path,
        [
            tool_script("call-w", "writer", json.dumps({"text": "x"})),
            text_script("done"),
        ],
        domains=(pack,),
    )
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "write something")
        pending = _wait_for(
            runtime,
            session_id,
            lambda item: bool(item["pendingApprovals"]),
        )
        approval = pending["pendingApprovals"][0]
        assert approval["toolName"] == "writer"
        assert approval["arguments"] == {"text": "x"}
        assert approval["sideEffects"]["readOnly"] is False
        assert calls == []
        assert runtime.resolve_approval(
            session_id, approval["id"], "reject"
        ) == {
            "resolved": True,
            "sessionId": session_id,
            "approvalId": approval["id"],
            "outcome": "rejected",
        }
        view = _wait_idle(runtime, session_id)
        assert calls == []
        assert view["messages"][-1]["content"][0]["text"] == "done"
        events = runtime._states[session_id].handle.session.events
        result_event = next(
            event for event in events if event.type == "tool/result"
        )
        assert result_event.data["message"]["isError"] is True
        assert result_event.data["error"]["code"] == "APPROVAL_REJECTED"
        assert len(adapter.calls) == 2
    finally:
        runtime.close()


def test_local_tool_output_budget_defaults_to_compaction_prune_budget(
    tmp_path: Path,
) -> None:
    pack = DomainPack(id="big", tools=(_tool("big"),))
    runtime, _adapter = _runtime(
        tmp_path,
        [],
        domains=(pack,),
        primary=ModelEndpoint(
            provider="p",
            model="m",
            base_url="http://test.invalid",
            api_key="test-key",
            context_window=8000,
            max_output_tokens=1024,
            max_retries=0,
            timeout_max_retries=0,
        ),
    )
    try:
        profile = runtime.effective_profile
        assert profile is not None
        assert runtime.tool_output_policy.max_tokens == profile.prune_budget_tokens
        assert runtime.tool_output_policy.spill_dir == tmp_path / "artifacts"
        assert runtime.tool_output_policy.max_tokens == min(
            1024, (8000 - 1024) // 8
        )
    finally:
        runtime.close()


def test_local_tool_default_timeout_is_configurable(tmp_path: Path) -> None:
    slow = _tool("slow", delay_s=0.2)
    pack = DomainPack(id="slow", tools=(slow,))
    runtime, _adapter = _runtime(
        tmp_path,
        [
            tool_script("call-slow", "slow", json.dumps({"text": "x"})),
            text_script("done"),
        ],
        domains=(pack,),
        tool_default_timeout_s=0.05,
    )
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "run slow")
        view = _wait_idle(runtime, session_id)
        assert view["messages"][-1]["content"][0]["text"] == "done"
        events = runtime._states[session_id].handle.session.events
        result_event = next(
            event for event in events if event.type == "tool/result"
        )
        assert result_event.data["message"]["isError"] is True
        assert result_event.data["error"]["code"] == "TOOL_TIMEOUT"
    finally:
        runtime.close()
