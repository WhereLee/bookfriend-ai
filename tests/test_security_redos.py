from __future__ import annotations

import json
import re
import time
import warnings
from pathlib import Path

import pytest

from bookfriend.tools import BookTools
from bookfriend.usage import Usage
from novel_harness.book import Book
from novel_harness.safe_regex import (
    MAX_PATTERN_LENGTH,
    SafeRegexError,
    compile_safe,
)


def make_book(tmp_path: Path, lines: list[str]) -> Book:
    raw = tmp_path / "测试书" / "raw"
    raw.mkdir(parents=True)
    text = "\n".join(lines) + "\n"
    (raw / "001_第一章.txt").write_text(text, encoding="utf-8")
    manifest = {
        "book": "测试书",
        "sections": [
            {
                "seq": 1,
                "kind": "chapter",
                "title": "第一章",
                "file": "001_第一章.txt",
                "chars": len(text),
            }
        ],
    }
    (raw / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    return Book(tmp_path, "测试书")


def test_nfa_steps_scale_linearly_with_input_length() -> None:
    for pattern, line_char in (
        ("(a+)+$", "a"),
        ("(a|aa)+$", "a"),
        ("(\\w+\\s?)+$", "a"),
        ("^((a+)+)$", "a"),
    ):
        rx = compile_safe(pattern)

        def steps(size: int) -> int:
            assert rx.search(line_char * size + "!") is None
            return rx.last_steps

        small = steps(1000)
        large = steps(4000)
        assert small > 0
        assert large <= small * 5, (pattern, small, large)
        assert large <= 64 * 4000, (pattern, large)


def test_bounded_ambiguous_repeat_does_not_explode() -> None:
    rx = compile_safe("(a?){30}a{30}")
    match = rx.search("a" * 60 + "!")
    assert match is not None
    assert (match.start, match.end) == (0, 60)
    assert rx.last_steps < 20000


def test_book_stats_and_regex_search_complete_on_pathological_input(
    tmp_path: Path,
) -> None:
    book = make_book(tmp_path, ["a" * 8000 + "!", "郭靖与黄蓉相遇。"])
    started = time.perf_counter()
    stats = book.stats("(a+)+$")
    stats_elapsed = time.perf_counter() - started
    assert stats["total"] == 0
    assert stats_elapsed < 2.0, stats_elapsed

    started = time.perf_counter()
    search = book.search("(a+)+$", max_hits=5)
    search_elapsed = time.perf_counter() - started
    assert search["total"] == 0
    assert search_elapsed < 2.0, search_elapsed

    started = time.perf_counter()
    chapter = book.search_chapter(1, "(a|aa)+$")
    chapter_elapsed = time.perf_counter() - started
    assert chapter["total"] == 0
    assert chapter_elapsed < 2.0, chapter_elapsed

    started = time.perf_counter()
    matched = book.stats("^a+!$")
    matched_elapsed = time.perf_counter() - started
    assert matched["total"] == 1
    assert matched_elapsed < 2.0, matched_elapsed


def test_stats_tool_does_not_backtrack_on_malicious_pattern(
    tmp_path: Path,
) -> None:
    book = make_book(tmp_path, ["a" * 20000 + "!", "郭靖说：侠之大者。"])
    tools = BookTools(book, None, Usage())

    started = time.perf_counter()
    stats = tools.execute("stats", {"pattern": "(a+)+$"})
    elapsed = time.perf_counter() - started
    assert stats["total"] == 0
    assert elapsed < 2.0, elapsed

    started = time.perf_counter()
    found = tools.execute(
        "search_text",
        {"pattern": "(a+)+$", "max_hits": 5},
    )
    elapsed = time.perf_counter() - started
    assert found["total"] == 0
    assert found["hits"] == []
    assert elapsed < 2.0, elapsed

    assert tools.execute("stats", {"pattern": "x" * 201}) == {
        "error": "pattern 太长"
    }


def test_stats_and_search_keep_keyword_and_regex_contract(
    tmp_path: Path,
) -> None:
    lines = [
        "第1章 谭处端在牛家村。",
        "第2章 谭处端是黄药师杀的。",
        "第3章 欧阳锋嫁祸黄药师",
        "a word here",
    ]
    book = make_book(tmp_path, lines)

    assert book.stats("谭处端")["total"] == 2
    assert book.stats("谭处端|欧阳锋")["total"] == 3
    assert book.stats(r"第\d+章")["total"] == 3
    assert book.stats(r"^第\d+章")["total"] == 3
    assert book.stats(r"黄药师$")["total"] == 1
    assert book.stats(r"\bword\b")["total"] == 1
    assert book.stats("第[12]章")["total"] == 2
    assert book.stats(r"[\u4e00-\u9fff]{2}")["total"] == 3
    assert book.stats("第1章")["by_chapter"] == [
        {"chapter": 1, "title": "第一章", "hits": 1}
    ]

    regex_hits = book.search("谭处端|欧阳锋", max_hits=10)
    assert regex_hits["total"] == 3
    assert regex_hits["order"] == "document"
    assert len(regex_hits["hits"]) == 3
    keyword_hits = book.search("谭处端", max_hits=10)
    assert keyword_hits["total"] == 2
    assert keyword_hits["order"] == "relevance"
    chapter_hits = book.search_chapter(1, r"第[12]章")
    assert chapter_hits["total"] == 2

    for literal in ("谭处端", "欧阳锋", "黄药师", "word", "不存在的词"):
        expected = sum(1 for line in lines if re.search(literal, line))
        assert book.stats(literal)["total"] == expected
        assert book.search(literal, max_hits=10)["total"] == expected


def test_unsupported_or_invalid_regex_reports_explicit_error(
    tmp_path: Path,
) -> None:
    book = make_book(tmp_path, ["abc"])
    unsupported = [
        "a(?=b)",
        "a(?!b)",
        "(?i)a",
        r"(a)\1",
        "a*+",
        "a{2,1}",
        "(",
        "[a-",
        r"\q",
        "a" * (MAX_PATTERN_LENGTH + 1) + "|b",
    ]
    for pattern in unsupported:
        result = book.search(pattern)
        assert "error" in result, pattern
        assert result["error"].startswith("正则错误："), result
        stats = book.stats(pattern)
        assert "error" in stats, pattern
        assert stats["error"].startswith("正则错误："), stats
    with pytest.raises(SafeRegexError):
        compile_safe("a(?=b)")


def test_safe_regex_matches_python_re_on_supported_subset() -> None:
    patterns = [
        "a",
        "ab",
        "a|b",
        "a|ab",
        "ab|a",
        "a*",
        "a+",
        "a?",
        "a*?",
        "a+?",
        "a??",
        "a{2}",
        "a{2,}",
        "a{2,3}",
        "a{0,2}",
        "a{,2}",
        "a{0}",
        "a{1}?",
        "a{2,3}?",
        "(a)",
        "(?:a)",
        "(a|b)c",
        "(ab)+",
        "(a|b)*",
        "a(b|c)*d",
        "(a+)+",
        "(a|aa)+",
        "^a",
        "a$",
        "^a$",
        "^",
        "$",
        "^$",
        r"\bword\b",
        r"\b",
        r"\B",
        r"\Aab\Z",
        "[abc]",
        "[^abc]",
        "[a-z]+",
        "[A-Za-z0-9_]+",
        "[^0-9]",
        "[]a]",
        "[-a]",
        "[a-]",
        "[[]",
        "[]]",
        "[^]]",
        r"\d+",
        r"\D+",
        r"\w+",
        r"\W+",
        r"\s+",
        r"\S+",
        r"\d{2,4}",
        r"[\d\s]+",
        r"[\w-]+",
        r"\.",
        r"\\",
        r"\x41",
        r"\u4e00",
        "a.b",
        "a.*b",
        "a.*?b",
        ".*",
        ".+",
        ".*?",
        ".+?",
        "a|",
        "|a",
        "(a|)b",
        "(|a)b",
        "()*",
        "(a*)*",
        "(a?)*",
        "(?:a|b|ab)+",
        r"^第\d+章",
        r"第\d+章$",
        "郭靖|黄蓉",
        "郭靖.*黄蓉",
        "[一-龥]+",
        r"(\d+)-(\d+)",
        r"a{1,3}b{1,3}",
        r"(?:ab|a)+",
        r"\B",
        "a{1}",
        "a{1,}",
        "(a|b)+?",
        "^a*$",
        "(?:)",
        "()",
        "(?:a|)",
        "a|(?:)",
        "[^a-z]",
        r"[\dA-F]+",
        r"a\sb",
        r"\w+",
        r"[\u4e00-\u9fff]+",
    ]
    texts = [
        "",
        "a",
        "b",
        "ab",
        "ba",
        "aa",
        "aaa",
        "aaaa",
        "abab",
        "xaby",
        "word",
        "a word b",
        "wordy",
        "_word",
        "第1章",
        "第123章",
        "第1章 郭靖",
        "郭靖和黄蓉",
        "郭靖黄蓉",
        "A1-b2",
        "12-34",
        "  \t ",
        "hello world",
        ".",
        "\\",
        "A",
        "龥",
        "一",
        "abcabc",
        "aab",
        "aaab",
        "xay",
        "b",
        "ababab",
        ")(",
        "c",
        "a b",
        "A-F",
        "a\n",
        "\n",
        "a\nb",
        "ab\n",
        "a\n\n",
    ]
    for pattern in patterns:
        rx = compile_safe(pattern)
        for text in texts:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", FutureWarning)
                expected = re.search(pattern, text)
            actual = rx.search(text)
            expected_span = (
                None if expected is None else (expected.start(), expected.end())
            )
            actual_span = (
                None if actual is None else (actual.start, actual.end)
            )
            assert actual_span == expected_span, (pattern, text)
