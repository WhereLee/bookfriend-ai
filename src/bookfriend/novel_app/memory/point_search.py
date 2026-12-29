"""独立记忆点的结构化翻阅（无关键词/无向量/无预标签）。

模型理解问题后按客观条件（scope/status/游标分页）翻阅记忆点，返回
pointId/scope/bookId/content/importance/status/version/updatedAtMs 与当前版本证据原话，
由模型阅读后自行判断相关性。命中休眠记忆点时的唤醒与访问强化由 facade 负责。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import constants
from .repo import MemoryInvalidInputError

_SCOPES = ("context", "user")
_STATUSES = ("active", "dormant")


@dataclass(frozen=True)
class MemoryPointBrowseOutcome:
    hits: list[dict[str, Any]]
    total: int
    next_cursor: str | None


def _parse_cursor(cursor: Any) -> int:
    if cursor is None:
        return 0
    if not isinstance(cursor, str) or not cursor.strip().isdigit():
        raise MemoryInvalidInputError("cursor 必须是上一页返回的 nextCursor")
    return int(cursor.strip())


class MemoryPointBrowseEngine:
    """记忆点结构化翻阅引擎（客观条件过滤 + 分页 + 当前版本证据）。"""

    def __init__(self, repo: Any) -> None:
        self.repo = repo

    def browse(
        self,
        *,
        current_book_id: str | None,
        scope: str = "context",
        status: str = "active",
        cursor: str | None = None,
        limit: int = constants.RECALL_POINT_LIMIT_DEFAULT,
    ) -> MemoryPointBrowseOutcome:
        if not isinstance(scope, str) or scope not in _SCOPES:
            raise MemoryInvalidInputError("scope 只能是 context 或 user")
        if not isinstance(status, str) or status not in _STATUSES:
            raise MemoryInvalidInputError("status 只能是 active 或 dormant")
        if type(limit) is not int or not (
            1 <= limit <= constants.RECALL_POINT_LIMIT_MAX
        ):
            raise MemoryInvalidInputError(
                f"limit 必须是 1 到 {constants.RECALL_POINT_LIMIT_MAX} 之间的整数"
            )
        offset = _parse_cursor(cursor)
        rows, total = self.repo.browse_memory_points(
            current_book_id=current_book_id,
            scope=scope,
            status=status,
            offset=offset,
            limit=limit,
        )
        hits = [self._to_hit_dict(point) for point in rows]
        next_cursor = (
            str(offset + len(rows)) if offset + len(rows) < total else None
        )
        return MemoryPointBrowseOutcome(
            hits=hits, total=total, next_cursor=next_cursor
        )

    def _to_hit_dict(self, point: Any) -> dict[str, Any]:
        evidence_rows = self.repo.list_point_evidence(
            point_id=point.id, version=point.version
        )
        evidence = [
            {"messageId": item.message_id, "quote": item.quote}
            for item in evidence_rows[: constants.RECALL_POINT_EVIDENCE_MAX]
        ]
        return {
            "pointId": point.id,
            "scope": point.scope,
            "bookId": point.book_id,
            "content": point.content,
            "importance": point.importance,
            "status": point.status,
            "version": point.version,
            "updatedAtMs": point.updated_at_ms,
            "evidence": evidence,
        }


__all__ = ["MemoryPointBrowseEngine", "MemoryPointBrowseOutcome"]
