
from __future__ import annotations

from bookfriend.evidence import (
    citations_from_spans,
    mark_quoted,
    rank_spans_for_answer,
    spans_from_observation,
    spans_from_tool_trace,
)


def test_read_and_search_observations_produce_spans() -> None:
    read = spans_from_observation(
        "read_chapter",
        {"chapter": 3, "start": 10},
        {"start": 12, "end": 20, "text": "原文段落", "title": "第三章"},
    )
    assert len(read) == 1
    assert read[0].chapter == 3
    assert read[0].start == 12
    assert read[0].end == 20
    assert read[0].kind == "read"
    assert read[0].title == "第三章"

    search = spans_from_observation(
        "search_text",
        {"query": "x"},
        {
            "hits": [
                {"chapter": 1, "line": 5, "text": "命中"},
                {"chapter": 0, "line": 2, "text": "缺章"},
                {"chapter": 2, "line": 3, "text": ""},
            ]
        },
    )
    assert [(span.chapter, span.start, span.kind) for span in search] == [
        (1, 5, "search")
    ]

    assert spans_from_observation("web_search", {}, {"hits": []}) == []


def test_tool_trace_flattens_only_original_text_tools() -> None:
    spans = spans_from_tool_trace(
        [
            {
                "tool": "read_chapter",
                "args": {"chapter": 1, "start": 1},
                "observation": {"text": "第一行", "start": 1},
            },
            {"tool": "ask_user", "args": {}, "observation": {"ok": True}},
            {
                "tool": "search_text",
                "args": {},
                "observation": {"hits": [{"chapter": 2, "line": 7, "text": "命中"}]},
            },
        ]
    )
    assert [(span.chapter, span.kind) for span in spans] == [
        (1, "read"),
        (2, "search"),
    ]


def test_mark_quoted_marks_contained_quote_and_keeps_others() -> None:
    spans = spans_from_observation(
        "read_chapter",
        {"chapter": 1},
        {"text": "张三走进房间。李四离开。", "start": 1, "end": 2},
    )

    marked = mark_quoted(spans, ["张三走进房间。"])
    assert len(marked) == 1
    assert marked[0].kind == "quoted"

    untouched = mark_quoted(spans, ["王五没有出现。"])
    assert untouched[0].kind == "read"


def test_citations_dedup_and_truncate() -> None:
    span = spans_from_observation(
        "read_chapter",
        {"chapter": 1},
        {"text": "很长的一段原文文字", "start": 1, "end": 1},
    )[0]

    citations = citations_from_spans([span, span])
    assert len(citations) == 1
    assert citations[0]["quote_hash"]

    limited = citations_from_spans([span], text_limit=5, limit=1)
    assert len(limited[0]["text"]) == 5
    assert limited[0]["text"].endswith("…")


def test_rank_spans_prefers_quoted_then_answer_overlap() -> None:
    spans = spans_from_observation(
        "search_text",
        {},
        {
            "hits": [
                {"chapter": 1, "line": 1, "text": "与此无关的一行文字"},
                {"chapter": 2, "line": 5, "text": "一灯用一阳指击退了对手"},
            ]
        },
    )
    quoted = marks = mark_quoted([spans[0]], ["与此无关的一行文字"])
    assert marks[0].kind == "quoted"

    ranked = rank_spans_for_answer(
        [spans[0], spans[1], quoted[0]],
        "一灯用一阳指击退了对手。",
    )
    assert ranked[0].kind == "quoted"
    assert ranked[1].chapter == 2


def test_mark_quoted_matches_loose_spacing() -> None:
    spans = spans_from_observation(
        "read_chapter",
        {"chapter": 1},
        {"text": "张三走进房间，李四离开。", "start": 1, "end": 2},
    )

    marked = mark_quoted(spans, ["张三走进 房间"])

    assert marked[0].kind == "quoted"


def test_mark_quoted_points_read_citation_at_numbered_quote_line() -> None:
    spans = spans_from_observation(
        "read_chapter",
        {"chapter": 1},
        {
            "text": "    1\t张三走进房间。\n    2\t李四离开。",
            "start": 1,
            "end": 2,
        },
    )

    marked = mark_quoted(spans, ["李四离开。"])

    assert len(marked) == 1
    assert marked[0].kind == "quoted"
    assert (marked[0].start, marked[0].end) == (2, 2)
    assert "李四" in marked[0].text
