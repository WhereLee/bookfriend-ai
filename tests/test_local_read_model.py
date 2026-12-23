from __future__ import annotations

from pathlib import Path

import bookfriend.harness.session.read_model as read_model
from bookfriend.local.config import LocalSettings
from bookfriend.local.errors import LocalError
from bookfriend.local.runtime import LocalRuntime

from support.local import local_settings, make_runtime, wait_view
from support.scripted import text_script


def _visible_texts(messages: list[dict]) -> list[str]:
    out: list[str] = []
    for message in messages:
        blocks = message.get("content")
        if not isinstance(blocks, list):
            continue
        for block in blocks:
            if isinstance(block, dict) and block.get("type") == "text":
                out.append(str(block.get("text", "")))
    return out


def test_session_view_and_messages_endpoint_page_older_history(tmp_path: Path) -> None:
    runtime, _adapter = make_runtime(
        tmp_path,
        [
            text_script("答一"),
            text_script("答二"),
            text_script("答三"),
        ],
        session_message_window=3,
    )
    try:
        session_id = runtime.create_session()["id"]
        for text in ("问一", "问二", "问三"):
            runtime.submit(session_id, text)
            wait_view(
                runtime, session_id,
                lambda item, text=text: item["status"] == "idle"
                and any(
                    block.get("text") == text.replace("问", "答")
                    for message in item["messages"]
                    if message.get("role") == "assistant"
                    for block in message.get("content", [])
                ),
            )
        projection = runtime._states[session_id].projection
        expected = projection.all_messages()
        view = runtime.get_session(session_id)
        assert view["messagesTotal"] == len(expected) == 7
        assert view["hasEarlierMessages"] is True
        assert view["messageWindow"] == 3
        assert len(view["messages"]) == 3
        assert [m["anchorSeq"] for m in view["messages"]] == sorted(
            m["anchorSeq"] for m in view["messages"]
        )
        collected = list(view["messages"])
        cursor = view["nextBefore"]
        while cursor is not None:
            page = runtime.get_session_messages(session_id, before=cursor)
            assert page["messagesTotal"] == 7
            assert len(page["messages"]) <= 3
            collected = list(page["messages"]) + collected
            cursor = page["nextBefore"] if page["hasEarlierMessages"] else None
        assert _visible_texts(collected) == _visible_texts(expected)
        stale = runtime.get_session_messages(session_id, before=0)
        assert stale["messages"] == [] and stale["hasEarlierMessages"] is False
        try:
            runtime.get_session_messages(session_id, limit=0)
        except LocalError as exc:
            assert exc.code == "INVALID_REQUEST"
        else:
            raise AssertionError("invalid limit accepted")
        try:
            runtime.get_session_messages(session_id, limit=4)
        except LocalError as exc:
            assert exc.code == "INVALID_REQUEST"
        else:
            raise AssertionError("oversized limit accepted")
    finally:
        runtime.close()


def test_runtime_view_and_list_do_not_refold_history(
    tmp_path: Path, monkeypatch
) -> None:
    runtime, _adapter = make_runtime(
        tmp_path, [text_script("first"), text_script("second")]
    )
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "hello")
        wait_view(
            runtime, session_id,
            lambda item: item["status"] == "idle"
            and any(m.get("role") == "assistant" for m in item["messages"]),
        )
        calls = 0
        original = read_model.derive_event_message

        def counted(event):
            nonlocal calls
            calls += 1
            return original(event)

        monkeypatch.setattr(read_model, "derive_event_message", counted)
        for _ in range(3):
            runtime.get_session(session_id)
        runtime.get_session_messages(session_id)
        runtime.list_sessions()
        assert calls == 0
        runtime.submit(session_id, "again")
        wait_view(
            runtime, session_id,
            lambda item: item["status"] == "idle"
            and len(item["messages"]) >= 4,
        )
        assert calls < len(runtime._states[session_id].handle.session.events)
    finally:
        runtime.close()


def test_projection_persists_across_eviction_and_restart(tmp_path: Path) -> None:
    runtime, _adapter = make_runtime(
        tmp_path, [text_script("persisted answer")], session_message_window=2,
        session_max_loaded=1, session_idle_unload_s=0.0,
    )
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "first")
        first = wait_view(
            runtime, session_id,
            lambda item: item["status"] == "idle"
            and any(m.get("role") == "assistant" for m in item["messages"]),
        )
        runtime.create_session()
        assert session_id not in runtime._states
        reloaded = runtime.get_session(session_id)
        assert reloaded["messages"] == first["messages"]
        assert reloaded["messagesTotal"] == first["messagesTotal"]
        assert reloaded["hasEarlierMessages"] == first["hasEarlierMessages"]
        assert reloaded["nextBefore"] == first["nextBefore"]
    finally:
        runtime.close()
    settings = local_settings(tmp_path, session_message_window=2)
    restarted = LocalRuntime(settings)
    try:
        view = restarted.get_session(session_id)
        assert view["messagesTotal"] == 3
        assert view["messages"][-1]["content"][0]["text"] == "persisted answer"
    finally:
        restarted.close()


def test_message_window_setting_validates() -> None:
    settings = LocalSettings.from_env({})
    assert settings.session_message_window == 200
    overridden = LocalSettings.from_env({"HARNESS_SESSION_MESSAGE_WINDOW": "50"})
    assert overridden.session_message_window == 50
    for bad in ("0", "-1", "abc"):
        try:
            LocalSettings.from_env({"HARNESS_SESSION_MESSAGE_WINDOW": bad})
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid window accepted: {bad}")
