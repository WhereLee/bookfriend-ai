
from __future__ import annotations

INVALID_ARGS = "INVALID_ARGS"
UNKNOWN_TOOL = "UNKNOWN_TOOL"
TOOL_ERROR = "TOOL_ERROR"
TOOL_TIMEOUT = "TOOL_TIMEOUT"
TOOL_ABORTED = "TOOL_ABORTED"
TOOL_ABORTED_BEFORE_DISPATCH = "TOOL_ABORTED_BEFORE_DISPATCH"
INVALID_TOOL_OUTPUT = "INVALID_TOOL_OUTPUT"
TOOL_DENIED = "TOOL_DENIED"
APPROVAL_REJECTED = "APPROVAL_REJECTED"
APPROVAL_CANCELLED = "APPROVAL_CANCELLED"
APPROVAL_UNAVAILABLE = "APPROVAL_UNAVAILABLE"
TOOL_COMPOSITION_ERROR = "TOOL_COMPOSITION_ERROR"
DOMAIN_COMPOSITION_ERROR = "DOMAIN_COMPOSITION_ERROR"
UNSUPPORTED_SCHEMA = "UNSUPPORTED_SCHEMA"


class ToolRuntimeError(Exception):

    def __init__(
        self,
        message: str,
        code: str = TOOL_ERROR,
        *,
        name: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.name = name or type(self).__name__


class ToolSchemaError(ToolRuntimeError):
    def __init__(self, violations: tuple[str, ...] | list[str]) -> None:
        self.violations = tuple(violations)
        super().__init__(
            "unsupported JSON schema: " + "; ".join(self.violations),
            UNSUPPORTED_SCHEMA,
            name="JsonSchemaError",
        )


class ToolCompositionError(ToolRuntimeError):
    def __init__(self, message: str) -> None:
        super().__init__(message, TOOL_COMPOSITION_ERROR, name="ToolCompositionError")


class DomainCompositionError(ToolRuntimeError):
    def __init__(self, message: str) -> None:
        super().__init__(
            message, DOMAIN_COMPOSITION_ERROR, name="DomainCompositionError"
        )


class ToolInputError(ToolRuntimeError):

    def __init__(self, message: str) -> None:
        super().__init__(message, INVALID_ARGS, name="ToolInputError")


class JsonSnapshotError(ToolRuntimeError):
    def __init__(self, message: str) -> None:
        super().__init__(message, INVALID_ARGS, name="JsonSnapshotError")


__all__ = [
    "APPROVAL_CANCELLED",
    "APPROVAL_REJECTED",
    "APPROVAL_UNAVAILABLE",
    "DOMAIN_COMPOSITION_ERROR",
    "INVALID_ARGS",
    "INVALID_TOOL_OUTPUT",
    "JsonSnapshotError",
    "TOOL_ABORTED",
    "TOOL_ABORTED_BEFORE_DISPATCH",
    "TOOL_COMPOSITION_ERROR",
    "TOOL_DENIED",
    "TOOL_ERROR",
    "TOOL_TIMEOUT",
    "DomainCompositionError",
    "ToolCompositionError",
    "ToolInputError",
    "ToolRuntimeError",
    "ToolSchemaError",
    "UNKNOWN_TOOL",
    "UNSUPPORTED_SCHEMA",
]
