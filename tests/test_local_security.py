from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from bookfriend.local.config import LocalSettings
from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.server import create_app

BASE = "http://127.0.0.1:8000"


def _client(tmp_path: Path, **overrides) -> tuple[LocalRuntime, TestClient]:
    values = {
        "data_dir": tmp_path,
        "compact_enabled": False,
        "jobs_enabled": False,
        "subagents_enabled": False,
    }
    values.update(overrides)
    runtime = LocalRuntime(LocalSettings(**values))
    return runtime, TestClient(create_app(runtime), base_url=BASE)


def test_health_does_not_leak_data_directory_or_credentials(tmp_path: Path) -> None:
    runtime, client = _client(tmp_path)
    try:
        response = client.get("/api/health")
        assert response.status_code == 200
        payload = response.json()
        assert payload["modelConfigured"] is False
        assert "dataDir" not in payload
        assert str(tmp_path) not in response.text
        assert "apiKey" not in response.text
        assert payload["maxParallelTools"] == 10
        assert payload["maxBodyBytes"] == 8 * 1024 * 1024
    finally:
        runtime.close()


def test_unknown_host_is_rejected(tmp_path: Path) -> None:
    runtime, client = _client(tmp_path)
    try:
        response = client.get("/api/health", headers={"host": "evil.example"})
        assert response.status_code == 421
        assert response.json()["error"]["code"] == "HOST_NOT_ALLOWED"
        assert (
            client.get(
                "/api/health", headers={"host": "localhost:8000"}
            ).status_code
            == 200
        )
    finally:
        runtime.close()


def test_cross_site_origin_and_fetch_metadata_are_rejected(tmp_path: Path) -> None:
    runtime, client = _client(tmp_path)
    try:
        bad_origin = client.get(
            "/api/sessions", headers={"origin": "http://evil.example"}
        )
        assert bad_origin.status_code == 403
        assert bad_origin.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"
        wrong_port = client.get(
            "/api/sessions", headers={"origin": "http://127.0.0.1:9999"}
        )
        assert wrong_port.status_code == 403
        good_origin = client.get(
            "/api/sessions", headers={"origin": BASE}
        )
        assert good_origin.status_code == 200
        cross_site = client.get(
            "/api/sessions", headers={"sec-fetch-site": "cross-site"}
        )
        assert cross_site.status_code == 403
        assert cross_site.json()["error"]["code"] == "CROSS_SITE_BLOCKED"
        same_origin = client.get(
            "/api/sessions",
            headers={"sec-fetch-site": "same-origin", "origin": BASE},
        )
        assert same_origin.status_code == 200
    finally:
        runtime.close()


def test_cross_site_top_level_navigation_is_allowed_but_actions_remain_blocked(
    tmp_path: Path,
) -> None:
    runtime, client = _client(tmp_path)
    try:
        navigation_headers = {
            "sec-fetch-site": "cross-site",
            "sec-fetch-mode": "navigate",
            "sec-fetch-dest": "document",
            "sec-fetch-user": "?1",
        }
        page = client.get("/", headers=navigation_headers)
        assert page.status_code == 200
        assert "text/html" in page.headers["content-type"]
        assert page.headers["x-frame-options"] == "DENY"
        assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
        same_site = client.get(
            "/", headers={**navigation_headers, "sec-fetch-site": "same-site"}
        )
        assert same_site.status_code == 200

        # API calls, state-changing form posts and framed/subresource loads stay
        # blocked even when the browser labels them as cross-site navigations.
        api_navigation = client.get("/api/sessions", headers=navigation_headers)
        assert api_navigation.status_code == 403
        assert api_navigation.json()["error"]["code"] == "CROSS_SITE_BLOCKED"
        form_post = client.post(
            "/api/sessions", json={"title": "x"}, headers=navigation_headers
        )
        assert form_post.status_code == 403
        assert form_post.json()["error"]["code"] == "CROSS_SITE_BLOCKED"
        framed = client.get(
            "/", headers={**navigation_headers, "sec-fetch-dest": "iframe"}
        )
        assert framed.status_code == 403
        asset = re.search(r'(?:src|href)="(/static/[^"]+)"', page.text)
        assert asset is not None
        subresource = client.get(
            asset.group(1),
            headers={
                "sec-fetch-site": "cross-site",
                "sec-fetch-mode": "no-cors",
                "sec-fetch-dest": "script",
            },
        )
        assert subresource.status_code == 403
        assert subresource.json()["error"]["code"] == "CROSS_SITE_BLOCKED"
        evil_origin = client.get(
            "/", headers={**navigation_headers, "origin": "http://evil.example"}
        )
        assert evil_origin.status_code == 403
        assert evil_origin.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"
    finally:
        runtime.close()


def test_request_body_limit_returns_413(tmp_path: Path) -> None:
    runtime, client = _client(tmp_path, max_body_bytes=1024)
    try:
        response = client.post(
            "/api/sessions", json={"title": "x" * 2000}
        )
        assert response.status_code == 413
        payload = response.json()
        assert payload["error"]["code"] == "REQUEST_TOO_LARGE"
        assert payload["error"]["retryable"] is False
    finally:
        runtime.close()


def test_index_and_static_are_loopback_only(tmp_path: Path) -> None:
    runtime, client = _client(tmp_path)
    try:
        assert client.get("/").status_code == 200
        assert (
            client.get("/", headers={"host": "evil.example"}).status_code == 421
        )
    finally:
        runtime.close()


def test_frontend_assets_keep_loopback_guards_and_server_derived_state(
    tmp_path: Path,
) -> None:
    runtime, client = _client(tmp_path)
    try:
        index = client.get("/")
        assert index.status_code == 200
        assets = re.findall(r'(?:src|href)="(/static/[^"]+)"', index.text)
        assert assets
        for asset in assets:
            assert client.get(asset).status_code == 200
            assert (
                client.get(asset, headers={"host": "evil.example"}).status_code
                == 421
            )
            assert (
                client.get(
                    asset, headers={"sec-fetch-site": "cross-site"}
                ).status_code
                == 403
            )
        script_path = next(asset for asset in assets if asset.endswith(".js"))
        script = client.get(script_path)
        assert script.status_code == 200
        js = script.text
        for marker in (
            "compactThresholdTokens",
            "needsResume",
            "pendingInputs",
            "interruptedDraft",
            "contextTokens",
        ):
            assert marker in js, marker
        assert "percent >= 75" not in js
    finally:
        runtime.close()
