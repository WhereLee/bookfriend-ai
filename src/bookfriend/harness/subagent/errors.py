
from __future__ import annotations

_ERROR_CODES = frozenset(
    {
        "SUBAGENT_ERROR",
        "INVALID_AGENT_NAME",
        "DUPLICATE_AGENT_NAME",
        "DUPLICATE_CHILD",
        "ACTIVATION_LIMIT_REACHED",
        "DEPTH_EXCEEDED",
        "INVALID_DEPTH",
        "UNAUTHORIZED",
        "NOT_RESUMABLE",
        "ACTIVATION_CLOSING",
        "INPUT_CLOSED",
        "UNKNOWN_PROVIDER",
        "UNSUPPORTED_CAPABILITY",
        "PERSISTENCE_UNAVAILABLE",
        "AGENT_NAME_NOT_FOUND",
    }
)


class SubagentError(Exception):

    def __init__(self, message: str, code: str = "SUBAGENT_ERROR") -> None:
        super().__init__(message)
        if code not in _ERROR_CODES:
            raise ValueError(f"unknown subagent error code: {code!r}")
        self.code = code
        self.message = message

    def to_record(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


__all__ = ["SubagentError"]
