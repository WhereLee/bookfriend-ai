from __future__ import annotations

from pathlib import Path

from bookfriend.novel import store
from bookfriend.novel.cache import BookTextCache, BookTextEntry
from bookfriend.novel.errors import NovelError
from bookfriend.novel.search import search
from bookfriend.novel.service import NovelLibrary

UTF8_BOOK = "第一章 初遇\n甲甲甲\n乙乙\n第二章 重逢\n甲丙\n"


def _error(fn) -> NovelError:
    try:
        fn()
    except NovelError as exc:
        return exc
    raise AssertionError("expected NovelError")


def test_search_cache_avoids_repeated_chapter_reads_and_supports_paging(
    tmp_path: Path, monkeypatch
) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    book = lib.import_upload(UTF8_BOOK.encode("utf-8"), "cache.txt", title="缓存")["book"]
    book_id = book["id"]
    reads = 0
    original_lines = store._chapter_lines

    def counted(book_dir, chapter):
        nonlocal reads
        reads += 1
        return original_lines(book_dir, chapter)

    monkeypatch.setattr(store, "_chapter_lines", counted)
    first = lib.search(book_id, "甲", offset=0, limit=1)
    assert first["totalMatches"] == 2 and len(first["matches"]) == 1
    after_first = reads
    assert after_first == 2
    second = lib.search(book_id, "甲", offset=1, limit=1)
    assert second["totalMatches"] == 2 and second["matches"][0]["text"] == "甲丙"
    assert reads == after_first
    casefold = lib.search(book_id, "甲", case_sensitive=False)
    assert casefold["totalMatches"] == 2
    assert reads == after_first
    exact = lib.search(book_id, "甲", case_sensitive=True)
    assert exact["totalMatches"] == 2
    assert reads == after_first


def test_search_cache_invalidates_when_chapter_file_changes(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    book = lib.import_upload(UTF8_BOOK.encode("utf-8"), "invalidate.txt", title="失效")["book"]
    book_id = book["id"]
    assert lib.search(book_id, "甲")["totalMatches"] == 2
    chapter_file = data_dir / "novel" / "library" / book_id / "chapters" / "0001.txt"
    original = chapter_file.read_text(encoding="utf-8")
    chapter_file.write_text("", encoding="utf-8")
    assert _error(lambda: lib.search(book_id, "甲")).code == "BOOK_CORRUPT"
    chapter_file.write_text(original, encoding="utf-8")
    assert lib.search(book_id, "甲")["totalMatches"] == 2
    chapter_file.write_text("第一章 初遇\n甲\n乙\n", encoding="utf-8")
    assert _error(lambda: lib.search(book_id, "甲")).code == "BOOK_CORRUPT"


def test_book_text_cache_lru_and_query_cache_bounds(tmp_path: Path) -> None:
    cache = BookTextCache(max_books=2, max_chars=5, max_query_entries=1, max_query_matches=1)
    first = BookTextEntry("a", "fa", ({"text": "abc"},), 3)
    second = BookTextEntry("b", "fb", ({"text": "def"},), 3)
    cache.put(first)
    assert cache.get("a", "fa") is first
    cache.put(second)
    assert cache.size() == 1
    assert cache.get("a", "fa") is None
    assert cache.get("b", "fb") is second
    small = BookTextCache(max_books=4, max_chars=100, max_query_entries=1, max_query_matches=1)
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    book = lib.import_upload(UTF8_BOOK.encode("utf-8"), "bounds.txt", title="界限")["book"]
    result = search(book["id"], "甲", data_dir=data_dir, cache=small)
    assert result["totalMatches"] == 2
    again = search(book["id"], "甲", offset=1, limit=1, data_dir=data_dir, cache=small)
    assert again["matches"][0]["text"] == "甲丙"
    assert small.size() == 1
