from __future__ import annotations

from dataclasses import fields
from typing import Any, Mapping, Sequence

from .types import MemoryEventRecord, MemoryItem

_ITEM_FIELDS = {field.name for field in fields(MemoryItem)}


def item_from_dict(payload: Mapping[str, Any]) -> MemoryItem | None:
    if not isinstance(payload, Mapping):
        return None
    memory_id = payload.get("id")
    if not isinstance(memory_id, str) or not memory_id:
        return None
    values: dict[str, Any] = {}
    for name in _ITEM_FIELDS:
        if name in payload:
            values[name] = payload[name]
    required = ("kind", "scope_kind", "subject", "content")
    if any(not isinstance(values.get(name), str) for name in required):
        return None
    for name, default in (
        ("status", "candidate"),
        ("source_type", "session_user"),
        ("epistemic_type", "reported"),
        ("importance", 0.5),
        ("confidence", 0.5),
        ("support_score", 0.0),
        ("challenge_score", 0.0),
        ("evidence_count", 0),
        ("access_count", 0),
        ("created_at", 0.0),
        ("updated_at", 0.0),
        ("title", ""),
        ("content_hash", ""),
        ("search_text", ""),
    ):
        values.setdefault(name, default)
    values.setdefault("details", {})
    if not isinstance(values.get("details"), dict):
        values["details"] = {}
    return MemoryItem(**values)


def replay_item_from_events(events: Sequence[MemoryEventRecord]) -> MemoryItem | None:
    latest: Mapping[str, Any] | None = None
    for event in events:
        payload = event.payload
        if not isinstance(payload, Mapping):
            continue
        snapshot = payload.get("item")
        if isinstance(snapshot, Mapping) and snapshot.get("id"):
            latest = snapshot
    return item_from_dict(latest) if latest is not None else None


__all__ = ["item_from_dict", "replay_item_from_events"]
