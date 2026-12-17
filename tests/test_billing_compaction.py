from __future__ import annotations

from quota_helpers import FakeQuotaClient, make_runtime
from v1_04_helpers import text_script

from bookfriend.harness.compaction import CompactSpec
from bookfriend.harness.llm import (
    BlockStart,
    FinishChunk,
    Stop,
    TextDelta,
    TokenUsage,
    UsageChunk,
)


def test_compaction_usage_is_billed_and_counted_in_metrics(tmp_path) -> None:
    quota = FakeQuotaClient()
    summary_script = [
        BlockStart(index=0, block_type="text"),
        TextDelta(index=0, text="压缩摘要"),
        UsageChunk(
            TokenUsage(
                input_tokens=70,
                output_tokens=9,
                reasoning_tokens=2,
                cache_read_tokens=20,
            )
        ),
        FinishChunk(Stop()),
    ]
    harness, _record, adapter = make_runtime(tmp_path, [], quota)
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        runtime._loop.compaction.spec = CompactSpec(
            context_window=200,
            threshold_ratio=0.5,
            retain_tokens=0,
            summary_max_tokens=64,
        )
        adapter.scripts.extend(
            [
                text_script(
                    "第一轮答",
                    usage=TokenUsage(input_tokens=1, output_tokens=1),
                ),
                summary_script,
                text_script(
                    "第二轮答",
                    usage=TokenUsage(input_tokens=3, output_tokens=2),
                ),
            ]
        )
        harness.submit(
            session_id,
            "材料" * 500,
            client_message_id="msg-compact-1",
            user_id=7,
        )
        runtime._agent.when_idle()
        assert not any(
            event.type == "compaction/summary"
            for event in runtime.session.events
        )

        harness.submit(
            session_id,
            "第二轮问题",
            client_message_id="msg-compact-2",
            user_id=7,
        )
        runtime._agent.when_idle()

        events = list(runtime.session.events)
        starts = [event for event in events if event.type == "compaction/start"]
        summaries = [
            event for event in events if event.type == "compaction/summary"
        ]
        assert len(starts) == 1
        assert starts[0].data["turn"] == 2
        assert len(summaries) == 1
        assert summaries[0].data["usage"]["inputTokens"] == 70
        assert not any(
            event.type == "tool/result" for event in events
        )

        usage = quota.named("usage")
        assert len(usage) == 2
        payload = usage[-1]
        assert payload["outcome"] == "SUCCESS"
        assert payload["usage"]["prompt_tokens"] == 73
        assert payload["usage"]["completion_tokens"] == 11
        assert payload["usage"]["reasoning_tokens"] == 2
        assert payload["usage"]["cached_tokens"] == 20
        assert payload["usage"]["cache_miss_tokens"] == 73
        assert payload["usage"]["llm_calls"] == 2

        recent = harness.metrics.snapshot()["recent"][-1]
        assert recent["prompt_tokens"] == 73
        assert recent["completion_tokens"] == 11
        assert recent["llm_calls"] == 2
        assert recent["status"] == "completed"
    finally:
        harness.close()
