from __future__ import annotations

import json
from pathlib import Path

from novel_harness.book import Book


def make_book(tmp_path: Path) -> Book:
    raw = tmp_path / "测试书" / "raw"
    raw.mkdir(parents=True)
    first = (
        "谭处端在牛家村被欧阳锋杀死。\n"
        "谭处端是黄药师杀的。\n"
    )
    second = "欧阳锋在牛家村嫁祸黄药师。\n"
    (raw / "001_第一章.txt").write_text(first, encoding="utf-8")
    (raw / "002_第二章.txt").write_text(second, encoding="utf-8")
    manifest = {
        "sections": [
            {
                "seq": 1,
                "kind": "chapter",
                "title": "第一章",
                "file": "001_第一章.txt",
                "chars": len(first),
            },
            {
                "seq": 2,
                "kind": "chapter",
                "title": "第二章",
                "file": "002_第二章.txt",
                "chars": len(second),
            },
        ]
    }
    (raw / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False),
        encoding="utf-8",
    )
    return Book(tmp_path, "测试书")


def test_plain_query_ranks_lines_with_more_terms(tmp_path: Path) -> None:
    book = make_book(tmp_path)
    result = book.search("谭处端 欧阳锋", max_hits=5)

    assert result["hits"]
    first = result["hits"][0]
    assert first["chapter"] == 1
    assert first["line"] == 1
    assert "谭处端" in first["text"]
    assert "欧阳锋" in first["text"]


def test_search_can_be_limited_to_one_chapter(tmp_path: Path) -> None:
    book = make_book(tmp_path)
    result = book.search("欧阳锋", max_hits=10, chapter=2)

    assert result["hits"]
    assert all(hit["chapter"] == 2 for hit in result["hits"])


def test_regex_search_still_works(tmp_path: Path) -> None:
    book = make_book(tmp_path)
    result = book.search("谭处端|欧阳锋", max_hits=10)

    assert result["total"] == 3
    assert len(result["hits"]) == 3


def test_describe_can_page_large_directories(tmp_path: Path) -> None:
    book = make_book(tmp_path)
    result = book.describe(start=2, limit=1)

    assert result["total_chapters"] == 2
    assert result["start"] == 2
    assert result["returned"] == 1
    assert result["chapters"][0]["seq"] == 2


def test_read_reports_when_the_requested_range_was_truncated(
    tmp_path: Path,
) -> None:
    book = make_book(tmp_path)
    result = book.read(1, start=1, end=10, max_lines=1)

    assert result["end"] == 1
    assert result["requested_end"] == 10
    assert result["truncated"] is True
