from __future__ import annotations

from typing import Any, Iterable

from .types import SessionEvent

_USAGE_FIELDS = (
    "inputTokens",
    "outputTokens",
    "totalTokens",
    "cacheReadTokens",
    "cacheWriteTokens",
    "reasoningTokens",
)
USAGE_EVENT_TYPES = frozenset(
    {"assistant/message", "assistant/attempt", "compaction/summary"}
)


def _message_text(message: Any) -> str:
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts).strip()


def presentations_from_events(
    events: Iterable[SessionEvent],
) -> list[dict[str, Any]]:
    by_call: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for event in events:
        data = event.data
        if event.type == "tool/call":
            call_id = data.get("callId")
            if not isinstance(call_id, str) or not call_id:
                continue
            record: dict[str, Any] = {
                "callId": call_id,
                "name": data.get("name"),
                "arguments": data.get("arguments"),
                "sideEffects": data.get("sideEffects") or {},
                "status": "running",
                "startedSeq": event.seq,
            }
            by_call[call_id] = record
            order.append(call_id)
        elif event.type == "tool/result":
            message = data.get("message")
            call_id = (
                message.get("toolCallId") if isinstance(message, dict) else None
            )
            if not isinstance(call_id, str) or not call_id:
                continue
            record = by_call.get(call_id)
            if record is None:
                record = {
                    "callId": call_id,
                    "name": None,
                    "arguments": None,
                    "sideEffects": {},
                    "startedSeq": event.seq,
                }
                by_call[call_id] = record
                order.append(call_id)
            record["status"] = "error" if message.get("isError") else "done"
            record["isError"] = bool(message.get("isError"))
            record["resultText"] = _message_text(message)
            record["finishedSeq"] = event.seq
            for key in (
                "callView",
                "resultView",
                "meta",
                "error",
                "truncated",
                "originalTokens",
                "omittedChars",
                "spillPath",
            ):
                if key in data:
                    record[key] = data[key]
    return [by_call[call_id] for call_id in order if call_id in by_call]


def usage_from_events(events: Iterable[SessionEvent]) -> dict[str, Any]:
    totals = {key: 0 for key in _USAGE_FIELDS}
    calls = 0
    estimated = 0
    for event in events:
        if event.type not in USAGE_EVENT_TYPES:
            continue
        usage = event.data.get("usage")
        if not isinstance(usage, dict):
            continue
        calls += 1
        if event.data.get("usageEstimated") is True:
            estimated += 1
        for key in _USAGE_FIELDS:
            value = usage.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                totals[key] += value
    totals["calls"] = calls
    totals["estimatedCalls"] = estimated
    if not totals["totalTokens"]:
        totals["totalTokens"] = totals["inputTokens"] + totals["outputTokens"]
    return totals


def apply_fallback_notice(
    current: dict[str, Any] | None, event: SessionEvent
) -> dict[str, Any] | None:
    if event.type == "turn/start":
        return None
    if event.type != "llm/fallback":
        return current
    data = event.data
    failure = data.get("failure")
    code = failure.get("code") if isinstance(failure, dict) else None
    return {
        "kind": data.get("kind"),
        "fromProvider": data.get("fromProvider"),
        "fromModel": data.get("fromModel"),
        "toProvider": data.get("toProvider"),
        "toModel": data.get("toModel"),
        "code": code,
        "turn": data.get("turn"),
        "step": data.get("step"),
    }


def last_fallback_from_events(
    events: Iterable[SessionEvent],
) -> dict[str, Any] | None:
    current: dict[str, Any] | None = None
    for event in events:
        current = apply_fallback_notice(current, event)
    return current


def annotate_interrupted_messages(
    events: Iterable[SessionEvent],
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    interrupted = {
        id(event.data.get("message"))
        for event in events
        if event.type == "assistant/message"
        and event.data.get("interrupted") is True
        and isinstance(event.data.get("message"), dict)
    }
    if not interrupted:
        return messages
    marked: list[dict[str, Any]] = []
    for message in messages:
        if id(message) in interrupted:
            marked.append({**message, "interrupted": True})
        else:
            marked.append(message)
    return marked


def interrupted_draft_from_events(
    events: Iterable[SessionEvent],
) -> dict[str, Any] | None:
    buffer: list[str] = []
    failed_partial: str | None = None
    committed = False
    turn: int | None = None
    draft: dict[str, Any] | None = None
    for event in events:
        data = event.data
        if event.type == "turn/start":
            turn = int(data.get("turn", 0))
            buffer = []
            failed_partial = None
            committed = False
            draft = None
        elif event.type == "step/start":
            buffer = []
            failed_partial = None
            committed = False
        elif event.type == "assistant/stream" and data.get("kind") == "text":
            delta = data.get("delta")
            if isinstance(delta, str):
                buffer.append(delta)
        elif event.type == "assistant/attempt":
            if buffer:
                failed_partial = "".join(buffer)
                buffer = []
        elif event.type == "assistant/message":
            buffer = []
            failed_partial = None
            committed = True
        elif event.type == "turn/end":
            if not committed:
                text = "".join(buffer) or (failed_partial or "")
                reason = data.get("reason")
                kind = reason.get("kind") if isinstance(reason, dict) else None
                if text and kind != "completed":
                    draft = {
                        "text": text,
                        "turn": turn,
                        "reason": kind or "interrupted",
                    }
                else:
                    draft = None
            else:
                draft = None
            buffer = []
            failed_partial = None
            committed = False
    return draft


__all__ = [
    "USAGE_EVENT_TYPES",
    "annotate_interrupted_messages",
    "apply_fallback_notice",
    "interrupted_draft_from_events",
    "last_fallback_from_events",
    "presentations_from_events",
    "usage_from_events",
]
