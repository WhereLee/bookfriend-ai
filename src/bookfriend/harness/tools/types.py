
from __future__ import annotations

import math
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from ..llm.cancel import CancelToken
from ..llm.types import TextBlock, ToolCallBlock, ToolResultMessage, ToolSchema
from .errors import ToolRuntimeError
from .presentation import (
    DiffCallView,
    DiffResultView,
    GenericCallView,
    GenericResultView,
    ReadResultView,
    SearchMatchesResultView,
    SearchPathsResultView,
    TerminalCallView,
    TerminalResultView,
    ToolCallView,
    ToolResultView,
    WebResultView,
)
from .schema import (
    assert_object_root,
    assert_supported_schema,
    freeze_json,
    snapshot_json,
)

_CALL_VIEWS = (GenericCallView, TerminalCallView, DiffCallView)
_RESULT_VIEWS = (
    GenericResultView,
    TerminalResultView,
    DiffResultView,
    SearchMatchesResultView,
    SearchPathsResultView,
    ReadResultView,
    WebResultView,
)


@dataclass(frozen=True)
class ToolOutput:
    schema: Mapping[str, Any]
    render: Callable[[Mapping[str, Any], Any], Sequence[TextBlock]]
    presentation_meta: Callable[[Mapping[str, Any], Any], Any] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.schema, Mapping):
            raise TypeError("tool output schema must be an object")
        assert_supported_schema(self.schema, path="output.schema")
        if not callable(self.render):
            raise TypeError("tool output render must be callable")
        if self.presentation_meta is not None and not callable(self.presentation_meta):
            raise TypeError("tool presentation_meta must be callable")
        object.__setattr__(self, "schema", freeze_json(snapshot_json(self.schema)))


@dataclass(frozen=True)
class ToolGuidance:

    text: str
    order: int = 0
    section: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text.strip():
            raise ValueError("tool guidance text must be a non-empty string")
        if not isinstance(self.order, int) or isinstance(self.order, bool):
            raise TypeError("tool guidance order must be an integer")
        if self.section is not None and (
            not isinstance(self.section, str) or not self.section
        ):
            raise ValueError("tool guidance section must be a non-empty string")


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    parameters: Mapping[str, Any]
    output: ToolOutput
    execute: Callable[[Mapping[str, Any], "ToolRunContext"], Any]
    timeout_s: float | None = None
    concurrency_safe: Callable[[Mapping[str, Any]], bool] | None = None
    present_call: Callable[[Mapping[str, Any]], ToolCallView | None] | None = None
    present_result: Callable[
        [Mapping[str, Any], "ToolResult"], ToolResultView | None
    ] | None = None
    guidance: ToolGuidance | None = None
    read_only: bool = False
    idempotent: bool = False
    destructive: bool = False
    open_world: bool = False
    requires_approval: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("tool name must be a non-empty string")
        if not isinstance(self.description, str):
            raise TypeError("tool description must be a string")
        if not isinstance(self.parameters, Mapping):
            raise TypeError("tool parameters must be an object")
        assert_object_root(self.parameters, path="parameters")
        assert_supported_schema(self.parameters, path="parameters")
        if not isinstance(self.output, ToolOutput):
            raise TypeError("tool output must be a ToolOutput")
        if not callable(self.execute):
            raise TypeError("tool execute must be callable")
        if self.timeout_s is not None:
            try:
                finite = (
                    not isinstance(self.timeout_s, bool)
                    and isinstance(self.timeout_s, int | float)
                    and math.isfinite(float(self.timeout_s))
                )
            except (OverflowError, ValueError, TypeError):
                finite = False
            if not finite or self.timeout_s <= 0:
                raise ValueError("tool timeout_s must be a positive finite number")
        if self.concurrency_safe is not None and not callable(self.concurrency_safe):
            raise TypeError("tool concurrency_safe must be callable")
        if self.present_call is not None and not callable(self.present_call):
            raise TypeError("tool present_call must be callable")
        if self.present_result is not None and not callable(self.present_result):
            raise TypeError("tool present_result must be callable")
        if self.guidance is not None and not isinstance(self.guidance, ToolGuidance):
            raise TypeError("tool guidance must be a ToolGuidance")
        for name in (
            "read_only",
            "idempotent",
            "destructive",
            "open_world",
            "requires_approval",
        ):
            value = getattr(self, name)
            if not isinstance(value, bool):
                raise TypeError(f"tool {name} must be a boolean")
        if self.read_only and self.destructive:
            raise ValueError("a destructive tool cannot be read_only")
        if self.read_only and self.requires_approval:
            raise ValueError("a read_only tool must not require approval")
        object.__setattr__(
            self,
            "parameters",
            freeze_json(snapshot_json(self.parameters)),
        )
        object.__setattr__(self, "timeout_s", float(self.timeout_s) if self.timeout_s else None)

    def tool_schema(self) -> ToolSchema:
        return ToolSchema(
            name=self.name,
            description=self.description,
            parameters=self.parameters,
        )


def _exact_str(value: Any) -> str:
    if type(value) is str:
        return value
    if isinstance(value, str):
        return str.__str__(value)
    try:
        text = str(value)
    except Exception:
        return type(value).__name__
    if type(text) is str:
        return text
    if isinstance(text, str):
        return str.__str__(text)
    return type(value).__name__


@dataclass(frozen=True)
class ToolFailure:
    message: str
    name: str | None = None
    code: str | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.message, str):
            raise TypeError("tool failure message must be a string")
        object.__setattr__(self, "message", _exact_str(self.message))
        for field in ("name", "code", "reason"):
            value = getattr(self, field)
            if value is not None and not isinstance(value, str):
                raise TypeError(f"tool failure {field} must be a string")
            if value is not None:
                object.__setattr__(self, field, _exact_str(value))


@dataclass(frozen=True)
class ToolResult:
    call: ToolCallBlock
    is_error: bool
    content: tuple[TextBlock, ...]
    value: Any | None = None
    error: ToolFailure | None = None
    meta: Any | None = None
    call_view: ToolCallView | None = None
    result_view: ToolResultView | None = None
    additional_contexts: tuple[dict[str, Any], ...] = ()
    concludes_turn: bool = False
    truncated: bool = False
    original_tokens: int | None = None
    omitted_chars: int | None = None
    spill_path: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.call, ToolCallBlock):
            raise TypeError("tool result call must be a ToolCallBlock")
        if not isinstance(self.is_error, bool):
            raise TypeError("tool result is_error must be a boolean")
        content = tuple(self.content)
        if any(not isinstance(block, TextBlock) for block in content):
            raise TypeError("tool result content must contain text blocks")
        object.__setattr__(self, "content", content)
        if self.is_error and self.concludes_turn:
            raise TypeError("failed tool result must not conclude the turn")
        if not isinstance(self.concludes_turn, bool):
            raise TypeError("tool result concludes_turn must be a boolean")
        if not isinstance(self.truncated, bool):
            raise TypeError("tool result truncated must be a boolean")
        for name in ("original_tokens", "omitted_chars"):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise TypeError(f"tool result {name} must be a non-negative integer or None")
        if self.spill_path is not None and not isinstance(self.spill_path, str):
            raise TypeError("tool result spill_path must be a string or None")
        contexts = tuple(self.additional_contexts)
        if any(not isinstance(item, dict) for item in contexts):
            raise TypeError("tool result additional_contexts must be objects")
        object.__setattr__(self, "additional_contexts", contexts)
        if self.is_error:
            if not isinstance(self.error, ToolFailure):
                raise TypeError("failed tool result must carry a ToolFailure")
            if self.value is not None:
                raise TypeError("failed tool result must not carry a value")
        else:
            if self.error is not None:
                raise TypeError("successful tool result must not carry an error")
        for value, name, allowed in (
            (self.call_view, "call_view", _CALL_VIEWS),
            (self.result_view, "result_view", _RESULT_VIEWS),
        ):
            if value is not None and not isinstance(value, allowed):
                raise TypeError(f"tool result {name} has an unsupported type")
        if self.value is not None:
            object.__setattr__(
                self,
                "value",
                freeze_json(snapshot_json(self.value)),
            )
        if self.meta is not None:
            object.__setattr__(
                self,
                "meta",
                freeze_json(snapshot_json(self.meta)),
            )

    def to_message(self) -> ToolResultMessage:
        return ToolResultMessage(
            tool_call_id=self.call.id,
            content=self.content,
            is_error=self.is_error,
        )

    def to_record(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "callId": self.call.id,
            "name": self.call.name,
            "isError": self.is_error,
            "content": [block.to_record() for block in self.content],
        }
        if self.error is not None:
            error: dict[str, Any] = {"message": self.error.message}
            if self.error.name is not None:
                error["name"] = self.error.name
            if self.error.code is not None:
                error["code"] = self.error.code
            if self.error.reason is not None:
                error["reason"] = self.error.reason
            record["error"] = error
        if self.meta is not None:
            record["meta"] = _plain_json(self.meta)
        if self.truncated:
            record["truncated"] = True
            if self.original_tokens is not None:
                record["originalTokens"] = self.original_tokens
            if self.omitted_chars is not None:
                record["omittedChars"] = self.omitted_chars
            if self.spill_path is not None:
                record["spillPath"] = self.spill_path
        return record


@dataclass(frozen=True)
class ToolRunContext:
    call_id: str
    tool_name: str
    arguments: Mapping[str, Any]
    cancel: CancelToken
    agent: Any | None = None
    timeout_s: float | None = None
    read_only: bool = False
    idempotent: bool = False
    destructive: bool = False
    open_world: bool = False


_CURRENT_TOOL_CONTEXT: ContextVar[ToolRunContext | None] = ContextVar(
    "bookfriend_current_tool_context", default=None
)


def current_tool_context() -> ToolRunContext | None:
    return _CURRENT_TOOL_CONTEXT.get()


def bind_tool_context(context: ToolRunContext) -> Any:
    return _CURRENT_TOOL_CONTEXT.set(context)


def reset_tool_context(token: Any) -> None:
    _CURRENT_TOOL_CONTEXT.reset(token)


@dataclass(frozen=True)
class ToolExecution:
    call: ToolCallBlock
    definition: ToolDefinition
    arguments: Mapping[str, Any]


def failure_result(
    call: ToolCallBlock,
    code: str,
    message: str,
    *,
    name: str | None = None,
    reason: str | None = None,
) -> ToolResult:
    message = _exact_str(message)
    return ToolResult(
        call=call,
        is_error=True,
        content=(TextBlock(f"Error: {message}"),),
        error=ToolFailure(
            message=message,
            name=name or "ToolError",
            code=code,
            reason=reason,
        ),
    )


def exception_failure(error: BaseException, *, code: str = "TOOL_ERROR") -> ToolFailure:
    try:
        raw_message: Any = str(error)
    except Exception:
        raw_message = ""
    message = _exact_str(raw_message)
    fallback_name = type(error).__name__
    if isinstance(error, ToolRuntimeError):
        try:
            raw_name = error.name
        except Exception:
            raw_name = None
        try:
            raw_code = error.code
        except Exception:
            raw_code = None
        name = (
            raw_name
            if type(raw_name) is str and len(raw_name) > 0
            else fallback_name
        )
        error_code = (
            raw_code
            if type(raw_code) is str and len(raw_code) > 0
            else code
        )
        return ToolFailure(
            message=message or name,
            name=name,
            code=error_code,
        )
    return ToolFailure(
        message=message or fallback_name,
        name=fallback_name,
        code=code,
    )


def _plain_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _plain_json(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain_json(item) for item in value]
    return value


__all__ = [
    "ToolDefinition",
    "ToolExecution",
    "ToolFailure",
    "ToolGuidance",
    "ToolOutput",
    "ToolResult",
    "ToolRunContext",
    "bind_tool_context",
    "current_tool_context",
    "exception_failure",
    "failure_result",
    "reset_tool_context",
]
