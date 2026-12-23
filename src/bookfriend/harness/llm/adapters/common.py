
from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from ..cancel import CancelToken
from ..config import LlmProviderConfig
from ..errors import (
    ABORTED,
    AUTH,
    CONTENT_REFUSED,
    CONTEXT_WINDOW_EXCEEDED,
    INVALID_REQUEST,
    INVALID_TOOL_ARGUMENTS,
    MALFORMED_RESPONSE,
    QUOTA,
    RATE_LIMIT,
    SERVER,
    TIMEOUT,
    TRANSPORT,
    UNKNOWN,
    LlmError,
    classify_http_status,
    is_context_window_exceeded,
    is_quota_exceeded,
    normalize_failure,
)
from ..sse import SseEvent
from ...standards import (
    LLM_ERROR_DETAIL_MAX_CHARS,
    LLM_MAX_RESPONSE_BODY_BYTES,
)
from ..transport import HttpResponse, TransportError
from ..types import ContentBlock, ToolCallBlock


def endpoint(base_url: str, suffix: str) -> str:
    base = base_url.rstrip("/")
    return base if base.endswith(suffix) else f"{base}{suffix}"


def headers_for(
    config: LlmProviderConfig,
    *,
    accept: str = "text/event-stream",
) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "Accept": accept,
    }
    if config.api_key:
        headers["Authorization"] = f"Bearer {config.api_key}"
    headers.update({str(key): str(value) for key, value in config.headers.items()})
    return headers


def body_for(config: LlmProviderConfig, payload: Mapping[str, Any]) -> bytes:
    value = dict(payload)
    value.update(config.extra_body)
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def read_body(
    response: HttpResponse,
    limit: int = LLM_MAX_RESPONSE_BODY_BYTES,
) -> bytes:
    body = bytearray()
    for chunk in response.iter_bytes():
        body.extend(chunk)
        if len(body) > limit:
            return bytes(body[:limit])
    return bytes(body)


def detail_from_body(body: bytes) -> str:
    text = body.decode("utf-8", "replace")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return text[:LLM_ERROR_DETAIL_MAX_CHARS]
    if isinstance(payload, Mapping):
        error = payload.get("error")
        if isinstance(error, Mapping):
            parts = [
                str(error.get(key))
                for key in ("type", "code", "message")
                if error.get(key) is not None
            ]
            if parts:
                return " ".join(parts)
        message = payload.get("message")
        if isinstance(message, str):
            return message
    return text[:LLM_ERROR_DETAIL_MAX_CHARS]


def request_id_from_payload(payload: Any) -> str | None:
    if not isinstance(payload, Mapping):
        return None
    containers: list[Mapping[str, Any]] = [payload]
    error = payload.get("error")
    if isinstance(error, Mapping):
        containers.insert(0, error)
    for container in containers:
        for key in ("request_id", "requestId", "reqid"):
            value = container.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def request_id_from_body(body: bytes) -> str | None:
    text = body.decode("utf-8", "replace")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return None
    return request_id_from_payload(payload)


def http_failure(
    status: int,
    headers: Mapping[str, str],
    body: bytes,
) -> LlmError:
    return classify_http_status(
        status,
        detail_from_body(body),
        headers=headers,
        request_id=request_id_from_body(body),
    )


def provider_error(
    payload: Any,
    *,
    status: int | None = None,
    headers: Mapping[str, str] | None = None,
) -> LlmError:
    if status is not None:
        return classify_http_status(
            status,
            detail_from_body(
                json.dumps(payload, ensure_ascii=False).encode("utf-8")
            ),
            headers=headers,
            request_id=request_id_from_payload(payload),
        )
    detail = ""
    error_code = ""
    if isinstance(payload, Mapping):
        error = payload.get("error")
        if isinstance(error, Mapping):
            error_code = str(error.get("code") or "")
            detail = " ".join(
                str(error.get(key))
                for key in ("type", "code", "message")
                if error.get(key) is not None
            )
        elif isinstance(error, str):
            detail = error
        else:
            detail = str(payload.get("message", ""))
    detail = detail or "provider stream error"
    lowered = detail.lower()
    if error_code in {"401007", "401008"} or error_code.startswith("402"):
        code = QUOTA
    elif error_code.startswith(("401", "403")):
        code = AUTH
    elif error_code.startswith("429"):
        code = RATE_LIMIT
    elif error_code == "400003":
        code = CONTEXT_WINDOW_EXCEEDED
    elif error_code.startswith("451"):
        code = CONTENT_REFUSED
    elif error_code.startswith(("500", "502", "503", "504")):
        code = SERVER
    elif error_code.startswith(("400", "413")):
        code = INVALID_REQUEST
    elif "authentication_error" in lowered or "permission_error" in lowered:
        code = AUTH
    elif is_quota_exceeded(detail):
        code = QUOTA
    elif "rate_limit_error" in lowered or "rate limit" in lowered:
        code = RATE_LIMIT
    elif is_context_window_exceeded(detail):
        code = CONTEXT_WINDOW_EXCEEDED
    elif "content_filter" in lowered:
        code = CONTENT_REFUSED
    elif "invalid_request_error" in lowered:
        code = INVALID_REQUEST
    else:
        code = SERVER
    return LlmError.create(
        detail,
        code,
        request_id=request_id_from_payload(payload),
    )


def sse_json(event: SseEvent) -> Any:
    try:
        return json.loads(event.data)
    except json.JSONDecodeError as exc:
        raise LlmError.create(
            "provider SSE frame is not valid JSON",
            MALFORMED_RESPONSE,
        ) from exc


def ensure_object(value: Any) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise LlmError.create("provider event must be an object", MALFORMED_RESPONSE)
    return value


def text_of(content: Sequence[ContentBlock]) -> str:
    return "".join(block.text for block in content if block.type == "text")


def tool_text(block: ToolCallBlock) -> None:
    if not block.name:
        raise LlmError.create(
            "tool call is missing its name",
            MALFORMED_RESPONSE,
        )
    try:
        parsed = json.loads(block.arguments)
    except json.JSONDecodeError as exc:
        raise LlmError.create(
            f'tool call "{block.name}" arguments are not valid JSON: {exc}',
            INVALID_TOOL_ARGUMENTS,
        ) from exc
    if not isinstance(parsed, Mapping):
        raise LlmError.create(
            f'tool call "{block.name}" arguments must be a JSON object',
            INVALID_TOOL_ARGUMENTS,
        )


def transport_failure(error: BaseException, cancel: CancelToken | None) -> LlmError:
    if isinstance(error, TransportError):
        if error.kind == "timeout":
            return LlmError.create(str(error), TIMEOUT)
        if error.kind == "cancelled":
            return LlmError.create(str(error), ABORTED)
        return LlmError.create(str(error), TRANSPORT)
    if cancel is not None and cancel.cancelled:
        return LlmError.create("LLM call was cancelled", ABORTED)
    failure = normalize_failure(error)
    if failure.code == UNKNOWN:
        return LlmError.create(failure.message, TRANSPORT)
    return LlmError.from_failure(failure)


__all__ = [
    "body_for",
    "detail_from_body",
    "endpoint",
    "ensure_object",
    "headers_for",
    "http_failure",
    "provider_error",
    "read_body",
    "request_id_from_body",
    "request_id_from_payload",
    "sse_json",
    "text_of",
    "tool_text",
    "transport_failure",
]
