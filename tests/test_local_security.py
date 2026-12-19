from __future__ import annotations
import re
from pathlib import Path
from fastapi.testclient import TestClient
from bookfriend.local.server import create_app
from support.local import make_runtime
BASE = "http://127.0.0.1:8000"

def _client(tmp_path: Path, **overrides):
    runtime, _adapter = make_runtime(tmp_path, **overrides)
    client = TestClient(create_app(runtime), base_url=BASE)
    return runtime, client

def test_health_is_minimal_and_host_origin_cross_site_guards_hold(tmp_path: Path) -> None:
    runtime, client = _client(tmp_path)
    try:
        health = client.get("/api/health")
        assert health.status_code == 200
        text = health.text
        assert str(tmp_path) not in text and "test-key" not in text
        assert "dataDir" not in health.json() and "apiKey" not in health.json()
        evil_host = client.get("/api/health", headers={"host": "evil.example"})
        assert evil_host.status_code == 421
        assert evil_host.json()["error"]["code"] == "HOST_NOT_ALLOWED"
        assert evil_host.headers["x-content-type-options"] == "nosniff"
        assert evil_host.headers["content-type"].startswith("application/json")
        assert client.get("/api/health", headers={"host": "localhost:8000"}).status_code == 200
        bad_origin = client.get("/api/sessions", headers={"origin": "http://evil.example"})
        assert bad_origin.status_code == 403
        assert bad_origin.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"
        wrong_port = client.get("/api/sessions", headers={"origin": "http://127.0.0.1:9999"})
        assert wrong_port.status_code == 403
        good_origin = client.get("/api/sessions", headers={"origin": BASE})
        assert good_origin.status_code == 200
        cross_site = client.get("/api/sessions", headers={"sec-fetch-site": "cross-site"})
        assert cross_site.status_code == 403
        assert cross_site.json()["error"]["code"] == "CROSS_SITE_BLOCKED"
        same_origin = client.get(
            "/api/sessions", headers={"sec-fetch-site": "same-origin", "origin": BASE}
        )
        assert same_origin.status_code == 200
    finally:
        client.close()
        runtime.close()

def test_cross_site_top_level_navigation_allowed_but_actions_remain_blocked(
    tmp_path: Path,
) -> None:
    runtime, client = _client(tmp_path)
    try:
        navigation = {
            "sec-fetch-site": "cross-site",
            "sec-fetch-mode": "navigate",
            "sec-fetch-dest": "document",
            "sec-fetch-user": "?1",
        }
        page = client.get("/", headers=navigation)
        assert page.status_code == 200
        assert "text/html" in page.headers["content-type"]
        assert page.headers["x-frame-options"] == "DENY"
        assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
        assert client.get("/", headers={**navigation, "sec-fetch-site": "same-site"}).status_code == 200
        api_navigation = client.get("/api/sessions", headers=navigation)
        assert api_navigation.status_code == 403
        assert api_navigation.json()["error"]["code"] == "CROSS_SITE_BLOCKED"
        form_post = client.post("/api/sessions", json={"title": "x"}, headers=navigation)
        assert form_post.status_code == 403
        assert form_post.json()["error"]["code"] == "CROSS_SITE_BLOCKED"
        framed = client.get("/", headers={**navigation, "sec-fetch-dest": "iframe"})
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
        evil_origin = client.get("/", headers={**navigation, "origin": "http://evil.example"})
        assert evil_origin.status_code == 403
        assert evil_origin.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"
    finally:
        client.close()
        runtime.close()

def test_body_limit_and_static_loopback_guards_return_canonical_envelopes(
    tmp_path: Path,
) -> None:
    runtime, client = _client(tmp_path, max_body_bytes=1024)
    try:
        response = client.post("/api/sessions", json={"title": "x" * 2000})
        assert response.status_code == 413
        body = response.json()
        assert body["error"]["code"] == "REQUEST_TOO_LARGE"
        assert body["error"]["retryable"] is False
        assert body["detail"] == body["error"]["message"]
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["content-type"] == "application/json; charset=utf-8"
        assert client.get("/").status_code == 200
        assert client.get("/", headers={"host": "evil.example"}).status_code == 421
        asset = re.search(r'(?:src|href)="(/static/[^"]+)"', client.get("/").text)
        assert asset is not None
        assert client.get(asset.group(1)).status_code == 200
        assert client.get(asset.group(1), headers={"host": "evil.example"}).status_code == 421
        assert client.get("/static/app.js").status_code == 404
        assert client.get("/static/styles.css").status_code == 404
    finally:
        client.close()
        runtime.close()
