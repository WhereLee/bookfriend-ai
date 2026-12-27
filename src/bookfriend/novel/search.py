from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from . import store
from .cache import BookTextCache, BookTextEntry
from .errors import NovelError

DEFAULT_SEARCH_LIMIT = 50
MAX_SEARCH_LIMIT = 200


def _read_chapter_lines(book_dir: Path, chapter: dict[str, Any]) -> list[str]:
    return store._chapter_lines(book_dir, chapter)


def _fingerprint(book: dict[str, Any], book_dir: Path) -> str:
    digest = hashlib.sha256()
    digest.update(
        json.dumps(book, ensure_ascii=False, sort_keys=True).encode("utf-8")
    )
    chapters_dir = book_dir / "chapters"
    try:
        resolved_book = book_dir.resolve()
        resolved_chapters = chapters_dir.resolve()
    except (OSError, RuntimeError) as exc:
        raise NovelError(
            "BOOK_CORRUPT", "书数据损坏（章节目录路径不安全）。"
        ) from exc
    if resolved_chapters.parent != resolved_book:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（章节目录路径不安全）。")
    try:
        with os.scandir(resolved_chapters) as iterator:
            entries = {entry.name: entry for entry in iterator}
    except OSError as exc:
        raise NovelError(
            "BOOK_CORRUPT", "书数据损坏（无法读取章节目录）。"
        ) from exc
    for chapter in book["chapters"]:
        file_name = chapter["file"].rsplit("/", 1)[-1]
        entry = entries.get(file_name)
        if entry is None:
            raise NovelError("BOOK_CORRUPT", "书数据损坏（章节文件缺失）。")
        if store._is_link(Path(entry.path)):
            store._chapter_file_path(
                book_dir, {"file": f"chapters/{entry.name}"}
            )
        try:
            stat = entry.stat()
        except OSError as exc:
            raise NovelError(
                "BOOK_CORRUPT", "书数据损坏（章节文件缺失）。"
            ) from exc
        digest.update(
            f"{chapter['seq']}:{stat.st_mtime_ns}:{stat.st_size}".encode("ascii")
        )
    return digest.hexdigest()


def _build_entry(
    book: dict[str, Any],
    book_dir: Path,
    fingerprint: str,
) -> BookTextEntry:
    lines: list[dict[str, Any]] = []
    char_count = 0
    for chapter in book["chapters"]:
        chapter_lines = _read_chapter_lines(book_dir, chapter)
        for number, line in enumerate(chapter_lines, start=1):
            lines.append(
                {
                    "chapter": chapter["seq"],
                    "title": chapter["title"],
                    "kind": chapter["kind"],
                    "line": number,
                    "text": line,
                }
            )
            char_count += len(line)
    return BookTextEntry(
        book_id=book["id"],
        fingerprint=fingerprint,
        lines=tuple(lines),
        char_count=char_count,
    )


def _scan_entry(
    entry: BookTextEntry,
    query: str,
    *,
    case_sensitive: bool,
    cache: BookTextCache,
) -> tuple[int, ...]:
    key = (query, case_sensitive)
    cached = entry.query_cache.get(key)
    if cached is not None:
        entry.query_cache.move_to_end(key)
        return cached
    needle = query if case_sensitive else query.casefold()
    folded = None if case_sensitive else entry.folded_lines()
    matches: list[int] = []
    for index, record in enumerate(entry.lines):
        haystack = record["text"] if folded is None else folded[index]
        if needle in haystack:
            matches.append(index)
    result = tuple(matches)
    if len(result) <= cache.max_query_matches:
        entry.query_cache[key] = result
        entry.query_cache.move_to_end(key)
        while len(entry.query_cache) > cache.max_query_entries:
            entry.query_cache.popitem(last=False)
    return result


def search(
    book_id: str,
    query: str,
    *,
    offset: int = 0,
    limit: int = DEFAULT_SEARCH_LIMIT,
    case_sensitive: bool = False,
    data_dir: str | Path = "data",
    cache: BookTextCache | None = None,
) -> dict[str, Any]:
    if not isinstance(query, str) or query == "":
        raise NovelError("INVALID_ARGUMENTS", "搜索词不能为空。")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise NovelError("INVALID_ARGUMENTS", "offset 必须为非负整数。")
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not (1 <= limit <= MAX_SEARCH_LIMIT)
    ):
        raise NovelError(
            "INVALID_ARGUMENTS",
            f"limit 必须为 1..{MAX_SEARCH_LIMIT} 之间的整数。",
        )
    if not isinstance(case_sensitive, bool):
        raise NovelError("INVALID_ARGUMENTS", "case_sensitive 必须为布尔值。")

    with store._data_dir_lock(data_dir, shared=True):
        book = store.load_book(book_id, data_dir)
        book_dir = store._book_dir(data_dir, book_id)
        entry: BookTextEntry | None = None
        if cache is not None:
            fingerprint = _fingerprint(book, book_dir)
            entry = cache.get(book_id, fingerprint)
            if entry is None:
                entry = _build_entry(book, book_dir, fingerprint)
                cache.put(entry)
        if entry is not None:
            active_cache = cache
            assert active_cache is not None
            positions = _scan_entry(
                entry,
                query,
                case_sensitive=case_sensitive,
                cache=active_cache,
            )
            total = len(positions)
            matches = [
                dict(entry.lines[index])
                for index in positions[offset : offset + limit]
            ]
        else:
            needle = query if case_sensitive else query.casefold()
            matches = []
            total = 0
            for chapter in book["chapters"]:
                lines = _read_chapter_lines(book_dir, chapter)
                for number, line in enumerate(lines, start=1):
                    haystack = line if case_sensitive else line.casefold()
                    if needle not in haystack:
                        continue
                    if offset <= total < offset + limit:
                        matches.append(
                            {
                                "chapter": chapter["seq"],
                                "title": chapter["title"],
                                "kind": chapter["kind"],
                                "line": number,
                                "text": line,
                            }
                        )
                    total += 1

        return {
            "bookId": book["id"],
            "bookTitle": book["title"],
            "query": query,
            "caseSensitive": case_sensitive,
            "offset": offset,
            "limit": limit,
            "totalMatches": total,
            "hasMore": offset + len(matches) < total,
            "matches": matches,
        }


__all__ = [
    "DEFAULT_SEARCH_LIMIT",
    "MAX_SEARCH_LIMIT",
    "search",
]
