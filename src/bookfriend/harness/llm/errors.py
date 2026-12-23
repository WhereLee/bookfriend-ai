
from __future__ import annotations

import re
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from typing import Any, Mapping

from .types import FinishChunk, LlmFailure

ABORTED = "ABORTED"
AUTH = "AUTH"
CONTENT_REFUSED = "CONTENT_REFUSED"
CONTEXT_WINDOW_EXCEEDED = "CONTEXT_WINDOW_EXCEEDED"
EMPTY_RESPONSE = "EMPTY_RESPONSE"
INVALID_REQUEST = "INVALID_REQUEST"
INVALID_RESPONSE = "INVALID_RESPONSE"
INVALID_TOOL_ARGUMENTS = "INVALID_TOOL_ARGUMENTS"
MALFORMED_RESPONSE = "MALFORMED_RESPONSE"
MISSING_CREDENTIAL = "MISSING_CREDENTIAL"
NO_ADAPTER = "NO_ADAPTER"
PROVIDER_CIRCUIT_OPEN = "PROVIDER_CIRCUIT_OPEN"
QUOTA = "QUOTA"
RATE_LIMIT = "RATE_LIMIT"
SERVER = "SERVER"
STREAM_CLOSED = "STREAM_CLOSED"
TIMEOUT = "TIMEOUT"
TRANSPORT = "TRANSPORT"
UNKNOWN = "UNKNOWN"

DUPLICATE_ADAPTER = "DUPLICATE_ADAPTER"
INVALID_ADAPTER = "INVALID_ADAPTER"
INVALID_PREPARED_CALL = "INVALID_PREPARED_CALL"
REGISTRATION_DISPOSED = "REGISTRATION_DISPOSED"
UNSUPPORTED_REASONING_EFFORT = "UNSUPPORTED_REASONING_EFFORT"
INVALID_MODEL_INFO = "INVALID_MODEL_INFO"
INVALID_MODEL_CONTEXT = "INVALID_MODEL_CONTEXT"
INVALID_MODEL_MAX_TOKENS = "INVALID_MODEL_MAX_TOKENS"

DEFAULT_RETRYABLE_CODES = frozenset(
    {
        EMPTY_RESPONSE,
        INVALID_TOOL_ARGUMENTS,
        RATE_LIMIT,
        SERVER,
        STREAM_CLOSED,
        TIMEOUT,
        TRANSPORT,
    }
)

_STRUCTURED_CONTEXT_OVERFLOW = re.compile(
    r"(?:^|[^a-z0-9])context[\s_-](?:length|window)[\s_-]"
    r"(?:exceed(?:ed|s)?|overflow(?:ed)?|limit[\s_-]exceeded)(?:$|[^a-z0-9])",
    re.IGNORECASE,
)
_TOO_LARGE_FOR_CONTEXT = re.compile(
    r"\b(?:request|prompt|input|messages?)\s+(?:is\s+|are\s+)?"
    r"too\s+(?:large|long)\s+for\s+(?:(?:this|the)\s+)?"
    r"(?:model(?:'s)?\s+)?context(?:\s+window)?\b",
    re.IGNORECASE,
)
_EXCEEDS_MODEL_CONTEXT = re.compile(
    r"\b(?:input|prompt|request|messages?)\b.{0,40}"
    r"\b(?:exceed(?:s|ed)?|overflows?|is\s+larger\s+than)\b.{0,40}"
    r"\b(?:the\s+)?(?:model(?:'s)?\s+)?context(?:\s+(?:length|window))?\b",
    re.IGNORECASE,
)
_QUOTA = re.compile(
    r"\binsufficient[\s_-]+(?:quota|balance|credits?)\b"
    r"|\b(?:quota|usage[\s_-]+limit)[\s_-]+(?:exceeded|exhausted|reached)\b"
    r"|\bexceed(?:ed|s)?[\s_-]+(?:(?:your|the)[\s_-]+)?(?:current[\s_-]+)?quota\b"
    r"|\b(?:balance|credits?)[\s_-]+(?:exhausted|depleted)\b"
    r"|\bout[\s_-]+of[\s_-]+(?:credits?|budget)\b",
    re.IGNORECASE,
)


class LlmError(Exception):

    def __init__(self, failure: LlmFailure, *, cause: BaseException | None = None):
        super().__init__(failure.message)
        self.failure = failure
        if cause is not None:
            self.__cause__ = cause

    @classmethod
    def create(
        cls,
        message: str,
        code: str,
        *,
        status: int | None = None,
        provider_retry_after_ms: int | None = None,
        request_id: str | None = None,
        cause: BaseException | None = None,
    ) -> "LlmError":
        return cls(
            LlmFailure(
                message=message,
                code=code,
                status=status,
                provider_retry_after_ms=provider_retry_after_ms,
                request_id=request_id,
            ),
            cause=cause,
        )

    @classmethod
    def from_failure(
        cls,
        failure: LlmFailure,
        *,
        cause: BaseException | None = None,
    ) -> "LlmError":
        return cls(failure, cause=cause)


def is_context_window_exceeded(detail: str) -> bool:
    return bool(
        _STRUCTURED_CONTEXT_OVERFLOW.search(detail)
        or re.search(
            r"\b(?:maximum|max)(?:\s+(?:allowed|supported))?\s+context\s+"
            r"(?:length|window)\b",
            detail,
            re.IGNORECASE,
        )
        or _TOO_LARGE_FOR_CONTEXT.search(detail)
        or re.search(
            r"\b(?:input|prompt|request)\s+(?:is\s+)?too\s+(?:long|large)\s+"
            r"for\s+(?:this|the)\s+model\b",
            detail,
            re.IGNORECASE,
        )
        or _EXCEEDS_MODEL_CONTEXT.search(detail)
    )


def is_quota_exceeded(detail: str) -> bool:
    return bool(_QUOTA.search(detail))


def retry_after_ms(headers: Mapping[str, str]) -> int | None:
    raw = None
    for key, value in headers.items():
        if key.lower() == "retry-after":
            raw = value
            break
    if raw is None:
        return None
    raw = raw.strip()
    if not raw:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", raw):
        delay = int(float(raw) * 1000)
        return delay if delay > 0 else None
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    delay = int((parsed - datetime.now(timezone.utc)).total_seconds() * 1000)
    return delay if delay > 0 else None


def classify_http_status(
    status: int,
    detail: str,
    *,
    headers: Mapping[str, str] | None = None,
    provider_retry_after_ms: int | None = None,
    request_id: str | None = None,
) -> LlmError:
    headers = headers or {}
    lowered = detail.lower()
    if status in (401, 403) or "authentication_error" in lowered or "permission_error" in lowered:
        code = AUTH
    elif is_quota_exceeded(detail) or status == 402:
        code = QUOTA
    elif status == 429 or "rate_limit_error" in lowered:
        code = RATE_LIMIT
    elif is_context_window_exceeded(detail):
        code = CONTEXT_WINDOW_EXCEEDED
    elif status == 451 or "content_filter" in lowered:
        code = CONTENT_REFUSED
    elif status in (400, 413) or "invalid_request_error" in lowered:
        code = INVALID_REQUEST
    elif status >= 500 or "api_error" in lowered or "overloaded_error" in lowered:
        code = SERVER
    else:
        code = f"HTTP_{status}"
    header_request_id = None
    for key in ("request-id", "x-request-id", "x-deepseek-request-id"):
        for header, value in headers.items():
            if header.lower() == key and value:
                header_request_id = value
                break
        if header_request_id is not None:
            break
    return LlmError.create(
        detail or f"provider request failed with HTTP {status}",
        code,
        status=status,
        provider_retry_after_ms=(
            provider_retry_after_ms
            if provider_retry_after_ms is not None
            else retry_after_ms(headers)
        ),
        request_id=request_id or header_request_id,
    )


def normalize_failure(value: Any) -> LlmFailure:

    if isinstance(value, LlmError):
        return value.failure
    if isinstance(value, Exception):
        carried = getattr(value, "failure", None)
        code = getattr(value, "code", None)
        if isinstance(carried, LlmFailure) and code == carried.code:
            return carried
        message = str(value) or value.__class__.__name__
        return LlmFailure(message=message, code=UNKNOWN)
    try:
        message = str(value)
    except Exception:
        message = "LLM adapter failed"
    return LlmFailure(message=message or "LLM adapter failed", code=UNKNOWN)


def failure_finish(
    value: Any,
    *,
    cancelled: bool = False,
) -> FinishChunk:

    from .types import Aborted, Error

    failure = normalize_failure(value)
    if cancelled or failure.code == ABORTED:
        return FinishChunk(Aborted(failure))
    return FinishChunk(Error(failure))


__all__ = [
    "ABORTED",
    "AUTH",
    "CONTENT_REFUSED",
    "CONTEXT_WINDOW_EXCEEDED",
    "DEFAULT_RETRYABLE_CODES",
    "DUPLICATE_ADAPTER",
    "EMPTY_RESPONSE",
    "INVALID_ADAPTER",
    "INVALID_MODEL_CONTEXT",
    "INVALID_MODEL_INFO",
    "INVALID_MODEL_MAX_TOKENS",
    "INVALID_PREPARED_CALL",
    "INVALID_REQUEST",
    "INVALID_RESPONSE",
    "INVALID_TOOL_ARGUMENTS",
    "LlmError",
    "MALFORMED_RESPONSE",
    "MISSING_CREDENTIAL",
    "NO_ADAPTER",
    "PROVIDER_CIRCUIT_OPEN",
    "QUOTA",
    "RATE_LIMIT",
    "REGISTRATION_DISPOSED",
    "SERVER",
    "STREAM_CLOSED",
    "TIMEOUT",
    "TRANSPORT",
    "UNKNOWN",
    "UNSUPPORTED_REASONING_EFFORT",
    "classify_http_status",
    "failure_finish",
    "is_context_window_exceeded",
    "is_quota_exceeded",
    "normalize_failure",
    "retry_after_ms",
]
