"""记忆 wiki 结构化浏览（无 FTS5、无向量、无预标签）。

模型理解问题后按客观条件（scope/status/游标分页）翻阅当前作用域记忆页的
结构化清单（id/scope/bookId/title/summary/updatedAtMs/importance/status/version），
自行判断是否调用 read_wiki_page 读正文。命中页的唤醒/访问强化由 facade 负责。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import constants
from .repo import MemoryInvalidInputError

_SCOPES = ("context", "user")
_STATUSES = ("active", "dormant")


@dataclass(frozen=True)
class WikiBrowseOutcome:
    hits: list[dict[str, Any]]
    total: int
    next_cursor: str | None


def _parse_cursor(cursor: Any) -> int:
    if cursor is None:
        return 0
    if not isinstance(cursor, str) or not cursor.strip().isdigit():
        raise MemoryInvalidInputError("cursor 必须是上一页返回的 nextCursor")
    return int(cursor.strip())


class WikiBrowseEngine:
    """wiki 页结构化翻阅引擎（客观条件过滤 + 分页）。"""

    def __init__(self, repo: Any) -> None:
        self.repo = repo

    def browse(
        self,
        *,
        current_book_id: str | None,
        scope: str = "context",
        status: str = "active",
        cursor: str | None = None,
        limit: int = constants.RECALL_WIKI_LIMIT_DEFAULT,
    ) -> WikiBrowseOutcome:
        if not isinstance(scope, str) or scope not in _SCOPES:
            raise MemoryInvalidInputError("scope 只能是 context 或 user")
        if not isinstance(status, str) or status not in _STATUSES:
            raise MemoryInvalidInputError("status 只能是 active 或 dormant")
        if type(limit) is not int or not (
            1 <= limit <= constants.RECALL_WIKI_LIMIT_MAX
        ):
            raise MemoryInvalidInputError(
                f"limit 必须是 1 到 {constants.RECALL_WIKI_LIMIT_MAX} 之间的整数"
            )
        offset = _parse_cursor(cursor)
        rows, total = self.repo.browse_wiki_pages(
            current_book_id=current_book_id,
            scope=scope,
            status=status,
            offset=offset,
            limit=limit,
        )
        hits = [self._to_hit_dict(page) for page in rows]
        next_cursor = (
            str(offset + len(rows)) if offset + len(rows) < total else None
        )
        return WikiBrowseOutcome(hits=hits, total=total, next_cursor=next_cursor)

    @staticmethod
    def _to_hit_dict(page: Any) -> dict[str, Any]:
        return {
            "pageId": page.id,
            "scope": page.scope,
            "bookId": page.book_id,
            "title": page.title,
            "summary": page.summary,
            "updatedAtMs": page.updated_at_ms,
            "importance": page.importance,
            "status": page.status,
            "version": page.version,
        }


__all__ = ["WikiBrowseEngine", "WikiBrowseOutcome"]
