from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Any, Awaitable, BinaryIO, Callable, MutableMapping

HEADER_TIMESTAMP = "X-Bookfriend-Timestamp"
HEADER_NONCE = "X-Bookfriend-Nonce"
HEADER_SIGNATURE = "X-Bookfriend-Signature"
HEADER_CONTEXT = "X-Bookfriend-Context"
HEADER_CONTEXT_SIGNATURE = "X-Bookfriend-Context-Signature"

MAX_SKEW_SECONDS = 300
_NONCE_TTL_SECONDS = MAX_SKEW_SECONDS * 2
DEFAULT_MAX_BODY_BYTES = 96 * 1024 * 1024
DEFAULT_SPOOL_THRESHOLD_BYTES = 1024 * 1024
MAX_BODY_BYTES_ENV = "BOOKFRIEND_INTERNAL_AUTH_MAX_BODY_BYTES"
_REPLAY_CHUNK_BYTES = 64 * 1024

EXEMPT_PATHS = frozenset({"/api/health", "/health"})

_seen_nonces: dict[str, float] = {}
_nonce_lock = threading.Lock()


def _canonical_parts(
    method: str,
    target: str,
    timestamp: str,
    nonce: str,
    body_digest: str,
) -> str:
    return "\n".join(
        [
            method.upper(),
            target,
            timestamp,
            nonce,
            body_digest,
        ]
    )


def canonical_string(
    method: str,
    target: str,
    timestamp: str,
    nonce: str,
    body: bytes,
) -> str:
    return _canonical_parts(
        method,
        target,
        timestamp,
        nonce,
        hashlib.sha256(body).hexdigest(),
    )


def _sign_digest(
    secret: str,
    method: str,
    target: str,
    timestamp: str,
    nonce: str,
    body_digest: str,
) -> str:
    message = _canonical_parts(
        method, target, timestamp, nonce, body_digest
    )
    return hmac.new(
        secret.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def sign(
    secret: str,
    method: str,
    target: str,
    timestamp: str,
    nonce: str,
    body: bytes,
) -> str:
    return _sign_digest(
        secret,
        method,
        target,
        timestamp,
        nonce,
        hashlib.sha256(body).hexdigest(),
    )


def sign_payload(secret: str, payload: bytes) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        payload,
        hashlib.sha256,
    ).hexdigest()


@dataclass(frozen=True)
class GatewayIdentity:
    user_id: int | None = None
    reason: str = ""

    @property
    def valid(self) -> bool:
        return self.user_id is not None


def verify_gateway_context(
    secret: str,
    encoded: str,
    signature: str,
    *,
    now: float | None = None,
) -> GatewayIdentity:
    if not secret:
        return GatewayIdentity(None, "not_configured")
    encoded = (encoded or "").strip()
    signature = (signature or "").strip().lower()
    if not encoded or not signature:
        return GatewayIdentity(None, "missing")
    try:
        encoded_bytes = encoded.encode("ascii")
    except UnicodeEncodeError:
        return GatewayIdentity(None, "invalid_payload")
    expected = sign_payload(secret, encoded_bytes)
    if not hmac.compare_digest(expected, signature):
        return GatewayIdentity(None, "bad_signature")
    try:
        padding = "=" * (-len(encoded) % 4)
        payload_bytes = base64.urlsafe_b64decode(
            (encoded + padding).encode("ascii")
        )
        payload = json.loads(payload_bytes.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return GatewayIdentity(None, "invalid_payload")
    if not isinstance(payload, dict):
        return GatewayIdentity(None, "invalid_payload")
    expires_at = payload.get("exp")
    if isinstance(expires_at, bool) or not isinstance(expires_at, (int, float)):
        return GatewayIdentity(None, "invalid_payload")
    if expires_at <= (time.time() if now is None else now):
        return GatewayIdentity(None, "expired")
    subject = payload.get("sub")
    if isinstance(subject, bool):
        return GatewayIdentity(None, "invalid_subject")
    if isinstance(subject, int):
        user_id = subject
    elif isinstance(subject, str) and subject.strip().isdigit():
        user_id = int(subject.strip())
    else:
        return GatewayIdentity(None, "invalid_subject")
    if user_id <= 0:
        return GatewayIdentity(None, "invalid_subject")
    return GatewayIdentity(user_id, "")


def _prune_nonces(now: float) -> None:
    expired = [nonce for nonce, expiry in _seen_nonces.items() if expiry <= now]
    for nonce in expired:
        _seen_nonces.pop(nonce, None)


def _check_request_headers(
    timestamp: str,
    nonce: str,
    signature: str,
    *,
    now: float | None = None,
) -> tuple[bool, str, float]:
    if not timestamp or not nonce or not signature:
        return False, "缺少签名请求头", 0.0
    try:
        sent_at = int(timestamp)
    except (TypeError, ValueError):
        return False, "时间戳不是整数", 0.0
    current = time.time() if now is None else now
    if abs(current - sent_at) > MAX_SKEW_SECONDS:
        return False, "时间戳超出允许偏移", current
    if len(nonce) < 16:
        return False, "nonce 太短", current
    return True, "", current


def _check_signature_and_nonce(
    expected: str,
    signature: str,
    nonce: str,
    now: float,
) -> tuple[bool, str]:
    if not hmac.compare_digest(expected, signature):
        return False, "签名不匹配"
    with _nonce_lock:
        _prune_nonces(now)
        if nonce in _seen_nonces:
            return False, "nonce 已被使用"
        _seen_nonces[nonce] = now + _NONCE_TTL_SECONDS
    return True, ""


def _verify_digest(
    secret: str,
    method: str,
    target: str,
    timestamp: str,
    nonce: str,
    signature: str,
    body_digest: str,
    *,
    now: float,
) -> tuple[bool, str]:
    ok, reason, checked = _check_request_headers(
        timestamp, nonce, signature, now=now
    )
    if not ok:
        return False, reason
    expected = _sign_digest(
        secret, method, target, timestamp, nonce, body_digest
    )
    return _check_signature_and_nonce(
        expected, signature, nonce, checked
    )


def verify(
    secret: str,
    method: str,
    target: str,
    timestamp: str,
    nonce: str,
    signature: str,
    body: bytes,
) -> tuple[bool, str]:
    ok, reason, now = _check_request_headers(timestamp, nonce, signature)
    if not ok:
        return False, reason
    expected = sign(secret, method, target, timestamp, nonce, body)
    return _check_signature_and_nonce(expected, signature, nonce, now)


def _configured_max_body_bytes(value: int | None) -> int:
    if value is not None:
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ValueError("max_body_bytes must be a positive integer")
        return value
    raw = os.environ.get(MAX_BODY_BYTES_ENV, "").strip()
    if raw:
        try:
            parsed = int(raw)
        except ValueError:
            parsed = 0
        if parsed > 0:
            return parsed
    return DEFAULT_MAX_BODY_BYTES


async def _send_json(
    send: Callable[[MutableMapping[str, Any]], Awaitable[None]],
    status: int,
    detail: str,
) -> None:
    payload = json.dumps({"detail": detail}, ensure_ascii=False).encode("utf-8")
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


class InternalAuthMiddleware:

    def __init__(
        self,
        app: Callable[..., Awaitable[None]],
        secret: str,
        exempt: frozenset[str] = EXEMPT_PATHS,
        *,
        max_body_bytes: int | None = None,
        spool_threshold_bytes: int = DEFAULT_SPOOL_THRESHOLD_BYTES,
    ):
        self.app = app
        self.secret = secret
        self.exempt = exempt
        self.max_body_bytes = _configured_max_body_bytes(max_body_bytes)
        if (
            not isinstance(spool_threshold_bytes, int)
            or isinstance(spool_threshold_bytes, bool)
            or spool_threshold_bytes < 0
        ):
            raise ValueError(
                "spool_threshold_bytes must be a non-negative integer"
            )
        self.spool_threshold_bytes = spool_threshold_bytes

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

        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }
        timestamp = headers.get(HEADER_TIMESTAMP.lower(), "")
        nonce = headers.get(HEADER_NONCE.lower(), "")
        signature = headers.get(HEADER_SIGNATURE.lower(), "")
        ok, reason, now = _check_request_headers(
            timestamp, nonce, signature
        )
        if not ok:
            await _send_json(send, 401, f"服务间鉴权失败：{reason}")
            return
        declared_raw = headers.get("content-length", "").strip()
        try:
            declared = int(declared_raw) if declared_raw else 0
        except ValueError:
            declared = 0
        if declared > self.max_body_bytes:
            await _send_json(
                send,
                413,
                f"请求体过大：超过 {self.max_body_bytes} 字节上限",
            )
            return

        digest = hashlib.sha256()
        spool: BinaryIO | None = None
        size = 0
        try:
            while True:
                message = await receive()
                if message.get("type") == "http.disconnect":
                    if spool is not None:
                        spool.close()
                    return
                chunk = message.get("body", b"") or b""
                if chunk:
                    size += len(chunk)
                    if size > self.max_body_bytes:
                        if spool is not None:
                            spool.close()
                        await _send_json(
                            send,
                            413,
                            f"请求体过大：超过 {self.max_body_bytes} 字节上限",
                        )
                        return
                    if spool is None:
                        spool = tempfile.SpooledTemporaryFile(
                            max_size=self.spool_threshold_bytes
                        )
                    spool.write(chunk)
                    digest.update(chunk)
                if not message.get("more_body"):
                    break
        except BaseException:
            if spool is not None:
                spool.close()
            raise

        query = scope.get("query_string", b"")
        target = path + ("?" + query.decode("latin-1") if query else "")
        ok, reason = _verify_digest(
            self.secret,
            str(scope.get("method", "GET")),
            target,
            timestamp,
            nonce,
            signature,
            digest.hexdigest(),
            now=now,
        )
        if not ok:
            if spool is not None:
                spool.close()
            await _send_json(send, 401, f"服务间鉴权失败：{reason}")
            return

        if spool is not None:
            spool.seek(0)
        replayed = False

        async def replay() -> MutableMapping[str, Any]:
            nonlocal replayed
            if replayed:
                return {"type": "http.disconnect"}
            if spool is not None:
                chunk = spool.read(_REPLAY_CHUNK_BYTES)
                if chunk:
                    return {
                        "type": "http.request",
                        "body": chunk,
                        "more_body": True,
                    }
            replayed = True
            return {"type": "http.request", "body": b"", "more_body": False}

        try:
            await self.app(scope, replay, send)
        finally:
            if spool is not None:
                spool.close()
