from __future__ import annotations

import pytest

from bookfriend.harness.session.events import validate_event
from bookfriend.harness.session.types import (
    SessionEvent,
    SessionValidationError,
    SurfaceOp,
)


def assistant_event(
    *,
    content: list[dict] | None = None,
    source: dict | None = None,
    usage: dict | None = None,
) -> SessionEvent:
    data: dict = {
        "turn": 0,
        "step": 0,
        "message": {
            "role": "assistant",
            "content": content
            if content is not None
            else [{"type": "text", "text": "answer"}],
        },
        "stream": [{"kind": "text", "text": "answer", "time": 1}],
    }
    if source is not None:
        data["message"]["source"] = source
    if usage is not None:
        data["usage"] = usage
    return SessionEvent(
        seq=0,
        time=1,
        type="assistant/message",
        data=data,
        surface_op=SurfaceOp("append"),
    )


def test_assistant_reasoning_block_is_accepted() -> None:
    validate_event(
        assistant_event(
            content=[
                {"type": "reasoning", "text": "think"},
                {"type": "text", "text": "answer"},
                {"type": "tool-call", "id": "c1", "name": "search", "arguments": "{}"},
            ]
        )
    )


def test_reasoning_is_rejected_on_user_message() -> None:
    event = SessionEvent(
        seq=0,
        time=1,
        type="user/message",
        data={
            "role": "user",
            "content": [{"type": "reasoning", "text": "no"}],
        },
        surface_op=SurfaceOp("append"),
    )
    with pytest.raises(SessionValidationError):
        validate_event(event)


def test_assistant_source_is_validated() -> None:
    validate_event(
        assistant_event(
            source={
                "kind": "model",
                "provider": "p",
                "model": "m",
                "replayState": {"signature": "x"},
            }
        )
    )
    with pytest.raises(SessionValidationError):
        validate_event(assistant_event(source={"kind": "other", "provider": "p", "model": "m"}))
    with pytest.raises(SessionValidationError):
        validate_event(assistant_event(source={"kind": "model", "provider": "", "model": "m"}))


def test_assistant_usage_is_validated() -> None:
    validate_event(
        assistant_event(
            usage={
                "inputTokens": 1,
                "outputTokens": 2,
                "totalTokens": 3,
                "cacheReadTokens": 0,
            }
        )
    )
    with pytest.raises(SessionValidationError):
        validate_event(assistant_event(usage={"inputTokens": 1}))
    with pytest.raises(SessionValidationError):
        validate_event(
            assistant_event(
                usage={
                    "inputTokens": 1,
                    "outputTokens": 1,
                    "reasoningTokens": 2,
                }
            )
        )
    validate_event(
        assistant_event(
            usage={
                "inputTokens": 1,
                "outputTokens": 1,
                "totalTokens": 1,
            }
        )
    )
