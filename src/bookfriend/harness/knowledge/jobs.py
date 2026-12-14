
from __future__ import annotations

import json
import logging
import threading
from collections import OrderedDict
from concurrent.futures import Future
from datetime import datetime, timezone
from typing import Any, Callable

from bookfriend.harness.jobs import (
    TERMINAL_STATUSES,
    JobError,
    JobOutcome,
    JobRegistry,
    JobRun,
    JobSpec,
)

log = logging.getLogger(__name__)


class KnowledgeJobError(Exception):
    pass


def _iso(ms: int | None) -> str:
    if ms is None:
        return ""
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


class KnowledgeJobs:

    def __init__(self, registry: JobRegistry, *, retain: int = 50) -> None:
        self.registry = registry
        self.retain = max(1, int(retain))
        self._lock = threading.Lock()
        self._order: OrderedDict[str, None] = OrderedDict()

    def submit(
        self,
        *,
        kind: str,
        book_id: str,
        label: str,
        work: Callable[[], dict[str, Any]],
    ) -> str:
        done: Future = Future()

        def producer(_handle: Any) -> JobRun:
            def run() -> None:
                try:
                    result = work()
                    done.set_result(
                        JobOutcome(
                            status="completed",
                            result=json.dumps(result, ensure_ascii=False),
                        )
                    )
                except Exception as error:
                    if isinstance(error, KnowledgeJobError):
                        detail = str(error)
                    else:
                        log.exception("knowledge job failed: %s", kind)
                        detail = f"{type(error).__name__}: {error}"
                    done.set_result(
                        JobOutcome(status="failed", detail=detail[:300])
                    )

            thread = threading.Thread(
                target=run, name=f"knowledge-{kind}", daemon=True
            )
            thread.start()
            return JobRun(done=done, cancel=lambda _reason: None)

        spec = JobSpec(
            kind=kind,
            label=label,
            scope={"bookId": book_id},
            run=producer,
        )
        job_id = self.registry.start(spec)
        with self._lock:
            self._order[job_id] = None
        self._prune(skip=job_id)
        return job_id

    def poll(self, book_id: str, job_id: str) -> dict[str, Any]:
        view = self.registry.get(job_id)
        scope = view.scope or {}
        if scope.get("bookId") != book_id:
            raise KeyError(job_id)
        status = {
            "completed": "succeeded",
            "failed": "failed",
            "killed": "failed",
        }.get(view.status, "running")
        result: dict[str, Any] | None = None
        if view.status == "completed":
            raw = self.registry.result(job_id)
            if raw:
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict):
                    result = parsed
        error = view.detail if view.status in {"failed", "killed"} else ""
        return {
            "job_id": view.id,
            "book_id": book_id,
            "kind": view.kind,
            "status": status,
            "result": result,
            "error": error or "",
            "created_at": _iso(view.started_at),
            "finished_at": _iso(view.finished_at),
        }

    def _prune(self, *, skip: str | None = None) -> None:
        with self._lock:
            overflow = len(self._order) - self.retain
            if overflow <= 0:
                return
            missing: list[str] = []
            settled: list[tuple[int, str]] = []
            for job_id in self._order:
                if job_id == skip:
                    continue
                try:
                    view = self.registry.get(job_id)
                except JobError:
                    missing.append(job_id)
                    continue
                if view.status in TERMINAL_STATUSES:
                    settled.append((view.started_at or 0, job_id))
            settled.sort(key=lambda item: item[0])
            drop = missing + [
                job_id
                for _, job_id in settled[: max(0, overflow - len(missing))]
            ]
            for job_id in drop:
                try:
                    self.registry.remove(job_id)
                except JobError:
                    self._order.pop(job_id, None)
                except ValueError:
                    self._order.pop(job_id, None)
                    log.warning(
                        "knowledge jobs: cannot prune %s yet; dequeued from "
                        "retention accounting",
                        job_id,
                    )
                else:
                    self._order.pop(job_id, None)


__all__ = ["KnowledgeJobError", "KnowledgeJobs"]
