from __future__ import annotations
import re
from pathlib import Path
from fastapi.testclient import TestClient
from bookfriend.local.server import create_app
from support.local import make_runtime
BASE = "http://127.0.0.1:8000"

def test_index_serves_hashed_bundle_with_contract_markers(tmp_path: Path) -> None:
    runtime, _adapter = make_runtime(tmp_path)
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            index = client.get("/")
            assert index.status_code == 200
            assert "text/html" in index.headers["content-type"]
            assert "/src/main.tsx" not in index.text
            script = re.search(r'src="(/static/[^"]+\.js)"', index.text)
            styles = re.search(r'href="(/static/[^"]+\.css)"', index.text)
            favicon = re.search(r'href="(/static/[^"]+\.svg)"', index.text)
            assert script and styles and favicon
            js = client.get(script.group(1))
            css = client.get(styles.group(1))
            icon = client.get(favicon.group(1))
            assert js.status_code == 200 and css.status_code == 200 and icon.status_code == 200
            assert "javascript" in js.headers["content-type"].lower()
            assert "text/css" in css.headers["content-type"].lower()
            assert "image/svg+xml" in icon.headers["content-type"].lower()
            assert len(js.content) > 100_000 and len(css.content) > 10_000
            assert "sourceMappingURL" not in js.text and "sourceMappingURL" not in css.text
            assert client.get("/static/app.js").status_code == 404
            assert client.get("/static/styles.css").status_code == 404
            for marker in (
                "pendingApprovals",
                "pendingInputs",
                "needsResume",
                "compactThresholdTokens",
                "contextTokens",
                "interruptedDraft",
                "resolveApproval",
                "/approvals/",
                "/cancel",
                "/resume",
                "/compact",
                "subagent_event",
                "job_event",
                "skipHtml",
            ):
                assert marker in js.text, marker
            assert "percent >= 75" not in js.text
            assert "/static/app.js" not in js.text
            for marker in (
                ".app-shell",
                ".chat-canvas",
                ".sidebar-canvas",
                ".composer-dock",
                ".tool-card",
                ".tool-awaiting",
                ".tool-error",
                ".diff-old",
                ".diff-new",
                ".code-block",
                ".record-card",
                ".dialog-panel",
                ".reasoning-block",
                ".markdown",
                ".status-dot",
            ):
                assert marker in css.text, marker
            assert "@import" not in css.text
    finally:
        runtime.close()
