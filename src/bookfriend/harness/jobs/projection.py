
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..projection.registry import ProjectionRegistry
from ..session.types import SessionEvent, SessionHeader


def _row(event: SessionEvent) -> dict[str, Any]:
    data = event.data
    return {
        "jobId": str(data.get("jobId")),
        "kind": str(data.get("kind")),
        "label": str(data.get("label") or ""),
        "startedAt": int(data.get("startedAt") or 0),
        "status": "running",
        "finishedAt": None,
        "cause": None,
        "detail": None,
        "producerReported": None,
    }


def _settlement(event: SessionEvent) -> dict[str, Any]:
    return {
        "status": str(event.data.get("status")),
        "finishedAt": int(event.data.get("finishedAt") or event.time),
        "cause": event.data.get("cause"),
        "detail": event.data.get("detail"),
        "producerReported": event.data.get("producerReported"),
    }


@dataclass(frozen=True)
class JobCatalogProjection:

    key: str = "jobCatalog"
    state_version: int = 1

    def init(self, header: SessionHeader, inherited_event_count: int) -> dict[str, Any]:
        return {"inherited": inherited_event_count, "jobs": [], "pending": {}}

    def apply(self, state: dict[str, Any], event: SessionEvent) -> dict[str, Any]:
        if event.seq < state["inherited"]:
            return state
        pending = state.get("pending") or {}
        if event.type == "job/registered":
            job_id = event.data.get("jobId")
            if any(row["jobId"] == job_id for row in state["jobs"]):
                return state
            row = _row(event)
            settlement = pending.get(job_id)
            if settlement is not None:
                row = {**row, **settlement}
                pending = {
                    key: value
                    for key, value in pending.items()
                    if key != job_id
                }
            jobs = [*state["jobs"], row]
            return {
                "inherited": state["inherited"],
                "jobs": jobs,
                "pending": pending,
            }
        if event.type == "job/settled":
            job_id = event.data.get("jobId")
            settlement = _settlement(event)
            jobs = []
            changed = False
            for row in state["jobs"]:
                if row["jobId"] != job_id or row["status"] != "running":
                    jobs.append(row)
                    continue
                jobs.append({**row, **settlement})
                changed = True
            if changed:
                return {
                    "inherited": state["inherited"],
                    "jobs": jobs,
                    "pending": pending,
                }
            if any(row["jobId"] == job_id for row in state["jobs"]):
                return state
            if job_id in pending:
                return state
            return {
                "inherited": state["inherited"],
                "jobs": state["jobs"],
                "pending": {**pending, job_id: settlement},
            }
        return state

    def view(self, state: dict[str, Any]) -> dict[str, Any]:
        return {"jobs": [dict(row) for row in state["jobs"]]}


def jobs_registry() -> ProjectionRegistry:

    from ..subagent.projection import subagent_registry

    registry = subagent_registry()
    registry.register(JobCatalogProjection())
    return registry


__all__ = ["JobCatalogProjection", "jobs_registry"]
