from __future__ import annotations

import threading

from quota_helpers import FakeQuotaClient, make_runtime
from v1_04_helpers import text_script

from bookfriend.harness.agent import new_user_message
from bookfriend.harness.llm import (
    BlockStart,
    FinishChunk,
    Stop,
    TextDelta,
    TokenUsage,
    UsageChunk,
)
from bookfriend.harness.session.jsonl import JsonlSessionPersistence


def test_sequential_submits_keep_usage_scoped(tmp_path) -> None:
    quota = FakeQuotaClient()
    harness, _record, _adapter = make_runtime(
        tmp_path,
        [
            text_script(
                "第一答",
                usage=TokenUsage(input_tokens=100, output_tokens=10),
            ),
            text_script(
                "第二答",
                usage=TokenUsage(input_tokens=1, output_tokens=1),
            ),
        ],
        quota,
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(
            session_id, "第一问", client_message_id="msg-1", user_id=7
        )
        runtime._agent.when_idle()
        harness.submit(
            session_id, "第二问", client_message_id="msg-2", user_id=7
        )
        runtime._agent.when_idle()

        usage = quota.named("usage")
        assert len(usage) == 2
        assert usage[0]["usage"]["prompt_tokens"] == 100
        assert usage[1]["usage"]["prompt_tokens"] == 1
        assert usage[1]["usage"]["llm_calls"] == 1

        recent = harness.metrics.snapshot()["recent"]
        assert recent[-1]["prompt_tokens"] == 1
        assert recent[-1]["llm_calls"] == 1
    finally:
        harness.close()


def test_recovered_message_and_new_submit_aggregate_both_turns(
    tmp_path,
) -> None:
    quota = FakeQuotaClient()
    first, _record, _adapter = make_runtime(tmp_path, [], quota)
    session_id = first.create_session("book-1")["id"]
    first.close()

    persistence = JsonlSessionPersistence(
        tmp_path / "data" / "harness" / "sessions"
    )
    handle = persistence.open(session_id, access="write")
    try:
        recovered = new_user_message("恢复消息", message_id="msg-recovered")
        handle.session.append(
            "agent/inbox/spliced",
            {"target": "next-turn", "start": 0, "inserted": [recovered]},
        )
        handle.session.append("turn/start", {"turn": 1})
        handle.session.flush()
    finally:
        handle.close()

    recovered_quota = FakeQuotaClient()
    harness, _record, adapter = make_runtime(
        tmp_path,
        [
            text_script(
                "恢复答",
                usage=TokenUsage(
                    input_tokens=10,
                    output_tokens=2,
                    cache_read_tokens=1,
                ),
            ),
            text_script(
                "新答",
                usage=TokenUsage(input_tokens=5, output_tokens=1),
            ),
        ],
        recovered_quota,
    )
    try:
        runtime = harness.open_runtime(session_id)
        harness.submit(
            session_id,
            "新问题",
            client_message_id="msg-new",
            user_id=7,
        )
        runtime._agent.when_idle()

        events = list(runtime.session.events)
        user_ids = [
            event.data.get("id")
            for event in events
            if event.type == "user/message"
            and event.data.get("id")
        ]
        assert user_ids == ["msg-recovered", "msg-new"]
        turns = [
            int(event.data["turn"])
            for event in events
            if event.type == "turn/start"
        ]
        assert turns == [1, 2, 3]
        assert len(adapter.calls) == 2

        usage = recovered_quota.named("usage")
        assert len(usage) == 1
        payload = usage[0]
        assert payload["outcome"] == "SUCCESS"
        assert payload["usage"]["prompt_tokens"] == 15
        assert payload["usage"]["completion_tokens"] == 3
        assert payload["usage"]["cached_tokens"] == 1
        assert payload["usage"]["cache_miss_tokens"] == 15
        assert payload["usage"]["llm_calls"] == 2

        recent = harness.metrics.snapshot()["recent"][-1]
        assert recent["prompt_tokens"] == 15
        assert recent["completion_tokens"] == 3
        assert recent["cached_tokens"] == 1
        assert recent["cache_miss_tokens"] == 15
        assert recent["cache_hit_ratio"] == 1 / 16
        assert recent["llm_calls"] == 2
        assert recent["status"] == "completed"
        totals = harness.metrics.snapshot()["totals"]
        assert totals["cached_tokens"] == 1
        assert totals["cache_miss_tokens"] == 15
        assert totals["cache_hit_ratio"] == 1 / 16
    finally:
        harness.close()


def test_followup_during_turn_adds_second_turn_to_same_submit(
    tmp_path,
) -> None:
    quota = FakeQuotaClient()
    harness, _record, adapter = make_runtime(tmp_path, [], quota)
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)

        def first_script(options):
            runtime._agent.followup(
                new_user_message("通知消息", message_id="msg-notify")
            )
            yield BlockStart(index=0, block_type="text")
            yield TextDelta(index=0, text="第一答")
            yield UsageChunk(
                TokenUsage(
                    input_tokens=10,
                    output_tokens=2,
                    cache_read_tokens=1,
                )
            )
            yield FinishChunk(Stop())

        adapter.scripts.extend(
            [
                first_script,
                text_script(
                    "第二答",
                    usage=TokenUsage(input_tokens=5, output_tokens=1),
                ),
            ]
        )
        harness.submit(
            session_id,
            "用户问题",
            client_message_id="msg-user",
            user_id=7,
        )
        runtime._agent.when_idle()

        events = list(runtime.session.events)
        assert [
            int(event.data["turn"])
            for event in events
            if event.type == "turn/start"
        ] == [1, 2]
        assert [
            event.data.get("id")
            for event in events
            if event.type == "user/message" and event.data.get("id")
        ] == ["msg-user", "msg-notify"]

        payload = quota.named("usage")[0]
        assert payload["outcome"] == "SUCCESS"
        assert payload["usage"]["prompt_tokens"] == 15
        assert payload["usage"]["completion_tokens"] == 3
        assert payload["usage"]["cached_tokens"] == 1
        assert payload["usage"]["llm_calls"] == 2

        recent = harness.metrics.snapshot()["recent"][-1]
        assert recent["prompt_tokens"] == 15
        assert recent["completion_tokens"] == 3
        assert recent["llm_calls"] == 2
        assert recent["chars"] == len("第一答") + len("第二答")
        assert recent["status"] == "completed"
    finally:
        harness.close()


def test_in_flight_notification_turn_is_included_in_submit_scope(
    tmp_path,
) -> None:
    quota = FakeQuotaClient()
    harness, _record, adapter = make_runtime(tmp_path, [], quota)
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        started = threading.Event()
        release = threading.Event()

        def notification_script(options):
            started.set()
            assert release.wait(5.0)
            yield BlockStart(index=0, block_type="text")
            yield TextDelta(index=0, text="通知答")
            yield UsageChunk(
                TokenUsage(
                    input_tokens=10,
                    output_tokens=2,
                    cache_read_tokens=1,
                )
            )
            yield FinishChunk(Stop())

        adapter.scripts.extend(
            [
                notification_script,
                text_script(
                    "用户答",
                    usage=TokenUsage(input_tokens=5, output_tokens=1),
                ),
            ]
        )
        runtime._agent.followup(
            new_user_message("通知消息", message_id="msg-notify")
        )
        assert started.wait(3.0)
        harness.submit(
            session_id,
            "用户问题",
            client_message_id="msg-user",
            user_id=7,
        )
        release.set()
        runtime._agent.when_idle()

        events = list(runtime.session.events)
        assert [
            int(event.data["turn"])
            for event in events
            if event.type == "turn/start"
        ] == [1, 2]
        assert [
            event.data.get("id")
            for event in events
            if event.type == "user/message" and event.data.get("id")
        ] == ["msg-notify", "msg-user"]

        usage = quota.named("usage")
        assert len(usage) == 1
        payload = usage[0]
        assert payload["outcome"] == "SUCCESS"
        assert payload["usage"]["prompt_tokens"] == 15
        assert payload["usage"]["completion_tokens"] == 3
        assert payload["usage"]["cached_tokens"] == 1
        assert payload["usage"]["cache_miss_tokens"] == 15
        assert payload["usage"]["llm_calls"] == 2

        recent = harness.metrics.snapshot()["recent"][-1]
        assert recent["prompt_tokens"] == 15
        assert recent["completion_tokens"] == 3
        assert recent["llm_calls"] == 2
        assert recent["chars"] == len("通知答") + len("用户答")
        assert recent["status"] == "completed"
    finally:
        release.set()
        harness.close()
