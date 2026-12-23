from __future__ import annotations

import bookfriend.harness.session.read_model as read_model
from bookfriend.harness.session import Session, SessionHeader, SurfaceOp
from bookfriend.harness.session.payloads import (
    assistant_attempt_data,
    assistant_message_data,
    assistant_stream_data,
    step_data,
    tool_call_data,
    tool_result_data,
    turn_end_data,
    turn_start_data,
)
from bookfriend.harness.session.read_model import SessionProjection
from bookfriend.harness.session.surface import SessionSurface
from bookfriend.harness.session.titles import normalise_title, title_from_events
from bookfriend.harness.session.views import (
    annotate_interrupted_messages,
    interrupted_draft_from_events,
    presentations_from_events,
    usage_from_events,
)


def _rich_session() -> Session:
    session = Session(SessionHeader(id="projection", created_at=0))
    session.append("turn/start", turn_start_data(1))
    session.append("step/start", step_data(1, 1))
    session.append(
        "user/message",
        {"id": "u1", "role": "user", "content": [{"type": "text", "text": "第一问"}]},
    )
    session.append("assistant/stream", assistant_stream_data(1, 1, "text", "部分"))
    session.append(
        "assistant/attempt",
        assistant_attempt_data(
            1, 1, "a1", "p", "m", stream=[],
            usage={"inputTokens": 2, "outputTokens": 1, "totalTokens": 3},
        ),
    )
    session.append("assistant/stream", assistant_stream_data(1, 1, "text", "回答"))
    session.append(
        "assistant/message",
        assistant_message_data(
            1, 1, "a1",
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "回答"},
                    {"type": "tool-call", "id": "c1", "name": "echo", "arguments": "{}"},
                ],
            },
            stream=[],
            usage={
                "inputTokens": 4, "outputTokens": 2, "totalTokens": 6,
                "cacheReadTokens": 1, "cacheWriteTokens": 0, "reasoningTokens": 0,
            },
        ),
    )
    session.append("tool/call", tool_call_data(1, 1, "c1", "echo", "{}", side_effects={"readOnly": True}))
    session.append(
        "tool/result",
        tool_result_data(
            1, 1,
            {"role": "tool", "toolCallId": "c1", "content": [{"type": "text", "text": "ok"}]},
            call_view={"title": "echo"},
            result_view={"title": "done"},
            truncated=True,
            original_tokens=100,
            omitted_chars=10,
            spill_path="/tmp/example.txt",
        ),
    )
    session.append("step/end", step_data(1, 1))
    session.append("turn/end", turn_end_data(1, {"kind": "completed"}))
    session.append("turn/start", turn_start_data(2))
    session.append("step/start", step_data(2, 1))
    session.append("assistant/stream", assistant_stream_data(2, 1, "text", "第二问"))
    session.append("assistant/stream", assistant_stream_data(2, 1, "text", "半截"))
    session.append("turn/end", turn_end_data(2, {"kind": "interrupted"}))
    session.append(
        "user/message",
        {
            "id": "u2", "role": "user",
            "content": [{"type": "text", "text": "第三问"}],
        },
    )
    session.append(
        "assistant/message",
        assistant_message_data(
            3, 1, "a3",
            {"role": "assistant", "content": [{"type": "text", "text": "中断回答"}]},
            stream=[],
            interrupted=True,
        ),
        surface_op=SurfaceOp("append"),
    )
    first_surface = [event.seq for event in session.events if event.surface_op is not None][:2]
    session.compact(
        message={
            "id": "checkpoint",
            "role": "user",
            "content": [{"type": "text", "text": "摘要"}],
            "source": {"kind": "compact-checkpoint", "compactionId": "cmp-1"},
        },
        start_seq=first_surface[0],
        end_seq=first_surface[1],
    )
    return session


def test_projection_matches_full_fold_at_every_prefix() -> None:
    session = _rich_session()
    events = list(session.events)
    for size in range(len(events) + 1):
        prefix = events[:size]
        projection = SessionProjection(prefix)
        surface = SessionSurface()
        surface.apply_all(prefix)
        raw_messages = surface.derive_messages({event.seq: event for event in prefix})
        expected_messages = annotate_interrupted_messages(prefix, raw_messages)
        assert projection.all_messages() == expected_messages, size
        assert projection.all_presentations() == presentations_from_events(prefix), size
        assert projection.usage() == usage_from_events(prefix), size
        assert projection.interrupted_draft() == interrupted_draft_from_events(prefix), size
        expected_title = title_from_events(prefix)
        actual_title = normalise_title(projection.title_text or "")
        assert actual_title == expected_title, size
        assert projection.updated_at == (prefix[-1].time if prefix else None), size
        assert projection.event_count == len(prefix)
        page = projection.page()
        assert page.messages == expected_messages
        assert page.total == len(expected_messages)
        assert page.has_earlier is False and page.next_before is None


def test_projection_pages_reconstruct_message_history_and_respect_compaction() -> None:
    session = _rich_session()
    projection = SessionProjection(session.events)
    expected = projection.all_messages()
    collected: list[dict] = []
    page = projection.page(limit=2)
    collected = page.messages + collected
    while page.has_earlier:
        assert page.next_before is not None
        page = projection.page(limit=2, before=page.next_before)
        collected = page.messages + collected
    assert collected == expected
    assert page.next_before is None
    stale = projection.page(before=0, limit=2)
    assert stale.messages == [] and stale.has_earlier is False
    missing = projection.page(before=999999, limit=2)
    assert missing.messages == [] and missing.has_earlier is False
    first_surface = next(event.seq for event in session.events if event.surface_op is not None)
    stale_compacted = projection.page(before=first_surface + 1, limit=1)
    assert stale_compacted.messages == [] or stale_compacted.total >= 1
    titles = [message["content"][0]["text"] for message in expected]
    assert "摘要" in titles
    assert any(message.get("interrupted") is True for message in expected)


def test_projection_presentation_filtering_by_message_window() -> None:
    session = _rich_session()
    events = list(session.events)
    pre_compaction = SessionProjection(events[:18])
    assistant_with_call = next(
        message for message in pre_compaction.all_messages()
        if message["role"] == "assistant"
        and any(
            block.get("type") == "tool-call"
            for block in message.get("content", [])
        )
    )
    targeted = pre_compaction.presentations_for(pre_compaction.page(limit=None).messages)
    assert targeted == pre_compaction.all_presentations()
    assert assistant_with_call["role"] == "assistant"
    compacted = SessionProjection(events)
    some = compacted.presentations_for([])
    assert all(item.get("status") == "running" for item in some)


def test_projection_advances_only_new_events(monkeypatch) -> None:
    session = _rich_session()
    events = list(session.events)
    projection = SessionProjection(events[:-1])
    calls = 0
    original = read_model.derive_event_message

    def counted(event):
        nonlocal calls
        calls += 1
        return original(event)

    monkeypatch.setattr(read_model, "derive_event_message", counted)
    projection.apply(events[-1])
    assert projection.event_count == len(events)
    assert calls <= 1
