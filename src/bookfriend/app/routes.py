
from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from bookfriend.app.runtime import AdmissionBusy, ProductionHarness, SessionBusy
from bookfriend.internal_auth import (
    HEADER_CONTEXT,
    HEADER_CONTEXT_SIGNATURE,
    GatewayIdentity,
    verify_gateway_context,
)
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


def _gateway_identity(
    request: Request,
    harness: ProductionHarness,
) -> GatewayIdentity | None:
    client = getattr(harness, "quota", None)
    if client is None:
        return None
    config = getattr(client, "config", None)
    secret = getattr(config, "secret", "") or ""
    return verify_gateway_context(
        secret,
        request.headers.get(HEADER_CONTEXT, ""),
        request.headers.get(HEADER_CONTEXT_SIGNATURE, ""),
    )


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
        client_message_id = body.get("clientMessageId")
        identity = _gateway_identity(request, harness)
        submit_kwargs: dict[str, object] = {
            "client_message_id": (
                client_message_id
                if isinstance(client_message_id, str) and client_message_id
                else None
            )
        }
        if identity is not None:
            submit_kwargs["user_id"] = identity.user_id
            submit_kwargs["context_error"] = identity.reason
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


__all__ = ["create_production_router"]
