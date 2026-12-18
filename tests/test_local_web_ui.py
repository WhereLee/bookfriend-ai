from __future__ import annotations

import re
from contextlib import contextmanager
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterator
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from bookfriend.local.config import LocalSettings
from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.server import create_app

_JS_ASSET = re.compile(r"^/static/assets/index-[A-Za-z0-9_-]+\.js$")
_CSS_ASSET = re.compile(r"^/static/assets/index-[A-Za-z0-9_-]+\.css$")


class _IndexDocument(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lang: str | None = None
        self.has_root = False
        self.scripts: list[str] = []
        self.styles: list[str] = []
        self.icons: list[str] = []
        self.inline_scripts: list[str] = []
        self._in_script = False
        self._script_src: str | None = None
        self._script_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "html":
            self.lang = values.get("lang")
        elif tag == "script":
            self._in_script = True
            self._script_src = values.get("src")
            self._script_chunks = []
        elif tag == "link":
            rel = (values.get("rel") or "").lower()
            href = values.get("href")
            if href and "stylesheet" in rel:
                self.styles.append(href)
            if href and "icon" in rel:
                self.icons.append(href)
        elif tag == "div" and values.get("id") == "root":
            self.has_root = True

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self._script_chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != "script" or not self._in_script:
            return
        text = "".join(self._script_chunks).strip()
        if self._script_src:
            self.scripts.append(self._script_src)
        elif text:
            self.inline_scripts.append(text)
        self._in_script = False
        self._script_src = None
        self._script_chunks = []


@contextmanager
def _served(tmp_path: Path) -> Iterator[TestClient]:
    runtime = LocalRuntime(
        LocalSettings(
            data_dir=tmp_path,
            compact_enabled=False,
            jobs_enabled=False,
            subagents_enabled=False,
        )
    )
    try:
        with TestClient(
            create_app(runtime), base_url="http://127.0.0.1:8000"
        ) as client:
            yield client
    finally:
        runtime.close()


def _document(client: TestClient) -> _IndexDocument:
    response = client.get("/")
    assert response.status_code == 200
    document = _IndexDocument()
    document.feed(response.text)
    return document


def test_spa_index_serves_local_hashed_bundle_and_favicon(tmp_path: Path) -> None:
    with _served(tmp_path) as client:
        index = client.get("/")
        assert index.status_code == 200
        document = _document(client)
        assert document.lang == "zh-CN"
        assert document.has_root is True
        assert "Local Harness" in index.text
        assert len(document.scripts) == 1
        assert _JS_ASSET.match(document.scripts[0]), document.scripts
        assert len(document.styles) == 1
        assert _CSS_ASSET.match(document.styles[0]), document.styles
        assert document.icons == ["/static/favicon.svg"]

        # The document only loads same-origin assets plus the tiny pre-paint
        # theme bootstrap used to avoid a flash of the wrong color scheme.
        for href in (*document.scripts, *document.styles, *document.icons):
            assert urlsplit(href).netloc == ""
        assert len(document.inline_scripts) == 1
        bootstrap = document.inline_scripts[0]
        assert "local-harness:theme" in bootstrap
        assert "dataset.theme" in bootstrap
        for forbidden in ("innerHTML", "eval(", "document.write", "fetch("):
            assert forbidden not in bootstrap

        script = client.get(document.scripts[0])
        styles = client.get(document.styles[0])
        favicon = client.get(document.icons[0])
        assert script.status_code == 200
        assert styles.status_code == 200
        assert favicon.status_code == 200
        assert "javascript" in script.headers["content-type"].lower()
        assert "text/css" in styles.headers["content-type"].lower()
        assert "image/svg+xml" in favicon.headers["content-type"].lower()
        assert len(script.content) > 100_000
        assert len(styles.content) > 10_000
        assert "sourceMappingURL" not in script.text
        assert "sourceMappingURL" not in styles.text
        assert "/src/main.tsx" not in index.text

        # Legacy hand-written assets were replaced by the built bundle.
        assert client.get("/static/app.js").status_code == 404
        assert client.get("/static/styles.css").status_code == 404


def test_built_bundle_contains_harness_ui_contract_markers(tmp_path: Path) -> None:
    with _served(tmp_path) as client:
        document = _document(client)
        script = client.get(document.scripts[0])
        styles = client.get(document.styles[0])
        assert script.status_code == 200
        assert styles.status_code == 200
        js = script.text
        css = styles.text

        # These markers guard the shipped build against accidentally serving a
        # stale or unrelated bundle; interaction behavior lives in the
        # frontend's Vitest/Playwright suites.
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
            assert marker in js, marker
        assert "percent >= 75" not in js
        assert "/static/app.js" not in js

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
            assert marker in css, marker
        assert "@import" not in css
