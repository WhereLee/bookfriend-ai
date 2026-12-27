from __future__ import annotations
import threading
from pathlib import Path
from support.local import assistant_texts, drain, wait_view
from support.loopback import Action, Provider, loopback_endpoint, loopback_runtime

def test_auth_error_surfaces_without_fallback(tmp_path: Path) -> None:
    primary = Provider([Action.error(401, "bad key", "authentication_error")])
    fallback = Provider([Action.text("must not run")])
    runtime = loopback_runtime(
        tmp_path,
        loopback_endpoint(primary.url, max_retries=0),
        fallback=loopback_endpoint(fallback.url, provider="q", model="m2"),
    )
    try:
        session_id = runtime.create_session()["id"]
        queue, unsubscribe = runtime.subscribe(session_id)
        runtime.submit(session_id, "hello")
        view = wait_view(runtime, session_id, lambda item: item["status"] == "idle" and len(primary.requests) >= 1)
        assert fallback.requests == []
        assert not any(message.get("role") == "assistant" for message in view["messages"])
        errors = [item for item in drain(queue) if item.get("type") == "error"]
        assert errors and errors[0]["code"] == "AUTH" and errors[0]["retryable"] is False
        unsubscribe()
    finally:
        runtime.close()
        primary.close()
        fallback.close()

def test_transient_server_error_is_retried(tmp_path: Path) -> None:
    primary = Provider([Action.error(500, "server boom"), Action.text("retry ok")])
    runtime = loopback_runtime(tmp_path, loopback_endpoint(primary.url, max_retries=1))
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "hello")
        view = wait_view(runtime, session_id, lambda item: item["status"] == "idle" and bool(assistant_texts(item)))
        assert assistant_texts(view)[-1] == "retry ok"
        assert len(primary.requests) == 2
        events = runtime._states[session_id].handle.session.events
        assert any(event.type == "llm/retry" for event in events)
        assert not any(
            event.type == "turn/end" and event.data["reason"]["kind"] == "error"
            for event in events
        )
    finally:
        runtime.close()
        primary.close()

def test_transient_failure_uses_fallback_route(tmp_path: Path) -> None:
    primary = Provider([Action.error(500, "primary down")])
    fallback = Provider([Action.text("fallback ok", prompt=12, completion=3)])
    runtime = loopback_runtime(
        tmp_path,
        loopback_endpoint(primary.url, max_retries=0),
        fallback=loopback_endpoint(fallback.url, provider="q", model="m2"),
    )
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "hello")
        view = wait_view(runtime, session_id, lambda item: item["status"] == "idle" and bool(assistant_texts(item)))
        assert assistant_texts(view)[-1] == "fallback ok"
        assert len(primary.requests) == 1 and len(fallback.requests) == 1
        assert fallback.requests[0]["headers"]["authorization"] == "Bearer q-key"
        assert (view["usage"]["inputTokens"], view["usage"]["outputTokens"]) == (12, 3)
    finally:
        runtime.close()
        primary.close()
        fallback.close()

def test_truncated_stream_with_partial_does_not_fall_back_or_duplicate(tmp_path: Path) -> None:
    primary = Provider([Action.truncated("partial")])
    fallback = Provider([Action.text("fallback after cut")])
    runtime = loopback_runtime(
        tmp_path,
        loopback_endpoint(primary.url, max_retries=0),
        fallback=loopback_endpoint(fallback.url, provider="q", model="m2"),
    )
    try:
        session_id = runtime.create_session()["id"]
        queue, unsubscribe = runtime.subscribe(session_id)
        runtime.submit(session_id, "hello")
        view = wait_view(runtime, session_id, lambda item: item["status"] == "idle" and len(primary.requests) >= 1)
        assert fallback.requests == []
        assert not any(message.get("role") == "assistant" for message in view["messages"])
        draft = view["interruptedDraft"]
        assert draft is not None and draft["text"] == "partial"
        errors = [item for item in drain(queue) if item.get("type") == "error"]
        assert errors and errors[0]["code"] == "STREAM_CLOSED" and errors[0]["retryable"] is True
        unsubscribe()
    finally:
        runtime.close()
        primary.close()
        fallback.close()

def test_stream_idle_timeout_surfaces_error_and_keeps_partial(tmp_path: Path) -> None:
    hold = threading.Event()
    primary = Provider([Action.held("partial", hold)])
    runtime = loopback_runtime(
        tmp_path,
        loopback_endpoint(
            primary.url,
            max_retries=0,
            request_timeout_s=2.0,
            stream_idle_timeout_s=0.3,
        ),
    )
    try:
        session_id = runtime.create_session()["id"]
        queue, unsubscribe = runtime.subscribe(session_id)
        runtime.submit(session_id, "hello")
        view = wait_view(runtime, session_id, lambda item: item["status"] == "idle" and len(primary.requests) >= 1)
        errors = [item for item in drain(queue) if item.get("type") == "error"]
        assert errors and errors[0]["code"] == "TIMEOUT" and errors[0]["retryable"] is True
        assert not any(message.get("role") == "assistant" for message in view["messages"])
        assert view["liveText"] == ""
        draft = view["interruptedDraft"]
        assert draft is not None and "partial" in draft["text"]
        unsubscribe()
    finally:
        hold.set()
        runtime.close()
        primary.close()

def test_cancel_interrupts_slow_stream_and_preserves_partial(tmp_path: Path) -> None:
    hold = threading.Event()
    primary = Provider([Action.held("streaming", hold)])
    runtime = loopback_runtime(tmp_path, loopback_endpoint(primary.url, max_retries=0))
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "hello")
        wait_view(runtime, session_id, lambda item: item["status"] == "running" and item["liveText"] == "streaming")
        assert runtime.cancel(session_id) is True
        view = wait_view(runtime, session_id, lambda item: item["status"] == "idle")
        assert view["pendingApprovals"] == []
        assert view["liveText"] == ""
        interrupted = [
            message
            for message in view["messages"]
            if message.get("role") == "assistant" and message.get("interrupted")
        ]
        assert len(interrupted) == 1
        assert any(
            block.get("type") == "text" and "streaming" in block.get("text", "")
            for block in interrupted[0].get("content", [])
        )
    finally:
        hold.set()
        runtime.close()
        primary.close()
