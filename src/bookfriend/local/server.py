from __future__ import annotations

import asyncio
import json
import queue
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ..harness.session.types import SessionNotFoundError, SessionValidationError
from .config import LocalSettings
from .runtime import LocalRuntime

WEB_DIR = Path(__file__).with_name("web")


class CreateSessionRequest(BaseModel):
    title: str = ""


class SendMessageRequest(BaseModel):
    text: str


def _sse(payload: dict) -> str:
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def create_app(
    runtime: LocalRuntime | None = None,
    settings: LocalSettings | None = None,
) -> FastAPI:
    settings = settings or (runtime.settings if runtime else LocalSettings.from_env())
    runtime = runtime or LocalRuntime(settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        runtime.close()

    app = FastAPI(
        title="Local Harness",
        version="0.3.0",
        lifespan=lifespan,
    )
    app.state.runtime = runtime

    @app.get("/api/health")
    def health() -> dict:
        primary = runtime.settings.primary
        return {
            "ok": True,
            "mode": "local-single-user",
            "modelConfigured": runtime.model_configured,
            "provider": primary.provider,
            "model": primary.model,
            "protocol": primary.protocol,
            "contextWindow": runtime.context_window,
            "dataDir": str(runtime.settings.data_dir),
        }

    @app.get("/api/sessions")
    def list_sessions() -> dict:
        return {"sessions": runtime.list_sessions()}

    @app.post("/api/sessions", status_code=201)
    def create_session(body: CreateSessionRequest | None = None) -> dict:
        title = body.title if body is not None else ""
        return runtime.create_session(title)

    @app.get("/api/sessions/{session_id}")
    def get_session(session_id: str) -> dict:
        try:
            return runtime.get_session(session_id)
        except SessionNotFoundError as exc:
            raise _not_found(exc) from exc
        except SessionValidationError as exc:
            raise _bad_request(exc) from exc

    @app.post("/api/sessions/{session_id}/messages", status_code=202)
    def send_message(session_id: str, body: SendMessageRequest) -> dict:
        try:
            return runtime.submit(session_id, body.text)
        except SessionNotFoundError as exc:
            raise _not_found(exc) from exc
        except SessionValidationError as exc:
            raise _bad_request(exc) from exc
        except ValueError as exc:
            raise _bad_request(exc) from exc
        except RuntimeError as exc:
            raise _unavailable(exc) from exc

    @app.post("/api/sessions/{session_id}/cancel")
    def cancel(session_id: str) -> dict:
        try:
            return {"cancelled": runtime.cancel(session_id)}
        except SessionNotFoundError as exc:
            raise _not_found(exc) from exc
        except SessionValidationError as exc:
            raise _bad_request(exc) from exc

    @app.post("/api/sessions/{session_id}/compact")
    def compact(session_id: str) -> dict:
        try:
            return runtime.compact(session_id)
        except SessionNotFoundError as exc:
            raise _not_found(exc) from exc
        except SessionValidationError as exc:
            raise _bad_request(exc) from exc
        except RuntimeError as exc:
            raise _unavailable(exc) from exc

    @app.delete("/api/sessions/{session_id}", status_code=204)
    def delete_session(session_id: str) -> Response:
        try:
            runtime.delete_session(session_id)
        except SessionNotFoundError as exc:
            raise _not_found(exc) from exc
        except SessionValidationError as exc:
            raise _bad_request(exc) from exc
        return Response(status_code=204)

    @app.get("/api/sessions/{session_id}/events")
    async def session_events(session_id: str, request: Request) -> StreamingResponse:
        try:
            subscriber, unsubscribe = runtime.subscribe(session_id)
            snapshot = runtime.get_session(session_id)
        except SessionNotFoundError as exc:
            raise _not_found(exc) from exc
        except SessionValidationError as exc:
            raise _bad_request(exc) from exc

        async def stream() -> AsyncIterator[str]:
            try:
                yield _sse({"type": "snapshot", **snapshot})
                last_ping = time.monotonic()
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        payload = subscriber.get_nowait()
                    except queue.Empty:
                        if time.monotonic() - last_ping >= 10.0:
                            yield ": ping\n\n"
                            last_ping = time.monotonic()
                        await asyncio.sleep(0.05)
                        continue
                    yield _sse(payload)
                    if payload.get("type") == "closed":
                        break
            finally:
                unsubscribe()

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    if WEB_DIR.is_dir():

        @app.get("/")
        def index() -> FileResponse:
            return FileResponse(WEB_DIR / "index.html")

        app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    else:

        @app.get("/")
        def index() -> dict:
            return {
                "service": "local-harness",
                "message": "web frontend not installed",
            }

    return app


def _not_found(exc: Exception) -> Exception:
    from fastapi import HTTPException

    return HTTPException(status_code=404, detail=str(exc))


def _bad_request(exc: Exception) -> Exception:
    from fastapi import HTTPException

    return HTTPException(status_code=400, detail=str(exc))


def _unavailable(exc: Exception) -> Exception:
    from fastapi import HTTPException

    return HTTPException(status_code=503, detail=str(exc))


__all__ = ["create_app"]
