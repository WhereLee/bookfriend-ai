
from __future__ import annotations

import logging
import time

import pytest

from bookfriend.harness.jobs import (
    JobError,
    JobOutcome,
    JobRegistry,
    JobRun,
    JobSpec,
)
from bookfriend.harness.knowledge import KnowledgeJobError, KnowledgeJobs


def make_jobs(owner_limit: int = 2) -> tuple[JobRegistry, KnowledgeJobs, object]:
    registry = JobRegistry(max_concurrent_per_owner=owner_limit)
    detach = registry.attach_controller()
    return registry, KnowledgeJobs(registry), detach


def wait_settled(
    jobs: KnowledgeJobs,
    book_id: str,
    job_id: str,
    timeout: float = 5.0,
) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = jobs.poll(book_id, job_id)
        if payload["status"] != "running":
            return payload
        time.sleep(0.01)
    raise AssertionError(f"job {job_id} did not settle")


def test_submit_requires_attached_controller() -> None:
    registry = JobRegistry()
    jobs = KnowledgeJobs(registry)
    with pytest.raises(JobError) as caught:
        jobs.submit(
            kind="evaluation",
            book_id="book-1",
            label="评测",
            work=lambda: {},
        )
    assert caught.value.code == "JOB_CONTROLLER_UNAVAILABLE"
    registry.dispose_all()


def test_completed_job_maps_to_legacy_payload() -> None:
    registry, jobs, detach = make_jobs()
    try:
        job_id = jobs.submit(
            kind="evaluation",
            book_id="book-1",
            label="评测",
            work=lambda: {"passed": 3, "total": 4},
        )
        payload = wait_settled(jobs, "book-1", job_id)
        assert payload["status"] == "succeeded"
        assert payload["job_id"] == job_id
        assert payload["book_id"] == "book-1"
        assert payload["kind"] == "evaluation"
        assert set(payload) == {
            "job_id",
            "book_id",
            "kind",
            "status",
            "result",
            "error",
            "created_at",
            "finished_at",
        }
        assert payload["result"] == {"passed": 3, "total": 4}
        assert payload["error"] == ""
        assert payload["created_at"]
        assert payload["finished_at"]

        view = registry.get(job_id)
        assert view.scope == {"bookId": "book-1"}
        raw = registry.result(job_id)
        assert raw == '{"passed": 3, "total": 4}'
        assert registry.result(job_id) == raw

        with pytest.raises(KeyError):
            jobs.poll("book-2", job_id)
    finally:
        detach()
        registry.dispose_all()


def test_knowledge_job_error_detail_is_user_facing() -> None:
    registry, jobs, detach = make_jobs()

    def boom() -> dict:
        raise KnowledgeJobError("原文文本缺失，无法评测")

    try:
        job_id = jobs.submit(
            kind="evaluation",
            book_id="book-1",
            label="评测",
            work=boom,
        )
        payload = wait_settled(jobs, "book-1", job_id)
        assert payload["status"] == "failed"
        assert payload["result"] is None
        assert payload["error"] == "原文文本缺失，无法评测"
    finally:
        detach()
        registry.dispose_all()


def test_unexpected_error_detail_is_typed_and_truncated() -> None:
    registry, jobs, detach = make_jobs()

    def crash() -> dict:
        raise RuntimeError("x" * 400)

    try:
        job_id = jobs.submit(
            kind="selection",
            book_id="book-1",
            label="先验选择",
            work=crash,
        )
        payload = wait_settled(jobs, "book-1", job_id)
        assert payload["status"] == "failed"
        assert payload["error"].startswith("RuntimeError: ")
        assert len(payload["error"]) == 300
    finally:
        detach()
        registry.dispose_all()


def test_job_limit_keeps_legacy_detail_path() -> None:
    registry, jobs, detach = make_jobs(owner_limit=1)
    gate = time.monotonic() + 2.0
    try:
        first = jobs.submit(
            kind="evaluation",
            book_id="book-1",
            label="评测一",
            work=lambda: _sleep_until(gate),
        )
        with pytest.raises(JobError) as caught:
            jobs.submit(
                kind="evaluation",
                book_id="book-1",
                label="评测二",
                work=lambda: {},
            )
        assert caught.value.code == "JOB_LIMIT_REACHED"
        payload = wait_settled(jobs, "book-1", first)
        assert payload["status"] == "succeeded"
    finally:
        detach()
        registry.dispose_all()


def _sleep_until(deadline: float) -> dict:
    while time.monotonic() < deadline:
        time.sleep(0.01)
    return {"ok": True}


def _noop_producer(_handle) -> JobRun:
    from concurrent.futures import Future

    done: Future = Future()
    done.set_result(JobOutcome(status="completed", result="{}"))
    return JobRun(done=done, cancel=lambda _reason: None)


def wait_status(registry: JobRegistry, job_id: str, timeout: float = 5.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = registry.get(job_id).status
        if status in {"completed", "failed", "killed"}:
            return status
        time.sleep(0.01)
    raise AssertionError(f"job {job_id} did not settle")


def test_scope_serializes_only_when_present() -> None:
    registry, jobs, detach = make_jobs()
    try:
        scoped = jobs.submit(
            kind="evaluation",
            book_id="book-1",
            label="评测",
            work=lambda: {"ok": True},
        )
        wait_settled(jobs, "book-1", scoped)
        view = registry.get(scoped)
        assert view.to_dict()["scope"] == {"bookId": "book-1"}

        plain = registry.start(
            JobSpec(kind="plain", label="plain", run=_noop_producer)
        )
        assert wait_status(registry, plain) == "completed"
        assert "scope" not in registry.get(plain).to_dict()
    finally:
        detach()
        registry.dispose_all()


def test_settled_jobs_are_pruned_to_the_retention_bound() -> None:
    registry = JobRegistry(max_concurrent_per_owner=4)
    detach = registry.attach_controller()
    jobs = KnowledgeJobs(registry, retain=2)
    try:
        ids = []
        for index in range(3):
            job_id = jobs.submit(
                kind="evaluation",
                book_id="book-1",
                label=f"评测 {index}",
                work=lambda: {"index": 0},
            )
            ids.append(job_id)
            wait_settled(jobs, "book-1", job_id)
        with pytest.raises(JobError):
            registry.get(ids[0])
        assert registry.get(ids[1]).status in {"completed", "failed", "killed"}
        assert registry.get(ids[2]).status in {"completed", "failed", "killed"}
    finally:
        detach()
        registry.dispose_all()


def test_prune_keeps_running_jobs_and_counts_them() -> None:
    import threading

    registry = JobRegistry(max_concurrent_per_owner=8)
    detach = registry.attach_controller()
    jobs = KnowledgeJobs(registry, retain=2)
    gate = threading.Event()

    def slow() -> dict:
        gate.wait(timeout=5)
        return {"slow": True}

    try:
        running = jobs.submit(
            kind="evaluation",
            book_id="book-1",
            label="慢任务",
            work=slow,
        )
        settled = []
        for index in range(3):
            job_id = jobs.submit(
                kind="evaluation",
                book_id="book-1",
                label=f"快任务 {index}",
                work=lambda: {"ok": True},
            )
            settled.append(job_id)
            wait_settled(jobs, "book-1", job_id)
        assert registry.get(running).status == "running"
        assert len(jobs._order) <= 3
        with pytest.raises(JobError):
            registry.get(settled[0])
        gate.set()
        assert wait_settled(jobs, "book-1", running)["status"] == "succeeded"
    finally:
        gate.set()
        detach()
        registry.dispose_all()


def test_prune_dequeues_job_that_refuses_removal(monkeypatch, caplog) -> None:
    registry, _jobs, detach = make_jobs()
    jobs = KnowledgeJobs(registry, retain=1)
    original_remove = registry.remove

    def guarded_remove(job_id: str, caller: str | None = None) -> None:
        if job_id == first:
            raise ValueError(f"job {job_id} is still running")
        original_remove(job_id, caller)

    try:
        first = jobs.submit(
            kind="evaluation",
            book_id="book-1",
            label="first",
            work=lambda: {"ok": True},
        )
        wait_settled(jobs, "book-1", first)
        monkeypatch.setattr(registry, "remove", guarded_remove)
        with caplog.at_level(logging.WARNING):
            second = jobs.submit(
                kind="evaluation",
                book_id="book-1",
                label="second",
                work=lambda: {"ok": True},
            )
        wait_settled(jobs, "book-1", second)
        assert first not in jobs._order
        assert list(jobs._order) == [second]
        assert any("cannot prune" in record.message for record in caplog.records)
    finally:
        detach()
        registry.dispose_all()
