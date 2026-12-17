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
    cached_tokens: int = 0
    cache_miss_tokens: int = 0
    cache_hit_ratio: float = 0.0


def cache_hit_ratio(cached_tokens: int, cache_miss_tokens: int) -> float:
    total = max(0, cached_tokens) + max(0, cache_miss_tokens)
    if total <= 0:
        return 0.0
    return max(0, cached_tokens) / total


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
        self._circuit: object | None = None

    def bind_circuit(self, circuit: object | None) -> None:
        self._circuit = circuit

    def record(self, item: TurnMetrics) -> None:
        with self._lock:
            self._recent.append(item)
            self._totals["turns"] += 1
            self._totals[f"status:{item.status}"] += 1
            self._totals["chars"] += item.chars
            self._totals["prompt_tokens"] += item.prompt_tokens
            self._totals["completion_tokens"] += item.completion_tokens
            self._totals["cached_tokens"] += item.cached_tokens
            self._totals["cache_miss_tokens"] += item.cache_miss_tokens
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
        totals.setdefault("cached_tokens", 0)
        totals.setdefault("cache_miss_tokens", 0)
        totals["cache_hit_ratio"] = cache_hit_ratio(
            int(totals.get("cached_tokens", 0)),
            int(totals.get("cache_miss_tokens", 0)),
        )
        elapsed = [item.elapsed_ms for item in recent]
        ttft = [item.ttft_ms for item in recent if item.ttft_ms > 0]
        llm_calls = [item.llm_calls for item in recent]
        tool_calls = [item.tool_calls for item in recent]
        llm = llm_counters()
        circuits = circuit_snapshot()
        circuit = self._circuit
        if circuit is not None:
            try:
                llm.update(circuit.counters())
                circuits = circuit.snapshot()
            except Exception:
                pass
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
            "llm": llm,
            "circuits": circuits,
            "mux": outbox_metrics(),
            "recent": [asdict(item) for item in recent[-20:]],
        }
