
from __future__ import annotations

from .types import AgentCancelCause


class AgentError(Exception):
    pass


class AgentCancelled(AgentError):

    def __init__(self, cause: AgentCancelCause):
        super().__init__(f"agent cancelled: {cause.kind}")
        self.cause = cause


class AgentDisposed(AgentError):
    pass


class AgentBudgetExceeded(AgentError):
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
    "AgentBudgetExceeded",
    "AgentCancelled",
    "AgentDisposed",
    "AgentError",
    "AgentStepRecoveryError",
]
