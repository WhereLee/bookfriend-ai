
from __future__ import annotations

import asyncio
import logging
import os
from typing import Callable

from fastapi import (
    APIRouter,
    FastAPI,
    HTTPException,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import JSONResponse

from ..callbacks import note_failure, run_callback
from .controller import HarnessSessionService, ServiceError
from .mux import MuxConnection
from .outbox import Outbox, OutboxOverflow
from .principal import Principal
from .protocol import PROJECTION_KEYS, item_frame
from .jobs import JobControlService, register_job_routes
from .subagent import SubagentControlService, register_subagent_routes

log = logging.getLogger(__name__)

PrincipalResolver = Callable[[WebSocket], "str | Principal"]
TraceHook = Callable[[str, dict], None]


def _default_principal(_websocket: WebSocket) -> str:
    return "owner"


def create_router(
    service: HarnessSessionService,
    principal_resolver: PrincipalResolver | None = None,
    http_principal: str | Principal = "owner",
    trace: TraceHook | None = None,
    subagents: SubagentControlService | None = None,
    jobs: JobControlService | None = None,
) -> APIRouter:
    router = APIRouter()
    resolve = principal_resolver or _default_principal
    register_subagent_routes(router, subagents, service, http_principal)
    register_job_routes(router, jobs, service, http_principal)

    def record(direction: str, frame: dict) -> None:
        if trace is None:
            return
        run_callback(
            trace,
            direction,
            frame,
            label="mux trace hook",
            logger=log,
        )

    def require_read(session_id: str) -> None:
        if not service.authorize(http_principal, session_id, "read"):
            raise HTTPException(status_code=403, detail="read access denied")

    @router.get("/api/harness/sessions/{session_id}")
    def session_snapshot(session_id: str) -> JSONResponse:
        require_read(session_id)
        try:
            return JSONResponse(service.snapshot(session_id))
        except ServiceError as error:
            raise HTTPException(status_code=404, detail=error.message) from None

    @router.get("/api/harness/sessions/{session_id}/pages")
    def session_page(
        session_id: str,
        streamId: str,
        generation: int,
        afterSeq: int = 0,
        keys: str | None = None,
    ) -> JSONResponse:
        require_read(session_id)
        if not streamId:
            raise HTTPException(
                status_code=400, detail="streamId must be non-empty"
            )
        if generation < 0:
            raise HTTPException(
                status_code=400, detail="generation must be non-negative"
            )
        key_tuple: tuple[str, ...] | None = None
        if keys is not None:
            requested = [
                key.strip() for key in keys.split(",") if key.strip()
            ]
            if any(key not in PROJECTION_KEYS for key in requested):
                raise HTTPException(
                    status_code=400, detail="keys must be projection keys"
                )
            key_tuple = tuple(dict.fromkeys(requested))
        try:
            page = service.read_page(
                session_id, afterSeq, keys=key_tuple
            )
        except ServiceError as error:
            status = {
                "STALE_CURSOR": 409,
                "NOT_FOUND": 404,
            }.get(error.code, 400)
            raise HTTPException(
                status_code=status, detail=error.message
            ) from None
        frame = item_frame(
            streamId, generation, page["seq"], page["patches"]
        )
        frame["repair"] = True
        return JSONResponse(frame)

    @router.websocket("/api/remote.mux")
    async def remote_mux(websocket: WebSocket) -> None:
        await websocket.accept()
        connection = MuxConnection(
            service,
            principal=resolve(websocket),
            max_streams=int(os.environ.get("BOOKFRIEND_MUX_MAX_STREAMS", "64")),
        )
        loop = asyncio.get_running_loop()
        closed = False
        shutdown_task: asyncio.Task[None] | None = None
        sender_task: asyncio.Task[None] | None = None

        async def close_slow_consumer() -> None:
            if sender_task is not None and not sender_task.done():
                sender_task.cancel()
                try:
                    await sender_task
                except asyncio.CancelledError:
                    pass
                except Exception as error:
                    note_failure("mux sender shutdown", error, logger=log)
            log.warning(
                "mux outbox overflow; closing slow consumer; %s",
                outbox.snapshot(),
            )
            try:
                await websocket.close()
            except Exception as error:
                note_failure("mux websocket close", error, logger=log)

        def on_overflow() -> None:
            nonlocal shutdown_task
            if shutdown_task is None:
                shutdown_task = loop.create_task(close_slow_consumer())

        async def await_overflow_shutdown() -> None:
            if shutdown_task is None:
                return
            try:
                await shutdown_task
            except asyncio.CancelledError:
                if not shutdown_task.cancelled():
                    raise
            except Exception as error:
                note_failure("mux overflow shutdown", error, logger=log)

        outbox = Outbox.from_env(on_overflow=on_overflow)

        def push_emit(session_id: str) -> None:
            if closed:
                return
            for item in connection.emit(session_id):
                outbox.enqueue(item)

        def on_session_event(session_id: str) -> None:
            loop.call_soon_threadsafe(push_emit, session_id)

        def push_live(session_id: str, payload: dict) -> None:
            if closed:
                return
            for item in connection.live(session_id, payload):
                outbox.enqueue(item)

        def on_live_event(session_id: str, payload: dict) -> None:
            loop.call_soon_threadsafe(push_live, session_id, payload)

        unsubscribe = service.subscribe(on_session_event)
        unsubscribe_live = service.subscribe_live(on_live_event)

        async def sender() -> None:
            try:
                while True:
                    item = await outbox.get()
                    if item is None:
                        return
                    record("out", item)
                    await websocket.send_json(item)
            except OutboxOverflow:
                return
            except asyncio.CancelledError:
                raise
            except Exception as error:
                note_failure("mux sender", error, logger=log)
                try:
                    await websocket.close()
                except Exception as close_error:
                    note_failure(
                        "mux websocket close", close_error, logger=log
                    )
                raise

        sender_task = asyncio.create_task(sender())
        try:
            while True:
                try:
                    frame = await websocket.receive_json()
                except WebSocketDisconnect:
                    break
                except Exception as error:
                    note_failure("mux receive loop", error, logger=log)
                    for item in connection.handle({"type": "__invalid__"}):
                        outbox.enqueue(item)
                    break
                record("in", frame)
                for item in connection.handle(frame):
                    outbox.enqueue(item)
                for item in connection.emit_all():
                    outbox.enqueue(item)
        finally:
            closed = True
            unsubscribe()
            unsubscribe_live()
            await await_overflow_shutdown()
            for item in connection.close():
                outbox.enqueue(item)
            outbox.close()
            await await_overflow_shutdown()
            try:
                await asyncio.wait_for(sender_task, timeout=5)
            except asyncio.TimeoutError:
                sender_task.cancel()
                try:
                    await sender_task
                except asyncio.CancelledError:
                    pass
                except Exception as error:
                    note_failure("mux sender shutdown", error, logger=log)
            except asyncio.CancelledError:
                if not sender_task.cancelled():
                    raise
            except Exception as error:
                note_failure("mux sender shutdown", error, logger=log)

    return router


def create_app(
    service: HarnessSessionService,
    principal_resolver: PrincipalResolver | None = None,
    http_principal: str | Principal = "owner",
    trace: TraceHook | None = None,
    subagents: SubagentControlService | None = None,
    jobs: JobControlService | None = None,
) -> FastAPI:
    app = FastAPI(title="BookFriend Harness API")
    app.include_router(
        create_router(
            service, principal_resolver, http_principal, trace, subagents, jobs
        )
    )
    return app


__all__ = [
    "PrincipalResolver",
    "TraceHook",
    "create_app",
    "create_router",
]
