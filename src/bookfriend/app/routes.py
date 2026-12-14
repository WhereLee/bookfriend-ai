
from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

from bookfriend.app.runtime import ProductionHarness, SessionBusy
from bookfriend.harness.session.types import (
    CorruptSessionError,
    SessionError,
    SessionNotFoundError,
    SessionValidationError,
)

log = logging.getLogger(__name__)

_CORRUPT_SESSION_DETAIL = "session store is corrupted"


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
    def submit_message(session_id: str, body: dict) -> JSONResponse:
        text = str(body.get("text") or "").strip()
        if not text:
            raise HTTPException(status_code=400, detail="text must not be empty")
        client_message_id = body.get("clientMessageId")
        try:
            harness.submit(
                session_id,
                text,
                client_message_id=(
                    client_message_id
                    if isinstance(client_message_id, str) and client_message_id
                    else None
                ),
            )
        except SessionBusy as error:
            raise HTTPException(status_code=409, detail=str(error)) from None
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
    def list_models() -> JSONResponse:
        return JSONResponse(harness.models_overview())

    @router.post("/api/models/select")
    def select_model(body: dict) -> JSONResponse:
        alias = str(body.get("alias") or "").strip()
        if not alias:
            raise HTTPException(status_code=400, detail="alias must not be empty")
        try:
            return JSONResponse(harness.set_model(alias))
        except SessionBusy as error:
            raise HTTPException(status_code=409, detail=str(error)) from None
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from None

    return router


__all__ = ["create_production_router"]
