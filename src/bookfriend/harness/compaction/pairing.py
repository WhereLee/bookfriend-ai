
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..session.events import derive_event_message
from ..session.session import Session
from ..session.types import SessionEvent


class UnbalancedSurfaceError(ValueError):
    pass


@dataclass(frozen=True)
class SurfaceEntry:
    seq: int
    event: SessionEvent
    message: dict[str, Any] | None
    is_system: bool
    tool_call_ids: tuple[str, ...] = ()
    tool_result_id: str | None = None


def surface_entries(session: Session) -> tuple[SurfaceEntry, ...]:
    entries: list[SurfaceEntry] = []
    for seq in session.surface_nodes:
        event = session.event_at(seq)
        if event is None:
            raise UnbalancedSurfaceError(f"surface references missing seq {seq}")
        message = derive_event_message(event)
        calls: tuple[str, ...] = ()
        result_id: str | None = None
        if event.type == "assistant/message" and isinstance(message, dict):
            content = message.get("content")
            if isinstance(content, list):
                calls = tuple(
                    str(block.get("id"))
                    for block in content
                    if isinstance(block, dict) and block.get("type") == "tool-call"
                )
        elif event.type == "tool/result" and isinstance(message, dict):
            value = message.get("toolCallId")
            if isinstance(value, str):
                result_id = value
        entries.append(
            SurfaceEntry(
                seq=seq,
                event=event,
                message=message,
                is_system=event.type == "system/message",
                tool_call_ids=calls,
                tool_result_id=result_id,
            )
        )
    return tuple(entries)


def event_delta(event: SessionEvent) -> int:
    if event.type == "assistant/message":
        message = event.data.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            return sum(
                1
                for block in content
                if isinstance(block, dict) and block.get("type") == "tool-call"
            )
        return 0
    if event.type == "tool/result":
        return -1
    return 0


def balance_profile(entries: tuple[SurfaceEntry, ...]) -> tuple[int, ...]:

    total = 0
    profile: list[int] = []
    for entry in entries:
        total += event_delta(entry.event)
        if total < 0:
            raise UnbalancedSurfaceError(
                f"tool/result at seq {entry.seq} has no open tool/call"
            )
        profile.append(total)
    return tuple(profile)


def is_balanced_cut(profile: tuple[int, ...], cut: int) -> bool:

    if cut == 0:
        return True
    return profile[cut - 1] == 0


def balanced_cut_before(profile: tuple[int, ...], start: int) -> int:

    index = start
    while index > 0 and not is_balanced_cut(profile, index):
        index -= 1
    return index


def assert_balanced_region(
    entries: tuple[SurfaceEntry, ...],
    start_index: int,
    end_index: int,
) -> None:
    profile = balance_profile(entries)
    if not is_balanced_cut(profile, start_index):
        raise UnbalancedSurfaceError("region start splits a tool call/result pair")
    if profile[end_index] != 0:
        raise UnbalancedSurfaceError("region end splits a tool call/result pair")


def open_calls_without_results(session: Session) -> tuple[str, ...]:
    entries = surface_entries(session)
    open_ids: list[str] = []
    for entry in entries:
        for call_id in entry.tool_call_ids:
            open_ids.append(call_id)
        if entry.tool_result_id is not None:
            try:
                open_ids.remove(entry.tool_result_id)
            except ValueError:
                raise UnbalancedSurfaceError(
                    f"tool/result cites unknown call {entry.tool_result_id!r}"
                ) from None
    return tuple(open_ids)


__all__ = [
    "SurfaceEntry",
    "UnbalancedSurfaceError",
    "assert_balanced_region",
    "balance_profile",
    "balanced_cut_before",
    "event_delta",
    "is_balanced_cut",
    "open_calls_without_results",
    "surface_entries",
]
