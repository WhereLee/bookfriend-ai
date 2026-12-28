"""Independent acceptance contracts for memory P1.2 wiki store and transaction semantics.

Contract anchors:
- docs/memory-coding-spec.md §6.2 2/3/4（apply_extraction_result 事务、explicit_upsert、WikiStore）
- docs/memory-coding-spec.md §6.4 WikiStore 门面（select_candidate_pages / 目录渲染 / explicit_save）
- docs/memory-coding-spec.md §10.5 目录快照模板与空态/截断规则
- docs/memory-coding-spec.md §10.5 目录快照契约
- docs/memory-coding-spec.md §13.2 事务与 wiki（P1.2）锚点
- docs/memory-development-plan.md §4 P1.2
"""

from __future__ import annotations

from typing import Any

import pytest

_FIRST_LINE = "以下为最新记忆目录；若上下文中存在更早的记忆目录，一律以本份为准。"
_EMPTY_BODY_WORDS = (
    "省略",
    "截断",
    "未展示",
    "未显示",
    "仅展示",
    "仅显示",
    "仅列出",
    "未展开",
    "其余",
    "更多",
    "还有",
    "…",
)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _explicit(
    repo: Any,
    *,
    scope: str,
    book_id: str | None,
    title: str,
    summary: str = "摘要",
    body: str = "正文",
    now_ms: int = 1_000,
):
    page, created = repo.explicit_upsert(
        scope=scope,
        book_id=book_id,
        target_page_id=None,
        title=title,
        summary=summary,
        body_markdown=body,
        now_ms=now_ms,
    )
    assert created is True
    return page


def _auto_page(
    repo: Any,
    *,
    scope: str = "book",
    book_id: str | None = "book-A",
    title: str,
    summary: str = "摘要",
    body: str = "正文",
    now_ms: int = 1_000,
):
    from bookfriend.novel_app.memory.repo import MemoryOperationInput

    op = MemoryOperationInput(
        action="create",
        scope=scope,
        book_id=book_id,
        target_page_id=None,
        title=title,
        summary=summary,
        body_markdown=body,
        reason=None,
    )
    pages = repo.apply_extraction_result(
        operations=[op],
        expected_versions={},
        message_ids_to_mark=[],
        prompt_version="memory-b-v0.1",
        now_ms=now_ms,
    )
    assert len(pages) == 1
    return pages[0]


def _retire_auto(repo: Any, page: Any, *, now_ms: int = 2_000) -> None:
    from bookfriend.novel_app.memory.repo import MemoryOperationInput

    op = MemoryOperationInput(
        action="retire",
        scope=page.scope,
        book_id=page.book_id,
        target_page_id=page.id,
        title=None,
        summary=None,
        body_markdown=None,
        reason="测试废止",
    )
    repo.apply_extraction_result(
        operations=[op],
        expected_versions={page.id: page.version},
        message_ids_to_mark=[],
        prompt_version="memory-b-v0.1",
        now_ms=now_ms,
    )


def _row(
    session_id: str,
    seq: int,
    turn_index: int,
    role: str,
    kind: str,
    content: str,
    *,
    book_id: str | None = "book-A",
):
    from bookfriend.novel_app.memory.repo import DialogueMessageInput

    return DialogueMessageInput(
        session_id=session_id,
        seq=seq,
        book_id=book_id,
        turn_index=turn_index,
        role=role,
        kind=kind,
        content=content,
        created_at_ms=1_000,
    )


def _seed_messages(repo: Any, *, book_id: str = "book-A") -> list[int]:
    rows = [
        _row("s1", 0, 1, "user", "user", "读者明确说请记住", book_id=book_id),
        _row("s1", 1, 1, "assistant", "reply", "好的记住了", book_id=book_id),
    ]
    inserted = repo.insert_messages_and_advance_cursor(
        session_id="s1",
        book_id=book_id,
        rows=rows,
        next_last_seq=1,
        now_ms=1_000,
    )
    assert inserted == 2
    batch = repo.fetch_unprocessed_batch(
        book_id=book_id,
        max_messages=100,
        max_dialogue_chars=100_000,
        context_per_message_chars=6_000,
    )
    return [message.id for message in batch]


def _store(repo: Any):
    from bookfriend.novel_app.memory.wiki_store import WikiStore

    return WikiStore(repo)


def _has_omission_marker(text: str) -> bool:
    return any(word in text for word in _EMPTY_BODY_WORDS)


# ---------------------------------------------------------------------------
# A. WikiStore.render_index（§6.4 / §10.5 / 设计文档 §2.6（6））
# ---------------------------------------------------------------------------


def test_render_index_returns_empty_string_when_both_groups_empty() -> None:
    """锚点：memory-coding-spec §10.5（user 与 book 两组目录均为空时 render_index 返回空字符串）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    store = _store(repo)
    assert store.render_index(None) == ""
    assert store.render_index("book-A") == ""
    assert store.render_index("book-A", book_title="射雕英雄传") == ""


def test_render_index_user_only_group_omits_book_block_and_lists_tools() -> None:
    """锚点：memory-coding-spec §10.5 / 设计文档 §2.6（6）（仅有 user 页时不渲染 book 块；固定首行；工具名 read_wiki_page 与 search_conversation）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    user_page = _explicit(
        repo,
        scope="user",
        book_id=None,
        title="跨书阅读偏好",
        summary="读者偏爱对照式分析",
        body="正文内容",
        now_ms=1_000,
    )
    store = _store(repo)
    text = store.render_index(None)
    assert isinstance(text, str) and text != ""
    assert text.startswith(_FIRST_LINE)
    assert "<user_wiki_index label=" in text and "</user_wiki_index>" in text
    assert "<book_wiki_index label=" not in text
    assert user_page.id in text
    assert "跨书阅读偏好" in text
    assert "读者偏爱对照式分析" in text
    assert "read_wiki_page" in text
    assert "search_conversation" in text
    assert "search_wiki" in text

    text_with_book = store.render_index("book-A")
    assert "<user_wiki_index label=" in text_with_book
    assert "<book_wiki_index label=" not in text_with_book
    assert user_page.id in text_with_book


def test_render_index_with_current_book_renders_user_then_book_groups() -> None:
    """锚点：memory-coding-spec §10.5 / 设计文档 §2.6（6）（有当前书页时同时渲染 user 与 book 两组，book 组带书名，user 组在前）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    user_page = _explicit(
        repo,
        scope="user",
        book_id=None,
        title="跨书通用页",
        summary="用户组摘要",
        now_ms=1_000,
    )
    book_a_page = _explicit(
        repo,
        scope="book",
        book_id="book-A",
        title="本书专属页",
        summary="本书组摘要",
        now_ms=2_000,
    )
    book_b_page = _explicit(
        repo,
        scope="book",
        book_id="book-B",
        title="别的书专属页",
        summary="不应出现",
        now_ms=3_000,
    )
    store = _store(repo)
    text = store.render_index("book-A", book_title="射雕英雄传")
    assert text.startswith(_FIRST_LINE)
    assert "<user_wiki_index label=" in text and "</user_wiki_index>" in text
    assert "<book_wiki_index label=" in text and "</book_wiki_index>" in text
    assert text.index("<user_wiki_index label=") < text.index("<book_wiki_index label=")
    assert user_page.id in text and "跨书通用页" in text and "用户组摘要" in text
    assert book_a_page.id in text and "本书专属页" in text and "本书组摘要" in text
    assert "射雕英雄传" in text
    assert book_b_page.id not in text
    assert "别的书专属页" not in text
    assert "read_wiki_page" in text
    assert "search_conversation" in text
    assert "search_wiki" in text


def test_render_index_limits_user_items_to_20_and_book_items_to_30() -> None:
    """锚点：memory-coding-spec §4.2 WIKI_INDEX_MAX_USER_ITEMS=20 / WIKI_INDEX_MAX_BOOK_ITEMS=30（超限截断并附省略说明）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    user_pages = [
        _explicit(
            repo,
            scope="user",
            book_id=None,
            title=f"用户条目{index:02d}",
            summary="用户组摘要",
            body="正文",
            now_ms=1_000 + index,
        )
        for index in range(25)
    ]
    book_pages = [
        _explicit(
            repo,
            scope="book",
            book_id="book-A",
            title=f"本书记忆条目{index:02d}",
            summary="本书组摘要",
            body="正文",
            now_ms=1_000 + index,
        )
        for index in range(35)
    ]
    store = _store(repo)

    user_render = store.render_index(None)
    user_visible = sorted(user_pages, key=lambda p: (-p.updated_at_ms, p.id))[:20]
    user_hidden = sorted(user_pages, key=lambda p: (-p.updated_at_ms, p.id))[20:]
    shown_user_ids = {page.id for page in user_pages if page.id in user_render}
    assert len(shown_user_ids) == 20
    assert shown_user_ids == {page.id for page in user_visible}
    for page in user_visible:
        assert page.title in user_render
    for page in user_hidden:
        assert page.id not in user_render
        assert page.title not in user_render
    assert _has_omission_marker(user_render)
    assert "<user_wiki_index label=" in user_render and "</user_wiki_index>" in user_render
    assert "<book_wiki_index label=" not in user_render

    book_render = store.render_index("book-A", book_title="射雕英雄传")
    book_visible = sorted(book_pages, key=lambda p: (-p.updated_at_ms, p.id))[:30]
    book_hidden = sorted(book_pages, key=lambda p: (-p.updated_at_ms, p.id))[30:]
    shown_book_ids = {page.id for page in book_pages if page.id in book_render}
    assert len(shown_book_ids) == 30
    assert shown_book_ids == {page.id for page in book_visible}
    for page in book_hidden:
        assert page.id not in book_render
        assert page.title not in book_render
    assert _has_omission_marker(book_render)
    assert "<book_wiki_index label=" in book_render and "</book_wiki_index>" in book_render
    assert "<user_wiki_index label=" in book_render and "</user_wiki_index>" in book_render


def test_render_index_respects_total_char_budget_6000_without_breaking_tags() -> None:
    """锚点：memory-coding-spec §4.2 WIKI_INDEX_MAX_CHARS=6000（总字符数不超 6000、优先截断尾部条目并附省略说明、不截断单行 XML 标签）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    user_pages = [
        _explicit(
            repo,
            scope="user",
            book_id=None,
            title=f"长用户条目{index:02d}",
            summary="概" + ("甲" * 119),
            body="正文",
            now_ms=1_000 + index,
        )
        for index in range(20)
    ]
    book_pages = [
        _explicit(
            repo,
            scope="book",
            book_id="book-A",
            title=f"长书条目{index:02d}",
            summary="综" + ("乙" * 119),
            body="正文",
            now_ms=1_000 + index,
        )
        for index in range(30)
    ]
    store = _store(repo)
    text = store.render_index("book-A", book_title="射雕英雄传")
    newest_user = sorted(user_pages, key=lambda p: (-p.updated_at_ms, p.id))[0]
    newest_book = sorted(book_pages, key=lambda p: (-p.updated_at_ms, p.id))[0]
    oldest_book = sorted(book_pages, key=lambda p: (-p.updated_at_ms, p.id))[-1]

    assert len(text) <= 6000
    assert text.startswith(_FIRST_LINE)
    assert text.count("<user_wiki_index label=") == 1
    assert text.count("</user_wiki_index>") >= 1
    assert text.count("<book_wiki_index label=") == 1
    assert text.count("</book_wiki_index>") >= 1
    user_open = text.index("<user_wiki_index label=")
    user_close = text.index("</user_wiki_index>")
    book_open = text.index("<book_wiki_index label=")
    book_close = text.index("</book_wiki_index>")
    assert user_open < user_close < book_open < book_close
    assert user_close > text.index(newest_user.title)
    assert book_close > text.index(newest_book.title)
    assert newest_user.title in text
    assert newest_book.title in text
    assert oldest_book.title not in text
    assert oldest_book.id not in text
    assert _has_omission_marker(text)


def test_render_index_flattens_newlines_in_title_and_summary() -> None:
    """锚点：memory-coding-spec §10.5 / 设计文档 §2.6（6）（title/summary 换行压平为单个空格，单行条目不被换行拆散）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    page = _explicit(
        repo,
        scope="user",
        book_id=None,
        title="标题\n副标题",
        summary="第一行\n第二行",
        body="正文",
        now_ms=1_000,
    )
    store = _store(repo)
    text = store.render_index(None)
    assert page.id in text
    assert "标题\n副标题" not in text
    assert "第一行\n第二行" not in text
    assert "标题 副标题" in text
    assert "第一行 第二行" in text


def test_render_index_only_renders_active_pages_and_excludes_other_books() -> None:
    """锚点：memory-coding-spec §6.2 2 / §10.5（目录只渲染 active 页；别书的 book 页不出现）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    active_user = _explicit(
        repo,
        scope="user",
        book_id=None,
        title="激活用户页",
        summary="用户摘要",
        now_ms=1_000,
    )
    active_book_a = _explicit(
        repo,
        scope="book",
        book_id="book-A",
        title="当前书激活页",
        summary="本书摘要",
        now_ms=2_000,
    )
    other_book = _explicit(
        repo,
        scope="book",
        book_id="book-B",
        title="别的书页",
        summary="别的书摘要",
        now_ms=3_000,
    )
    retired_book_a = _auto_page(
        repo,
        scope="book",
        book_id="book-A",
        title="已废止本书页",
        summary="废止摘要",
        now_ms=4_000,
    )
    _retire_auto(repo, retired_book_a, now_ms=5_000)

    store = _store(repo)
    text = store.render_index("book-A", book_title="射雕英雄传")
    assert active_user.id in text and "激活用户页" in text
    assert active_book_a.id in text and "当前书激活页" in text
    assert retired_book_a.id not in text
    assert "已废止本书页" not in text
    assert other_book.id not in text
    assert "别的书页" not in text

    none_text = store.render_index(None)
    assert active_user.id in none_text
    assert active_book_a.id not in none_text
    assert other_book.id not in none_text
    assert "<book_wiki_index label=" not in none_text


# ---------------------------------------------------------------------------
# B. WikiStore.list_index
# ---------------------------------------------------------------------------


def test_list_index_returns_user_and_current_book_groups_only() -> None:
    """锚点：memory-coding-spec §6.4（list_index 返回 (user 组, 当前 book 组)，其他书不混入，空 book_id 时 book 组为 []；排序 updated_at_ms DESC, id ASC）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo, WikiPage

    repo = InMemoryMemoryRepo()
    user_one = _explicit(
        repo, scope="user", book_id=None, title="用户页一", now_ms=1_000
    )
    user_two = _explicit(
        repo, scope="user", book_id=None, title="用户页二", now_ms=3_000
    )
    book_a_one = _explicit(
        repo, scope="book", book_id="book-A", title="书A页一", now_ms=2_000
    )
    book_a_two = _explicit(
        repo, scope="book", book_id="book-A", title="书A页二", now_ms=2_000
    )
    book_b = _explicit(
        repo, scope="book", book_id="book-B", title="书B页", now_ms=5_000
    )
    retired_user = _auto_page(
        repo, scope="user", book_id=None, title="废止用户页", now_ms=6_000
    )
    _retire_auto(repo, retired_user, now_ms=7_000)

    store = _store(repo)

    def ordered(pages: list[WikiPage]) -> list[str]:
        return [p.id for p in sorted(pages, key=lambda p: (-p.updated_at_ms, p.id))]

    user_group, book_group = store.list_index("book-A")
    assert all(isinstance(p, WikiPage) for p in user_group)
    assert all(isinstance(p, WikiPage) for p in book_group)
    assert {p.id for p in user_group} == {user_one.id, user_two.id}
    assert [p.id for p in user_group] == ordered([user_one, user_two])
    assert {p.id for p in book_group} == {book_a_one.id, book_a_two.id}
    assert [p.id for p in book_group] == ordered([book_a_one, book_a_two])
    assert book_b.id not in {p.id for p in book_group}
    assert retired_user.id not in {p.id for p in user_group}

    none_user, none_book = store.list_index(None)
    assert {p.id for p in none_user} == {user_one.id, user_two.id}
    assert none_book == []


# ---------------------------------------------------------------------------
# C. WikiStore.select_candidate_pages（§6.4）
# ---------------------------------------------------------------------------


def test_select_candidate_pages_scores_keyword_hits_and_excludes_other_books() -> None:
    """锚点：memory-coding-spec §6.4（候选池=全部活跃 user 页+当前书活跃 book 页；关键词交集命中数降序，同分 updated_at_ms DESC, id ASC；其他书高分页绝不出现）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo, WikiPage

    repo = InMemoryMemoryRepo()
    user_page = _explicit(
        repo,
        scope="user",
        book_id=None,
        title="阅读偏好",
        summary="读者偏好 小说 情节",
        body="用户正文",
        now_ms=2_000,
    )
    hit_three = _explicit(
        repo,
        scope="book",
        book_id="book-A",
        title="人物档案：大理旧事",
        summary="大理 人物 武侠 记忆",
        body="三命中正文",
        now_ms=1_000,
    )
    hit_two = _explicit(
        repo,
        scope="book",
        book_id="book-A",
        title="阅读偏好",
        summary="读者偏好 小说 情节",
        body="两命中正文",
        now_ms=3_000,
    )
    zero_hit = _explicit(
        repo,
        scope="book",
        book_id="book-A",
        title="无关散步",
        summary="今天天气很好去公园散步",
        body="零命中正文",
        now_ms=500,
    )
    other_book = _explicit(
        repo,
        scope="book",
        book_id="book-B",
        title="人物档案：大理旧事",
        summary="大理 人物 武侠 记忆 小说 偏好",
        body="别书高分正文",
        now_ms=9_000,
    )
    retired_user = _auto_page(
        repo,
        scope="user",
        book_id=None,
        title="废止的高分页",
        summary="大理 人物 记忆 小说 偏好",
        now_ms=10_000,
    )
    _retire_auto(repo, retired_user, now_ms=11_000)

    store = _store(repo)
    batch_text = "大理 人物 记忆 小说 偏好"
    candidates = store.select_candidate_pages(
        book_id="book-A",
        batch_text=batch_text,
        max_pages=12,
        max_total_chars=100_000,
    )
    assert all(isinstance(page, WikiPage) for page in candidates)
    candidate_ids = [page.id for page in candidates]
    assert other_book.id not in candidate_ids
    assert retired_user.id not in candidate_ids
    assert zero_hit.id not in candidate_ids
    assert candidate_ids == [hit_three.id, hit_two.id, user_page.id]

    top_two = store.select_candidate_pages(
        book_id="book-A",
        batch_text=batch_text,
        max_pages=2,
        max_total_chars=100_000,
    )
    assert [page.id for page in top_two] == [hit_three.id, hit_two.id]

    user_only = store.select_candidate_pages(
        book_id=None,
        batch_text=batch_text,
        max_pages=12,
        max_total_chars=100_000,
    )
    user_only_ids = [page.id for page in user_only]
    assert user_page.id in user_only_ids
    assert hit_three.id not in user_only_ids
    assert hit_two.id not in user_only_ids
    assert other_book.id not in user_only_ids


def test_select_candidate_pages_zero_hit_fills_recent_pages_up_to_three() -> None:
    """锚点：memory-coding-spec §6.4 / §4.2 B_MIN_CANDIDATE_FILL=3（零命中时按最近更新补足，排序 updated_at_ms DESC, id ASC，max_pages 上限不突破）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo, WikiPage

    repo = InMemoryMemoryRepo()
    pages = [
        _explicit(
            repo,
            scope="book",
            book_id="book-A",
            title=f"无关条目{index}",
            summary="今天天气很好去公园散步",
            body="正文",
            now_ms=100 * index,
        )
        for index in range(1, 6)
    ]
    store = _store(repo)

    filled = store.select_candidate_pages(
        book_id="book-A",
        batch_text="量子力学 相对论",
        max_pages=12,
        max_total_chars=100_000,
    )
    assert len(filled) >= 3
    assert all(isinstance(page, WikiPage) for page in filled)
    ordered = sorted(pages, key=lambda p: (-p.updated_at_ms, p.id))
    assert [page.id for page in filled] == [page.id for page in ordered][: len(filled)]
    assert {page.id for page in filled} <= {page.id for page in pages}

    capped = store.select_candidate_pages(
        book_id="book-A",
        batch_text="量子力学 相对论",
        max_pages=2,
        max_total_chars=100_000,
    )
    assert len(capped) <= 2
    assert [page.id for page in capped] == [page.id for page in ordered][: len(capped)]


def test_select_candidate_pages_skips_pages_over_char_budget_without_truncating_body() -> None:
    """锚点：memory-coding-spec §6.4（累加 len(body_markdown) 超过 max_total_chars 的页跳过不截断，其后的短页仍可入选）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    long_page = _explicit(
        repo,
        scope="book",
        book_id="book-A",
        title="人物档案长页",
        summary="大理 人物 记忆 小说 偏好",
        body="长" * 2_000,
        now_ms=2_000,
    )
    short_page = _explicit(
        repo,
        scope="book",
        book_id="book-A",
        title="大理短页",
        summary="大理",
        body="短" * 50,
        now_ms=1_000,
    )
    store = _store(repo)
    selected = store.select_candidate_pages(
        book_id="book-A",
        batch_text="大理 人物 记忆 小说 偏好",
        max_pages=12,
        max_total_chars=500,
    )
    selected_ids = [page.id for page in selected]
    assert short_page.id in selected_ids
    assert long_page.id not in selected_ids
    assert selected_ids == [short_page.id]


def test_select_candidate_pages_enforces_max_pages() -> None:
    """锚点：memory-coding-spec §6.4（最多返回 max_pages 个候选页；同命中数按 updated_at_ms DESC, id ASC）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    pages = [
        _explicit(
            repo,
            scope="book",
            book_id="book-A",
            title=f"条目{index}",
            summary="大理",
            body="正文",
            now_ms=100 * index,
        )
        for index in range(1, 6)
    ]
    store = _store(repo)
    selected = store.select_candidate_pages(
        book_id="book-A",
        batch_text="大理",
        max_pages=3,
        max_total_chars=100_000,
    )
    expected = sorted(pages, key=lambda p: (-p.updated_at_ms, p.id))[:3]
    assert len(selected) == 3
    assert [page.id for page in selected] == [page.id for page in expected]


# ---------------------------------------------------------------------------
# D. WikiStore.explicit_save 透传 repo.explicit_upsert
# ---------------------------------------------------------------------------


def test_explicit_save_passes_through_upsert_semantics_and_returns_created_flags() -> None:
    """锚点：memory-coding-spec §6.4 / §6.2 3（explicit_save 透传 explicit_upsert：新建 created=True、同名合并 created=False、origin=explicit、version+1、指定 target 更新升级）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo, WikiPage

    repo = InMemoryMemoryRepo()
    store = _store(repo)

    page, created = store.explicit_save(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="显式约定",
        summary="显式摘要一",
        body_markdown="显式正文一",
        now_ms=1_000,
    )
    assert created is True
    assert isinstance(page, WikiPage)
    assert page.origin == "explicit"
    assert page.status == "active"
    assert page.version == 1
    assert page.scope == "book" and page.book_id == "book-A"
    assert page.created_at_ms == 1_000
    assert page.updated_at_ms == 1_000
    stored = repo.get_page(page.id, current_book_id="book-A")
    assert stored.title == "显式约定"
    assert stored.summary == "显式摘要一"
    assert stored.body_markdown == "显式正文一"
    assert stored.origin == "explicit"

    merged, created_again = store.explicit_save(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="显式约定",
        summary="显式摘要二",
        body_markdown="显式正文二",
        now_ms=2_000,
    )
    assert created_again is False
    assert merged.id == page.id
    assert merged.version == 2
    assert merged.origin == "explicit"
    assert merged.summary == "显式摘要二"
    assert merged.body_markdown == "显式正文二"
    assert merged.updated_at_ms == 2_000
    assert merged.created_at_ms == 1_000

    other_book, other_created = store.explicit_save(
        scope="book",
        book_id="book-B",
        target_page_id=None,
        title="显式约定",
        summary="s",
        body_markdown="b",
        now_ms=3_000,
    )
    assert other_created is True
    assert other_book.id != page.id
    assert other_book.book_id == "book-B"

    auto_page = _auto_page(
        repo,
        scope="book",
        book_id="book-A",
        title="自动生成页",
        summary="自动摘要",
        body="自动正文",
        now_ms=4_000,
    )
    upgraded, upgraded_created = store.explicit_save(
        scope="book",
        book_id="book-A",
        target_page_id=auto_page.id,
        title="显式改名页",
        summary="显式摘要三",
        body_markdown="显式正文三",
        now_ms=5_000,
    )
    assert upgraded_created is False
    assert upgraded.id == auto_page.id
    assert upgraded.version == 2
    assert upgraded.origin == "explicit"
    assert upgraded.title == "显式改名页"
    assert upgraded.body_markdown == "显式正文三"
    upgraded_stored = repo.get_page(auto_page.id, current_book_id="book-A")
    assert upgraded_stored.origin == "explicit"
    assert upgraded_stored.version == 2


# ---------------------------------------------------------------------------
# E. P1.2 §13.2 事务与 wiki 锚点（InMemoryMemoryRepo）
# ---------------------------------------------------------------------------


def test_p12_explicit_upsert_same_title_twice_merges_same_id_explicit_version_two() -> None:
    """锚点：memory-coding-spec §13.2 事务与 wiki（P1.2）锚点（explicit_upsert 同 (scope, book_id, title) 两次：同 id、第二次 created=False、origin='explicit'、version=2）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    first, first_created = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="读者明确要求记住的约定",
        summary="第一次摘要",
        body_markdown="第一次正文",
        now_ms=1_000,
    )
    assert first_created is True
    assert first.origin == "explicit"
    assert first.version == 1

    second, second_created = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="读者明确要求记住的约定",
        summary="第二次摘要",
        body_markdown="第二次正文",
        now_ms=2_000,
    )
    assert second_created is False
    assert second.id == first.id
    assert second.origin == "explicit"
    assert second.version == 2
    assert second.summary == "第二次摘要"
    assert second.body_markdown == "第二次正文"
    assert second.created_at_ms == 1_000
    assert second.updated_at_ms == 2_000

    active_pages, total = repo.list_wiki_pages(
        scope="book", status="active", limit=100, offset=0
    )
    assert total == 1
    assert [page.id for page in active_pages] == [first.id]


def test_p12_apply_extraction_result_protects_explicit_and_rolls_back_whole_batch() -> None:
    """锚点：memory-coding-spec §13.2 事务与 wiki（P1.2）锚点（B 对 explicit 页 update/retire 抛保护异常；同批合法 create 一起回滚；消息 memory_processed 仍为 0）。"""
    from bookfriend.novel_app.memory.repo import (
        InMemoryMemoryRepo,
        MemoryOperationInput,
        MemoryRepoProtectedError,
    )

    repo = InMemoryMemoryRepo()
    message_ids = _seed_messages(repo)
    explicit_page, created = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="用户亲口约定",
        summary="显式摘要",
        body_markdown="显式正文",
        now_ms=1_000,
    )
    assert created is True

    for protected_op in (
        MemoryOperationInput(
            action="update",
            scope="book",
            book_id="book-A",
            target_page_id=explicit_page.id,
            title="篡改",
            summary="篡改",
            body_markdown="篡改",
            reason=None,
        ),
        MemoryOperationInput(
            action="retire",
            scope="book",
            book_id="book-A",
            target_page_id=explicit_page.id,
            title=None,
            summary=None,
            body_markdown=None,
            reason="试图废止显式页",
        ),
    ):
        operations = [
            MemoryOperationInput(
                action="create",
                scope="book",
                book_id="book-A",
                target_page_id=None,
                title="同批合法新建页",
                summary="不应写入",
                body_markdown="不应写入",
                reason=None,
            ),
            protected_op,
        ]
        with pytest.raises(MemoryRepoProtectedError):
            repo.apply_extraction_result(
                operations=operations,
                expected_versions={explicit_page.id: explicit_page.version},
                message_ids_to_mark=message_ids,
                prompt_version="memory-b-v0.1",
                now_ms=2_000,
            )
        pages, total = repo.list_wiki_pages(scope=None, status=None, limit=100, offset=0)
        assert total == 1
        assert [page.id for page in pages] == [explicit_page.id]
        current = repo.get_page(explicit_page.id, current_book_id="book-A")
        assert current.status == "active"
        assert current.version == 1
        assert current.body_markdown == "显式正文"
        marked = repo.get_conversations_by_ids(message_ids)
        assert [message.memory_processed for message in marked] == [0, 0]
        assert repo.count_unprocessed_closed_turns().get("book-A") == 1


def test_p12_expected_version_conflict_rolls_back_batch() -> None:
    """锚点：memory-coding-spec §13.2 事务与 wiki（P1.2）锚点（expected_versions 过期抛 MemoryRepoConflictError 且整批回滚）。"""
    from bookfriend.novel_app.memory.repo import (
        InMemoryMemoryRepo,
        MemoryOperationInput,
        MemoryRepoConflictError,
    )

    repo = InMemoryMemoryRepo()
    message_ids = _seed_messages(repo)
    target = _auto_page(
        repo,
        scope="book",
        book_id="book-A",
        title="自动页",
        summary="原摘要",
        body="原正文",
        now_ms=1_000,
    )
    conflict_create = MemoryOperationInput(
        action="create",
        scope="user",
        book_id=None,
        target_page_id=None,
        title="冲突批次里的新建页",
        summary="不应写入",
        body_markdown="不应写入",
        reason=None,
    )
    stale_update = MemoryOperationInput(
        action="update",
        scope="book",
        book_id="book-A",
        target_page_id=target.id,
        title="更新标题",
        summary="更新摘要",
        body_markdown="更新正文",
        reason=None,
    )
    with pytest.raises(MemoryRepoConflictError):
        repo.apply_extraction_result(
            operations=[conflict_create, stale_update],
            expected_versions={target.id: 0},
            message_ids_to_mark=message_ids,
            prompt_version="memory-b-v0.1",
            now_ms=2_000,
        )

    pages, total = repo.list_wiki_pages(scope=None, status=None, limit=100, offset=0)
    assert total == 1
    assert [page.id for page in pages] == [target.id]
    current = repo.get_page(target.id, current_book_id="book-A")
    assert current.version == 1
    assert current.title == "自动页"
    assert current.body_markdown == "原正文"
    assert [m.memory_processed for m in repo.get_conversations_by_ids(message_ids)] == [0, 0]
    assert repo.count_unprocessed_closed_turns().get("book-A") == 1


def test_p12_get_page_cross_book_raises_not_found_and_update_scope_mismatch_conflicts() -> None:
    """锚点：memory-coding-spec §13.2 事务与 wiki（P1.2）锚点（get_page 跨 book_id 抛 MemoryPageNotFoundError；update 改 scope/book_id 抛 MemoryRepoConflictError）。"""
    from bookfriend.novel_app.memory.repo import (
        InMemoryMemoryRepo,
        MemoryOperationInput,
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
    )

    repo = InMemoryMemoryRepo()
    book_page = _auto_page(
        repo,
        scope="book",
        book_id="book-A",
        title="本书页",
        summary="原摘要",
        body="原正文",
        now_ms=1_000,
    )
    assert repo.get_page(book_page.id, current_book_id="book-A").id == book_page.id

    with pytest.raises(MemoryPageNotFoundError):
        repo.get_page(book_page.id, current_book_id="book-B")
    with pytest.raises(MemoryPageNotFoundError):
        repo.get_page(book_page.id, current_book_id=None)

    for bad_scope, bad_book_id in (("user", None), ("book", "book-B")):
        bad_update = MemoryOperationInput(
            action="update",
            scope=bad_scope,
            book_id=bad_book_id,
            target_page_id=book_page.id,
            title="换作用域或换书",
            summary="改",
            body_markdown="改",
            reason=None,
        )
        with pytest.raises(MemoryRepoConflictError):
            repo.apply_extraction_result(
                operations=[bad_update],
                expected_versions={book_page.id: 1},
                message_ids_to_mark=[],
                prompt_version="memory-b-v0.1",
                now_ms=2_000,
            )
        unchanged = repo.get_page(book_page.id, current_book_id="book-A")
        assert unchanged.version == 1
        assert unchanged.scope == "book"
        assert unchanged.book_id == "book-A"
        assert unchanged.title == "本书页"
        assert unchanged.body_markdown == "原正文"


def test_wiki_store_candidates_and_repo_allowed_updates_share_current_book_boundary() -> None:
    """锚点：memory-coding-spec §6.4 / §13.2 事务与 wiki（P1.2）（候选页只含当前书；B 只能更新候选页：候选页更新成功，别书页借当前书作用域更新冲突）。"""
    from bookfriend.novel_app.memory.repo import (
        InMemoryMemoryRepo,
        MemoryOperationInput,
        MemoryRepoConflictError,
    )

    repo = InMemoryMemoryRepo()
    user_candidate = _auto_page(
        repo,
        scope="user",
        book_id=None,
        title="跨书偏好",
        summary="读者偏好 小说 情节",
        body="用户页正文",
        now_ms=1_000,
    )
    current_book_candidate = _auto_page(
        repo,
        scope="book",
        book_id="book-A",
        title="人物档案：大理旧事",
        summary="大理 人物 记忆",
        body="本书页正文",
        now_ms=2_000,
    )
    other_book_page = _auto_page(
        repo,
        scope="book",
        book_id="book-B",
        title="别书档案：大理旧事",
        summary="大理 人物 记忆 小说 偏好",
        body="别书页正文",
        now_ms=3_000,
    )
    store = _store(repo)
    candidates = store.select_candidate_pages(
        book_id="book-A",
        batch_text="大理 人物 记忆 小说 偏好",
        max_pages=12,
        max_total_chars=100_000,
    )
    candidate_ids = {page.id for page in candidates}
    assert candidate_ids == {user_candidate.id, current_book_candidate.id}
    assert other_book_page.id not in candidate_ids

    for candidate in candidates:
        update = MemoryOperationInput(
            action="update",
            scope=candidate.scope,
            book_id=candidate.book_id,
            target_page_id=candidate.id,
            title=candidate.title,
            summary=candidate.summary + "（更新）",
            body_markdown=candidate.body_markdown + "\n补充",
            reason=None,
        )
        updated = repo.apply_extraction_result(
            operations=[update],
            expected_versions={candidate.id: candidate.version},
            message_ids_to_mark=[],
            prompt_version="memory-b-v0.1",
            now_ms=4_000,
        )
        assert len(updated) == 1
        assert updated[0].id == candidate.id
        assert updated[0].version == candidate.version + 1

    refreshed = store.select_candidate_pages(
        book_id="book-A",
        batch_text="大理 人物 记忆 小说 偏好",
        max_pages=12,
        max_total_chars=100_000,
    )
    refreshed_by_id = {page.id: page for page in refreshed}
    assert refreshed_by_id[user_candidate.id].version == 2
    assert refreshed_by_id[current_book_candidate.id].version == 2

    other_book_under_current_scope = MemoryOperationInput(
        action="update",
        scope="book",
        book_id="book-A",
        target_page_id=other_book_page.id,
        title="借当前书作用域改别书页",
        summary="改",
        body_markdown="改",
        reason=None,
    )
    with pytest.raises(MemoryRepoConflictError):
        repo.apply_extraction_result(
            operations=[other_book_under_current_scope],
            expected_versions={other_book_page.id: 1},
            message_ids_to_mark=[],
            prompt_version="memory-b-v0.1",
            now_ms=5_000,
        )
    other_book_unchanged = repo.get_page(other_book_page.id, current_book_id="book-B")
    assert other_book_unchanged.version == 1
    assert other_book_unchanged.book_id == "book-B"
