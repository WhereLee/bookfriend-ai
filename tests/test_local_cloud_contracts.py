from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from fastapi.testclient import TestClient

from bookfriend.local.config import LocalSettings
from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.server import create_app
from support.cloud_stub import CloudGatewayStub
from support.local import (
    assistant_texts,
    free_port,
    make_runtime,
    wait_view,
)
from support.loopback import Action, Provider, loopback_endpoint

BASE = "http://127.0.0.1:8000"
SERVICE_TOKEN = "sk-bf-cloudstub"

DORMANT_STATUS = {
    "configured": False,
    "connected": False,
    "mode": None,
    "baseUrl": None,
    "account": None,
    "models": [],
    "ignoredModels": 0,
    "wallet": None,
    "subscription": None,
    "recentUsage": None,
    "notices": None,
    "noticesError": None,
    "products": None,
    "capabilities": {
        "wallet": False,
        "usage": False,
        "notices": False,
        "orders": False,
        "account": False,
        "tickets": False,
    },
    "login": None,
    "lastError": None,
}


def _settings(
    tmp_path: Path,
    stub: CloudGatewayStub,
    *,
    primary: Any = None,
) -> LocalSettings:
    values: dict[str, Any] = {
        "data_dir": tmp_path,
        "compact_enabled": False,
        "jobs_enabled": False,
        "subagents_enabled": False,
        "cloud_base_url": stub.base_url,
        "cloud_timeout_s": 2.0,
        "cloud_device_poll_max_s": 30.0,
    }
    if primary is not None:
        values["primary"] = primary
    return LocalSettings(**values)


@contextmanager
def _cloud_only(
    tmp_path: Path, stub: CloudGatewayStub
) -> Iterator[tuple[LocalRuntime, TestClient]]:
    runtime = LocalRuntime(_settings(tmp_path, stub))
    with TestClient(create_app(runtime), base_url=BASE) as client:
        yield runtime, client


@contextmanager
def _with_local(
    tmp_path: Path,
    stub: CloudGatewayStub,
    actions: list[Action] | None = None,
) -> Iterator[tuple[LocalRuntime, TestClient, Provider]]:
    local = Provider(list(actions or []))
    primary = loopback_endpoint(local.url, provider="localbyok", model="local-model")
    runtime = LocalRuntime(_settings(tmp_path, stub, primary=primary))
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            yield runtime, client, local
    finally:
        local.close()


def _wait_health(
    client: TestClient, predicate: Any, *, timeout: float = 5.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        last = client.get("/api/health").json()
        if predicate(last):
            return last
        time.sleep(0.02)
    raise AssertionError(f"health condition not met: {last}")


def _connect_with_token(client: TestClient, token: str = SERVICE_TOKEN) -> dict[str, Any]:
    response = client.post("/api/cloud/token", json={"token": token})
    assert response.status_code == 200, response.text
    return response.json()


def _connect_with_device(client: TestClient, stub: CloudGatewayStub) -> dict[str, Any]:
    started = client.post("/api/cloud/connect/start", json={"clientName": "测试客户端"})
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["login"]["pending"] is True
    assert body["login"]["userCode"] == "WXYZ-2345"
    stub.approve_device()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        response = client.post("/api/cloud/connect/poll")
        if response.status_code == 409:
            assert response.json()["error"]["code"] == "CLOUD_DEVICE_PENDING"
            time.sleep(0.02)
            continue
        assert response.status_code == 200, response.text
        payload = response.json()
        if payload["connected"]:
            return payload
        time.sleep(0.02)
    raise AssertionError("device login did not complete in time")


def _send(
    runtime: LocalRuntime,
    client: TestClient,
    session_id: str,
    text: str,
    expected: str,
) -> dict[str, Any]:
    response = client.post(f"/api/sessions/{session_id}/messages", json={"text": text})
    assert response.status_code == 202, response.text
    return wait_view(
        runtime,
        session_id,
        lambda view: any(expected in item for item in assistant_texts(view)),
    )


def test_unconfigured_cloud_is_dormant_and_existing_health_shape_is_unchanged(
    tmp_path: Path,
) -> None:
    runtime, _adapter = make_runtime(tmp_path)
    with TestClient(create_app(runtime), base_url=BASE) as client:
        status = client.get("/api/cloud/status")
        assert status.status_code == 200
        assert status.json() == DORMANT_STATUS

        health = client.get("/api/health").json()
        assert health["cloud"] == {
            "configured": False,
            "connected": False,
            "modelCount": 0,
        }
        assert health["routes"] == [
            {
                "provider": "p",
                "model": "m",
                "protocol": "chat_completions",
                "contextWindow": 200_000,
                "maxOutputTokens": 1_024,
            }
        ]
        assert "cloud" not in health["routes"][0]

        for path, payload in (
            ("/api/cloud/connect/start", {"clientName": "x"}),
            ("/api/cloud/connect/poll", {}),
            ("/api/cloud/token", {"token": SERVICE_TOKEN}),
            ("/api/cloud/disconnect", {}),
            ("/api/cloud/refresh", {}),
        ):
            response = client.post(path, json=payload)
            assert response.status_code == 409, path
            body = response.json()
            assert sorted(body) == ["detail", "error"]
            assert body["error"]["code"] == "CLOUD_NOT_CONFIGURED"
            assert body["error"]["retryable"] is False


def test_device_login_connects_never_exposes_tokens_and_enables_cloud_chat(
    tmp_path: Path,
) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (runtime, client):
            initial = client.get("/api/cloud/status").json()
            assert initial["configured"] is True
            assert initial["connected"] is False
            assert initial["models"] == []
            assert initial["wallet"] is None
            assert initial["login"] is None
            health = client.get("/api/health").json()
            assert health["modelConfigured"] is False
            assert health["cloud"] == {"configured": True, "connected": False, "modelCount": 0}

            started = client.post(
                "/api/cloud/connect/start", json={"clientName": "测试客户端"}
            )
            assert started.status_code == 200
            started_body = started.json()
            assert started_body["login"]["pending"] is True
            assert started_body["login"]["verificationUri"] == "http://cloud.test/device"
            assert started_body["login"]["intervalS"] == 0.05
            assert 0 < started_body["login"]["expiresInS"] <= 60
            assert "deviceCode" not in started_body["login"]
            assert "dc_cloud_" not in started.text

            pending = client.post("/api/cloud/connect/poll")
            assert pending.status_code == 409
            assert pending.json()["error"]["code"] == "CLOUD_DEVICE_PENDING"
            assert pending.json()["error"]["retryable"] is True

            stub.approve_device()
            deadline = time.monotonic() + 5.0
            connected: dict[str, Any] = {}
            while time.monotonic() < deadline:
                response = client.post("/api/cloud/connect/poll")
                if response.status_code == 200 and response.json()["connected"]:
                    connected = response.json()
                    break
                assert response.status_code in {200, 409}, response.text
                time.sleep(0.02)
            assert connected, "device login did not connect"

            assert connected["mode"] == "device"
            assert connected["account"] == stub.user
            assert [m["id"] for m in connected["models"]] == ["cloud-flash", "cloud-pro"]
            assert connected["models"][0] == {
                "id": "cloud-flash",
                "displayName": "云端轻量模型",
                "contextWindow": 128_000,
                "maxOutputTokens": 8_192,
                "allowed": True,
                "multiplier": 1.0,
            }
            assert connected["wallet"]["totalAvailableMicros"] == 6_000_000
            assert connected["subscription"]["planCode"] == "reader-pro"
            assert [item["requestId"] for item in connected["recentUsage"]] == [
                "bfreq_stub_1"
            ]
            assert connected["recentUsage"][0]["costMicros"] == 45_000
            assert connected["capabilities"] == {
                "wallet": True,
                "usage": True,
                "notices": True,
                "orders": True,
                "account": True,
                "tickets": True,
            }
            assert connected["login"] is None
            assert connected["lastError"] is None

            # Tokens are stored on disk but never returned by any local API.
            assert stub.last_access_token
            assert stub.last_refresh_token
            for secret in (
                stub.last_access_token,
                stub.last_refresh_token,
                "dc_cloud_",
                SERVICE_TOKEN,
            ):
                assert secret not in json.dumps(connected, ensure_ascii=False)
            auth_file = tmp_path / "cloud-auth.json"
            auth = json.loads(auth_file.read_text(encoding="utf-8"))
            assert auth["mode"] == "device"
            assert auth["baseUrl"] == stub.base_url
            assert auth["accessToken"] == stub.last_access_token
            assert auth["refreshToken"] == stub.last_refresh_token
            assert auth["account"] == stub.user

            health = _wait_health(
                client,
                lambda item: item["cloud"]["connected"]
                and item["modelConfigured"] is True,
            )
            assert health["cloud"] == {
                "configured": True,
                "connected": True,
                "modelCount": 2,
            }
            assert health["provider"] == "bookfriend-cloud"
            assert health["model"] == "cloud-flash"
            assert health["protocol"] == "chat_completions"
            assert health["contextWindow"] == 128_000
            assert health["maxOutputTokens"] == 8_192
            assert health["routes"] == [
                {
                    "provider": "bookfriend-cloud",
                    "model": "cloud-flash",
                    "protocol": "chat_completions",
                    "contextWindow": 128_000,
                    "maxOutputTokens": 8_192,
                    "cloud": True,
                },
                {
                    "provider": "bookfriend-cloud",
                    "model": "cloud-pro",
                    "protocol": "chat_completions",
                    "contextWindow": 256_000,
                    "maxOutputTokens": 16_384,
                    "cloud": True,
                },
            ]

            session_id = client.post("/api/sessions", json={}).json()["id"]
            view = _send(runtime, client, session_id, "你好", stub.chat_text)
            assert any(stub.chat_text in item for item in assistant_texts(view))
            chats = stub.chat_requests()
            assert len(chats) == 1
            assert chats[0]["headers"]["authorization"] == f"Bearer {stub.last_access_token}"
            assert chats[0]["body"]["model"] == "cloud-flash"
            assert stub.chat_text not in client.get("/api/cloud/status").text
            # The gateway's request id header rides the terminal chunk into the assistant message
            # so each reply can be aligned with its single metered usage record.
            assert stub.last_chat_request_id == "bfreq_stub_chat_001"
            assistant_messages = [
                message for message in view["messages"] if message.get("role") == "assistant"
            ]
            assert assistant_messages[-1]["providerRequestId"] == stub.last_chat_request_id
            # The id alone is metadata: no token counts or prices leak into the message.
            assert "costMicros" not in assistant_messages[-1]
    finally:
        stub.close()


def test_service_token_mode_connects_models_and_chat_without_wallet(
    tmp_path: Path,
) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (runtime, client):
            status = _connect_with_token(client)
            assert status["connected"] is True
            assert status["mode"] == "service-token"
            assert status["account"] is None
            assert [m["id"] for m in status["models"]] == ["cloud-flash", "cloud-pro"]
            assert status["wallet"] is None
            assert status["recentUsage"] is None
            assert status["capabilities"] == {
                "wallet": False,
                "usage": False,
                "notices": False,
                "orders": False,
                "account": False,
                "tickets": False,
            }
            assert SERVICE_TOKEN not in json.dumps(status, ensure_ascii=False)
            auth = json.loads(
                (tmp_path / "cloud-auth.json").read_text(encoding="utf-8")
            )
            assert auth["mode"] == "service-token"
            assert auth["serviceToken"] == SERVICE_TOKEN

            health = _wait_health(client, lambda item: item["modelConfigured"] is True)
            assert health["provider"] == "bookfriend-cloud"
            assert [route["model"] for route in health["routes"]] == [
                "cloud-flash",
                "cloud-pro",
            ]
            assert all(route.get("cloud") is True for route in health["routes"])

            session_id = client.post("/api/sessions", json={}).json()["id"]
            _send(runtime, client, session_id, "套餐你好", stub.chat_text)
            chats = stub.chat_requests()
            assert len(chats) == 1
            assert chats[0]["headers"]["authorization"] == f"Bearer {SERVICE_TOKEN}"
            assert chats[0]["body"]["model"] == "cloud-flash"

            invalid = client.post("/api/cloud/token", json={"token": "sk-bf-invalid"})
            assert invalid.status_code == 401
            assert invalid.json()["error"]["code"] == "CLOUD_AUTH_FAILED"
            assert client.get("/api/cloud/status").json()["connected"] is True

            blank = client.post("/api/cloud/token", json={"token": "   "})
            assert blank.status_code == 400
            assert blank.json()["error"]["code"] == "INVALID_REQUEST"
    finally:
        stub.close()


def test_merges_local_and_cloud_models_persists_selection_and_keeps_history(
    tmp_path: Path,
) -> None:
    stub = CloudGatewayStub()
    try:
        actions = [Action.text("来自本地回复")]
        with _with_local(tmp_path, stub, actions) as (runtime, client, local):
            before = client.get("/api/health").json()
            assert before["modelConfigured"] is True
            assert before["provider"] == "localbyok"
            assert before["routes"] == [
                {
                    "provider": "localbyok",
                    "model": "local-model",
                    "protocol": "chat_completions",
                    "contextWindow": 200_000,
                    "maxOutputTokens": 4_096,
                }
            ]
            assert before["cloud"] == {
                "configured": True,
                "connected": False,
                "modelCount": 0,
            }

            _connect_with_token(client)
            health = _wait_health(
                client, lambda item: item["cloud"]["connected"] and len(item["routes"]) == 3
            )
            assert health["provider"] == "localbyok"
            assert health["model"] == "local-model"
            assert health["routes"][0] == before["routes"][0]
            assert health["routes"][1]["model"] == "cloud-flash"
            assert health["routes"][1]["cloud"] is True
            assert health["routes"][2]["model"] == "cloud-pro"

            switched = client.put(
                "/api/model",
                json={
                    "provider": "bookfriend-cloud",
                    "model": "cloud-pro",
                    "protocol": "chat_completions",
                },
            )
            assert switched.status_code == 200, switched.text
            assert switched.json()["provider"] == "bookfriend-cloud"
            assert switched.json()["model"] == "cloud-pro"
            selection = json.loads(
                (tmp_path / "model-selection.json").read_text(encoding="utf-8")
            )
            assert selection == {
                "provider": "bookfriend-cloud",
                "model": "cloud-pro",
                "protocol": "chat_completions",
            }

            session_id = client.post("/api/sessions", json={}).json()["id"]
            first = _send(runtime, client, session_id, "第一问", stub.chat_text)
            assert len(stub.chat_requests()) == 1
            assert stub.chat_requests()[0]["body"]["model"] == "cloud-pro"
            assert local.requests == []

            back = client.put(
                "/api/model",
                json={
                    "provider": "localbyok",
                    "model": "local-model",
                    "protocol": "chat_completions",
                },
            )
            assert back.status_code == 200
            second = _send(runtime, client, session_id, "第二问", "来自本地回复")
            assert len(local.requests) == 1
            assert len(stub.chat_requests()) == 1
            texts = assistant_texts(second)
            assert texts == [stub.chat_text, "来自本地回复"]
            roles = [message["role"] for message in second["messages"] if message["role"] in {"user", "assistant"}]
            assert roles == ["user", "assistant", "user", "assistant"]
            assert assistant_texts(first) == [stub.chat_text]

            again = client.put(
                "/api/model",
                json={
                    "provider": "bookfriend-cloud",
                    "model": "cloud-flash",
                    "protocol": "chat_completions",
                },
            )
            assert again.status_code == 200
            assert again.json()["model"] == "cloud-flash"

        # Restart with the same data dir: cloud connection and cloud selection persist.
        restarted = LocalRuntime(_settings(tmp_path, stub, primary=loopback_endpoint(
            "http://127.0.0.1:9/v1", provider="localbyok", model="local-model"
        )))
        try:
            with TestClient(create_app(restarted), base_url=BASE) as client2:
                health = client2.get("/api/health").json()
                assert health["cloud"]["connected"] is True
                assert health["cloud"]["modelCount"] == 2
                assert health["provider"] == "bookfriend-cloud"
                assert health["model"] == "cloud-flash"
                assert health["modelSelectionWarning"] is None
        finally:
            restarted.close()
    finally:
        stub.close()


def test_subscription_failure_never_falls_back_to_local_provider(
    tmp_path: Path,
) -> None:
    stub = CloudGatewayStub()
    try:
        with _with_local(
            tmp_path, stub, [Action.text("来自本地（不应出现）")]
        ) as (runtime, client, local):
            _connect_with_token(client)
            _wait_health(client, lambda item: len(item["routes"]) == 3)
            assert (
                client.put(
                    "/api/model",
                    json={
                        "provider": "bookfriend-cloud",
                        "model": "cloud-flash",
                        "protocol": "chat_completions",
                    },
                ).status_code
                == 200
            )

            stub.chat_mode = "quota"
            session_id = client.post("/api/sessions", json={}).json()["id"]
            accepted = client.post(
                f"/api/sessions/{session_id}/messages", json={"text": "额度不足时问"}
            )
            assert accepted.status_code == 202
            view = wait_view(
                runtime, session_id, lambda item: item.get("lastTurnError") is not None
            )
            error = view["lastTurnError"]
            assert error["code"] == "QUOTA"
            assert "余额不足" in error["message"]
            assert assistant_texts(view) == []
            assert len(stub.chat_requests()) == 1
            assert local.requests == []
            assert view["lastFallback"] is None

            stub.chat_mode = "auth"
            second_session = client.post("/api/sessions", json={}).json()["id"]
            assert (
                client.post(
                    f"/api/sessions/{second_session}/messages",
                    json={"text": "鉴权失败时问"},
                ).status_code
                == 202
            )
            auth_view = wait_view(
                runtime,
                second_session,
                lambda item: item.get("lastTurnError") is not None,
            )
            assert auth_view["lastTurnError"]["code"] == "AUTH"
            assert local.requests == []
            assert len(stub.chat_requests()) == 2

            # An explicit switch back to the local model still works.
            assert (
                client.put(
                    "/api/model",
                    json={
                        "provider": "localbyok",
                        "model": "local-model",
                        "protocol": "chat_completions",
                    },
                ).status_code
                == 200
            )
            stub.chat_mode = "ok"
            third = client.post("/api/sessions", json={}).json()["id"]
            _send(runtime, client, third, "切回本地", "来自本地（不应出现）")
            assert len(local.requests) == 1
            assert len(stub.chat_requests()) == 2
    finally:
        stub.close()


def test_refresh_updates_caches_models_and_rotates_tokens(
    tmp_path: Path,
) -> None:
    stub = CloudGatewayStub()
    # Short TTL (2s): the refresh window is a quarter of the TTL, so connecting does not
    # rotate tokens, but a token past its window triggers exactly one rotation.
    stub.access_expires_in = 2.0
    try:
        with _cloud_only(tmp_path, stub) as (runtime, client):
            connected = _connect_with_device(client, stub)
            assert stub.refresh_count == 0
            first_access = stub.last_access_token
            assert connected["wallet"]["totalAvailableMicros"] == 6_000_000
            assert "rt_cloud_1" in stub.valid_refresh_tokens

            stub.wallet["totalAvailableMicros"] = 9_000_000
            stub.add_model()
            time.sleep(1.6)

            refreshed = client.post("/api/cloud/refresh")
            assert refreshed.status_code == 200, refreshed.text
            body = refreshed.json()
            assert body["wallet"]["totalAvailableMicros"] == 9_000_000
            assert [m["id"] for m in body["models"]] == [
                "cloud-flash",
                "cloud-pro",
                "cloud-mini",
            ]
            assert stub.refresh_count == 1
            assert stub.last_access_token != first_access
            assert "rt_cloud_1" not in stub.valid_refresh_tokens
            assert "rt_cloud_2" in stub.valid_refresh_tokens
            auth_after = json.loads(
                (tmp_path / "cloud-auth.json").read_text(encoding="utf-8")
            )
            assert auth_after["accessToken"] == stub.last_access_token
            assert auth_after["refreshToken"] == stub.last_refresh_token

            health = _wait_health(
                client, lambda item: len(item["routes"]) == 3
            )
            assert [route["model"] for route in health["routes"]] == [
                "cloud-flash",
                "cloud-pro",
                "cloud-mini",
            ]

            session_id = client.post("/api/sessions", json={}).json()["id"]
            _send(runtime, client, session_id, "刷新后聊天", stub.chat_text)
            chats = stub.chat_requests()
            assert len(chats) == 1
            assert chats[0]["headers"]["authorization"] == f"Bearer {stub.last_access_token}"
            assert stub.last_access_token != first_access
    finally:
        stub.close()


def test_early_revoked_access_token_refreshes_once_on_401(
    tmp_path: Path,
) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (_runtime, client):
            connected = _connect_with_device(client, stub)
            assert connected["connected"] is True
            assert stub.refresh_count == 0
            stub.valid_access_tokens.clear()

            refreshed = client.post("/api/cloud/refresh")
            assert refreshed.status_code == 200, refreshed.text
            assert stub.refresh_count == 1
            assert refreshed.json()["connected"] is True
            assert refreshed.json()["lastError"] is None
            assert stub.last_access_token in stub.valid_access_tokens
    finally:
        stub.close()


def test_disconnect_falls_back_to_local_model_and_preserves_session_history(
    tmp_path: Path,
) -> None:
    stub = CloudGatewayStub()
    try:
        with _with_local(tmp_path, stub, [Action.text("本地继续回复")]) as (
            runtime,
            client,
            local,
        ):
            _connect_with_token(client)
            _wait_health(client, lambda item: len(item["routes"]) == 3)
            assert (
                client.put(
                    "/api/model",
                    json={
                        "provider": "bookfriend-cloud",
                        "model": "cloud-pro",
                        "protocol": "chat_completions",
                    },
                ).status_code
                == 200
            )
            session_id = client.post("/api/sessions", json={}).json()["id"]
            _send(runtime, client, session_id, "云端一问", stub.chat_text)

            disconnected = client.post("/api/cloud/disconnect")
            assert disconnected.status_code == 200
            status = disconnected.json()
            assert status["connected"] is False
            assert status["models"] == []
            assert status["wallet"] is None
            assert status["mode"] is None
            assert not (tmp_path / "cloud-auth.json").exists()
            assert not (tmp_path / "cloud-models.json").exists()

            health = client.get("/api/health").json()
            assert health["cloud"] == {
                "configured": True,
                "connected": False,
                "modelCount": 0,
            }
            assert health["provider"] == "localbyok"
            assert health["model"] == "local-model"
            assert health["modelConfigured"] is True
            assert health["routes"] == [
                {
                    "provider": "localbyok",
                    "model": "local-model",
                    "protocol": "chat_completions",
                    "contextWindow": 200_000,
                    "maxOutputTokens": 4_096,
                }
            ]
            selection = json.loads(
                (tmp_path / "model-selection.json").read_text(encoding="utf-8")
            )
            assert selection["provider"] == "localbyok"
            assert selection["model"] == "local-model"

            continued = _send(runtime, client, session_id, "本地继续", "本地继续回复")
            assert assistant_texts(continued) == [stub.chat_text, "本地继续回复"]
            assert len(local.requests) == 1
            assert len(stub.chat_requests()) == 1

            second = client.post("/api/cloud/disconnect")
            assert second.status_code == 200
            assert second.json()["connected"] is False
    finally:
        stub.close()


def test_disconnect_without_local_model_revokes_tokens_and_unconfigures_chat(
    tmp_path: Path,
) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (runtime, client):
            _connect_with_device(client, stub)
            _wait_health(client, lambda item: item["modelConfigured"] is True)
            session_id = client.post("/api/sessions", json={}).json()["id"]
            _send(runtime, client, session_id, "云端聊天", stub.chat_text)
            refresh_token = stub.last_refresh_token
            assert refresh_token in stub.valid_refresh_tokens

            disconnected = client.post("/api/cloud/disconnect")
            assert disconnected.status_code == 200
            assert disconnected.json()["connected"] is False
            assert stub.logout_count == 1
            assert refresh_token not in stub.valid_refresh_tokens
            assert not (tmp_path / "cloud-auth.json").exists()

            health = client.get("/api/health").json()
            assert health["modelConfigured"] is False
            assert health["routes"] == []
            assert health["cloud"] == {
                "configured": True,
                "connected": False,
                "modelCount": 0,
            }

            rejected = client.post(
                f"/api/sessions/{session_id}/messages", json={"text": "断开后还能发吗"}
            )
            assert rejected.status_code == 503
            assert rejected.json()["error"]["code"] == "MODEL_NOT_CONFIGURED"

            history = client.get(f"/api/sessions/{session_id}")
            assert history.status_code == 200
            assert stub.chat_text in [text for text in assistant_texts(history.json())]
    finally:
        stub.close()


def test_cloud_connect_attaches_agent_to_existing_unconfigured_session(
    tmp_path: Path,
) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (runtime, client):
            created = client.post("/api/sessions", json={})
            assert created.status_code == 201
            session_id = created.json()["id"]
            assert runtime._states[session_id].agent is None
            assert (
                client.post(
                    f"/api/sessions/{session_id}/messages", json={"text": "先建后连"}
                ).status_code
                == 503
            )
            _connect_with_token(client)
            _wait_health(client, lambda item: item["modelConfigured"] is True)
            assert runtime._states[session_id].agent is not None
            _send(runtime, client, session_id, "先建后连", stub.chat_text)
            assert len(stub.chat_requests()) == 1
    finally:
        stub.close()


def test_cloud_error_mapping_for_expired_login_unreachable_and_corrupt_credentials(
    tmp_path: Path,
) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path / "expired", stub) as (_runtime, client):
            started = client.post("/api/cloud/connect/start", json={"clientName": "x"})
            assert started.status_code == 200
            stub.expire_devices()
            deadline = time.monotonic() + 5.0
            payload: dict[str, Any] | None = None
            while time.monotonic() < deadline:
                response = client.post("/api/cloud/connect/poll")
                if response.status_code == 410:
                    assert response.json()["error"]["code"] == "CLOUD_DEVICE_EXPIRED"
                    assert response.json()["error"]["retryable"] is False
                    payload = client.get("/api/cloud/status").json()
                    break
                time.sleep(0.02)
            assert payload is not None, "device login did not expire"
            assert payload["connected"] is False
            assert payload["login"]["pending"] is False
            assert payload["login"]["error"]
            assert payload["lastError"]
    finally:
        stub.close()

    # Unreachable cloud address: connection refused maps to retryable CLOUD_UNREACHABLE.
    closed_port = free_port()
    dead_settings = LocalSettings(
        data_dir=tmp_path / "unreachable",
        compact_enabled=False,
        jobs_enabled=False,
        subagents_enabled=False,
        cloud_base_url=f"http://127.0.0.1:{closed_port}",
        cloud_timeout_s=1.0,
    )
    dead_runtime = LocalRuntime(dead_settings)
    try:
        with TestClient(create_app(dead_runtime), base_url=BASE) as client:
            response = client.post("/api/cloud/connect/start", json={"clientName": "x"})
            assert response.status_code == 503
            assert response.json()["error"]["code"] == "CLOUD_UNREACHABLE"
            assert response.json()["error"]["retryable"] is True
            status = client.get("/api/cloud/status").json()
            assert status["configured"] is True
            assert status["connected"] is False
    finally:
        dead_runtime.close()

    # Corrupt credential file: explicit lastError instead of silently appearing connected.
    corrupt_dir = tmp_path / "corrupt"
    corrupt_dir.mkdir(parents=True, exist_ok=True)
    (corrupt_dir / "cloud-auth.json").write_text("{not-json", encoding="utf-8")
    stub2 = CloudGatewayStub()
    try:
        with _cloud_only(corrupt_dir, stub2) as (_runtime, client):
            status = client.get("/api/cloud/status").json()
            assert status["configured"] is True
            assert status["connected"] is False
            assert "凭据" in status["lastError"]
            health = client.get("/api/health").json()
            assert health["modelConfigured"] is False
            assert health["cloud"]["connected"] is False
    finally:
        stub2.close()


def test_device_status_exposes_notices_and_products_with_capabilities(
    tmp_path: Path,
) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (_runtime, client):
            connected = _connect_with_device(client, stub)
            assert connected["capabilities"] == {
                "wallet": True,
                "usage": True,
                "notices": True,
                "orders": True,
                "account": True,
                "tickets": True,
            }
            notices = connected["notices"]
            assert notices["unreadCount"] == 2
            assert [item["kind"] for item in notices["items"]] == [
                "QUOTA_WARN",
                "RENEWAL_UPCOMING",
                "RENEWAL_FAILED",
            ]
            assert notices["items"][2]["read"] is True
            assert [p["code"] for p in connected["products"]] == [
                "pack-10",
                "reader-monthly",
            ]
            assert connected["noticesError"] is None

            # Marking a single notice read refreshes the unread count from the gateway.
            marked = client.post("/api/cloud/notices/11/read")
            assert marked.status_code == 200, marked.text
            assert marked.json()["notices"]["unreadCount"] == 1
            # Unknown notice id is treated as already handled (404 tolerated).
            missing = client.post("/api/cloud/notices/999/read")
            assert missing.status_code == 200, missing.text
            assert missing.json()["notices"]["unreadCount"] == 1

            all_read = client.post("/api/cloud/notices/read-all")
            assert all_read.status_code == 200, all_read.text
            assert all_read.json()["notices"]["unreadCount"] == 0
            invalid = client.post("/api/cloud/notices/0/read")
            assert invalid.status_code == 400
            assert invalid.json()["error"]["code"] == "INVALID_REQUEST"
    finally:
        stub.close()


def test_notice_fetch_failure_keeps_previous_cache_and_does_not_fail_refresh(
    tmp_path: Path,
) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (_runtime, client):
            connected = _connect_with_device(client, stub)
            assert connected["notices"]["unreadCount"] == 2

            stub.notices_fail = True
            stub.wallet["totalAvailableMicros"] = 4_000_000
            refreshed = client.post("/api/cloud/refresh")
            assert refreshed.status_code == 200, refreshed.text
            body = refreshed.json()
            assert body["wallet"]["totalAvailableMicros"] == 4_000_000
            assert body["notices"]["unreadCount"] == 2
            assert isinstance(body["noticesError"], str) and body["noticesError"]

            stub.notices_fail = False
            recovered = client.post("/api/cloud/refresh")
            assert recovered.json()["noticesError"] is None
    finally:
        stub.close()


def test_service_token_mode_has_explicitly_disabled_notices_and_orders(
    tmp_path: Path,
) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (_runtime, client):
            connected = _connect_with_token(client)
            assert connected["notices"] is None
            assert connected["products"] is None
            assert connected["capabilities"]["notices"] is False
            assert connected["capabilities"]["orders"] is False
            for path, payload in (
                ("/api/cloud/notices/11/read", None),
                ("/api/cloud/notices/read-all", None),
                ("/api/cloud/orders", {"productCode": "pack-10"}),
            ):
                response = client.post(path, json=payload)
                assert response.status_code == 409, path
                assert response.json()["error"]["code"] == "CLOUD_NOT_CONFIGURED"
            assert client.get("/api/cloud/orders/BFP202612310001").status_code == 409
            assert client.get("/api/cloud/usage/bfreq_stub_1").status_code == 409
            # Service tokens never touch reader-only endpoints.
            assert stub.requests_to("/api/notifications") == []
    finally:
        stub.close()


def test_orders_create_query_and_paid_transition(tmp_path: Path) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (_runtime, client):
            _connect_with_device(client, stub)

            created = client.post("/api/cloud/orders", json={"productCode": "pack-10"})
            assert created.status_code == 200, created.text
            order = created.json()
            assert order["orderNo"] == "BFP202612310001"
            assert order["status"] == "CREATED"
            assert order["amountFen"] == 1000
            assert order["payUrl"] == (
                f"{stub.base_url}/vp/cashier/BFP202612310001"
            )
            order_requests = stub.requests_to("/api/payment/orders")
            assert len(order_requests) == 1
            assert order_requests[0]["headers"]["idempotency-key"].startswith(
                "bf-client-"
            )
            assert order_requests[0]["body"] == {"productCode": "pack-10"}

            pending = client.get("/api/cloud/orders/BFP202612310001")
            assert pending.status_code == 200
            assert pending.json()["status"] == "CREATED"

            stub.pay_order("BFP202612310001")
            paid = client.get("/api/cloud/orders/BFP202612310001")
            assert paid.json()["status"] == "PAID"

            bad_product = client.post("/api/cloud/orders", json={"productCode": "../x"})
            assert bad_product.status_code == 400
            assert bad_product.json()["error"]["code"] == "INVALID_REQUEST"
            bad_order = client.get("/api/cloud/orders/bad order!")
            assert bad_order.status_code == 400
            unknown_product = client.post(
                "/api/cloud/orders", json={"productCode": "missing-pack"}
            )
            assert unknown_product.status_code == 502
            assert unknown_product.json()["error"]["code"] == "CLOUD_CONNECT_FAILED"
    finally:
        stub.close()


def test_usage_detail_returns_single_request_or_explicit_not_found(
    tmp_path: Path,
) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (_runtime, client):
            _connect_with_device(client, stub)
            detail = client.get("/api/cloud/usage/bfreq_stub_1")
            assert detail.status_code == 200, detail.text
            body = detail.json()
            assert body["requestId"] == "bfreq_stub_1"
            assert body["costMicros"] == 45_000
            assert body["holdMicros"] == 500_000
            assert body["estimated"] is False
            assert body["inputUnitPriceMicrosPerMillion"] == 2_000_000
            assert body["outputUnitPriceMicrosPerMillion"] == 8_000_000

            missing = client.get("/api/cloud/usage/bfreq_missing")
            assert missing.status_code == 404
            assert missing.json()["error"]["code"] == "NOT_FOUND"
            invalid = client.get("/api/cloud/usage/a b")
            assert invalid.status_code == 400
    finally:
        stub.close()


def test_change_password_renews_local_tokens_and_maps_validation_errors(
    tmp_path: Path,
) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (_runtime, client):
            _connect_with_device(client, stub)
            old_access = stub.last_access_token
            old_refresh = stub.last_refresh_token

            wrong = client.post(
                "/api/cloud/password",
                json={"currentPassword": "WrongOld#1", "newPassword": "NewReader#Passw0rd"},
            )
            assert wrong.status_code == 400
            assert wrong.json()["error"]["code"] == "INVALID_REQUEST"
            assert "当前密码不正确" in wrong.json()["error"]["message"]

            too_short = client.post(
                "/api/cloud/password",
                json={"currentPassword": "Reader#Passw0rd", "newPassword": "short"},
            )
            assert too_short.status_code == 400
            assert too_short.json()["error"]["code"] == "INVALID_REQUEST"
    
            changed = client.post(
                "/api/cloud/password",
                json={"currentPassword": "Reader#Passw0rd", "newPassword": "NewReader#Passw0rd"},
            )
            assert changed.status_code == 200, changed.text
            body = changed.json()
            assert body["connected"] is True
            assert "accessToken" not in body and "refreshToken" not in body
            assert stub.current_password == "NewReader#Passw0rd"
            assert stub.last_access_token != old_access
            assert old_refresh not in stub.valid_refresh_tokens

            stored = json.loads((tmp_path / "cloud-auth.json").read_text(encoding="utf-8"))
            assert stored["accessToken"] == stub.last_access_token
            assert stored["refreshToken"] == stub.last_refresh_token
            assert stored["mode"] == "device"
    finally:
        stub.close()


def test_sessions_list_and_revoke_for_device_mode_only(tmp_path: Path) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (_runtime, client):
            _connect_with_device(client, stub)
            listed = client.get("/api/cloud/sessions")
            assert listed.status_code == 200, listed.text
            sessions = listed.json()["sessions"]
            assert [item["familyId"] for item in sessions] == [
                "fam0123456789abcdef",
                "famfedcba9876543210",
            ]
            assert sessions[0]["clientName"] == "BookFriend"

            removed = client.delete("/api/cloud/sessions/famfedcba9876543210")
            assert removed.status_code == 200, removed.text
            assert [item["familyId"] for item in removed.json()["sessions"]] == [
                "fam0123456789abcdef"
            ]
            # Revoking an already gone session succeeds with the refreshed list.
            again = client.delete("/api/cloud/sessions/famfedcba9876543210")
            assert again.status_code == 200
            assert [item["familyId"] for item in again.json()["sessions"]] == [
                "fam0123456789abcdef"
            ]
            invalid = client.delete("/api/cloud/sessions/bad id!")
            assert invalid.status_code == 400

        token_stub = CloudGatewayStub()
        try:
            with _cloud_only(tmp_path / "token", token_stub) as (_runtime, client):
                _connect_with_token(client)
                assert client.get("/api/cloud/sessions").status_code == 409
                assert (
                    client.delete("/api/cloud/sessions/fam0123456789abcdef").status_code
                    == 409
                )
                password = client.post(
                    "/api/cloud/password",
                    json={"currentPassword": "x", "newPassword": "NewReader#Passw0rd"},
                )
                assert password.status_code == 409
                assert token_stub.requests_to("/api/me/sessions") == []
        finally:
            token_stub.close()
    finally:
        stub.close()


def test_advance_renewal_order_flows_through_order_polling_and_conflicts(
    tmp_path: Path,
) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (_runtime, client):
            _connect_with_device(client, stub)
            created = client.post("/api/cloud/subscription/renew")
            assert created.status_code == 200, created.text
            order = created.json()
            assert order["status"] == "PAYING"
            assert order["orderNo"] == "BFP202612310001"
            assert order["amountFen"] == 1990
            assert order["payUrl"] == f"{stub.base_url}/vp/cashier/BFP202612310001"
            renew_requests = stub.requests_to("/api/me/subscription/renew")
            assert len(renew_requests) == 1
            assert renew_requests[0]["method"] == "POST"

            stub.pay_order(order["orderNo"])
            paid = client.get(f"/api/cloud/orders/{order['orderNo']}")
            assert paid.status_code == 200
            assert paid.json()["status"] == "PAID"

            # Signed auto-renew subscriptions cannot advance-renew manually (gateway 409).
            stub.subscription["autoRenew"] = True
            conflicted = client.post("/api/cloud/subscription/renew")
            assert conflicted.status_code == 400
            assert conflicted.json()["error"]["code"] == "INVALID_REQUEST"
            assert "自动续费" in conflicted.json()["error"]["message"]

        token_stub = CloudGatewayStub()
        try:
            with _cloud_only(tmp_path / "token", token_stub) as (_runtime, client):
                _connect_with_token(client)
                denied = client.post("/api/cloud/subscription/renew")
                assert denied.status_code == 409
                assert denied.json()["error"]["code"] == "CLOUD_NOT_CONFIGURED"
        finally:
            token_stub.close()
    finally:
        stub.close()


def test_ticket_attachments_upload_download_and_guards(tmp_path: Path) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (_runtime, client):
            _connect_with_device(client, stub)
            created = client.post(
                "/api/cloud/tickets",
                json={
                    "category": "BILLING",
                    "subject": "扣费截图说明",
                    "description": "附上扣费页面截图与文字说明，请核对。",
                },
            )
            ticket_no = created.json()["ticketNo"]
            png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16

            uploaded = client.post(
                f"/api/cloud/tickets/{ticket_no}/attachments",
                files={"file": ("扣费截图.png", png, "image/png")},
            )
            assert uploaded.status_code == 200, uploaded.text
            meta = uploaded.json()
            assert meta["fileName"] == "扣费截图.png"
            assert meta["contentType"] == "image/png"
            assert meta["sizeBytes"] == len(png)
            assert meta["uploaderRole"] == "READER"
            assert "content" not in meta

            detail = client.get(f"/api/cloud/tickets/{ticket_no}")
            assert [item["id"] for item in detail.json()["attachments"]] == [meta["id"]]

            downloaded = client.get(
                f"/api/cloud/tickets/{ticket_no}/attachments/{meta['id']}"
            )
            assert downloaded.status_code == 200
            assert downloaded.content == png
            assert downloaded.headers["content-type"].startswith("image/png")
            assert downloaded.headers["x-content-type-options"] == "nosniff"

            unsupported = client.post(
                f"/api/cloud/tickets/{ticket_no}/attachments",
                files={"file": ("page.html", b"<b>x</b>", "text/html")},
            )
            assert unsupported.status_code == 400
            assert "仅支持" in unsupported.json()["error"]["message"]

            missing = client.get(f"/api/cloud/tickets/{ticket_no}/attachments/999")
            assert missing.status_code == 400
            assert "附件不存在" in missing.json()["error"]["message"]

            stub.tickets[ticket_no]["status"] = "CLOSED"
            closed = client.post(
                f"/api/cloud/tickets/{ticket_no}/attachments",
                files={"file": ("note.txt", b"abc", "text/plain")},
            )
            assert closed.status_code == 400
            assert "已结案" in closed.json()["error"]["message"]

        token_stub = CloudGatewayStub()
        try:
            with _cloud_only(tmp_path / "token", token_stub) as (_runtime, client):
                _connect_with_token(client)
                assert (
                    client.post(
                        "/api/cloud/tickets/btk_any001/attachments",
                        files={"file": ("a.txt", b"abc", "text/plain")},
                    ).status_code
                    == 409
                )
                assert (
                    client.get("/api/cloud/tickets/btk_any001/attachments/1").status_code
                    == 409
                )
                assert token_stub.requests_to("/api/me/tickets") == []
        finally:
            token_stub.close()
    finally:
        stub.close()


def test_kb_self_service_and_ticket_satisfaction(tmp_path: Path) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (_runtime, client):
            _connect_with_device(client, stub)

            too_short = client.get("/api/cloud/kb", params={"q": "a"})
            assert too_short.status_code == 400
            hits = client.get("/api/cloud/kb", params={"q": "重复扣费"})
            assert hits.status_code == 200, hits.text
            data = hits.json()
            assert len(data) == 1
            assert data[0]["slug"] == "dup-charge"
            assert data[0]["score"] > 0
            missing = client.get("/api/cloud/kb", params={"q": "完全不存在的问题词"})
            assert missing.status_code == 200
            assert missing.json() == []

            helpful = client.post("/api/cloud/kb/1/feedback", json={"helpful": True})
            assert helpful.status_code == 200, helpful.text
            assert helpful.json()["helpfulCount"] == 1
            unhelpful = client.post("/api/cloud/kb/1/feedback", json={"helpful": False})
            assert unhelpful.json()["helpfulCount"] == 1
            assert unhelpful.json()["unhelpfulCount"] == 1
            missing_article = client.post(
                "/api/cloud/kb/99/feedback", json={"helpful": True}
            )
            assert missing_article.status_code == 400
            assert "文章不存在" in missing_article.json()["error"]["message"]

            created = client.post(
                "/api/cloud/tickets",
                json={
                    "category": "OTHER",
                    "subject": "满意度评价用例",
                    "description": "解决之后再给这条工单一个评价。",
                },
            )
            ticket_no = created.json()["ticketNo"]
            early = client.post(
                f"/api/cloud/tickets/{ticket_no}/satisfaction",
                json={"satisfied": True},
            )
            assert early.status_code == 400
            assert "解决后" in early.json()["error"]["message"]

            stub.tickets[ticket_no]["status"] = "RESOLVED"
            rated = client.post(
                f"/api/cloud/tickets/{ticket_no}/satisfaction",
                json={"satisfied": True, "note": "解释清楚"},
            )
            assert rated.status_code == 200, rated.text
            assert rated.json()["satisfaction"] == 1
            assert rated.json()["satisfactionNote"] == "解释清楚"
            again = client.post(
                f"/api/cloud/tickets/{ticket_no}/satisfaction",
                json={"satisfied": False},
            )
            assert again.status_code == 400
            assert "已评价" in again.json()["error"]["message"]
            bad_ticket = client.post(
                "/api/cloud/tickets/not-a-ticket/satisfaction",
                json={"satisfied": True},
            )
            assert bad_ticket.status_code == 400

        token_stub = CloudGatewayStub()
        try:
            with _cloud_only(tmp_path / "token", token_stub) as (_runtime, client):
                _connect_with_token(client)
                assert (
                    client.get("/api/cloud/kb", params={"q": "扣费 退款"}).status_code
                    == 409
                )
                assert (
                    client.post(
                        "/api/cloud/kb/1/feedback", json={"helpful": True}
                    ).status_code
                    == 409
                )
                assert (
                    client.post(
                        "/api/cloud/tickets/btk_any001/satisfaction",
                        json={"satisfied": True},
                    ).status_code
                    == 409
                )
                assert token_stub.requests_to("/api/kb/articles") == []
        finally:
            token_stub.close()
    finally:
        stub.close()


def test_connect_events_streams_terminal_connected_status_as_sse(
    tmp_path: Path,
) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (_runtime, client):
            _connect_with_device(client, stub)
            response = client.get("/api/cloud/connect/events")
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            body = response.text
            assert body.startswith("event: status\ndata: ")
            payload = json.loads(body.split("data: ", 1)[1].strip())
            assert payload["connected"] is True
            assert payload["mode"] == "device"
    finally:
        stub.close()


def test_connect_events_pushes_pending_then_connected_without_panel_polling(
    tmp_path: Path,
) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (_runtime, client):
            started = client.post("/api/cloud/connect/start", json={"clientName": "sse"})
            assert started.status_code == 200
            assert started.json()["login"]["pending"] is True
            assert stub.requests_to("/api/cloud/connect/poll") == []

            def approve_soon() -> None:
                time.sleep(0.25)
                stub.approve_device()

            approver = threading.Thread(target=approve_soon, daemon=True)
            approver.start()
            frames: list[str] = []
            with client.stream("GET", "/api/cloud/connect/events") as response:
                assert response.status_code == 200
                for line in response.iter_lines():
                    if line.startswith("data: "):
                        frames.append(line[len("data: ") :])
                    if frames and json.loads(frames[-1]).get("connected") is True:
                        break
            approver.join(timeout=2.0)
            assert len(frames) >= 2
            first = json.loads(frames[0])
            last = json.loads(frames[-1])
            assert first["login"]["pending"] is True
            assert first["login"]["userCode"] == "WXYZ-2345"
            assert last["connected"] is True
    finally:
        stub.close()


def test_slow_down_response_increases_polling_interval(tmp_path: Path) -> None:
    stub = CloudGatewayStub()
    stub.device_token_slow_down_times = 1
    try:
        with _cloud_only(tmp_path, stub) as (_runtime, client):
            started = client.post("/api/cloud/connect/start", json={"clientName": "slow"})
            assert started.status_code == 200
            stub.approve_device()
            deadline = time.monotonic() + 3.0
            interval = None
            while time.monotonic() < deadline:
                status = client.get("/api/cloud/status").json()
                browser_interval = (status.get("login") or {}).get("intervalS")
                if browser_interval is not None and browser_interval > 1.0:
                    interval = browser_interval
                    break
                time.sleep(0.05)
            assert interval is not None, "slow_down did not bump the polling interval"
            assert 5.0 <= interval <= 6.0
            assert stub.device_token_slow_down_times == 0
            # Still pending: the next poll honours the bumped 5s interval.
            assert status["connected"] is False
    finally:
        stub.close()



def test_plan_change_request_and_withdraw_for_next_period(tmp_path: Path) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (_runtime, client):
            _connect_with_device(client, stub)

            changed = client.post(
                "/api/cloud/subscription/change-plan",
                json={"planCode": "reader-pro-plus"},
            )
            assert changed.status_code == 200, changed.text
            subscription = changed.json()["subscription"]
            # Current plan and balance stay as they are; only a pending change is recorded.
            assert subscription["planCode"] == "reader-pro"
            assert subscription["periodRemainingMicros"] == 5_000_000
            assert subscription["pendingChange"]["planCode"] == "reader-pro-plus"
            assert subscription["pendingChange"]["planName"] == "书友旗舰版"
            assert subscription["pendingChange"]["priceCents"] == 3990
            assert subscription["pendingChange"]["includedMicros"] == 8_000_000
            change_requests = stub.requests_to("/api/me/subscription/change-plan")
            assert change_requests[-1]["method"] == "POST"
            assert change_requests[-1]["body"] == {"planCode": "reader-pro-plus"}

            same = client.post(
                "/api/cloud/subscription/change-plan",
                json={"planCode": "reader-pro"},
            )
            assert same.status_code == 400
            assert same.json()["error"]["code"] == "INVALID_REQUEST"
            assert "已是当前套餐" in same.json()["error"]["message"]

            # An unpaid renewal order fixes the price, so the change cannot be edited until it ends.
            stub.open_renewal_order = True
            blocked = client.post(
                "/api/cloud/subscription/change-plan",
                json={"planCode": "reader-lite"},
            )
            assert blocked.status_code == 400
            assert "未完成的续费订单" in blocked.json()["error"]["message"]
            assert client.delete("/api/cloud/subscription/change-plan").status_code == 400
            stub.open_renewal_order = False

            bad_code = client.post(
                "/api/cloud/subscription/change-plan", json={"planCode": "../x"}
            )
            assert bad_code.status_code == 400
            assert bad_code.json()["error"]["code"] == "INVALID_REQUEST"
            unknown_plan = client.post(
                "/api/cloud/subscription/change-plan", json={"planCode": "missing-plan"}
            )
            assert unknown_plan.status_code == 400
            assert "套餐不存在" in unknown_plan.json()["error"]["message"]

            withdrawn = client.delete("/api/cloud/subscription/change-plan")
            assert withdrawn.status_code == 200, withdrawn.text
            assert withdrawn.json()["subscription"]["pendingChange"] is None
            assert stub.requests_to("/api/me/subscription/change-plan")[-1]["method"] == "DELETE"
            again = client.delete("/api/cloud/subscription/change-plan")
            assert again.status_code == 400
            assert "没有待生效的套餐变更" in again.json()["error"]["message"]

        token_stub = CloudGatewayStub()
        try:
            with _cloud_only(tmp_path / "token", token_stub) as (_runtime, client):
                _connect_with_token(client)
                denied = client.post(
                    "/api/cloud/subscription/change-plan",
                    json={"planCode": "reader-pro-plus"},
                )
                assert denied.status_code == 409
                assert denied.json()["error"]["code"] == "CLOUD_NOT_CONFIGURED"
                assert client.delete("/api/cloud/subscription/change-plan").status_code == 409
                assert token_stub.requests_to("/api/me/subscription/change-plan") == []
        finally:
            token_stub.close()
    finally:
        stub.close()


def test_dispute_tickets_create_list_detail_reply_and_closed_guard(tmp_path: Path) -> None:
    stub = CloudGatewayStub()
    try:
        with _cloud_only(tmp_path, stub) as (_runtime, client):
            _connect_with_device(client, stub)

            empty = client.get("/api/cloud/tickets")
            assert empty.status_code == 200, empty.text
            assert empty.json()["items"] == []

            created = client.post(
                "/api/cloud/tickets",
                json={
                    "category": "billing",
                    "subject": "这笔扣费看不懂",
                    "description": "12 月 31 日这条回答被扣了两次？",
                    "requestId": "bfreq_stub_1",
                },
            )
            assert created.status_code == 200, created.text
            ticket = created.json()
            ticket_no = ticket["ticketNo"]
            assert ticket_no.startswith("btk_")
            assert ticket["status"] == "OPEN"
            assert ticket["category"] == "BILLING"
            assert ticket["requestId"] == "bfreq_stub_1"
            assert ticket["userId"] is None
            assert len(ticket["messages"]) == 1
            assert ticket["messages"][0]["authorRole"] == "READER"
            create_requests = stub.requests_to("/api/me/tickets")
            assert create_requests[-1]["body"] == {
                "category": "BILLING",
                "subject": "这笔扣费看不懂",
                "description": "12 月 31 日这条回答被扣了两次？",
                "requestId": "bfreq_stub_1",
            }

            listed = client.get("/api/cloud/tickets?limit=10")
            assert listed.status_code == 200
            assert [item["ticketNo"] for item in listed.json()["items"]] == [ticket_no]

            detail = client.get(f"/api/cloud/tickets/{ticket_no}")
            assert detail.status_code == 200
            assert detail.json()["messages"][0]["body"].startswith("12 月 31 日")

            bad_category = client.post(
                "/api/cloud/tickets",
                json={"category": "WHATEVER", "subject": "标题够长", "description": "描述也够长"},
            )
            assert bad_category.status_code == 400
            assert bad_category.json()["error"]["code"] == "INVALID_REQUEST"
            assert "工单类别不正确" in bad_category.json()["error"]["message"]
            unknown_request = client.post(
                "/api/cloud/tickets",
                json={
                    "category": "BILLING",
                    "subject": "扣费有疑问",
                    "description": "这条回答为什么扣费？",
                    "requestId": "bfreq_missing",
                },
            )
            assert unknown_request.status_code == 400
            assert "请求编号不存在" in unknown_request.json()["error"]["message"]
            unknown_order = client.post(
                "/api/cloud/tickets",
                json={
                    "category": "BILLING",
                    "subject": "扣费有疑问",
                    "description": "这笔订单为什么扣费？",
                    "orderNo": "bfpay_unknown",
                },
            )
            assert unknown_order.status_code == 400
            assert "订单号不存在" in unknown_order.json()["error"]["message"]
            blank = client.post(
                "/api/cloud/tickets",
                json={"category": "OTHER", "subject": "  ", "description": "   "},
            )
            assert blank.status_code == 400
            assert client.get("/api/cloud/tickets/bad id!").status_code == 400
            missing = client.get("/api/cloud/tickets/btk_missing0001")
            assert missing.status_code == 404
            assert missing.json()["error"]["code"] == "NOT_FOUND"

            replied = client.post(
                f"/api/cloud/tickets/{ticket_no}/messages",
                json={"body": "补充：我指的是 12 月 31 日上午那条。"},
            )
            assert replied.status_code == 200, replied.text
            assert len(replied.json()["messages"]) == 2
            assert replied.json()["messages"][1]["authorRole"] == "READER"
            blank_reply = client.post(
                f"/api/cloud/tickets/{ticket_no}/messages", json={"body": "   "}
            )
            assert blank_reply.status_code == 400
            stub.tickets[ticket_no]["status"] = "CLOSED"
            blocked = client.post(
                f"/api/cloud/tickets/{ticket_no}/messages", json={"body": "还想再问一句"}
            )
            assert blocked.status_code == 400
            assert "已结案" in blocked.json()["error"]["message"]

        token_stub = CloudGatewayStub()
        try:
            with _cloud_only(tmp_path / "token", token_stub) as (_runtime, client):
                _connect_with_token(client)
                assert client.get("/api/cloud/tickets").status_code == 409
                assert (
                    client.post(
                        "/api/cloud/tickets",
                        json={"category": "OTHER", "subject": "标题够长", "description": "描述够长"},
                    ).status_code
                    == 409
                )
                assert client.get("/api/cloud/tickets/btk_any001").status_code == 409
                assert (
                    client.post(
                        "/api/cloud/tickets/btk_any001/messages", json={"body": "回复"}
                    ).status_code
                    == 409
                )
                assert token_stub.requests_to("/api/me/tickets") == []
        finally:
            token_stub.close()
    finally:
        stub.close()
