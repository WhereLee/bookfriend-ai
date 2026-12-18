from __future__ import annotations

from typing import Any, Iterable, Sequence

from ..standards import TITLE_MAX_CHARS
from .events import CONTEXT_SOURCE_KINDS, derive_event_message, message_text
from .types import SessionEvent


def normalise_title(text: Any, max_chars: int = TITLE_MAX_CHARS) -> str:
    compact = " ".join(str(text or "").split())
    if max_chars <= 0:
        return ""
    if len(compact) > max_chars:
        if max_chars == 1:
            return compact[:1]
        return compact[: max_chars - 1] + "…"
    return compact[:max_chars]


def is_context_source(message: Any) -> bool:
    if not isinstance(message, dict):
        return False
    source = message.get("source")
    return isinstance(source, dict) and source.get("kind") in CONTEXT_SOURCE_KINDS


def title_from_events(
    events: Sequence[SessionEvent] | Iterable[SessionEvent],
    *,
    max_chars: int = TITLE_MAX_CHARS,
) -> str:
    for event in events:
        if event.type != "user/message":
            continue
        message = derive_event_message(event)
        if message is None or is_context_source(message):
            continue
        text = normalise_title(message_text(message), max_chars=max_chars)
        if text:
            return text
    return ""


__all__ = ["is_context_source", "normalise_title", "title_from_events"]
