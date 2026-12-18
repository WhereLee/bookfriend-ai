from __future__ import annotations

import json
import time
from pathlib import Path

from bookfriend.harness.session import JsonlSessionPersistence, SessionHeader
from bookfriend.local.config import LocalSettings
from bookfriend.local.runtime import LocalRuntime


def _build_session(root: Path, session_id: str, target_events: int) -> None:
    persistence = JsonlSessionPersistence(root / "sessions")
    handle = persistence.create(
        SessionHeader(
            id=session_id,
            created_at=1_700_000_000_000,
            metadata={"title": session_id},
        )
    )
    session = handle.session
    turn = 0
    while len(session.events) < target_events:
        turn += 1
        call = f"call-{turn}"
        session.append("turn/start", {"turn": turn})
        session.append(
            "user/message",
            {
                "id": f"u-{turn}",
                "role": "user",
                "content": [
                    {"type": "text", "text": f"请阅读第 {turn} 段材料并记录关键事实。"}
                ],
            },
        )
        session.append("step/start", {"turn": turn, "step": 1})
        session.append(
            "assistant/message",
            {
                "turn": turn,
                "step": 1,
                "attemptId": f"a-{turn}",
                "stream": [],
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": f"已记录第 {turn} 段的关键事实。"}
                    ],
                    "source": {"kind": "model", "provider": "p", "model": "m"},
                },
                "usage": {
                    "inputTokens": 40,
                    "outputTokens": 10,
                    "totalTokens": 50,
                },
            },
        )
        session.append(
            "tool/call",
            {
                "turn": turn,
                "step": 1,
                "callId": call,
                "name": "reader",
                "arguments": "{}",
                "sideEffects": {"readOnly": True},
            },
        )
        session.append(
            "tool/result",
            {
                "turn": turn,
                "step": 1,
                "message": {
                    "role": "tool",
                    "toolCallId": call,
                    "content": [{"type": "text", "text": f"第 {turn} 段输出"}],
                    "isError": False,
                },
                "callView": {
                    "title": "Read",
                    "kind": "read",
                    "card": "generic",
                    "raw_input": {},
                    "content": [],
                    "locations": [],
                },
                "resultView": {
                    "title": "Read result",
                    "card": "read",
                    "path": "doc.txt",
                    "lines": [{"number": 1, "text": "x"}],
                },
            },
        )
        session.append("step/end", {"turn": turn, "step": 1})
        session.append("turn/end", {"turn": turn, "reason": {"kind": "completed"}})
    handle.close()


def test_ten_thousand_event_session_view_and_reload_budget(
    tmp_path: Path,
) -> None:
    _build_session(tmp_path, "scale-10k", 10_000)
    settings = LocalSettings(
        data_dir=tmp_path,
        compact_enabled=False,
        jobs_enabled=False,
        subagents_enabled=False,
    )
    started = time.monotonic()
    runtime = LocalRuntime(settings)
    startup_s = time.monotonic() - started
    try:
        started = time.monotonic()
        listed = runtime.list_sessions()
        list_first_s = time.monotonic() - started
        started = time.monotonic()
        again = runtime.list_sessions()
        list_cached_s = time.monotonic() - started
        assert listed == again
        assert [item["id"] for item in listed] == ["scale-10k"]

        started = time.monotonic()
        view = runtime.get_session("scale-10k")
        get_first_s = time.monotonic() - started
        started = time.monotonic()
        cached = runtime.get_session("scale-10k")
        get_cached_s = time.monotonic() - started
        assert cached["eventCount"] == view["eventCount"] == 10_000
        assert len(view["presentations"]) == 1_250
        assert len(view["messages"]) == 3_750
        assert view["usage"]["calls"] == 1_250
        snapshot_bytes = len(
            json.dumps({"type": "snapshot", **view}, ensure_ascii=False).encode()
        )
        assert snapshot_bytes < 4 * 1024 * 1024

        state = runtime._states["scale-10k"]
        state.handle.session.append(
            "user/message",
            {
                "id": "u-new",
                "role": "user",
                "content": [{"type": "text", "text": "new message"}],
            },
        )
        started = time.monotonic()
        after_append = runtime.get_session("scale-10k")
        recompute_s = time.monotonic() - started
        assert after_append["eventCount"] == 10_001
        assert after_append["messages"][-1]["content"][0]["text"] == "new message"

        assert startup_s < 5.0
        assert list_first_s < 5.0
        assert list_cached_s < 0.1
        assert get_first_s < 5.0
        assert get_cached_s < 0.1
        assert recompute_s < 5.0
    finally:
        runtime.close()
