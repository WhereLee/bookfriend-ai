from __future__ import annotations

from typing import Any

from bookfriend.harness import (
    Session,
    SessionHeader,
    SurfaceOp,
    default_registry,
    text_message,
)
from bookfriend.harness.projection import (
    SessionListProjection,
    TranscriptProjection,
)


def make_session(session_id: str = "proj", *, title: str = "测试书") -> Session:
    return Session(
        SessionHeader(
            id=session_id,
            created_at=1_700_000_000_000,
            metadata={"title": title} if title else {},
        )
    )


def tool_message(call_id: str, text: str) -> dict[str, Any]:
    return {
        "role": "tool",
        "toolCallId": call_id,
        "content": [{"type": "text", "text": text}],
    }


def assistant_message(text: str, turn: int = 0, step: int = 1) -> dict[str, Any]:
    return {
        "turn": turn,
        "step": step,
        "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": text}],
        },
        "stream": [{"kind": "text", "text": text, "time": 1}],
    }


def runtime_context_message(message_id: str = "ctx-1") -> dict[str, Any]:
    return {
        "id": message_id,
        "role": "user",
        "content": [{"type": "text", "text": "运行时上下文不应计入"}],
        "source": {
            "kind": "runtime-context",
            "form": "snapshot",
            "sections": [{"name": "context", "text": "上下文"}],
        },
    }


def checkpoint_message(compaction_id: str = "cmp-1") -> dict[str, Any]:
    return {
        "role": "user",
        "content": [{"type": "text", "text": "压缩检查点"}],
        "source": {"kind": "compact-checkpoint", "compactionId": compaction_id},
    }


def build_mixed_session() -> Session:
    session = make_session()
    session.append("turn/start", {"turn": 0, "turn_id": "t1"})
    user = session.append(
        "user/message", text_message("user", "真实问题"), time=1
    )
    ctx = session.append(
        "user/message", runtime_context_message(), time=2
    )
    tool = session.append(
        "tool/result",
        {
            "turn": 0,
            "step": 1,
            "message": tool_message("call-1", "原始工具结果"),
        },
        time=3,
    )
    session.append(
        "compaction/prune",
        {
            "shadowedRange": {"start": tool.seq, "end": tool.seq},
            "shadowedSeqs": [tool.seq],
            "shadowedTokenCount": 10,
        },
        time=4,
    )
    pruned = dict(tool_message("call-1", "截断后的工具结果"))
    session.append(
        "tool/result",
        {
            "turn": 0,
            "step": 1,
            "message": pruned,
        },
        surface_op=SurfaceOp("replace", tool.seq, tool.seq),
        source_event_seqs=(tool.seq,),
        time=5,
    )
    assistant = session.append(
        "assistant/message", assistant_message("真实回答", 0, 1), time=6
    )
    checkpoint = session.append(
        "user/message",
        checkpoint_message(),
        surface_op=SurfaceOp("replace", user.seq, user.seq),
        source_event_seqs=(user.seq,),
        time=7,
    )
    session.append("turn/end", {"turn": 0, "reason": {"kind": "completed"}}, time=8)
    assert ctx.surface_op is not None and ctx.surface_op.op == "append"
    assert assistant.seq > tool.seq
    assert checkpoint.seq > assistant.seq
    return session


def fold(projection: Any, session: Session) -> Any:
    state = projection.init(session.header, session.inherited_event_count)
    for event in session.events:
        state = projection.apply(state, event)
    return projection.view(state)


def test_session_list_counts_only_visible_append_surface_events() -> None:
    session = build_mixed_session()
    list_view = fold(SessionListProjection(), session)
    transcript = fold(TranscriptProjection(), session)["messages"]

    assert [item["type"] for item in transcript] == [
        "user/message",
        "tool/result",
        "assistant/message",
    ]
    assert [item["message"]["content"][0]["text"] for item in transcript] == [
        "真实问题",
        "原始工具结果",
        "真实回答",
    ]

    assert list_view["user_message_count"] == 1
    assert list_view["assistant_message_count"] == 1
    assert list_view["tool_result_count"] == 1
    assert list_view["message_count"] == 3
    assert list_view["message_count"] == len(transcript)
    assert list_view["title"] == "测试书"
    assert list_view["status"] == "completed"
    assert list_view["active_turn"] == 0

    registry_view = default_registry().snapshot(session)
    assert registry_view["sessionList"] == list_view
    assert registry_view["transcript"]["messages"] == transcript


def test_session_list_title_ignores_leading_context_message() -> None:
    session = make_session(title="")
    session.append("turn/start", {"turn": 0, "turn_id": "t1"})
    session.append("user/message", runtime_context_message("ctx-first"), time=1)
    session.append(
        "user/message", text_message("user", "  真正的问题  "), time=2
    )
    session.append(
        "assistant/message", assistant_message("回答", 0, 1), time=3
    )
    session.append("turn/end", {"turn": 0, "reason": {"kind": "completed"}}, time=4)

    list_view = fold(SessionListProjection(), session)
    assert list_view["user_message_count"] == 1
    assert list_view["assistant_message_count"] == 1
    assert list_view["message_count"] == 2
    assert list_view["title"] == "真正的问题"


def test_session_list_ignores_system_developer_and_empty_append_messages() -> None:
    session = make_session(title="")
    session.append("turn/start", {"turn": 0, "turn_id": "t1"})
    session.append(
        "developer/message",
        {
            "role": "developer",
            "content": [{"type": "text", "text": "内部开发者提示"}],
        },
        time=1,
    )
    session.append(
        "system/message",
        {
            "turn": 0,
            "step": 1,
            "message": {
                "role": "system",
                "content": [{"type": "text", "text": "系统提示"}],
                "source": {
                    "kind": "system-prompt",
                    "sections": [
                        {
                            "name": "novel-system",
                            "contentIndex": "0",
                            "state": "active",
                        }
                    ],
                },
            },
        },
        time=2,
    )
    session.append(
        "assistant/message",
        {
            "turn": 0,
            "step": 1,
            "message": {"role": "assistant", "content": []},
            "stream": [],
        },
        time=3,
    )
    session.append("turn/end", {"turn": 0, "reason": {"kind": "completed"}}, time=4)

    list_view = fold(SessionListProjection(), session)
    transcript = fold(TranscriptProjection(), session)["messages"]
    assert transcript == []
    assert list_view["user_message_count"] == 0
    assert list_view["assistant_message_count"] == 0
    assert list_view["tool_result_count"] == 0
    assert list_view["message_count"] == 0
    assert list_view["title"] == ""


def test_session_list_ignores_all_context_source_kinds_and_replace_ops() -> None:
    session = make_session(title="")
    session.append("turn/start", {"turn": 0, "turn_id": "t1"})
    sources = [
        ("runtime-context", {"form": "snapshot", "sections": []}),
        ("compact-checkpoint", {"compactionId": "c1"}),
        ("system-prompt", {}),
        ("agent-instructions", {}),
        ("time-context", {}),
        ("session-reference", {}),
    ]
    for index, (kind, extra) in enumerate(sources):
        source = {"kind": kind, **extra}
        session.append(
            "user/message",
            {
                "id": f"ctx-{index}",
                "role": "user",
                "content": [{"type": "text", "text": f"context {kind}"}],
                "source": source,
            },
            time=index + 1,
        )
    session.append(
        "user/message", text_message("user", "唯一真实问题"), time=10
    )
    session.append(
        "assistant/message", assistant_message("唯一真实回答", 0, 1), time=11
    )
    session.append("turn/end", {"turn": 0, "reason": {"kind": "completed"}}, time=12)

    list_view = fold(SessionListProjection(), session)
    transcript = fold(TranscriptProjection(), session)["messages"]
    assert [item["type"] for item in transcript] == [
        "user/message",
        "assistant/message",
    ]
    assert list_view["user_message_count"] == 1
    assert list_view["assistant_message_count"] == 1
    assert list_view["message_count"] == 2
    assert list_view["title"] == "唯一真实问题"
