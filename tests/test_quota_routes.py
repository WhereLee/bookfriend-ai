from __future__ import annotations

import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from quota_helpers import (
    DEFAULT_SECRET,
    FakeQuotaClient,
    gateway_headers,
    make_runtime,
)
from v1_04_helpers import text_script

from bookfriend.app.routes import create_production_router
from bookfriend.quota import (
    QuotaConflictError,
    QuotaInsufficientCreditsError,
    QuotaUnauthorizedError,
    QuotaUnavailableError,
    QuotaValidationError,
)


def blocking_script(started: threading.Event):
    def script(options):
        started.set()
        while not options.cancel.cancelled:
            time.sleep(0.005)
        return
        yield

    return script


def make_client(tmp_path, scripts, quota):
    harness, _record, adapter = make_runtime(tmp_path, scripts, quota)
    app = FastAPI()
    app.include_router(create_production_router(harness))
    client = TestClient(app)
    session_id = harness.create_session("book-1")["id"]
    return harness, client, session_id, adapter


def runtime_of(harness, session_id):
    runtime = harness._runtimes[session_id]
    runtime._agent.when_idle()
    return runtime


def post_message(client, session_id, text="你好", **kwargs):
    headers = kwargs.pop("headers", None)
    body = {"text": text}
    if "client_message_id" in kwargs:
        body["clientMessageId"] = kwargs.pop("client_message_id")
    return client.post(
        f"/api/harness/sessions/{session_id}/messages",
        json=body,
        headers=headers or {},
    )


def test_reserve_insufficient_credits_maps_to_402(tmp_path) -> None:
    quota = FakeQuotaClient(
        reserve_error=QuotaInsufficientCreditsError(
            "额度不足",
            status=402,
            code="INSUFFICIENT_CREDITS",
            detail="额度不足",
        )
    )
    harness, client, session_id, adapter = make_client(
        tmp_path, [text_script("不会执行")], quota
    )
    try:
        response = post_message(
            client,
            session_id,
            headers=gateway_headers(DEFAULT_SECRET, 21),
            client_message_id="msg-1",
        )
        assert response.status_code == 402
        assert response.json() == {
            "detail": "额度不足，无法开始本轮对话"
        }
        assert quota.named("reserve")[0]["user_id"] == 21
        assert adapter.calls == []
        runtime = harness._runtimes.get(session_id)
        if runtime is not None:
            assert not any(
                event.type == "turn/start" for event in runtime.session.events
            )
    finally:
        harness.close()


def test_reserve_conflict_maps_to_409(tmp_path) -> None:
    quota = FakeQuotaClient(
        reserve_error=QuotaConflictError(
            "幂等键请求参数不一致",
            status=409,
            code="STATE_CONFLICT",
            detail="幂等键请求参数不一致",
        )
    )
    harness, client, session_id, _adapter = make_client(
        tmp_path, [text_script("不会执行")], quota
    )
    try:
        response = post_message(
            client,
            session_id,
            headers=gateway_headers(DEFAULT_SECRET, 21),
            client_message_id="msg-1",
        )
        assert response.status_code == 409
        assert response.json() == {
            "detail": "配额预留冲突，请稍后重试"
        }
    finally:
        harness.close()


def test_reserve_validation_maps_to_422(tmp_path) -> None:
    quota = FakeQuotaClient(
        reserve_error=QuotaValidationError(
            "非法 job_type", status=422, code="VALIDATION_FAILED"
        )
    )
    harness, client, session_id, _adapter = make_client(
        tmp_path, [text_script("不会执行")], quota
    )
    try:
        response = post_message(
            client,
            session_id,
            headers=gateway_headers(DEFAULT_SECRET, 21),
            client_message_id="msg-1",
        )
        assert response.status_code == 422
        assert response.json() == {"detail": "配额请求校验失败"}
    finally:
        harness.close()


def test_signed_context_flows_user_id_and_usage(tmp_path) -> None:
    quota = FakeQuotaClient()
    harness, client, session_id, adapter = make_client(
        tmp_path, [text_script("你好！")], quota
    )
    try:
        response = post_message(
            client,
            session_id,
            headers=gateway_headers(DEFAULT_SECRET, 42),
            client_message_id="msg-1",
        )
        assert response.status_code == 200
        assert response.json() == {
            "accepted": True,
            "sessionId": session_id,
        }
        runtime = runtime_of(harness, session_id)
        assert quota.named("reserve")[0]["user_id"] == 42
        assert quota.named("reserve")[0]["client_message_id"] == "msg-1"
        usage = quota.named("usage")
        assert len(usage) == 1
        assert usage[0]["user_id"] == 42
        assert usage[0]["outcome"] == "SUCCESS"
        assert usage[0]["source_request_id"] == "turn-msg-1:usage"
        assert len(adapter.calls) == 1
        assert runtime._quota_turn is None
    finally:
        harness.close()


def test_generated_client_message_id_is_used_for_stable_ids(tmp_path) -> None:
    quota = FakeQuotaClient()
    harness, client, session_id, _adapter = make_client(
        tmp_path, [text_script("收到")], quota
    )
    try:
        response = post_message(
            client, session_id, headers=gateway_headers(DEFAULT_SECRET, 8)
        )
        assert response.status_code == 200
        runtime_of(harness, session_id)
        reserve_key = quota.named("reserve")[0]["client_message_id"]
        assert reserve_key.startswith("srv-")
        usage = quota.named("usage")[0]
        assert usage["source_request_id"] == f"turn-{reserve_key}:usage"
    finally:
        harness.close()


def test_missing_context_without_require_degrades(tmp_path) -> None:
    quota = FakeQuotaClient(require_context=False)
    harness, client, session_id, adapter = make_client(
        tmp_path, [text_script("照常回答")], quota
    )
    try:
        response = post_message(
            client, session_id, client_message_id="msg-1"
        )
        assert response.status_code == 200
        runtime = runtime_of(harness, session_id)
        assert quota.calls == []
        assert len(adapter.calls) == 1
        assert runtime._quota_turn is None
    finally:
        harness.close()


def test_bad_signature_without_require_degrades(tmp_path) -> None:
    quota = FakeQuotaClient(require_context=False)
    harness, client, session_id, adapter = make_client(
        tmp_path, [text_script("照常回答")], quota
    )
    try:
        headers = gateway_headers(
            DEFAULT_SECRET, 42, signature="f" * 64
        )
        response = post_message(
            client, session_id, headers=headers, client_message_id="msg-1"
        )
        assert response.status_code == 200
        runtime_of(harness, session_id)
        assert quota.calls == []
        assert len(adapter.calls) == 1
    finally:
        harness.close()


@pytest.mark.parametrize(
    "headers_factory",
    [
        lambda: {},
        lambda: gateway_headers(DEFAULT_SECRET, 42, signature="f" * 64),
        lambda: gateway_headers(
            DEFAULT_SECRET, 42, expires_at=int(time.time()) - 5
        ),
    ],
    ids=["missing", "bad-signature", "expired"],
)
def test_invalid_context_rejected_when_required(
    tmp_path, headers_factory
) -> None:
    quota = FakeQuotaClient(require_context=True)
    harness, client, session_id, adapter = make_client(
        tmp_path, [text_script("不会执行")], quota
    )
    try:
        response = post_message(
            client,
            session_id,
            headers=headers_factory(),
            client_message_id="msg-1",
        )
        assert response.status_code == 401
        assert response.json() == {
            "detail": "缺少或无效的网关用户上下文"
        }
        assert quota.calls == []
        assert adapter.calls == []
    finally:
        harness.close()


def test_cancel_route_triggers_zero_usage_finalize(tmp_path) -> None:
    started = threading.Event()
    quota = FakeQuotaClient()
    harness, client, session_id, _adapter = make_client(
        tmp_path, [blocking_script(started)], quota
    )
    try:
        response = post_message(
            client,
            session_id,
            headers=gateway_headers(DEFAULT_SECRET, 42),
            client_message_id="msg-cancel",
        )
        assert response.status_code == 200
        assert started.wait(3.0)
        cancelled = client.post(
            f"/api/harness/sessions/{session_id}/cancel"
        )
        assert cancelled.status_code == 200
        assert cancelled.json() == {"cancelled": True}
        runtime_of(harness, session_id)
        assert quota.named("usage") == []
        assert quota.named("finalize") == [
            {
                "reservation_no": "RSV-test-1",
                "source": "PYTHON",
                "source_request_id": "turn-msg-cancel:finalize",
                "reason": "cancelled_without_usage",
            }
        ]
    finally:
        harness.close()


@pytest.mark.parametrize(
    "reserve_error",
    [
        QuotaUnavailableError(
            "core down", status=503, code="UNAVAILABLE"
        ),
        QuotaUnauthorizedError(
            "bad secret", status=401, code="UNAUTHORIZED"
        ),
    ],
    ids=["unavailable", "unauthorized"],
)
def test_reserve_unavailable_fails_closed_with_503(
    tmp_path, reserve_error
) -> None:
    quota = FakeQuotaClient(reserve_error=reserve_error)
    harness, client, session_id, adapter = make_client(
        tmp_path, [text_script("不会执行")], quota
    )
    try:
        response = post_message(
            client,
            session_id,
            headers=gateway_headers(DEFAULT_SECRET, 42),
            client_message_id="msg-1",
        )
        assert response.status_code == 503
        assert response.json() == {"detail": "配额服务暂不可用"}
        assert len(quota.named("reserve")) == 1
        assert quota.named("usage") == []
        assert quota.named("finalize") == []
        assert adapter.calls == []
        runtime = harness._runtimes.get(session_id)
        if runtime is not None:
            assert not any(
                event.type == "turn/start" for event in runtime.session.events
            )
    finally:
        harness.close()


def test_reserve_fail_open_degrades_when_explicitly_enabled(
    tmp_path,
) -> None:
    quota = FakeQuotaClient(
        fail_open=True,
        reserve_error=QuotaUnavailableError(
            "core down", status=503, code="UNAVAILABLE"
        ),
    )
    harness, client, session_id, adapter = make_client(
        tmp_path, [text_script("降级回答")], quota
    )
    try:
        response = post_message(
            client,
            session_id,
            headers=gateway_headers(DEFAULT_SECRET, 42),
            client_message_id="msg-1",
        )
        assert response.status_code == 200
        runtime_of(harness, session_id)
        assert len(quota.named("reserve")) == 1
        assert quota.named("usage") == []
        assert quota.named("finalize") == []
        assert len(adapter.calls) == 1
    finally:
        harness.close()


def test_empty_text_rejected_before_quota(tmp_path) -> None:
    quota = FakeQuotaClient()
    harness, client, session_id, _adapter = make_client(
        tmp_path, [text_script("不会执行")], quota
    )
    try:
        response = client.post(
            f"/api/harness/sessions/{session_id}/messages",
            json={"text": "   "},
            headers=gateway_headers(DEFAULT_SECRET, 42),
        )
        assert response.status_code == 400
        assert quota.calls == []
    finally:
        harness.close()


def test_quota_disabled_ignores_context_headers(tmp_path) -> None:
    harness, client, session_id, adapter = make_client(
        tmp_path, [text_script("照常")], None
    )
    try:
        headers = gateway_headers(DEFAULT_SECRET, 42, signature="x" * 64)
        response = post_message(
            client,
            session_id,
            headers=headers,
            client_message_id="msg-1",
        )
        assert response.status_code == 200
        runtime_of(harness, session_id)
        assert len(adapter.calls) == 1
        assert harness.quota is None
    finally:
        harness.close()
