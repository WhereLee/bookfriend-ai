from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from bookfriend.app import routes
from bookfriend.app.routes import (
    DEFAULT_MAX_JSON_BODY_BYTES,
    DEFAULT_MAX_MESSAGE_CHARS,
    JsonBodyLimitMiddleware,
    create_production_router,
    max_json_body_bytes,
    max_message_chars,
)
from bookfriend.internal_auth import (
    HEADER_NONCE,
    HEADER_SIGNATURE,
    HEADER_TIMESTAMP,
    InternalAuthMiddleware,
    sign,
)

from quota_helpers import (
    DEFAULT_SECRET,
    FakeQuotaClient,
    gateway_headers,
    make_runtime,
)


class FakeHarness:
    def __init__(self) -> None:
        self.submissions: list[tuple[str, str, dict]] = []

    def submit(self, session_id: str, text: str, **kwargs) -> None:
        self.submissions.append((session_id, text, kwargs))


def message_client() -> tuple[TestClient, FakeHarness]:
    harness = FakeHarness()
    app = FastAPI()
    app.include_router(create_production_router(harness))
    return TestClient(app), harness


def post_message(client: TestClient, text: str):
    return client.post(
        "/api/harness/sessions/session-1/messages",
        json={"text": text},
    )


def test_message_char_limit_default_boundary(monkeypatch) -> None:
    monkeypatch.delenv("BOOKFRIEND_MAX_MESSAGE_CHARS", raising=False)
    client, harness = message_client()
    allowed = "a" * DEFAULT_MAX_MESSAGE_CHARS
    response = post_message(client, allowed)
    assert response.status_code == 200, response.text
    assert len(harness.submissions) == 1
    assert len(harness.submissions[0][1]) == DEFAULT_MAX_MESSAGE_CHARS

    rejected = post_message(client, allowed + "a")
    assert rejected.status_code == 400
    detail = rejected.json()["detail"]
    assert "消息过长" in detail
    assert str(DEFAULT_MAX_MESSAGE_CHARS) in detail
    assert str(DEFAULT_MAX_MESSAGE_CHARS + 1) in detail
    assert len(harness.submissions) == 1

    empty = post_message(client, "   ")
    assert empty.status_code == 400
    assert "text must not be empty" in empty.json()["detail"]


def test_message_char_limit_env_override_and_validation(monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_MAX_MESSAGE_CHARS", "5")
    assert max_message_chars() == 5
    client, harness = message_client()
    assert post_message(client, "12345").status_code == 200
    rejected = post_message(client, "123456")
    assert rejected.status_code == 400
    assert "消息过长" in rejected.json()["detail"]
    assert "5" in rejected.json()["detail"]
    assert len(harness.submissions) == 1

    for invalid in ("", "0", "-3", "abc"):
        monkeypatch.setenv("BOOKFRIEND_MAX_MESSAGE_CHARS", invalid)
        assert max_message_chars() == DEFAULT_MAX_MESSAGE_CHARS


def test_message_limit_checked_before_identity(monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_MAX_MESSAGE_CHARS", "5")

    def forbidden(*_args, **_kwargs):
        raise AssertionError("gateway identity must not be resolved for oversize")

    monkeypatch.setattr(routes, "resolve_gateway_principal", forbidden)
    client, harness = message_client()
    response = post_message(client, "123456")
    assert response.status_code == 400
    assert harness.submissions == []


def test_message_limit_checked_before_quota(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_MAX_MESSAGE_CHARS", "5")
    quota = FakeQuotaClient()
    harness_runtime, client_runtime, session_id, _adapter = make_runtime_client(
        tmp_path, quota
    )
    try:
        oversized = client_runtime.post(
            f"/api/harness/sessions/{session_id}/messages",
            json={"text": "123456"},
            headers=gateway_headers(DEFAULT_SECRET, 42),
        )
        assert oversized.status_code == 400
        assert quota.calls == []
        accepted = client_runtime.post(
            f"/api/harness/sessions/{session_id}/messages",
            json={"text": "12345"},
            headers=gateway_headers(DEFAULT_SECRET, 42),
        )
        assert accepted.status_code == 200, accepted.text
        assert len(quota.named("reserve")) == 1
    finally:
        harness_runtime.close()


def make_runtime_client(tmp_path: Path, quota):
    from v1_04_helpers import text_script

    harness, _record, adapter = make_runtime(
        tmp_path,
        [text_script("ok")],
        quota,
    )
    app = FastAPI()
    app.include_router(create_production_router(harness))
    client = TestClient(app)
    session_id = harness.create_session("book-1")["id"]
    return harness, client, session_id, adapter


def sized_json_body(size: int) -> bytes:
    assert size >= 9
    return b'{"x":"' + b"a" * (size - 8) + b'"}'


def body_limit_app() -> TestClient:
    app = FastAPI()

    @app.post("/api/echo")
    async def echo(request: Request):
        body = await request.body()
        return {"length": len(body)}

    @app.post("/api/upload")
    async def upload(request: Request):
        body = await request.body()
        return {"length": len(body)}

    @app.post("/api/ignore")
    async def ignore():
        return {"ok": True}

    @app.post("/other")
    async def other(request: Request):
        return {"ok": True}

    app.add_middleware(JsonBodyLimitMiddleware)
    return TestClient(app)


def test_json_body_limit_boundary_and_route_scope(monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_MAX_JSON_BODY_BYTES", "64")
    assert max_json_body_bytes() == 64
    client = body_limit_app()
    headers = {"content-type": "application/json"}

    exact = sized_json_body(64)
    assert len(exact) == 64
    response = client.post("/api/echo", content=exact, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["length"] == 64

    over = sized_json_body(65)
    response = client.post("/api/echo", content=over, headers=headers)
    assert response.status_code == 413
    detail = response.json()["detail"]
    assert "请求体过大" in detail
    assert "64" in detail

    # Non-API routes and multipart uploads are not subject to the JSON cap.
    assert (
        client.post("/other", content=sized_json_body(500), headers=headers).status_code
        == 200
    )
    multipart = client.post(
        "/api/upload",
        content=b"x" * 500,
        headers={"content-type": "multipart/form-data; boundary=abc"},
    )
    assert multipart.status_code == 200
    assert multipart.json()["length"] == 500


def test_json_body_limit_chunked_without_content_length(monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_MAX_JSON_BODY_BYTES", "64")
    client = body_limit_app()
    chunks = [b'{"x":"', b"a" * 60, b'"}']

    def stream():
        yield from chunks

    response = client.post(
        "/api/echo",
        content=stream(),
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 413
    assert "请求体过大" in response.json()["detail"]
    ignored = client.post(
        "/api/ignore",
        content=stream(),
        headers={"content-type": "application/json"},
    )
    assert ignored.status_code == 413


def test_json_body_limit_env_fallback(monkeypatch) -> None:
    for invalid in ("", "0", "-1", "abc"):
        monkeypatch.setenv("BOOKFRIEND_MAX_JSON_BODY_BYTES", invalid)
        assert max_json_body_bytes() == DEFAULT_MAX_JSON_BODY_BYTES
    monkeypatch.setenv("BOOKFRIEND_MAX_JSON_BODY_BYTES", "1234")
    assert max_json_body_bytes() == 1234


def signed_headers(method: str, target: str, body: bytes) -> dict[str, str]:
    timestamp = str(int(time.time()))
    nonce = uuid.uuid4().hex
    signature = sign("test-secret", method, target, timestamp, nonce, body)
    return {
        HEADER_TIMESTAMP: timestamp,
        HEADER_NONCE: nonce,
        HEADER_SIGNATURE: signature,
    }


def test_json_body_limit_runs_before_internal_auth(monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_MAX_JSON_BODY_BYTES", "64")
    secret = "test-secret"
    app = FastAPI()

    @app.post("/api/probe")
    async def probe(request: Request):
        await request.body()
        return {"ok": True}

    app.add_middleware(InternalAuthMiddleware, secret=secret)
    app.add_middleware(JsonBodyLimitMiddleware)
    client = TestClient(app)
    body = sized_json_body(65)

    oversize = client.post(
        "/api/probe",
        content=body,
        headers={"content-type": "application/json"},
    )
    assert oversize.status_code == 413
    assert "请求体过大" in oversize.json()["detail"]

    small = sized_json_body(20)
    unauthorized = client.post(
        "/api/probe",
        content=small,
        headers={"content-type": "application/json"},
    )
    assert unauthorized.status_code == 401

    authorized = client.post(
        "/api/probe",
        content=small,
        headers={
            "content-type": "application/json",
            **signed_headers("POST", "/api/probe", small),
        },
    )
    assert authorized.status_code == 200, authorized.text


def test_upload_streams_with_bounded_reads_and_closes() -> None:
    from bookfriend import server

    class FakeUpload:
        def __init__(self, chunks: list[bytes]) -> None:
            self.chunks = list(chunks)
            self.size = None
            self.closed = False
            self.reads: list[int] = []

        async def read(self, size: int = -1) -> bytes:
            self.reads.append(size)
            if not self.chunks:
                return b""
            return self.chunks.pop(0)

        async def close(self) -> None:
            self.closed = True

    ok_file = FakeUpload([b"abc", b"def"])
    data = asyncio.run(server._read_upload_limited(ok_file, 6))
    assert data == b"abcdef"
    assert ok_file.closed is True
    assert ok_file.reads
    assert all(0 < size <= 1024 * 1024 for size in ok_file.reads)

    too_big = FakeUpload([b"abc", b"def"])
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(server._read_upload_limited(too_big, 5))
    assert excinfo.value.status_code == 413
    assert "文件太大" in excinfo.value.detail
    assert "5 字节" in excinfo.value.detail
    assert too_big.closed is True

    empty = FakeUpload([])
    assert asyncio.run(server._read_upload_limited(empty, 5)) == b""
    assert empty.closed is True


def test_server_upload_limit_preserves_80mb_and_upload_boundary(
    tmp_path, monkeypatch
) -> None:
    from fastapi.testclient import TestClient

    from bookfriend import server
    from bookfriend.library import Library

    monkeypatch.setattr(server, "library", Library(tmp_path / "library"))
    monkeypatch.setattr(server, "LIBRARY_ROOT", tmp_path / "library")
    monkeypatch.setenv("BOOKFRIEND_AUTO_PROFILE", "off")
    monkeypatch.setenv("BOOKFRIEND_MAX_JSON_BODY_BYTES", "64")
    assert server.MAX_UPLOAD_BYTES == 80 * 1024 * 1024
    content = (
        "第一章 开端\n张三走进房间。\n第二章 转折\n李四离开。\n".encode("utf-8")
    )
    client = TestClient(server.app)

    # Multipart uploads are exempt from the 64-byte JSON body cap.
    monkeypatch.setattr(server, "MAX_UPLOAD_BYTES", len(content))
    exact = client.post(
        "/api/books",
        files={"file": ("测试小说.txt", content, "text/plain")},
        data={"title": "测试小说", "author": "某人"},
    )
    assert exact.status_code == 200, exact.text
    book_id = exact.json()["id"]

    too_big = client.post(
        "/api/books",
        files={"file": ("超限.txt", content + b"x", "text/plain")},
        data={"title": "超限", "author": "某人"},
    )
    assert too_big.status_code == 413
    assert "文件太大" in too_big.json()["detail"]
    assert f"{len(content)} 字节" in too_big.json()["detail"]

    monkeypatch.setattr(server, "MAX_UPLOAD_BYTES", len(content) - 1)
    replaced = client.post(
        f"/api/books/{book_id}/replace",
        files={"file": ("超限.txt", content, "text/plain")},
    )
    assert replaced.status_code == 413
    assert "文件太大" in replaced.json()["detail"]

    monkeypatch.setenv("BOOKFRIEND_MAX_JSON_BODY_BYTES", "64")
    small = client.post(
        "/api/models/select",
        json={"alias": "x" * 100},
    )
    assert small.status_code == 413
    assert "请求体过大" in small.json()["detail"]

    undersized = client.post(
        "/api/harness/sessions/unknown/messages",
        json={"text": "hi"},
    )
    assert undersized.status_code != 413
