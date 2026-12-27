from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from .events import (
    derive_event_message,
    is_internal_user_message,
    is_surface_event,
    message_text,
)
from .types import SessionEvent, SessionValidationError
from .views import USAGE_EVENT_TYPES, apply_fallback_notice

_USAGE_FIELDS = (
    "inputTokens",
    "outputTokens",
    "totalTokens",
    "cacheReadTokens",
    "cacheWriteTokens",
    "reasoningTokens",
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


@dataclass(frozen=True)
class MessagePage:
    messages: list[dict[str, Any]]
    total: int
    has_earlier: bool
    next_before: int | None
    anchors: tuple[int, ...]
    cursor_stale: bool = False


class SessionProjection:
    def __init__(self, events: Iterable[SessionEvent] = ()) -> None:
        self._event_count = 0
        self._surface_nodes: list[int] = []
        self._messages_by_seq: dict[int, dict[str, Any]] = {}
        self._visible: list[int] = []
        self._interrupted_seqs: set[int] = set()
        self._presentation_by_call: dict[str, dict[str, Any]] = {}
        self._presentation_order: list[str] = []
        self._usage_totals = {key: 0 for key in _USAGE_FIELDS}
        self._usage_calls = 0
        self._usage_estimated = 0
        self._title_text: str | None = None
        self._last_time: int | None = None
        self._draft_buffer: list[str] = []
        self._draft_failed: str | None = None
        self._draft_committed = False
        self._draft_turn: int | None = None
        self._draft: dict[str, Any] | None = None
        self._last_turn_error: dict[str, Any] | None = None
        self._last_fallback: dict[str, Any] | None = None
        for event in events:
            self.apply(event)

    @property
    def event_count(self) -> int:
        return self._event_count

    @property
    def title_text(self) -> str | None:
        return self._title_text

    @property
    def updated_at(self) -> int | None:
        return self._last_time

    @property
    def last_turn_error(self) -> dict[str, Any] | None:
        return dict(self._last_turn_error) if self._last_turn_error is not None else None

    @property
    def last_fallback(self) -> dict[str, Any] | None:
        return dict(self._last_fallback) if self._last_fallback is not None else None

    def apply(self, event: SessionEvent) -> None:
        if event.seq != self._event_count:
            raise SessionValidationError(
                f"projection expected event seq {self._event_count}, got {event.seq}"
            )
        self._event_count += 1
        self._last_time = event.time
        self._apply_surface(event)
        self._apply_title(event)
        self._apply_presentation(event)
        self._apply_usage(event)
        self._apply_draft(event)
        self._apply_turn_error(event)
        self._last_fallback = apply_fallback_notice(self._last_fallback, event)

    def _apply_turn_error(self, event: SessionEvent) -> None:
        if event.type == "turn/start":
            self._last_turn_error = None
            return
        if event.type != "turn/end":
            return
        reason = event.data.get("reason")
        kind = reason.get("kind") if isinstance(reason, dict) else None
        if kind != "error":
            self._last_turn_error = None
            return
        raw_error = reason.get("error") if isinstance(reason, dict) else None
        error = raw_error if isinstance(raw_error, dict) else {}
        code = error.get("code")
        message = error.get("message")
        self._last_turn_error = {
            "kind": "error",
            "code": code if isinstance(code, str) and code else "UNKNOWN",
            "message": message
            if isinstance(message, str) and message
            else "Turn failed",
            "retryable": bool(error.get("retryable", False)),
        }

    def extend(self, events: Iterable[SessionEvent]) -> None:
        for event in events:
            self.apply(event)

    def _apply_surface(self, event: SessionEvent) -> None:
        if not is_surface_event(event):
            return
        message = derive_event_message(event)
        if message is not None:
            self._messages_by_seq[event.seq] = message
        op = event.surface_op
        assert op is not None
        if op.op == "append":
            self._surface_nodes.append(event.seq)
            if message is not None:
                self._visible.append(event.seq)
        else:
            start = op.start_seq
            end = op.end_seq
            if start is None or end is None:
                raise SessionValidationError("replace requires a surface range")
            try:
                start_position = self._surface_nodes.index(start)
                end_position = self._surface_nodes.index(end)
            except ValueError:
                raise SessionValidationError(
                    "replace range endpoints must exist on the current surface"
                ) from None
            if start_position > end_position:
                raise SessionValidationError(
                    "replace range start must precede end on the surface"
                )
            self._surface_nodes = (
                self._surface_nodes[:start_position]
                + [event.seq]
                + self._surface_nodes[end_position + 1 :]
            )
            self._visible = [
                seq
                for seq in self._surface_nodes
                if seq in self._messages_by_seq
            ]
        if (
            event.type == "assistant/message"
            and event.data.get("interrupted") is True
            and isinstance(event.data.get("message"), dict)
        ):
            self._interrupted_seqs.add(event.seq)

    def _apply_title(self, event: SessionEvent) -> None:
        if self._title_text is not None or event.type != "user/message":
            return
        message = derive_event_message(event)
        if message is None or is_internal_user_message(message):
            return
        text = message_text(message)
        if text:
            self._title_text = text

    def _apply_presentation(self, event: SessionEvent) -> None:
        data = event.data
        if event.type == "tool/call":
            call_id = data.get("callId")
            if not isinstance(call_id, str) or not call_id:
                return
            record = {
                "callId": call_id,
                "name": data.get("name"),
                "arguments": data.get("arguments"),
                "sideEffects": data.get("sideEffects") or {},
                "status": "running",
                "startedSeq": event.seq,
            }
            self._presentation_by_call[call_id] = record
            self._presentation_order.append(call_id)
        elif event.type == "tool/result":
            message = data.get("message")
            call_id = (
                message.get("toolCallId") if isinstance(message, dict) else None
            )
            if not isinstance(call_id, str) or not call_id:
                return
            record = self._presentation_by_call.get(call_id)
            if record is None:
                record = {
                    "callId": call_id,
                    "name": None,
                    "arguments": None,
                    "sideEffects": {},
                    "startedSeq": event.seq,
                }
                self._presentation_by_call[call_id] = record
                self._presentation_order.append(call_id)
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

    def _apply_usage(self, event: SessionEvent) -> None:
        if event.type not in USAGE_EVENT_TYPES:
            return
        usage = event.data.get("usage")
        if not isinstance(usage, dict):
            return
        self._usage_calls += 1
        if event.data.get("usageEstimated") is True:
            self._usage_estimated += 1
        for key in _USAGE_FIELDS:
            value = usage.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                self._usage_totals[key] += value

    def _apply_draft(self, event: SessionEvent) -> None:
        data = event.data
        if event.type == "turn/start":
            self._draft_turn = int(data.get("turn", 0))
            self._draft_buffer = []
            self._draft_failed = None
            self._draft_committed = False
            self._draft = None
        elif event.type == "step/start":
            self._draft_buffer = []
            self._draft_failed = None
            self._draft_committed = False
        elif event.type == "assistant/stream" and data.get("kind") == "text":
            delta = data.get("delta")
            if isinstance(delta, str):
                self._draft_buffer.append(delta)
        elif event.type == "assistant/attempt":
            if self._draft_buffer:
                self._draft_failed = "".join(self._draft_buffer)
                self._draft_buffer = []
        elif event.type == "assistant/message":
            self._draft_buffer = []
            self._draft_failed = None
            self._draft_committed = True
        elif event.type == "turn/end":
            if not self._draft_committed:
                text = "".join(self._draft_buffer) or (self._draft_failed or "")
                reason = data.get("reason")
                kind = reason.get("kind") if isinstance(reason, dict) else None
                if text and kind != "completed":
                    self._draft = {
                        "text": text,
                        "turn": self._draft_turn,
                        "reason": kind or "interrupted",
                    }
                else:
                    self._draft = None
            else:
                self._draft = None
            self._draft_buffer = []
            self._draft_failed = None
            self._draft_committed = False

    def _render_message(
        self, seq: int, *, include_anchor: bool = False
    ) -> dict[str, Any]:
        message = self._messages_by_seq[seq]
        if seq in self._interrupted_seqs:
            rendered = {**message, "interrupted": True}
        else:
            rendered = message
        if include_anchor:
            return {**rendered, "anchorSeq": seq}
        return rendered

    def all_messages(self) -> list[dict[str, Any]]:
        return [self._render_message(seq) for seq in self._visible]

    def message_count(self) -> int:
        return len(self._visible)

    def page(
        self,
        *,
        limit: int | None = None,
        before: int | None = None,
    ) -> MessagePage:
        total = len(self._visible)
        if before is None:
            end = total
        else:
            try:
                end = self._visible.index(before)
            except ValueError:
                return MessagePage(
                    [], total, False, None, (), cursor_stale=(before > 0)
                )
        if end == 0:
            return MessagePage([], total, False, None, ())
        if limit is None:
            start = 0
        else:
            start = max(0, end - limit)
        anchors = tuple(self._visible[start:end])
        messages = [self._render_message(seq) for seq in anchors]
        has_earlier = start > 0
        next_before = anchors[0] if has_earlier and anchors else None
        return MessagePage(messages, total, has_earlier, next_before, anchors)

    def all_presentations(self) -> list[dict[str, Any]]:
        return [
            dict(self._presentation_by_call[call_id])
            for call_id in self._presentation_order
            if call_id in self._presentation_by_call
        ]

    def presentations_for(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        include_running: bool = True,
    ) -> list[dict[str, Any]]:
        call_ids: set[str] = set()
        for message in messages:
            content = message.get("content")
            if isinstance(content, list):
                for block in content:
                    if (
                        isinstance(block, dict)
                        and block.get("type") == "tool-call"
                        and isinstance(block.get("id"), str)
                    ):
                        call_ids.add(block["id"])
            for key in ("toolCallId", "tool_call_id"):
                value = message.get(key)
                if isinstance(value, str):
                    call_ids.add(value)
        out: list[dict[str, Any]] = []
        for call_id in self._presentation_order:
            record = self._presentation_by_call.get(call_id)
            if record is None:
                continue
            if call_id in call_ids or (
                include_running and record.get("status") == "running"
            ):
                out.append(dict(record))
        return out

    def usage(self) -> dict[str, Any]:
        totals = dict(self._usage_totals)
        totals["calls"] = self._usage_calls
        totals["estimatedCalls"] = self._usage_estimated
        if not totals["totalTokens"]:
            totals["totalTokens"] = (
                totals["inputTokens"] + totals["outputTokens"]
            )
        return totals

    def interrupted_draft(self) -> dict[str, Any] | None:
        return dict(self._draft) if self._draft is not None else None


__all__ = ["MessagePage", "SessionProjection"]
