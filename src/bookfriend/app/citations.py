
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
    try:
        return json.loads(text)
    except json.JSONDecodeError:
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
        events = list(session.events)
        start = 0
        for index in range(len(events) - 1, -1, -1):
            event = events[index]
            if event.type == "turn/start" and int(event.data.get("turn", 0)) == turn:
                start = index
                break
        calls: dict[str, tuple[str, dict[str, Any]]] = {}
        spans: list[Any] = []
        assistant_seq: int | None = None
        answer = ""
        for event in events[start:]:
            if event.type == "tool/call":
                call_id = str(event.data.get("callId") or "")
                name = str(event.data.get("name") or "")
                try:
                    args = json.loads(str(event.data.get("arguments") or "{}"))
                except json.JSONDecodeError:
                    args = {}
                calls[call_id] = (name, args if isinstance(args, dict) else {})
            elif event.type == "tool/result":
                message = event.data.get("message")
                call_id = (
                    str(message.get("toolCallId") or "")
                    if isinstance(message, dict)
                    else ""
                )
                name, args = calls.get(call_id, ("", {}))
                observation = _result_observation(event.data)
                if name and observation is not None:
                    spans.extend(spans_from_observation(name, args, observation))
            elif event.type == "assistant/message":
                if int(event.data.get("turn", 0)) != turn:
                    continue
                text = _text_of(event.data.get("message"))
                if text:
                    assistant_seq = event.seq
                    answer = text
        if assistant_seq is not None:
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
