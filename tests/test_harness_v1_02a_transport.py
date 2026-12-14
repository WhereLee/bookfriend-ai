from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from bookfriend.harness.llm import (
    GenerateOptions,
    LlmError,
    TextBlock,
    TextDelta,
    UserMessage,
)
from bookfriend.harness.llm.adapters import OpenAIResponsesAdapter
from bookfriend.harness.llm.cancel import CancelToken
from bookfriend.harness.llm.config import LlmProviderConfig
from bookfriend.harness.llm.transport import (
    HttpRequest,
    TransportError,
    UrllibHttpTransport,
)


def sse(payload: dict) -> bytes:
    return b"data: " + json.dumps(payload, ensure_ascii=False).encode() + b"\n\n"


def responses_initial() -> bytes:
    return (
        sse(
            {
                "type": "response.output_item.added",
                "output_index": 0,
                "item": {"type": "message", "id": "m1", "content": []},
            }
        )
        + sse(
            {
                "type": "response.output_text.delta",
                "output_index": 0,
                "delta": "你",
            }
        )
    )


def responses_rest() -> bytes:
    return (
        sse(
            {
                "type": "response.output_item.done",
                "output_index": 0,
                "item": {
                    "type": "message",
                    "id": "m1",
                    "content": [{"type": "output_text", "text": "你"}],
                },
            }
        )
        + sse(
            {
                "type": "response.completed",
                "response": {
                    "status": "completed",
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                },
            }
        )
        + b"data: [DONE]\n\n"
    )


class Server:
    def __init__(self, initial: bytes, rest: bytes, *, send_initial: bool = True):
        self.first = threading.Event()
        self.release = threading.Event()
        first = self.first
        release = self.release

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: object) -> None:
                return None

            def do_POST(self) -> None:
                length = int(self.headers.get("content-length", "0") or "0")
                if length:
                    self.rfile.read(length)
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("connection", "close")
                self.end_headers()
                try:
                    if send_initial:
                        self.wfile.write(initial)
                        self.wfile.flush()
                        first.set()
                    release.wait(5)
                    self.wfile.write(rest)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return
                finally:
                    self.close_connection = True

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(
            target=self.httpd.serve_forever,
            daemon=True,
        )
        self.thread.start()

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}/v1"

    def close(self) -> None:
        self.release.set()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)


def config(server: Server, *, idle: float = 5.0) -> LlmProviderConfig:
    return LlmProviderConfig(
        provider="p",
        display_name="P",
        base_url=server.base_url,
        api_key="k",
        stream_idle_timeout_s=idle,
    )


def options(server: Server, cancel: CancelToken | None = None) -> GenerateOptions:
    return GenerateOptions(
        provider="p",
        model="m",
        messages=(UserMessage((TextBlock("hi"),)),),
        cancel=cancel,
    )


def test_first_token_is_yielded_before_the_stream_completes() -> None:
    server = Server(responses_initial(), responses_rest())
    try:
        adapter = OpenAIResponsesAdapter(config(server))
        stream = adapter.stream(options(server))
        seen = []
        for chunk in stream:
            seen.append(chunk)
            if isinstance(chunk, TextDelta):
                break
        assert any(isinstance(chunk, TextDelta) for chunk in seen)
        assert not server.release.is_set()
    finally:
        server.close()


def test_cancel_interrupts_a_blocked_stream() -> None:
    server = Server(responses_initial(), responses_rest())
    token = CancelToken()
    try:
        adapter = OpenAIResponsesAdapter(config(server))
        stream = adapter.stream(options(server, token))
        assert next(stream) is not None
        next(stream)
        token.cancel()
        started = time.monotonic()
        with pytest.raises(LlmError) as info:
            list(stream)
        elapsed = time.monotonic() - started
        assert info.value.failure.code == "ABORTED"
        assert elapsed < 2.0
    finally:
        server.close()


class SlowHeaderServer:
    def __init__(self) -> None:
        self.release = threading.Event()
        release = self.release

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: object) -> None:
                return None

            def do_POST(self) -> None:
                length = int(self.headers.get("content-length", "0") or "0")
                if length:
                    self.rfile.read(length)
                release.wait(5)
                try:
                    self.send_response(200)
                    self.send_header("content-type", "text/event-stream")
                    self.send_header("connection", "close")
                    self.end_headers()
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return
                finally:
                    self.close_connection = True

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(
            target=self.httpd.serve_forever,
            daemon=True,
        )
        self.thread.start()

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}/v1"

    @property
    def url(self) -> str:
        return f"{self.base_url}/responses"

    def close(self) -> None:
        self.release.set()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)


def test_connect_phase_cancellation_returns_promptly() -> None:
    server = SlowHeaderServer()
    token = CancelToken()
    timer = threading.Timer(0.1, token.cancel)
    timer.daemon = True
    timer.start()
    try:
        started = time.monotonic()
        with pytest.raises(TransportError) as info:
            UrllibHttpTransport().open(
                HttpRequest(
                    method="POST",
                    url=server.url,
                    headers={"content-type": "application/json"},
                    body=b"{}",
                    timeout_s=5.0,
                ),
                token,
            )
        elapsed = time.monotonic() - started
        assert info.value.kind == "cancelled"
        assert elapsed < 2.0
    finally:
        timer.cancel()
        server.close()


def test_adapter_maps_connect_cancel_to_aborted() -> None:
    server = SlowHeaderServer()
    token = CancelToken()
    timer = threading.Timer(0.1, token.cancel)
    timer.daemon = True
    timer.start()
    try:
        adapter = OpenAIResponsesAdapter(config(server))
        with pytest.raises(LlmError) as info:
            list(adapter.stream(options(server, token)))
        assert info.value.failure.code == "ABORTED"
    finally:
        timer.cancel()
        server.close()


def test_idle_timeout_maps_to_timeout() -> None:
    server = Server(b"", b"", send_initial=False)
    try:
        adapter = OpenAIResponsesAdapter(config(server, idle=0.1))
        started = time.monotonic()
        with pytest.raises(LlmError) as info:
            list(adapter.stream(options(server)))
        elapsed = time.monotonic() - started
        assert info.value.failure.code == "TIMEOUT"
        assert elapsed < 2.0
    finally:
        server.close()
