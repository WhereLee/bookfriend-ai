from __future__ import annotations
import time
from pathlib import Path
from bookfriend.harness.domain import DomainPack
from bookfriend.harness.llm import LlmRuntime, Route, RoutePlan, TextBlock, ToolCallBlock
from bookfriend.harness.tools import (
    APPROVAL_CANCELLED,
    APPROVAL_REJECTED,
    APPROVAL_UNAVAILABLE,
    INVALID_ARGS,
    INVALID_TOOL_OUTPUT,
    TOOL_DENIED,
    TOOL_ERROR,
    TOOL_TIMEOUT,
    UNKNOWN_TOOL,
    ApprovalRequest,
    PreToolDecision,
    ToolPipeline,
    ToolRegistry,
    ToolResult,
)
from bookfriend.local.runtime import LocalRuntime
from support.local import local_settings, model_endpoint, wait_view
from support.scripted import ScriptedAdapter, text_script, tool_script
from support.tools import call, make_tool

class Approval:
    def __init__(self, outcome: str) -> None:
        self.outcome = outcome
        self.requests: list[ApprovalRequest] = []
    def request(self, request: ApprovalRequest) -> str:
        self.requests.append(request)
        return self.outcome

def _registry(tool=None) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(tool or make_tool())
    return registry

def _run(pipeline: ToolPipeline, call_block: ToolCallBlock) -> ToolResult:
    prepared = pipeline.prepare(call_block)
    if isinstance(prepared, ToolResult):
        return prepared
    return pipeline.dispatch(prepared)

def test_invalid_arguments_unknown_tool_and_body_error_are_structured() -> None:
    executed: list[object] = []
    tool = make_tool("echo", execute=lambda args, _ctx: executed.append(args))
    pipeline = ToolPipeline(_registry(tool))
    missing = _run(pipeline, ToolCallBlock("c1", "echo", "{}"))
    assert missing.error is not None and missing.error.code == INVALID_ARGS
    huge = _run(pipeline, ToolCallBlock("c2", "echo", '{"text": 1' + "0" * 5000 + "}"))
    assert huge.error is not None and huge.error.code == INVALID_ARGS
    bad_json = _run(pipeline, ToolCallBlock("c3", "echo", "{not json"))
    assert bad_json.error is not None and bad_json.error.code == INVALID_ARGS
    assert executed == []
    unknown = _run(ToolPipeline(ToolRegistry()), ToolCallBlock("c4", "missing", "{}"))
    assert unknown.error is not None and unknown.error.code == UNKNOWN_TOOL
    failing = ToolPipeline(
        _registry(make_tool("echo", execute=lambda _args, _ctx: (_ for _ in ()).throw(RuntimeError("boom"))))
    )
    error = _run(failing, ToolCallBlock("c6", "echo", '{"text":"x"}'))
    assert error.error is not None and error.error.code == TOOL_ERROR and error.error.message == "boom"
    huge_output = ToolPipeline(
        _registry(make_tool("echo", execute=lambda _args, _ctx: {"text": 10**400}))
    )
    overflow = _run(huge_output, ToolCallBlock("c7", "echo", '{"text":"x"}'))
    assert overflow.error is not None and overflow.error.code == INVALID_TOOL_OUTPUT

def test_pre_execute_deny_and_tool_timeout_fail_closed() -> None:
    denied = _run(
        ToolPipeline(
            _registry(),
            pre_execute=lambda _exec: PreToolDecision("deny", reason="not now"),
        ),
        call("x"),
    )
    assert denied.error is not None and denied.error.code == TOOL_DENIED
    def slow(_args, _ctx):
        time.sleep(0.2)
        return {"text": "late"}
    timed_out = _run(
        ToolPipeline(_registry(make_tool("echo", execute=slow, timeout_s=0.02))),
        call("x"),
    )
    assert timed_out.error is not None and timed_out.error.code == TOOL_TIMEOUT

def test_approval_outcomes_are_fail_closed() -> None:
    tool = make_tool("echo")

    def ask(_exec):
        return PreToolDecision("ask", reason="danger")

    allowed = Approval("allow_once")
    pipeline = ToolPipeline(_registry(tool), approval=allowed, pre_execute=ask)
    result = _run(pipeline, call("ok", call_id="c1"))
    assert not result.is_error
    assert len(allowed.requests) == 1
    assert allowed.requests[0].tool_name == "echo"
    unavailable = _run(ToolPipeline(_registry(tool), pre_execute=ask), call("x", call_id="c2"))
    assert unavailable.error is not None and unavailable.error.code == APPROVAL_UNAVAILABLE
    for outcome, code in (
        ("rejected", APPROVAL_REJECTED),
        ("cancelled", APPROVAL_CANCELLED),
        ("unavailable", APPROVAL_UNAVAILABLE),
    ):
        outcome_pipeline = ToolPipeline(
            _registry(tool), approval=Approval(outcome), pre_execute=ask
        )
        denied = _run(outcome_pipeline, call("x", call_id=f"c-{outcome}"))
        assert denied.error is not None and denied.error.code == code

def test_local_tool_output_budget_spills_and_truncates(tmp_path: Path) -> None:
    big = make_tool(
        "big",
        execute=lambda _args, _ctx: {"text": "Z" * 5000},
        render=lambda _args, value: (TextBlock(value["text"]),),
        read_only=True,
        idempotent=True,
    )
    adapter = ScriptedAdapter(
        [tool_script("call-big", "big", '{"text":"ignored"}'), text_script("done")]
    )
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    settings = local_settings(
        tmp_path,
        primary=model_endpoint(),
        tool_output_max_tokens=128,
    )
    runtime = LocalRuntime(
        settings,
        llm=llm,
        route_plan=RoutePlan(routes=(Route("p", "m"),)),
        domains=(DomainPack(id="big", tools=(big,)),),
    )
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "run big")
        view = wait_view(
            runtime,
            session_id,
            lambda item: item["status"] == "idle"
            and any(message.get("role") == "assistant" for message in item["messages"]),
        )
        events = runtime._states[session_id].handle.session.events
        result_event = next(event for event in events if event.type == "tool/result")
        data = result_event.data
        assert data["truncated"] is True and data["originalTokens"] > 128 and data["omittedChars"] > 0
        spill_path = Path(data["spillPath"])
        assert spill_path.is_file() and spill_path.parent == tmp_path / "artifacts" / session_id
        assert spill_path.read_text(encoding="utf-8") == "Z" * 5000
        text = data["message"]["content"][0]["text"]
        assert "tool output truncated" in text and "full output:" in text
        assert len(text) < 5000
        assert view["messages"][-1]["content"][0]["text"] == "done"
    finally:
        runtime.close()
