from __future__ import annotations

from pathlib import Path
from typing import Any

from . import store
from .errors import NovelError

DEFAULT_SEARCH_LIMIT = 50
MAX_SEARCH_LIMIT = 200


def _read_chapter_lines(book_dir: Path, chapter: dict[str, Any]) -> list[str]:
    path = store._chapter_file_path(book_dir, chapter)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（章节文件缺失）。") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（章节文件无法读取）。") from exc
    return store._split_chapter_lines(text)


def search(
    book_id: str,
    query: str,
    *,
    offset: int = 0,
    limit: int = DEFAULT_SEARCH_LIMIT,
    case_sensitive: bool = False,
    data_dir: str | Path = "data",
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

    book = store.load_book(book_id, data_dir)
    book_dir = store._book_dir(data_dir, book_id)
    needle = query if case_sensitive else query.casefold()
    matches: list[dict[str, Any]] = []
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
