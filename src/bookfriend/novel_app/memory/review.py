"""记忆重要度、访问强化、指数衰减与可逆休眠（V3 §6）。

强度公式全部为确定性纯函数，由最新页状态即时计算（不落冗余列）；
`origin == "explicit"` 的页固定强度 1.0 且永不被自动休眠。复习引擎只做
可逆软休眠（`status='dormant'` + 修订），不做物理删除，也不触碰
`retired`/`dormant` 页；并发版本冲突跳过并计数，其他异常一律上抛。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable

from . import constants
from .repo import MemoryRepo, MemoryRepoConflictError, WikiPage

log = logging.getLogger(__name__)


def _base_time_ms(page: WikiPage) -> int:
    if page.last_accessed_at_ms is not None:
        return page.last_accessed_at_ms
    return page.updated_at_ms


def page_age_days(page: WikiPage, now_ms: int) -> float:
    """距基准时间（上次访问优先，否则 updated_at_ms）的天数，未来时间按 0。"""
    elapsed_ms = now_ms - _base_time_ms(page)
    if elapsed_ms <= 0:
        return 0.0
    return elapsed_ms / constants.MEMORY_MS_PER_DAY


def page_strength(page: WikiPage, now_ms: int) -> float:
    """V3 §6.2 强度公式：explicit 恒 1.0；auto 按重要度、访问强化与半衰期衰减。"""
    if page.origin == "explicit":
        return constants.MEMORY_REVIEW_EXPLICIT_STRENGTH
    age_days = page_age_days(page, now_ms)
    importance_factor = page.importance / constants.WIKI_IMPORTANCE_DEFAULT
    boost_steps = min(
        page.access_count, constants.MEMORY_REVIEW_ACCESS_BOOST_MAX_STEPS
    )
    boost = 1.0 + boost_steps * constants.MEMORY_REVIEW_ACCESS_BOOST_STEP
    decay = constants.MEMORY_REVIEW_DECAY_BASE ** (
        age_days / constants.MEMORY_REVIEW_HALF_LIFE_DAYS
    )
    return importance_factor * boost * decay


def should_dormant(page: WikiPage, now_ms: int) -> bool:
    """V3 §6.2 休眠条件：auto + active + 未访问天数达标 + 强度严格低于阈值。"""
    if page.origin != "auto" or page.status != "active":
        return False
    if page_age_days(page, now_ms) < constants.MEMORY_REVIEW_MIN_AGE_DAYS:
        return False
    return page_strength(page, now_ms) < constants.MEMORY_REVIEW_DORMANCY_THRESHOLD


@dataclass(frozen=True)
class ReviewReport:
    evaluated: int
    dormant_ids: tuple[str, ...]
    skipped_explicit: int
    skipped_conflicts: int


class MemoryReviewEngine:
    """单轮复习扫描：对长期低强度 auto 页执行可逆软休眠。"""

    def __init__(
        self,
        repo: MemoryRepo,
        *,
        clock_ms: Callable[[], int] | None = None,
        max_pages: int = constants.MEMORY_REVIEW_MAX_PAGES_PER_RUN,
    ) -> None:
        self._repo = repo
        self._clock_ms = clock_ms
        self._max_pages = max_pages

    def _now_ms(self) -> int:
        if self._clock_ms is not None:
            return int(self._clock_ms())
        return int(time.time() * 1000)

    def run_once(self) -> ReviewReport:
        now_ms = self._now_ms()
        pages, _total = self._repo.list_wiki_pages(
            scope=None,
            status="active",
            limit=self._max_pages,
            offset=0,
        )
        dormant_ids: list[str] = []
        skipped_explicit = 0
        skipped_conflicts = 0
        for page in pages:
            if page.origin == "explicit":
                skipped_explicit += 1
                continue
            if not should_dormant(page, now_ms):
                continue
            strength = page_strength(page, now_ms)
            reason = (
                f"长期未复习自动休眠（重要度 {page.importance}，强度 {strength:.2f}）"
            )
            try:
                self._repo.mark_page_dormant(
                    page_id=page.id,
                    expected_version=page.version,
                    now_ms=now_ms,
                    reason=reason,
                )
            except MemoryRepoConflictError as exc:
                log.warning(
                    "memory review skipped page=%s conflict=%s",
                    page.id,
                    type(exc).__name__,
                )
                skipped_conflicts += 1
                continue
            dormant_ids.append(page.id)
        return ReviewReport(
            evaluated=len(pages),
            dormant_ids=tuple(dormant_ids),
            skipped_explicit=skipped_explicit,
            skipped_conflicts=skipped_conflicts,
        )


__all__ = [
    "MemoryReviewEngine",
    "ReviewReport",
    "page_age_days",
    "page_strength",
    "should_dormant",
]
