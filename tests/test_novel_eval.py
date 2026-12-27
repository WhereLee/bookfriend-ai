from __future__ import annotations

import json
from pathlib import Path

import pytest

from bookfriend.novel.service import NovelLibrary
from bookfriend.novel.errors import NovelError
from bookfriend.local.runtime import LocalRuntime
from bookfriend.novel_app.eval import (
    VERIFIER_VERSION,
    BookCorpus,
    active_route_details,
    load_cases,
    parse_citations,
    prepare_run_dir,
    rescore_run,
    resolve_configured_endpoint,
    run_case,
    summarise,
    verify_answer,
    wait_for_turn,
)
from support.local import local_settings, make_novel_runtime, model_endpoint
from support.scripted import text_script

SAMPLE_BOOK = (
    "第1章 初遇\n"
    "郭靖在张家口遇见黄蓉。\n"
    "黄蓉扮成小叫化。\n"
    "第2章 重逢\n"
    "郭靖送出汗血宝马。\n"
)

CASE = {
    "id": "T-01",
    "type": "clue",
    "difficulty": "easy",
    "question": "郭靖在哪里遇见黄蓉？",
    "answerPoints": ["张家口"],
    "evidence": [
        {"seq": 1, "chapter": 1, "title": "初遇", "lines": [[1, 1]], "note": "初遇"}
    ],
    "pitfalls": ["答成桃花岛"],
    "judge": "线索题：事实准确",
}


def _script_with_tool(text: str, call_id: str, name: str, arguments: str):
    from bookfriend.harness.llm import (
        BlockStart,
        FinishChunk,
        TextDelta,
        ToolCallDelta,
        ToolCalls,
    )

    return [
        BlockStart(index=0, block_type="text"),
        TextDelta(index=0, text=text),
        BlockStart(index=1, block_type="tool-call"),
        ToolCallDelta(index=1, id=call_id, name=name, arguments_delta=arguments),
        FinishChunk(ToolCalls()),
    ]


def test_parse_citations_supports_common_formats() -> None:
    text = (
        "先看（第7章 第103–109行）与第12章 L267-L271。"
        "另见第18章《三道试题》第183行；最后第7章只有章号。"
    )
    parsed = parse_citations(text)
    assert [(item["chapter"], item["startLine"], item["endLine"]) for item in parsed] == [
        (7, 103, 109),
        (12, 267, 271),
        (18, 183, 183),
        (7, None, None),
    ]
    assert all(item["raw"] for item in parsed)


def test_parse_citations_inherits_chapter_context_for_bare_line_refs() -> None:
    text = (
        "第07章《比武招亲》，以下按行号给依据。\n"
        "行 107 原文如此，行 139 有赠裘；行 161–169 赠马。\n"
        "后文第10章行 305 概括为订交。"
    )
    parsed = parse_citations(text)
    assert [
        (item["chapter"], item["startLine"], item["endLine"], item["source"])
        for item in parsed
    ] == [
        (7, None, None, "chapter_context"),
        (7, 107, 107, "context"),
        (7, 139, 139, "context"),
        (7, 161, 169, "context"),
        (10, 305, 305, "explicit"),
    ]


def test_parse_citations_does_not_leak_chapter_context_across_paragraphs() -> None:
    text = (
        "## 依据\n\n"
        "第18章 三道试题：郭靖背到第四页（第417行）。\n\n"
        "第19章 洪涛群鲨：洪七公暗想（第11行）。\n\n"
        "评价段落：郭靖只是照周伯通所教去背（第431行）。"
    )
    parsed = parse_citations(text)
    assert [
        (item["chapter"], item["startLine"], item["source"]) for item in parsed
    ] == [
        (18, 417, "explicit"),
        (19, 11, "explicit"),
        (19, 431, "context"),
    ]


def test_parse_citations_supports_cite_protocol_links_and_ignores_labels() -> None:
    text = (
        "见[第9章 第1行](cite:8:107)与[后文](cite:8:109-110)，"
        "裸[cite:8:95]。"
    )
    parsed = parse_citations(text)
    assert [
        (
            item["chapter"],
            item["seqHint"],
            item["startLine"],
            item["endLine"],
            item["source"],
        )
        for item in parsed
    ] == [
        (None, 8, 107, 107, "cite"),
        (None, 8, 109, 110, "cite"),
        (None, 8, 95, 95, "cite"),
    ]
    assert all(item["raw"] for item in parsed)


def test_verify_answer_scores_cite_protocol_anchors_and_source_quotes(
    tmp_path: Path,
) -> None:
    library = NovelLibrary(tmp_path)
    book = library.import_upload(SAMPLE_BOOK.encode("utf-8"), "sample.txt", title="样本")["book"]
    corpus = BookCorpus(library, book["id"])
    evidence = [{"seq": 2, "chapter": 2, "title": "重逢", "lines": [[1, 1]]}]
    verified = verify_answer(
        "见[“郭靖送出汗血宝马”](cite:2:1)。",
        evidence,
        corpus,
    )
    assert verified["evidence"]["hitRanges"] == 1
    assert verified["evidence"]["totalRanges"] == 1
    assert verified["citationSummary"] == {
        "total": 1,
        "withLines": 1,
        "chapterOnly": 0,
        "invalidChapter": 0,
        "invalidRange": 0,
    }
    assert verified["quotes"]["linked"] == 1
    assert verified["quotes"]["verified"] == 1
    assert verified["quotes"]["sourceLinked"] == 1
    assert verified["quotes"]["sourceVerified"] == 1


def test_verify_answer_scores_anchors_citations_and_quotes(tmp_path: Path) -> None:
    library = NovelLibrary(tmp_path)
    book = library.import_upload(SAMPLE_BOOK.encode("utf-8"), "sample.txt", title="样本")["book"]
    corpus = BookCorpus(library, book["id"])
    evidence = [
        {"seq": 1, "chapter": 1, "title": "初遇", "lines": [[1, 1]]},
        {"seq": 2, "chapter": 2, "title": "重逢", "lines": [[1, 1]]},
    ]
    answer = (
        "依据（第1章 第1行）「郭靖在张家口遇见黄蓉」，"
        '又见第2章 L1 "郭靖送出汗血宝马"，另有“黄药师在桃花岛吹箫”。'
        "错误章节（第9章 第1行）；仅章号第1章。"
    )
    verified = verify_answer(answer, evidence, corpus)
    assert verified["evidence"]["hitRanges"] == 2
    assert verified["evidence"]["totalRanges"] == 2
    assert verified["evidence"]["allHit"] is True
    assert verified["citationSummary"] == {
        "total": 4,
        "withLines": 3,
        "chapterOnly": 1,
        "invalidChapter": 1,
        "invalidRange": 0,
    }
    assert verified["quotes"]["linked"] == 3
    assert verified["quotes"]["verified"] == 2
    assert verified["quotes"]["notFound"] == 1
    assert verified["quotes"]["unlinked"] == 0
    assert verified["quotes"]["sourceLinked"] == 2
    assert verified["quotes"]["sourceVerified"] == 2
    assert verified["quotes"]["sourceRate"] == 1.0
    assert verified["quotes"]["inlineLinked"] == 1


def test_parse_citations_keeps_main_chapter_for_bare_refs_after_inline_aside() -> None:
    text = (
        "查到了，都在第07章（seq 8）里。\n\n"
        "## 3. 赠礼\n\n"
        "一件貂裘（第139行）。这件貂裘后来在第37章第237行被黄蓉穿在身上。\n"
        "小红马（第161行），另有旁证（第163行）。"
    )
    parsed = parse_citations(text)
    assert [
        (item["chapter"], item["startLine"], item["source"]) for item in parsed
    ] == [
        (7, None, "chapter_context"),
        (7, 139, "context"),
        (37, 237, "explicit"),
        (7, 161, "context"),
        (7, 163, "context"),
    ]


def test_verify_answer_accepts_equivalent_anchor(tmp_path: Path) -> None:
    library = NovelLibrary(tmp_path)
    book = library.import_upload(SAMPLE_BOOK.encode("utf-8"), "sample.txt", title="样本")["book"]
    corpus = BookCorpus(library, book["id"])
    evidence = [
        {
            "seq": 1,
            "chapter": 1,
            "title": "初遇",
            "lines": [[2, 2]],
            "alternatives": [
                {
                    "seq": 2,
                    "chapter": 2,
                    "title": "重逢",
                    "lines": [[2, 2]],
                    "replaces": [[2, 2]],
                }
            ],
        }
    ]
    verified = verify_answer("见第2章 第2行。", evidence, corpus)
    assert verified["evidence"]["hitRanges"] == 1
    assert verified["evidence"]["totalRanges"] == 1
    assert verified["evidence"]["ranges"][0]["matchedBy"] == "equivalent"


def test_load_cases_rejects_invalid_alternative(tmp_path: Path) -> None:
    case = json.loads(json.dumps(CASE))
    case["evidence"][0]["alternatives"] = [
        {
            "seq": 1,
            "chapter": 1,
            "title": "初遇",
            "lines": [[1, 1]],
            "replaces": [[9, 9]],
        }
    ]
    path = tmp_path / "bad-alt.jsonl"
    path.write_text(json.dumps(case, ensure_ascii=False) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="replaces range not in evidence"):
        load_cases(path)


def test_verify_answer_resolves_seq_fallback_and_invalid_range(tmp_path: Path) -> None:
    library = NovelLibrary(tmp_path)
    book = library.import_upload(SAMPLE_BOOK.encode("utf-8"), "sample.txt", title="样本")["book"]
    corpus = BookCorpus(library, book["id"])
    evidence = [{"seq": 2, "chapter": 2, "title": "重逢", "lines": [[1, 1]]}]
    answer = "见第2章 第99行。"
    verified = verify_answer(answer, evidence, corpus)
    assert verified["citationSummary"]["invalidRange"] == 1
    assert verified["evidence"]["hitRanges"] == 0
    assert verified["evidence"]["allHit"] is False
    assert verified["quotes"]["linked"] == 0


def test_load_cases_validates_schema_and_duplicates(tmp_path: Path) -> None:
    path = tmp_path / "cases.jsonl"
    path.write_text(json.dumps(CASE, ensure_ascii=False) + "\n", encoding="utf-8")
    assert [item["id"] for item in load_cases(path)] == ["T-01"]

    duplicate = tmp_path / "dup.jsonl"
    line = json.dumps(CASE, ensure_ascii=False)
    duplicate.write_text(line + "\n" + line + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate case id"):
        load_cases(duplicate)

    bad = tmp_path / "bad.jsonl"
    broken = dict(CASE, type="unknown")
    bad.write_text(json.dumps(broken, ensure_ascii=False) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid type"):
        load_cases(bad)


def test_run_case_records_answer_tools_citations_and_summary(tmp_path: Path) -> None:
    scripts = [
        _script_with_tool("我先查原文。", "c1", "search_text", json.dumps({"query": "郭靖"})),
        text_script("结论：郭靖在张家口遇见黄蓉（第1章 第1行）「郭靖在张家口遇见黄蓉」。"),
    ]
    runtime, _adapter, feature = make_novel_runtime(
        tmp_path / "data",
        scripts,
        compact_enabled=False,
        jobs_enabled=False,
        subagents_enabled=False,
    )
    try:
        library = feature.session_policy.library
        book = library.import_upload(
            SAMPLE_BOOK.encode("utf-8"), "sample.txt", title="样本"
        )["book"]
        corpus = BookCorpus(library, book["id"])
        result = run_case(
            runtime,
            corpus,
            CASE,
            book_id=book["id"],
            timeout_s=5.0,
            poll_s=0.02,
        )
        assert result["status"] == "ok"
        assert result["error"] is None
        assert "张家口" in result["finalAnswer"]
        assert result["assistantTexts"][0] == "我先查原文。"
        assert [call["name"] for call in result["toolCalls"]] == ["search_text"]
        assert result["verification"]["evidence"]["allHit"] is True
        assert result["verification"]["quotes"]["verified"] == 1
        assert result["usage"]["calls"] == 2
        summary = summarise([result])
        assert summary["completed"] == 1
        assert summary["evidence"]["hitRate"] == 1.0
        assert summary["tools"]["byName"] == {"search_text": 1}
    finally:
        runtime.close()


def test_prepare_run_dir_copies_book_into_isolated_run_data(tmp_path: Path) -> None:
    source = tmp_path / "source"
    book = NovelLibrary(source).import_upload(
        SAMPLE_BOOK.encode("utf-8"), "sample.txt", title="样本"
    )["book"]
    run_dir = tmp_path / "runs" / "r1"
    meta = prepare_run_dir(source, book["id"], run_dir)
    assert meta["id"] == book["id"]
    assert (run_dir / "data" / "novel" / "library" / book["id"] / "book.json").exists()
    assert (source / "novel" / "library" / book["id"] / "book.json").exists()
    assert not (source / "sessions").exists() or not list((source / "sessions").glob("*"))
    with pytest.raises(FileExistsError):
        prepare_run_dir(source, book["id"], run_dir)
    with pytest.raises(NovelError) as exc:
        prepare_run_dir(source, "not-a-valid-id", tmp_path / "runs" / "r2")
    assert exc.value.code == "BOOK_NOT_FOUND"


def test_rescore_run_rebuilds_metrics_from_stored_answer(tmp_path: Path) -> None:
    source = tmp_path / "source"
    book = NovelLibrary(source).import_upload(
        SAMPLE_BOOK.encode("utf-8"), "sample.txt", title="样本"
    )["book"]
    run_dir = tmp_path / "runs" / "r1"
    prepare_run_dir(source, book["id"], run_dir)
    stored = {
        "schemaVersion": 1,
        "runId": "r1",
        "generatedAt": "2026-01-01T00:00:00Z",
        "book": {
            "id": book["id"],
            "title": "样本",
            "chapterCount": 2,
            "charCount": book["charCount"],
        },
        "config": {
            "provider": "p",
            "model": "m",
            "fallbackProvider": None,
            "fallbackModel": None,
        },
        "summary": {},
        "cases": [
            {
                "id": CASE["id"],
                "type": CASE["type"],
                "question": CASE["question"],
                "status": "ok",
                "error": None,
                "elapsedSeconds": 1.0,
                "finalAnswer": "（第1章 第1行）「郭靖在张家口遇见黄蓉」。",
                "usage": {},
                "toolCalls": [],
                "assistantTexts": ["（第1章 第1行）「郭靖在张家口遇见黄蓉」。"],
                "verification": {},
            }
        ],
    }
    (run_dir / "results.json").write_text(
        json.dumps(stored, ensure_ascii=False), encoding="utf-8"
    )
    output = rescore_run(run_dir, [CASE])
    data = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    assert data["verifierVersion"] == VERIFIER_VERSION
    assert output["summary"]["evidence"]["hitRanges"] == 1
    assert data["cases"][0]["verification"]["quotes"]["verified"] == 1
    assert (run_dir / "report.md").exists()


def _wait_view(
    *,
    status: str = "idle",
    event_count: int = 4,
    assistant_text: str = "已派出子代理，等结果返回后梳理。",
    subagent_statuses: tuple[str, ...] = (),
    active: int = 0,
) -> dict:
    return {
        "status": status,
        "busy": status == "running",
        "eventCount": event_count,
        "messages": [
            {
                "role": "assistant",
                "content": [{"type": "text", "text": assistant_text}],
            }
        ],
        "subagents": {
            "enabled": True,
            "capacity": {"forSession": active},
            "subagents": [{"status": item} for item in subagent_statuses],
        },
    }


class _StubRuntime:
    def __init__(self, views: list[dict]) -> None:
        self._views = views
        self._index = 0

    def get_session(self, _session_id: str) -> dict:
        view = self._views[min(self._index, len(self._views) - 1)]
        self._index += 1
        return view


def test_wait_for_turn_waits_for_subagents_and_followup_synthesis() -> None:
    spawned = _wait_view(
        event_count=4,
        subagent_statuses=("running", "running"),
        active=2,
    )
    finished = _wait_view(
        event_count=4,
        subagent_statuses=("completed", "completed"),
    )
    synthesis = _wait_view(
        event_count=8,
        assistant_text="最终综合回答。",
        subagent_statuses=("completed", "completed"),
    )
    runtime = _StubRuntime([spawned, finished, synthesis, synthesis, synthesis, synthesis])
    view, timed_out = wait_for_turn(
        runtime,
        "session-1",
        before_event_count=1,
        timeout_s=1.0,
        poll_s=0.001,
        quiet_s=0.001,
    )
    assert timed_out is False
    assert view["eventCount"] == 8
    assert view["messages"][-1]["content"][-1]["text"] == "最终综合回答。"


def test_eval_route_resolution_and_active_route_metadata(tmp_path: Path) -> None:
    settings = local_settings(
        tmp_path,
        primary=model_endpoint(provider="p", model="m"),
        fallback=model_endpoint(provider="q", model="m2"),
    )
    primary = resolve_configured_endpoint(settings, "p/m")
    assert (primary.provider, primary.model, primary.protocol) == (
        "p",
        "m",
        "chat_completions",
    )
    fallback = resolve_configured_endpoint(settings, "q/m2/chat_completions")
    assert (fallback.provider, fallback.model) == ("q", "m2")
    with pytest.raises(ValueError, match="not configured"):
        resolve_configured_endpoint(settings, "missing/m")
    with pytest.raises(ValueError, match="must not be empty"):
        resolve_configured_endpoint(settings, " ")
    runtime = LocalRuntime(settings)
    try:
        active, next_route = active_route_details(runtime, settings)
        assert (active.provider, active.model) == ("p", "m")
        assert next_route is not None and (next_route.provider, next_route.model) == ("q", "m2")
    finally:
        runtime.close()
