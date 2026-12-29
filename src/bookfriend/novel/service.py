from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Sequence

from . import store
from .cache import BookTextCache
from .search import DEFAULT_SEARCH_LIMIT, search as _search_text


class NovelLibrary:
    """Application-service facade shared by CLI-era callers, local HTTP and future tools."""

    def __init__(self, data_dir: str | Path = "data") -> None:
        self.data_dir = Path(data_dir)
        self._search_cache = BookTextCache()
        self._book_removed_listeners: list[Callable[[str], None]] = []

    def import_upload(
        self,
        raw: bytes,
        filename: str,
        *,
        title: str | None = None,
        author: str | None = None,
        encoding: str | None = None,
        samples: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        result = store.import_bytes(
            raw,
            filename,
            data_dir=self.data_dir,
            title=title,
            author=author,
            encoding=encoding,
            samples=samples,
        )
        self._search_cache.clear()
        return result

    def list_books(self) -> list[dict[str, Any]]:
        return store.list_books(self.data_dir)

    def book_meta(self, book_id: str) -> dict[str, Any]:
        return store.book_meta(book_id, self.data_dir)

    def validate_book(self, book_id: str) -> dict[str, Any]:
        return store.validate_book(book_id, self.data_dir)

    def chapters_payload(self, book_id: str) -> dict[str, Any]:
        return store.chapters_payload(book_id, self.data_dir)

    def read(
        self,
        book_id: str,
        seq: int,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> dict[str, Any]:
        return store.read(
            book_id,
            seq,
            start_line,
            end_line,
            self.data_dir,
        )

    def search(
        self,
        book_id: str,
        query: str,
        *,
        offset: int = 0,
        limit: int = DEFAULT_SEARCH_LIMIT,
        case_sensitive: bool = False,
    ) -> dict[str, Any]:
        return _search_text(
            book_id,
            query,
            offset=offset,
            limit=limit,
            case_sensitive=case_sensitive,
            data_dir=self.data_dir,
            cache=self._search_cache,
        )

    def list_rules(self) -> list[dict[str, Any]]:
        return store.list_rules(self.data_dir)

    def remove_rule(self, rule_id: str) -> dict[str, Any]:
        return store.remove_rule(rule_id, self.data_dir)

    def update_book_meta(
        self,
        book_id: str,
        *,
        title: str | None = None,
        author: str | None = None,
    ) -> dict[str, Any]:
        return store.update_book_meta(
            book_id, title=title, author=author, data_dir=self.data_dir
        )

    def add_book_removed_listener(
        self, listener: Callable[[str], None]
    ) -> Callable[[], None]:
        if not callable(listener):
            raise TypeError("book removed listener must be callable")
        self._book_removed_listeners.append(listener)

        def unsubscribe() -> None:
            try:
                self._book_removed_listeners.remove(listener)
            except ValueError:
                pass

        return unsubscribe

    def remove_book(self, book_id: str) -> dict[str, Any]:
        result = store.remove_book(book_id, self.data_dir)
        self._search_cache.invalidate(book_id)
        for listener in tuple(self._book_removed_listeners):
            try:
                listener(book_id)
            except Exception:
                logging.getLogger(__name__).warning(
                    "book removed listener failed", exc_info=True
                )
        return result


__all__ = ["NovelLibrary"]
