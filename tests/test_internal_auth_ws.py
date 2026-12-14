from __future__ import annotations

import asyncio
import time
import uuid

from bookfriend.internal_auth import (
    HEADER_NONCE,
    HEADER_SIGNATURE,
    HEADER_TIMESTAMP,
    InternalAuthMiddleware,
    sign,
)


def run_scope(headers: list[tuple[bytes, bytes]]) -> tuple[bool, list[dict]]:
    called: list[bool] = []
    sent: list[dict] = []

    async def app(scope, receive, send):
        called.append(True)

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        sent.append(message)

    middleware = InternalAuthMiddleware(app, secret="s3cret")
    scope = {
        "type": "websocket",
        "path": "/api/remote.mux",
        "query_string": b"",
        "headers": headers,
    }
    asyncio.run(middleware(scope, receive, send))
    return bool(called), sent


def signed_headers() -> list[tuple[bytes, bytes]]:
    timestamp = str(int(time.time()))
    nonce = uuid.uuid4().hex
    signature = sign(
        "s3cret", "GET", "/api/remote.mux", timestamp, nonce, b""
    )
    pairs = [
        (HEADER_TIMESTAMP, timestamp),
        (HEADER_NONCE, nonce),
        (HEADER_SIGNATURE, signature),
    ]
    return [(key.lower().encode(), value.encode()) for key, value in pairs]


def test_websocket_without_signature_is_closed() -> None:
    called, sent = run_scope([])
    assert called is False
    assert sent == [{"type": "websocket.close", "code": 1008}]


def test_websocket_with_valid_signature_reaches_app() -> None:
    called, sent = run_scope(signed_headers())
    assert called is True
    assert sent == []
