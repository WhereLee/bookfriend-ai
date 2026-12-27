from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from bookfriend.local.server import create_app
from support.local import make_runtime, wait_view
from support.scripted import text_script

BASE = "http://127.0.0.1:8000"


def _texts(messages: list[dict]) -> list[str]:
    return [
        block.get("text", "")
        for message in messages
        if message.get("role") in {"user", "assistant"}
        for block in message.get("content", [])
        if block.get("type") == "text"
    ]


def test_http_session_messages_cursor_pagination_contract(tmp_path: Path) -> None:
    answers = ["答一", "答二", "答三"]
    runtime, _adapter = make_runtime(
        tmp_path,
        [text_script(answer) for answer in answers],
        session_message_window=2,
    )
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            created = client.post("/api/sessions", json={})
            assert created.status_code == 201
            session_id = created.json()["id"]

            questions = ["问一", "问二", "问三"]
            for index, (question, answer) in enumerate(zip(questions, answers), 1):
                sent = client.post(
                    f"/api/sessions/{session_id}/messages", json={"text": question}
                )
                assert sent.status_code == 202
                wait_view(
                    runtime,
                    session_id,
                    lambda view, i=index, expected=answer: view["status"] == "idle"
                    and view["messagesTotal"] >= i * 2
                    and expected in _texts(view["messages"]),
                )

            view_response = client.get(f"/api/sessions/{session_id}")
            assert view_response.status_code == 200
            view = view_response.json()
            assert view["messageWindow"] == 2
            total = view["messagesTotal"]
            assert total >= 6
            assert view["hasEarlierMessages"] is True
            assert view["nextBefore"] is not None
            assert [m["anchorSeq"] for m in view["messages"]] == sorted(
                m["anchorSeq"] for m in view["messages"]
            )
            assert _texts(view["messages"]) == ["问三", "答三"]

            collected = list(view["messages"])
            cursor = view["nextBefore"]
            pages = 0
            while cursor is not None:
                response = client.get(
                    f"/api/sessions/{session_id}/messages",
                    params={"before": cursor, "limit": 2},
                )
                assert response.status_code == 200
                page = response.json()
                assert page["messagesTotal"] == total
                assert len(page["messages"]) <= 2
                collected = list(page["messages"]) + collected
                cursor = page["nextBefore"] if page["hasEarlierMessages"] else None
                pages += 1
                assert pages <= 5
            assert _texts(collected) == ["问一", "答一", "问二", "答二", "问三", "答三"]

            for bad_limit in (0, 3, "abc"):
                invalid = client.get(
                    f"/api/sessions/{session_id}/messages",
                    params={"limit": bad_limit},
                )
                assert invalid.status_code == 400
                assert invalid.json()["error"]["code"] == "INVALID_REQUEST"

            missing = client.get("/api/sessions/missing-session/messages")
            assert missing.status_code == 404
            assert missing.json()["error"]["code"] == "SESSION_NOT_FOUND"
    finally:
        runtime.close()
