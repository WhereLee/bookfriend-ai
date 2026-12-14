from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bookfriend.harness.knowledge.probe import ProbeAnswer
from bookfriend.knowledge import (
    KnowledgeStore,
    PriorStore,
    PriorVersion,
    ProbeCase,
)
from bookfriend.library import BookRecord
from bookfriend.prior_selection import PriorSelectionRunner, _citation_count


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


def make_prior(store: PriorStore, prior_id: str) -> PriorVersion:
    return store.create(
        PriorVersion(
            id=prior_id,
            book_id="book-1",
            content="这是一本以江湖规矩和师承关系为骨架的武侠小说。",
        )
    )


def make_probe(
    store: Any,
    probe_id: str,
    question: str,
    *,
    expect: dict[str, Any],
    holdout: bool = False,
) -> None:
    store.create(
        ProbeCase(
            id=probe_id,
            book_id="book-1",
            question=question,
            kind="holdout" if holdout else "real",
            expect=expect,
            holdout=holdout,
        )
    )


class FakeAgent:
    def __init__(self, prior_id: str, holdout_fail: bool = False):
        self.prior_id = prior_id
        self.holdout_fail = holdout_fail

    def run_question(self, question: str) -> ProbeAnswer:
        holdout = "王重阳" in question
        if self.prior_id == "p_good":
            if holdout and self.holdout_fail:
                answer = "一阳指"
            else:
                answer = "一灯用一阳指" if not holdout else "先天功"
            trace = [
                {
                    "tool": "read_chapter",
                    "args": {"chapter": 1, "start": 1, "end": 2},
                    "observation": {"chapter": 1, "text": "原文"},
                }
            ]
        elif self.prior_id == "p_bad":
            answer = "不知道"
            trace = []
        else:
            answer = "王重阳用一阳指" if not holdout else "先天功"
            trace = (
                [
                    {
                        "tool": "read_chapter",
                        "args": {"chapter": 1, "start": 1, "end": 2},
                        "observation": {"chapter": 1, "text": "原文"},
                    }
                ]
                if holdout
                else []
            )
        return ProbeAnswer(
            question=question,
            answer=answer,
            status="ok",
            elapsed_ms=100,
            usage={
                "tool_calls": 1 if trace else 0,
                "prompt_tokens": 100,
                "completion_tokens": 20,
            },
            tool_trace=trace,
        )


def setup(
    tmp_path: Path,
    *,
    holdout: bool = False,
    holdout_fail: bool = False,
) -> tuple[BookRecord, PriorSelectionRunner, list[str]]:
    record = make_record(tmp_path)
    knowledge = KnowledgeStore(record.knowledge_root)
    make_prior(knowledge.priors, "p_good")
    make_prior(knowledge.priors, "p_bad")
    make_probe(
        knowledge.probes,
        "probe-1",
        "一灯用什么功夫？",
        expect={"must_include": ["一阳指"], "min_citations": 1},
    )
    make_probe(
        knowledge.probes,
        "probe-2",
        "谁的指法是一阳指？",
        expect={"must_include": ["一灯"], "min_citations": 1},
    )
    if holdout:
        make_probe(
            knowledge.probes,
            "holdout-1",
            "王重阳传授了什么？",
            expect={"must_include": ["先天功"], "min_citations": 1},
            holdout=True,
        )
    calls: list[str] = []

    def factory(prior_text: str, prior_id: str) -> FakeAgent:
        calls.append(prior_id)
        return FakeAgent(prior_id, holdout_fail=holdout_fail)

    return record, PriorSelectionRunner(record, factory), calls


def test_search_hits_do_not_count_as_citations() -> None:
    trace = [
        {
            "tool": "search_text",
            "args": {"pattern": "一阳指"},
            "observation": {
                "hits": [
                    {"chapter": 1, "line": 1},
                    {"chapter": 1, "line": 2},
                ]
            },
        },
        {
            "tool": "read_chapter",
            "args": {"chapter": 1, "start": 1},
            "observation": {"chapter": 1, "text": "原文"},
        },
    ]

    assert _citation_count(trace) == 1


def test_selection_promotes_improved_prior(tmp_path: Path) -> None:
    record, runner, calls = setup(tmp_path)

    report = runner.run()

    assert report.status == "promoted"
    assert report.approved is True
    assert report.winner_id == "p_good"
    assert runner.knowledge.priors.active("book-1").id == "p_good"
    assert len(calls) == 3
    assert set(calls) == {"", "p_good", "p_bad"}
    assert (record.knowledge_root / "prior_selection.json").is_file()


def test_selection_rejects_when_no_candidate_improves(tmp_path: Path) -> None:
    record, runner, _ = setup(tmp_path)
    runner.knowledge.priors.archive("p_good")

    report = runner.run()

    assert report.status == "rejected"
    assert report.approved is False
    assert report.winner_id == ""
    assert runner.knowledge.priors.active("book-1") is None


def test_selection_rejects_on_holdout_regression(tmp_path: Path) -> None:
    record, runner, _ = setup(tmp_path, holdout=True, holdout_fail=True)

    report = runner.run()

    assert report.status == "rejected"
    assert report.approved is False
    assert report.holdout_baseline is not None
    assert report.holdout_winner is not None
    assert report.holdout_winner.passed < report.holdout_baseline.passed
    assert runner.knowledge.priors.active("book-1") is None


def test_selection_dry_run_does_not_call_agents(tmp_path: Path) -> None:
    _, runner, calls = setup(tmp_path)

    report = runner.run(dry_run=True)

    assert report.status == "dry_run"
    assert calls == []
    assert report.selection_probes == 2


def test_selection_no_probes(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    knowledge = KnowledgeStore(record.knowledge_root)
    make_prior(knowledge.priors, "p1")
    runner = PriorSelectionRunner(record, lambda prior, prior_id: FakeAgent(prior_id))

    report = runner.run()

    assert report.status == "no_probes"
    assert report.approved is False
