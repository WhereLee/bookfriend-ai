
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

from bookfriend.evaluation import EvalRunner
from bookfriend.harness.jobs import JobRegistry
from bookfriend.harness.knowledge import KnowledgeJobs
from bookfriend.harness.knowledge.probe import ProbeAnswer
from bookfriend.knowledge import KnowledgeStore, PriorVersion, ProbeCase
from bookfriend.library import BookRecord


class FakeAgent:
    def run_question(self, question: str) -> ProbeAnswer:
        return ProbeAnswer(
            question=question,
            answer="一灯用一阳指。",
            status="ok",
            elapsed_ms=1,
            usage={
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "reasoning_tokens": 0,
                "cached_tokens": 0,
                "cache_miss_tokens": 1,
                "llm_calls": 1,
                "tool_calls": 1,
                "web_calls": 0,
            },
            tool_trace=[
                {
                    "tool": "read_chapter",
                    "args": {"chapter": 1, "start": 1, "end": 2},
                    "observation": {"text": "一灯用一阳指。"},
                }
            ],
        )


def prepare(root: Path) -> BookRecord:
    record = BookRecord(id="book-1", title="测试书").bind(root / "book-1")
    record.root.mkdir(parents=True)
    knowledge = KnowledgeStore(record.knowledge_root)
    knowledge.priors.create(
        PriorVersion(
            id="p1",
            book_id="book-1",
            content="这是一本武侠小说。",
        )
    )
    knowledge.priors.promote("p1")
    knowledge.probes.create(
        ProbeCase(
            id="probe-1",
            book_id="book-1",
            question="一灯用什么功夫？",
            expect={"must_include": ["一阳指"], "min_citations": 1},
        )
    )
    return record


def run_as_job(work: Callable[[], dict]) -> dict:
    registry = JobRegistry(max_concurrent_per_owner=2)
    detach = registry.attach_controller()
    jobs = KnowledgeJobs(registry)
    try:
        job_id = jobs.submit(
            kind="eval",
            book_id="book-1",
            label="评测",
            work=work,
        )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            current = jobs.poll("book-1", job_id)
            if current["status"] != "running":
                return current
            time.sleep(0.01)
        raise AssertionError("job did not settle")
    finally:
        detach()
        registry.dispose_all()


def stable(payload: dict[str, Any]) -> dict[str, Any]:
    data = dict(payload)
    data.pop("created_at", None)
    return data


def test_sync_and_async_eval_reports_share_structure(tmp_path: Path) -> None:
    def evaluate(root: Path) -> dict:
        record = prepare(root)
        return EvalRunner(record, lambda prior, prior_id: FakeAgent()).run().to_dict()

    sync_payload = evaluate(tmp_path / "sync")
    async_job = run_as_job(lambda: evaluate(tmp_path / "async"))

    assert async_job["status"] == "succeeded"
    async_payload = async_job["result"]
    assert set(async_payload) == set(sync_payload)
    assert stable(async_payload) == stable(sync_payload)
    assert async_payload["status"] in {"passed", "insufficient"}
