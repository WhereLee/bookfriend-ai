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

from .knowledge import KnowledgeStore, write_json_atomic
from .library import BookRecord, Library
from .probe_judge import ProbeJudge
from .prior_selection import (
    ProbeRun,
    _check_probe,
    _citation_count,
    _expect_configured,
    _score_condition,
    _usage_add,
)


@dataclass
class EvalReport:
    status: str
    book_id: str
    passed: bool
    passed_count: int
    total: int
    pass_rate: float
    min_pass_rate: float
    previous_pass_rate: float | None
    delta: float | None
    active_prior_id: str
    runs: list[ProbeRun] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    error: str = ""
    created_at: str = ""
    probe_set_hash: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["runs"] = [run.to_dict() for run in self.runs]
        return data


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _probe_set_hash(probes: list[Any]) -> str:
    payload = [
        {
            "id": str(getattr(probe, "id", "")),
            "question": str(getattr(probe, "question", "")),
            "expect": getattr(probe, "expect", {}),
            "holdout": bool(getattr(probe, "holdout", False)),
            "kind": str(getattr(probe, "kind", "")),
        }
        for probe in sorted(
            probes,
            key=lambda item: str(getattr(item, "id", "")),
        )
    ]
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha1(encoded.encode("utf-8")).hexdigest()[:16]


def _load_previous(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


class EvalRunner:
    def __init__(
        self,
        record: BookRecord,
        agent_factory: Callable[[str, str], ProbeAgent],
        *,
        min_pass_rate: float = 0.8,
        judge: Any | None = None,
    ):
        self.record = record
        self.agent_factory = agent_factory
        self.min_pass_rate = min(1.0, max(0.0, float(min_pass_rate)))
        self.judge = judge
        self.knowledge = KnowledgeStore(record.knowledge_root)
        self.report_path = record.knowledge_root / "eval_report.json"

    def run(self, *, include_holdout: bool = True) -> EvalReport:
        probes = [
            probe
            for probe in self.knowledge.probes.cases(
                self.record.id,
                include_holdout=include_holdout,
            )
            if _expect_configured(probe)
        ]
        probe_set_hash = _probe_set_hash(probes)
        if not probes:
            report = EvalReport(
                status="no_probes",
                book_id=self.record.id,
                passed=False,
                passed_count=0,
                total=0,
                pass_rate=0.0,
                min_pass_rate=self.min_pass_rate,
                previous_pass_rate=None,
                delta=None,
                active_prior_id="",
                usage={},
                error="没有配置可判定的评测探针",
                created_at=_now(),
                probe_set_hash=probe_set_hash,
            )
            self._write(report)
            return report
        active = self.knowledge.priors.active(self.record.id)
        prior_text = active.content if active else ""
        prior_id = active.id if active else ""
        agent = self.agent_factory(prior_text, prior_id)
        usage: dict[str, int] = {}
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
                        condition="active" if active else "baseline",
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
                        answer_excerpt=" ".join(
                            str(getattr(result, "answer", "")).split()
                        )[:300],
                        error=reason,
                    )
                )
            except Exception as exc:
                runs.append(
                    ProbeRun(
                        probe_id=probe.id,
                        question=probe.question,
                        condition="active" if active else "baseline",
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
        score = _score_condition(
            "active" if active else "baseline",
            prior_id,
            len(prior_text),
            runs,
        )
        previous = _load_previous(self.report_path)
        previous_rate = None
        previous_passed = False
        if previous is not None:
            previous_hash = str(previous.get("probe_set_hash") or "")
            if previous_hash and previous_hash == probe_set_hash:
                try:
                    previous_rate = float(previous.get("pass_rate"))
                except (TypeError, ValueError):
                    previous_rate = None
                previous_passed = bool(previous.get("passed"))
        delta = (
            score.pass_rate - previous_rate
            if previous_rate is not None
            else None
        )
        passed = score.pass_rate >= self.min_pass_rate
        if passed and previous_passed and delta is not None and delta < 0:
            passed = False
        report = EvalReport(
            status="passed" if passed else "failed",
            book_id=self.record.id,
            passed=passed,
            passed_count=score.passed,
            total=score.total,
            pass_rate=score.pass_rate,
            min_pass_rate=self.min_pass_rate,
            previous_pass_rate=previous_rate,
            delta=delta,
            active_prior_id=prior_id,
            runs=runs,
            usage=usage,
            error="" if passed else "通过率低于门槛或出现回退",
            created_at=_now(),
            probe_set_hash=probe_set_hash,
        )
        self._write(report)
        return report

    def _write(self, report: EvalReport) -> None:
        write_json_atomic(self.report_path, report.to_dict())


def _default_library_root() -> Path:
    raw = os.environ.get("BOOKFRIEND_LIBRARY_ROOT", "").strip()
    if raw:
        return Path(raw).expanduser()
    return PROJECT_ROOT / "data" / "library"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="对当前 active 先验跑回归评测。"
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
        "--min-pass-rate",
        type=float,
        default=0.8,
        help="通过率门槛，默认 0.8",
    )
    parser.add_argument(
        "--no-holdout",
        action="store_true",
        help="不跑 holdout 探针",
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
    model = get_model(args.model)
    provider = get_provider_config(model.provider)
    if not provider.api_key:
        print(f"{provider.name} 没有配置 API key", file=sys.stderr)
        return 2
    client = make_client(provider, model)
    from .app.runtime import ProductionHarness
    from .app.probe import build_probe_factory

    harness = ProductionHarness(library)
    if harness.provider is None:
        print("harness 未配置模型 API key", file=sys.stderr)
        return 2
    try:
        runner = EvalRunner(
            record,
            build_probe_factory(harness, record),
            min_pass_rate=args.min_pass_rate,
            judge=ProbeJudge(client),
        )
        report = runner.run(include_holdout=not args.no_holdout)
    finally:
        harness.close()
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0 if report.status == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
