from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bookfriend.harness.knowledge.probe import ProbeAnswer
from bookfriend.evaluation import EvalRunner, _probe_set_hash
from bookfriend.knowledge import KnowledgeStore, PriorVersion, ProbeCase
from bookfriend.library import BookRecord


def make_record(tmp_path: Path) -> BookRecord:
    root = tmp_path / "book-1"
    raw = root / "raw"
    raw.mkdir(parents=True)
    text = "第一章\n一灯用一阳指。\n第二章\n王重阳传先天功。\n"
    (raw / "001_第一章.txt").write_text(text, encoding="utf-8")
    (raw / "manifest.json").write_text(
        json.dumps(
            {
                "sections": [
                    {
                        "seq": 1,
                        "kind": "chapter",
                        "title": "第一章",
                        "file": "001_第一章.txt",
                        "chars": len(text),
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return BookRecord(id="book-1", title="测试书", status="ready").bind(root)


class FakeAgent:
    def __init__(self, good: bool):
        self.good = good

    def run_question(self, question: str) -> ProbeAnswer:
        holdout = "王重阳" in question
        if self.good:
            answer = "先天功" if holdout else "一灯用一阳指"
            tool_trace = [
                {
                    "tool": "read_chapter",
                    "args": {"chapter": 1, "start": 1, "end": 2},
                    "observation": {"chapter": 1, "text": "原文"},
                }
            ]
        else:
            answer = "不知道"
            tool_trace = []
        return ProbeAnswer(
            question=question,
            answer=answer,
            status="ok",
            elapsed_ms=100,
            usage={
                "tool_calls": 1 if tool_trace else 0,
                "prompt_tokens": 100,
                "completion_tokens": 20,
            },
            tool_trace=tool_trace,
        )


def prepare(tmp_path: Path, *, holdout: bool = False) -> BookRecord:
    record = make_record(tmp_path)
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
    if holdout:
        knowledge.probes.create(
            ProbeCase(
                id="holdout-1",
                book_id="book-1",
                question="王重阳传授什么？",
                kind="holdout",
                expect={"must_include": ["先天功"], "min_citations": 1},
                holdout=True,
            )
        )
    return record


def test_probe_set_hash_changes_when_probe_content_changes() -> None:
    first = ProbeCase(
        id="p1",
        book_id="book-1",
        question="一灯用什么功夫？",
        expect={"must_include": ["一阳指"]},
    )
    second = ProbeCase(
        id="p1",
        book_id="book-1",
        question="一灯用什么功夫？",
        expect={"must_include": ["先天功"]},
    )

    assert _probe_set_hash([first]) != _probe_set_hash([second])


def test_eval_passes_with_good_agent(tmp_path: Path) -> None:
    record = prepare(tmp_path, holdout=True)
    runner = EvalRunner(record, lambda prior, prior_id: FakeAgent(True))

    report = runner.run()

    assert report.status == "passed"
    assert report.passed is True
    assert report.passed_count == 2
    assert report.total == 2
    assert report.active_prior_id == "p1"
    assert (record.knowledge_root / "eval_report.json").is_file()


def test_eval_fails_with_bad_agent(tmp_path: Path) -> None:
    record = prepare(tmp_path)
    runner = EvalRunner(record, lambda prior, prior_id: FakeAgent(False))

    report = runner.run()

    assert report.status == "failed"
    assert report.passed is False
    assert report.passed_count == 0


def test_eval_gate_rejects_regression_from_previous_report(
    tmp_path: Path,
) -> None:
    record = prepare(tmp_path)
    good = EvalRunner(record, lambda prior, prior_id: FakeAgent(True))
    first = good.run()
    assert first.passed is True

    bad = EvalRunner(record, lambda prior, prior_id: FakeAgent(False))
    second = bad.run()

    assert second.status == "failed"
    assert second.previous_pass_rate == 1.0
    assert second.delta is not None and second.delta < 0


def test_eval_judge_can_reject_semantic_error(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    knowledge = KnowledgeStore(record.knowledge_root)
    knowledge.probes.create(
        ProbeCase(
            id="probe-judge",
            book_id="book-1",
            question="一灯用什么功夫？",
            expect={
                "must_include": ["一阳指"],
                "judge": "回答必须把一阳指归给一灯，不能归给王重阳。",
            },
        )
    )

    class FakeJudge:
        def judge(self, probe: Any, answer: str) -> tuple[bool, str, dict[str, int]]:
            return False, "归因错误", {"prompt_tokens": 10, "llm_calls": 1}

    runner = EvalRunner(
        record,
        lambda prior, prior_id: FakeAgent(True),
        judge=FakeJudge(),
    )

    report = runner.run()

    assert report.status == "failed"
    assert report.runs[0].passed is False
    assert "judge" in report.runs[0].error
    assert report.usage["llm_calls"] >= 1


def test_eval_without_probes(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    runner = EvalRunner(record, lambda prior, prior_id: FakeAgent(True))

    report = runner.run()

    assert report.status == "no_probes"
    assert report.passed is False
