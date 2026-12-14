
from __future__ import annotations

from typing import Iterable

KNOWLEDGE_DENY: tuple[str, ...] = (
    "ask_user",
    "update_reading_profile",
    "research",
)


def knowledge_tool_filter(names: Iterable[str]) -> tuple[str, ...]:

    denied = set(KNOWLEDGE_DENY)
    return tuple(name for name in names if name not in denied)


__all__ = ["KNOWLEDGE_DENY", "knowledge_tool_filter"]
