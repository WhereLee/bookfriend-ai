from __future__ import annotations


class QuotaError(Exception):

    def __init__(
        self,
        message: str = "",
        *,
        status: int = 0,
        code: str = "",
        detail: str = "",
    ) -> None:
        self.status = status
        self.code = code
        self.detail = detail
        text = message or detail or code or f"quota request failed (HTTP {status})"
        super().__init__(text)


class QuotaInsufficientCreditsError(QuotaError):
    pass


class QuotaConflictError(QuotaError):
    pass


class QuotaValidationError(QuotaError):
    pass


class QuotaNotFoundError(QuotaError):
    pass


class QuotaUnauthorizedError(QuotaError):
    pass


class QuotaUnavailableError(QuotaError):
    pass


class QuotaProtocolError(QuotaError):
    pass


class QuotaContextError(QuotaError):

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(
            f"gateway context rejected: {reason}",
            status=401,
            code="CONTEXT_INVALID",
            detail=reason,
        )


__all__ = [
    "QuotaConflictError",
    "QuotaContextError",
    "QuotaError",
    "QuotaInsufficientCreditsError",
    "QuotaNotFoundError",
    "QuotaProtocolError",
    "QuotaUnauthorizedError",
    "QuotaUnavailableError",
    "QuotaValidationError",
]
