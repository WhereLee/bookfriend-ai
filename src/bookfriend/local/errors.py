from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ErrorSpec:
    http_status: int
    retryable: bool = False


ERROR_CATALOG: dict[str, ErrorSpec] = {
    "MODEL_NOT_CONFIGURED": ErrorSpec(503),
    "MODEL_UNAVAILABLE": ErrorSpec(503, retryable=True),
    "AGENT_BUSY": ErrorSpec(409, retryable=True),
    "PENDING_INPUTS": ErrorSpec(409),
    "COMPACTION_DISABLED": ErrorSpec(409),
    "COMPACTION_FAILED": ErrorSpec(502),
    "COMPACTION_SUMMARY_FAILED": ErrorSpec(502, retryable=True),
    "COMPACTION_CANCELLED": ErrorSpec(409, retryable=True),
    "COMPACTION_CHANGED": ErrorSpec(409, retryable=True),
    "COMPACTION_COMMIT": ErrorSpec(409, retryable=True),
    "COMPACTION_PERSISTENCE_FAILED": ErrorSpec(503, retryable=True),
    "INVALID_REQUEST": ErrorSpec(400),
    "APPROVAL_NOT_PENDING": ErrorSpec(409),
    "SUBAGENT_SESSION_READ_ONLY": ErrorSpec(409),
    "SUBAGENT_NOT_FOUND": ErrorSpec(404),
    "JOBS_DISABLED": ErrorSpec(409),
    "JOB_NOT_FOUND": ErrorSpec(404),
    "JOB_FOREIGN_SESSION": ErrorSpec(403),
    "INVALID_ARGS": ErrorSpec(400),
    "JOB_DISPOSED": ErrorSpec(409),
    "JOB_OWNER_NOT_LIVE": ErrorSpec(409),
    "JOB_OWNER_REGISTRY_UNAVAILABLE": ErrorSpec(409),
    "JOB_CONTROLLER_UNAVAILABLE": ErrorSpec(409),
    "JOB_LIMIT_REACHED": ErrorSpec(409),
    "JOB_ERROR": ErrorSpec(409),
    "SESSION_NOT_FOUND": ErrorSpec(404),
    "INVALID_SESSION": ErrorSpec(400),
    "SESSION_BUSY": ErrorSpec(409, retryable=True),
    "SESSION_CORRUPT": ErrorSpec(422),
    "SESSION_VERSION_UNSUPPORTED": ErrorSpec(422),
    "BOOK_NOT_FOUND": ErrorSpec(404),
    "NOT_FOUND": ErrorSpec(404),
    "METHOD_NOT_ALLOWED": ErrorSpec(405),
    "HOST_NOT_ALLOWED": ErrorSpec(421),
    "CROSS_SITE_BLOCKED": ErrorSpec(403),
    "ORIGIN_NOT_ALLOWED": ErrorSpec(403),
    "REQUEST_TOO_LARGE": ErrorSpec(413),
    "SSE_OVERFLOW": ErrorSpec(503, retryable=True),
    "MODEL_SELECTION_PERSIST_FAILED": ErrorSpec(500, retryable=True),
    "STATE_READ_FAILED": ErrorSpec(500, retryable=True),
    "SESSION_DELETE_FAILED": ErrorSpec(500, retryable=True),
    "MEMORY_UNAVAILABLE": ErrorSpec(503, retryable=True),
    "MEMORY_PAGE_NOT_FOUND": ErrorSpec(404),
    "MEMORY_CONFLICT": ErrorSpec(409, retryable=True),
    "MEMORY_INVALID_INPUT": ErrorSpec(400),
    "MEMORY_CONFIG_INVALID": ErrorSpec(500),
    "CLOUD_NOT_CONFIGURED": ErrorSpec(409),
    "CLOUD_UNREACHABLE": ErrorSpec(503, retryable=True),
    "CLOUD_AUTH_FAILED": ErrorSpec(401),
    "CLOUD_DEVICE_PENDING": ErrorSpec(409, retryable=True),
    "CLOUD_DEVICE_EXPIRED": ErrorSpec(410),
    "CLOUD_CONNECT_FAILED": ErrorSpec(502, retryable=True),
    "UNKNOWN": ErrorSpec(500),
    "AGENT_ERROR": ErrorSpec(500),
}

COMPACTION_REASON_CODES: dict[str, str] = {
    "busy": "AGENT_BUSY",
    "cancelled": "COMPACTION_CANCELLED",
    "changed": "COMPACTION_CHANGED",
    "commit": "COMPACTION_COMMIT",
    "persistence": "COMPACTION_PERSISTENCE_FAILED",
    "summary": "COMPACTION_SUMMARY_FAILED",
}
COMPACTION_DEFAULT_CODE = "COMPACTION_SUMMARY_FAILED"


def error_spec(code: str) -> ErrorSpec:
    return ERROR_CATALOG[code]


class LocalError(RuntimeError):
    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        spec = error_spec(code)
        self.code = code
        self.status_code = spec.http_status
        self.retryable = spec.retryable


class ModelNotConfiguredError(LocalError):
    def __init__(self, message: str = "model is not configured") -> None:
        super().__init__(message, code="MODEL_NOT_CONFIGURED")


class ModelUnavailableError(LocalError):
    def __init__(self, message: str) -> None:
        super().__init__(message, code="MODEL_UNAVAILABLE")


class SessionBusyError(LocalError):
    def __init__(self, message: str = "agent is busy") -> None:
        super().__init__(message, code="AGENT_BUSY")


class PendingInputsError(LocalError):
    def __init__(self, message: str = "pending inputs require resume") -> None:
        super().__init__(message, code="PENDING_INPUTS")


class CompactionUnavailableError(LocalError):
    def __init__(self, message: str = "compaction is disabled") -> None:
        super().__init__(message, code="COMPACTION_DISABLED")


class CompactionFailureError(LocalError):
    def __init__(self, message: str, *, code: str = "COMPACTION_FAILED") -> None:
        super().__init__(message, code=code)


class LocalValidationError(LocalError):
    def __init__(self, message: str) -> None:
        super().__init__(message, code="INVALID_REQUEST")


class CloudError(LocalError):
    def __init__(self, message: str, *, code: str = "CLOUD_CONNECT_FAILED") -> None:
        super().__init__(message, code=code)


def http_error_envelope(code: str, message: str) -> dict[str, Any]:
    return {
        "detail": message,
        "error": {
            "code": code,
            "message": message,
            "retryable": error_spec(code).retryable,
        },
    }


def sse_error_payload(
    session_id: str,
    code: str,
    message: str,
    *,
    retryable: bool | None = None,
    severity: str = "error",
    event_type: str = "error",
) -> dict[str, Any]:
    if retryable is None:
        retryable = error_spec(code).retryable
    return {
        "type": event_type,
        "sessionId": session_id,
        "code": code,
        "message": message,
        "retryable": retryable,
        "severity": severity,
    }


def compaction_error_code(reason: object) -> str:
    if isinstance(reason, str):
        return COMPACTION_REASON_CODES.get(reason, COMPACTION_DEFAULT_CODE)
    return COMPACTION_DEFAULT_CODE


def compaction_error(message: str, reason: object) -> LocalError:
    code = compaction_error_code(reason)
    if code == "AGENT_BUSY":
        return SessionBusyError(message)
    return CompactionFailureError(message, code=code)


def job_error_code(code: str) -> str:
    return code if code in ERROR_CATALOG else "JOB_ERROR"


__all__ = [
    "COMPACTION_DEFAULT_CODE",
    "COMPACTION_REASON_CODES",
    "ERROR_CATALOG",
    "CloudError",
    "CompactionFailureError",
    "CompactionUnavailableError",
    "ErrorSpec",
    "LocalError",
    "LocalValidationError",
    "ModelNotConfiguredError",
    "ModelUnavailableError",
    "PendingInputsError",
    "SessionBusyError",
    "compaction_error",
    "compaction_error_code",
    "error_spec",
    "http_error_envelope",
    "job_error_code",
    "sse_error_payload",
]
