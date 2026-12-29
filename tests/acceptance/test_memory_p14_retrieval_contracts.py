"""独立验收契约：结构化回忆（Schema v6：无 FTS5/jieba/embedding/预标签）。

回忆 = 模型理解问题后按客观字段（scope/session/时间/role/kind/status/游标）翻阅记录。
覆盖 ConversationRecallEngine / WikiBrowseEngine / 两个工具的结构化契约与跨书隔离。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest


def _settings(tmp_path: Path | None):
    from bookfriend.novel_app.memory.config import MemorySettings

    mapping = {"BOOKFRIEND_MEMORY_ENABLED": "true"}
    if tmp_path is not None:
        mapping["BOOKFRIEND_MEMORY_DB_PATH"] = str(tmp_path / "memory.sqlite3")
    return MemorySettings.from_mapping(mapping)


def _seed(repo: Any) -> None:
    from bookfriend.novel_app.memory.repo import DialogueMessageInput

    rows = [
        DialogueMessageInput("s1", 0, "book-A", 1, "user", "user", "第一问：周伯通", 1000),
        DialogueMessageInput("s1", 1, "book-A", 1, "assistant", "progress", "查书播报", 1100),
        DialogueMessageInput("s1", 2, "book-A", 1, "assistant", "reply", "第一答", 1200),
        DialogueMessageInput("s1", 3, "book-A", 2, "user", "user", "第二问：段皇爷", 2000),
        DialogueMessageInput("s2", 0, "book-A", 1, "user", "user", "另一个会话的问题", 1500),
        DialogueMessageInput("s3", 0, "book-B", 1, "user", "user", "别的书的问题", 1800),
        DialogueMessageInput("s4", 0, None, 1, "user", "user", "未绑定书的问题", 1900),
    ]
    repo.commit_ingest_batch(
        session_id="s1", book_id="book-A", rows=[r for r in rows if r.session_id == "s1"],
        next_last_seq=3, byte_offset=0, turn_counter=2, now_ms=1,
    )
    repo.commit_ingest_batch(
        session_id="s2", book_id="book-A", rows=[rows[4]],
        next_last_seq=0, byte_offset=0, turn_counter=1, now_ms=1,
    )
    repo.commit_ingest_batch(
        session_id="s3", book_id="book-B", rows=[rows[5]],
        next_last_seq=0, byte_offset=0, turn_counter=1, now_ms=1,
    )
    repo.commit_ingest_batch(
        session_id="s4", book_id=None, rows=[rows[6]],
        next_last_seq=0, byte_offset=0, turn_counter=1, now_ms=1,
    )


@pytest.fixture(params=["memory", "sqlite"])
def repo(request, tmp_path: Path):
    if request.param == "memory":
        from support.memory_inmemory import InMemoryMemoryRepo

        repo = InMemoryMemoryRepo()
    else:
        from bookfriend.novel_app.memory.db import db_connection, ensure_schema
        from bookfriend.novel_app.memory.sqlite_repo import SqliteMemoryRepo

        settings = _settings(tmp_path)
        with db_connection(settings) as conn:
            ensure_schema(conn)
        repo = SqliteMemoryRepo(settings)
    _seed(repo)
    return repo


def _engine(repo: Any):
    from bookfriend.novel_app.memory.retrieval import ConversationRecallEngine

    return ConversationRecallEngine(repo)


def test_conversation_browse_structured_filters_and_pagination(repo: Any) -> None:
    engine = _engine(repo)
    page1 = engine.browse(
        current_book_id="book-A", scope="book", session_id="s1", role="user",
        after_ms=0, before_ms=10_000, limit=1,
    )
    assert page1.total == 2
    assert page1.next_cursor == "1"
    assert [h["text"] for h in page1.hits] == ["第一问：周伯通"]
    assert page1.hits[0]["messageId"] > 0
    assert page1.hits[0]["sessionId"] == "s1"
    assert page1.hits[0]["bookId"] == "book-A"
    assert page1.hits[0]["turnIndex"] == 1
    assert page1.hits[0]["speaker"] == "读者"
    assert page1.hits[0]["kind"] == "user"
    assert page1.hits[0]["createdAtMs"] == 1000
    page2 = engine.browse(
        current_book_id="book-A", scope="book", session_id="s1", role="user",
        after_ms=0, before_ms=10_000, cursor=page1.next_cursor, limit=1,
    )
    assert page2.next_cursor is None
    assert [h["text"] for h in page2.hits] == ["第二问：段皇爷"]

    filtered = engine.browse(
        current_book_id="book-A", scope="book", kind="reply",
    )
    assert [h["text"] for h in filtered.hits] == ["第一答"]


def test_conversation_browse_scope_isolation_and_time_bounds(repo: Any) -> None:
    engine = _engine(repo)
    book = engine.browse(current_book_id="book-A", scope="book", limit=20)
    assert book.total == 5
    assert all(h["bookId"] == "book-A" for h in book.hits)
    everything = engine.browse(current_book_id="book-A", scope="all", limit=20)
    assert everything.total == 7
    assert {h["bookId"] for h in everything.hits} == {"book-A", "book-B", None}
    window = engine.browse(
        current_book_id="book-A", scope="book", after_ms=1500, before_ms=2000, limit=20
    )
    assert [h["text"] for h in window.hits] == ["另一个会话的问题", "第二问：段皇爷"]


@pytest.mark.parametrize("overrides", [
    {"scope": "nope"}, {"role": "system"}, {"kind": "note"},
    {"after_ms": -1}, {"before_ms": True}, {"after_ms": 10, "before_ms": 5},
    {"limit": 0}, {"limit": 21}, {"cursor": "abc"}, {"session_id": "  "},
])
def test_conversation_browse_invalid_args(repo: Any, overrides: dict[str, Any]) -> None:
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError

    with pytest.raises(MemoryInvalidInputError):
        _engine(repo).browse(current_book_id="book-A", **overrides)


def test_wiki_browse_scope_status_order_pagination_and_validation(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.db import db_connection, ensure_schema
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError, MemoryOperationInput
    from bookfriend.novel_app.memory.sqlite_repo import SqliteMemoryRepo
    from bookfriend.novel_app.memory.wiki_search import WikiBrowseEngine

    settings = _settings(tmp_path)
    with db_connection(settings) as conn:
        ensure_schema(conn)
    repo = SqliteMemoryRepo(settings)
    repo.apply_extraction_result(
        operations=[
            MemoryOperationInput("create", "user", None, None, "通用偏好", "摘要", "正文", ""),
            MemoryOperationInput("create", "book", "book-A", None, "A书旧页", "摘要A", "正文A", ""),
            MemoryOperationInput("create", "book", "book-A", None, "A书新页", "摘要A2", "正文A2", ""),
            MemoryOperationInput("create", "book", "book-B", None, "B书页", "摘要B", "正文B", ""),
        ],
        expected_versions={}, message_ids_to_mark=[], prompt_version="t", now_ms=1000,
    )
    engine = WikiBrowseEngine(repo)
    page = engine.browse(current_book_id="book-A", scope="context", status="active", limit=2)
    assert page.total == 3
    assert page.next_cursor == "2"
    rest = engine.browse(
        current_book_id="book-A", scope="context", status="active", cursor="2", limit=2
    )
    assert rest.next_cursor is None
    assert {h["title"] for h in page.hits} | {h["title"] for h in rest.hits} == {
        "通用偏好", "A书旧页", "A书新页"
    }
    assert set(rest.hits[0]) == {
        "pageId", "scope", "bookId", "title", "summary",
        "updatedAtMs", "importance", "status", "version",
    }
    user_only = engine.browse(current_book_id="book-A", scope="user", status="active")
    assert user_only.total == 1
    for overrides in ({"scope": "bad"}, {"status": "retired"}, {"limit": 0}, {"cursor": "x"}):
        with pytest.raises(MemoryInvalidInputError):
            engine.browse(current_book_id="book-A", **overrides)


class _FakeService:
    def __init__(self, *, outcome_chat=None, outcome_wiki=None) -> None:
        self.outcome_chat = outcome_chat
        self.outcome_wiki = outcome_wiki
        self.chat_kwargs: dict[str, Any] | None = None
        self.wiki_kwargs: dict[str, Any] | None = None

    def search_conversation(self, **kwargs: Any):
        self.chat_kwargs = kwargs
        return self.outcome_chat

    def search_wiki(self, **kwargs: Any):
        self.wiki_kwargs = kwargs
        return self.outcome_wiki


def _box_and_context(service: Any):
    from bookfriend.novel_app.memory.lifecycle import MemoryRuntimeBox
    from bookfriend.novel_app.memory.tools import build_memory_tools

    settings = _settings(None)
    box = MemoryRuntimeBox(settings=settings, service=service, lifecycle_attached=True)
    tools = {tool.name: tool for tool in build_memory_tools(box)}
    context = SimpleNamespace(
        agent=SimpleNamespace(
            session=SimpleNamespace(
                id="s1",
                header=SimpleNamespace(metadata={"bookId": "book-A"}, origin=None),
            )
        )
    )
    return tools, context


def test_search_conversation_tool_structured_contract_and_render() -> None:
    from bookfriend.novel_app.memory.retrieval import ConversationRecallOutcome
    from bookfriend.novel_app.memory.tools import ToolRuntimeError

    hit = {
        "messageId": 5, "sessionId": "s1", "bookId": "book-A", "turnIndex": 2,
        "role": "user", "kind": "user", "speaker": "读者", "createdAtMs": 2000,
        "text": "第二问：段皇爷", "truncated": False,
    }
    service = _FakeService(outcome_chat=ConversationRecallOutcome([hit], 5, "2"))
    tools, ctx = _box_and_context(service)
    tool = tools["search_conversation"]
    params = tool.parameters["properties"]
    assert "query" not in params
    assert set(params) >= {"scope", "session_id", "role", "kind", "after_ms", "before_ms", "cursor", "limit"}
    result = tool.execute({"role": "user", "after_ms": 100, "limit": 2}, ctx)
    assert service.chat_kwargs == {
        "current_book_id": "book-A", "scope": "book", "session_id": None,
        "role": "user", "kind": None, "after_ms": 100, "before_ms": None,
        "cursor": None, "limit": 2,
    }
    assert result["count"] == 1 and result["totalCount"] == 5
    assert result["nextCursor"] == "2"
    assert result["hits"] == [hit]
    rendered = tool.output.render({}, result)[0].text
    assert "第二问：段皇爷" in rendered and "cursor=2" in rendered
    for bad in (
        {"scope": "x"}, {"role": "system"}, {"kind": "x"}, {"after_ms": -1},
        {"after_ms": 5, "before_ms": 4}, {"limit": 21}, {"query": "x"},
    ):
        with pytest.raises(ToolRuntimeError) as exc:
            tool.execute(bad, ctx)
        assert exc.value.code == "INVALID_ARGS"


def test_search_wiki_tool_structured_contract_and_render() -> None:
    from bookfriend.novel_app.memory.tools import ToolRuntimeError
    from bookfriend.novel_app.memory.wiki_search import WikiBrowseOutcome

    hit = {
        "pageId": "p1", "scope": "book", "bookId": "book-A", "title": "周伯通态度",
        "summary": "读者觉得周伯通很纯", "updatedAtMs": 1000, "importance": 4,
        "status": "active", "version": 2,
    }
    service = _FakeService(outcome_wiki=WikiBrowseOutcome([hit], 3, "1"))
    tools, ctx = _box_and_context(service)
    tool = tools["search_wiki"]
    assert "query" not in tool.parameters["properties"]
    result = tool.execute({"scope": "context", "status": "dormant", "limit": 1}, ctx)
    assert service.wiki_kwargs == {
        "current_book_id": "book-A", "scope": "context", "status": "dormant",
        "cursor": None, "limit": 1,
    }
    assert result["count"] == 1 and result["totalCount"] == 3
    assert result["hits"] == [hit]
    rendered = tool.output.render({}, result)[0].text
    assert "周伯通态度" in rendered and "cursor=1" in rendered
    for bad in ({"scope": "x"}, {"status": "retired"}, {"limit": 0}, {"query": "x"}):
        with pytest.raises(ToolRuntimeError) as exc:
            tool.execute(bad, ctx)
        assert exc.value.code == "INVALID_ARGS"


def test_facade_search_wiki_revives_dormant_and_touches_active(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.db import db_connection, ensure_schema
    from bookfriend.novel_app.memory.repo import MemoryOperationInput
    from bookfriend.novel_app.memory.sqlite_repo import SqliteMemoryRepo
    from bookfriend.novel_app.memory.wiki_search import WikiBrowseEngine

    settings = _settings(tmp_path)
    with db_connection(settings) as conn:
        ensure_schema(conn)
    repo = SqliteMemoryRepo(settings)
    pages = repo.apply_extraction_result(
        operations=[MemoryOperationInput("create", "user", None, None, "通用偏好", "摘要", "正文", "")],
        expected_versions={}, message_ids_to_mark=[], prompt_version="t", now_ms=1000,
    )
    page_id = pages[0].id
    repo.mark_page_dormant(page_id=page_id, expected_version=1, now_ms=2000, reason="休眠")
    from bookfriend.novel_app.memory.facade import MemoryServiceFacade

    facade = MemoryServiceFacade(
        settings=settings, repo=repo, wiki_store=SimpleNamespace(), extractor=SimpleNamespace(),
        worker=SimpleNamespace(), search_engine=SimpleNamespace(), projector=SimpleNamespace(),
        list_session_ids=lambda: [], wiki_search_engine=WikiBrowseEngine(repo),
        review_engine=None, clock_ms=lambda: 3000,
    )
    outcome = facade.search_wiki(current_book_id=None, scope="user", status="dormant")
    assert outcome.hits[0]["pageId"] == page_id
    assert repo.get_page(page_id, current_book_id=None).status == "active"
    facade.search_wiki(current_book_id=None, scope="user", status="active")
    assert repo.get_page(page_id, current_book_id=None).access_count >= 2
