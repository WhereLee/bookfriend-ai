from __future__ import annotations


class LocalError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str,
        status_code: int,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.retryable = retryable


class ModelNotConfiguredError(LocalError):
    def __init__(self, message: str = "model is not configured") -> None:
        super().__init__(
            message,
            code="MODEL_NOT_CONFIGURED",
            status_code=503,
            retryable=False,
        )


class ModelUnavailableError(LocalError):
    def __init__(self, message: str) -> None:
        super().__init__(
            message,
            code="MODEL_UNAVAILABLE",
            status_code=503,
            retryable=True,
        )


class SessionBusyError(LocalError):
    def __init__(self, message: str = "agent is busy") -> None:
        super().__init__(
            message,
            code="AGENT_BUSY",
            status_code=409,
            retryable=True,
        )


class PendingInputsError(LocalError):
    def __init__(self, message: str = "pending inputs require resume") -> None:
        super().__init__(
            message,
            code="PENDING_INPUTS",
            status_code=409,
            retryable=False,
        )


class CompactionUnavailableError(LocalError):
    def __init__(self, message: str = "compaction is disabled") -> None:
        super().__init__(
            message,
            code="COMPACTION_DISABLED",
            status_code=409,
            retryable=False,
        )


class CompactionFailureError(LocalError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "COMPACTION_FAILED",
        status_code: int = 502,
        retryable: bool = False,
    ) -> None:
        super().__init__(
            message,
            code=code,
            status_code=status_code,
            retryable=retryable,
        )


class LocalValidationError(LocalError):
    def __init__(self, message: str) -> None:
        super().__init__(
            message,
            code="INVALID_REQUEST",
            status_code=400,
            retryable=False,
        )


__all__ = [
    "CompactionFailureError",
    "CompactionUnavailableError",
    "LocalError",
    "LocalValidationError",
    "ModelNotConfiguredError",
    "ModelUnavailableError",
    "PendingInputsError",
    "SessionBusyError",
]
