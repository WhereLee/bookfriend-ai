from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from novel_harness.config import (
    PROJECT_ROOT,
    get_model,
    get_provider_config,
    load_env,
)
from .harness.llm.compat import make_client

if TYPE_CHECKING:
    from .harness.knowledge.probe import ProbeAgent

from .knowledge import (
    KnowledgeStore,
    PriorVersion,
    ProbeCase,
    write_json_atomic,
)
from .library import BookRecord, Library
from .probe_judge import ProbeJudge

MAX_CANDIDATES = 3


@dataclass
class ProbeRun:
    probe_id: str
    question: str
    condition: str
    prior_id: str
    passed: bool
    status: str
    citations: int
    tool_calls: int
    elapsed_ms: int
    prompt_tokens: int
    answer_excerpt: str
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ConditionScore:
    condition: str
    prior_id: str = ""
    prior_chars: int = 0
    total: int = 0
    passed: int = 0
    pass_rate: float = 0.0
    avg_tool_calls: float = 0.0
    avg_elapsed_ms: float = 0.0
    avg_prompt_tokens: float = 0.0
    runs: list[ProbeRun] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["runs"] = [run.to_dict() for run in self.runs]
        return data


@dataclass
class SelectionReport:
    status: str
    book_id: str
    approved: bool
    winner_id: str
    reason: str
    baseline: ConditionScore | None
    active: ConditionScore | None
    candidates: list[ConditionScore]
    holdout_baseline: ConditionScore | None
    holdout_winner: ConditionScore | None
    selection_probes: int
    holdout_probes: int
    usage: dict[str, int]
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "book_id": self.book_id,
            "approved": self.approved,
            "winner_id": self.winner_id,
            "reason": self.reason,
            "baseline": self.baseline.to_dict() if self.baseline else None,
            "active": self.active.to_dict() if self.active else None,
            "candidates": [item.to_dict() for item in self.candidates],
            "holdout_baseline": (
                self.holdout_baseline.to_dict()
                if self.holdout_baseline
                else None
            ),
            "holdout_winner": (
                self.holdout_winner.to_dict()
                if self.holdout_winner
                else None
            ),
            "selection_probes": self.selection_probes,
            "holdout_probes": self.holdout_probes,
            "usage": self.usage,
            "created_at": self.created_at,
        }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clip(text: Any, limit: int) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)] + "…"


def _stable_probe_id(book_id: str, question: str) -> str:
    digest = hashlib.sha1(
        f"{book_id}\x1f{question}".encode("utf-8")
    ).hexdigest()[:12]
    return f"probe_{digest}"


def _expect_configured(probe: ProbeCase) -> bool:
    expect = probe.expect if isinstance(probe.expect, dict) else {}
    if expect.get("must_include") or expect.get("must_exclude"):
        return True
    if expect.get("judge"):
        return True
    return int(expect.get("min_citations", 0) or 0) > 0


def _citation_count(tool_trace: list[dict[str, Any]]) -> int:

    return sum(
        1
        for item in tool_trace
        if isinstance(item, dict) and item.get("tool") == "read_chapter"
    )


def _check_probe(probe: ProbeCase, result: Any) -> tuple[bool, str]:
    if getattr(result, "status", "") != "ok":
        return False, f"status={getattr(result, 'status', '')}"
    answer = str(getattr(result, "answer", "") or "")
    if not answer.strip():
        return False, "回答为空"
    expect = probe.expect if isinstance(probe.expect, dict) else {}
    includes = expect.get("must_include")
    if isinstance(includes, list):
        for value in includes:
            text = str(value or "")
            if text and text.lower() not in answer.lower():
                return False, f"缺少必须内容：{text}"
    excludes = expect.get("must_exclude")
    if isinstance(excludes, list):
        for value in excludes:
            text = str(value or "")
            if text and text.lower() in answer.lower():
                return False, f"出现禁止内容：{text}"
    min_citations = int(expect.get("min_citations", 0) or 0)
    if min_citations > 0:
        citations = _citation_count(getattr(result, "tool_trace", []) or [])
        if citations < min_citations:
            return False, f"引用不足：{citations} < {min_citations}"
    return True, ""


def _usage_add(total: dict[str, int], value: dict[str, Any] | None) -> None:
    for key, item in (value or {}).items():
        try:
            total[key] = total.get(key, 0) + int(item)
        except (TypeError, ValueError):
            continue


def _score_condition(
    condition: str,
    prior_id: str,
    prior_chars: int,
    runs: list[ProbeRun],
) -> ConditionScore:
    total = len(runs)
    passed = sum(1 for run in runs if run.passed)
    score = ConditionScore(
        condition=condition,
        prior_id=prior_id,
        prior_chars=prior_chars,
        total=total,
        passed=passed,
        pass_rate=(passed / total) if total else 0.0,
        runs=runs,
    )
    if total:
        score.avg_tool_calls = sum(run.tool_calls for run in runs) / total
        score.avg_elapsed_ms = sum(run.elapsed_ms for run in runs) / total
        score.avg_prompt_tokens = (
            sum(run.prompt_tokens for run in runs) / total
        )
    return score


class PriorSelectionRunner:
    def __init__(
        self,
        record: BookRecord,
        agent_factory: Callable[[str, str], ProbeAgent],
        *,
        judge: Any | None = None,
    ):
        self.record = record
        self.agent_factory = agent_factory
        self.judge = judge
        self.knowledge = KnowledgeStore(record.knowledge_root)
        self.report_path = record.knowledge_root / "prior_selection.json"

    def _run_condition(
        self,
        condition: str,
        prior: PriorVersion | None,
        probes: list[ProbeCase],
        usage: dict[str, int],
    ) -> ConditionScore:
        prior_text = prior.content if prior else ""
        prior_id = prior.id if prior else ""
        agent = self.agent_factory(prior_text, prior_id)
        runs: list[ProbeRun] = []
        for probe in probes:
            try:
                result = agent.run_question(probe.question)
                passed, reason = _check_probe(probe, result)
                run_usage = dict(getattr(result, "usage", {}) or {})
                if (
                    passed
                    and self.judge is not None
                    and isinstance(probe.expect, dict)
                    and probe.expect.get("judge")
                ):
                    judge_passed, judge_reason, judge_usage = self.judge.judge(
                        probe,
                        str(getattr(result, "answer", "") or ""),
                    )
                    for key, value in judge_usage.items():
                        run_usage[key] = int(run_usage.get(key, 0)) + int(value)
                    if not judge_passed:
                        passed = False
                        reason = f"judge: {judge_reason}"
                _usage_add(usage, run_usage)
                runs.append(
                    ProbeRun(
                        probe_id=probe.id,
                        question=probe.question,
                        condition=condition,
                        prior_id=prior_id,
                        passed=passed,
                        status=str(getattr(result, "status", "")),
                        citations=_citation_count(
                            getattr(result, "tool_trace", []) or []
                        ),
                        tool_calls=int(run_usage.get("tool_calls", 0) or 0),
                        elapsed_ms=int(
                            getattr(result, "elapsed_ms", 0) or 0
                        ),
                        prompt_tokens=int(
                            run_usage.get("prompt_tokens", 0) or 0
                        ),
                        answer_excerpt=_clip(
                            getattr(result, "answer", ""),
                            300,
                        ),
                        error=reason,
                    )
                )
            except Exception as exc:
                runs.append(
                    ProbeRun(
                        probe_id=probe.id,
                        question=probe.question,
                        condition=condition,
                        prior_id=prior_id,
                        passed=False,
                        status="error",
                        citations=0,
                        tool_calls=0,
                        elapsed_ms=0,
                        prompt_tokens=0,
                        answer_excerpt="",
                        error=f"{type(exc).__name__}: {exc}"[:300],
                    )
                )
        return _score_condition(
            condition,
            prior_id,
            len(prior_text),
            runs,
        )

    @staticmethod
    def _fitness(score: ConditionScore) -> tuple[int, float, float, float]:
        return (
            score.passed,
            -score.avg_tool_calls,
            -score.avg_elapsed_ms,
            -float(score.prior_chars),
        )

    def _approved(
        self,
        winner: ConditionScore,
        reference: ConditionScore,
    ) -> tuple[bool, str]:
        if winner.passed <= reference.passed:
            return False, "没有提高通过数"
        if winner.avg_tool_calls > reference.avg_tool_calls * 1.2 + 2.0:
            return False, "工具调用增加过多"
        if winner.avg_elapsed_ms > reference.avg_elapsed_ms * 1.15 + 10_000:
            return False, "回答时间增加过多"
        if winner.prior_chars > 800:
            return False, "先验超过 800 字"
        return True, "通过数与成本约束均满足"

    def run(
        self,
        *,
        max_candidates: int = MAX_CANDIDATES,
        dry_run: bool = False,
    ) -> SelectionReport:
        selection_probes = [
            probe
            for probe in self.knowledge.probes.cases(self.record.id)
            if _expect_configured(probe)
        ]
        holdout_probes = [
            probe
            for probe in self.knowledge.probes.cases(
                self.record.id,
                include_holdout=True,
            )
            if (probe.holdout or probe.kind == "holdout")
            and _expect_configured(probe)
        ]
        candidates = self.knowledge.priors.candidates(self.record.id)
        candidates = candidates[: max(1, int(max_candidates))]
        active = self.knowledge.priors.active(self.record.id)
        usage: dict[str, int] = {}
        if not selection_probes:
            report = SelectionReport(
                status="no_probes",
                book_id=self.record.id,
                approved=False,
                winner_id="",
                reason="没有配置可判定的 selection probes",
                baseline=None,
                active=None,
                candidates=[],
                holdout_baseline=None,
                holdout_winner=None,
                selection_probes=0,
                holdout_probes=len(holdout_probes),
                usage=usage,
                created_at=_now(),
            )
            self._write_report(report, dry_run=dry_run)
            return report
        if not candidates and active is None:
            report = SelectionReport(
                status="no_candidates",
                book_id=self.record.id,
                approved=False,
                winner_id="",
                reason="没有候选阅读先验",
                baseline=None,
                active=None,
                candidates=[],
                holdout_baseline=None,
                holdout_winner=None,
                selection_probes=len(selection_probes),
                holdout_probes=len(holdout_probes),
                usage=usage,
                created_at=_now(),
            )
            self._write_report(report, dry_run=dry_run)
            return report
        if dry_run:
            report = SelectionReport(
                status="dry_run",
                book_id=self.record.id,
                approved=False,
                winner_id="",
                reason=(
                    f"{len(candidates)} 个候选，"
                    f"{len(selection_probes)} 个 selection probes"
                ),
                baseline=None,
                active=None,
                candidates=[],
                holdout_baseline=None,
                holdout_winner=None,
                selection_probes=len(selection_probes),
                holdout_probes=len(holdout_probes),
                usage=usage,
                created_at=_now(),
            )
            return report

        baseline = self._run_condition(
            "baseline",
            None,
            selection_probes,
            usage,
        )
        active_score = (
            self._run_condition("active", active, selection_probes, usage)
            if active is not None
            else None
        )
        candidate_scores = [
            self._run_condition(
                f"candidate:{prior.id}",
                prior,
                selection_probes,
                usage,
            )
            for prior in candidates
            if active is None or prior.id != active.id
        ]
        reference = active_score or baseline
        if not candidate_scores:
            report = SelectionReport(
                status="no_candidates",
                book_id=self.record.id,
                approved=False,
                winner_id="",
                reason="没有不同于 active 的候选先验",
                baseline=baseline,
                active=active_score,
                candidates=[],
                holdout_baseline=None,
                holdout_winner=None,
                selection_probes=len(selection_probes),
                holdout_probes=len(holdout_probes),
                usage=usage,
                created_at=_now(),
            )
            self._write_report(report, dry_run=False)
            return report
        winner = max(candidate_scores, key=self._fitness)
        approved, reason = self._approved(winner, reference)
        holdout_baseline = None
        holdout_winner = None
        if approved and holdout_probes:
            reference_prior = active
            holdout_baseline = self._run_condition(
                "holdout_reference",
                reference_prior,
                holdout_probes,
                usage,
            )
            winner_prior = next(
                prior for prior in candidates if prior.id == winner.prior_id
            )
            holdout_winner = self._run_condition(
                "holdout_winner",
                winner_prior,
                holdout_probes,
                usage,
            )
            if holdout_winner.passed < holdout_baseline.passed:
                approved = False
                reason = "holdout 通过数下降"
        if approved:
            self.knowledge.priors.promote(winner.prior_id)
            status = "promoted"
        else:
            status = "rejected"
        report = SelectionReport(
            status=status,
            book_id=self.record.id,
            approved=approved,
            winner_id=winner.prior_id if approved else "",
            reason=reason,
            baseline=baseline,
            active=active_score,
            candidates=candidate_scores,
            holdout_baseline=holdout_baseline,
            holdout_winner=holdout_winner,
            selection_probes=len(selection_probes),
            holdout_probes=len(holdout_probes),
            usage=usage,
            created_at=_now(),
        )
        self._write_report(report, dry_run=False)
        return report

    def _write_report(self, report: SelectionReport, *, dry_run: bool) -> None:
        if dry_run:
            return
        write_json_atomic(self.report_path, report.to_dict())


def _default_library_root() -> Path:
    raw = os.environ.get("BOOKFRIEND_LIBRARY_ROOT", "").strip()
    if raw:
        return Path(raw).expanduser()
    return PROJECT_ROOT / "data" / "library"


def import_probes(
    store: Any,
    book_id: str,
    path: Path,
) -> int:
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data if isinstance(data, list) else data.get("probes", [])
    if not isinstance(items, list):
        raise ValueError("probes 文件必须是数组，或包含 probes 数组")
    created = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        question = str(item.get("question") or "").strip()
        if not question:
            continue
        probe_id = str(item.get("id") or "") or _stable_probe_id(
            book_id,
            question,
        )
        probe = ProbeCase(
            id=probe_id,
            book_id=book_id,
            question=question,
            kind=str(item.get("kind") or "real"),
            expect=item.get("expect") if isinstance(item.get("expect"), dict) else {},
            holdout=bool(item.get("holdout", False)),
        )
        try:
            store.create(probe)
            created += 1
        except ValueError:
            continue
    return created


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="手动选择一本书的阅读先验：baseline vs candidates。"
    )
    parser.add_argument("--book", required=True, help="book_id")
    parser.add_argument(
        "--library-root",
        default=str(_default_library_root()),
        help="书库根目录",
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("BOOKFRIEND_MODEL", "mimo-flash"),
        help="模型别名",
    )
    parser.add_argument(
        "--max-candidates",
        type=int,
        default=MAX_CANDIDATES,
        help="最多评估几个候选先验",
    )
    parser.add_argument(
        "--probes-file",
        default="",
        help="可选：JSON 探针文件，先导入再选择",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只列出候选/probe 数量，不跑模型",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    load_env()
    args = build_parser().parse_args(argv)
    library = Library(Path(args.library_root).expanduser())
    record = library.get(args.book)
    if record is None:
        print(f"找不到书：{args.book}", file=sys.stderr)
        return 2
    knowledge = KnowledgeStore(record.knowledge_root)
    if args.probes_file:
        imported = import_probes(
            knowledge.probes,
            record.id,
            Path(args.probes_file).expanduser(),
        )
        print(f"imported_probes={imported}", file=sys.stderr)
    model = get_model(args.model)
    provider = get_provider_config(model.provider)
    if not args.dry_run and not provider.api_key:
        print(f"{provider.name} 没有配置 API key", file=sys.stderr)
        return 2
    client = None if args.dry_run else make_client(provider, model)
    from .app.runtime import ProductionHarness
    from .app.probe import build_probe_factory

    harness = ProductionHarness(library)
    if not args.dry_run and harness.provider is None:
        print("harness 未配置模型 API key", file=sys.stderr)
        return 2
    try:
        judge = None if args.dry_run else ProbeJudge(client)
        runner = PriorSelectionRunner(
            record,
            build_probe_factory(harness, record),
            judge=judge,
        )
        report = runner.run(
            max_candidates=args.max_candidates,
            dry_run=args.dry_run,
        )
    finally:
        harness.close()
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0 if report.status in (
        "promoted",
        "rejected",
        "dry_run",
        "no_candidates",
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
