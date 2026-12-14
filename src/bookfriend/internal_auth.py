from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from typing import Any, Awaitable, Callable, MutableMapping

HEADER_TIMESTAMP = "X-Bookfriend-Timestamp"
HEADER_NONCE = "X-Bookfriend-Nonce"
HEADER_SIGNATURE = "X-Bookfriend-Signature"

MAX_SKEW_SECONDS = 300
_NONCE_TTL_SECONDS = MAX_SKEW_SECONDS * 2

EXEMPT_PATHS = frozenset({"/api/health", "/health"})

_seen_nonces: dict[str, float] = {}
_nonce_lock = threading.Lock()


def canonical_string(
    method: str,
    target: str,
    timestamp: str,
    nonce: str,
    body: bytes,
) -> str:
    return "\n".join(
        [
            method.upper(),
            target,
            timestamp,
            nonce,
            hashlib.sha256(body).hexdigest(),
        ]
    )


def sign(
    secret: str,
    method: str,
    target: str,
    timestamp: str,
    nonce: str,
    body: bytes,
) -> str:
    message = canonical_string(method, target, timestamp, nonce, body)
    return hmac.new(
        secret.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def sign_payload(secret: str, payload: bytes) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        payload,
        hashlib.sha256,
    ).hexdigest()


def _prune_nonces(now: float) -> None:
    expired = [nonce for nonce, expiry in _seen_nonces.items() if expiry <= now]
    for nonce in expired:
        _seen_nonces.pop(nonce, None)


def verify(
    secret: str,
    method: str,
    target: str,
    timestamp: str,
    nonce: str,
    signature: str,
    body: bytes,
) -> tuple[bool, str]:
    if not timestamp or not nonce or not signature:
        return False, "缺少签名请求头"
    try:
        sent_at = int(timestamp)
    except (TypeError, ValueError):
        return False, "时间戳不是整数"
    now = time.time()
    if abs(now - sent_at) > MAX_SKEW_SECONDS:
        return False, "时间戳超出允许偏移"
    if len(nonce) < 16:
        return False, "nonce 太短"
    expected = sign(secret, method, target, timestamp, nonce, body)
    if not hmac.compare_digest(expected, signature):
        return False, "签名不匹配"
    with _nonce_lock:
        _prune_nonces(now)
        if nonce in _seen_nonces:
            return False, "nonce 已被使用"
        _seen_nonces[nonce] = now + _NONCE_TTL_SECONDS
    return True, ""


class InternalAuthMiddleware:

    def __init__(
        self,
        app: Callable[..., Awaitable[None]],
        secret: str,
        exempt: frozenset[str] = EXEMPT_PATHS,
    ):
        self.app = app
        self.secret = secret
        self.exempt = exempt

    async def __call__(
        self,
        scope: MutableMapping[str, Any],
        receive: Callable[[], Awaitable[MutableMapping[str, Any]]],
        send: Callable[[MutableMapping[str, Any]], Awaitable[None]],
    ) -> None:
        scope_type = scope.get("type")
        if scope_type not in ("http", "websocket") or not self.secret:
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path", ""))
        if path in self.exempt:
            await self.app(scope, receive, send)
            return
        if scope_type == "websocket":
            headers = {
                key.decode("latin-1").lower(): value.decode("latin-1")
                for key, value in scope.get("headers", [])
            }
            query = bytes(scope.get("query_string", b"")).decode("latin-1")
            ok, _reason = verify(
                self.secret,
                "GET",
                path + (f"?{query}" if query else ""),
                headers.get(HEADER_TIMESTAMP.lower(), ""),
                headers.get(HEADER_NONCE.lower(), ""),
                headers.get(HEADER_SIGNATURE.lower(), ""),
                b"",
            )
            if not ok:
                await send({"type": "websocket.close", "code": 1008})
                return
            await self.app(scope, receive, send)
            return

        body = b""
        more_body = True
        while more_body:
            message = await receive()
            if message.get("type") == "http.disconnect":
                return
            body += message.get("body", b"") or b""
            more_body = bool(message.get("more_body"))

        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }
        query = scope.get("query_string", b"")
        target = path + ("?" + query.decode("latin-1") if query else "")
        ok, reason = verify(
            self.secret,
            str(scope.get("method", "GET")),
            target,
            headers.get(HEADER_TIMESTAMP.lower(), ""),
            headers.get(HEADER_NONCE.lower(), ""),
            headers.get(HEADER_SIGNATURE.lower(), ""),
            body,
        )
        if not ok:
            payload = json.dumps(
                {"detail": f"服务间鉴权失败：{reason}"},
                ensure_ascii=False,
            ).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(payload)).encode("latin-1")),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": payload})
            return

        replayed = False

        async def replay() -> MutableMapping[str, Any]:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {
                    "type": "http.request",
                    "body": body,
                    "more_body": False,
                }
            return {"type": "http.disconnect"}

        await self.app(scope, replay, send)
