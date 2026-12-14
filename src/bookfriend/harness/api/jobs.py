
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from ..jobs import JobError, JobRegistry, JobView
from .controller import HarnessSessionService, ServiceError

_log = logging.getLogger(__name__)

_STATUS_VALUES = frozenset(
    {"running", "stopping", "completed", "killed", "failed"}
)

_STATUS_BY_CODE = {
    "NOT_FOUND": 404,
    "NOT_CONFIGURED": 404,
    "JOB_NOT_FOUND": 404,
    "JOB_OUTPUT_UNAVAILABLE": 404,
    "ACCESS_DENIED": 403,
    "INVALID_ARGS": 400,
    "JOB_LIMIT_REACHED": 429,
    "JOB_DISPOSED": 409,
    "JOB_OWNER_NOT_LIVE": 409,
    "JOB_OWNER_REGISTRY_UNAVAILABLE": 409,
}

KILL_REASON = "cancelled by the user"


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status, content={"error": {"code": code, "message": message}}
    )


def _live_row(view: JobView) -> dict[str, Any]:
    return {**view.to_dict(), "source": "live"}


def _durable_row(row: dict[str, Any]) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": row["jobId"],
        "kind": row["kind"],
        "label": row["label"],
        "status": row["status"],
        "startedAt": row["startedAt"],
        "source": "durable",
    }
    for field in ("finishedAt", "cause", "detail", "producerReported"):
        if row.get(field) is not None:
            data[field] = row[field]
    return data


class JobControlService:

    def __init__(
        self,
        registry: JobRegistry | None,
        service: HarnessSessionService,
    ) -> None:
        self.registry = registry
        self.service = service

    def _require_registry(self) -> JobRegistry:
        if self.registry is None:
            raise ServiceError(
                "NOT_CONFIGURED", "job control plane is not configured"
            )
        return self.registry

    def _durable_rows(self, session_id: str) -> list[dict[str, Any]]:
        snapshot = self.service.snapshot(session_id)
        entry = snapshot.get("projections", {}).get("jobCatalog")
        if not isinstance(entry, dict):
            return []
        value = entry.get("value")
        rows = value.get("jobs") if isinstance(value, dict) else None
        if not isinstance(rows, list):
            return []
        return [_durable_row(row) for row in rows]

    def list_view(
        self, session_id: str, status: str | None = None
    ) -> dict[str, Any]:
        registry = self._require_registry()
        if status is not None and status not in _STATUS_VALUES:
            raise ServiceError(
                "INVALID_ARGS",
                f"invalid status: expected one of {sorted(_STATUS_VALUES)}",
            )
        views = registry.list(session_id)
        seen = {view.id for view in views}
        live = [
            _live_row(view)
            for view in views
            if status is None or view.status == status
        ]
        durable = [
            row
            for row in self._durable_rows(session_id)
            if row["id"] not in seen
            and (status is None or row["status"] == status)
        ]
        return {"jobs": [*live, *durable]}

    def _durable_detail(
        self, session_id: str, job_id: str
    ) -> dict[str, Any] | None:
        for row in self._durable_rows(session_id):
            if row["id"] == job_id:
                return row
        return None

    def detail(self, session_id: str, job_id: str) -> dict[str, Any]:
        registry = self._require_registry()
        try:
            return {"job": _live_row(registry.get(job_id, session_id))}
        except JobError as error:
            if error.code not in ("JOB_NOT_FOUND", "JOB_FOREIGN_SESSION"):
                raise
        row = self._durable_detail(session_id, job_id)
        if row is None:
            raise ServiceError("JOB_NOT_FOUND", f"unknown job {job_id}")
        return {"job": row}

    def output(
        self, session_id: str, job_id: str, from_byte: int
    ) -> dict[str, Any]:
        registry = self._require_registry()
        if isinstance(from_byte, bool) or not isinstance(from_byte, int):
            raise ServiceError(
                "INVALID_ARGS", "from must be a non-negative integer"
            )
        try:
            view = registry.get(job_id, session_id)
        except JobError as error:
            if error.code in ("JOB_NOT_FOUND", "JOB_FOREIGN_SESSION"):
                if self._durable_detail(session_id, job_id) is not None:
                    raise ServiceError(
                        "JOB_OUTPUT_UNAVAILABLE",
                        f"output of job {job_id} is not persisted; the job is "
                        "not live in this process",
                    ) from None
                raise ServiceError(
                    "JOB_NOT_FOUND", f"unknown job {job_id}"
                ) from None
            raise
        try:
            read = registry.read_at(job_id, from_byte, session_id)
        except ValueError as error:
            raise ServiceError("INVALID_ARGS", str(error)) from None
        return {
            "job": _live_row(view),
            "chunks": [chunk.to_dict() for chunk in read.chunks],
            "next": read.next_offset,
            "lossy": read.lossy,
        }

    def kill(self, session_id: str, job_id: str) -> dict[str, Any]:
        registry = self._require_registry()
        try:
            registry.get(job_id, session_id)
        except JobError as error:
            if error.code in ("JOB_NOT_FOUND", "JOB_FOREIGN_SESSION"):
                raise ServiceError(
                    "JOB_NOT_FOUND", f"unknown job {job_id}"
                ) from None
            raise
        outcome = registry.kill(job_id, session_id, KILL_REASON)
        try:
            job = _live_row(registry.get(job_id, session_id))
        except JobError:
            job = None
        return {"outcome": outcome, "job": job}


def register_job_routes(
    router: APIRouter,
    control: JobControlService | None,
    service: HarnessSessionService,
    http_principal: str,
) -> None:
    def check(session_id: str, action: str) -> JSONResponse | None:
        if not service.authorize(http_principal, session_id, action):
            return _error(403, "ACCESS_DENIED", f"{action} access denied")
        if control is None:
            return _error(
                404, "NOT_CONFIGURED", "job control plane is not configured"
            )
        return None

    def failure(error: Exception) -> JSONResponse:
        if isinstance(error, ServiceError):
            code, message = error.code, error.message
        elif isinstance(error, JobError):
            code, message = error.code, error.message
        else:
            _log.exception("unhandled job control error")
            return _error(500, "INTERNAL", "job control failed")
        status = _STATUS_BY_CODE.get(code)
        if status is None:
            _log.warning("unmapped job error code: %s", code)
            return _error(500, "INTERNAL", message)
        return _error(status, code, message)

    @router.get("/api/harness/sessions/{session_id}/jobs")
    def job_list(session_id: str, status: str | None = None) -> JSONResponse:
        denied = check(session_id, "read")
        if denied is not None:
            return denied
        assert control is not None
        try:
            return JSONResponse(control.list_view(session_id, status))
        except Exception as error:
            return failure(error)

    @router.get("/api/harness/sessions/{session_id}/jobs/{job_id}")
    def job_detail(session_id: str, job_id: str) -> JSONResponse:
        denied = check(session_id, "read")
        if denied is not None:
            return denied
        assert control is not None
        try:
            return JSONResponse(control.detail(session_id, job_id))
        except Exception as error:
            return failure(error)

    @router.get("/api/harness/sessions/{session_id}/jobs/{job_id}/output")
    def job_output(
        session_id: str, job_id: str, from_: int = Query(0, alias="from")
    ) -> JSONResponse:
        denied = check(session_id, "read")
        if denied is not None:
            return denied
        assert control is not None
        try:
            return JSONResponse(control.output(session_id, job_id, from_))
        except Exception as error:
            return failure(error)

    @router.post("/api/harness/sessions/{session_id}/jobs/{job_id}/kill")
    def job_kill(session_id: str, job_id: str) -> JSONResponse:
        denied = check(session_id, "write")
        if denied is not None:
            return denied
        assert control is not None
        try:
            return JSONResponse(control.kill(session_id, job_id))
        except Exception as error:
            return failure(error)


__all__ = ["JobControlService", "KILL_REASON", "register_job_routes"]
