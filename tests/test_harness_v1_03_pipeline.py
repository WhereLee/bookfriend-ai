from __future__ import annotations

import threading
import time

import pytest

from bookfriend.harness.llm import TextBlock, ToolCallBlock, ToolResultMessage
from bookfriend.harness.llm.cancel import CancelToken
from bookfriend.harness.tools import (
    APPROVAL_CANCELLED,
    APPROVAL_REJECTED,
    APPROVAL_UNAVAILABLE,
    INVALID_ARGS,
    INVALID_TOOL_OUTPUT,
    TOOL_ABORTED,
    TOOL_ABORTED_BEFORE_DISPATCH,
    TOOL_DENIED,
    TOOL_ERROR,
    TOOL_TIMEOUT,
    UNKNOWN_TOOL,
    ApprovalRequest,
    GenericCallView,
    GenericResultView,
    PreToolDecision,
    ToolDefinition,
    ToolOutput,
    ToolPipeline,
    ToolRegistry,
    ToolResult,
    ToolRuntimeError,
)

from v1_03_helpers import make_tool


class Approval:
    def __init__(self, outcome: str):
        self.outcome = outcome
        self.requests: list[ApprovalRequest] = []

    def request(self, request: ApprovalRequest) -> str:
        self.requests.append(request)
        return self.outcome


def run(
    pipeline: ToolPipeline,
    call: ToolCallBlock,
    cancel: CancelToken | None = None,
) -> ToolResult:
    prepared = pipeline.prepare(call, cancel)
    if isinstance(prepared, ToolResult):
        return prepared
    return pipeline.dispatch(prepared, cancel)


def registry_with(tool: ToolDefinition) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(tool)
    return registry


def test_success_returns_canonical_value_content_and_message() -> None:
    pipeline = ToolPipeline(registry_with(make_tool()))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"ok"}'))
    assert not result.is_error
    assert result.error is None
    assert dict(result.value) == {"text": "ok"}
    assert result.content[0].text == '{"text": "ok"}'
    assert isinstance(result.call_view, GenericCallView)
    assert isinstance(result.result_view, GenericResultView)
    message = result.to_message()
    assert isinstance(message, ToolResultMessage)
    assert message.tool_call_id == "call-1"
    assert message.content == result.content


def test_invalid_arguments_do_not_execute_the_body() -> None:
    executed = []
    tool = make_tool(execute=lambda args, ctx: executed.append(args))
    pipeline = ToolPipeline(registry_with(tool))
    result = run(pipeline, ToolCallBlock("call-1", "echo", "{}"))
    assert result.error is not None
    assert result.error.code == INVALID_ARGS
    assert executed == []


def test_huge_integer_arguments_are_invalid_args() -> None:
    pipeline = ToolPipeline(registry_with(make_tool()))
    raw = '{"text": 1' + "0" * 5000 + "}"
    result = run(pipeline, ToolCallBlock("call-1", "echo", raw))
    assert result.error is not None
    assert result.error.code == INVALID_ARGS


def test_huge_integer_output_is_invalid_tool_output() -> None:
    tool = make_tool(execute=lambda _args, _ctx: {"text": 10**400})
    pipeline = ToolPipeline(registry_with(tool))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == INVALID_TOOL_OUTPUT


def test_bad_output_mapping_is_contained() -> None:
    class BadMapping(dict):
        def items(self):
            raise RuntimeError("bad items")

    tool = make_tool(execute=lambda _args, _ctx: BadMapping({"text": "ok"}))
    pipeline = ToolPipeline(registry_with(tool))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == INVALID_TOOL_OUTPUT


def test_exception_with_broken_str_is_contained() -> None:
    class BadError(Exception):
        def __str__(self):
            raise RuntimeError("no string")

    def fail(_args, _ctx):
        raise BadError

    pipeline = ToolPipeline(registry_with(make_tool(execute=fail)))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == TOOL_ERROR


def test_invalid_json_arguments_are_reported_as_invalid_args() -> None:
    pipeline = ToolPipeline(registry_with(make_tool()))
    result = run(pipeline, ToolCallBlock("call-1", "echo", "{not json"))
    assert result.error is not None
    assert result.error.code == INVALID_ARGS


def test_unknown_tool_is_structured() -> None:
    pipeline = ToolPipeline(ToolRegistry())
    result = run(pipeline, ToolCallBlock("call-1", "missing", "{}"))
    assert result.error is not None
    assert result.error.code == UNKNOWN_TOOL


def test_body_exception_is_structured() -> None:
    def fail(_args, _ctx):
        raise RuntimeError("boom")

    pipeline = ToolPipeline(registry_with(make_tool(execute=fail)))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == TOOL_ERROR
    assert result.error.message == "boom"


def test_invalid_output_is_structured() -> None:
    tool = make_tool(
        execute=lambda _args, _ctx: {"text": 42},
        output_schema={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    )
    pipeline = ToolPipeline(registry_with(tool))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == INVALID_TOOL_OUTPUT


def test_render_exception_is_structured() -> None:
    def render(_args, _value):
        raise ValueError("render failed")

    tool = make_tool(render=render)
    pipeline = ToolPipeline(registry_with(tool))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == INVALID_TOOL_OUTPUT


def test_render_exception_with_broken_str_is_contained() -> None:
    class BadError(Exception):
        def __str__(self):
            raise RuntimeError("no string")

    def render(_args, _value):
        raise BadError

    pipeline = ToolPipeline(registry_with(make_tool(render=render)))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == INVALID_TOOL_OUTPUT


def test_render_must_return_text_blocks() -> None:
    tool = make_tool(render=lambda _args, _value: ("not a block",))
    pipeline = ToolPipeline(registry_with(tool))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == INVALID_TOOL_OUTPUT


def test_body_timeout_error_is_a_tool_error_not_harness_timeout() -> None:
    def execute(_args, _ctx):
        raise TimeoutError("body deadline")

    pipeline = ToolPipeline(
        registry_with(make_tool(execute=execute, timeout_s=5))
    )
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == TOOL_ERROR
    assert result.error.message == "body deadline"


def test_caller_first_drain_preserves_late_body_error() -> None:
    cancel = CancelToken()

    def execute(_args, _ctx):
        time.sleep(0.2)
        raise RuntimeError("genuine late failure")

    pipeline = ToolPipeline(
        registry_with(make_tool(execute=execute, timeout_s=0.05))
    )
    timer = threading.Timer(0.01, cancel.cancel)
    timer.start()
    try:
        result = run(
            pipeline,
            ToolCallBlock("call-1", "echo", '{"text":"x"}'),
            cancel,
        )
    finally:
        timer.cancel()
    assert result.error is not None
    assert result.error.code == TOOL_ERROR
    assert result.error.message == "genuine late failure"


def test_hostile_message_strings_are_normalized() -> None:
    class HostileText(str):
        def __bool__(self):
            raise RuntimeError("bad bool")

        def __format__(self, spec):
            raise RuntimeError("bad format")

    class HostileError(Exception):
        def __str__(self):
            return HostileText("boom")

    def fail(_args, _ctx):
        raise HostileError

    pipeline = ToolPipeline(registry_with(make_tool(execute=fail)))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == TOOL_ERROR
    assert result.error.message == "boom"

    def render(_args, _value):
        raise HostileError

    render_pipeline = ToolPipeline(registry_with(make_tool(render=render)))
    rendered = run(
        render_pipeline,
        ToolCallBlock("call-2", "echo", '{"text":"x"}'),
    )
    assert rendered.error is not None
    assert rendered.error.code == INVALID_TOOL_OUTPUT


def test_approval_hostile_string_is_unavailable_not_an_escape() -> None:
    class BadHashStr(str):
        def __hash__(self):
            raise RuntimeError("bad hash")

    class HostileApproval:
        def request(self, _request):
            return BadHashStr("allow_once")

    pipeline = ToolPipeline(
        registry_with(make_tool()),
        approval=HostileApproval(),
        pre_execute=lambda _exec: PreToolDecision("ask"),
    )
    prepared = pipeline.prepare(
        ToolCallBlock("call-1", "echo", '{"text":"x"}')
    )
    assert isinstance(prepared, ToolResult)
    assert prepared.error is not None
    assert prepared.error.code == APPROVAL_UNAVAILABLE


def test_malformed_tool_runtime_error_hostile_strings_are_contained() -> None:
    class BadBoolStr(str):
        def __bool__(self):
            raise RuntimeError("bad bool")

    def execute(_args, _ctx):
        error = ToolRuntimeError("boom")
        error.name = BadBoolStr("X")
        error.code = BadBoolStr("Y")
        raise error

    pipeline = ToolPipeline(registry_with(make_tool(execute=execute)))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == TOOL_ERROR
    assert result.error.name == "ToolRuntimeError"


def test_caller_cancel_wins_over_later_timeout() -> None:
    cancel = CancelToken()

    def execute(_args, ctx):
        ctx.cancel.wait(0.2)
        return {"text": "late"}

    tool = make_tool(execute=execute, timeout_s=0.5)
    pipeline = ToolPipeline(registry_with(tool))
    timer = threading.Timer(0.01, cancel.cancel)
    timer.start()
    try:
        result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'), cancel)
    finally:
        timer.cancel()
    assert result.error is not None
    assert result.error.code == TOOL_ABORTED


def test_genuine_tool_error_after_cancel_is_preserved() -> None:
    cancel = CancelToken()

    def execute(_args, ctx):
        ctx.cancel.wait(0.2)
        raise RuntimeError("tool failed")

    tool = make_tool(execute=execute, timeout_s=0.5)
    pipeline = ToolPipeline(registry_with(tool))
    timer = threading.Timer(0.01, cancel.cancel)
    timer.start()
    try:
        result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'), cancel)
    finally:
        timer.cancel()
    assert result.error is not None
    assert result.error.code == TOOL_ERROR
    assert result.error.message == "tool failed"


def test_malformed_tool_runtime_error_is_contained() -> None:
    def execute(_args, _ctx):
        raise ToolRuntimeError("boom", code=123, name=123)

    pipeline = ToolPipeline(registry_with(make_tool(execute=execute)))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == TOOL_ERROR
    assert result.error.name == "ToolRuntimeError"


def test_timeout_first_body_error_is_timeout() -> None:
    def execute(_args, ctx):
        ctx.cancel.wait(0.2)
        raise RuntimeError("late after deadline")

    tool = make_tool(execute=execute, timeout_s=0.02)
    pipeline = ToolPipeline(registry_with(tool))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == TOOL_TIMEOUT


def test_render_timeout_beats_render_error() -> None:
    def render(_args, _value):
        time.sleep(0.05)
        raise RuntimeError("render failed after deadline")

    tool = make_tool(render=render, timeout_s=0.02)
    pipeline = ToolPipeline(registry_with(tool))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == TOOL_TIMEOUT


def test_post_presenter_timeout_is_reported() -> None:
    def present(_args, _result):
        time.sleep(0.05)
        return GenericResultView(title="late")

    tool = make_tool(present_result=present, timeout_s=0.02)
    pipeline = ToolPipeline(registry_with(tool))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == TOOL_TIMEOUT


def test_incomplete_tool_runtime_error_is_contained() -> None:
    class Incomplete(ToolRuntimeError):
        def __init__(self):
            Exception.__init__(self, "incomplete boom")

    def execute(_args, _ctx):
        raise Incomplete

    pipeline = ToolPipeline(registry_with(make_tool(execute=execute)))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == TOOL_ERROR
    assert result.error.message == "incomplete boom"
    assert result.error.name == "Incomplete"


def test_timeout_after_body_race_settles_once() -> None:
    post_calls: list[str] = []

    def present(_args, _result):
        time.sleep(0.15)
        return GenericResultView(title="late")

    def post(_execution, _result):
        post_calls.append("post")
        return None

    tool = make_tool(present_result=present, timeout_s=0.05)
    pipeline = ToolPipeline(registry_with(tool), post_execute=post)
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == TOOL_TIMEOUT
    assert post_calls == ["post"]


def test_uncooperative_body_is_not_waited_on_forever() -> None:
    release = threading.Event()

    def execute(_args, _ctx):
        release.wait(5.0)
        return {"text": "late"}

    tool = make_tool(execute=execute, timeout_s=0.02)
    pipeline = ToolPipeline(registry_with(tool))
    started = time.monotonic()
    try:
        result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    finally:
        release.set()
    elapsed = time.monotonic() - started
    assert result.error is not None
    assert result.error.code == TOOL_TIMEOUT
    assert elapsed < 1.0


def test_timeout_drains_cooperative_body_before_returning() -> None:
    finished = threading.Event()

    def execute(_args, ctx):
        ctx.cancel.wait(0.2)
        finished.set()
        return {"text": "late"}

    tool = make_tool(execute=execute, timeout_s=0.02)
    pipeline = ToolPipeline(registry_with(tool))
    started = time.monotonic()
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    elapsed = time.monotonic() - started
    assert result.error is not None
    assert result.error.code == TOOL_TIMEOUT
    assert finished.is_set()
    assert elapsed < 0.15


def test_prepare_cancel_and_pre_execute_deny() -> None:
    token = CancelToken()
    token.cancel()
    pipeline = ToolPipeline(registry_with(make_tool()))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'), token)
    assert result.error is not None
    assert result.error.code == TOOL_ABORTED_BEFORE_DISPATCH

    denied = ToolPipeline(
        registry_with(make_tool()),
        pre_execute=lambda _exec: PreToolDecision("deny", reason="not now"),
    )
    result = run(denied, ToolCallBlock("call-2", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == TOOL_DENIED
    assert result.error.message == "not now"


def test_pre_execute_cancel_aborts_before_dispatch() -> None:
    pipeline = ToolPipeline(
        registry_with(make_tool()),
        pre_execute=lambda _exec: PreToolDecision("cancel"),
    )
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == TOOL_ABORTED_BEFORE_DISPATCH


def test_presentation_meta_is_preserved() -> None:
    tool = ToolDefinition(
        name="echo",
        description="echo",
        parameters={"type": "object", "properties": {"text": {"type": "string"}}},
        output=ToolOutput(
            schema={"type": "object"},
            render=lambda _args, _value: (TextBlock("ok"),),
            presentation_meta=lambda _args, _value: {"card": "echo"},
        ),
        execute=lambda _args, _ctx: {"text": "ok"},
    )
    pipeline = ToolPipeline(registry_with(tool))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert not result.is_error
    assert dict(result.meta) == {"card": "echo"}


def test_unknown_pre_execute_decision_fails_closed() -> None:
    class Rogue:
        kind = "bogus"

    pipeline = ToolPipeline(
        registry_with(make_tool()),
        pre_execute=lambda _exec: Rogue(),
    )
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == TOOL_DENIED

    with pytest.raises(ValueError):
        PreToolDecision("bogus")


def test_invalid_pre_execute_fields_fail_closed() -> None:
    pipeline = ToolPipeline(
        registry_with(make_tool()),
        pre_execute=lambda _exec: PreToolDecision("deny", reason=1),
    )
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == TOOL_DENIED


def test_cyclic_output_is_invalid_tool_output() -> None:
    cyclic = []
    cyclic.append(cyclic)
    tool = make_tool(execute=lambda _args, _ctx: cyclic)
    pipeline = ToolPipeline(registry_with(tool))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == INVALID_TOOL_OUTPUT


def test_presentation_meta_failure_is_invalid_tool_output() -> None:
    def meta(_args, _value):
        raise RuntimeError("meta failed")

    tool = ToolDefinition(
        name="echo",
        description="echo",
        parameters={"type": "object", "properties": {"text": {"type": "string"}}},
        output=ToolOutput(
            schema={"type": "object"},
            render=lambda _args, _value: (TextBlock("ok"),),
            presentation_meta=meta,
        ),
        execute=lambda _args, _ctx: {"text": "ok"},
    )
    pipeline = ToolPipeline(registry_with(tool))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == INVALID_TOOL_OUTPUT


def test_approval_outcomes_are_fail_closed() -> None:
    tool = make_tool()
    pipeline = ToolPipeline(
        registry_with(tool),
        pre_execute=lambda _exec: PreToolDecision("ask", reason="danger"),
    )
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert result.error is not None
    assert result.error.code == APPROVAL_UNAVAILABLE

    allowed = ToolPipeline(
        registry_with(tool),
        approval=Approval("allow_once"),
        pre_execute=lambda _exec: PreToolDecision("ask", reason="danger"),
    )
    assert not run(allowed, ToolCallBlock("call-2", "echo", '{"text":"x"}')).is_error

    for outcome, code in (
        ("rejected", APPROVAL_REJECTED),
        ("cancelled", APPROVAL_CANCELLED),
        ("unavailable", APPROVAL_UNAVAILABLE),
    ):
        pipeline = ToolPipeline(
            registry_with(tool),
            approval=Approval(outcome),
            pre_execute=lambda _exec: PreToolDecision("ask"),
        )
        result = run(pipeline, ToolCallBlock("call-3", "echo", '{"text":"x"}'))
        assert result.error is not None
        assert result.error.code == code


def test_presentation_fallback_when_presenter_raises() -> None:
    def broken_call(_args):
        raise RuntimeError("no")

    def broken_result(_args, _result):
        raise RuntimeError("no")

    tool = make_tool(present_call=broken_call, present_result=broken_result)
    pipeline = ToolPipeline(registry_with(tool))
    result = run(pipeline, ToolCallBlock("call-1", "echo", '{"text":"x"}'))
    assert not result.is_error
    assert result.call_view is None
    assert result.result_view is None


def test_definition_requires_object_parameters_and_bounded_timeout() -> None:
    try:
        make_tool(parameters={"type": "string"})
    except Exception as error:
        assert "object" in str(error)
    else:
        raise AssertionError("non-object parameters must fail")

    try:
        make_tool(timeout_s=0)
    except Exception as error:
        assert "timeout" in str(error)
    else:
        raise AssertionError("non-positive timeout must fail")

    try:
        make_tool(timeout_s=10**400)
    except ValueError:
        pass
    else:
        raise AssertionError("huge timeout must fail")
