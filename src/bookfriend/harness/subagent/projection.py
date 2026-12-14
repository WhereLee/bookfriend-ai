
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..projection.registry import ProjectionRegistry, default_registry
from ..session.types import SessionEvent, SessionHeader


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


@dataclass(frozen=True)
class SubagentCatalogProjection:

    key: str = "subagentCatalog"
    state_version: int = 1

    def init(self, header: SessionHeader, inherited_event_count: int) -> dict[str, Any]:
        return {"inherited": inherited_event_count, "children": []}

    def apply(self, state: dict[str, Any], event: SessionEvent) -> dict[str, Any]:
        if event.seq < state["inherited"]:
            return state
        if event.type != "subagent/catalog":
            return state
        child_id = _text(event.data.get("childId"))
        name = _text(event.data.get("name"))
        mode = _text(event.data.get("mode"))
        if child_id is None or name is None or mode is None:
            return state
        label_raw = event.data.get("label")
        label = label_raw if isinstance(label_raw, str) else ""
        created_at = _int(event.data.get("childCreatedAt")) or 0
        children = list(state["children"])
        children.append(
            {
                "childId": child_id,
                "name": name,
                "label": label,
                "mode": mode,
                "createdAt": created_at,
            }
        )
        return {"inherited": state["inherited"], "children": children}

    def view(self, state: dict[str, Any]) -> dict[str, Any]:
        return {"children": list(state["children"])}


def _run_init() -> dict[str, Any]:
    return {
        "inherited": 0,
        "name": None,
        "runId": None,
        "status": "idle",
        "provider": None,
        "parentSessionId": None,
        "startedAt": None,
        "endedAt": None,
        "stopReason": None,
        "lastAssistantMessage": None,
        "diagnostic": None,
        "interrupted": False,
    }


@dataclass(frozen=True)
class SubagentRunProjection:

    key: str = "subagentRun"
    state_version: int = 1

    def init(self, header: SessionHeader, inherited_event_count: int) -> dict[str, Any]:
        state = _run_init()
        state["inherited"] = inherited_event_count
        return state

    def apply(self, state: dict[str, Any], event: SessionEvent) -> dict[str, Any]:
        if event.seq < state["inherited"]:
            return state
        if event.type == "subagent/start":
            run_id = _text(event.data.get("runId"))
            if run_id is None:
                return state
            return {
                **state,
                "runId": run_id,
                "status": "running",
                "provider": _text(event.data.get("provider")),
                "parentSessionId": _text(event.data.get("parentSessionId")),
                "startedAt": event.time,
                "endedAt": None,
                "stopReason": None,
                "lastAssistantMessage": None,
                "diagnostic": None,
                "interrupted": False,
            }
        if event.type == "subagent/end":
            run_id = _text(event.data.get("runId"))
            stop_reason = _text(event.data.get("stopReason"))
            if run_id is None or stop_reason is None:
                return state
            if state.get("runId") != run_id:
                if state.get("status") != "running":
                    return state
                return {
                    **state,
                    "status": "unknown",
                    "endedAt": event.time,
                    "diagnostic": (
                        "run id mismatch: settlement for "
                        f"{run_id!r} does not match active run "
                        f"{state.get('runId')!r}"
                    ),
                }
            message = event.data.get("lastAssistantMessage")
            return {
                **state,
                "status": stop_reason,
                "stopReason": stop_reason,
                "endedAt": event.time,
                "lastAssistantMessage": (
                    list(message) if isinstance(message, list) else None
                ),
                "diagnostic": event.data.get("diagnostic"),
            }
        if event.type == "turn/end":
            reason = event.data.get("reason")
            if isinstance(reason, dict) and reason.get("kind") == "interrupted":
                return {**state, "interrupted": True}
        return state

    def view(self, state: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in state.items() if key != "inherited"}


def subagent_registry() -> ProjectionRegistry:
    registry = default_registry()
    registry.register(SubagentCatalogProjection())
    registry.register(SubagentRunProjection())
    return registry


__all__ = [
    "SubagentCatalogProjection",
    "SubagentRunProjection",
    "subagent_registry",
]
