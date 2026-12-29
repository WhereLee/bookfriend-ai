
from __future__ import annotations

import logging
import math
import os
import threading
import uuid
import weakref
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Any, Callable

from ..session import Session, now_ms
from ..session.payloads import job_registered_data, job_settled_data
from .pump import Pump
from .ring import OutputRing
from .types import (
    ACTIVE_STATUSES,
    JobError,
    JobOutcome,
    JobOutputRead,
    JobRead,
    JobRun,
    JobSpec,
    JobView,
    is_terminal,
)

DEFAULT_MAX_CONCURRENT_PER_OWNER = 10
DEFAULT_MAX_CONCURRENT_TOTAL = 64
DEFAULT_RETAIN_BYTES = 256 * 1024
DEFAULT_SETTLED_RETAIN_BYTES = 16 * 1024

_UNOWNED = object()
_UNSET = object()

log = logging.getLogger("bookfriend.harness.jobs")


def _positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer, got {value!r}")
    return value


class JobHandle:

    def __init__(
        self,
        job_id: str,
        registry: "JobRegistry",
        state: dict[str, Any],
        ring: OutputRing,
    ) -> None:
        self.id = job_id
        self._registry = registry
        self._state = state
        self._ring = ring

    def append(
        self,
        text: str,
        *,
        channel: str | None = None,
        gap_before: bool = False,
    ) -> None:
        self._registry._handle_append(
            self._state, self._ring, text, channel, gap_before
        )

    def update_progress(self, line: str) -> None:
        self._registry._handle_progress(self._state, line)


@dataclass
class _TrackedJob:
    id: str
    kind: str
    label: str
    owner_id: str | None
    owner_agent: Any | None
    session: Session | None
    output_limit_bytes: int | None
    status: str = "running"
    ring: OutputRing = field(default_factory=OutputRing)
    model_cursor: int = 0
    result_delivered: bool = False
    detail: str | None = None
    exit_code: int | None = None
    result: str | None = None
    started_at: int = 0
    finished_at: int | None = None
    kill_reason: str | None = None
    settle_cause: str | None = None
    cancel: Callable[[str | None], None] | None = None
    settled: threading.Event = field(default_factory=threading.Event)
    waiters: set[threading.Event] = field(default_factory=set)
    pump: Pump | None = None
    spill_paths: list[str | None] = field(default_factory=list)
    state: dict[str, Any] = field(default_factory=dict)
    tool_call: dict[str, Any] | None = None
    scope: dict[str, Any] | None = None


class JobRegistry:

    def __init__(
        self,
        *,
        agents: Callable[[str], Any | None] | None = None,
        retain_bytes: int = DEFAULT_RETAIN_BYTES,
        settled_retain_bytes: int = DEFAULT_SETTLED_RETAIN_BYTES,
        max_concurrent_per_owner: int = DEFAULT_MAX_CONCURRENT_PER_OWNER,
        max_concurrent_unowned: Any = _UNSET,
        max_concurrent_total: Any = _UNSET,
    ) -> None:
        self._agents = agents
        self._retain_bytes = _positive_int(retain_bytes, "retain_bytes")
        self._settled_retain_bytes = _positive_int(
            settled_retain_bytes, "settled_retain_bytes"
        )
        self._max_concurrent = _positive_int(
            max_concurrent_per_owner, "max_concurrent_per_owner"
        )
        self._max_unowned = (
            self._max_concurrent
            if max_concurrent_unowned is _UNSET or max_concurrent_unowned is None
            else _positive_int(max_concurrent_unowned, "max_concurrent_unowned")
        )
        if max_concurrent_total is _UNSET:
            raw = os.environ.get("HARNESS_JOB_GLOBAL_LIMIT", "").strip()
            parsed = 0
            if raw:
                try:
                    parsed = int(raw)
                except ValueError:
                    parsed = 0
            max_concurrent_total = (
                parsed if parsed > 0 else DEFAULT_MAX_CONCURRENT_TOTAL
            )
        self._max_total = (
            None
            if max_concurrent_total is None
            else _positive_int(max_concurrent_total, "max_concurrent_total")
        )
        self._lock = threading.RLock()
        self._store: dict[str, _TrackedJob] = {}
        self._listeners: list[Callable[[dict[str, Any], str | None], None]] = []
        self._starting: dict[Any, int] = {}
        self._retired_owners: "weakref.WeakSet[Any]" = weakref.WeakSet()
        self._controllers = 0
        self._disposed = False


    def subscribe(
        self, listener: Callable[[dict[str, Any], str | None], None]
    ) -> Callable[[], None]:
        with self._lock:
            self._listeners.append(listener)

        def remove() -> None:
            with self._lock:
                try:
                    self._listeners.remove(listener)
                except ValueError:
                    pass

        return remove

    def _emit(self, event: dict[str, Any], owner_id: str | None) -> None:
        with self._lock:
            listeners = tuple(self._listeners)
        for listener in listeners:
            try:
                listener(event, owner_id)
            except Exception:
                log.warning("jobs: event listener failed", exc_info=True)

    def attach_controller(self) -> Callable[[], None]:
        with self._lock:
            self._controllers += 1

        def detach() -> None:
            with self._lock:
                self._controllers = max(0, self._controllers - 1)

        return detach


    def start(self, spec: JobSpec) -> str:
        owner_agent, session = self._resolve_job_owner(spec)
        if not isinstance(spec.kind, str) or spec.kind == "":
            raise ValueError("invalid job kind: expected a non-empty string")
        if not isinstance(spec.label, str) or spec.label == "":
            raise ValueError("invalid job label: expected a non-empty string")
        limit = spec.output_limit_bytes
        if limit is not None:
            _positive_int(limit, "outputLimitBytes")

        owner_key: Any = owner_agent if owner_agent is not None else _UNOWNED
        with self._lock:
            if self._disposed:
                raise JobError("job registry is disposed", "JOB_DISPOSED")
            if self._controllers < 1:
                raise JobError(
                    "background jobs unavailable: no job controller attached",
                    "JOB_CONTROLLER_UNAVAILABLE",
                )
            owner_limit = (
                self._max_concurrent
                if owner_agent is not None
                else self._max_unowned
            )
            if (
                self._active_count(owner_agent) + self._starting.get(owner_key, 0)
                >= owner_limit
            ):
                raise JobError(
                    "background job limit reached for this owner "
                    f"(limit: {owner_limit}); use job_kill to stop an "
                    "unneeded job, wait for it to finish, then retry",
                    "JOB_LIMIT_REACHED",
                )
            if self._max_total is not None:
                starting_total = sum(self._starting.values())
                if self._active_total() + starting_total >= self._max_total:
                    raise JobError(
                        "background job global limit reached "
                        f"(limit: {self._max_total}); use job_kill to stop an "
                        "unneeded job, wait for it to finish, then retry",
                        "JOB_LIMIT_REACHED",
                    )
            job_id = ""
            while job_id == "" or job_id in self._store:
                job_id = f"{spec.kind}-{uuid.uuid4().hex[:16]}"
            ring = OutputRing()
            state: dict[str, Any] = {"job": None, "progress": None}
            handle = JobHandle(job_id, self, state, ring)
            self._starting[owner_key] = self._starting.get(owner_key, 0) + 1
        try:
            hooks = spec.run(handle)
            if not isinstance(hooks, JobRun):
                raise TypeError("JobSpec.run must return a JobRun")
        except BaseException:
            self._release_start(owner_key)
            raise
        commit_error: JobError | None = None
        with self._lock:
            try:
                if self._disposed:
                    commit_error = JobError(
                        "job registry is disposed", "JOB_DISPOSED"
                    )
                elif owner_agent is not None and owner_agent in self._retired_owners:
                    commit_error = JobError(
                        f'session "{spec.owner}" agent was disposed; '
                        "background job owner must be live",
                        "JOB_OWNER_NOT_LIVE",
                    )
                else:
                    job = self._commit_job(
                        job_id=job_id,
                        spec=spec,
                        owner_agent=owner_agent,
                        session=session,
                        ring=ring,
                        state=state,
                        hooks=hooks,
                        limit=limit,
                    )
                    registered = self._view(job)
            finally:
                self._release_start(owner_key)
        if commit_error is not None:
            try:
                hooks.cancel("registry disposed")
            except Exception:
                log.warning("jobs: cancel after failed commit raised", exc_info=True)
            raise commit_error
        self._emit({"type": "registered", "job": registered.to_dict()}, job.owner_id)
        if spec.output:
            job.pump = Pump(
                spec.output,
                is_closed=job.settled.is_set,
                append=lambda text, channel, gap: self._append_ring(
                    job, text, channel, gap, writer="pump"
                ),
                spill=lambda index, path: self._spill(job, index, path),
                logger=log,
            )
            job.pump.start()

        hooks.done.add_done_callback(self._job_done_callback(job, job_id))
        return job_id

    def _resolve_job_owner(self, spec: JobSpec) -> tuple[Any | None, Session | None]:
        owner_agent: Any | None = None
        session: Session | None = None
        if spec.owner is not None:
            if self._agents is None:
                raise JobError(
                    "background job ownership requires the agent registry",
                    "JOB_OWNER_REGISTRY_UNAVAILABLE",
                )
            owner_agent = self._agents(spec.owner)
            if owner_agent is None:
                raise JobError(
                    f'session "{spec.owner}" has no live agent '
                    "(background job owner must be live)",
                    "JOB_OWNER_NOT_LIVE",
                )
            session = owner_agent.session
        return owner_agent, session

    def _job_done_callback(self, job: Any, job_id: str) -> Callable[[Any], None]:
        def _on_done(future: "Future[JobOutcome]") -> None:
            try:
                outcome = future.result()
                if not isinstance(outcome, JobOutcome):
                    raise TypeError("producer done must resolve to a JobOutcome")
                producer_reported = True
            except Exception as error:
                log.warning(
                    "jobs: job %s producer done failed "
                    "(producer contract violation): %s",
                    job_id,
                    error,
                )
                outcome = JobOutcome(status="failed", detail=str(error))
                producer_reported = False
            if job.pump is not None:
                job.pump.stop()
                job.pump.join()
            self._settle(job, outcome, job.settle_cause or "producer", producer_reported)
        return _on_done

    def list(
        self, caller: str | None = None, *, status: str | None = None
    ) -> list[JobView]:
        with self._lock:
            return [
                self._view(job)
                for job in self._store.values()
                if (job.owner_id is None or job.owner_id == caller)
                and (status is None or job.status == status)
            ]

    def get(self, job_id: str, caller: str | None = None) -> JobView:
        with self._lock:
            return self._view(self._expect(job_id, caller))

    def result(self, job_id: str, caller: str | None = None) -> str | None:

        with self._lock:
            return self._expect(job_id, caller).result

    def read(self, job_id: str, caller: str | None = None) -> JobRead:
        with self._lock:
            job = self._expect(job_id, caller)
            chunks, lossy = job.ring.read_from(job.model_cursor)
            job.model_cursor = job.ring.total
            result = (
                job.result
                if is_terminal(job.status) and not job.result_delivered
                else None
            )
            if result is not None:
                job.result_delivered = True
            if is_terminal(job.status):
                job.ring.trim(self._settled_retain_bytes)
            return JobRead(
                chunks=chunks,
                lossy=lossy,
                result=result,
                job=self._view(job),
            )

    def read_at(
        self, job_id: str, from_byte: int, caller: str | None = None
    ) -> JobOutputRead:
        if (
            isinstance(from_byte, bool)
            or not isinstance(from_byte, int)
            or from_byte < 0
        ):
            raise ValueError(
                "invalid output read offset: expected a non-negative integer, "
                f"got {from_byte!r}"
            )
        with self._lock:
            job = self._expect(job_id, caller)
            chunks, lossy = job.ring.read_from(from_byte)
            return JobOutputRead(
                chunks=chunks, next_offset=job.ring.total, lossy=lossy
            )


    def kill(
        self, job_id: str, caller: str | None = None, reason: str | None = None
    ) -> str:
        with self._lock:
            job = self._expect(job_id, caller)
            if is_terminal(job.status):
                return "already-finished"
            cancel = job.cancel
        if cancel is not None:
            cancel(reason)
        with self._lock:
            if is_terminal(job.status):
                return "already-finished"
            job.status = "stopping"
            if reason is not None:
                job.kill_reason = reason
            job.settle_cause = "kill"
            view = self._view(job)
            self._emit({"type": "stopping", "job": view.to_dict()}, job.owner_id)
        return "requested"

    def wait(
        self,
        job_id: str,
        timeout_ms: float,
        caller: str | None = None,
        cancel: Any | None = None,
    ) -> JobView:
        if (
            isinstance(timeout_ms, bool)
            or not isinstance(timeout_ms, (int, float))
            or not math.isfinite(timeout_ms)
            or timeout_ms <= 0
        ):
            raise ValueError(
                "invalid wait timeout: expected a positive number of "
                f"milliseconds, got {timeout_ms!r}"
            )
        waiter = threading.Event()
        with self._lock:
            job = self._expect(job_id, caller)
            if is_terminal(job.status):
                return self._view(job)
            job.waiters.add(waiter)
        remove_callback: Callable[[], None] | None = None
        try:
            if cancel is not None:
                if cancel.cancelled:
                    raise JobError("wait aborted", "ABORTED", name="AbortError")
                remove_callback = cancel.add_callback(waiter.set)
            waiter.wait(timeout_ms / 1000.0)
            if cancel is not None and cancel.cancelled:
                raise JobError("wait aborted", "ABORTED", name="AbortError")
        finally:
            with self._lock:
                job.waiters.discard(waiter)
            if remove_callback is not None:
                remove_callback()
        with self._lock:
            return self._view(job)

    def remove(self, job_id: str, caller: str | None = None) -> None:
        with self._lock:
            job = self._expect(job_id, caller)
            if not is_terminal(job.status):
                raise ValueError(
                    f"job {job_id} is still {job.status}; kill it and wait for "
                    "settlement before removing it"
                )
            self._drop([job])


    def dispose_owner(self, agent: Any) -> None:
        with self._lock:
            self._retired_owners.add(agent)
            owned = [job for job in self._store.values() if job.owner_agent is agent]
        self._cancel_for_teardown(owned, "owner disposed")
        for job in owned:
            job.settled.wait()
        with self._lock:
            self._drop(owned)

    def dispose_all(self) -> None:
        with self._lock:
            self._disposed = True
            jobs = list(self._store.values())
        self._cancel_for_teardown(jobs, "jobs service disposed")
        for job in jobs:
            job.settled.wait()
        with self._lock:
            self._drop(jobs)
            self._listeners.clear()


    def recover(self, session: Session) -> int:

        registered: dict[str, dict[str, Any]] = {}
        settled: set[str] = set()
        for event in session.events:
            if event.seq < session.inherited_event_count:
                continue
            if event.type == "job/registered":
                job_id = event.data.get("jobId")
                if isinstance(job_id, str) and job_id:
                    registered[job_id] = dict(event.data)
            elif event.type == "job/settled":
                job_id = event.data.get("jobId")
                if isinstance(job_id, str):
                    settled.add(job_id)
        marked = 0
        for job_id, data in registered.items():
            if job_id in settled:
                continue
            try:
                session.append(
                    "job/settled",
                    job_settled_data(
                        data,
                        finished_at=now_ms(),
                        status="failed",
                        cause="teardown",
                        producer_reported=False,
                        detail="orphaned: no live job after restart",
                    ),
                )
                marked += 1
            except Exception as error:
                log.warning("jobs: failed to record orphan settlement: %s", error)
        if marked:
            try:
                session.flush()
            except Exception as error:
                log.warning("jobs: failed to flush orphan settlements: %s", error)
        return marked


    def _release_start(self, owner_key: Any) -> None:
        with self._lock:
            remaining = self._starting.get(owner_key, 0) - 1
            if remaining > 0:
                self._starting[owner_key] = remaining
            else:
                self._starting.pop(owner_key, None)

    def _commit_job(
        self,
        *,
        job_id: str,
        spec: JobSpec,
        owner_agent: Any | None,
        session: Session | None,
        ring: OutputRing,
        state: dict[str, Any],
        hooks: JobRun,
        limit: int | None,
    ) -> _TrackedJob:
        job = _TrackedJob(
            id=job_id,
            kind=spec.kind,
            label=spec.label,
            owner_id=spec.owner,
            owner_agent=owner_agent,
            session=session,
            output_limit_bytes=limit,
            ring=ring,
            started_at=now_ms(),
            cancel=hooks.cancel,
            state=state,
            tool_call=dict(spec.tool_call) if spec.tool_call is not None else None,
            scope=dict(spec.scope) if spec.scope is not None else None,
        )
        state["job"] = job
        self._store[job_id] = job
        self._record(job)
        return job

    def _active_count(self, owner_agent: Any | None) -> int:
        return sum(
            1
            for job in self._store.values()
            if job.owner_agent is owner_agent and job.status in ACTIVE_STATUSES
        )

    def _active_total(self) -> int:
        return sum(
            1
            for job in self._store.values()
            if job.status in ACTIVE_STATUSES
        )

    def capacity(self) -> dict[str, Any]:
        with self._lock:
            return {
                "active": self._active_total(),
                "limit": self._max_total,
                "perOwnerLimit": self._max_concurrent,
                "unownedLimit": self._max_unowned,
            }

    def _expect(self, job_id: Any, caller: str | None) -> _TrackedJob:
        if not isinstance(job_id, str) or job_id == "":
            raise JobError(
                f"invalid job_id: expected a non-empty string, got {job_id!r}",
                "INVALID_ARGS",
            )
        job = self._store.get(job_id)
        if job is None:
            raise JobError(f"unknown job {job_id}", "JOB_NOT_FOUND")
        if job.owner_id is not None and job.owner_id != caller:
            raise JobError(
                f"job {job.id} belongs to another session", "JOB_FOREIGN_SESSION"
            )
        return job

    def _view(self, job: _TrackedJob) -> JobView:
        spill_paths = tuple(
            dict.fromkeys(path for path in job.spill_paths if path is not None)
        )
        return JobView(
            id=job.id,
            kind=job.kind,
            label=job.label,
            owner=job.owner_id,
            output_limit_bytes=job.output_limit_bytes,
            status=job.status,
            progress=job.state.get("progress"),
            detail=job.detail,
            exit_code=job.exit_code,
            started_at=job.started_at,
            finished_at=job.finished_at,
            output_total=job.ring.total,
            output_earliest=job.ring.earliest,
            scope=dict(job.scope) if job.scope is not None else None,
            spill_paths=spill_paths,
        )

    def _record(
        self, job: _TrackedJob, settlement: dict[str, Any] | None = None
    ) -> None:
        session = job.session
        if session is None:
            return
        data = job_registered_data(
            job_id=job.id,
            owner=job.owner_id,
            kind=job.kind,
            label=job.label,
            started_at=job.started_at,
            tool_call=job.tool_call,
            scope=job.scope,
        )
        try:
            if settlement is None:
                session.append("job/registered", data)
            else:
                session.append(
                    "job/settled",
                    job_settled_data(
                        data,
                        finished_at=settlement["finishedAt"],
                        status=settlement["status"],
                        cause=settlement["cause"],
                        producer_reported=settlement["producerReported"],
                        detail=settlement.get("detail"),
                        extra={
                            key: value
                            for key, value in settlement.items()
                            if key
                            not in {
                                "finishedAt",
                                "status",
                                "cause",
                                "producerReported",
                                "detail",
                            }
                        },
                    ),
                )
            session.flush()
        except Exception as error:
            log.warning(
                "jobs: failed to record lifecycle for %s: %s", job.id, error
            )

    def _handle_append(
        self,
        state: dict[str, Any],
        ring: OutputRing,
        text: str,
        channel: str | None,
        gap_before: bool,
    ) -> None:
        self._append_ring(
            state.get("job"),
            text,
            channel,
            gap_before,
            writer="producer",
            state=state,
            ring=ring,
        )

    def _append_ring(
        self,
        job: _TrackedJob | None,
        text: str,
        channel: str | None,
        gap_before: bool,
        *,
        writer: str,
        state: dict[str, Any] | None = None,
        ring: OutputRing | None = None,
    ) -> None:
        with self._lock:
            target_ring = ring if ring is not None else job.ring
            target_job = job if job is not None else (state or {}).get("job")
            if target_job is not None and is_terminal(target_job.status):
                if writer == "producer":
                    log.warning(
                        "jobs: append to settled job %s dropped", target_job.id
                    )
                return
            if not target_ring.append(
                text, channel=channel, gap_before=gap_before, cap=self._retain_bytes
            ):
                return
            if target_job is not None:
                self._emit(
                    {
                        "type": "output",
                        "id": target_job.id,
                        "owner": target_job.owner_id,
                        "total": target_ring.total,
                    },
                    target_job.owner_id,
                )

    def _handle_progress(self, state: dict[str, Any], line: str) -> None:
        with self._lock:
            job = state.get("job")
            if job is not None and is_terminal(job.status):
                log.warning("jobs: progress update on settled job %s dropped", job.id)
                return
            state["progress"] = line
            if job is not None:
                self._emit(
                    {"type": "progress", "job": self._view(job).to_dict()},
                    job.owner_id,
                )

    def _spill(self, job: _TrackedJob, index: int, path: str | None) -> None:
        with self._lock:
            while len(job.spill_paths) <= index:
                job.spill_paths.append(None)
            job.spill_paths[index] = path

    def _settle(
        self,
        job: _TrackedJob,
        outcome: JobOutcome,
        cause: str,
        producer_reported: bool,
    ) -> None:
        with self._lock:
            if is_terminal(job.status):
                return
            status = outcome.status if is_terminal(outcome.status) else "failed"
            detail = outcome.detail
            if status != outcome.status:
                detail = f"invalid producer outcome status: {outcome.status!r}"
            job.status = status
            if status == "killed" and job.kill_reason is not None:
                job.detail = (
                    f"{detail}; {job.kill_reason}" if detail else job.kill_reason
                )
            elif detail is not None:
                job.detail = detail
            job.exit_code = outcome.exit_code
            job.result = outcome.result
            job.finished_at = now_ms()
            job.state["progress"] = None
            settlement: dict[str, Any] = {
                "finishedAt": job.finished_at,
                "status": status,
                "cause": cause,
                "producerReported": bool(producer_reported),
            }
            if job.detail is not None:
                settlement["detail"] = job.detail
            self._record(job, settlement)
            job.ring.trim(
                max(self._settled_retain_bytes, job.ring.total - job.model_cursor)
            )
            waiters = list(job.waiters)
            job.waiters.clear()
            for waiter in waiters:
                waiter.set()
            job.settled.set()
            view = self._view(job)
            awaited = bool(waiters)
        if job.pump is not None:
            job.pump.stop()
        self._emit(
            {"type": "settled", "job": view.to_dict(), "cause": cause, "awaited": awaited},
            job.owner_id,
        )
        self._emit(
            {
                "type": "output",
                "id": job.id,
                "owner": job.owner_id,
                "total": view.output_total,
            },
            job.owner_id,
        )

    def _cancel_for_teardown(
        self, jobs: list[_TrackedJob], reason: str
    ) -> None:
        for job in jobs:
            with self._lock:
                if is_terminal(job.status):
                    continue
                job.settle_cause = "teardown"
                cancel = job.cancel
            try:
                if cancel is not None:
                    cancel(reason)
                with self._lock:
                    if not is_terminal(job.status):
                        job.status = "stopping"
                        self._emit(
                            {"type": "stopping", "job": self._view(job).to_dict()},
                            job.owner_id,
                        )
            except Exception as error:
                log.warning(
                    "jobs: cancel failed for %s during teardown: %s", job.id, error
                )
                self._settle(
                    job,
                    JobOutcome(status="failed", detail=f"cancel failed: {error}"),
                    "teardown",
                    False,
                )

    def _drop(self, jobs: list[_TrackedJob]) -> None:
        for job in jobs:
            self._store.pop(job.id, None)
            view = self._view(job)
            self._emit({"type": "removed", "job": view.to_dict()}, job.owner_id)


__all__ = [
    "DEFAULT_MAX_CONCURRENT_PER_OWNER",
    "DEFAULT_MAX_CONCURRENT_TOTAL",
    "DEFAULT_RETAIN_BYTES",
    "DEFAULT_SETTLED_RETAIN_BYTES",
    "JobHandle",
    "JobRegistry",
]
