
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from v1_04_helpers import ScriptedAdapter, error_script, text_script, tool_script

from bookfriend.app.probe import HarnessProbeRunner
from bookfriend.app.runtime import ProductionHarness
from bookfriend.harness.knowledge import (
    KNOWLEDGE_DENY,
    fold_events,
    knowledge_tool_filter,
)
from bookfriend.harness.llm import (
    FinishChunk,
    LlmRuntime,
    Route,
    RoutePlan,
    Stop,
    TokenUsage,
    UsageChunk,
)
from bookfriend.library import BookRecord


class StubLibrary:
    def __init__(self, record: BookRecord, root: Path) -> None:
        self.record = record
        self.root = root

    def list(self) -> list[BookRecord]:
        return [self.record]

    def get(self, book_id: str) -> BookRecord | None:
        return self.record if book_id == self.record.id else None


def make_probe(
    tmp_path: Path,
    scripts: list[Any],
    *,
    title: str = "测试书",
    chapter_text: str = "原文。",
) -> tuple[ProductionHarness, BookRecord, ScriptedAdapter, HarnessProbeRunner]:
    record = BookRecord(
        id="book-1", title=title, corpus_fingerprint="fp-probe"
    ).bind(tmp_path / "library" / "book-1")
    raw = record.root / "raw"
    raw.mkdir(parents=True)
    (raw / "manifest.json").write_text(
        json.dumps(
            {
                "book": record.title,
                "sections": [
                    {
                        "seq": 1,
                        "kind": "chapter",
                        "title": "第一章",
                        "file": "0001.txt",
                        "chars": len(chapter_text),
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (raw / "0001.txt").write_text(chapter_text, encoding="utf-8")
    library = StubLibrary(record, tmp_path / "library")
    harness = ProductionHarness(library, data_root=tmp_path / "data")

    adapter = ScriptedAdapter(scripts)
    harness.llm = LlmRuntime()
    harness.llm.register_adapter(["scripted"], adapter)
    harness.route_plan = RoutePlan(
        routes=(Route(provider="scripted", model="scripted-model"),)
    )
    harness.model = SimpleNamespace(model="scripted-model", provider="scripted")
    harness.provider = SimpleNamespace(
        name="scripted",
        api_key="test-key",
        base_url="http://127.0.0.1:1",
        timeout=5,
        stream_timeout=None,
        max_output_tokens=None,
    )
    return harness, record, adapter, HarnessProbeRunner(harness, record)


def test_probe_answers_on_the_agent_loop(tmp_path: Path) -> None:
    harness, _record, _adapter, runner = make_probe(
        tmp_path,
        [
            text_script(
                "一灯用一阳指",
                usage=TokenUsage(input_tokens=12, output_tokens=7),
            )
        ],
    )
    try:
        answer = runner.run_question("谁用一阳指？")
    finally:
        harness.close()

    assert answer.status == "ok"
    assert answer.question == "谁用一阳指？"
    assert answer.answer == "一灯用一阳指"
    assert answer.elapsed_ms >= 0
    assert answer.usage["llm_calls"] == 1
    assert answer.usage["prompt_tokens"] == 12
    assert answer.usage["completion_tokens"] == 7
    assert answer.usage["tool_calls"] == 0
    assert answer.tool_trace == []


def test_probe_tool_filter_denies_unattended_tools(tmp_path: Path) -> None:
    harness, _record, adapter, runner = make_probe(
        tmp_path, [text_script("ok")]
    )
    try:
        runner.run_question("列出主要人物")
    finally:
        harness.close()

    assert adapter.calls, "adapter never received a request"
    names = [tool.name for tool in adapter.calls[0].tools or ()]
    assert names, "probe request carried no tool schemas"
    for denied in KNOWLEDGE_DENY:
        assert denied not in names
    assert "read_chapter" in names
    assert knowledge_tool_filter(
        ["ask_user", "read_chapter", "research", "update_reading_profile"]
    ) == ("read_chapter",)


def test_probe_failure_maps_to_failed(tmp_path: Path) -> None:
    harness, _record, _adapter, runner = make_probe(tmp_path, [error_script()])
    try:
        answer = runner.run_question("这本书讲什么？")
    finally:
        harness.close()

    assert answer.status == "failed"
    assert answer.answer == ""
    assert answer.tool_trace == []


def test_fold_links_tool_observations_and_maps_abort() -> None:
    events = [
        SimpleNamespace(seq=1, type="turn/start", data={}, source_event_seqs=()),
        SimpleNamespace(
            seq=2,
            type="tool/call",
            data={"name": "read_chapter", "arguments": '{"chapter": 1}'},
            source_event_seqs=(),
        ),
        SimpleNamespace(
            seq=3,
            type="tool/result",
            data={"message": {"content": [{"type": "text", "text": "原文"}]}},
            source_event_seqs=(2,),
        ),
        SimpleNamespace(
            seq=4,
            type="assistant/message",
            data={
                "message": {"content": [{"type": "text", "text": "回答"}]},
                "usage": {
                    "inputTokens": 5,
                    "outputTokens": 2,
                    "cacheReadTokens": 1,
                },
            },
            source_event_seqs=(),
        ),
        SimpleNamespace(
            seq=5,
            type="turn/end",
            data={"reason": {"kind": "aborted"}},
            source_event_seqs=(),
        ),
    ]

    answer, status, trace, tokens = fold_events(events)

    assert status == "cancelled"
    assert answer == "回答"
    assert trace == [
        {
            "tool": "read_chapter",
            "args": {"chapter": 1},
            "observation": "原文",
        }
    ]
    assert tokens["llm_calls"] == 1
    assert tokens["prompt_tokens"] == 5
    assert tokens["completion_tokens"] == 2
    assert tokens["cached_tokens"] == 1
    assert tokens["tool_calls"] == 1


def test_fold_defaults_to_failed_without_terminal_reason() -> None:
    events = [
        SimpleNamespace(
            seq=1,
            type="assistant/message",
            data={"message": {"content": [{"type": "text", "text": "半句"}]}},
            source_event_seqs=(),
        )
    ]

    answer, status, trace, tokens = fold_events(events)

    assert status == "failed"
    assert answer == "半句"
    assert trace == []
    assert tokens["llm_calls"] == 1


def test_probe_runs_on_nonfiction_smoke_book(tmp_path: Path) -> None:
    harness, _record, _adapter, runner = make_probe(
        tmp_path,
        [text_script("惠更斯在 1656 年制造了首座摆钟。")],
        title="机械钟表史",
        chapter_text="1656 年，惠更斯依据伽利略的摆研究制造了首座摆钟。",
    )
    try:
        answer = runner.run_question("谁制造了第一座摆钟？")
    finally:
        harness.close()

    assert answer.status == "ok"
    assert "惠更斯" in answer.answer
    assert answer.usage["llm_calls"] == 1


def test_denied_tool_request_cannot_hang_the_probe(tmp_path: Path) -> None:
    harness, _record, _adapter, runner = make_probe(
        tmp_path,
        [
            tool_script("c1", "ask_user", '{"question": "要问谁？"}'),
            text_script("无法提问，直接作答。"),
        ],
    )
    try:
        answer = runner.run_question("谁用一阳指？")
    finally:
        harness.close()

    assert answer.status == "ok"
    assert answer.answer == "无法提问，直接作答。"
    assert answer.usage["tool_calls"] == 1
    assert answer.tool_trace[0]["tool"] == "ask_user"
    assert 'unknown tool "ask_user"' in answer.tool_trace[0]["observation"]


def test_prior_selection_cli_dry_run_wires_harness(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from bookfriend.knowledge import KnowledgeStore, ProbeCase
    from bookfriend.prior_selection import main

    root = tmp_path / "library"
    record = BookRecord(id="book-1", title="测试书").bind(root / "book-1")
    record.save()
    store = KnowledgeStore(record.knowledge_root)
    store.probes.create(
        ProbeCase(
            id="probe-1",
            book_id="book-1",
            question="谁用一阳指？",
            kind="real",
            expect={"must_include": ["一灯"], "min_citations": 1},
        )
    )
    monkeypatch.setenv("BOOKFRIEND_MODEL", "mimo-flash")
    code = main(
        ["--book", "book-1", "--library-root", str(root), "--dry-run"]
    )
    assert code == 0


def test_deny_set_is_mounted_before_filtering() -> None:
    from bookfriend.domains.novel.pack import NOVEL_TOOL_SPECS

    mounted = {spec.name for spec in NOVEL_TOOL_SPECS}
    assert set(KNOWLEDGE_DENY) <= mounted
    allowed = knowledge_tool_filter(mounted)
    assert set(KNOWLEDGE_DENY).isdisjoint(allowed)
    assert "read_chapter" in allowed


def test_max_tokens_turn_keeps_the_partial_answer() -> None:
    events = [
        SimpleNamespace(
            seq=1,
            type="assistant/message",
            data={"message": {"content": [{"type": "text", "text": "完整回答"}]}},
            source_event_seqs=(),
        ),
        SimpleNamespace(
            seq=2,
            type="turn/end",
            data={"reason": {"kind": "max-tokens"}},
            source_event_seqs=(),
        ),
    ]

    answer, status, _trace, _tokens = fold_events(events)

    assert answer == "完整回答"
    assert status == "ok"


def test_refusal_answer_fails_the_probe(tmp_path: Path) -> None:
    harness, _record, _adapter, runner = make_probe(
        tmp_path,
        [
            tool_script(
                "c1", "read_chapter", '{"chapter": 1, "start": 1, "end": 2}'
            ),
            text_script("无法提供这段内容。"),
        ],
    )
    try:
        answer = runner.run_question("这段写了什么？")
    finally:
        harness.close()

    assert answer.status == "failed"
    assert answer.usage["tool_calls"] == 1
    assert answer.tool_trace[0]["tool"] == "read_chapter"


def test_probe_executes_real_tools_and_records_observation(
    tmp_path: Path,
) -> None:
    harness, _record, _adapter, runner = make_probe(
        tmp_path,
        [
            tool_script(
                "c1", "read_chapter", '{"chapter": 1, "start": 1, "end": 2}'
            ),
            text_script("一灯用一阳指。"),
        ],
    )
    try:
        answer = runner.run_question("谁用一阳指？")
    finally:
        harness.close()

    assert answer.status == "ok"
    assert answer.tool_trace[0]["args"] == {"chapter": 1, "start": 1, "end": 2}
    assert "原文" in answer.tool_trace[0]["observation"]


def test_time_budget_abort_is_terminal(tmp_path: Path) -> None:
    harness, _record, _adapter, runner = make_probe(
        tmp_path, [text_script("迟到答案")]
    )
    harness.time_budget_s = 1e-6
    try:
        answer = runner.run_question("谁用一阳指？")
    finally:
        harness.close()

    assert answer.status == "cancelled"
    assert answer.answer in ("", "迟到答案")


def test_fold_derives_cache_miss_and_reasoning_tokens() -> None:
    events = [
        SimpleNamespace(
            seq=1,
            type="assistant/message",
            data={
                "message": {"content": [{"type": "text", "text": "答案"}]},
                "usage": {
                    "inputTokens": 12,
                    "outputTokens": 7,
                    "cacheReadTokens": 5,
                    "reasoningTokens": 2,
                },
            },
            source_event_seqs=(),
        ),
        SimpleNamespace(
            seq=2,
            type="turn/end",
            data={"reason": {"kind": "completed"}},
            source_event_seqs=(),
        ),
    ]

    _answer, status, _trace, tokens = fold_events(events)

    assert status == "ok"
    assert tokens["cache_miss_tokens"] == 7
    assert tokens["reasoning_tokens"] == 2
    assert tokens["cached_tokens"] == 5


def test_empty_completed_answer_fails_the_probe(tmp_path: Path) -> None:
    harness, _record, _adapter, runner = make_probe(
        tmp_path,
        [[UsageChunk(TokenUsage(input_tokens=1, output_tokens=1)), FinishChunk(Stop())]],
    )
    try:
        answer = runner.run_question("谁用一阳指？")
    finally:
        harness.close()

    assert answer.status == "failed"
    assert answer.answer == ""


def test_exception_path_keeps_partial_trace_and_usage(tmp_path: Path) -> None:
    harness, _record, _adapter, runner = make_probe(
        tmp_path,
        [
            tool_script(
                "c1", "read_chapter", '{"chapter": 1, "start": 1, "end": 2}'
            ),
            text_script("最终回答"),
        ],
    )
    real_build = runner._build

    def build_and_wrap(session: Any, usage: Any) -> tuple[Any, Any]:
        agent, cleanup = real_build(session, usage)

        class Raising:
            def followup(self, message: Any) -> None:
                agent.followup(message)

            def when_idle(self) -> None:
                agent.when_idle()
                raise RuntimeError("after idle")

            def dispose(self) -> None:
                agent.dispose()

        return Raising(), cleanup

    runner._build = build_and_wrap
    try:
        answer = runner.run_question("谁用一阳指？")
    finally:
        harness.close()

    assert answer.status == "failed"
    assert answer.answer == "最终回答"
    assert answer.tool_trace[0]["tool"] == "read_chapter"
    assert "after idle" in answer.trace[0]
    assert answer.usage["tool_calls"] == 1


def test_evaluation_cli_wires_harness_factory(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    from bookfriend import evaluation
    from bookfriend.app import runtime as app_runtime

    root = tmp_path / "library"
    record = BookRecord(id="book-1", title="测试书").bind(root / "book-1")
    record.save()
    captured: dict[str, Any] = {}

    class FakeHarness:
        def __init__(self, library: Any) -> None:
            self.provider = object()
            self.library = library

        def close(self) -> None:
            captured["closed"] = True

    class FakeRunner:
        def __init__(
            self,
            record: Any,
            factory: Any,
            *,
            min_pass_rate: float,
            judge: Any,
        ) -> None:
            captured["factory"] = factory
            captured["min_pass_rate"] = min_pass_rate

        def run(self, *, include_holdout: bool) -> Any:
            captured["include_holdout"] = include_holdout
            return SimpleNamespace(
                status="passed", to_dict=lambda: {"status": "passed"}
            )

    monkeypatch.setattr(
        evaluation,
        "get_model",
        lambda alias: SimpleNamespace(provider="scripted", model="m"),
    )
    monkeypatch.setattr(
        evaluation,
        "get_provider_config",
        lambda name: SimpleNamespace(name="scripted", api_key="k"),
    )
    monkeypatch.setattr(evaluation, "make_client", lambda provider, model: object())
    monkeypatch.setattr(evaluation, "ProbeJudge", lambda client: None)
    monkeypatch.setattr(evaluation, "EvalRunner", FakeRunner)
    monkeypatch.setattr(app_runtime, "ProductionHarness", FakeHarness)

    code = evaluation.main(
        ["--book", "book-1", "--library-root", str(root)]
    )

    assert code == 0
    assert captured["closed"] is True
    assert captured["include_holdout"] is True
    agent = captured["factory"]("先验正文", "p1")
    assert isinstance(agent, HarnessProbeRunner)
    assert agent.prior_text == "先验正文"
    assert agent.prior_id == "p1"


def test_fold_keeps_the_last_non_empty_assistant_text() -> None:
    events = [
        SimpleNamespace(
            seq=1,
            type="assistant/message",
            data={"message": {"content": [{"type": "text", "text": "第一段"}]}},
            source_event_seqs=(),
        ),
        SimpleNamespace(
            seq=2,
            type="assistant/message",
            data={"message": {"content": [{"type": "text", "text": "第二段"}]}},
            source_event_seqs=(),
        ),
        SimpleNamespace(
            seq=3,
            type="turn/end",
            data={"reason": {"kind": "completed"}},
            source_event_seqs=(),
        ),
    ]

    answer, status, _trace, _tokens = fold_events(events)

    assert status == "ok"
    assert answer == "第二段"


def test_cache_miss_never_goes_negative() -> None:
    events = [
        SimpleNamespace(
            seq=1,
            type="assistant/message",
            data={
                "message": {"content": [{"type": "text", "text": "答案"}]},
                "usage": {"inputTokens": 5, "outputTokens": 2, "cacheReadTokens": 12},
            },
            source_event_seqs=(),
        ),
        SimpleNamespace(
            seq=2,
            type="turn/end",
            data={"reason": {"kind": "completed"}},
            source_event_seqs=(),
        ),
    ]

    _answer, _status, _trace, tokens = fold_events(events)

    assert tokens["cache_miss_tokens"] == 0
    assert tokens["cached_tokens"] == 12


def test_legacy_usage_sums_outer_and_loop_usage() -> None:
    from bookfriend.app.probe import _legacy_usage
    from bookfriend.usage import Usage

    usage = Usage(
        prompt_tokens=10,
        completion_tokens=5,
        llm_calls=1,
        tool_calls=2,
        web_calls=1,
    )
    totals = {
        "prompt_tokens": 100,
        "completion_tokens": 20,
        "reasoning_tokens": 3,
        "cached_tokens": 7,
        "cache_miss_tokens": 93,
        "llm_calls": 1,
        "tool_calls": 4,
    }

    merged = _legacy_usage(usage, totals)

    assert merged == {
        "prompt_tokens": 110,
        "completion_tokens": 25,
        "reasoning_tokens": 3,
        "cached_tokens": 7,
        "cache_miss_tokens": 103,
        "llm_calls": 2,
        "tool_calls": 6,
        "web_calls": 1,
    }
    assert set(merged) == set(Usage().as_dict())

    clamped = _legacy_usage(Usage(), {**totals, "cached_tokens": 120})
    assert clamped["cache_miss_tokens"] == 0
