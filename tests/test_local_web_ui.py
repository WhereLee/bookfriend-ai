from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from bookfriend.local.config import LocalSettings
from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.server import create_app


def _client(tmp_path: Path) -> tuple[LocalRuntime, TestClient]:
    runtime = LocalRuntime(
        LocalSettings(
            data_dir=tmp_path,
            compact_enabled=False,
            jobs_enabled=False,
            subagents_enabled=False,
        )
    )
    return runtime, TestClient(create_app(runtime), base_url="http://127.0.0.1:8000")


def test_web_ui_has_approval_panel_tool_cards_stats_and_draft_rendering(
    tmp_path: Path,
) -> None:
    runtime, client = _client(tmp_path)
    try:
        index = client.get("/")
        assert index.status_code == 200
        html = index.text
        for element_id in (
            'id="approvals"',
            'id="approval-list"',
            'id="runtime-panel"',
            'id="usage-stats"',
            'id="circuit-stats"',
            'id="instructions-stats"',
            'id="subagents-list"',
            'id="jobs-list"',
            'id="subagent-dialog"',
            'id="subagent-close"',
        ):
            assert element_id in html
        assert "需要你的审批" in html
        assert "子代理" in html
        assert "后台任务" in html

        script = client.get("/static/app.js")
        assert script.status_code == 200
        js = script.text
        assert "innerHTML" not in js
        for marker in (
            "pendingApprovals",
            "approval_resolved",
            "resolveApproval",
            "/approvals/",
            "callView",
            "resultView",
            "originalTokens",
            "omittedChars",
            "spillPath",
            "truncated",
            "meta",
            "interruptedDraft",
            "已中断的回复（未完成）",
            "usage",
            "circuit",
            "instructions",
            "subagents",
            "jobs",
            "subagent_event",
            "job_event",
            "openSubagentDetail",
            "killJob",
            "compactThresholdTokens",
            "message.liveText",
            "resumeSession",
        ):
            assert marker in js
        assert "percent >= 75" not in js

        styles = client.get("/static/styles.css")
        assert styles.status_code == 200
        css = styles.text
        for marker in (
            ".approval-card",
            ".tool-card",
            ".diff-old",
            ".interrupted",
            ".runtime-panel",
            ".record-card",
            ".dialog",
        ):
            assert marker in css
    finally:
        runtime.close()
