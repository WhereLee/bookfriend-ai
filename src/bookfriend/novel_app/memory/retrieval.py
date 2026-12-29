"""第三层结构化回忆（无 FTS5、无向量、无预标签）。

回忆不是“按 query 做词面命中”，而是模型先理解用户问题，再按客观字段
（书作用域/会话/时间窗/角色/kind）分页翻阅数据库中的对话原文记录，
由模型阅读后判断与核对。本模块只负责参数校验、客观过滤、排序与分页。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import constants
from .repo import MemoryInvalidInputError

_SCOPES = ("book", "all")
_ROLES = ("user", "assistant")
_KINDS = ("user", "reply", "progress")


@dataclass(frozen=True)
class ConversationRecallOutcome:
    hits: list[dict[str, Any]]
    total: int
    next_cursor: str | None


def _parse_cursor(cursor: Any) -> int:
    if cursor is None:
        return 0
    if not isinstance(cursor, str) or not cursor.strip().isdigit():
        raise MemoryInvalidInputError("cursor 必须是上一页返回的 nextCursor")
    return int(cursor.strip())


class ConversationRecallEngine:
    """对话结构化翻阅引擎（客观条件过滤 + 分页）。"""

    def __init__(self, repo: Any) -> None:
        self.repo = repo

    def browse(
        self,
        *,
        current_book_id: str | None,
        scope: str = "book",
        session_id: str | None = None,
        role: str | None = None,
        kind: str | None = None,
        after_ms: int | None = None,
        before_ms: int | None = None,
        cursor: str | None = None,
        limit: int = constants.RECALL_CONVERSATION_LIMIT_DEFAULT,
    ) -> ConversationRecallOutcome:
        if not isinstance(scope, str) or scope not in _SCOPES:
            raise MemoryInvalidInputError("scope 只能是 book 或 all")
        if session_id is not None and (
            not isinstance(session_id, str) or not session_id.strip()
        ):
            raise MemoryInvalidInputError("session_id 必须是非空字符串")
        if role is not None and (not isinstance(role, str) or role not in _ROLES):
            raise MemoryInvalidInputError("role 只能是 user 或 assistant")
        if kind is not None and (not isinstance(kind, str) or kind not in _KINDS):
            raise MemoryInvalidInputError("kind 只能是 user/reply/progress")
        for name, value in (("after_ms", after_ms), ("before_ms", before_ms)):
            if value is not None and (type(value) is not int or value < 0):
                raise MemoryInvalidInputError(f"{name} 必须是非负整数时间戳（毫秒）")
        if after_ms is not None and before_ms is not None and after_ms > before_ms:
            raise MemoryInvalidInputError("after_ms 不能大于 before_ms")
        if type(limit) is not int or not (
            1 <= limit <= constants.RECALL_CONVERSATION_LIMIT_MAX
        ):
            raise MemoryInvalidInputError(
                f"limit 必须是 1 到 {constants.RECALL_CONVERSATION_LIMIT_MAX} 之间的整数"
            )
        offset = _parse_cursor(cursor)
        restrict_to_book = scope == "book"
        rows, total = self.repo.browse_conversations(
            book_id_filter=current_book_id if restrict_to_book else None,
            restrict_to_book=restrict_to_book,
            session_id=session_id.strip() if isinstance(session_id, str) else None,
            role=role,
            kind=kind,
            after_ms=after_ms,
            before_ms=before_ms,
            offset=offset,
            limit=limit,
        )
        hits = [self._to_hit_dict(message) for message in rows]
        next_cursor = (
            str(offset + len(rows)) if offset + len(rows) < total else None
        )
        return ConversationRecallOutcome(
            hits=hits, total=total, next_cursor=next_cursor
        )

    @staticmethod
    def _to_hit_dict(message: Any) -> dict[str, Any]:
        content = message.content
        max_chars = constants.RECALL_ITEM_MAX_CHARS
        if len(content) > max_chars:
            text_value = content[:max_chars]
            is_truncated = True
        else:
            text_value = content
            is_truncated = False
        return {
            "messageId": message.id,
            "sessionId": message.session_id,
            "bookId": message.book_id,
            "turnIndex": message.turn_index,
            "role": message.role,
            "kind": message.kind,
            "speaker": "读者" if message.role == "user" else "书友",
            "createdAtMs": message.created_at_ms,
            "text": text_value,
            "truncated": is_truncated,
        }


__all__ = ["ConversationRecallEngine", "ConversationRecallOutcome"]
