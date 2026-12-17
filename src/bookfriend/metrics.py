from __future__ import annotations

import threading
from collections import Counter, deque
from dataclasses import asdict, dataclass

from .harness.api.outbox import outbox_metrics
from .harness.llm.compat import circuit_snapshot, llm_counters


@dataclass(frozen=True)
class TurnMetrics:
    ts: str
    session_id: str
    turn_id: str
    status: str
    elapsed_ms: int
    ttft_ms: int
    llm_calls: int
    tool_calls: int
    quoted: int
    chars: int
    prompt_tokens: int
    completion_tokens: int
    retries: int
    fallback_reason: str = ""
    error_kind: str = ""


def _percentile(values: list[int], pct: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = int(round((pct / 100.0) * (len(ordered) - 1)))
    return ordered[min(max(index, 0), len(ordered) - 1)]


class MetricsStore:

    def __init__(self, max_recent: int = 200):
        self._lock = threading.Lock()
        self._recent: deque[TurnMetrics] = deque(maxlen=max_recent)
        self._totals: Counter[str] = Counter()

    def record(self, item: TurnMetrics) -> None:
        with self._lock:
            self._recent.append(item)
            self._totals["turns"] += 1
            self._totals[f"status:{item.status}"] += 1
            self._totals["chars"] += item.chars
            self._totals["prompt_tokens"] += item.prompt_tokens
            self._totals["completion_tokens"] += item.completion_tokens
            self._totals["retries"] += item.retries
            self._totals["quoted"] += item.quoted
            if item.fallback_reason:
                self._totals["fallback_turns"] += 1
            if item.error_kind:
                self._totals[f"error:{item.error_kind}"] += 1

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            recent = list(self._recent)
            totals = dict(self._totals)
        elapsed = [item.elapsed_ms for item in recent]
        ttft = [item.ttft_ms for item in recent if item.ttft_ms > 0]
        llm_calls = [item.llm_calls for item in recent]
        tool_calls = [item.tool_calls for item in recent]
        return {
            "totals": totals,
            "recent_count": len(recent),
            "latency": {
                "p50_elapsed_ms": _percentile(elapsed, 50),
                "p95_elapsed_ms": _percentile(elapsed, 95),
                "p50_ttft_ms": _percentile(ttft, 50),
                "p95_ttft_ms": _percentile(ttft, 95),
            },
            "usage": {
                "avg_llm_calls": (
                    round(sum(llm_calls) / len(llm_calls), 2)
                    if llm_calls
                    else 0
                ),
                "avg_tool_calls": (
                    round(sum(tool_calls) / len(tool_calls), 2)
                    if tool_calls
                    else 0
                ),
            },
            "llm": llm_counters(),
            "circuits": circuit_snapshot(),
            "mux": outbox_metrics(),
            "recent": [asdict(item) for item in recent[-20:]],
        }
