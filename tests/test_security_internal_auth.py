from __future__ import annotations

import asyncio
import json
import time
import tracemalloc
import uuid
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from bookfriend.internal_auth import (
    DEFAULT_MAX_BODY_BYTES,
    EXEMPT_PATHS,
    HEADER_NONCE,
    HEADER_SIGNATURE,
    HEADER_TIMESTAMP,
    InternalAuthMiddleware,
    sign,
)

SECRET = "s3cret"
TARGET = "/api/echo"


@dataclass
class RunState:
    app_called: bool = False
    received: int = 0
    body: bytes = b""
    receives: int = 0
    trailing: list[str] = field(default_factory=list)


def auth_headers(
    method: str,
    target: str,
    body: bytes,
    *,
    timestamp: str | None = None,
    nonce: str | None = None,
    signature: str | None = None,
) -> list[tuple[str, str]]:
    timestamp = timestamp if timestamp is not None else str(int(time.time()))
    nonce = nonce if nonce is not None else uuid.uuid4().hex
    signature = (
        signature
        if signature is not None
        else sign(SECRET, method, target, timestamp, nonce, body)
    )
    return [
        (HEADER_TIMESTAMP, timestamp),
        (HEADER_NONCE, nonce),
        (HEADER_SIGNATURE, signature),
    ]


def http_messages(chunks: list[bytes]) -> list[dict[str, Any]]:
    if not chunks:
        chunks = [b""]
    return [
        {
            "type": "http.request",
            "body": chunk,
            "more_body": index < len(chunks) - 1,
        }
        for index, chunk in enumerate(chunks)
    ]


def run_http(
    *,
    secret: str = SECRET,
    max_body_bytes: int | None = None,
    spool_threshold_bytes: int | None = None,
    exempt: frozenset[str] = EXEMPT_PATHS,
    method: str = "POST",
    path: str = TARGET,
    query: bytes = b"",
    headers: list[tuple[str, str]] | None = None,
    messages: list[dict[str, Any]] | None = None,
    collect: bool = True,
) -> tuple[RunState, list[dict[str, Any]]]:
    state = RunState()
    sent: list[dict[str, Any]] = []
    queue = list(messages or http_messages([b""]))

    async def app(scope: Any, receive: Any, send: Any) -> None:
        state.app_called = True
        parts: list[bytes] = []
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                state.trailing.append("http.disconnect")
                break
            chunk = message.get("body", b"") or b""
            state.received += len(chunk)
            if collect:
                parts.append(chunk)
            if not message.get("more_body"):
                break
        if collect:
            state.body = b"".join(parts)
        trailing = await receive()
        state.trailing.append(str(trailing.get("type")))
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/plain")],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})

    async def receive() -> dict[str, Any]:
        state.receives += 1
        if queue:
            return queue.pop(0)
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    options: dict[str, Any] = {
        "secret": secret,
        "exempt": exempt,
    }
    if max_body_bytes is not None:
        options["max_body_bytes"] = max_body_bytes
    if spool_threshold_bytes is not None:
        options["spool_threshold_bytes"] = spool_threshold_bytes
    middleware = InternalAuthMiddleware(app, **options)
    header_pairs = [
        (key.lower().encode("latin-1"), value.encode("latin-1"))
        for key, value in (headers or [])
    ]
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": query,
        "headers": header_pairs,
    }
    asyncio.run(middleware(scope, receive, send))
    return state, sent


def response_status(sent: list[dict[str, Any]]) -> int:
    return int(
        next(
            message["status"]
            for message in sent
            if message["type"] == "http.response.start"
        )
    )


def response_detail(sent: list[dict[str, Any]]) -> str:
    body = b"".join(
        message.get("body", b"")
        for message in sent
        if message["type"] == "http.response.body"
    )
    return str(json.loads(body)["detail"])


def test_valid_multi_chunk_body_reaches_app_and_verifies() -> None:
    body = "郭靖说：侠之大者，为国为民。".encode("utf-8") * 800
    chunks = [body[index : index + 997] for index in range(0, len(body), 997)]
    headers = auth_headers("POST", TARGET, body)
    state, sent = run_http(
        headers=headers,
        messages=http_messages(chunks),
        spool_threshold_bytes=512,
    )

    assert response_status(sent) == 200
    assert state.app_called is True
    assert state.body == body
    assert state.received == len(body)
    assert state.trailing == ["http.disconnect"]


def test_missing_signature_headers_do_not_read_body() -> None:
    body = b"a" * (4 * 1024 * 1024)
    state, sent = run_http(messages=http_messages([body]), headers=[])

    assert state.app_called is False
    assert state.receives == 0
    assert response_status(sent) == 401
    assert response_detail(sent) == "服务间鉴权失败：缺少签名请求头"


def test_invalid_header_values_are_rejected_before_reading_body() -> None:
    body = b"x" * 1024
    cases = [
        (
            [
                (HEADER_TIMESTAMP, "not-a-number"),
                (HEADER_NONCE, "n" * 32),
                (HEADER_SIGNATURE, "0" * 64),
            ],
            "时间戳不是整数",
        ),
        (
            [
                (HEADER_TIMESTAMP, str(int(time.time()) - 1000)),
                (HEADER_NONCE, "n" * 32),
                (HEADER_SIGNATURE, "0" * 64),
            ],
            "时间戳超出允许偏移",
        ),
        (
            [
                (HEADER_TIMESTAMP, str(int(time.time()))),
                (HEADER_NONCE, "short"),
                (HEADER_SIGNATURE, "0" * 64),
            ],
            "nonce 太短",
        ),
    ]
    for headers, reason in cases:
        state, sent = run_http(
            messages=http_messages([body]), headers=headers
        )
        assert state.receives == 0, reason
        assert state.app_called is False
        assert response_status(sent) == 401
        assert response_detail(sent) == f"服务间鉴权失败：{reason}"


def test_invalid_signature_is_rejected_and_does_not_consume_nonce() -> None:
    body = b'{"text":"hi"}'
    timestamp = str(int(time.time()))
    nonce = uuid.uuid4().hex
    bad_headers = auth_headers(
        "POST",
        TARGET,
        body,
        timestamp=timestamp,
        nonce=nonce,
        signature="0" * 64,
    )
    state, sent = run_http(
        messages=http_messages([body]), headers=bad_headers
    )
    assert state.app_called is False
    assert state.receives >= 1
    assert response_status(sent) == 401
    assert response_detail(sent) == "服务间鉴权失败：签名不匹配"

    good_headers = auth_headers(
        "POST", TARGET, body, timestamp=timestamp, nonce=nonce
    )
    state, sent = run_http(
        messages=http_messages([body]), headers=good_headers
    )
    assert state.app_called is True
    assert state.body == body
    assert response_status(sent) == 200


def test_replayed_nonce_is_rejected() -> None:
    body = b'{"text":"hi"}'
    headers = auth_headers("POST", TARGET, body)
    _, first = run_http(messages=http_messages([body]), headers=headers)
    assert response_status(first) == 200

    state, second = run_http(messages=http_messages([body]), headers=headers)
    assert state.app_called is False
    assert response_status(second) == 401
    assert response_detail(second) == "服务间鉴权失败：nonce 已被使用"


def test_declared_content_length_over_limit_is_rejected_before_reading() -> None:
    body = b"x" * 2048
    headers = auth_headers("POST", TARGET, body) + [
        ("content-length", "2048"),
    ]
    state, sent = run_http(
        messages=http_messages([body]),
        headers=headers,
        max_body_bytes=1024,
    )
    assert state.receives == 0
    assert state.app_called is False
    assert response_status(sent) == 413
    assert "请求体过大" in response_detail(sent)


def test_chunked_body_over_limit_is_rejected_while_reading() -> None:
    chunks = [b"x" * 600, b"x" * 600]
    body = b"".join(chunks)
    headers = auth_headers("POST", TARGET, body)
    state, sent = run_http(
        messages=http_messages(chunks),
        headers=headers,
        max_body_bytes=1000,
    )
    assert state.app_called is False
    assert response_status(sent) == 413
    assert state.receives == 2


def test_large_body_is_spooled_with_bounded_memory() -> None:
    body_size = 4 * 1024 * 1024
    body = b"a" * body_size
    chunks = [body[index : index + 65536] for index in range(0, body_size, 65536)]
    messages = http_messages(chunks)
    headers = auth_headers("POST", TARGET, body)

    tracemalloc.start()
    try:
        state, sent = run_http(
            headers=headers,
            messages=messages,
            collect=False,
            spool_threshold_bytes=64 * 1024,
        )
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert response_status(sent) == 200
    assert state.received == body_size
    assert peak < 2 * 1024 * 1024, peak


def test_client_disconnect_during_body_does_not_call_app() -> None:
    messages = [
        {"type": "http.request", "body": b"partial", "more_body": True},
        {"type": "http.disconnect"},
    ]
    headers = auth_headers("POST", TARGET, b"partial")
    state, sent = run_http(messages=messages, headers=headers)
    assert state.app_called is False
    assert state.receives == 2
    assert sent == []


def test_middleware_without_secret_or_on_exempt_path_passes_through() -> None:
    body = b"plain"
    state, sent = run_http(
        secret="", messages=http_messages([body]), headers=[]
    )
    assert state.app_called is True
    assert state.body == body
    assert response_status(sent) == 200

    state, sent = run_http(
        path="/api/health",
        method="GET",
        messages=http_messages([b""]),
        headers=[],
    )
    assert state.app_called is True
    assert response_status(sent) == 200


def test_env_var_controls_body_limit(monkeypatch: Any) -> None:
    monkeypatch.setenv("BOOKFRIEND_INTERNAL_AUTH_MAX_BODY_BYTES", "64")
    body = b"x" * 65
    headers = auth_headers("POST", TARGET, body) + [
        ("content-length", "65"),
    ]
    state, sent = run_http(
        messages=http_messages([body]),
        headers=headers,
    )
    assert state.app_called is False
    assert response_status(sent) == 413
    assert DEFAULT_MAX_BODY_BYTES > 80 * 1024 * 1024


def test_fastapi_request_body_works_through_middleware() -> None:
    app = FastAPI()

    @app.post("/api/echo")
    async def echo(request: Request) -> dict[str, Any]:
        payload = json.loads((await request.body()).decode("utf-8"))
        return {"text": payload["text"], "length": len(payload["text"])}

    app.add_middleware(
        InternalAuthMiddleware,
        secret=SECRET,
        max_body_bytes=1024 * 1024,
    )
    payload = {"text": "原文" * 20000}
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = dict(auth_headers("POST", "/api/echo", body))
    response = TestClient(app).post(
        "/api/echo",
        content=body,
        headers={**headers, "content-type": "application/json"},
    )
    assert response.status_code == 200
    assert response.json() == {"text": payload["text"], "length": 40000}

    denied = TestClient(app).post(
        "/api/echo",
        content=body,
        headers={"content-type": "application/json"},
    )
    assert denied.status_code == 401
    assert "缺少签名请求头" in denied.json()["detail"]

    too_large_body = b"x" * (1024 * 1024 + 1)
    too_large_headers = dict(auth_headers("POST", "/api/echo", too_large_body))
    too_large = TestClient(app).post(
        "/api/echo",
        content=too_large_body,
        headers={**too_large_headers, "content-type": "application/json"},
    )
    assert too_large.status_code == 413
    assert "请求体过大" in too_large.json()["detail"]
