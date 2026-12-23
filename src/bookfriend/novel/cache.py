from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

SEARCH_CACHE_MAX_BOOKS = 4
SEARCH_CACHE_MAX_CHARS = 4_000_000
SEARCH_QUERY_CACHE_MAX_ENTRIES = 8
SEARCH_QUERY_CACHE_MAX_MATCHES = 2000


@dataclass
class BookTextEntry:
    book_id: str
    fingerprint: str
    lines: tuple[dict[str, Any], ...]
    char_count: int
    folded: tuple[str, ...] | None = None
    query_cache: OrderedDict[tuple[str, bool], tuple[dict[str, Any], ...]] = field(
        default_factory=OrderedDict
    )

    @property
    def weight(self) -> int:
        return self.char_count * (2 if self.folded is not None else 1)

    def folded_lines(self) -> tuple[str, ...]:
        if self.folded is None:
            self.folded = tuple(
                str(item["text"]).casefold() for item in self.lines
            )
        return self.folded


class BookTextCache:
    def __init__(
        self,
        *,
        max_books: int = SEARCH_CACHE_MAX_BOOKS,
        max_chars: int = SEARCH_CACHE_MAX_CHARS,
        max_query_entries: int = SEARCH_QUERY_CACHE_MAX_ENTRIES,
        max_query_matches: int = SEARCH_QUERY_CACHE_MAX_MATCHES,
    ) -> None:
        for name, value in (
            ("max_books", max_books),
            ("max_chars", max_chars),
            ("max_query_entries", max_query_entries),
            ("max_query_matches", max_query_matches),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        self.max_books = max_books
        self.max_chars = max_chars
        self.max_query_entries = max_query_entries
        self.max_query_matches = max_query_matches
        self._lock = threading.RLock()
        self._books: OrderedDict[str, BookTextEntry] = OrderedDict()

    def get(self, book_id: str, fingerprint: str) -> BookTextEntry | None:
        with self._lock:
            entry = self._books.get(book_id)
            if entry is None or entry.fingerprint != fingerprint:
                return None
            self._books.move_to_end(book_id)
            return entry

    def put(self, entry: BookTextEntry) -> None:
        with self._lock:
            self._books.pop(entry.book_id, None)
            self._books[entry.book_id] = entry
            while len(self._books) > self.max_books:
                self._books.popitem(last=False)
            total = sum(item.weight for item in self._books.values())
            while total > self.max_chars and len(self._books) > 1:
                _key, dropped = self._books.popitem(last=False)
                total -= dropped.weight

    def invalidate(self, book_id: str) -> None:
        with self._lock:
            self._books.pop(book_id, None)

    def clear(self) -> None:
        with self._lock:
            self._books.clear()

    def size(self) -> int:
        with self._lock:
            return len(self._books)

    def total_weight(self) -> int:
        with self._lock:
            return sum(item.weight for item in self._books.values())


__all__ = [
    "BookTextCache",
    "BookTextEntry",
    "SEARCH_CACHE_MAX_BOOKS",
    "SEARCH_CACHE_MAX_CHARS",
    "SEARCH_QUERY_CACHE_MAX_ENTRIES",
    "SEARCH_QUERY_CACHE_MAX_MATCHES",
]
