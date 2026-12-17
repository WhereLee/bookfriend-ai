from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
from quota_helpers import FakeQuotaClient, make_runtime
from v1_04_helpers import (
    ScriptedAdapter,
    make_loop,
    make_session,
    text_script,
    user_text,
)

from bookfriend.app.runtime import SessionBusy
from bookfriend.harness.agent import (
    AgentCancelCause,
    AgentInbox,
    AgentOptions,
    new_user_message,
)
from bookfriend.harness.agent.types import PreStepDecision
from bookfriend.harness.session import Session, SessionHeader
from bookfriend.harness.session.jsonl import JsonlSessionPersistence


def _blocking_compaction(runtime: Any, entered: threading.Event, release: threading.Event):
    engine = runtime._loop.compaction

    def compact_if_needed(*_args: Any, **_kwargs: Any) -> None:
        entered.set()
        assert release.wait(5.0)
        return None

    engine.compact_if_needed = compact_if_needed


def _blocking_pre_step(runtime: Any, entered: threading.Event, release: threading.Event):
    def hook(_claimed: Any, _turn: int, _step: int, _session: Any) -> PreStepDecision:
        entered.set()
        assert release.wait(5.0)
        return PreStepDecision("enter")

    runtime._loop.pre_step_hook = hook


def _conversation_messages(events: list[Any]) -> list[Any]:
    return [
        event
        for event in events
        if event.type == "user/message"
        and not (
            isinstance(event.data.get("source"), dict)
            and event.data["source"].get("kind") == "runtime-context"
        )
    ]


def test_cancel_before_first_claim_keeps_message_and_ends_aborted(
    tmp_path: Path,
) -> None:
    quota = FakeQuotaClient()
    harness, _record, adapter = make_runtime(
        tmp_path, [text_script("should not run")], quota
    )
    entered = threading.Event()
    release = threading.Event()
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        _blocking_compaction(runtime, entered, release)
        harness.submit(
            session_id, "请回答", client_message_id="msg-cancel-first", user_id=7
        )
        assert entered.wait(3.0)
        assert harness.cancel(session_id) is True
        release.set()
        runtime._agent.when_idle()

        events = list(runtime.session.events)
        user_messages = _conversation_messages(events)
        assert [
            event.data.get("id") for event in user_messages
        ] == ["msg-cancel-first"]
        ends = [event for event in events if event.type == "turn/end"]
        assert len(ends) == 1
        assert ends[0].data["reason"]["kind"] == "aborted"
        assert adapter.calls == []
        assert quota.named("usage") == []
        assert [call["reason"] for call in quota.named("finalize")] == [
            "cancelled_without_usage"
        ]
    finally:
        release.set()
        harness.close()


def test_cancel_during_compaction_does_not_report_completed() -> None:
    entered = threading.Event()
    release = threading.Event()

    class _Compaction:
        spec = None

        def compact_if_needed(self, *_args: Any, **_kwargs: Any) -> None:
            entered.set()
            assert release.wait(5.0)
            return None

    agent = make_loop(
        ScriptedAdapter([text_script("should not run")])
    ).create(make_session("direct-cancel"), AgentOptions("p", "m")).agent
    agent.loop.compaction = _Compaction()
    agent.followup(user_text("hi"))
    assert entered.wait(3.0)
    agent.cancel(AgentCancelCause("user"))
    release.set()
    agent.when_idle()

    ends = [event for event in agent.session.events if event.type == "turn/end"]
    assert len(ends) == 1
    assert ends[0].data["reason"]["kind"] == "aborted"
    assert not [
        event for event in agent.session.events if event.type == "assistant/message"
    ]


def test_cancel_after_claim_keeps_message_and_ends_aborted(
    tmp_path: Path,
) -> None:
    quota = FakeQuotaClient()
    harness, _record, adapter = make_runtime(
        tmp_path, [text_script("should not run")], quota
    )
    entered = threading.Event()
    release = threading.Event()
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        _blocking_pre_step(runtime, entered, release)
        harness.submit(
            session_id, "请回答", client_message_id="msg-cancel-claim", user_id=7
        )
        assert entered.wait(3.0)
        assert harness.cancel(session_id) is True
        release.set()
        runtime._agent.when_idle()

        events = list(runtime.session.events)
        assert [
            event.data.get("id")
            for event in _conversation_messages(events)
        ] == ["msg-cancel-claim"]
        ends = [event for event in events if event.type == "turn/end"]
        assert len(ends) == 1
        assert ends[0].data["reason"]["kind"] == "aborted"
        assert adapter.calls == []
        assert quota.named("usage") == []
        assert [call["reason"] for call in quota.named("finalize")] == [
            "cancelled_without_usage"
        ]
    finally:
        release.set()
        harness.close()


class _BlockingReserveQuota(FakeQuotaClient):
    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()
        self.block = True

    def reserve(self, **kwargs: Any):
        if self.block:
            self.block = False
            self.entered.set()
            assert self.release.wait(5.0)
        return super().reserve(**kwargs)


def _wait_for_cancel(options: Any) -> None:
    options.cancel.wait(5.0)


def test_cancel_during_quota_reserve_is_retryable_with_same_id(
    tmp_path: Path,
) -> None:
    quota = _BlockingReserveQuota()
    harness, _record, adapter = make_runtime(
        tmp_path, [text_script("retry answer")], quota
    )
    errors: list[BaseException] = []
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)

        def submit() -> None:
            try:
                harness.submit(
                    session_id,
                    "第一次",
                    client_message_id="msg-reserve-cancel",
                    user_id=7,
                )
            except BaseException as error:
                errors.append(error)

        worker = threading.Thread(target=submit)
        worker.start()
        assert quota.entered.wait(3.0)
        assert harness.cancel(session_id) is True
        quota.release.set()
        worker.join(5.0)
        assert not worker.is_alive()
        assert len(errors) == 1
        assert isinstance(errors[0], SessionBusy)
        assert adapter.calls == []
        assert not [
            event for event in runtime.session.events if event.type == "user/message"
        ]
        assert not [
            event for event in runtime.session.events if event.type == "turn/start"
        ]
        assert [call["reason"] for call in quota.named("finalize")] == [
            "cancelled_before_turn_started"
        ]

        harness.submit(
            session_id,
            "重试",
            client_message_id="msg-reserve-cancel",
            user_id=7,
        )
        runtime._agent.when_idle()
        assert [call["reason"] for call in quota.named("finalize")] == [
            "cancelled_before_turn_started"
        ]
        assert len(quota.named("reserve")) == 2
        assert len(quota.named("usage")) == 1
        assert [
            event.data.get("id")
            for event in _conversation_messages(list(runtime.session.events))
        ] == ["msg-reserve-cancel"]
    finally:
        quota.release.set()
        harness.close()


def test_concurrent_duplicate_submit_only_reserves_once(tmp_path: Path) -> None:
    quota = _BlockingReserveQuota()
    harness, _record, _adapter = make_runtime(
        tmp_path, [text_script("answer")], quota
    )
    errors: list[BaseException] = []
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)

        def submit() -> None:
            try:
                harness.submit(
                    session_id,
                    "同一条",
                    client_message_id="msg-duplicate",
                    user_id=7,
                )
            except BaseException as error:
                errors.append(error)

        first = threading.Thread(target=submit)
        first.start()
        assert quota.entered.wait(3.0)
        second = threading.Thread(target=submit)
        second.start()
        second.join(3.0)
        assert not second.is_alive()
        assert len(errors) == 1
        assert isinstance(errors[0], SessionBusy)
        quota.release.set()
        first.join(5.0)
        assert not first.is_alive()
        runtime._agent.when_idle()
        assert len(quota.named("reserve")) == 1
        assert [
            event.data.get("id")
            for event in _conversation_messages(list(runtime.session.events))
        ] == ["msg-duplicate"]
    finally:
        quota.release.set()
        harness.close()


def test_cancel_then_new_message_id_retries(tmp_path: Path) -> None:
    started = threading.Event()
    quota = FakeQuotaClient()

    def blocking(options: Any) -> Any:
        started.set()
        _wait_for_cancel(options)
        return
        yield

    harness, _record, _adapter = make_runtime(
        tmp_path, [blocking, text_script("重试成功")], quota
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(
            session_id, "第一次", client_message_id="msg-cancel-retry", user_id=7
        )
        assert started.wait(3.0)
        assert harness.cancel(session_id) is True
        runtime._agent.when_idle()
        assert [call["reason"] for call in quota.named("finalize")] == [
            "cancelled_without_usage"
        ]
        with pytest.raises(SessionBusy):
            harness.submit(
                session_id,
                "重复第一次",
                client_message_id="msg-cancel-retry",
                user_id=7,
            )
        assert len(quota.named("reserve")) == 1

        harness.submit(
            session_id, "第二次", client_message_id="msg-cancel-retry-2", user_id=7
        )
        runtime._agent.when_idle()
        assert len(quota.named("usage")) == 1
        assert [
            event.data.get("id")
            for event in _conversation_messages(list(runtime.session.events))
        ] == ["msg-cancel-retry", "msg-cancel-retry-2"]
    finally:
        harness.close()


def test_close_cancels_active_turn_and_settles_once(tmp_path: Path) -> None:
    started = threading.Event()
    quota = FakeQuotaClient()

    def blocking(options: Any) -> Any:
        started.set()
        _wait_for_cancel(options)
        return
        yield

    harness, _record, _adapter = make_runtime(tmp_path, [blocking], quota)
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(
            session_id, "关会话", client_message_id="msg-close", user_id=7
        )
        assert started.wait(3.0)
        runtime.close()
        assert [
            event.data.get("id")
            for event in _conversation_messages(list(runtime.session.events))
        ] == ["msg-close"]
        ends = [event for event in runtime.session.events if event.type == "turn/end"]
        assert len(ends) == 1
        assert ends[0].data["reason"]["kind"] == "aborted"
        assert [call["reason"] for call in quota.named("finalize")] == [
            "cancelled_without_usage"
        ]
        assert quota.named("usage") == []
    finally:
        harness.close()


def test_inbox_projection_consumes_claimed_message_when_persisted() -> None:
    session = make_session("inbox-consume")
    inbox = AgentInbox(session)
    message = new_user_message("hi", message_id="msg-inbox")
    inbox.append("next-turn", message)
    inbox.claim("next-turn", 1)
    session.append("user/message", message)
    session.append("turn/end", {"turn": 1, "reason": {"kind": "interrupted"}})

    reopened = AgentInbox(session)
    reopened.restore_interrupted()
    assert reopened.next_turn == ()
    assert not reopened.has_pending


def test_claimed_message_survives_persistence_failure() -> None:
    class _EventFailingSink:
        def __init__(self) -> None:
            self.failed = False
            self.events: list[Any] = []

        def append(self, events: Any) -> None:
            if not self.failed and any(
                event.type == "user/message" for event in events
            ):
                self.failed = True
                raise RuntimeError("disk full")
            self.events.extend(events)

        def flush(self) -> None:
            return None

        def close(self) -> None:
            return None

    sink = _EventFailingSink()
    session = Session(
        SessionHeader(id="persist-fail", created_at=0), sink=sink
    )
    adapter = ScriptedAdapter(
        [text_script("first answer"), text_script("second answer")]
    )
    agent = make_loop(adapter).create(
        session, AgentOptions("p", "m")
    ).agent
    agent.followup(new_user_message("first", message_id="m1"))
    agent.when_idle()
    assert session.events[-1].data["reason"]["kind"] == "error"
    assert [message["id"] for message in agent.inbox.next_turn] == ["m1"]

    agent.followup(new_user_message("next", message_id="m2"))
    agent.when_idle()
    assert [
        event.data.get("id")
        for event in session.events
        if event.type == "user/message"
    ] == ["m1", "m2"]
    assert session.events[-1].data["reason"]["kind"] == "completed"
    assert len(adapter.calls) == 2


def test_reopen_restores_claimed_message_after_crash_before_user_message(
    tmp_path: Path,
) -> None:
    first, record, _adapter = make_runtime(
        tmp_path, [text_script("first")], FakeQuotaClient()
    )
    session_id = first.create_session("book-1")["id"]
    first.close()
    persistence = JsonlSessionPersistence(
        tmp_path / "data" / "harness" / "sessions"
    )
    handle = persistence.open(session_id, access="write")
    try:
        crashed = new_user_message("崩溃前已领取", message_id="msg-crash")
        handle.session.append(
            "agent/inbox/spliced",
            {"target": "next-turn", "start": 0, "inserted": [crashed]},
        )
        handle.session.append("turn/start", {"turn": 1})
        handle.session.append(
            "agent/inbox/spliced",
            {"target": "next-turn", "start": 0, "removedCount": 1, "inserted": []},
        )
        handle.session.flush()
    finally:
        handle.close()

    recovered, _record, adapter = make_runtime(
        tmp_path, [text_script("恢复"), text_script("后续")], FakeQuotaClient()
    )
    try:
        runtime = recovered.open_runtime(session_id)
        assert [
            message["id"] for message in runtime._agent.inbox.next_turn
        ] == ["msg-crash"]
        recovered.submit(
            session_id,
            "下一条",
            client_message_id="msg-next",
            user_id=7,
        )
        runtime._agent.when_idle()
        user_ids = [
            event.data.get("id")
            for event in _conversation_messages(list(runtime.session.events))
        ]
        assert user_ids == ["msg-crash", "msg-next"]
        assert len(adapter.calls) == 2
    finally:
        recovered.close()


def test_duplicate_id_is_rejected_after_crash_before_user_message(
    tmp_path: Path,
) -> None:
    first, _record, _adapter = make_runtime(
        tmp_path, [text_script("first")], FakeQuotaClient()
    )
    session_id = first.create_session("book-1")["id"]
    first.close()
    persistence = JsonlSessionPersistence(
        tmp_path / "data" / "harness" / "sessions"
    )
    handle = persistence.open(session_id, access="write")
    try:
        crashed = new_user_message("崩溃前已领取", message_id="msg-crash")
        handle.session.append(
            "agent/inbox/spliced",
            {"target": "next-turn", "start": 0, "inserted": [crashed]},
        )
        handle.session.append("turn/start", {"turn": 1})
        handle.session.append(
            "agent/inbox/spliced",
            {"target": "next-turn", "start": 0, "removedCount": 1, "inserted": []},
        )
        handle.session.flush()
    finally:
        handle.close()

    quota = FakeQuotaClient()
    recovered, _record, adapter = make_runtime(
        tmp_path, [text_script("恢复"), text_script("重复")], quota
    )
    try:
        recovered.open_runtime(session_id)
        with pytest.raises(SessionBusy) as info:
            recovered.submit(
                session_id,
                "重复提交",
                client_message_id="msg-crash",
                user_id=7,
            )
        assert "已经提交" in str(info.value)
        assert quota.named("reserve") == []
        assert adapter.calls == []
    finally:
        recovered.close()


def test_duplicate_id_is_rejected_after_restart(tmp_path: Path) -> None:
    quota = FakeQuotaClient()
    harness, _record, _adapter = make_runtime(
        tmp_path, [text_script("答")], quota
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(
            session_id, "第一次", client_message_id="msg-restart", user_id=7
        )
        runtime._agent.when_idle()
        harness.close()

        second_quota = FakeQuotaClient()
        second, _record, second_adapter = make_runtime(
            tmp_path, [text_script("不应执行")], second_quota
        )
        try:
            second.open_runtime(session_id)
            with pytest.raises(SessionBusy) as info:
                second.submit(
                    session_id,
                    "重复",
                    client_message_id="msg-restart",
                    user_id=7,
                )
            assert "已经提交" in str(info.value)
            assert second_quota.named("reserve") == []
            assert second_adapter.calls == []
        finally:
            second.close()
    finally:
        harness.close()
