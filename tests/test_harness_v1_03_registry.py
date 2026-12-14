from __future__ import annotations

import pytest

from bookfriend.harness.tools import (
    ToolCompositionError,
    ToolRegistry,
)

from v1_03_helpers import make_tool


def test_register_get_remove_and_model_schemas() -> None:
    registry = ToolRegistry()
    tool = make_tool("echo")
    remove = registry.register(tool)
    assert registry.get("echo") is tool
    assert registry.get_all() == (tool,)
    schema = registry.model_schemas()[0]
    assert schema.name == "echo"
    assert schema.parameters["type"] == "object"
    assert schema.parameters["required"] == ["text"]
    assert not hasattr(schema, "execute")
    remove()
    remove()
    assert registry.get("echo") is None


def test_duplicate_names_and_self_include_fail() -> None:
    registry = ToolRegistry()
    registry.register(make_tool("echo"))
    with pytest.raises(ToolCompositionError):
        registry.register(make_tool("echo"))
    with pytest.raises(ToolCompositionError):
        registry.include(registry)


def test_include_is_live_and_remove_is_idempotent() -> None:
    source = ToolRegistry("source")
    target = ToolRegistry("target")
    remove_source = source.register(make_tool("echo"))
    remove_include = target.include(source)
    assert target.get("echo") is not None
    remove_source()
    assert target.get("echo") is None
    remove_include()
    remove_include()
    assert target.get_all() == ()


def test_duplicate_across_includes_fails_closed() -> None:
    left = ToolRegistry("left")
    right = ToolRegistry("right")
    left.register(make_tool("echo"))
    right.register(make_tool("echo"))
    target = ToolRegistry("target")
    target.include(left)
    target.include(right)
    with pytest.raises(ToolCompositionError):
        target.get_all()


def test_include_cycle_fails_closed() -> None:
    left = ToolRegistry("left")
    right = ToolRegistry("right")
    left.include(right)
    right.include(left)
    with pytest.raises(ToolCompositionError):
        left.get_all()
