
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..session.events import (
    CONTEXT_SOURCE_KINDS,
    derive_event_message,
    is_append_surface_event,
    message_text,
    stream_text,
)
from ..session.titles import normalise_title
from ..session.types import SessionEvent, SessionHeader


def _reason(event: SessionEvent) -> dict[str, Any]:
    reason = event.data.get("reason")
    return dict(reason) if isinstance(reason, dict) else {"kind": "completed"}


def _status(event: SessionEvent) -> str:
    reason = _reason(event)
    kind = str(reason.get("kind", "completed"))
    if kind == "completed" and str(reason.get("legacyStatus") or "") == "refused":
        return "refused"
    return kind


def _assistant_text(event: SessionEvent) -> tuple[str, str]:
    data = event.data
    message = data.get("message")
    text = message_text(message if isinstance(message, dict) else None)
    reasoning = stream_text(data.get("stream") or [], "reasoning")
    return text, reasoning


def _is_context_message(message: dict[str, Any]) -> bool:
    source = message.get("source")
    return (
        isinstance(source, dict)
        and source.get("kind") in CONTEXT_SOURCE_KINDS
    )


def _visible_append_message(event: SessionEvent) -> dict[str, Any] | None:
    if not is_append_surface_event(event):
        return None
    if event.type in {"system/message", "developer/message"}:
        return None
    message = derive_event_message(event)
    if message is None:
        return None
    if event.type == "user/message" and _is_context_message(message):
        return None
    return message


def _attach_citations(state: list[dict], event: SessionEvent) -> list[dict]:
    message_seq = int(event.data.get("messageSeq", 0))
    raw = event.data.get("rawCitations")
    source = raw if isinstance(raw, list) else event.data.get("citations")
    citations = [dict(item) for item in source or []]
    observed = event.data.get("observedSpans")
    out: list[dict] = []
    for entry in state:
        if int(entry.get("seq", 0)) != message_seq or entry.get("type") != "assistant/message":
            out.append(entry)
            continue
        message = dict(entry.get("message") or {})
        message["citations"] = citations
        if observed is not None:
            message["observedSpans"] = int(observed)
        out.append({**entry, "message": message})
    return out


def _turn_started(event: SessionEvent) -> dict[str, Any]:
    return {
        "turn": int(event.data.get("turn", 0)),
        "turn_id": str(event.data.get("turn_id") or ""),
        "status": "running",
        "started_at": event.time,
        "last_event_seq": event.seq,
        "step": 0,
        "text": "",
        "reasoning": "",
    }


def _fold_turn(
    state: dict[str, Any] | None,
    event: SessionEvent,
    *,
    clear_on_end: bool,
) -> dict[str, Any] | None:
    if event.type == "turn/start":
        return _turn_started(event)
    if state is None:
        return None
    next_state = dict(state)
    next_state["last_event_seq"] = event.seq
    if event.type == "step/start":
        next_state["step"] = int(event.data.get("step", 0))
        next_state["text"] = ""
        next_state["reasoning"] = ""
    elif event.type == "assistant/stream":
        kind = str(event.data.get("kind") or "")
        delta = str(event.data.get("delta") or "")
        if kind == "text":
            next_state["text"] = str(next_state.get("text") or "") + delta
        elif kind == "reasoning":
            next_state["reasoning"] = str(next_state.get("reasoning") or "") + delta
    elif event.type == "assistant/attempt":
        next_state["text"] = stream_text(event.data.get("stream") or [], "text")
        next_state["reasoning"] = stream_text(
            event.data.get("stream") or [], "reasoning"
        )
    elif event.type == "assistant/message":
        text, reasoning = _assistant_text(event)
        next_state["text"] = text
        next_state["reasoning"] = reasoning
        if event.data.get("interrupted"):
            next_state["interrupted"] = True
    elif event.type in {"tool/call", "tool/result"}:
        next_state["last_event_seq"] = event.seq
    elif event.type == "turn/end":
        next_state["status"] = _status(event)
        next_state["reason"] = _reason(event)
        next_state["ended_at"] = event.time
        if clear_on_end:
            return None
    return next_state


@dataclass(frozen=True)
class TranscriptProjection:

    key: str = "transcript"
    state_version: int = 2

    def init(self, header: SessionHeader, inherited_event_count: int) -> list[dict]:
        return []

    def apply(self, state: list[dict], event: SessionEvent) -> list[dict]:
        if event.type == "citation/attached":
            return _attach_citations(state, event)
        if event.type == "turn/end":
            turn = int(event.data.get("turn") or 0)
            reason = event.data.get("reason") or {}
            kind = str(reason.get("kind") or "completed")
            status = {"aborted": "cancelled"}.get(kind, kind)
            legacy_status = str(reason.get("legacyStatus") or "")
            if legacy_status:
                status = legacy_status
            updated: list[dict] = []
            for item in state:
                if int(item.get("turn") or -1) == turn:
                    item = dict(item)
                    item["turnStatus"] = status
                updated.append(item)
            return updated
        message = _visible_append_message(event)
        if message is None:
            return state
        entry = {
            "seq": event.seq,
            "type": event.type,
            "message": message,
        }
        if event.type == "assistant/message" and event.data.get("turn") is not None:
            entry["turn"] = int(event.data.get("turn") or 0)
        for view_key in ("callView", "resultView"):
            if event.data.get(view_key) is not None:
                entry[view_key] = event.data[view_key]
        return [*state, entry]

    def view(self, state: list[dict]) -> dict[str, Any]:
        return {"messages": list(state)}


@dataclass(frozen=True)
class SessionListProjection:
    key: str = "sessionList"
    state_version: int = 1

    def init(self, header: SessionHeader, inherited_event_count: int) -> dict[str, Any]:
        title = str(header.metadata.get("title") or "")
        return {
            "id": header.id,
            "title": title,
            "user_message_count": 0,
            "assistant_message_count": 0,
            "tool_result_count": 0,
            "message_count": 0,
            "active_turn": 0,
            "status": "idle",
            "updated_at": header.created_at,
        }

    def apply(
        self,
        state: dict[str, Any],
        event: SessionEvent,
    ) -> dict[str, Any]:
        next_state = dict(state)
        if event.type in {
            "turn/start",
            "turn/end",
            "step/start",
            "step/end",
            "user/message",
            "assistant/message",
            "tool/result",
            "assistant/attempt",
        }:
            next_state["updated_at"] = event.time
        if event.type == "turn/start":
            next_state["active_turn"] = int(event.data.get("turn", 0))
            next_state["status"] = "running"
        elif event.type == "turn/end":
            next_state["active_turn"] = 0
            next_state["status"] = _status(event)
        else:
            message = _visible_append_message(event)
            if message is None:
                return next_state
            if event.type == "user/message":
                next_state["user_message_count"] += 1
                next_state["message_count"] += 1
                if not next_state.get("title"):
                    text = message_text(message).strip()
                    if text:
                        next_state["title"] = normalise_title(text)
            elif event.type == "assistant/message":
                next_state["assistant_message_count"] += 1
                next_state["message_count"] += 1
            elif event.type == "tool/result":
                next_state["tool_result_count"] += 1
                next_state["message_count"] += 1
        return next_state

    def view(self, state: dict[str, Any]) -> dict[str, Any]:
        return dict(state)


@dataclass(frozen=True)
class ActiveTurnProjection:
    key: str = "activeTurn"
    state_version: int = 1

    def init(self, header: SessionHeader, inherited_event_count: int) -> dict | None:
        return None

    def apply(
        self,
        state: dict[str, Any] | None,
        event: SessionEvent,
    ) -> dict[str, Any] | None:
        return _fold_turn(state, event, clear_on_end=True)

    def view(self, state: dict[str, Any] | None) -> dict[str, Any] | None:
        return None if state is None else dict(state)


@dataclass(frozen=True)
class LatestTurnProjection:
    key: str = "latestTurn"
    state_version: int = 1

    def init(self, header: SessionHeader, inherited_event_count: int) -> dict | None:
        return None

    def apply(
        self,
        state: dict[str, Any] | None,
        event: SessionEvent,
    ) -> dict[str, Any] | None:
        return _fold_turn(state, event, clear_on_end=False)

    def view(self, state: dict[str, Any] | None) -> dict[str, Any] | None:
        return None if state is None else dict(state)


@dataclass(frozen=True)
class PendingAskProjection:
    key: str = "pendingAsk"
    state_version: int = 1

    def init(self, header: SessionHeader, inherited_event_count: int) -> dict | None:
        return None

    def apply(
        self,
        state: dict[str, Any] | None,
        event: SessionEvent,
    ) -> dict[str, Any] | None:
        if event.type == "ask/request":
            return {
                "question": str(event.data.get("question", "")),
                "options": list(event.data.get("options") or []),
            }
        if event.type in {"ask/resolved", "turn/start", "user/message"}:
            return None
        return state

    def view(self, state: dict[str, Any] | None) -> dict[str, Any] | None:
        return None if state is None else dict(state)


__all__ = [
    "ActiveTurnProjection",
    "LatestTurnProjection",
    "PendingAskProjection",
    "SessionListProjection",
    "TranscriptProjection",
]
