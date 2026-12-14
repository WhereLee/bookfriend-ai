from __future__ import annotations

import time

import pytest

from bookfriend.harness.llm.cancel import CancelReason, CancelToken, IdleWatchdog
from bookfriend.harness.llm.errors import LlmError


def test_cancel_is_idempotent_and_keeps_first_reason() -> None:
    token = CancelToken()
    token.cancel(CancelReason.USER)
    token.cancel(CancelReason.DEADLINE)
    assert token.cancelled
    assert token.reason is CancelReason.USER
    with pytest.raises(LlmError):
        token.raise_if_cancelled()


def test_combine_cancels_when_child_cancels() -> None:
    left = CancelToken()
    right = CancelToken()
    combined = CancelToken.combine(left, right)
    right.cancel(CancelReason.IDLE_TIMEOUT)
    assert combined.cancelled
    assert combined.reason is CancelReason.IDLE_TIMEOUT


def test_combine_already_cancelled_child() -> None:
    child = CancelToken()
    child.cancel(CancelReason.DEADLINE)
    combined = CancelToken.combine(child)
    assert combined.cancelled
    assert combined.reason is CancelReason.DEADLINE


def test_deadline_cancels_after_timeout() -> None:
    token = CancelToken.deadline(0.02)
    assert token.wait(1.0)
    assert token.reason is CancelReason.DEADLINE
    token.dispose()


def test_idle_watchdog_times_out_without_pulse() -> None:
    watchdog = IdleWatchdog(0.02)
    try:
        assert watchdog.token.wait(1.0)
        assert watchdog.timed_out
        assert watchdog.token.reason is CancelReason.IDLE_TIMEOUT
    finally:
        watchdog.close()


def test_idle_watchdog_pulse_keeps_it_alive() -> None:
    watchdog = IdleWatchdog(0.05)
    try:
        for _ in range(4):
            time.sleep(0.01)
            watchdog.pulse()
        assert not watchdog.token.cancelled
    finally:
        watchdog.close()
