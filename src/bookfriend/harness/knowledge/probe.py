
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Protocol

from bookfriend.harness.session.events import message_text


@dataclass
class ProbeAnswer:

    answer: str = ""
    status: str = "failed"
    question: str = ""
    elapsed_ms: int = 0
    usage: dict[str, int] = field(default_factory=dict)
    tool_trace: list[dict[str, Any]] = field(default_factory=list)
    history: list[Any] = field(default_factory=list)
    trace: list[Any] = field(default_factory=list)


class ProbeAgent(Protocol):

    def run_question(self, question: str) -> ProbeAnswer: ...


_STATUS_BY_KIND = {
    "completed": "ok",
    "max-tokens": "ok",
    "aborted": "cancelled",
    "cancelled": "cancelled",
}


def fold_events(
    events: Iterable[Any],
) -> tuple[str, str, list[dict[str, Any]], dict[str, int]]:

    answer = ""
    status = "failed"
    calls: dict[int, dict[str, Any]] = {}
    trace: list[dict[str, Any]] = []
    order: list[dict[str, Any]] = []
    totals = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "cached_tokens": 0,
        "reasoning_tokens": 0,
        "cache_miss_tokens": 0,
        "llm_calls": 0,
    }
    tool_calls = 0
    for event in events:
        if event.type == "turn/end":
            reason = event.data.get("reason") or {}
            kind = str(reason.get("kind") or "completed")
            status = _STATUS_BY_KIND.get(kind, "failed")
            continue
        if event.type == "assistant/message":
            text = message_text(event.data.get("message") or {})
            if text:
                answer = text
            totals["llm_calls"] += 1
            record = event.data.get("usage")
            if isinstance(record, dict):
                totals["prompt_tokens"] += int(record.get("inputTokens", 0) or 0)
                totals["completion_tokens"] += int(
                    record.get("outputTokens", 0) or 0
                )
                totals["cached_tokens"] += int(
                    record.get("cacheReadTokens", 0) or 0
                )
                totals["reasoning_tokens"] += int(
                    record.get("reasoningTokens", 0) or 0
                )
            continue
        if event.type == "tool/call":
            tool_calls += 1
            raw_args = event.data.get("arguments")
            args: Any = raw_args
            if isinstance(raw_args, str):
                try:
                    args = json.loads(raw_args)
                except ValueError:
                    args = raw_args
            entry = {
                "tool": str(event.data.get("name") or ""),
                "args": args,
                "observation": None,
            }
            calls[event.seq] = entry
            order.append(entry)
            continue
        if event.type == "tool/result":
            observation = _block_text(event.data.get("message") or {})
            sources = event.source_event_seqs
            entry = calls.get(sources[0]) if sources else None
            if entry is not None:
                entry["observation"] = observation
            continue
    trace.extend(order)
    totals["cache_miss_tokens"] = max(
        0, totals["prompt_tokens"] - totals["cached_tokens"]
    )
    totals["tool_calls"] = tool_calls
    return answer, status, trace, totals


_block_text = message_text

__all__ = [
    "ProbeAgent",
    "ProbeAnswer",
    "fold_events",
    "message_text",
]
