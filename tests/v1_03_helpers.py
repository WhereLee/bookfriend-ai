from __future__ import annotations

import json
from typing import Any, Callable, Mapping, Sequence

from bookfriend.harness.llm.types import TextBlock
from bookfriend.harness.tools import (
    GenericCallView,
    GenericResultView,
    ToolDefinition,
    ToolOutput,
    ToolResult,
)

DEFAULT_PARAMETERS = {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": ["text"],
    "additionalProperties": False,
}


def make_tool(
    name: str = "echo",
    execute: Callable[[Mapping[str, Any], Any], Any] | None = None,
    *,
    parameters: Mapping[str, Any] | None = None,
    output_schema: Mapping[str, Any] | None = None,
    render: Callable[[Mapping[str, Any], Any], Sequence[TextBlock]] | None = None,
    concurrency_safe: Callable[[Mapping[str, Any]], bool] | None = None,
    timeout_s: float | None = None,
    present_call: Callable[[Mapping[str, Any]], GenericCallView | None] | None = None,
    present_result: Callable[
        [Mapping[str, Any], ToolResult], GenericResultView | None
    ] | None = None,
) -> ToolDefinition:
    if execute is None:

        def execute(args, _ctx):
            return {"text": str(args.get("text", ""))}

    if render is None:

        def render(_args, value):
            return (TextBlock(json.dumps(value, ensure_ascii=False, sort_keys=True)),)

    if parameters is None:
        parameters = DEFAULT_PARAMETERS
    if output_schema is None:
        output_schema = {"type": "object"}
    if present_call is None:

        def present_call(args):
            return GenericCallView(f"{name}: {args.get('text', '')}")

    if present_result is None:

        def present_result(_args, _result):
            return GenericResultView(title=f"{name} done")
    return ToolDefinition(
        name=name,
        description=f"{name} tool",
        parameters=parameters,
        output=ToolOutput(
            schema=output_schema,
            render=render,
        ),
        execute=execute,
        timeout_s=timeout_s,
        concurrency_safe=concurrency_safe,
        present_call=present_call,
        present_result=present_result,
    )


def call(text: str = "ok", *, call_id: str = "call-1", name: str = "echo"):
    from bookfriend.harness.llm.types import ToolCallBlock

    return ToolCallBlock(call_id, name, json.dumps({"text": text}))
