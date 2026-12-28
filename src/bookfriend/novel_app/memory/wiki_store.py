"""wiki 领域门面：目录渲染、候选页预筛与显式保存（Spec v2 §6.4 / §10.5）。

目录模板严格对齐设计文档 §2.6（6）`A_WIKI_INDEX_SNAPSHOT`：固定首行 + user/book 两组
（空组整段省略）+ 使用约定（工具名写真实名 read_wiki_page / search_conversation）；
总字符数不超过 WIKI_INDEX_MAX_CHARS，超限时从尾部减少条目并附省略说明，不截断标签。
"""

from __future__ import annotations

import re

import jieba

from . import constants
from .repo import MemoryRepo, WikiPage

_FIRST_LINE = "以下为最新记忆目录；若上下文中存在更早的记忆目录，一律以本份为准。"
_INTRO_LINE = (
    "这里列的是这位读者过往的偏好、看法与约定索引（不是小说原文设定）；"
    "只按需查阅，不必每轮查询。"
)
_USAGE_LINES: tuple[str, ...] = (
    "使用约定：",
    "1. 需要了解某位读者对某人物/话题的具体看法或过往约定时，调用 read_wiki_page "
    "传入上面的 page_id 读取正文；目录没列出或条目太多、想按主题找读者偏好或本书观点时"
    "调用 search_wiki 按主题检索记忆页；需要回忆历史对话原话时调用 search_conversation；"
    "未读正文前只把目录摘要作弱参考，不展开编造细节。",
    "2. user 页跨书适用；book 页只对当前这本书适用，不带去套其他书，"
    "也不替代 search_text / read_chapter 对原著事实的查证。",
    "3. 记忆是过往备忘，读者当轮说的话永远优先；读者明确说“记住……”时"
    "请走显式记忆工具 save_memory，不要只口头答应。",
)
_WHITESPACE_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[\W_]+")


def _flatten_text(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()


def _format_item(page: WikiPage) -> str:
    title = _flatten_text(page.title)
    summary = _flatten_text(page.summary)
    return f"- [{page.id}] {title}：{summary}"


def _candidate_tokens(text: str) -> set[str]:
    tokens: set[str] = set()
    for raw in jieba.lcut(text.lower()):
        token = raw.strip()
        if len(token) < 2:
            continue
        if token in constants.CANDIDATE_STOPWORDS:
            continue
        if _PUNCT_RE.fullmatch(token):
            continue
        tokens.add(token)
    return tokens


class WikiStore:
    """记忆 wiki 的领域门面（薄封装在 MemoryRepo 之上）。"""

    def __init__(self, repo: MemoryRepo) -> None:
        self._repo = repo

    # ------------------------------------------------------------------
    # 目录读取与渲染
    # ------------------------------------------------------------------

    def list_index(
        self, current_book_id: str | None
    ) -> tuple[list[WikiPage], list[WikiPage]]:
        return self._repo.list_pages_for_index(
            current_book_id=current_book_id,
            max_user=constants.WIKI_INDEX_MAX_USER_ITEMS,
            max_book=constants.WIKI_INDEX_MAX_BOOK_ITEMS,
        )

    def render_index(
        self, current_book_id: str | None, book_title: str | None = None
    ) -> str:
        user_pages = list(self._repo.list_active_pages(scope="user", book_id=None))
        book_pages: list[WikiPage] = []
        if current_book_id is not None:
            book_pages = list(
                self._repo.list_active_pages(scope="book", book_id=current_book_id)
            )
        user_shown = user_pages[: constants.WIKI_INDEX_MAX_USER_ITEMS]
        book_shown = book_pages[: constants.WIKI_INDEX_MAX_BOOK_ITEMS]
        if not user_shown and not book_shown:
            return ""
        omitted = (len(user_pages) - len(user_shown)) + (
            len(book_pages) - len(book_shown)
        )
        book_label = _flatten_text(book_title) if book_title else ""
        if not book_label:
            book_label = _flatten_text(current_book_id or "")
        while True:
            text = self._render_snapshot(user_shown, book_shown, book_label, omitted)
            if len(text) <= constants.WIKI_INDEX_MAX_CHARS:
                return text
            if len(book_shown) > 1:
                book_shown = book_shown[:-1]
                omitted += 1
            elif len(user_shown) > 1:
                user_shown = user_shown[:-1]
                omitted += 1
            elif book_shown:
                omitted += len(book_shown)
                book_shown = []
            elif user_shown:
                omitted += len(user_shown)
                user_shown = []
            else:
                return text

    @staticmethod
    def _render_snapshot(
        user_pages: list[WikiPage],
        book_pages: list[WikiPage],
        book_label: str,
        omitted: int,
    ) -> str:
        lines: list[str] = [_FIRST_LINE, _INTRO_LINE, ""]
        if user_pages:
            lines.append('<user_wiki_index label="跨书通用：读者偏好与约定">')
            lines.extend(_format_item(page) for page in user_pages)
            lines.append("</user_wiki_index>")
            lines.append("")
        if book_pages:
            lines.append(
                f'<book_wiki_index label="当前这本书：{book_label}（仅本书适用）">'
            )
            lines.extend(_format_item(page) for page in book_pages)
            lines.append("</book_wiki_index>")
            lines.append("")
        lines.extend(_USAGE_LINES)
        if omitted > 0:
            lines.append(f"…（目录较长，已省略 {omitted} 个条目；可按主题检索或直接询问。）")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # 候选页预筛
    # ------------------------------------------------------------------

    def select_candidate_pages(
        self,
        *,
        book_id: str | None,
        batch_text: str,
        max_pages: int,
        max_total_chars: int,
    ) -> list[WikiPage]:
        if max_pages <= 0:
            return []
        pool: list[WikiPage] = list(
            self._repo.list_active_pages(scope="user", book_id=None)
        )
        if book_id is not None:
            pool.extend(self._repo.list_active_pages(scope="book", book_id=book_id))
        if not pool:
            return []
        batch_tokens = _candidate_tokens(batch_text)
        hit_counts: dict[str, int] = {}
        for page in pool:
            page_tokens = _candidate_tokens(f"{page.title} {page.summary}")
            hit_counts[page.id] = len(page_tokens & batch_tokens)
        positive = [page for page in pool if hit_counts[page.id] > 0]
        positive.sort(key=lambda p: (-hit_counts[p.id], -p.updated_at_ms, p.id))
        ordered = list(positive)
        fill_target = min(max_pages, constants.B_MIN_CANDIDATE_FILL)
        if len(positive) < fill_target:
            zero_hit = [page for page in pool if hit_counts[page.id] == 0]
            zero_hit.sort(key=lambda p: (-p.updated_at_ms, p.id))
            target_total = len(pool) if len(pool) <= max_pages else max_pages
            remaining = max(target_total - len(positive), 0)
            ordered.extend(zero_hit[:remaining])
        selected: list[WikiPage] = []
        used_chars = 0
        for page in ordered:
            if len(selected) >= max_pages:
                break
            body_chars = len(page.body_markdown)
            if used_chars + body_chars > max_total_chars:
                continue
            selected.append(page)
            used_chars += body_chars
        return selected

    # ------------------------------------------------------------------
    # 显式保存
    # ------------------------------------------------------------------

    def explicit_save(
        self,
        *,
        scope: str,
        book_id: str | None,
        target_page_id: str | None,
        title: str,
        summary: str,
        body_markdown: str,
        now_ms: int,
    ) -> tuple[WikiPage, bool]:
        return self._repo.explicit_upsert(
            scope=scope,
            book_id=book_id,
            target_page_id=target_page_id,
            title=title,
            summary=summary,
            body_markdown=body_markdown,
            now_ms=now_ms,
        )


__all__ = ["WikiStore"]
