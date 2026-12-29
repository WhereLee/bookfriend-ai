
from __future__ import annotations

import json
import math
from typing import Any, Mapping

from .errors import JsonSnapshotError, ToolSchemaError


def _safe_exception_message(error: BaseException) -> str:
    try:
        text = str(error)
    except Exception:
        return type(error).__name__
    if type(text) is str:
        return text or type(error).__name__
    if isinstance(text, str):
        return str.__str__(text) or type(error).__name__
    return type(error).__name__


class FrozenDict(dict):

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        if getattr(self, "_frozen_initialized", False):
            raise TypeError("frozen tool JSON value is read-only")
        dict.__init__(self, *args, **kwargs)
        object.__setattr__(self, "_frozen_initialized", True)

    def _readonly(self, *args: Any, **kwargs: Any) -> None:
        raise TypeError("frozen tool JSON value is read-only")

    __setitem__ = _readonly
    __delitem__ = _readonly
    __ior__ = _readonly
    clear = _readonly
    pop = _readonly
    popitem = _readonly
    setdefault = _readonly
    update = _readonly

_SCHEMA_TYPES = {
    "object",
    "array",
    "string",
    "number",
    "integer",
    "boolean",
    "null",
}
_SCALAR_TYPES = {"string", "number", "integer", "boolean", "null"}
_CONSTRAINT_KEYWORDS = {
    "type",
    "oneOf",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "enum",
    "const",
}
_ANNOTATION_KEYWORDS = {"description", "title", "default", "examples"}
_ONE_OF_SIBLING_KEYWORDS = {
    "properties",
    "required",
    "additionalProperties",
    "items",
    "enum",
    "const",
}


def assert_supported_schema(schema: Any, *, path: str = "schema") -> None:

    violations: list[str] = []
    try:
        _check_schema(schema, path, violations, set())
    except RecursionError:
        violations.append(f"{path} is too deeply nested")
    if violations:
        raise ToolSchemaError(violations)


def assert_object_root(schema: Mapping[str, Any], *, path: str = "schema") -> None:
    if schema.get("type") != "object":
        raise ToolSchemaError((f"{path}.type must be 'object'",))


def parse_tool_arguments(raw: str) -> Any:

    if not isinstance(raw, str):
        raise JsonSnapshotError("tool arguments must be a JSON string")
    if raw == "":
        return {}
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        return raw


def snapshot_json(value: Any, *, path: str = "value") -> Any:

    try:
        _assert_lossless_json(value, path)
    except JsonSnapshotError:
        raise
    except Exception as exc:
        raise JsonSnapshotError(
            f"{path} is not lossless JSON: {_safe_exception_message(exc)}"
        ) from exc
    try:
        text = json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise JsonSnapshotError(
            f"{path} is not lossless JSON: {_safe_exception_message(exc)}"
        ) from exc
    try:
        return json.loads(text)
    except RecursionError as exc:
        raise JsonSnapshotError(f"{path} is too deeply nested") from exc


def freeze_json(value: Any) -> Any:

    if isinstance(value, Mapping):
        return FrozenDict({str(key): freeze_json(item) for key, item in value.items()})
    if isinstance(value, list | tuple):
        return tuple(freeze_json(item) for item in value)
    return value


def validate_schema_value(
    schema: Mapping[str, Any],
    value: Any,
    *,
    path: str = "value",
) -> tuple[str, ...]:

    violations: list[str] = []
    _validate_value(schema, value, path, violations)
    return tuple(violations)


def _check_schema(
    node: Any,
    path: str,
    violations: list[str],
    seen: set[int],
) -> None:
    if not isinstance(node, Mapping):
        violations.append(f"{path} must be a schema object")
        return
    identity = id(node)
    if identity in seen:
        violations.append(f"{path} is circular")
        return
    seen.add(identity)
    try:
        for key in node:
            if not isinstance(key, str):
                violations.append(f"{path} keys must be strings")
            elif key not in _CONSTRAINT_KEYWORDS and key not in _ANNOTATION_KEYWORDS:
                violations.append(f"{path}.{key} is not supported")

        for keyword in ("description", "title"):
            if keyword in node and not isinstance(node[keyword], str):
                violations.append(f"{path}.{keyword} must be a string")
        for keyword in ("default", "examples"):
            if keyword in node:
                try:
                    _assert_lossless_json(node[keyword], f"{path}.{keyword}")
                except JsonSnapshotError:
                    violations.append(
                        f"{path}.{keyword} annotation must be lossless JSON"
                    )

        has_type = "type" in node
        has_one_of = "oneOf" in node
        if has_type and has_one_of:
            violations.append(f"{path} cannot declare both type and oneOf")
            return
        if not has_type and not has_one_of:
            for key in _CONSTRAINT_KEYWORDS - {"type", "oneOf"}:
                if key in node:
                    violations.append(f"{path}.{key} requires type or oneOf")
            return

        if has_one_of:
            one_of = node["oneOf"]
            if not isinstance(one_of, list | tuple) or len(one_of) < 2:
                violations.append(f"{path}.oneOf must contain at least two schemas")
            else:
                for index, branch in enumerate(one_of):
                    _check_schema(branch, f"{path}.oneOf[{index}]", violations, seen)
            for key in _ONE_OF_SIBLING_KEYWORDS:
                if key in node:
                    violations.append(f"{path}.{key} is not supported beside oneOf")
            return

        node_type = node["type"]
        if not isinstance(node_type, str) or node_type not in _SCHEMA_TYPES:
            violations.append(f"{path}.type is not a supported single type")
            return

        allowed_for = {
            "properties": {"object"},
            "required": {"object"},
            "additionalProperties": {"object"},
            "items": {"array"},
            "enum": _SCALAR_TYPES,
            "const": _SCALAR_TYPES,
        }
        for key, allowed in allowed_for.items():
            if key in node and node_type not in allowed:
                violations.append(
                    f'{path}.{key} is not supported on type "{node_type}"'
                )

        if node_type == "object":
            _check_object_schema(node, path, violations, seen)
        elif node_type == "array":
            if "items" in node:
                _check_schema(node["items"], f"{path}.items", violations, seen)
        else:
            enum = node.get("enum")
            enum_valid = False
            if "enum" in node:
                if not isinstance(enum, list | tuple) or not enum:
                    violations.append(f"{path}.enum must be a non-empty array")
                else:
                    enum_valid = True
                    for index, item in enumerate(enum):
                        if not _is_scalar(item) or not _matches_type(node_type, item):
                            violations.append(
                                f"{path}.enum[{index}] must be a {node_type} value"
                            )
                            enum_valid = False
            if "const" in node:
                const = node["const"]
                if not _is_scalar(const) or not _matches_type(node_type, const):
                    violations.append(f"{path}.const must be a {node_type} value")
                elif enum_valid and not any(_json_equal(const, item) for item in enum):
                    violations.append(
                        f"{path}.const must be one of {path}.enum when both are declared"
                    )
    finally:
        seen.discard(identity)


def _validate_value(
    schema: Mapping[str, Any],
    value: Any,
    path: str,
    violations: list[str],
) -> None:
    if not isinstance(schema, Mapping):
        violations.append(f"{path}: schema is not an object")
        return

    node_type = schema.get("type")
    if node_type is not None:
        if not _matches_type(node_type, value):
            violations.append(f"{path} must be {node_type}")
            return

    one_of = schema.get("oneOf")
    if one_of is not None:
        matches = 0
        for index, branch in enumerate(one_of):
            branch_violations: list[str] = []
            _validate_value(branch, value, f"{path}.oneOf[{index}]", branch_violations)
            if not branch_violations:
                matches += 1
        if matches != 1:
            violations.append(
                f"{path} must match exactly one oneOf branch (matched {matches})"
            )

    if node_type == "object":
        if not isinstance(value, Mapping):
            return
        properties = schema.get("properties")
        declared = properties if isinstance(properties, Mapping) else {}
        required = schema.get("required")
        if isinstance(required, list | tuple):
            for name in required:
                if name not in value:
                    violations.append(f'{path}.{name} is required')
        for name, child in declared.items():
            if name in value:
                _validate_value(child, value[name], f"{path}.{name}", violations)
        if schema.get("additionalProperties") is False:
            for name in value:
                if name not in declared:
                    violations.append(f"{path}.{name} is not allowed")

    if node_type == "array" and isinstance(value, list | tuple):
        items = schema.get("items")
        if isinstance(items, Mapping):
            for index, item in enumerate(value):
                _validate_value(items, item, f"{path}[{index}]", violations)

    if "enum" in schema and not any(
        _json_equal(value, candidate) for candidate in schema["enum"]
    ):
        violations.append(f"{path} is not in enum")

    if "const" in schema and not _json_equal(value, schema["const"]):
        violations.append(f"{path} must equal const")


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    if isinstance(value, float):
        if not math.isfinite(value):
            return False
        if value == 0.0 and math.copysign(1.0, value) < 0:
            return False
        return True
    try:
        converted = float(value)
    except (OverflowError, ValueError):
        return False
    return math.isfinite(converted)


def _matches_type(node_type: Any, value: Any) -> bool:
    if node_type == "object":
        return isinstance(value, Mapping)
    if node_type == "array":
        return isinstance(value, list | tuple)
    if node_type == "string":
        return isinstance(value, str)
    if node_type == "number":
        return _is_finite_number(value)
    if node_type == "integer":
        return _is_finite_number(value) and (
            isinstance(value, int) or float(value).is_integer()
        )
    if node_type == "boolean":
        return isinstance(value, bool)
    if node_type == "null":
        return value is None
    return False


def _is_scalar(value: Any) -> bool:
    if value is None or isinstance(value, str | bool):
        return True
    if isinstance(value, int | float):
        return _is_finite_number(value)
    return False


def _json_equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, int | float) and isinstance(right, int | float):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        return set(left) == set(right) and all(
            _json_equal(left[key], right[key]) for key in left
        )
    if isinstance(left, list | tuple) and isinstance(right, list | tuple):
        return len(left) == len(right) and all(
            _json_equal(a, b) for a, b in zip(left, right)
        )
    return left == right


def _assert_lossless_json(value: Any, path: str) -> None:
    stack: list[tuple[str, Any, str]] = [("enter", value, path)]
    active: set[int] = set()
    while stack:
        action, current, current_path = stack.pop()
        if action == "leave":
            active.discard(id(current))
            continue
        if current is None or isinstance(current, str | bool):
            continue
        if isinstance(current, int | float):
            if not _is_finite_number(current):
                raise JsonSnapshotError(
                    f"{current_path} contains a non-finite number"
                )
            continue
        if isinstance(current, Mapping):
            identity = id(current)
            if identity in active:
                raise JsonSnapshotError(f"{current_path} is circular")
            active.add(identity)
            stack.append(("leave", current, current_path))
            for key, item in current.items():
                if not isinstance(key, str):
                    raise JsonSnapshotError(f"{current_path} keys must be strings")
                stack.append(("enter", item, f"{current_path}.{key}"))
            continue
        if isinstance(current, list | tuple):
            identity = id(current)
            if identity in active:
                raise JsonSnapshotError(f"{current_path} is circular")
            active.add(identity)
            stack.append(("leave", current, current_path))
            for index in range(len(current) - 1, -1, -1):
                stack.append(
                    ("enter", current[index], f"{current_path}[{index}]")
                )
            continue
        raise JsonSnapshotError(
            f"{current_path} contains a non-JSON value: "
            f"{type(current).__name__}"
        )

def _check_object_schema(
    node: Mapping[str, Any],
    path: str,
    violations: list[str],
    seen: set[int],
) -> None:
        properties = node.get("properties")
        if "properties" in node and not isinstance(properties, Mapping):
            violations.append(f"{path}.properties must be an object")
        if isinstance(properties, Mapping):
            for name, child in properties.items():
                if not isinstance(name, str):
                    violations.append(f"{path}.properties keys must be strings")
                _check_schema(child, f"{path}.properties.{name}", violations, seen)
        required = node.get("required")
        if "required" in node:
            if not isinstance(required, list | tuple):
                violations.append(f"{path}.required must be an array")
            else:
                declared = properties if isinstance(properties, Mapping) else {}
                for name in required:
                    if not isinstance(name, str):
                        violations.append(f"{path}.required entries must be strings")
                    elif name not in declared:
                        violations.append(
                            f'{path}.required names "{name}" which is not in properties'
                        )
        if "additionalProperties" in node and not isinstance(
            node["additionalProperties"], bool
        ):
            violations.append(f"{path}.additionalProperties must be boolean")


__all__ = [
    "assert_object_root",
    "assert_supported_schema",
    "freeze_json",
    "parse_tool_arguments",
    "snapshot_json",
    "validate_schema_value",
]
