
from __future__ import annotations

import json
import logging
import os
from typing import Any, Awaitable, Callable, MutableMapping

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from bookfriend.app.gateway_principal import resolve_gateway_principal
from bookfriend.app.runtime import AdmissionBusy, ProductionHarness, SessionBusy
from bookfriend.quota import (
    QuotaConflictError,
    QuotaContextError,
    QuotaError,
    QuotaInsufficientCreditsError,
    QuotaValidationError,
)
from bookfriend.harness.session.types import (
    CorruptSessionError,
    SessionError,
    SessionNotFoundError,
    SessionValidationError,
)

log = logging.getLogger(__name__)

_CORRUPT_SESSION_DETAIL = "session store is corrupted"
_CONTEXT_REJECTED_DETAIL = "缺少或无效的网关用户上下文"
_INSUFFICIENT_CREDITS_DETAIL = "额度不足，无法开始本轮对话"
_QUOTA_CONFLICT_DETAIL = "配额预留冲突，请稍后重试"
_QUOTA_VALIDATION_DETAIL = "配额请求校验失败"
_QUOTA_UNAVAILABLE_DETAIL = "配额服务暂不可用"
DEFAULT_MAX_MESSAGE_CHARS = 20_000
MAX_MESSAGE_CHARS_ENV = "BOOKFRIEND_MAX_MESSAGE_CHARS"
DEFAULT_MAX_JSON_BODY_BYTES = 8 * 1024 * 1024
MAX_JSON_BODY_BYTES_ENV = "BOOKFRIEND_MAX_JSON_BODY_BYTES"
BODY_REJECT_DRAIN_GRACE_BYTES = 16 * 1024 * 1024
_BODY_LIMITED_PREFIXES = ("/api/", "/v1/")
_BODY_LIMIT_EXEMPT_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _positive_env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def max_message_chars() -> int:
    return _positive_env_int(MAX_MESSAGE_CHARS_ENV, DEFAULT_MAX_MESSAGE_CHARS)


def max_json_body_bytes() -> int:
    return _positive_env_int(MAX_JSON_BODY_BYTES_ENV, DEFAULT_MAX_JSON_BODY_BYTES)


def _format_bytes(value: int) -> str:
    for unit, size in (("MiB", 1024 * 1024), ("KiB", 1024)):
        if value >= size and value % size == 0:
            return f"{value // size} {unit}"
    return f"{value} 字节"


def _json_error_payload(detail: str) -> bytes:
    return json.dumps({"detail": detail}, ensure_ascii=False).encode("utf-8")


async def _send_json_error(
    send: Callable[[MutableMapping[str, Any]], Awaitable[None]],
    status: int,
    detail: str,
) -> None:
    payload = _json_error_payload(detail)
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode("latin-1")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": payload})


async def _drain_oversize_body(
    receive: Callable[[], Awaitable[MutableMapping[str, Any]]],
    *,
    already_received: int,
    declared: int | None,
) -> None:
    remaining_limit = BODY_REJECT_DRAIN_GRACE_BYTES
    if declared is not None:
        remaining_limit = min(
            remaining_limit, max(0, declared - already_received)
        )
    drained = 0
    while drained < remaining_limit:
        message = await receive()
        if message.get("type") == "http.disconnect":
            return
        drained += len(message.get("body", b"") or b"")
        if not message.get("more_body"):
            return


class JsonBodyLimitMiddleware:
    """Limit body size for JSON/API routes before auth or route parsing."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(
        self,
        scope: MutableMapping[str, Any],
        receive: Callable[[], Awaitable[MutableMapping[str, Any]]],
        send: Callable[[MutableMapping[str, Any]], Awaitable[None]],
    ) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method") or "GET").upper()
        path = str(scope.get("path") or "")
        if method in _BODY_LIMIT_EXEMPT_METHODS or not path.startswith(
            _BODY_LIMITED_PREFIXES
        ):
            await self.app(scope, receive, send)
            return
        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }
        content_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type == "multipart/form-data":
            await self.app(scope, receive, send)
            return
        limit = max_json_body_bytes()
        declared_raw = headers.get("content-length", "").strip()
        declared: int | None = None
        if declared_raw:
            try:
                declared = int(declared_raw)
            except ValueError:
                declared = None
        if declared is not None and declared > limit:
            if declared - limit <= BODY_REJECT_DRAIN_GRACE_BYTES:
                await _drain_oversize_body(
                    receive,
                    already_received=0,
                    declared=declared,
                )
            await _send_json_error(
                send,
                413,
                f"请求体过大：超过 {_format_bytes(limit)}（{limit} 字节）上限",
            )
            return
        chunks: list[bytes] = []
        received = 0
        overflow = False
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                return
            chunk = message.get("body", b"") or b""
            if chunk:
                received += len(chunk)
                if not overflow and received > limit:
                    overflow = True
                    chunks.clear()
                elif not overflow:
                    chunks.append(chunk)
            if overflow:
                if received - limit <= BODY_REJECT_DRAIN_GRACE_BYTES and message.get(
                    "more_body"
                ):
                    continue
                await _send_json_error(
                    send,
                    413,
                    f"请求体过大：超过 {_format_bytes(limit)}"
                    f"（{limit} 字节）上限",
                )
                return
            if not message.get("more_body"):
                break
        body = b"".join(chunks)
        replayed = False

        async def replay() -> MutableMapping[str, Any]:
            nonlocal replayed
            if replayed:
                return {"type": "http.disconnect"}
            replayed = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay, send)


def _corrupt_error(
    what: str,
    target: str,
    error: BaseException,
) -> HTTPException:

    log.warning(
        "harness route %s: corrupt session store for %r: %s",
        what,
        target,
        type(error).__name__,
        exc_info=(type(error), error, error.__traceback__),
    )
    return HTTPException(status_code=500, detail=_CORRUPT_SESSION_DETAIL)


def create_production_router(harness: ProductionHarness) -> APIRouter:
    router = APIRouter()

    @router.post("/api/harness/sessions/{session_id}/messages")
    def submit_message(
        session_id: str, body: dict, request: Request
    ) -> JSONResponse:
        text = str(body.get("text") or "").strip()
        if not text:
            raise HTTPException(status_code=400, detail="text must not be empty")
        limit = max_message_chars()
        if len(text) > limit:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"消息过长：最多 {limit} 个字符"
                    f"（当前 {len(text)} 个字符）"
                ),
            )
        client_message_id = body.get("clientMessageId")
        gateway = resolve_gateway_principal(harness, request.headers)
        submit_kwargs: dict[str, object] = {
            "client_message_id": (
                client_message_id
                if isinstance(client_message_id, str) and client_message_id
                else None
            )
        }
        if gateway is not None:
            submit_kwargs["user_id"] = gateway.user_id
            submit_kwargs["context_error"] = gateway.context_error
        try:
            harness.submit(session_id, text, **submit_kwargs)
        except QuotaContextError:
            raise HTTPException(
                status_code=401, detail=_CONTEXT_REJECTED_DETAIL
            ) from None
        except QuotaInsufficientCreditsError as error:
            log.warning(
                "quota reserve insufficient credits for session %s: %s",
                session_id,
                error,
            )
            raise HTTPException(
                status_code=402, detail=_INSUFFICIENT_CREDITS_DETAIL
            ) from None
        except QuotaConflictError as error:
            log.warning(
                "quota reserve conflict for session %s: %s", session_id, error
            )
            raise HTTPException(
                status_code=409, detail=_QUOTA_CONFLICT_DETAIL
            ) from None
        except QuotaValidationError as error:
            log.warning(
                "quota reserve validation failed for session %s: %s",
                session_id,
                error,
            )
            raise HTTPException(
                status_code=422, detail=_QUOTA_VALIDATION_DETAIL
            ) from None
        except QuotaError as error:
            log.warning(
                "quota reserve failed for session %s: %s", session_id, error
            )
            raise HTTPException(
                status_code=503, detail=_QUOTA_UNAVAILABLE_DETAIL
            ) from None
        except SessionBusy as error:
            raise HTTPException(status_code=409, detail=str(error)) from None
        except AdmissionBusy as error:
            raise HTTPException(
                status_code=429,
                detail=str(error),
                headers={"Retry-After": "2"},
            ) from None
        except KeyError:
            raise HTTPException(status_code=404, detail="unknown session") from None
        except SessionNotFoundError:
            raise HTTPException(status_code=404, detail="unknown session") from None
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from None
        except CorruptSessionError as error:
            raise _corrupt_error("submit_message", session_id, error) from None
        except SessionError as error:
            raise HTTPException(status_code=409, detail=str(error)) from None
        except RuntimeError as error:
            raise HTTPException(status_code=503, detail=str(error)) from None
        return JSONResponse({"accepted": True, "sessionId": session_id})

    @router.post("/api/harness/sessions/{session_id}/cancel")
    def cancel_turn(session_id: str) -> JSONResponse:
        try:
            cancelled = harness.cancel(session_id)
        except (KeyError, SessionValidationError):
            raise HTTPException(status_code=404, detail="unknown session") from None
        return JSONResponse({"cancelled": cancelled})

    @router.get("/api/harness/books/{book_id}/sessions")
    def list_sessions(book_id: str) -> JSONResponse:
        try:
            return JSONResponse(harness.book_sessions(book_id))
        except KeyError:
            raise HTTPException(status_code=404, detail="unknown book") from None
        except CorruptSessionError as error:
            raise _corrupt_error("list_sessions", book_id, error) from None

    @router.post("/api/harness/books/{book_id}/sessions")
    def create_session(book_id: str, body: dict | None = None) -> JSONResponse:
        title = str((body or {}).get("title") or "")
        try:
            return JSONResponse(harness.create_session(book_id, title))
        except KeyError:
            raise HTTPException(status_code=404, detail="unknown book") from None
        except SessionBusy as error:
            raise HTTPException(status_code=409, detail=str(error)) from None

    @router.delete("/api/harness/sessions/{session_id}")
    def delete_session(session_id: str) -> JSONResponse:
        try:
            deleted = harness.delete_session(session_id)
        except SessionValidationError:
            raise HTTPException(status_code=404, detail="unknown session") from None
        except SessionBusy as error:
            raise HTTPException(status_code=409, detail=str(error)) from None
        if not deleted:
            raise HTTPException(status_code=404, detail="unknown session")
        return JSONResponse({"deleted": True, "sessionId": session_id})

    @router.get("/api/models")
    def list_models(sessionId: str | None = None) -> JSONResponse:
        return JSONResponse(harness.models_overview(sessionId))

    @router.post("/api/models/select")
    def select_model(body: dict) -> JSONResponse:
        alias = str(body.get("alias") or "").strip()
        if not alias:
            raise HTTPException(status_code=400, detail="alias must not be empty")
        session_id = body.get("sessionId")
        if session_id is not None and not isinstance(session_id, str):
            raise HTTPException(status_code=400, detail="sessionId must be a string")
        try:
            if session_id:
                return JSONResponse(
                    harness.set_model(alias, session_id=session_id)
                )
            return JSONResponse(harness.set_model(alias))
        except SessionBusy as error:
            raise HTTPException(status_code=409, detail=str(error)) from None
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from None

    return router


__all__ = [
    "DEFAULT_MAX_JSON_BODY_BYTES",
    "DEFAULT_MAX_MESSAGE_CHARS",
    "JsonBodyLimitMiddleware",
    "create_production_router",
    "max_json_body_bytes",
    "max_message_chars",
]
