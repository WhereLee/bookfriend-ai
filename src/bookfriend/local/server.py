from __future__ import annotations

import asyncio
import json
import queue
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Mapping
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ..harness.session.types import (
    CorruptSessionError,
    SessionAlreadyOwnedError,
    SessionNotFoundError,
    SessionValidationError,
    UnsupportedSessionVersionError,
)
from ..novel.errors import NovelError
from ..novel.service import NovelLibrary
from .config import LocalSettings, LOOPBACK_HOSTS
from .errors import (
    LocalError,
    LocalValidationError,
    error_spec,
    http_error_envelope,
    sse_error_payload,
)
from .novel_api import (
    UPLOAD_BODY_LIMIT_BYTES,
    UPLOAD_PATH,
    create_novel_router,
)
from .novel_domain import create_novel_domain
from .novel_mode import DEFAULT_NOVEL_MODE, normalize_novel_mode
from .runtime import LocalRuntime, view_derived_fields

WEB_DIR = Path(__file__).with_name("web")


class CreateSessionRequest(BaseModel):
    title: str = ""
    bookId: str | None = None
    mode: str | None = None


class SendMessageRequest(BaseModel):
    text: str


class ApprovalDecisionRequest(BaseModel):
    decision: str


class JobKillRequest(BaseModel):
    reason: str | None = None


def _sse(payload: dict) -> str:
    data = json.dumps(payload, ensure_ascii=False)
    event_id = payload.get("seq")
    prefix = f"id: {event_id}\n" if isinstance(event_id, int) else ""
    return prefix + "data: " + data + "\n\n"


def _json_error(code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=error_spec(code).http_status,
        content=http_error_envelope(code, message),
    )


def _header(scope: dict[str, Any], name: str) -> str | None:
    target = name.lower().encode("latin-1")
    for key, value in scope.get("headers", ()):
        if key.lower() == target:
            try:
                return value.decode("latin-1")
            except UnicodeDecodeError:
                return None
    return None


def _hostname(value: str) -> str:
    host = value.strip().lower()
    if not host:
        return ""
    if host.startswith("["):
        end = host.find("]")
        if end > 0:
            return host[1:end]
        return ""
    if host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host


def _port(value: str, scheme: str) -> int | None:
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.port is not None:
        return parsed.port
    if scheme == "https":
        return 443
    if scheme == "http":
        return 80
    return None


def _is_cross_site_document_navigation(scope: dict[str, Any]) -> bool:
    method = str(scope.get("method", "GET")).upper()
    if method not in {"GET", "HEAD"}:
        return False
    path = str(scope.get("path", "/"))
    if path == "/api" or path.startswith("/api/"):
        return False
    mode = (_header(scope, "sec-fetch-mode") or "").strip().lower()
    dest = (_header(scope, "sec-fetch-dest") or "").strip().lower()
    return mode == "navigate" and dest == "document"


class _SecurityMiddleware:
    def __init__(
        self,
        app: Any,
        *,
        settings: LocalSettings,
        body_limit_overrides: Mapping[str, int] | None = None,
    ) -> None:
        self.app = app
        self.settings = settings
        self.body_limit_overrides = dict(body_limit_overrides or {})
        self.allowed_hosts = set(LOOPBACK_HOSTS) | {settings.host}

    async def _reject(
        self,
        send: Any,
        code: str,
        message: str,
    ) -> None:
        body = json.dumps(
            http_error_envelope(code, message),
            ensure_ascii=False,
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": error_spec(code).http_status,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (b"x-content-type-options", b"nosniff"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Any,
        send: Any,
    ) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        host_header = _header(scope, "host")
        if not host_header or _hostname(host_header) not in self.allowed_hosts:
            await self._reject(
                send,
                "HOST_NOT_ALLOWED",
                "host is not an allowed local loopback host",
            )
            return
        site = _header(scope, "sec-fetch-site")
        if (
            site is not None
            and site.strip().lower() not in {"same-origin", "none"}
            and not _is_cross_site_document_navigation(scope)
        ):
            await self._reject(
                send,
                "CROSS_SITE_BLOCKED",
                "cross-site requests are not allowed",
            )
            return
        origin = _header(scope, "origin")
        if origin is not None:
            try:
                parsed = urlsplit(origin)
            except ValueError:
                parsed = None
            if (
                parsed is None
                or parsed.scheme not in {"http", "https"}
                or parsed.hostname is None
                or parsed.hostname.lower() not in self.allowed_hosts
            ):
                await self._reject(
                    send,
                    "ORIGIN_NOT_ALLOWED",
                    "origin is not an allowed local origin",
                )
                return
            origin_port = _port(origin, parsed.scheme)
            host_port = _port(
                f"http://{host_header}",
                parsed.scheme,
            )
            if origin_port not in {self.settings.port, host_port}:
                await self._reject(
                    send,
                    "ORIGIN_NOT_ALLOWED",
                    "origin does not match the local service port",
                )
                return
        body = bytearray()
        limit = self.body_limit_overrides.get(
            str(scope.get("path", "")),
            self.settings.max_body_bytes,
        )
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > limit:
                await self._reject(
                    send,
                    "REQUEST_TOO_LARGE",
                    f"request body exceeds {limit} bytes",
                )
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break
        sent = False

        async def replay_receive() -> dict[str, Any]:
            nonlocal sent
            if not sent:
                sent = True
                return {
                    "type": "http.request",
                    "body": bytes(body),
                    "more_body": False,
                }
            return await receive()

        await self.app(scope, replay_receive, send)


def create_app(
    runtime: LocalRuntime | None = None,
    settings: LocalSettings | None = None,
) -> FastAPI:
    settings = settings or (runtime.settings if runtime else LocalSettings.from_env())
    library = NovelLibrary(settings.data_dir)
    runtime = runtime or LocalRuntime(
        settings,
        domains=(
            create_novel_domain(
                library,
                orchestration_enabled=settings.subagents_enabled,
            ),
        ),
    )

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
    app.add_middleware(
        _SecurityMiddleware,
        settings=settings,
        body_limit_overrides={UPLOAD_PATH: UPLOAD_BODY_LIMIT_BYTES},
    )
    app.include_router(create_novel_router(library))

    @app.exception_handler(LocalError)
    async def local_error_handler(_request: Request, exc: LocalError) -> JSONResponse:
        return _json_error(exc.code, str(exc))

    @app.exception_handler(SessionNotFoundError)
    async def not_found_handler(
        _request: Request, exc: SessionNotFoundError
    ) -> JSONResponse:
        return _json_error("SESSION_NOT_FOUND", str(exc))

    @app.exception_handler(SessionValidationError)
    async def validation_handler(
        _request: Request, exc: SessionValidationError
    ) -> JSONResponse:
        return _json_error("INVALID_SESSION", str(exc))

    @app.exception_handler(SessionAlreadyOwnedError)
    async def owned_handler(
        _request: Request, exc: SessionAlreadyOwnedError
    ) -> JSONResponse:
        return _json_error("SESSION_BUSY", str(exc))

    @app.exception_handler(CorruptSessionError)
    async def corrupt_handler(
        _request: Request, exc: CorruptSessionError
    ) -> JSONResponse:
        return _json_error("SESSION_CORRUPT", str(exc))

    @app.exception_handler(UnsupportedSessionVersionError)
    async def version_handler(
        _request: Request, exc: UnsupportedSessionVersionError
    ) -> JSONResponse:
        return _json_error("SESSION_VERSION_UNSUPPORTED", str(exc))

    @app.get("/api/health")
    def health() -> dict:
        profile = runtime.effective_profile
        route = profile.routes[0] if profile is not None else settings.primary
        routes = []
        for endpoint in profile.routes if profile is not None else ():
            routes.append(
                {
                    "provider": endpoint.provider,
                    "model": endpoint.model,
                    "protocol": endpoint.protocol,
                    "contextWindow": endpoint.context_window,
                    "maxOutputTokens": endpoint.max_output_tokens,
                }
            )
        derived = view_derived_fields(
            settings,
            profile,
            model_configured=runtime.model_configured,
            fallback_to_primary=True,
        )
        return {
            "ok": True,
            "mode": "local-single-user",
            "modelConfigured": derived["modelConfigured"],
            "provider": route.provider,
            "model": route.model,
            "protocol": route.protocol,
            "contextWindow": derived["contextWindow"],
            "maxOutputTokens": derived["maxOutputTokens"],
            "routes": routes,
            "compactEnabled": derived["compactEnabled"],
            "compactThresholdTokens": derived["compactThresholdTokens"],
            "compactRetainTokens": derived["compactRetainTokens"],
            "compactSummaryMaxTokens": derived["compactSummaryMaxTokens"],
            "headroomTokens": derived["headroomTokens"],
            "maxParallelTools": settings.max_parallel_tools,
            "maxBodyBytes": settings.max_body_bytes,
            "instructions": runtime.instructions_info(),
            "circuit": runtime.circuit_metrics(),
            "approval": {
                "enabled": True,
                "mode": "web" if runtime.web_approvals else "custom",
            },
            "orchestration": runtime.orchestration_info(),
        }

    @app.get("/api/sessions")
    def list_sessions() -> dict:
        return {"sessions": runtime.list_sessions()}

    @app.post("/api/sessions", status_code=201)
    def create_session(body: CreateSessionRequest | None = None) -> dict:
        title = body.title if body is not None else ""
        book_id: str | None = None
        if body is not None and body.bookId is not None:
            raw = body.bookId.strip()
            if raw:
                try:
                    library.book_meta(raw)
                except NovelError as exc:
                    if exc.code == "BOOK_NOT_FOUND":
                        raise LocalError(exc.message, code="BOOK_NOT_FOUND") from exc
                    raise LocalValidationError(exc.message) from exc
                book_id = raw
        mode = DEFAULT_NOVEL_MODE
        if body is not None and body.mode is not None and body.mode.strip():
            normalized_mode = normalize_novel_mode(body.mode)
            if normalized_mode is None:
                raise LocalValidationError("mode must be regular or research")
            mode = normalized_mode
        return runtime.create_session(title, book_id=book_id, mode=mode)

    @app.get("/api/sessions/{session_id}")
    def get_session(session_id: str) -> dict:
        return runtime.get_session(session_id)

    @app.post("/api/sessions/{session_id}/messages", status_code=202)
    def send_message(session_id: str, body: SendMessageRequest) -> dict:
        if not body.text.strip():
            raise LocalValidationError("message must not be empty")
        return runtime.submit(session_id, body.text)

    @app.post("/api/sessions/{session_id}/cancel")
    def cancel(session_id: str) -> dict:
        return {"cancelled": runtime.cancel(session_id)}

    @app.post("/api/sessions/{session_id}/resume")
    def resume(session_id: str) -> dict:
        return runtime.resume(session_id)

    @app.post("/api/sessions/{session_id}/compact")
    def compact(session_id: str) -> dict:
        return runtime.compact(session_id)

    @app.post("/api/sessions/{session_id}/approvals/{approval_id}")
    def resolve_approval(
        session_id: str,
        approval_id: str,
        body: ApprovalDecisionRequest,
    ) -> dict:
        return runtime.resolve_approval(session_id, approval_id, body.decision)

    @app.get("/api/sessions/{session_id}/subagents")
    def list_subagents(session_id: str) -> dict:
        runtime.get_session(session_id)
        return runtime.subagents_info(session_id)

    @app.get("/api/sessions/{session_id}/subagents/{child_id}")
    def get_subagent(session_id: str, child_id: str) -> dict:
        return runtime.get_subagent(session_id, child_id)

    @app.get("/api/sessions/{session_id}/jobs")
    def list_jobs(session_id: str) -> dict:
        runtime.get_session(session_id)
        return runtime.jobs_info(session_id)

    @app.post("/api/sessions/{session_id}/jobs/{job_id}/kill")
    def kill_job(
        session_id: str,
        job_id: str,
        body: JobKillRequest | None = None,
    ) -> dict:
        reason = body.reason if body is not None else None
        return runtime.kill_job(session_id, job_id, reason)

    @app.delete("/api/sessions/{session_id}", status_code=204)
    def delete_session(session_id: str) -> Response:
        runtime.delete_session(session_id)
        return Response(status_code=204)

    @app.get("/api/sessions/{session_id}/events")
    async def session_events(session_id: str, request: Request) -> StreamingResponse:
        subscriber, unsubscribe = runtime.subscribe(session_id)
        try:
            snapshot = runtime.get_session(session_id)
        except Exception:
            unsubscribe()
            raise
        snapshot_seq = snapshot.get("streamSeq", 0)

        async def stream() -> AsyncIterator[str]:
            try:
                yield _sse({"type": "snapshot", **snapshot})
                last_ping = time.monotonic()
                while True:
                    if subscriber.overflow:
                        yield _sse(
                            sse_error_payload(
                                session_id,
                                "SSE_OVERFLOW",
                                "subscriber queue overflowed; reconnect for "
                                "a fresh snapshot",
                            )
                        )
                        break
                    if await request.is_disconnected():
                        break
                    try:
                        payload = subscriber.get_nowait()
                    except queue.Empty:
                        if (
                            time.monotonic() - last_ping
                            >= settings.sse_heartbeat_s
                        ):
                            yield ": ping\n\n"
                            last_ping = time.monotonic()
                        await asyncio.sleep(settings.sse_poll_s)
                        continue
                    if (
                        payload.get("type") != "closed"
                        and isinstance(payload.get("seq"), int)
                        and payload["seq"] <= snapshot_seq
                    ):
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
                "X-Content-Type-Options": "nosniff",
            },
        )

    if WEB_DIR.is_dir():

        @app.get("/")
        def index() -> FileResponse:
            return FileResponse(
                WEB_DIR / "index.html",
                headers={
                    "X-Frame-Options": "DENY",
                    "Content-Security-Policy": "frame-ancestors 'none'",
                },
            )

        app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    else:

        @app.get("/")
        def index() -> dict:
            return {
                "service": "local-harness",
                "message": "web frontend not installed",
            }

    return app


__all__ = ["create_app"]
