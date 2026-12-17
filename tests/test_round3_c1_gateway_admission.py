from __future__ import annotations

import threading
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
from quota_helpers import (
    DEFAULT_SECRET,
    gateway_headers,
    make_runtime,
)
from v1_04_helpers import text_script

from bookfriend.app.gateway_principal import resolve_gateway_principal
from bookfriend.app.routes import create_production_router


def blocking_script(started: threading.Event):
    def script(options):
        started.set()
        while not options.cancel.cancelled:
            time.sleep(0.005)
        return
        yield

    return script


def make_client(tmp_path, scripts):
    harness, record, adapter = make_runtime(tmp_path, scripts, None)
    app = FastAPI()
    app.include_router(create_production_router(harness))
    return harness, record, adapter, TestClient(app)


def post_message(client, session_id, headers, *, text="你好", message_id=None):
    body = {"text": text}
    if message_id is not None:
        body["clientMessageId"] = message_id
    return client.post(
        f"/api/harness/sessions/{session_id}/messages",
        json=body,
        headers=headers,
    )


def wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def cleanup_sessions(harness, session_ids) -> None:
    for session_id in session_ids:
        try:
            harness.cancel(session_id)
        except Exception:
            pass
    wait_until(
        lambda: not any(
            getattr(harness._runtimes.get(session_id), "busy", False)
            for session_id in session_ids
        ),
        timeout=3.0,
    )


def test_quota_off_signed_context_enforces_per_user_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOKFRIEND_INTERNAL_AUTH_SECRET", DEFAULT_SECRET)
    started = [threading.Event() for _ in range(4)]
    scripts = [blocking_script(event) for event in started]
    scripts.append(text_script("其他用户正常回答"))
    harness, _record, adapter, client = make_client(tmp_path, scripts)
    accepted: list[str] = []
    try:
        user_sessions = [
            harness.create_session("book-1")["id"] for _ in range(5)
        ]
        other_session = harness.create_session("book-1")["id"]
        headers = gateway_headers(DEFAULT_SECRET, 7)

        for index in range(4):
            response = post_message(
                client,
                user_sessions[index],
                headers,
                message_id=f"m-{index}",
            )
            assert response.status_code == 200, response.text
            assert response.json() == {
                "accepted": True,
                "sessionId": user_sessions[index],
            }
            accepted.append(user_sessions[index])

        assert all(event.wait(3.0) for event in started)
        assert wait_until(
            lambda: all(
                getattr(harness._runtimes.get(session_id), "busy", False)
                for session_id in accepted
            )
        )
        assert {
            harness._session_users[session_id] for session_id in accepted
        } == {7}
        assert len(adapter.calls) == 4

        rejected = post_message(
            client, user_sessions[4], headers, message_id="m-4"
        )
        assert rejected.status_code == 429
        assert rejected.json() == {"detail": "你的并发对话已达上限，请稍后再试"}
        assert rejected.headers["Retry-After"] == "2"
        assert user_sessions[4] not in harness._runtimes
        assert user_sessions[4] not in harness._session_users
        assert len(adapter.calls) == 4

        other_headers = gateway_headers(DEFAULT_SECRET, 8)
        other = post_message(
            client, other_session, other_headers, message_id="m-other"
        )
        assert other.status_code == 200, other.text
        runtime = harness._runtimes[other_session]
        runtime._agent.when_idle()
        assert harness._session_users[other_session] == 8
        assert len(adapter.calls) == 5
    finally:
        cleanup_sessions(harness, accepted + [other_session])
        harness.close()


def test_quota_off_forged_or_missing_context_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOKFRIEND_INTERNAL_AUTH_SECRET", DEFAULT_SECRET)
    harness, _record, adapter, client = make_client(
        tmp_path, [text_script("正常回答")]
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        valid = gateway_headers(DEFAULT_SECRET, 7)

        cases = [
            {},
            {"X-Bookfriend-Context": valid["X-Bookfriend-Context"]},
            gateway_headers(DEFAULT_SECRET, 7, signature="f" * 64),
            gateway_headers(DEFAULT_SECRET, 7, expires_at=1),
        ]
        for headers in cases:
            response = post_message(
                client, session_id, headers, message_id="m-bad"
            )
            assert response.status_code == 401, response.text
            assert response.json() == {"detail": "缺少或无效的网关用户上下文"}
        assert adapter.calls == []
        assert session_id not in harness._runtimes
        assert session_id not in harness._session_users

        ok = post_message(client, session_id, valid, message_id="m-ok")
        assert ok.status_code == 200, ok.text
        runtime = harness._runtimes[session_id]
        runtime._agent.when_idle()
        assert len(adapter.calls) == 1
        assert harness._session_users[session_id] == 7
    finally:
        cleanup_sessions(harness, [session_id])
        harness.close()


def test_without_secret_bare_and_forged_headers_are_not_trusted(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("BOOKFRIEND_INTERNAL_AUTH_SECRET", raising=False)
    harness, _record, adapter, client = make_client(
        tmp_path, [text_script("回答一"), text_script("回答二")]
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        forged = gateway_headers(DEFAULT_SECRET, 7, signature="f" * 64)
        bare = {"X-Bookfriend-Context": forged["X-Bookfriend-Context"]}

        assert resolve_gateway_principal(harness, forged) is None
        assert resolve_gateway_principal(harness, bare) is None

        first = post_message(client, session_id, forged, message_id="m-1")
        assert first.status_code == 200, first.text
        runtime = harness._runtimes[session_id]
        runtime._agent.when_idle()
        assert session_id not in harness._session_users
        assert len(adapter.calls) == 1

        second = post_message(client, session_id, bare, message_id="m-2")
        assert second.status_code == 200, second.text
        runtime._agent.when_idle()
        assert session_id not in harness._session_users
        assert len(adapter.calls) == 2
    finally:
        cleanup_sessions(harness, [session_id])
        harness.close()
