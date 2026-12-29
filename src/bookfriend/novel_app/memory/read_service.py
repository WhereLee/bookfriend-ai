"""记忆只读门面：wiki 页、记忆点与对话的结构化翻阅。

`MemoryServiceFacade` 与只读 MCP server 共用这一组方法，保证两处读取语义
（作用域过滤、游标分页、访问统计与休眠唤醒）保持在唯一实现里。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from . import constants
from .point_search import MemoryPointBrowseEngine, MemoryPointBrowseOutcome
from .repo import (
    MemoryConfigError,
    MemoryEvidence,
    MemoryRepoConflictError,
    WikiPage,
)
from .retrieval import ConversationRecallOutcome
from .wiki_search import WikiBrowseOutcome


class MemoryReadService:
    """只读查询接口；写入、抽取与后台任务不在此类中。"""

    def __init__(
        self,
        *,
        repo: Any,
        search_engine: Any,
        wiki_search_engine: Any,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        self._repo = repo
        self._search_engine = search_engine
        self._wiki_search_engine = wiki_search_engine
        self._clock_ms = clock_ms

    def _now_ms(self) -> int:
        if self._clock_ms is not None:
            return int(self._clock_ms())
        return int(time.time() * 1000)

    def read_page(self, page_id: str, *, current_book_id: str | None) -> WikiPage:
        page = self._repo.get_page(page_id, current_book_id=current_book_id)
        self._repo.touch_page_access(page_id=page.id, now_ms=self._now_ms())
        return page

    def read_page_evidence(
        self, page_id: str, *, version: int | None = None
    ) -> list[MemoryEvidence]:
        return self._repo.list_page_evidence(page_id=page_id, version=version)

    def search_wiki(
        self,
        *,
        current_book_id: str | None,
        scope: str = "context",
        status: str = "active",
        cursor: str | None = None,
        limit: int = constants.RECALL_WIKI_LIMIT_DEFAULT,
    ) -> WikiBrowseOutcome:
        engine = self._wiki_search_engine
        if engine is None:
            raise MemoryConfigError("记忆 wiki 浏览能力未配置")
        outcome = engine.browse(
            current_book_id=current_book_id,
            scope=scope,
            status=status,
            cursor=cursor,
            limit=limit,
        )
        now_ms = self._now_ms()
        for hit in outcome.hits:
            page_id = hit["pageId"]
            if hit.get("status") == "dormant":
                self._repo.revive_page(page_id=page_id, now_ms=now_ms)
            else:
                self._repo.touch_page_access(page_id=page_id, now_ms=now_ms)
        return outcome

    def search_conversation(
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
        return self._search_engine.browse(
            current_book_id=current_book_id,
            scope=scope,
            session_id=session_id,
            role=role,
            kind=kind,
            after_ms=after_ms,
            before_ms=before_ms,
            cursor=cursor,
            limit=limit,
        )

    def search_memory_points(
        self,
        *,
        current_book_id: str | None,
        scope: str = "context",
        status: str = "active",
        cursor: str | None = None,
        limit: int = constants.RECALL_POINT_LIMIT_DEFAULT,
    ) -> MemoryPointBrowseOutcome:
        engine = MemoryPointBrowseEngine(self._repo)
        outcome = engine.browse(
            current_book_id=current_book_id,
            scope=scope,
            status=status,
            cursor=cursor,
            limit=limit,
        )
        now_ms = self._now_ms()
        for hit in outcome.hits:
            point_id = hit["pointId"]
            if hit.get("status") == "dormant":
                try:
                    self._repo.revive_point(point_id=point_id, now_ms=now_ms)
                except MemoryRepoConflictError:
                    pass
            else:
                self._repo.touch_point_access(point_id=point_id, now_ms=now_ms)
        return outcome


__all__ = ["MemoryReadService"]
