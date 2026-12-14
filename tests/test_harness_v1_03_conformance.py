from __future__ import annotations

from bookfriend.harness.llm import ToolResultMessage, ToolSchema
from bookfriend.harness.tools import (
    ToolPipeline,
    ToolRegistry,
    execute_tool_batch,
)

from v1_03_helpers import call, make_tool


def test_registry_projects_model_schemas_without_host_fields() -> None:
    registry = ToolRegistry()
    registry.register(make_tool("alpha"))
    registry.register(make_tool("beta"))
    schemas = registry.model_schemas()
    assert [schema.name for schema in schemas] == ["alpha", "beta"]
    assert all(isinstance(schema, ToolSchema) for schema in schemas)
    assert all(not hasattr(schema, "execute") for schema in schemas)


def test_new_tool_needs_no_pipeline_or_batch_change() -> None:
    registry = ToolRegistry()
    registry.register(make_tool("first"))
    pipeline = ToolPipeline(registry)
    assert not execute_tool_batch([call("x", name="first")], pipeline).results[0].is_error

    registry.register(make_tool("second"))
    batch = execute_tool_batch(
        [call("x", name="first"), call("y", name="second")],
        pipeline,
    )
    assert [result.call.name for result in batch.results] == ["first", "second"]
    assert not any(result.is_error for result in batch.results)


def test_tool_results_enter_model_history() -> None:
    registry = ToolRegistry()
    registry.register(make_tool("echo"))
    pipeline = ToolPipeline(registry)
    result = execute_tool_batch([call("ok")], pipeline).results[0]
    message = result.to_message()
    assert isinstance(message, ToolResultMessage)
    assert message.tool_call_id == "call-1"
    assert message.is_error is False
    assert message.to_record()["role"] == "tool"
