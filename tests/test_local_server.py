from __future__ import annotations

import re
import time
from pathlib import Path

from fastapi.testclient import TestClient

from bookfriend.harness.llm import LlmRuntime, Route, RoutePlan

from bookfriend.local.config import LocalSettings, ModelEndpoint
from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.server import create_app

from v1_04_helpers import ScriptedAdapter, text_script


def _make_runtime(
    tmp_path: Path, scripts: list[object] | None = None
) -> tuple[LocalRuntime, ScriptedAdapter | None]:
    if scripts is None:
        return LocalRuntime(
            LocalSettings(
                data_dir=tmp_path,
                compact_enabled=False,
                jobs_enabled=False,
                subagents_enabled=False,
            )
        ), None
    adapter = ScriptedAdapter(scripts)
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    settings = LocalSettings(
        data_dir=tmp_path,
        primary=ModelEndpoint(
            provider="p",
            model="m",
            base_url="http://test.invalid",
            api_key="test-key",
            context_window=200_000,
            max_output_tokens=1024,
        ),
        compact_enabled=False,
        jobs_enabled=False,
        subagents_enabled=False,
    )
    runtime = LocalRuntime(
        settings,
        llm=llm,
        route_plan=RoutePlan(routes=(Route("p", "m"),)),
    )
    return runtime, adapter


def _wait_for_assistant(client: TestClient, session_id: str) -> dict:
    deadline = time.monotonic() + 5.0
    last: dict = {}
    while time.monotonic() < deadline:
        last = client.get(f"/api/sessions/{session_id}").json()
        messages = last.get("messages", [])
        if last.get("status") == "idle" and messages and messages[-1].get("role") == "assistant":
            return last
        time.sleep(0.01)
    raise AssertionError(f"timed out: {last}")


def test_health_and_session_api(tmp_path: Path) -> None:
    runtime, _adapter = _make_runtime(tmp_path, [text_script("hello api")])
    app = create_app(runtime)
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "Local Harness" in page.text
        js_asset = re.search(r'src="(/static/assets/[^"]+\.js)"', page.text)
        css_asset = re.search(r'href="(/static/assets/[^"]+\.css)"', page.text)
        assert js_asset is not None
        assert css_asset is not None
        assert client.get(js_asset.group(1)).status_code == 200
        assert client.get(css_asset.group(1)).status_code == 200

        health = client.get("/api/health").json()
        assert health["ok"] is True
        assert health["mode"] == "local-single-user"
        assert health["modelConfigured"] is True

        created = client.post("/api/sessions", json={"title": "t"}).json()
        session_id = created["id"]
        assert created["title"] == "t"
        assert client.get("/api/sessions").json()["sessions"][0]["id"] == session_id

        response = client.post(
            f"/api/sessions/{session_id}/messages", json={"text": "hi"}
        )
        assert response.status_code == 202
        view = _wait_for_assistant(client, session_id)
        assert view["messages"][-1]["role"] == "assistant"
        assert client.get("/api/sessions").json()["sessions"][0]["title"] == "t"

        assert client.post(f"/api/sessions/{session_id}/cancel").json() == {
            "cancelled": False
        }
        assert client.delete(f"/api/sessions/{session_id}").status_code == 204
        assert client.get(f"/api/sessions/{session_id}").status_code == 404


def test_unconfigured_model_is_reported_and_message_rejected(tmp_path: Path) -> None:
    runtime, _adapter = _make_runtime(tmp_path)
    app = create_app(runtime)
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        health = client.get("/api/health").json()
        assert health["modelConfigured"] is False
        session = client.post("/api/sessions", json={}).json()
        response = client.post(
            f"/api/sessions/{session['id']}/messages", json={"text": "hi"}
        )
        assert response.status_code == 503
        assert "not configured" in response.json()["detail"]


def test_unknown_session_returns_404(tmp_path: Path) -> None:
    runtime, _adapter = _make_runtime(tmp_path)
    app = create_app(runtime)
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        assert client.get("/api/sessions/does-not-exist").status_code == 404
        assert (
            client.post(
                "/api/sessions/does-not-exist/messages", json={"text": "hi"}
            ).status_code
            == 404
        )
