"""独立验收：HTTP 手动压缩成功路径与 resume 错误边界（task-12 缺口 1、2）。

契约锚点：
- docs/architecture.md §5：`POST /api/sessions/{id}/compact`、`.../resume`、`.../cancel`
  返回/错误映射；统一错误信封 `{detail, error:{code,message,retryable}}`。
- docs/harness-standards.md §2.2：`HARNESS_COMPACT_PIN_USER_BRIEF` / `CompactSpec`。
- docs/harness-standards.md §5：手动压缩错误映射；恢复语义 `POST /resume`。
- docs/novel.md §5：搜索缓存与压缩后的读模型契约。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from bookfriend.harness.llm import BlockStart, TextDelta
from bookfriend.local.server import create_app
from support.local import make_runtime, wait_view
from support.scripted import text_script

BASE = "http://127.0.0.1:8000"
SUMMARY_MARKER = "SUMMARY-MARKER-7a3c"


def _message_text(message: dict[str, Any]) -> str:
    parts: list[str] = []
    for block in message.get("content", []):
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts)


def _view_texts(view: dict[str, Any]) -> list[str]:
    return [
        _message_text(message)
        for message in view.get("messages", [])
        if isinstance(message, dict)
    ]


def _blocks_text(blocks: Any) -> str:
    parts: list[str] = []
    if isinstance(blocks, list):
        for block in blocks:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
    return "\n".join(parts)


def _session_events(data_dir: Path, session_id: str) -> list[dict[str, Any]]:
    path = data_dir / "sessions" / f"{session_id}.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines if line.strip()]
    return [record for record in records if record.get("type") != "session/header"]


def _send_and_wait(
    client: TestClient, runtime: Any, session_id: str, text: str, expected: str
) -> dict[str, Any]:
    sent = client.post(f"/api/sessions/{session_id}/messages", json={"text": text})
    assert sent.status_code == 202
    return wait_view(
        runtime,
        session_id,
        lambda view: view["status"] == "idle"
        and expected in _view_texts(view),
    )


def _error_envelope(response: Any) -> dict[str, Any]:
    body = response.json()
    assert set(body) == {"detail", "error"}
    error = body["error"]
    assert set(error) == {"code", "message", "retryable"}
    assert isinstance(body["detail"], str) and body["detail"]
    assert error["message"] == body["detail"]
    assert isinstance(error["retryable"], bool)
    return body


# ---------------------------------------------------------------------------
# 缺口 1：POST /api/sessions/{id}/compact 成功路径
# ---------------------------------------------------------------------------


def test_http_compact_success_persists_checkpoint_and_continues_conversation(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    runtime, adapter = make_runtime(
        data_dir,
        [
            text_script("draft answer"),
            text_script(SUMMARY_MARKER),
            text_script("follow-up answer"),
        ],
        compact_enabled=True,
        compact_retain_ratio=0.0,
        compact_summary_max_tokens=256,
    )
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            created = client.post("/api/sessions", json={})
            assert created.status_code == 201
            session_id = created.json()["id"]
            long_question = "long user question " + "material " * 300
            before = _send_and_wait(
                client, runtime, session_id, long_question, "draft answer"
            )
            assert any("material material" in text for text in _view_texts(before))

            response = client.post(f"/api/sessions/{session_id}/compact")
            assert response.status_code == 200
            body = response.json()
            assert set(body) == {"compacted", "sessionId"}
            assert body == {"compacted": True, "sessionId": session_id}

            events = _session_events(data_dir, session_id)
            types = [event["type"] for event in events]
            assert types.count("compaction/start") == 1
            assert types.count("compaction/summary") == 1
            assert types.count("compaction/end") == 1
            start_index = types.index("compaction/start")
            summary_index = types.index("compaction/summary")
            end_index = types.index("compaction/end")
            assert start_index < summary_index < end_index
            assert not events[end_index]["data"].get("error")

            checkpoint_index = next(
                index
                for index, event in enumerate(events)
                if event["type"] == "user/message"
                and isinstance(event["data"].get("source"), dict)
                and event["data"]["source"].get("kind") == "compact-checkpoint"
            )
            assert start_index < checkpoint_index < end_index
            checkpoint = events[checkpoint_index]
            assert checkpoint["surfaceOp"]["op"] == "replace"
            assert checkpoint["sourceEventSeqs"]
            assert SUMMARY_MARKER in _message_text(checkpoint["data"])
            assert SUMMARY_MARKER in _blocks_text(
                events[summary_index]["data"].get("summary")
            )

            compacted_view = client.get(f"/api/sessions/{session_id}").json()
            assert compacted_view["status"] == "idle"
            compacted_texts = _view_texts(compacted_view)
            assert any(SUMMARY_MARKER in text for text in compacted_texts)
            assert not any("material material" in text for text in compacted_texts)

            after = _send_and_wait(
                client, runtime, session_id, "follow-up question", "follow-up answer"
            )
            after_texts = _view_texts(after)
            assert any(SUMMARY_MARKER in text for text in after_texts)
            assert any("follow-up question" in text for text in after_texts)
            assert not any("material material" in text for text in after_texts)

        follow_up_call = adapter.calls[-1]
        assert any(
            "follow-up question" in _blocks_text(
                [{"text": getattr(block, "text", "")} for block in message.content]
            )
            for message in follow_up_call.messages
        )
        assert any(
            SUMMARY_MARKER
            in _blocks_text(
                [{"text": getattr(block, "text", "")} for block in message.content]
            )
            for message in follow_up_call.messages
        )
    finally:
        runtime.close()


def test_http_compact_without_compactable_range_is_noop(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    runtime, _adapter = make_runtime(
        data_dir,
        [text_script("short answer")],
        compact_enabled=True,
    )
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            created = client.post("/api/sessions", json={})
            assert created.status_code == 201
            session_id = created.json()["id"]
            before = _send_and_wait(client, runtime, session_id, "hi", "short answer")

            response = client.post(f"/api/sessions/{session_id}/compact")
            assert response.status_code == 200
            assert response.json() == {"compacted": False, "sessionId": session_id}

            events = _session_events(data_dir, session_id)
            assert not any(
                event["type"].startswith("compaction/") for event in events
            )

            after = client.get(f"/api/sessions/{session_id}").json()
            assert _view_texts(after) == _view_texts(before)
            assert "short answer" in _view_texts(after)
    finally:
        runtime.close()


# ---------------------------------------------------------------------------
# 缺口 2：POST /api/sessions/{id}/resume 错误边界
# ---------------------------------------------------------------------------


def test_http_resume_missing_session_is_unified_404(tmp_path: Path) -> None:
    runtime, _adapter = make_runtime(tmp_path / "data")
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            response = client.post("/api/sessions/session-missing-7a3c/resume")
            assert response.status_code == 404
            body = _error_envelope(response)
            assert body["error"]["code"] == "SESSION_NOT_FOUND"
            assert body["error"]["retryable"] is False
            samples = client.get("/api/sessions").json()["sessions"]
            assert samples == []
            assert not (tmp_path / "data" / "sessions" / "session-missing-7a3c.jsonl").exists()
    finally:
        runtime.close()


def test_http_resume_without_pending_returns_resumed_false(tmp_path: Path) -> None:
    runtime, _adapter = make_runtime(
        tmp_path / "data", [text_script("done answer")]
    )
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            created = client.post("/api/sessions", json={})
            assert created.status_code == 201
            session_id = created.json()["id"]

            fresh = client.post(f"/api/sessions/{session_id}/resume")
            assert fresh.status_code == 200
            assert fresh.json() == {"resumed": False, "sessionId": session_id}

            _send_and_wait(client, runtime, session_id, "hello", "done answer")
            idle = client.post(f"/api/sessions/{session_id}/resume")
            assert idle.status_code == 200
            assert idle.json() == {"resumed": False, "sessionId": session_id}

            view = client.get(f"/api/sessions/{session_id}").json()
            assert view["status"] == "idle"
            assert view["pendingInputs"] == []
            assert view["needsResume"] is False
    finally:
        runtime.close()


def test_http_resume_while_running_is_409_agent_busy_and_preserves_run(
    tmp_path: Path,
) -> None:
    started = threading.Event()

    def slow(options: Any):
        yield BlockStart(index=0, block_type="text")
        yield TextDelta(index=0, text="partial")
        started.set()
        options.cancel.wait(5.0)

    runtime, _adapter = make_runtime(tmp_path / "data", [slow])
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            created = client.post("/api/sessions", json={})
            assert created.status_code == 201
            session_id = created.json()["id"]
            sent = client.post(
                f"/api/sessions/{session_id}/messages", json={"text": "slow question"}
            )
            assert sent.status_code == 202
            assert started.wait(5.0), "slow turn did not start"

            response = client.post(f"/api/sessions/{session_id}/resume")
            assert response.status_code == 409
            body = _error_envelope(response)
            assert body["error"]["code"] == "AGENT_BUSY"
            assert body["error"]["retryable"] is True

            running_view = client.get(f"/api/sessions/{session_id}").json()
            assert running_view["status"] == "running"
            assert running_view["busy"] is True
            assert runtime.get_session(session_id)["status"] == "running"

            cancelled = client.post(f"/api/sessions/{session_id}/cancel")
            assert cancelled.status_code == 200
            assert cancelled.json() == {"cancelled": True}
            idle = wait_view(
                runtime, session_id, lambda view: view["status"] == "idle"
            )
            assert idle["status"] == "idle"
            assert idle["busy"] is False
    finally:
        runtime.close()
