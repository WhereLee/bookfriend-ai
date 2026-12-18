from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from bookfriend.harness.domain import DomainPack
from bookfriend.harness.llm import TextBlock
from bookfriend.harness.tools import (
    GenericCallView,
    GenericResultView,
    ToolDefinition,
    ToolOutput,
)
from bookfriend.local.config import LocalSettings, ModelEndpoint
from bookfriend.local.runtime import LocalRuntime


def _sse(*events: dict[str, Any], done: bool = True) -> bytes:
    body = b"".join(
        b"data: " + json.dumps(event, ensure_ascii=False).encode() + b"\n\n"
        for event in events
    )
    return body + (b"data: [DONE]\n\n" if done else b"")


def _text_events(text: str, *, prompt: int = 10, completion: int = 2) -> tuple[dict, ...]:
    return (
        {"choices": [{"delta": {"content": text}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        {
            "choices": [],
            "usage": {
                "prompt_tokens": prompt,
                "completion_tokens": completion,
                "total_tokens": prompt + completion,
            },
        },
    )


def _tool_call_events(
    call_id: str,
    name: str,
    arguments: str,
    *,
    prompt: int = 20,
    completion: int = 5,
) -> tuple[dict, ...]:
    return (
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": call_id,
                                "type": "function",
                                "function": {"name": name, "arguments": arguments},
                            }
                        ]
                    }
                }
            ]
        },
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
        {
            "choices": [],
            "usage": {
                "prompt_tokens": prompt,
                "completion_tokens": completion,
                "total_tokens": prompt + completion,
            },
        },
    )


def _error_body(message: str, kind: str = "server_error") -> dict[str, Any]:
    return {"error": {"message": message, "type": kind}}


@dataclass
class _Action:
    kind: str
    events: tuple[dict, ...] = ()
    raw: bytes = b""
    status: int = 500
    body: dict[str, Any] = field(default_factory=dict)
    hold: threading.Event | None = None
    before_hold: tuple[dict, ...] = ()
    after_hold: tuple[dict, ...] = ()


class _Provider:
    def __init__(self, actions: list[_Action]) -> None:
        self._actions = list(actions)
        self._lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length else b""
                try:
                    payload = json.loads(raw.decode("utf-8")) if raw else {}
                except Exception:
                    payload = {"_raw": raw.decode("utf-8", "replace")}
                headers = {key.lower(): value for key, value in self.headers.items()}
                action = provider._next_action()
                with provider._lock:
                    provider.requests.append(
                        {"path": self.path, "headers": headers, "body": payload}
                    )
                try:
                    provider._write_action(self, action)
                except (BrokenPipeError, ConnectionResetError):
                    return

            def do_GET(self) -> None:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        self._server = Server(("127.0.0.1", 0), Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self._thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def _next_action(self) -> _Action:
        with self._lock:
            if self._actions:
                return self._actions.pop(0)
        return _Action(
            kind="error",
            status=500,
            body=_error_body("scripted provider exhausted"),
        )

    @staticmethod
    def _write_action(handler: BaseHTTPRequestHandler, action: _Action) -> None:
        if action.kind == "error":
            body = json.dumps(action.body).encode()
            handler.send_response(action.status)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(body)))
            handler.send_header("Connection", "close")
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
            handler.wfile.flush()
            return
        payload = _sse(*action.events)
        if action.hold is None:
            handler.wfile.write(payload)
            handler.wfile.flush()
            return
        if action.before_hold:
            handler.wfile.write(_sse(*action.before_hold, done=False))
            handler.wfile.flush()
        action.hold.wait(8.0)
        if action.after_hold:
            handler.wfile.write(_sse(*action.after_hold))
            handler.wfile.flush()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5.0)


def _endpoint(
    url: str,
    *,
    provider: str = "p",
    model: str = "m",
    max_retries: int = 0,
    request_timeout_s: float = 3.0,
    stream_idle_timeout_s: float = 3.0,
) -> ModelEndpoint:
    return ModelEndpoint(
        provider=provider,
        model=model,
        protocol="chat_completions",
        base_url=url,
        api_key=f"{provider}-key",
        context_window=200_000,
        max_output_tokens=4096,
        request_timeout_s=request_timeout_s,
        stream_idle_timeout_s=stream_idle_timeout_s,
        max_retries=max_retries,
        timeout_max_retries=0,
    )


def _runtime(
    tmp_path: Path,
    primary: ModelEndpoint,
    *,
    fallback: ModelEndpoint | None = None,
    domains: tuple[DomainPack, ...] = (),
) -> LocalRuntime:
    return LocalRuntime(
        LocalSettings(
            data_dir=tmp_path,
            compact_enabled=False,
            jobs_enabled=False,
            subagents_enabled=False,
            primary=primary,
            fallback=fallback,
        ),
        domains=domains,
    )


def _wait(runtime: LocalRuntime, session_id: str, predicate, timeout: float = 8.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        last = runtime.get_session(session_id)
        if predicate(last):
            return last
        time.sleep(0.01)
    raise AssertionError(f"timed out: {last}")


def _drain(queue) -> list[dict]:
    events: list[dict] = []
    while True:
        try:
            events.append(queue.get_nowait())
        except Exception:
            return events


def _assistant_texts(view: dict) -> list[str]:
    return [
        block.get("text", "")
        for message in view["messages"]
        if message.get("role") == "assistant"
        for block in message.get("content", [])
        if block.get("type") == "text"
    ]


def _save_note(calls: list[str]) -> ToolDefinition:
    def execute(args: Any, _context: Any) -> dict[str, Any]:
        calls.append(args["text"])
        return {"text": args["text"]}

    def render(_args: Any, value: Any) -> tuple[TextBlock, ...]:
        return (TextBlock("saved: " + value["text"]),)

    def present_call(args: Any) -> GenericCallView:
        return GenericCallView(title="Save note", kind="edit", raw_input=args)

    def present_result(_args: Any, _value: Any) -> GenericResultView:
        return GenericResultView(title="Saved", content=(TextBlock("saved ok"),))

    return ToolDefinition(
        name="save_note",
        description="Save a note.",
        parameters={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        },
        output=ToolOutput(
            schema={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
                "additionalProperties": False,
            },
            render=render,
            presentation_meta=lambda _args, _value: {"saved": True},
        ),
        execute=execute,
        read_only=False,
        present_call=present_call,
        present_result=present_result,
    )


def _echo_tool(calls: list[str]) -> ToolDefinition:
    def execute(args: Any, _context: Any) -> dict[str, Any]:
        calls.append("echo")
        return {"text": args.get("text", "")}

    return ToolDefinition(
        name="echo",
        description="Echo text.",
        parameters={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "additionalProperties": False,
        },
        output=ToolOutput(
            schema={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "additionalProperties": False,
            },
            render=lambda _args, value: (TextBlock(str(value.get("text", ""))),),
        ),
        execute=execute,
        read_only=True,
    )


def test_local_http_tool_call_approval_and_roundtrip(tmp_path: Path) -> None:
    calls: list[str] = []
    provider = _Provider(
        [
            _Action(
                kind="sse",
                events=_tool_call_events(
                    "call-http", "save_note", '{"text":"http"}'
                ),
            ),
            _Action(kind="sse", events=_text_events("http done", prompt=30, completion=4)),
        ]
    )
    runtime = _runtime(
        tmp_path,
        _endpoint(provider.url),
        domains=(DomainPack(id="notes", tools=(_save_note(calls),)),),
    )
    try:
        session_id = runtime.create_session()["id"]
        queue, unsubscribe = runtime.subscribe(session_id)
        runtime.submit(session_id, "save a note")
        pending_view = _wait(
            runtime,
            session_id,
            lambda item: bool(item["pendingApprovals"]),
        )
        approval = pending_view["pendingApprovals"][0]
        assert approval["toolName"] == "save_note"
        assert calls == []
        first_request = provider.requests[0]
        assert first_request["headers"]["authorization"] == "Bearer p-key"
        assert first_request["body"]["model"] == "m"
        assert first_request["body"]["stream"] is True
        tool_names = [
            tool["function"]["name"]
            for tool in first_request["body"].get("tools", [])
        ]
        assert "save_note" in tool_names
        assert runtime.resolve_approval(session_id, approval["id"], "allow")[
            "outcome"
        ] == "allow_once"
        view = _wait(
            runtime,
            session_id,
            lambda item: item["status"] == "idle"
            and any(_assistant_texts(item)),
        )
        assert calls == ["http"]
        assert _assistant_texts(view)[-1] == "http done"
        assert len(provider.requests) == 2
        second_messages = provider.requests[1]["body"]["messages"]
        assert any(message.get("role") == "tool" for message in second_messages)
        assert view["pendingApprovals"] == []
        assert view["presentations"][0]["status"] == "done"
        assert view["presentations"][0]["resultView"]["title"] == "Saved"
        assert view["usage"]["inputTokens"] == 50
        assert view["usage"]["outputTokens"] == 9
        assert view["usage"]["calls"] == 2
        events = _drain(queue)
        assert any(item.get("type") == "approval" for item in events)
        assert any(item.get("type") == "approval_resolved" for item in events)
        unsubscribe()
    finally:
        runtime.close()
        provider.close()


def test_local_http_retries_transient_server_error(tmp_path: Path) -> None:
    provider = _Provider(
        [
            _Action(
                kind="error",
                status=500,
                body=_error_body("server boom"),
            ),
            _Action(kind="sse", events=_text_events("retry ok")),
        ]
    )
    runtime = _runtime(tmp_path, _endpoint(provider.url, max_retries=1))
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "hello")
        view = _wait(
            runtime,
            session_id,
            lambda item: item["status"] == "idle"
            and item["messages"]
            and any(
                message.get("role") == "assistant" for message in item["messages"]
            ),
        )
        assert _assistant_texts(view)[-1] == "retry ok"
        assert len(provider.requests) == 2
        events = runtime._states[session_id].handle.session.events
        assert any(event.type == "llm/retry" for event in events)
        assert not any(event.type == "turn/end" and event.data["reason"]["kind"] == "error" for event in events)
    finally:
        runtime.close()
        provider.close()


def test_local_http_transient_failure_uses_fallback_route(tmp_path: Path) -> None:
    primary = _Provider(
        [
            _Action(kind="error", status=500, body=_error_body("primary down")),
        ]
    )
    fallback = _Provider(
        [
            _Action(kind="sse", events=_text_events("fallback ok", prompt=12, completion=3)),
        ]
    )
    runtime = _runtime(
        tmp_path,
        _endpoint(primary.url, max_retries=0),
        fallback=_endpoint(fallback.url, provider="q", model="m2"),
    )
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "hello")
        view = _wait(
            runtime,
            session_id,
            lambda item: item["status"] == "idle"
            and any(_assistant_texts(item)),
        )
        assert _assistant_texts(view)[-1] == "fallback ok"
        assert len(primary.requests) == 1
        assert len(fallback.requests) == 1
        assert fallback.requests[0]["headers"]["authorization"] == "Bearer q-key"
        assert view["usage"]["inputTokens"] == 12
        assert view["usage"]["outputTokens"] == 3
    finally:
        runtime.close()
        primary.close()
        fallback.close()


def test_local_http_terminal_auth_error_surfaces_without_fallback(
    tmp_path: Path,
) -> None:
    primary = _Provider(
        [
            _Action(
                kind="error",
                status=401,
                body=_error_body("bad key", "authentication_error"),
            )
        ]
    )
    fallback = _Provider(
        [_Action(kind="sse", events=_text_events("must not run"))]
    )
    runtime = _runtime(
        tmp_path,
        _endpoint(primary.url, max_retries=0),
        fallback=_endpoint(fallback.url, provider="q", model="m2"),
    )
    try:
        session_id = runtime.create_session()["id"]
        queue, unsubscribe = runtime.subscribe(session_id)
        runtime.submit(session_id, "hello")
        view = _wait(
            runtime,
            session_id,
            lambda item: item["status"] == "idle" and len(primary.requests) >= 1,
        )
        assert fallback.requests == []
        assert not any(
            message.get("role") == "assistant" for message in view["messages"]
        )
        events = _drain(queue)
        errors = [item for item in events if item.get("type") == "error"]
        assert errors
        assert errors[0]["code"] == "AUTH"
        assert errors[0]["retryable"] is False
        unsubscribe()
    finally:
        runtime.close()
        primary.close()
        fallback.close()


def test_local_http_truncated_stream_with_partial_does_not_fall_back_or_duplicate(
    tmp_path: Path,
) -> None:
    primary = _Provider(
        [
            _Action(
                kind="raw",
                raw=_sse(
                    {"choices": [{"delta": {"content": "partial"}}]},
                    done=False,
                ),
            )
        ]
    )
    fallback = _Provider(
        [_Action(kind="sse", events=_text_events("fallback after cut"))]
    )
    runtime = _runtime(
        tmp_path,
        _endpoint(primary.url, max_retries=0),
        fallback=_endpoint(fallback.url, provider="q", model="m2"),
    )
    try:
        session_id = runtime.create_session()["id"]
        queue, unsubscribe = runtime.subscribe(session_id)
        runtime.submit(session_id, "hello")
        view = _wait(
            runtime,
            session_id,
            lambda item: item["status"] == "idle" and len(primary.requests) >= 1,
        )
        assert fallback.requests == []
        assert not any(
            message.get("role") == "assistant" for message in view["messages"]
        )
        draft = view["interruptedDraft"]
        assert draft is not None and draft["text"] == "partial"
        events = _drain(queue)
        errors = [item for item in events if item.get("type") == "error"]
        assert errors
        assert errors[0]["code"] == "STREAM_CLOSED"
        assert errors[0]["retryable"] is True
        unsubscribe()
    finally:
        runtime.close()
        primary.close()
        fallback.close()


def test_local_http_empty_response_falls_back(tmp_path: Path) -> None:
    primary = _Provider(
        [
            _Action(
                kind="raw",
                raw=_sse(
                    {"choices": [{"delta": {}, "finish_reason": "stop"}]},
                ),
            )
        ]
    )
    fallback = _Provider(
        [_Action(kind="sse", events=_text_events("fallback after empty"))]
    )
    runtime = _runtime(
        tmp_path,
        _endpoint(primary.url, max_retries=0),
        fallback=_endpoint(fallback.url, provider="q", model="m2"),
    )
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "hello")
        view = _wait(
            runtime,
            session_id,
            lambda item: item["status"] == "idle"
            and any(_assistant_texts(item)),
        )
        assert _assistant_texts(view)[-1] == "fallback after empty"
        assert len(primary.requests) == 1
        assert len(fallback.requests) == 1
    finally:
        runtime.close()
        primary.close()
        fallback.close()


def test_local_http_stream_idle_timeout_surfaces_error_and_keeps_partial(
    tmp_path: Path,
) -> None:
    hold = threading.Event()
    provider = _Provider(
        [
            _Action(
                kind="sse",
                hold=hold,
                before_hold=({"choices": [{"delta": {"content": "partial"}}]},),
            )
        ]
    )
    runtime = _runtime(
        tmp_path,
        _endpoint(
            provider.url,
            max_retries=0,
            request_timeout_s=2.0,
            stream_idle_timeout_s=0.3,
        ),
    )
    try:
        session_id = runtime.create_session()["id"]
        queue, unsubscribe = runtime.subscribe(session_id)
        runtime.submit(session_id, "hello")
        view = _wait(
            runtime,
            session_id,
            lambda item: item["status"] == "idle" and len(provider.requests) >= 1,
        )
        events = _drain(queue)
        errors = [item for item in events if item.get("type") == "error"]
        assert errors
        assert errors[0]["code"] == "TIMEOUT"
        assert errors[0]["retryable"] is True
        assert not any(
            message.get("role") == "assistant" for message in view["messages"]
        )
        assert view["liveText"] == ""
        draft = view["interruptedDraft"]
        assert draft is not None and "partial" in draft["text"]
        unsubscribe()
    finally:
        hold.set()
        runtime.close()
        provider.close()


def test_local_http_cancel_interrupts_slow_stream_and_preserves_partial(
    tmp_path: Path,
) -> None:
    hold = threading.Event()
    provider = _Provider(
        [
            _Action(
                kind="sse",
                hold=hold,
                before_hold=({"choices": [{"delta": {"content": "streaming"}}]},),
            )
        ]
    )
    runtime = _runtime(tmp_path, _endpoint(provider.url, max_retries=0))
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "hello")
        _wait(
            runtime,
            session_id,
            lambda item: item["status"] == "running"
            and item["liveText"] == "streaming",
        )
        started = time.monotonic()
        assert runtime.cancel(session_id) is True
        view = _wait(
            runtime,
            session_id,
            lambda item: item["status"] == "idle",
            timeout=5.0,
        )
        assert time.monotonic() - started < 5.0
        assert view["pendingApprovals"] == []
        assert view["liveText"] == ""
        interrupted = [
            message
            for message in view["messages"]
            if message.get("role") == "assistant" and message.get("interrupted")
        ]
        draft = view["interruptedDraft"]
        assert interrupted or (draft is not None and "streaming" in draft["text"])
    finally:
        hold.set()
        runtime.close()
        provider.close()


def test_local_http_context_overflow_surfaces_terminal_error(
    tmp_path: Path,
) -> None:
    provider = _Provider(
        [
            _Action(
                kind="error",
                status=400,
                body=_error_body(
                    "This model's maximum context length is 1000 tokens. "
                    "Please reduce the length of the messages.",
                    "invalid_request_error",
                ),
            )
        ]
    )
    endpoint = _endpoint(provider.url, max_retries=0)
    endpoint = ModelEndpoint(
        **{**endpoint.__dict__, "context_window": 1000, "max_output_tokens": 128}
    )
    runtime = LocalRuntime(
        LocalSettings(
            data_dir=tmp_path,
            compact_enabled=False,
            jobs_enabled=False,
            subagents_enabled=False,
            primary=endpoint,
        )
    )
    try:
        session_id = runtime.create_session()["id"]
        queue, unsubscribe = runtime.subscribe(session_id)
        runtime.submit(session_id, "long input " * 900)
        view = _wait(
            runtime,
            session_id,
            lambda item: item["status"] == "idle" and len(provider.requests) >= 1,
        )
        events = _drain(queue)
        errors = [item for item in events if item.get("type") == "error"]
        assert errors
        assert errors[0]["code"] == "CONTEXT_WINDOW_EXCEEDED"
        assert errors[0]["retryable"] is False
        assert not any(
            message.get("role") == "assistant" for message in view["messages"]
        )
        assert view["pendingApprovals"] == []
        assert view["status"] == "idle"
        unsubscribe()
    finally:
        runtime.close()
        provider.close()


def test_local_http_max_tokens_finish_preserves_partial_and_continues(
    tmp_path: Path,
) -> None:
    provider = _Provider(
        [
            _Action(
                kind="sse",
                events=(
                    {"choices": [{"delta": {"content": "cut answer"}}]},
                    {"choices": [{"delta": {}, "finish_reason": "length"}]},
                    {
                        "choices": [],
                        "usage": {
                            "prompt_tokens": 10,
                            "completion_tokens": 4,
                            "total_tokens": 14,
                        },
                    },
                ),
            ),
            _Action(kind="sse", events=_text_events("continued")),
        ]
    )
    runtime = _runtime(tmp_path, _endpoint(provider.url, max_retries=0))
    try:
        session_id = runtime.create_session()["id"]
        queue, unsubscribe = runtime.subscribe(session_id)
        runtime.submit(session_id, "first")
        view = _wait(
            runtime,
            session_id,
            lambda item: item["status"] == "idle" and bool(_assistant_texts(item)),
        )
        assert _assistant_texts(view)[-1] == "cut answer"
        events = runtime._states[session_id].handle.session.events
        ends = [event for event in events if event.type == "turn/end"]
        assert ends[-1].data["reason"] == {"kind": "max-tokens"}
        errors = [item for item in _drain(queue) if item.get("type") == "error"]
        assert errors == []
        runtime.submit(session_id, "continue")
        view = _wait(
            runtime,
            session_id,
            lambda item: item["status"] == "idle"
            and len(_assistant_texts(item)) >= 2,
        )
        assert _assistant_texts(view)[-1] == "continued"
        assert len(provider.requests) == 2
        unsubscribe()
    finally:
        runtime.close()
        provider.close()


def test_local_http_max_steps_aborts_turn_and_allows_recovery(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    provider = _Provider(
        [
            _Action(
                kind="sse",
                events=_tool_call_events("call-echo", "echo", '{"text":"x"}'),
            ),
            _Action(kind="sse", events=_text_events("after cap")),
        ]
    )
    endpoint = _endpoint(provider.url, max_retries=0)
    runtime = LocalRuntime(
        LocalSettings(
            data_dir=tmp_path,
            compact_enabled=False,
            jobs_enabled=False,
            subagents_enabled=False,
            max_steps=1,
            primary=endpoint,
        ),
        domains=(DomainPack(id="echo", tools=(_echo_tool(calls),)),),
    )
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "call a tool")
        view = _wait(
            runtime,
            session_id,
            lambda item: item["status"] == "idle" and len(provider.requests) >= 1,
        )
        events = runtime._states[session_id].handle.session.events
        ends = [event for event in events if event.type == "turn/end"]
        assert ends
        assert ends[-1].data["reason"]["kind"] == "aborted"
        assert calls == ["echo"]
        assert len(provider.requests) == 1
        assert view["pendingApprovals"] == []
        runtime.submit(session_id, "next")
        view = _wait(
            runtime,
            session_id,
            lambda item: item["status"] == "idle"
            and len(_assistant_texts(item)) >= 1,
        )
        assert _assistant_texts(view)[-1] == "after cap"
        assert len(provider.requests) == 2
    finally:
        runtime.close()
        provider.close()
