from __future__ import annotations

from bookfriend.metrics import MetricsStore, TurnMetrics, cache_hit_ratio


def item(**overrides: object) -> TurnMetrics:
    values = {
        "ts": "2026-12-10T00:00:00+00:00",
        "session_id": "s",
        "turn_id": "t",
        "status": "ok",
        "elapsed_ms": 1000,
        "ttft_ms": 500,
        "llm_calls": 2,
        "tool_calls": 1,
        "quoted": 1,
        "chars": 100,
        "prompt_tokens": 1000,
        "completion_tokens": 100,
        "retries": 0,
        "fallback_reason": "",
        "error_kind": "",
        "cached_tokens": 0,
        "cache_miss_tokens": 0,
        "cache_hit_ratio": 0.0,
    }
    values.update(overrides)
    return TurnMetrics(**values)


def test_metrics_snapshot_aggregates_and_percentiles() -> None:
    store = MetricsStore()
    store.record(item(elapsed_ms=1000, ttft_ms=500, quoted=1))
    store.record(
        item(
            turn_id="t2",
            status="error",
            elapsed_ms=3000,
            ttft_ms=1500,
            quoted=0,
            fallback_reason="timeout",
            error_kind="timeout",
        )
    )

    snapshot = store.snapshot()
    totals = snapshot["totals"]
    assert totals["turns"] == 2
    assert totals["status:ok"] == 1
    assert totals["status:error"] == 1
    assert totals["fallback_turns"] == 1
    assert totals["error:timeout"] == 1
    assert snapshot["latency"]["p50_elapsed_ms"] == 1000
    assert snapshot["latency"]["p95_elapsed_ms"] == 3000
    assert snapshot["recent_count"] == 2
    assert len(snapshot["recent"]) == 2


def test_metrics_snapshot_exposes_mux_outbox_counters() -> None:
    from bookfriend.harness.api.outbox import Outbox, outbox_metrics

    before = outbox_metrics()
    outbox = Outbox(max_durable=1, max_live=2)
    live = {
        "type": "live",
        "streamId": "st1",
        "generation": 1,
        "sessionId": "s1",
        "turn": 1,
        "step": 1,
        "kind": "text",
        "delta": "a",
    }
    outbox.enqueue(live)
    outbox.enqueue({**live, "delta": "b"})
    outbox.enqueue(
        {"type": "item", "streamId": "st1", "generation": 1, "seq": 1, "patches": []}
    )
    outbox.enqueue(
        {"type": "item", "streamId": "st1", "generation": 1, "seq": 2, "patches": []}
    )
    outbox.close()
    after = outbox_metrics()
    assert after["active_outboxes"] == before["active_outboxes"]
    assert after["live_coalesced"] == before["live_coalesced"] + 1
    assert after["durable_overflows"] == before["durable_overflows"] + 1
    assert after["durable_dropped"] == before["durable_dropped"] + 2

    snapshot = MetricsStore().snapshot()
    mux = snapshot["mux"]
    assert mux["durable_overflows"] == after["durable_overflows"]
    assert mux["live_coalesced"] == after["live_coalesced"]
    assert mux["active_outboxes"] == after["active_outboxes"]


def test_metrics_expose_cache_hit_ratio_and_totals() -> None:
    store = MetricsStore()
    store.record(
        item(
            cached_tokens=300,
            cache_miss_tokens=700,
            cache_hit_ratio=cache_hit_ratio(300, 700),
        )
    )
    store.record(
        item(
            turn_id="t2",
            cached_tokens=0,
            cache_miss_tokens=0,
            cache_hit_ratio=cache_hit_ratio(0, 0),
        )
    )

    snapshot = store.snapshot()
    recent = snapshot["recent"]
    assert recent[0]["prompt_tokens"] == 1000
    assert recent[0]["cached_tokens"] == 300
    assert recent[0]["cache_miss_tokens"] == 700
    assert recent[0]["cache_hit_ratio"] == 0.3
    assert recent[1]["cache_hit_ratio"] == 0.0
    totals = snapshot["totals"]
    assert totals["cached_tokens"] == 300
    assert totals["cache_miss_tokens"] == 700
    assert totals["cache_hit_ratio"] == 0.3


def test_cache_hit_ratio_is_zero_for_empty_cache_denominator() -> None:
    assert cache_hit_ratio(0, 0) == 0.0
    assert cache_hit_ratio(5, 0) == 1.0
    assert cache_hit_ratio(0, 5) == 0.0


def test_empty_metrics_totals_expose_cache_fields() -> None:
    totals = MetricsStore().snapshot()["totals"]
    assert totals["cached_tokens"] == 0
    assert totals["cache_miss_tokens"] == 0
    assert totals["cache_hit_ratio"] == 0.0
