
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from bookfriend.evidence import (
    citations_from_spans,
    mark_quoted,
    rank_spans_for_answer,
    spans_from_observation,
)
from bookfriend.harness.session import Session
from bookfriend.harness.tools import PostToolDecision
from bookfriend.prompts import unwrap_tool_result

_QUOTE_RE = re.compile(r"[“\"「『]([^”\"」』\n]*?)[”\"」』]")


def quoted_texts(answer: str, *, min_len: int = 8) -> list[str]:
    out: list[str] = []
    for match in _QUOTE_RE.finditer(answer):
        quote = match.group(1).strip()
        if not (min_len <= len(quote) <= 200):
            continue
        if quote not in out:
            out.append(quote)
    return out


def _text_of(message: Any) -> str:
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if not isinstance(content, list):
        return ""
    return "".join(
        str(block.get("text") or "")
        for block in content
        if isinstance(block, dict) and block.get("type") == "text"
    )


def _result_observation(event_data: dict[str, Any]) -> Any:
    message = event_data.get("message")
    text = _text_of(message)
    if not text:
        return None
    if text.lstrip().startswith("<untrusted-data"):
        text = unwrap_tool_result(text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _event_turn(event: Any) -> int:
    return int(event.data.get("turn", 0) or 0)


def _turn_events(events: list[Any], turn: int) -> list[Any]:
    start: int | None = None
    for index in range(len(events) - 1, -1, -1):
        event = events[index]
        if event.type == "turn/start" and _event_turn(event) == turn:
            start = index
            break
    if start is None:
        return []
    end = len(events)
    for index in range(start + 1, len(events)):
        event = events[index]
        if event.type == "turn/start":
            end = index
            break
        if event.type == "turn/end" and _event_turn(event) == turn:
            end = index
            break
    scoped = events[start + 1 : end]
    if turn <= 0:
        return []
    return [
        event
        for event in scoped
        if event.type not in {"tool/call", "tool/result", "assistant/message"}
        or _event_turn(event) == turn
    ]


def _resolve_call(
    event: Any,
    calls: dict[str, tuple[str, dict[str, Any]]],
    calls_by_seq: dict[int, tuple[str, dict[str, Any]]],
    ambiguous: set[str],
) -> tuple[str, dict[str, Any]] | None:
    for seq in getattr(event, "source_event_seqs", ()) or ():
        call = calls_by_seq.get(int(seq))
        if call is not None:
            return call
    message = event.data.get("message")
    call_id = (
        str(message.get("toolCallId") or "")
        if isinstance(message, dict)
        else ""
    )
    if call_id and call_id not in ambiguous:
        return calls.get(call_id)
    return None


@dataclass
class TurnCitationsPolicy:

    session: Session
    ask_by_turn: dict[int, dict[str, Any]] = field(default_factory=dict)

    def _current_turn(self) -> int:
        for event in reversed(self.session.events):
            if event.type == "turn/start":
                return int(event.data.get("turn", 0))
        return 0

    def post_execute(self, execution: Any, result: Any) -> PostToolDecision | None:
        value = getattr(result, "value", None)
        if isinstance(value, dict) and isinstance(value.get("ask"), dict):
            ask = value["ask"]
            question = str(ask.get("question") or "").strip()
            if question:
                options = ask.get("options")
                self.ask_by_turn[self._current_turn()] = {
                    "question": question,
                    "options": [
                        str(item) for item in options if str(item).strip()
                    ]
                    if isinstance(options, list)
                    else [],
                }
                return PostToolDecision(concludes_turn=True)
        return None

    def on_turn_stopping(self, session: Session, turn: int) -> None:
        events = _turn_events(list(session.events), turn)
        calls_by_seq: dict[int, tuple[str, dict[str, Any]]] = {}
        calls: dict[str, tuple[str, dict[str, Any]]] = {}
        ambiguous: set[str] = set()
        found: list[tuple[int, list[Any]]] = []
        assistant_seq: int | None = None
        answer = ""
        for event in events:
            if event.type == "tool/call":
                call_id = str(event.data.get("callId") or "")
                name = str(event.data.get("name") or "")
                try:
                    args = json.loads(str(event.data.get("arguments") or "{}"))
                except json.JSONDecodeError:
                    args = {}
                entry = (name, args if isinstance(args, dict) else {})
                calls_by_seq[event.seq] = entry
                if call_id in calls:
                    ambiguous.add(call_id)
                elif call_id:
                    calls[call_id] = entry
            elif event.type == "tool/result":
                call = _resolve_call(event, calls, calls_by_seq, ambiguous)
                if call is None:
                    continue
                name, args = call
                observation = _result_observation(event.data)
                if name and observation is not None:
                    found.append(
                        (
                            event.seq,
                            spans_from_observation(name, args, observation),
                        )
                    )
            elif event.type == "assistant/message":
                text = _text_of(event.data.get("message"))
                if text:
                    assistant_seq = event.seq
                    answer = text
        if assistant_seq is not None:
            spans = [
                span
                for seq, items in found
                if seq < assistant_seq
                for span in items
            ]
            quoted = quoted_texts(answer) if answer else []
            marked = mark_quoted(spans, quoted) if quoted else spans
            selected = rank_spans_for_answer(marked, answer, limit=12)
            citations = citations_from_spans(selected, text_limit=500)
            session.append(
                "citation/attached",
                {
                    "turn": turn,
                    "messageSeq": assistant_seq,
                    "citations": citations,
                    "observedSpans": len(spans),
                },
            )
        ask = self.ask_by_turn.pop(turn, None)
        if ask is not None:
            session.append(
                "ask/request",
                {
                    "question": ask["question"],
                    "options": ask["options"],
                },
            )


__all__ = ["TurnCitationsPolicy", "quoted_texts"]
