from __future__ import annotations

import pytest

from bookfriend.harness.session import Session, SessionHeader
from bookfriend.harness.session.types import SessionValidationError


def _session() -> Session:
    return Session(SessionHeader(id="billing-events", created_at=0))


def _attempt_data(**extra):
    return {"turn": 1, "step": 1, "stream": [], **extra}


def test_assistant_attempt_accepts_optional_billing_fields() -> None:
    session = _session()
    event = session.append(
        "assistant/attempt",
        _attempt_data(
            attemptId="attempt-1",
            provider="deepseek-chat",
            model="deepseek-flash",
            usage={
                "inputTokens": 30,
                "outputTokens": 2,
                "reasoningTokens": 1,
                "cacheReadTokens": 4,
            },
        ),
    )
    assert event.data["attemptId"] == "attempt-1"
    assert event.data["provider"] == "deepseek-chat"
    assert event.data["model"] == "deepseek-flash"
    assert event.data["usage"]["inputTokens"] == 30


def test_assistant_attempt_old_shape_remains_valid() -> None:
    session = _session()
    event = session.append("assistant/attempt", _attempt_data())
    assert "usage" not in event.data
    assert "attemptId" not in event.data


def test_assistant_attempt_rejects_invalid_optional_fields() -> None:
    session = _session()
    invalid = [
        {"usage": {"inputTokens": -1, "outputTokens": 1}},
        {"usage": {"inputTokens": 1}},
        {"usage": {"inputTokens": 1, "outputTokens": 1, "reasoningTokens": 2}},
        {"attemptId": ""},
        {"attemptId": 5},
        {"provider": ""},
        {"provider": 5},
        {"model": ""},
    ]
    for extra in invalid:
        with pytest.raises(SessionValidationError):
            session.append("assistant/attempt", _attempt_data(**extra))


def test_assistant_message_validates_attempt_id() -> None:
    session = _session()
    data = {
        "turn": 1,
        "step": 1,
        "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": "答"}],
            "source": {"kind": "model", "provider": "p", "model": "m"},
        },
        "stream": [],
        "attemptId": "attempt-1",
    }
    event = session.append("assistant/message", data)
    assert event.data["attemptId"] == "attempt-1"

    with pytest.raises(SessionValidationError):
        session.append("assistant/message", {**data, "attemptId": ""})
    with pytest.raises(SessionValidationError):
        session.append("assistant/message", {**data, "attemptId": 7})
