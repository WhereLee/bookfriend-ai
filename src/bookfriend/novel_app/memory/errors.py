from __future__ import annotations


class MemoryError(Exception):
    code = "MEMORY_ERROR"
    status_code = 500
    retryable = False

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        retryable: bool | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        if retryable is not None:
            self.retryable = retryable
        if status_code is not None:
            self.status_code = status_code


class MemoryDisabledError(MemoryError):
    code = "MEMORY_DISABLED"
    status_code = 409


class MemoryNotConfiguredError(MemoryError):
    code = "MEMORY_NOT_CONFIGURED"
    status_code = 503


class MemoryUnavailableError(MemoryError):
    code = "MEMORY_UNAVAILABLE"
    status_code = 503
    retryable = True


class MemoryNotFoundError(MemoryError):
    code = "MEMORY_ITEM_NOT_FOUND"
    status_code = 404


class MemoryInvalidRequestError(MemoryError):
    code = "MEMORY_INVALID_REQUEST"
    status_code = 400


class MemoryInvalidStateError(MemoryError):
    code = "MEMORY_INVALID_STATE"
    status_code = 409


class MemoryForbiddenError(MemoryError):
    code = "MEMORY_FORBIDDEN_ACTION"
    status_code = 400


__all__ = [
    "MemoryDisabledError",
    "MemoryError",
    "MemoryForbiddenError",
    "MemoryInvalidRequestError",
    "MemoryInvalidStateError",
    "MemoryNotConfiguredError",
    "MemoryNotFoundError",
    "MemoryUnavailableError",
]
