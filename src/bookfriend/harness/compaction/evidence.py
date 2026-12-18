from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from ..session.events import message_text
from ..standards import (
    DEFAULT_TOKEN_POLICY,
    EVIDENCE_ARGUMENT_SHARE,
    EVIDENCE_FALLBACK_BUDGET_TOKENS,
    EVIDENCE_RESULT_SHARE,
    EVIDENCE_SHRINK_FACTORS,
)
from .pairing import SurfaceEntry

EVIDENCE_HEADER = "Tool evidence preserved from compacted span:"
_RESULT_ANCHOR_CHARS = 24
_ERROR_MARKERS = ("error", "fail", "错误", "失败", "异常")


def evidence_budgets(base_chars: int) -> tuple[int, ...]:
    if base_chars <= 0:
        return ()
    budgets: list[int] = []
    for factor in EVIDENCE_SHRINK_FACTORS:
        value = max(1, int(base_chars * factor))
        if value not in budgets:
            budgets.append(value)
    return tuple(budgets)


EVIDENCE_BUDGETS = evidence_budgets(
    DEFAULT_TOKEN_POLICY.chars_budget(EVIDENCE_FALLBACK_BUDGET_TOKENS)
)


@dataclass(frozen=True)
class ToolCallEvidence:
    call_id: str
    name: str
    arguments: str = ""
    result_text: str = ""
    result_error: bool = False
    has_result: bool = False


def _clean(text: Any) -> str:
    return " ".join(str(text or "").split())


def _excerpt(text: Any, limit: int) -> str:
    clean = _clean(text)
    if len(clean) <= limit:
        return clean
    if limit <= 3:
        return clean[:limit]
    return clean[: limit - 3].rstrip() + "..."


def _message_calls(message: dict[str, Any]) -> list[dict[str, str]]:
    calls: list[dict[str, str]] = []
    content = message.get("content")
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool-call":
                continue
            calls.append(
                {
                    "id": str(block.get("id") or ""),
                    "name": str(block.get("name") or ""),
                    "arguments": str(block.get("arguments") or ""),
                }
            )
    raw_calls = message.get("tool_calls")
    if isinstance(raw_calls, list):
        for call in raw_calls:
            if not isinstance(call, dict):
                continue
            function = call.get("function")
            if not isinstance(function, dict):
                continue
            name = function.get("name")
            if not isinstance(name, str) or not name:
                continue
            calls.append(
                {
                    "id": str(call.get("id") or ""),
                    "name": name,
                    "arguments": str(function.get("arguments") or ""),
                }
            )
    return calls


def collect_tool_evidence(
    entries: Sequence[SurfaceEntry],
) -> tuple[ToolCallEvidence, ...]:
    records: list[dict[str, Any]] = []
    indices: dict[str, list[int]] = {}
    for entry in entries:
        message = entry.message
        if not isinstance(message, dict):
            continue
        if entry.event.type == "assistant/message":
            for call in _message_calls(message):
                records.append(
                    {
                        "call_id": call["id"],
                        "name": call["name"],
                        "arguments": call["arguments"],
                        "result_text": "",
                        "result_error": False,
                        "has_result": False,
                    }
                )
                if call["id"]:
                    indices.setdefault(call["id"], []).append(len(records) - 1)
        elif entry.event.type == "tool/result":
            call_id = message.get("toolCallId")
            if not isinstance(call_id, str) or not call_id:
                continue
            for index in reversed(indices.get(call_id, ())):
                if records[index]["has_result"]:
                    continue
                records[index]["result_text"] = message_text(message)
                records[index]["result_error"] = bool(message.get("isError"))
                records[index]["has_result"] = True
                break
    return tuple(ToolCallEvidence(**record) for record in records)


def _result_anchor(item: ToolCallEvidence) -> str:
    clean = _clean(item.result_text).lower()
    if len(clean) < 8:
        return ""
    return clean[:_RESULT_ANCHOR_CHARS]


def _covered(item: ToolCallEvidence, haystack: str) -> bool:
    anchors = [
        _clean(anchor).lower()
        for anchor in (item.call_id, item.name)
        if _clean(anchor)
    ]
    if any(anchor not in haystack for anchor in anchors):
        return False
    if item.has_result:
        anchor = _result_anchor(item)
        if anchor and anchor not in haystack:
            return False
        if item.result_error and not any(
            marker in haystack for marker in _ERROR_MARKERS
        ):
            return False
    return True


def missing_tool_anchors(
    text: str,
    evidence: Sequence[ToolCallEvidence],
) -> tuple[ToolCallEvidence, ...]:
    haystack = _clean(text).lower()
    return tuple(
        item for item in evidence if not _covered(item, haystack)
    )


def _render_item(
    item: ToolCallEvidence,
    *,
    argument_limit: int,
    result_limit: int,
) -> str:
    head = f"- {item.name or 'tool'}"
    if item.call_id:
        head += f" [{item.call_id}]"
    if item.arguments:
        head += f" args={_excerpt(item.arguments, argument_limit)}"
    if not item.has_result:
        return f"{head} -> (no result recorded)"
    if item.result_error:
        body = _clean(item.result_text)
        return f"{head} -> ERROR: {_excerpt(body or 'failed', result_limit)}"
    body = _excerpt(item.result_text, result_limit)
    return f"{head} -> {body or '(empty result)'}"


def _render_compact(item: ToolCallEvidence) -> str:
    label = item.name or "tool"
    if item.call_id:
        label += f" [{item.call_id}]"
    if item.result_error:
        label += " -> ERROR"
    return f"- {label}"


def _limits(max_chars: int) -> tuple[int, int]:
    return (
        max(16, int(max_chars * EVIDENCE_ARGUMENT_SHARE)),
        max(24, int(max_chars * EVIDENCE_RESULT_SHARE)),
    )


def _fit(lines: Sequence[str], budget: int) -> list[str]:
    chosen: list[str] = []
    used = 0
    for line in reversed(lines):
        cost = len(line) + 1
        if cost > budget - used:
            continue
        chosen.append(line)
        used += cost
    chosen.reverse()
    return chosen


def render_tool_evidence(
    evidence: Sequence[ToolCallEvidence],
    max_chars: int,
    *,
    compact: bool = False,
) -> str:
    if not evidence or max_chars <= len(EVIDENCE_HEADER) + 1:
        return ""
    budget = max_chars - len(EVIDENCE_HEADER) - 1
    if compact:
        lines = [_render_compact(item) for item in evidence]
        chosen = _fit(lines, budget)
        return (
            EVIDENCE_HEADER + "\n" + "\n".join(chosen) if chosen else ""
        )
    argument_limit, result_limit = _limits(max_chars)
    lines = [
        _render_item(
            item,
            argument_limit=argument_limit,
            result_limit=result_limit,
        )
        for item in evidence
    ]
    chosen = _fit(lines, budget)
    if not chosen:
        chosen = _fit(
            [_render_compact(item) for item in evidence],
            budget,
        )
    return EVIDENCE_HEADER + "\n" + "\n".join(chosen) if chosen else ""


__all__ = [
    "EVIDENCE_BUDGETS",
    "EVIDENCE_HEADER",
    "ToolCallEvidence",
    "collect_tool_evidence",
    "evidence_budgets",
    "missing_tool_anchors",
    "render_tool_evidence",
]
