"""独立验收：查询缓存条数 LRU 与单查询匹配数上限（task-12 缺口 7）。

契约锚点：
- docs/novel.md §5：`NovelLibrary.search` 使用 `BookTextCache`；查询缓存
  `SEARCH_QUERY_CACHE_MAX_ENTRIES=8`、单查询最多缓存
  `SEARCH_QUERY_CACHE_MAX_MATCHES=100_000` 个匹配行号；翻页只按行号切片
  构建当前页结果，不重扫全书。
- docs/harness-standards.md §8：超过单查询匹配上限的结果不入查询缓存，但仍使用
  行缓存。

说明：缓存容器 `BookTextEntry.query_cache` / `BookTextCache._books` 的读取是
显式允许的内部缓存探针（用于验证 LRU/上限），不是业务 API 黑盒；期望值全部为
独立字面量，不 import 生产常量作为 expected。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from bookfriend.novel import store
from bookfriend.novel.cache import BookTextCache
from bookfriend.novel.search import search
from bookfriend.novel.service import NovelLibrary

BOOK_TEXT = (
    "第1章 开始\n"
    "alpha one\n"
    "alpha two\n"
    "alpha three\n"
    "beta line\n"
    "gamma line\n"
    "delta line\n"
    "第2章 继续\n"
    "epsilon line\n"
    "zeta line\n"
)


def _make_book(tmp_path: Path) -> tuple[Path, str, NovelLibrary]:
    data_dir = tmp_path / "data"
    library = NovelLibrary(data_dir)
    book = library.import_upload(
        BOOK_TEXT.encode("utf-8"), "cache.txt", title="cache"
    )["book"]
    return data_dir, book["id"], library


def _entry(cache: BookTextCache, book_id: str) -> Any:
    return cache._books[book_id]


def test_query_cache_defaults_match_documented_limits() -> None:
    cache = BookTextCache()
    assert cache.max_query_entries == 8
    assert cache.max_query_matches == 100_000
    assert cache.max_books == 4
    assert cache.max_chars == 4_000_000


def test_query_cache_evicts_least_recently_used_and_keeps_paging_correct(
    tmp_path: Path,
) -> None:
    data_dir, book_id, _library = _make_book(tmp_path)
    cache = BookTextCache(max_query_entries=2, max_query_matches=10)

    first = search(book_id, "alpha", offset=0, limit=2, data_dir=data_dir, cache=cache)
    assert first["totalMatches"] == 3
    assert [item["text"] for item in first["matches"]] == ["alpha one", "alpha two"]
    assert first["hasMore"] is True
    entry = _entry(cache, book_id)
    assert list(entry.query_cache.keys()) == [("alpha", False)]

    second = search(book_id, "beta", data_dir=data_dir, cache=cache)
    assert second["totalMatches"] == 1
    assert list(entry.query_cache.keys()) == [("alpha", False), ("beta", False)]

    third = search(book_id, "gamma", data_dir=data_dir, cache=cache)
    assert third["totalMatches"] == 1
    assert list(entry.query_cache.keys()) == [("beta", False), ("gamma", False)]

    alpha_again = search(
        book_id, "alpha", offset=1, limit=1, data_dir=data_dir, cache=cache
    )
    assert alpha_again["totalMatches"] == 3
    assert [item["text"] for item in alpha_again["matches"]] == ["alpha two"]
    assert alpha_again["hasMore"] is True
    assert list(entry.query_cache.keys()) == [("gamma", False), ("alpha", False)]

    gamma_hit = search(book_id, "gamma", data_dir=data_dir, cache=cache)
    assert gamma_hit["totalMatches"] == 1
    assert list(entry.query_cache.keys()) == [("alpha", False), ("gamma", False)]

    delta = search(book_id, "delta", data_dir=data_dir, cache=cache)
    assert delta["matches"][0]["text"] == "delta line"
    assert list(entry.query_cache.keys()) == [("gamma", False), ("delta", False)]


def test_query_cache_skips_large_match_sets_but_reuses_row_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir, book_id, _library = _make_book(tmp_path)
    cache = BookTextCache(max_query_entries=4, max_query_matches=2)
    reads = 0
    original_chapter_lines = store._chapter_lines

    def counted_chapter_lines(book_dir: Path, chapter: dict[str, Any]) -> list[str]:
        nonlocal reads
        reads += 1
        return original_chapter_lines(book_dir, chapter)

    monkeypatch.setattr(store, "_chapter_lines", counted_chapter_lines)

    first = search(book_id, "alpha", offset=0, limit=2, data_dir=data_dir, cache=cache)
    assert first["totalMatches"] == 3
    assert [item["text"] for item in first["matches"]] == ["alpha one", "alpha two"]
    assert first["hasMore"] is True
    assert reads == 2
    entry = _entry(cache, book_id)
    assert list(entry.query_cache.keys()) == []

    page_two = search(
        book_id, "alpha", offset=2, limit=5, data_dir=data_dir, cache=cache
    )
    assert [item["text"] for item in page_two["matches"]] == ["alpha three"]
    assert page_two["totalMatches"] == 3
    assert page_two["hasMore"] is False
    assert reads == 2
    assert list(entry.query_cache.keys()) == []

    small = search(book_id, "beta", data_dir=data_dir, cache=cache)
    assert small["totalMatches"] == 1
    assert list(entry.query_cache.keys()) == [("beta", False)]
    assert reads == 2

    again = search(
        book_id, "alpha", offset=1, limit=1, data_dir=data_dir, cache=cache
    )
    assert [item["text"] for item in again["matches"]] == ["alpha two"]
    assert list(entry.query_cache.keys()) == [("beta", False)]
    assert reads == 2


def test_library_search_default_query_cache_keeps_at_most_eight_entries(
    tmp_path: Path,
) -> None:
    _data_dir, book_id, library = _make_book(tmp_path)
    queries = [
        "alpha",
        "beta",
        "gamma",
        "delta",
        "epsilon",
        "zeta",
        "one",
        "two",
        "three",
    ]
    for query in queries:
        result = library.search(book_id, query)
        assert result["totalMatches"] >= 1, query
    entry = library._search_cache._books[book_id]
    assert len(entry.query_cache) == 8
    assert list(entry.query_cache.keys()) == [
        (query, False) for query in queries[1:]
    ]
    assert library.search(book_id, "alpha", offset=1, limit=1)["matches"][0][
        "text"
    ] == "alpha two"
