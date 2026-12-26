from __future__ import annotations

import json
import threading
from pathlib import Path

from fastapi.testclient import TestClient

from bookfriend.harness.agent import AgentInbox, new_user_message
from bookfriend.harness.context import PromptContext
from bookfriend.harness.domain import DomainPack
from bookfriend.harness.llm import TextDelta
from bookfriend.harness.session import JsonlSessionPersistence, SessionHeader
from bookfriend.harness.subagent import SubagentActivationSpec
from bookfriend.local.errors import LocalError
from bookfriend.local.server import create_app
from support.local import assistant_texts, make_runtime, wait_view
from support.scripted import error_script, text_script

BASE = "http://127.0.0.1:8000"


class _SilentSubscriber:
    overflow = False

    def put_nowait(self, _item) -> None:
        return None


def test_crash_repair_exposes_pending_inputs_and_http_resume(tmp_path: Path) -> None:
    persistence = JsonlSessionPersistence(tmp_path / "sessions")
    handle = persistence.create(SessionHeader(id="crashed", created_at=0))
    session = handle.session
    session.append("turn/start", {"turn": 1})
    inbox = AgentInbox(session)
    inbox.append("next-turn", new_user_message("recovered question"))
    inbox.claim("next-turn", 1)
    handle.close()
    runtime, adapter = make_runtime(tmp_path, [text_script("recovered answer")])
    try:
        listed = {item["id"]: item for item in runtime.list_sessions()}
        assert listed["crashed"]["needsResume"] is True
        with TestClient(create_app(runtime), base_url=BASE) as client:
            listed_http = {
                item["id"]: item
                for item in client.get("/api/sessions").json()["sessions"]
            }
            assert listed_http["crashed"]["needsResume"] is True
            view = client.get("/api/sessions/crashed").json()
            assert view["status"] == "idle" and view["needsResume"] is True
            assert [item["text"] for item in view["pendingInputs"]] == ["recovered question"]
            assert view["messages"] == []
            blocked = client.post("/api/sessions/crashed/messages", json={"text": "new question"})
            assert blocked.status_code == 409
            assert blocked.json()["error"]["code"] == "PENDING_INPUTS"
            assert blocked.json()["error"]["retryable"] is False
            resumed = client.post("/api/sessions/crashed/resume")
            assert resumed.status_code == 200 and resumed.json() == {"resumed": True, "sessionId": "crashed"}
            done = wait_view(
                runtime, "crashed",
                lambda item: item["status"] == "idle"
                and any(message.get("role") == "assistant" for message in item["messages"]),
            )
            assert done["needsResume"] is False and done["pendingInputs"] == []
            assert [m["role"] for m in done["messages"] if m["role"] != "system"] == ["user", "assistant"]
            assert done["messages"][-1]["content"][0]["text"] == "recovered answer"
            assert done["title"] == "recovered question"
            assert adapter.calls[-1].messages[-1].content[0].text == "recovered question"
    finally:
        runtime.close()


def test_delete_child_session_guard_and_parent_delete_does_not_cascade(tmp_path: Path) -> None:
    runtime, adapter = make_runtime(tmp_path, router=True, jobs_enabled=False, subagents_enabled=True)
    sentinel = _SilentSubscriber()
    try:
        parent_id = runtime.create_session()["id"]
        parent = runtime._states[parent_id].agent
        adapter.add(parent_id, text_script("notice handled"))
        adapter.add_any(text_script("child result"))
        activation = runtime.subagents.start_activation(SubagentActivationSpec(
            label="delete child", prompt=({"type": "text", "text": "work"},), parent=parent, name="delete-child",
        ))
        child_id = activation.child_id
        assert activation.wait(timeout=5).stop_reason == "completed"
        wait_view(
            runtime, parent_id,
            lambda item: item["status"] == "idle" and not item["needsResume"]
            and not item["pendingInputs"] and "notice handled" in assistant_texts(item),
            timeout=8.0,
        )
        child_path = runtime.persistence.path(child_id)
        child_before = child_path.read_bytes()
        cancel_calls: list[str] = []
        original_cancel = runtime.approval_broker.cancel_session

        def spy_cancel(session_id: str) -> int:
            cancel_calls.append(session_id)
            return original_cancel(session_id)

        runtime.approval_broker.cancel_session = spy_cancel
        runtime._subscribers.setdefault(child_id, set()).add(sentinel)
        try:
            with TestClient(create_app(runtime), base_url=BASE) as client:
                get_child = client.get(f"/api/sessions/{child_id}")
                assert get_child.status_code == 409
                get_body = get_child.json()
                assert get_body["error"]["code"] == "SUBAGENT_SESSION_READ_ONLY"
                assert get_body["error"]["retryable"] is False
                assert get_body["detail"] == get_body["error"]["message"]
                detail = client.get(f"/api/sessions/{parent_id}/subagents/{child_id}")
                assert detail.status_code == 200 and detail.json()["childId"] == child_id
                state_before = set(runtime._states)
                version_before = runtime._data_version
                subscribers_before = {key: set(value) for key, value in runtime._subscribers.items()}
                calls_before = list(cancel_calls)
                deleted = client.delete(f"/api/sessions/{child_id}")
                assert deleted.status_code == 409 and deleted.json() == get_body
                assert child_path.is_file() and child_path.read_bytes() == child_before
                assert set(runtime._states) == state_before and runtime._data_version == version_before
                assert {key: set(value) for key, value in runtime._subscribers.items()} == subscribers_before
                assert cancel_calls == calls_before
                direct_error = None
                try:
                    runtime.delete_session(child_id)
                except LocalError as exc:
                    direct_error = exc
                assert direct_error is not None
                assert (direct_error.code, direct_error.status_code, direct_error.retryable, str(direct_error)) == (
                    "SUBAGENT_SESSION_READ_ONLY", 409, False, get_body["error"]["message"],
                )
                assert child_path.is_file() and child_path.read_bytes() == child_before
                root_deleted = client.delete(f"/api/sessions/{parent_id}")
                assert root_deleted.status_code == 204
                assert not runtime.persistence.path(parent_id).is_file()
                assert parent_id not in runtime._states
                assert child_path.is_file() and child_path.read_bytes() == child_before
                assert parent_id in cancel_calls and child_id not in cancel_calls
                missing = client.delete("/api/sessions/does-not-exist")
                assert missing.status_code == 404 and missing.json()["error"]["code"] == "SESSION_NOT_FOUND"
        finally:
            runtime._subscribers.get(child_id, set()).discard(sentinel)
    finally:
        runtime.close()


def test_cancel_preserves_accepted_user_message_for_resume_and_client_id(
    tmp_path: Path,
) -> None:
    started = threading.Event()

    def slow(options):
        yield TextDelta(index=0, text="partial")
        started.set()
        options.cancel.wait(2.0)

    runtime, _adapter = make_runtime(
        tmp_path / "cancel-keeps", [slow, text_script("resumed second")]
    )
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "first")
        assert started.wait(3.0)
        accepted = runtime.submit(
            session_id, "second question", message_id="web-client-1"
        )
        assert accepted == {
            "accepted": True,
            "sessionId": session_id,
            "messageId": "web-client-1",
        }
        pending = runtime.get_session(session_id)
        assert [(item["id"], item["text"]) for item in pending["pendingInputs"]] == [
            ("web-client-1", "second question")
        ]
        assert runtime.cancel(session_id) is True
        idle = wait_view(runtime, session_id, lambda item: item["status"] == "idle")
        assert idle["needsResume"] is True
        assert [(item["id"], item["text"]) for item in idle["pendingInputs"]] == [
            ("web-client-1", "second question")
        ]
        assert runtime.resume(session_id) == {
            "resumed": True,
            "sessionId": session_id,
        }
        done = wait_view(
            runtime,
            session_id,
            lambda item: item["status"] == "idle"
            and not item["needsResume"]
            and "resumed second" in assistant_texts(item),
        )
        assert done["pendingInputs"] == []
        assert any(
            message.get("id") == "web-client-1"
            for message in done["messages"]
            if message.get("role") == "user"
        )
    finally:
        runtime.close()


def test_message_id_http_contract_rejects_invalid_and_duplicate_ids(
    tmp_path: Path,
) -> None:
    runtime, _adapter = make_runtime(tmp_path / "message-id", [text_script("answer")])
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            invalid = client.post(
                f"/api/sessions/{session_id}/messages",
                json={"text": "hello", "messageId": "bad id!"},
            )
            assert invalid.status_code == 400
            assert invalid.json()["error"]["code"] == "INVALID_REQUEST"
            sent = client.post(
                f"/api/sessions/{session_id}/messages",
                json={"text": "hello", "messageId": "web-1"},
            )
            assert sent.status_code == 202
            assert sent.json() == {
                "accepted": True,
                "sessionId": session_id,
                "messageId": "web-1",
            }
            done = wait_view(
                runtime,
                session_id,
                lambda item: item["status"] == "idle"
                and "answer" in assistant_texts(item),
            )
            assert any(
                message.get("id") == "web-1"
                for message in done["messages"]
                if message.get("role") == "user"
            )
            duplicate = client.post(
                f"/api/sessions/{session_id}/messages",
                json={"text": "again", "messageId": "web-1"},
            )
            assert duplicate.status_code == 400
            assert duplicate.json()["error"]["code"] == "INVALID_REQUEST"
    finally:
        runtime.close()


def test_graceful_close_keeps_queued_input_for_resume(tmp_path: Path) -> None:
    started = threading.Event()

    def slow(options):
        yield TextDelta(index=0, text="partial")
        started.set()
        options.cancel.wait(2.0)

    runtime, _adapter = make_runtime(tmp_path, [slow])
    session_id = runtime.create_session()["id"]
    runtime.submit(session_id, "first")
    assert started.wait(2.0)
    runtime.submit(session_id, "second")
    runtime.close()
    second, adapter = make_runtime(tmp_path, [text_script("resumed second")])
    try:
        listed = {item["id"]: item for item in second.list_sessions()}
        assert listed[session_id]["needsResume"] is True
        view = second.get_session(session_id)
        assert view["status"] == "idle" and view["needsResume"] is True
        assert [item["text"] for item in view["pendingInputs"]] == ["second"]
        assert second.resume(session_id) == {"resumed": True, "sessionId": session_id}
        done = wait_view(
            second, session_id,
            lambda item: item["status"] == "idle"
            and any(message.get("role") == "assistant" for message in item["messages"]),
        )
        assert done["needsResume"] is False
        assert done["messages"][-1]["content"][0]["text"] == "resumed second"
        assert done["title"] == "first"
        assert adapter.calls[-1].messages[-1].content[0].text == "second"
    finally:
        second.close()
    third, _adapter = make_runtime(tmp_path)
    try:
        def fail_open(*_args, **_kwargs):
            raise AssertionError("list_sessions read session events")
        third.persistence.open = fail_open
        listed = {item["id"]: item for item in third.list_sessions()}
        assert listed[session_id]["title"] == "first"
        assert listed[session_id]["needsResume"] is False and listed[session_id]["eventCount"] > 0
    finally:
        third.close()


def test_corrupt_unsupported_and_missing_sessions_are_isolated(tmp_path: Path) -> None:
    runtime, _adapter = make_runtime(tmp_path)
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            good = client.post("/api/sessions", json={"title": "good"}).json()
            sessions_dir = tmp_path / "sessions"
            (sessions_dir / "broken.jsonl").write_text("{not valid json\n", encoding="utf-8")
            (sessions_dir / "bad name.jsonl").write_text("{}\n", encoding="utf-8")
            listed = client.get("/api/sessions")
            assert listed.status_code == 200
            assert [item["id"] for item in listed.json()["sessions"]] == [good["id"]]
            broken = client.get("/api/sessions/broken")
            assert broken.status_code == 422 and broken.json()["error"]["code"] == "SESSION_CORRUPT"
            missing = client.get("/api/sessions/session-missing")
            assert missing.status_code == 404 and missing.json()["error"]["code"] == "SESSION_NOT_FOUND"
            assert client.post("/api/sessions", json={"title": "after"}).status_code == 201
            persistence = JsonlSessionPersistence(sessions_dir)
            future = persistence.create(SessionHeader(id="future", created_at=0))
            future.close()
            path = persistence.path("future")
            lines = path.read_text(encoding="utf-8").splitlines()
            header = json.loads(lines[0])
            header["header"]["version"] = 999
            lines[0] = json.dumps(header)
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            unsupported = client.get("/api/sessions/future")
            assert unsupported.status_code == 422
            assert unsupported.json()["error"]["code"] == "SESSION_VERSION_UNSUPPORTED"
    finally:
        runtime.close()


def test_titles_are_normalized_bounded_and_ignore_runtime_context(tmp_path: Path) -> None:
    pack = DomainPack(
        id="context",
        prompt_contexts=(PromptContext(name="runtime-note", order=1, text="RUNTIME-ONLY CONTEXT"),),
    )
    runtime, _adapter = make_runtime(
        tmp_path, [text_script("answer"), text_script("second answer")], domains=(pack,)
    )
    try:
        empty = runtime.create_session()["id"]
        listed = {item["id"]: item for item in runtime.list_sessions()}
        assert listed[empty]["title"] == "New chat"
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "  What is the real question?  ")
        view = wait_view(
            runtime, session_id,
            lambda item: item["status"] == "idle"
            and any(message.get("role") == "assistant" for message in item["messages"]),
        )
        assert view["title"] == "What is the real question?"
        user_texts = [block["text"] for message in view["messages"] if message.get("role") == "user"
                      for block in message.get("content", []) if block.get("type") == "text"]
        assert any("RUNTIME-ONLY CONTEXT" in text for text in user_texts)
        listed = {item["id"]: item for item in runtime.list_sessions()}
        assert listed[session_id]["title"] == view["title"] and listed[session_id]["status"] == "idle"
        assert listed[session_id]["eventCount"] > 0
        long_title = "Lighthouse " * 30
        created = runtime.create_session(long_title)
        assert created["title"].startswith("Lighthouse")
        assert len(created["title"]) <= 80 and created["title"].endswith("…")
        runtime.submit(created["id"], "different first message")
        preserved = wait_view(
            runtime, created["id"],
            lambda item: item["status"] == "idle"
            and any(message.get("role") == "assistant" for message in item["messages"]),
        )
        assert preserved["title"] == created["title"]
        listed = {item["id"]: item for item in runtime.list_sessions()}
        assert listed[created["id"]]["title"] == created["title"]
    finally:
        runtime.close()


def test_failed_turn_auto_retries_same_model_and_reuses_user_message(tmp_path: Path) -> None:
    runtime, adapter = make_runtime(
        tmp_path,
        [
            error_script("CONTENT_REFUSED", "Chat completions content was filtered"),
            error_script("CONTENT_REFUSED", "Chat completions content was filtered"),
            text_script("retried answer"),
        ],
    )
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            sent = client.post(
                f"/api/sessions/{session_id}/messages",
                json={"text": "请继续讨论这个问题"},
            )
            assert sent.status_code == 202
            done = wait_view(
                runtime,
                session_id,
                lambda item: item["status"] == "idle"
                and item.get("lastTurnError") is None
                and item.get("retryState") is None
                and any(
                    message.get("role") == "assistant"
                    for message in item["messages"]
                ),
            )
            assert len(adapter.calls) == 3
            assert {
                (call.provider, call.model) for call in adapter.calls
            } == {("p", "m")}
            assert all(
                call.messages[-1].content[0].text == "请继续讨论这个问题"
                for call in adapter.calls
            )
            user_messages = [
                message for message in done["messages"] if message.get("role") == "user"
            ]
            assert len(user_messages) == 3
            assert user_messages[0].get("source") is None
            assert all(
                message["source"]["kind"] == "runtime-context"
                and message["content"][0]["text"] == "请继续讨论这个问题"
                for message in user_messages[1:]
            )
            assistants = [
                message
                for message in done["messages"]
                if message.get("role") == "assistant"
            ]
            assert assistants[-1]["content"][0]["text"] == "retried answer"
            no_error = client.post(f"/api/sessions/{session_id}/retry")
            assert no_error.status_code == 400
            assert no_error.json()["error"]["code"] == "INVALID_REQUEST"
    finally:
        runtime.close()


def test_failed_turn_retry_exhaustion_and_manual_cycle_restarts_two_retries(
    tmp_path: Path,
) -> None:
    runtime, adapter = make_runtime(
        tmp_path,
        [
            error_script("CONTENT_REFUSED", "filtered"),
            error_script("CONTENT_REFUSED", "filtered"),
            error_script("CONTENT_REFUSED", "filtered"),
            error_script("CONTENT_REFUSED", "filtered"),
            text_script("manual retry answer"),
        ],
    )
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            client.post(
                f"/api/sessions/{session_id}/messages",
                json={"text": "请继续讨论这个问题"},
            )
            exhausted = wait_view(
                runtime,
                session_id,
                lambda item: item["status"] == "idle"
                and item.get("lastTurnError") is not None
                and isinstance(item.get("retryState"), dict)
                and item["retryState"].get("exhausted") is True,
            )
            assert len(adapter.calls) == 3
            assert exhausted["lastTurnError"]["code"] == "CONTENT_REFUSED"
            assert exhausted["retryState"] == {
                "code": "CONTENT_REFUSED",
                "attempt": 2,
                "maxAttempts": 2,
                "active": False,
                "exhausted": True,
            }
            retried = client.post(f"/api/sessions/{session_id}/retry")
            assert retried.status_code == 202
            done = wait_view(
                runtime,
                session_id,
                lambda item: item["status"] == "idle"
                and item.get("lastTurnError") is None
                and item.get("retryState") is None
                and any(
                    message.get("role") == "assistant"
                    for message in item["messages"]
                ),
            )
            assert len(adapter.calls) == 5
            assistants = [
                message
                for message in done["messages"]
                if message.get("role") == "assistant"
            ]
            assert assistants[-1]["content"][0]["text"] == "manual retry answer"
            user_messages = [
                message for message in done["messages"] if message.get("role") == "user"
            ]
            assert len(user_messages) == 5
            assert all(
                message["content"][0]["text"] == "请继续讨论这个问题"
                for message in user_messages
            )
    finally:
        runtime.close()
