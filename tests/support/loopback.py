from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from bookfriend.local.config import LocalSettings, ModelEndpoint
from bookfriend.local.runtime import LocalRuntime


def _sse(*events: dict[str, Any], done: bool = True) -> bytes:
    body = b"".join(b"data: " + json.dumps(event, ensure_ascii=False).encode() + b"\n\n" for event in events)
    return body + (b"data: [DONE]\n\n" if done else b"")


def _text_events(text: str, *, prompt: int = 10, completion: int = 2) -> tuple[dict, ...]:
    return (
        {"choices": [{"delta": {"content": text}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}},
    )


class Action:
    def __init__(self, kind: str, events=(), raw: bytes = b"", status: int = 500, body=None, hold=None, before_hold=()) -> None:
        self.kind, self.events, self.raw, self.status = kind, events, raw, status
        self.body, self.hold, self.before_hold = body, hold, before_hold

    @classmethod
    def error(cls, status: int, message: str, kind: str = "server_error") -> "Action":
        return cls("error", status=status, body={"error": {"message": message, "type": kind}})

    @classmethod
    def text(cls, text: str, *, prompt: int = 10, completion: int = 2) -> "Action":
        return cls("sse", events=_text_events(text, prompt=prompt, completion=completion))

    @classmethod
    def truncated(cls, partial: str) -> "Action":
        return cls("raw", raw=_sse({"choices": [{"delta": {"content": partial}}]}, done=False))

    @classmethod
    def held(cls, partial: str, hold: threading.Event) -> "Action":
        return cls("sse", hold=hold, before_hold=({"choices": [{"delta": {"content": partial}}]},))


class Provider:
    """Tiny loopback OpenAI-compatible SSE provider; no external network."""

    def __init__(self, actions: list[Action]) -> None:
        self._actions = list(actions)
        self._lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                if length:
                    self.rfile.read(length)
                headers = {key.lower(): value for key, value in self.headers.items()}
                with provider._lock:
                    action = provider._actions.pop(0) if provider._actions else Action.error(500, "scripted provider exhausted")
                    provider.requests.append({"headers": headers})
                try:
                    provider._write_action(self, action)
                except (BrokenPipeError, ConnectionResetError):
                    return

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        self._server = Server(("127.0.0.1", 0), Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    @staticmethod
    def _write_action(handler: BaseHTTPRequestHandler, action: Action) -> None:
        if action.kind == "error":
            body = json.dumps(action.body).encode()
            handler.send_response(action.status)
            for name, value in (("Content-Type", "application/json"), ("Content-Length", str(len(body))), ("Connection", "close")):
                handler.send_header(name, value)
            handler.end_headers()
            handler.wfile.write(body)
            handler.wfile.flush()
            return
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Connection", "close")
        handler.end_headers()
        if action.kind == "raw":
            handler.wfile.write(action.raw)
        elif action.hold is None:
            handler.wfile.write(_sse(*action.events))
        else:
            if action.before_hold:
                handler.wfile.write(_sse(*action.before_hold, done=False))
                handler.wfile.flush()
            action.hold.wait(8.0)
            return
        handler.wfile.flush()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5.0)


def loopback_endpoint(
    url: str, *, provider: str = "p", model: str = "m", max_retries: int = 0,
    request_timeout_s: float = 2.0, stream_idle_timeout_s: float = 2.0,
) -> ModelEndpoint:
    return ModelEndpoint(
        provider=provider, model=model, protocol="chat_completions", base_url=url,
        api_key=f"{provider}-key", context_window=200_000, max_output_tokens=4096,
        request_timeout_s=request_timeout_s, stream_idle_timeout_s=stream_idle_timeout_s,
        max_retries=max_retries, timeout_max_retries=0,
    )


def loopback_runtime(tmp_path: Path, primary: ModelEndpoint, *, fallback: ModelEndpoint | None = None) -> LocalRuntime:
    return LocalRuntime(LocalSettings(
        data_dir=tmp_path, compact_enabled=False, jobs_enabled=False,
        subagents_enabled=False, primary=primary, fallback=fallback,
    ))
