from __future__ import annotations

from bookfriend.metrics import MetricsStore, TurnMetrics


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
