from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from bookfriend.harness.llm.cancel import CancelToken
from bookfriend.harness.llm.transport import (
    HttpRequest,
    TransportError,
    UrllibHttpTransport,
)


class _SlowStreamServer:
    def __init__(self, *, send_partial: bool) -> None:
        self.release = threading.Event()
        release = self.release

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: object) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("content-length", "0") or "0")
                if length:
                    self.rfile.read(length)
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("connection", "close")
                self.end_headers()
                try:
                    if send_partial:
                        self.wfile.write(
                            b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n'
                        )
                        self.wfile.flush()
                    release.wait(4)
                except OSError:
                    pass
                finally:
                    self.close_connection = True

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, daemon=True
        )
        self.thread.start()

    @property
    def url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}/v1/chat/completions"

    def close(self) -> None:
        self.release.set()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)


def _request(url: str, read_timeout_s: float) -> HttpRequest:
    return HttpRequest(
        method="POST",
        url=url,
        headers={"content-type": "application/json"},
        body=b"{}",
        timeout_s=5.0,
        read_timeout_s=read_timeout_s,
    )


def test_cancel_interrupts_blocked_socket_read_promptly() -> None:
    server = _SlowStreamServer(send_partial=True)
    token = CancelToken()
    try:
        response = UrllibHttpTransport().open(
            _request(server.url, 5.0), token
        )
        chunks = response.iter_bytes()
        assert next(chunks)
        timer = threading.Timer(0.15, token.cancel)
        timer.start()
        started = time.monotonic()
        with pytest.raises(TransportError) as info:
            next(chunks)
        elapsed = time.monotonic() - started
        timer.cancel()
        assert info.value.kind == "cancelled"
        assert elapsed < 1.5
    finally:
        server.close()


def test_idle_timeout_still_fires_without_bytes() -> None:
    server = _SlowStreamServer(send_partial=False)
    token = CancelToken()
    try:
        started = time.monotonic()
        response = UrllibHttpTransport().open(
            _request(server.url, 0.35), token
        )
        with pytest.raises(TransportError) as info:
            next(response.iter_bytes())
        elapsed = time.monotonic() - started
        assert info.value.kind == "timeout"
        assert 0.3 <= elapsed < 2.0
    finally:
        server.close()
