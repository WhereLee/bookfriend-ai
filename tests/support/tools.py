from __future__ import annotations

import json
from typing import Any, Callable, Mapping, Sequence

from bookfriend.harness.llm.types import TextBlock, ToolCallBlock
from bookfriend.harness.tools import (
    GenericCallView,
    GenericResultView,
    ToolDefinition,
    ToolOutput,
    ToolResult,
)


def make_tool(
    name: str = "echo",
    execute: Callable[[Mapping[str, Any], Any], Any] | None = None,
    *,
    parameters: Mapping[str, Any] | None = None,
    output_schema: Mapping[str, Any] | None = None,
    render: Callable[[Mapping[str, Any], Any], Sequence[TextBlock]] | None = None,
    timeout_s: float | None = None,
    present_call: Callable[[Mapping[str, Any]], GenericCallView | None] | None = None,
    present_result: Callable[
        [Mapping[str, Any], ToolResult], GenericResultView | None
    ]
    | None = None,
    read_only: bool = False,
    idempotent: bool = False,
    requires_approval: bool = False,
) -> ToolDefinition:
    def default_execute(args, _ctx):
        return {"text": str(args.get("text", ""))}

    def default_render(_args, value):
        return (TextBlock(json.dumps(value, ensure_ascii=False, sort_keys=True)),)

    def default_call(args):
        return GenericCallView(f"{name}: {args.get('text', '')}")

    def default_result(_args, _result):
        return GenericResultView(title=f"{name} done")

    return ToolDefinition(
        name=name,
        description=f"{name} tool",
        parameters=parameters
        or {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        },
        output=ToolOutput(schema=output_schema or {"type": "object"}, render=render or default_render),
        execute=execute or default_execute,
        timeout_s=timeout_s,
        present_call=present_call or default_call,
        present_result=present_result or default_result,
        read_only=read_only,
        idempotent=idempotent,
        requires_approval=requires_approval,
    )


def call(text: str = "ok", *, call_id: str = "call-1", name: str = "echo"):
    return ToolCallBlock(call_id, name, json.dumps({"text": text}))
