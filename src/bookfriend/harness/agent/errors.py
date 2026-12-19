
from __future__ import annotations

from .types import AgentCancelCause


class AgentError(Exception):

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        self.code = code


class AgentBusyError(AgentError):

    def __init__(self, message: str):
        super().__init__(message, code="AGENT_ACTIVE_WORK")


class CompactionEngineMissingError(AgentError):

    def __init__(self, message: str):
        super().__init__(message, code="COMPACTION_ENGINE_MISSING")


class AgentCancelled(AgentError):

    def __init__(self, cause: AgentCancelCause):
        super().__init__(f"agent cancelled: {cause.kind}")
        self.cause = cause


class AgentDisposed(AgentError):
    pass


class AgentStepRecoveryError(AgentError):

    def __init__(self, step_error: BaseException, recovery_error: BaseException):
        super().__init__(
            f"step failed ({step_error}); "
            f"pending tool results could not be recorded ({recovery_error})"
        )
        self.step_error = step_error
        self.recovery_error = recovery_error


__all__ = [
    "AgentBusyError",
    "AgentCancelled",
    "AgentDisposed",
    "AgentError",
    "AgentStepRecoveryError",
    "CompactionEngineMissingError",
]
