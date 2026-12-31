from __future__ import annotations

import asyncio
import json
import logging
import queue
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Mapping, Sequence
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, File, Request, UploadFile
from fastapi.exception_handlers import (
    http_exception_handler as _default_http_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..harness.domain import DomainPack
from ..harness.session.types import (
    CorruptSessionError,
    SessionAlreadyOwnedError,
    SessionNotFoundError,
    SessionValidationError,
    UnsupportedSessionVersionError,
)
from .config import LocalSettings, LOOPBACK_HOSTS
from .cloud import CLOUD_PROVIDER
from .errors import (
    CloudError,
    LocalError,
    LocalValidationError,
    error_spec,
    http_error_envelope,
    sse_error_payload,
)
from .features import LocalFeature, SessionPolicy
from .runtime import LocalRuntime, view_derived_fields

log = logging.getLogger(__name__)

WEB_DIR = Path(__file__).with_name("web")
_PREFIX_ROUTE_ERRORS: dict[int, tuple[str, str]] = {
    404: ("NOT_FOUND", "接口不存在。"),
    405: ("METHOD_NOT_ALLOWED", "接口不支持该请求方法。"),
}


class CreateSessionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    title: str = ""
    metadata: dict[str, Any] | None = None


class RenameSessionRequest(BaseModel):
    title: str


class SendMessageRequest(BaseModel):
    text: str
    messageId: str | None = None


class ApprovalDecisionRequest(BaseModel):
    decision: str


class SelectModelRequest(BaseModel):
    provider: str
    model: str
    protocol: str | None = None


class JobKillRequest(BaseModel):
    reason: str | None = None


class CloudConnectStartRequest(BaseModel):
    clientName: str = "BookFriend"


class CloudTokenRequest(BaseModel):
    token: str


class CloudOrderRequest(BaseModel):
    productCode: str


class CloudPasswordRequest(BaseModel):
    currentPassword: str
    newPassword: str


class CloudPlanChangeRequest(BaseModel):
    planCode: str


class CloudTicketCreateRequest(BaseModel):
    category: str
    subject: str
    description: str
    requestId: str | None = None
    orderNo: str | None = None


class CloudTicketMessageRequest(BaseModel):
    body: str


class CloudSatisfactionRequest(BaseModel):
    satisfied: bool
    note: str | None = None


class CloudKbFeedbackRequest(BaseModel):
    helpful: bool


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


def _json_values_differ(left: Any, right: Any) -> bool:
    try:
        return json.dumps(
            left,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ) != json.dumps(
            right,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError):
        return True


def request_shutdown(app: Any) -> None:
    seen: set[int] = set()
    current = app
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        state = getattr(current, "state", None)
        event = getattr(state, "shutdown_event", None)
        if isinstance(event, threading.Event):
            event.set()
            return
        current = getattr(current, "app", None)


class LocalServer(uvicorn.Server):
    async def shutdown(self, sockets: Any = None) -> None:
        request_shutdown(
            getattr(self.config, "loaded_app", None)
            or self.config.app
        )
        await super().shutdown(sockets=sockets)


def _install_shutdown_signals(shutdown: threading.Event) -> Any:
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    import signal

    previous: dict[int, Any] = {}

    def handler(signum: int, frame: Any) -> None:
        shutdown.set()
        prior = previous.get(signum)
        if callable(prior):
            prior(signum, frame)

    for name in ("SIGINT", "SIGTERM"):
        signum = getattr(signal, name, None)
        if signum is None:
            continue
        try:
            current = signal.getsignal(signum)
            if not callable(current):
                continue
            signal.signal(signum, handler)
            previous[signum] = current
        except (OSError, ValueError):
            continue

    def restore() -> None:
        for signum, current in previous.items():
            try:
                signal.signal(signum, current)
            except (OSError, ValueError):
                continue

    return restore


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
        parsed_port = parsed.port
    except ValueError:
        return None
    if parsed_port is not None:
        return parsed_port
    if scheme == "https":
        return 443
    if scheme == "http":
        return 80
    return None


def _valid_host_header(value: str) -> bool:
    host = value.strip()
    if (
        not host
        or host != value
        or any(char in host for char in "@/\\?#")
        or any(char.isspace() for char in host)
    ):
        return False
    if host.startswith("["):
        end = host.find("]")
        if end <= 0:
            return False
        rest = host[end + 1 :]
        if not rest:
            return True
        return (
            rest.startswith(":")
            and rest[1:].isdigit()
            and 0 <= int(rest[1:]) <= 65535
        )
    if host.count(":") > 1:
        return False
    if ":" in host:
        name, port = host.rsplit(":", 1)
        return bool(name) and port.isdigit() and 0 <= int(port) <= 65535
    return True


def _is_cross_site_document_navigation(scope: dict[str, Any]) -> bool:
    method = str(scope.get("method", "GET")).upper()
    if method not in {"GET", "HEAD"}:
        return False
    path = str(scope.get("path", "/"))
    if path != "/":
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
        if (
            not host_header
            or not _valid_host_header(host_header)
            or _hostname(host_header) not in self.allowed_hosts
        ):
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
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path
                or parsed.query
                or parsed.fragment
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


def _route_keys(router: Any) -> list[tuple[str, str]]:
    keys: list[tuple[str, str]] = []
    for route in getattr(router, "routes", ()):
        path = getattr(route, "path", None)
        if not isinstance(path, str) or not path:
            raise ValueError("feature router contains a route without a path")
        methods = getattr(route, "methods", None)
        if methods:
            for method in methods:
                keys.append((str(method).upper(), path))
        else:
            keys.append(("*", path))
    return keys


def _prepare_features(
    features: Sequence[LocalFeature],
) -> tuple[
    list[LocalFeature],
    list[DomainPack],
    list[Any],
    dict[str, int],
    SessionPolicy | None,
    tuple[str, ...],
]:
    feature_list: list[LocalFeature] = []
    domains: list[DomainPack] = []
    routers: list[Any] = []
    overrides: dict[str, int] = {}
    error_prefixes: list[str] = []
    policy: SessionPolicy | None = None
    names: set[str] = set()
    domain_ids: set[str] = set()
    route_keys: set[tuple[str, str]] = set()
    for feature in features or ():
        if not isinstance(feature, LocalFeature):
            raise ValueError("features must contain LocalFeature values")
        if not isinstance(feature.name, str) or not feature.name.strip():
            raise ValueError("feature name must be a non-empty string")
        if feature.name in names:
            raise ValueError(f"duplicate feature name: {feature.name}")
        names.add(feature.name)
        feature_list.append(feature)
        for domain in feature.domains:
            if not isinstance(domain, DomainPack):
                raise ValueError(
                    f"feature {feature.name!r} domains must be DomainPack values"
                )
            if not isinstance(domain.id, str) or not domain.id:
                raise ValueError(
                    f"feature {feature.name!r} has an invalid domain id"
                )
            if domain.id in domain_ids:
                raise ValueError(f"duplicate domain id: {domain.id}")
            domain_ids.add(domain.id)
            domains.append(domain)
        for router in feature.routers:
            if router is None or not hasattr(router, "routes"):
                raise ValueError(
                    f"feature {feature.name!r} routers must be APIRouter values"
                )
            for key in _route_keys(router):
                if key in route_keys:
                    raise ValueError(
                        f"duplicate feature route: {key[0]} {key[1]}"
                    )
                route_keys.add(key)
            routers.append(router)
        if feature.session_policy is not None:
            if policy is not None:
                raise ValueError("multiple session policies are not supported")
            policy = feature.session_policy
        if not isinstance(feature.body_limit_overrides, Mapping):
            raise ValueError(
                f"feature {feature.name!r} body_limit_overrides must be a mapping"
            )
        for path, limit in feature.body_limit_overrides.items():
            if not isinstance(path, str) or not path:
                raise ValueError(
                    f"feature {feature.name!r} has an invalid body limit path"
                )
            if (
                isinstance(limit, bool)
                or not isinstance(limit, int)
                or limit <= 0
            ):
                raise ValueError(
                    f"feature {feature.name!r} has an invalid body limit for {path}"
                )
            if path in overrides:
                raise ValueError(f"duplicate body limit override for {path}")
            overrides[path] = limit
        if not isinstance(feature.error_prefixes, tuple):
            raise ValueError(
                f"feature {feature.name!r} error_prefixes must be a tuple"
            )
        for prefix in feature.error_prefixes:
            if (
                not isinstance(prefix, str)
                or not prefix.startswith("/")
                or prefix == "/"
                or prefix.endswith("/")
            ):
                raise ValueError(
                    f"feature {feature.name!r} has an invalid error prefix"
                )
            if prefix in error_prefixes:
                raise ValueError(f"duplicate error prefix: {prefix}")
            error_prefixes.append(prefix)
    return feature_list, domains, routers, overrides, policy, tuple(error_prefixes)


def _path_under_prefix(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(f"{prefix}/")


def _resolve_runtime(
    runtime: LocalRuntime | None,
    settings: LocalSettings | None,
    domains: Sequence[DomainPack],
    policy: Any,
) -> tuple[LocalRuntime, LocalSettings, bool]:
    owned_runtime = runtime is None
    if runtime is not None:
        if not isinstance(runtime, LocalRuntime):
            raise ValueError("runtime must be a LocalRuntime instance")
        if settings is not None and settings != runtime.settings:
            raise ValueError("settings must match runtime.settings")
        effective_settings = runtime.settings
        for domain in domains:
            bound = runtime._domains.get(domain.id)
            if bound is not domain:
                raise ValueError(
                    f"runtime does not have feature domain {domain.id!r} bound"
                )
        if policy is not None and runtime._session_policy is not policy:
            raise ValueError(
                "runtime session policy does not match feature policy"
            )
    else:
        effective_settings = settings or LocalSettings.from_env()
        runtime = LocalRuntime(
            effective_settings,
            domains=tuple(domains),
            session_policy=policy,
        )
    return runtime, effective_settings, owned_runtime


def _attach_lifecycles(
    features: Sequence[Any], runtime: LocalRuntime, owned_runtime: bool
) -> list[Any]:
    attached_lifecycles: list[Any] = []
    try:
        for feature in features:
            lifecycle = getattr(feature, "lifecycle", None)
            if lifecycle is None:
                continue
            lifecycle.attach(runtime)
            attached_lifecycles.append(lifecycle)
    except Exception:
        for lifecycle in reversed(attached_lifecycles):
            try:
                lifecycle.close()
            except Exception:
                log.warning("closing feature lifecycle after attach failure", exc_info=True)
        if owned_runtime:
            runtime.close()
        raise
    return attached_lifecycles


def _install_exception_handlers(app: FastAPI, error_prefixes: Any) -> None:
    @app.exception_handler(LocalError)
    async def local_error_handler(_request: Request, exc: LocalError) -> JSONResponse:
        return _json_error(exc.code, str(exc))

    @app.exception_handler(RequestValidationError)
    async def request_validation_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = exc.errors()
        first = errors[0] if errors else {}
        location = ".".join(str(part) for part in first.get("loc", ()))
        reason = first.get("msg") or "invalid request"
        message = f"{location}: {reason}" if location else str(reason)
        return _json_error("INVALID_REQUEST", message)

    @app.exception_handler(StarletteHTTPException)
    async def route_error_handler(
        request: Request, exc: StarletteHTTPException
    ) -> Response:
        path = request.url.path
        routed_error = _PREFIX_ROUTE_ERRORS.get(exc.status_code)
        if routed_error is not None and any(
            _path_under_prefix(path, prefix) for prefix in error_prefixes
        ):
            code, message = routed_error
            return JSONResponse(
                status_code=exc.status_code,
                content={
                    "detail": message,
                    "error": {
                        "code": code,
                        "message": message,
                        "retryable": False,
                    },
                },
                headers=exc.headers,
            )
        return await _default_http_exception_handler(request, exc)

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


def _build_health_payload(runtime: LocalRuntime, settings: LocalSettings) -> dict:
        cloud = getattr(runtime, "cloud", None)
        profile = runtime.effective_profile
        route = runtime.active_endpoint
        routes = []
        for endpoint in profile.routes if profile is not None else ():
            entry = {
                "provider": endpoint.provider,
                "model": endpoint.model,
                "protocol": endpoint.protocol,
                "contextWindow": endpoint.context_window,
                "maxOutputTokens": endpoint.max_output_tokens,
            }
            if endpoint.provider == CLOUD_PROVIDER:
                entry["cloud"] = True
            routes.append(entry)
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
            "modelSelectionWarning": runtime.model_selection_warning,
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
            "cloud": {
                "configured": bool(cloud is not None and cloud.configured),
                "connected": bool(cloud is not None and cloud.connected),
                "modelCount": (
                    len(cloud.chat_models()) if cloud is not None else 0
                ),
            },
        }


def _dormant_cloud_status() -> dict[str, Any]:
    return {
        "configured": False,
        "connected": False,
        "mode": None,
        "baseUrl": None,
        "account": None,
        "models": [],
        "ignoredModels": 0,
        "wallet": None,
        "subscription": None,
        "recentUsage": None,
        "notices": None,
        "noticesError": None,
        "products": None,
        "capabilities": {
            "wallet": False,
            "usage": False,
            "notices": False,
            "orders": False,
            "account": False,
            "tickets": False,
        },
        "login": None,
        "lastError": None,
    }


def _cloud_not_configured() -> CloudError:
    return CloudError(
        "云端服务未配置：请设置 BOOKFRIEND_CLOUD_BASE_URL 后重启本地服务。",
        code="CLOUD_NOT_CONFIGURED",
    )


def _register_cloud_routes(
    app: FastAPI, runtime: LocalRuntime, settings: LocalSettings
) -> None:
    @app.get("/api/cloud/status")
    def cloud_status() -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            return _dormant_cloud_status()
        return cloud.status()

    @app.post("/api/cloud/connect/start")
    def cloud_connect_start(
        body: CloudConnectStartRequest | None = None,
    ) -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        client_name = (
            body.clientName if body is not None else "BookFriend"
        )
        return cloud.start_device_login(client_name)

    @app.post("/api/cloud/connect/poll")
    def cloud_connect_poll() -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return cloud.poll_login_once()

    @app.get("/api/cloud/connect/events")
    async def cloud_connect_events(request: Request) -> StreamingResponse:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()

        async def stream() -> AsyncIterator[str]:
            last: tuple[Any, ...] | None = None
            while True:
                if await request.is_disconnected():
                    return
                status = cloud.status()
                login = status.get("login") or {}
                pending = bool(login.get("pending"))
                key = (
                    status.get("connected"),
                    pending,
                    login.get("userCode"),
                    login.get("intervalS"),
                    login.get("error"),
                    status.get("lastError"),
                )
                if key != last:
                    payload = json.dumps(status, ensure_ascii=False)
                    yield f"event: status\ndata: {payload}\n\n"
                    last = key
                if status.get("connected") or not pending:
                    return
                await asyncio.sleep(0.25)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/cloud/token")
    def cloud_token(body: CloudTokenRequest) -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return cloud.save_service_token(body.token)

    @app.post("/api/cloud/disconnect")
    def cloud_disconnect() -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return cloud.disconnect()

    @app.post("/api/cloud/refresh")
    def cloud_refresh() -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return cloud.refresh()

    @app.post("/api/cloud/notices/{notice_id}/read")
    def cloud_notice_read(notice_id: int) -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return cloud.mark_notice_read(notice_id)

    @app.post("/api/cloud/notices/read-all")
    def cloud_notices_read_all() -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return cloud.mark_all_notices_read()

    @app.post("/api/cloud/orders")
    def cloud_create_order(body: CloudOrderRequest) -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return cloud.create_order(body.productCode)

    @app.get("/api/cloud/orders/{order_no}")
    def cloud_order_status(order_no: str) -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return cloud.order_status(order_no)

    @app.post("/api/cloud/password")
    def cloud_change_password(body: CloudPasswordRequest) -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return cloud.change_password(body.currentPassword, body.newPassword)

    @app.get("/api/cloud/sessions")
    def cloud_sessions() -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return {"sessions": cloud.list_sessions()}

    @app.delete("/api/cloud/sessions/{family_id}")
    def cloud_revoke_session(family_id: str) -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return {"sessions": cloud.revoke_session(family_id)}

    @app.post("/api/cloud/subscription/renew")
    def cloud_renew_subscription() -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return cloud.renew_subscription()

    @app.post("/api/cloud/subscription/change-plan")
    def cloud_change_plan(body: CloudPlanChangeRequest) -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return cloud.change_plan(body.planCode)

    @app.delete("/api/cloud/subscription/change-plan")
    def cloud_cancel_plan_change() -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return cloud.cancel_plan_change()

    @app.get("/api/cloud/tickets")
    def cloud_tickets(limit: int = 20) -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return cloud.tickets(limit)

    @app.post("/api/cloud/tickets")
    def cloud_create_ticket(body: CloudTicketCreateRequest) -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return cloud.create_ticket(
            body.category,
            body.subject,
            body.description,
            body.requestId,
            body.orderNo,
        )

    @app.get("/api/cloud/tickets/{ticket_no}")
    def cloud_ticket_detail(ticket_no: str) -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        detail = cloud.ticket_detail(ticket_no)
        if detail is None:
            raise LocalError("云端未找到这张工单。", code="NOT_FOUND")
        return detail

    @app.post("/api/cloud/tickets/{ticket_no}/messages")
    def cloud_reply_ticket(ticket_no: str, body: CloudTicketMessageRequest) -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return cloud.reply_ticket(ticket_no, body.body)

    @app.post("/api/cloud/tickets/{ticket_no}/attachments")
    async def cloud_upload_ticket_attachment(
        ticket_no: str, file: UploadFile = File(...)
    ) -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        content = await file.read(2 * 1024 * 1024 + 1)
        return cloud.upload_ticket_attachment(
            ticket_no,
            file.filename or "",
            file.content_type or "",
            content,
        )

    @app.get("/api/cloud/tickets/{ticket_no}/attachments/{attachment_id}")
    def cloud_ticket_attachment(ticket_no: str, attachment_id: int) -> Response:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        content_type, content = cloud.ticket_attachment(ticket_no, attachment_id)
        return Response(
            content=content,
            media_type=content_type,
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/cloud/tickets/{ticket_no}/satisfaction")
    def cloud_rate_ticket(ticket_no: str, body: CloudSatisfactionRequest) -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return cloud.rate_ticket(ticket_no, body.satisfied, body.note)

    @app.get("/api/cloud/kb")
    def cloud_kb_search(q: str = "") -> list:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return cloud.kb_search(q)

    @app.post("/api/cloud/kb/{article_id}/feedback")
    def cloud_kb_feedback(article_id: int, body: CloudKbFeedbackRequest) -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        return cloud.kb_feedback(article_id, body.helpful)

    @app.get("/api/cloud/usage/{request_id}")
    def cloud_usage_detail(request_id: str) -> dict:
        cloud = getattr(runtime, "cloud", None)
        if cloud is None:
            raise _cloud_not_configured()
        detail = cloud.usage_detail(request_id)
        if detail is None:
            raise LocalError("云端未找到这条用量记录。", code="NOT_FOUND")
        return detail


def _register_meta_routes(
    app: FastAPI, runtime: LocalRuntime, settings: LocalSettings
) -> None:
    @app.get("/api/health")
    def health() -> dict:
        return _build_health_payload(runtime, settings)

    @app.put("/api/model")
    def select_model(body: SelectModelRequest) -> dict:
        runtime.select_model(body.provider, body.model, body.protocol)
        return _build_health_payload(runtime, settings)


def _register_session_routes(app: FastAPI, runtime: LocalRuntime) -> None:
    @app.get("/api/sessions")
    def list_sessions() -> dict:
        return runtime.list_sessions_report()

    @app.post("/api/sessions", status_code=201)
    def create_session(body: CreateSessionRequest | None = None) -> dict:
        title = body.title if body is not None else ""
        metadata: dict[str, Any] = {}
        if body is not None:
            if body.metadata is not None:
                metadata = dict(body.metadata)
            extras = body.model_extra or {}
            for key, value in extras.items():
                if key in metadata and _json_values_differ(metadata[key], value):
                    raise LocalValidationError(
                        f"conflicting values for metadata field: {key}"
                    )
                metadata.setdefault(key, value)
        return runtime.create_session(title, metadata=metadata)

    @app.get("/api/sessions/{session_id}")
    def get_session(session_id: str) -> dict:
        return runtime.get_session(session_id)

    @app.patch("/api/sessions/{session_id}")
    def rename_session(session_id: str, body: RenameSessionRequest) -> dict:
        return runtime.rename_session(session_id, body.title)

    @app.get("/api/sessions/{session_id}/messages")
    def get_session_messages(
        session_id: str,
        before: int | None = None,
        limit: int | None = None,
    ) -> dict:
        return runtime.get_session_messages(
            session_id, before=before, limit=limit
        )

    @app.post("/api/sessions/{session_id}/messages", status_code=202)
    def send_message(session_id: str, body: SendMessageRequest) -> dict:
        if not body.text.strip():
            raise LocalValidationError("message must not be empty")
        return runtime.submit(session_id, body.text, message_id=body.messageId)

    @app.post("/api/sessions/{session_id}/cancel")
    def cancel(session_id: str) -> dict:
        return {"cancelled": runtime.cancel(session_id)}

    @app.post("/api/sessions/{session_id}/resume")
    def resume(session_id: str) -> dict:
        return runtime.resume(session_id)

    @app.post("/api/sessions/{session_id}/retry", status_code=202)
    def retry(session_id: str) -> dict:
        return runtime.retry(session_id)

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


def _register_orchestration_routes(app: FastAPI, runtime: LocalRuntime) -> None:
    @app.get("/api/sessions/{session_id}/subagents")
    def list_subagents(session_id: str) -> dict:
        runtime.require_session_access(session_id)
        return runtime.subagents_info(session_id)

    @app.get("/api/sessions/{session_id}/subagents/{child_id}")
    def get_subagent(session_id: str, child_id: str) -> dict:
        return runtime.get_subagent(session_id, child_id)

    @app.get("/api/sessions/{session_id}/jobs")
    def list_jobs(session_id: str) -> dict:
        runtime.require_session_access(session_id)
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


def _register_event_routes(
    app: FastAPI,
    runtime: LocalRuntime,
    settings: LocalSettings,
    shutdown: threading.Event,
) -> None:
    @app.get("/api/sessions/{session_id}/events")
    async def session_events(session_id: str, request: Request) -> StreamingResponse:
        subscriber, unsubscribe = runtime.subscribe(session_id)
        loop = asyncio.get_running_loop()
        wake = asyncio.Event()

        def notify() -> None:
            try:
                loop.call_soon_threadsafe(wake.set)
            except RuntimeError:
                pass

        subscriber.set_wake(notify)
        try:
            snapshot = runtime.get_session(session_id)
        except Exception:
            subscriber.set_wake(None)
            unsubscribe()
            raise
        snapshot_seq = snapshot.get("streamSeq", 0)
        idle_wait = max(settings.sse_poll_s, 0.001)

        async def stream() -> AsyncIterator[str]:
            try:
                yield _sse({"type": "snapshot", **snapshot})
                last_ping = time.monotonic()
                while True:
                    if shutdown.is_set():
                        yield _sse({"type": "closed"})
                        break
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
                    try:
                        payload = subscriber.get_nowait()
                    except queue.Empty:
                        wake.clear()
                        try:
                            payload = subscriber.get_nowait()
                        except queue.Empty:
                            if await request.is_disconnected():
                                break
                            if (
                                time.monotonic() - last_ping
                                >= settings.sse_heartbeat_s
                            ):
                                yield ": ping\n\n"
                                last_ping = time.monotonic()
                            try:
                                await asyncio.wait_for(wake.wait(), timeout=idle_wait)
                            except asyncio.TimeoutError:
                                pass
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
                subscriber.set_wake(None)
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


def _register_static_routes(app: FastAPI) -> None:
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


def _include_feature_routers(
    app: FastAPI,
    routers: Sequence[Any],
    runtime: LocalRuntime,
    owned_runtime: bool,
) -> None:
    existing_keys: set[tuple[str, str]] = set()
    for route in app.routes:
        path = getattr(route, "path", None)
        if not isinstance(path, str) or not path:
            continue
        methods = getattr(route, "methods", None)
        if methods:
            for method in methods:
                existing_keys.add((str(method).upper(), path))
        else:
            existing_keys.add(("*", path))
    for router in routers:
        for key in _route_keys(router):
            if key in existing_keys:
                if owned_runtime:
                    runtime.close()
                raise ValueError(
                    f"feature route conflicts with application route: "
                    f"{key[0]} {key[1]}"
                )
            existing_keys.add(key)
    for router in routers:
        app.include_router(router)


def create_app(
    runtime: LocalRuntime | None = None,
    settings: LocalSettings | None = None,
    features: Sequence[LocalFeature] = (),
) -> FastAPI:
    _feature_list, domains, routers, overrides, policy, error_prefixes = (
        _prepare_features(features)
    )
    runtime, effective_settings, owned_runtime = _resolve_runtime(
        runtime, settings, domains, policy
    )
    attached_lifecycles = _attach_lifecycles(
        _feature_list, runtime, owned_runtime
    )
    shutdown = threading.Event()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        restore_signals = _install_shutdown_signals(shutdown)
        try:
            yield
        finally:
            restore_signals()
            shutdown.set()
            for lifecycle in reversed(attached_lifecycles):
                try:
                    lifecycle.close()
                except Exception:
                    log.warning("closing feature lifecycle failed", exc_info=True)
            runtime.close()

    app = FastAPI(
        title="Local Harness",
        version="0.3.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.runtime = runtime
    app.state.shutdown_event = shutdown
    app.add_middleware(
        _SecurityMiddleware,
        settings=effective_settings,
        body_limit_overrides=overrides,
    )
    _install_exception_handlers(app, error_prefixes)
    _register_meta_routes(app, runtime, effective_settings)
    _register_cloud_routes(app, runtime, effective_settings)
    _register_session_routes(app, runtime)
    _register_orchestration_routes(app, runtime)
    _register_event_routes(app, runtime, effective_settings, shutdown)
    _register_static_routes(app)
    _include_feature_routers(app, routers, runtime, owned_runtime)
    return app




__all__ = ["LocalServer", "create_app", "request_shutdown"]
