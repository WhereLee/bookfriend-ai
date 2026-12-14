from __future__ import annotations

import pytest

from bookfriend.harness.tools import (
    JsonSnapshotError,
    ToolSchemaError,
    assert_object_root,
    assert_supported_schema,
    freeze_json,
    parse_tool_arguments,
    snapshot_json,
    validate_schema_value,
)


def test_supported_schema_accepts_nested_objects_and_arrays() -> None:
    schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "limit": {"type": "integer"},
            "tags": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["query"],
        "additionalProperties": False,
    }
    assert_supported_schema(schema)
    assert validate_schema_value(schema, {"query": "x", "limit": 2, "tags": ["a"]}) == ()
    assert validate_schema_value(schema, {"query": "x", "limit": 2.5}) == (
        "value.limit must be integer",
    )
    assert validate_schema_value(schema, {"query": "x", "extra": 1}) == (
        "value.extra is not allowed",
    )
    assert validate_schema_value(schema, {}) == ("value.query is required",)


def test_one_of_requires_exactly_one_branch() -> None:
    schema = {
        "oneOf": [
            {"type": "string"},
            {"type": "integer"},
        ]
    }
    assert_supported_schema(schema)
    assert validate_schema_value(schema, "x") == ()
    assert validate_schema_value(schema, 2) == ()
    assert validate_schema_value(schema, True) == (
        "value must match exactly one oneOf branch (matched 0)",
    )


def test_enum_and_const_are_type_sensitive() -> None:
    schema = {"type": "integer", "enum": [1, 2]}
    assert_supported_schema(schema)
    assert validate_schema_value(schema, 1) == ()
    assert validate_schema_value(schema, True) == ("value must be integer",)
    assert validate_schema_value(schema, 3) == ("value is not in enum",)

    const = {"type": "null", "const": None}
    assert_supported_schema(const)
    assert validate_schema_value(const, None) == ()
    assert validate_schema_value(const, 0) == ("value must be null",)


def test_unsupported_or_misplaced_keywords_are_rejected() -> None:
    invalid = (
        {"type": "string", "pattern": "x"},
        {"properties": {"x": {"type": "string"}}},
        {"type": "object", "required": ["missing"]},
        {"type": "object", "items": {"type": "string"}},
        {"oneOf": [{"type": "string"}]},
        {"type": "string", "oneOf": [{"type": "string"}, {"type": "integer"}]},
        {"enum": [1, 2]},
        {"const": "x"},
        {"type": "object", "enum": ["x"]},
        {"type": "array", "const": 1},
        {"type": "integer", "enum": [1, 2], "const": 3},
        {"type": "string", "description": 123},
        {"type": "string", "title": 123},
        {"type": "string", "default": {1, 2}},
    )
    for schema in invalid:
        with pytest.raises(ToolSchemaError):
            assert_supported_schema(schema)


def test_object_root_is_required_for_tool_parameters() -> None:
    assert_object_root({"type": "object"})
    with pytest.raises(ToolSchemaError):
        assert_object_root({"type": "string"})


def test_snapshot_rejects_non_json_values_and_keys() -> None:
    assert snapshot_json({"a": [1, 2.5, None, True]}) == {
        "a": [1, 2.5, None, True]
    }
    with pytest.raises(JsonSnapshotError):
        snapshot_json({"a": {1, 2}})
    with pytest.raises(JsonSnapshotError):
        snapshot_json({1: "x"})
    with pytest.raises(JsonSnapshotError):
        snapshot_json(float("nan"))


def test_freeze_is_deep_and_read_only() -> None:
    frozen = freeze_json({"a": {"b": [1, 2]}})
    assert frozen["a"]["b"] == (1, 2)
    with pytest.raises(TypeError):
        frozen["a"] = {}
    with pytest.raises(TypeError):
        frozen |= {"c": 3}
    with pytest.raises(TypeError):
        frozen["a"]["c"] = 3
    with pytest.raises(TypeError):
        frozen.__init__({"replaced": True})
    assert frozen == {"a": {"b": (1, 2)}}


def test_cyclic_and_deep_values_are_rejected_without_recursion_error() -> None:
    cyclic = []
    cyclic.append(cyclic)
    with pytest.raises(JsonSnapshotError):
        snapshot_json(cyclic)

    deep = current = {}
    for _ in range(5000):
        child = {}
        current["child"] = child
        current = child
    try:
        snapshot_json(deep)
    except JsonSnapshotError:
        pass


def test_large_integers_and_negative_zero_are_not_finite_json_numbers() -> None:
    huge = 10**400
    assert validate_schema_value({"type": "number"}, huge) == (
        "value must be number",
    )
    with pytest.raises(JsonSnapshotError):
        snapshot_json(huge)
    with pytest.raises(JsonSnapshotError):
        snapshot_json(-0.0)
    with pytest.raises(ToolSchemaError):
        assert_supported_schema({"type": "number", "enum": [huge]})


def test_parse_tool_arguments_handles_long_integer_limit() -> None:
    raw = '{"text": 1' + "0" * 5000 + "}"
    assert parse_tool_arguments(raw) == raw


def test_parse_tool_arguments_preserves_invalid_json_text() -> None:
    assert parse_tool_arguments("") == {}
    assert parse_tool_arguments('{"text": "ok"}') == {"text": "ok"}
    assert parse_tool_arguments("{not json") == "{not json"
