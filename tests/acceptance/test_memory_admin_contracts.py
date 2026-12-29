"""Independent acceptance contracts for the memory admin agent system (记忆管理 v1 / Schema v3).

Contract anchors (docs/memory-admin-architecture.md):
- §2.1 存储与摄入隔离（管理对话不接 PG、ConversationProjector 跳过、不推进游标）
- §2.2 元数据、NovelSessionPolicy、view_fields、tool_filter
- §2.3 提示词上下文与书友侧抑制
- §3 Schema v3（MEMORY_SCHEMA_VERSION=3）
- §4 memory_admin/constants.py 13 个常量登记
- §5.1–5.2 InMemoryMemoryRepo admin_* 方法语义
- §5.3 MemoryServiceFacade admin_* 访问规则与参数校验
- §5.4 管理员工具 build_memory_admin_tools（schema/校验/错误映射/输出/render）
- §7–§8 反降级边界与独立验收锚点

本文件全部期望为独立字面量；生产模块只在测试函数/helper 内延迟 import，
保证 memory_admin 尚未实现时 pytest 可完整收集并逐条 failed（不是 collection error）。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

# ---------------------------------------------------------------------------
# 独立字面量（不从生产常量 import）
# ---------------------------------------------------------------------------

_ADMIN_ONLY_TOOL_NAMES = (
    "list_memory_pages",
    "list_memory_points",
    "read_memory_page",
    "read_memory_point",
    "update_memory_page",
    "merge_memory_pages",
    "retire_memory_page",
    "restore_memory_page",
    "revert_memory_page",
    "update_memory_point",
    "retire_memory_point",
    "restore_memory_point",
    "revert_memory_point",
)

_ADMIN_WHITELIST_TOOL_NAMES = (
    "list_memory_pages",
    "list_memory_points",
    "read_memory_page",
    "read_memory_point",
    "search_conversation",
    "search_wiki",
    "update_memory_page",
    "merge_memory_pages",
    "retire_memory_page",
    "restore_memory_page",
    "revert_memory_page",
    "update_memory_point",
    "retire_memory_point",
    "restore_memory_point",
    "revert_memory_point",
)

_BASE_NOVEL_TOOL_NAMES = (
    "list_books",
    "list_chapters",
    "read_chapter",
    "search_text",
    "read_wiki_page",
    "save_memory",
    "search_conversation",
    "search_wiki",
    "search_memory_points",
)

_HIDDEN_TOOL_NAMES = (
    "subagent",
    "send_message",
    "list_agents",
    "interrupt_agent",
    "wait_agent",
    "job_output",
    "job_list",
    "job_kill",
)

_VALID_ADMIN_TOOL_ARGS: dict[str, dict[str, Any]] = {
    "list_memory_pages": {},
    "read_memory_page": {"page_id": "mem_page_001"},
    "update_memory_page": {
        "page_id": "mem_page_001",
        "base_version": 1,
        "title": "新标题",
        "reason": "修改原因",
    },
    "merge_memory_pages": {
        "target_page_id": "mem_t",
        "page_ids": ["mem_t", "mem_s1"],
        "versions": [
            {"pageId": "mem_t", "version": 1},
            {"pageId": "mem_s1", "version": 1},
        ],
        "title": "合并标题",
        "summary": "合并摘要",
        "body_markdown": "合并正文",
        "reason": "合并原因",
    },
    "retire_memory_page": {
        "page_id": "mem_page_001",
        "base_version": 1,
        "reason": "遗忘原因",
    },
    "restore_memory_page": {
        "page_id": "mem_page_001",
        "base_version": 1,
        "reason": "恢复原因",
    },
    "revert_memory_page": {
        "page_id": "mem_page_001",
        "base_version": 2,
        "target_version": 1,
        "reason": "回退原因",
    },
    "list_memory_points": {},
    "read_memory_point": {"point_id": "pt_001"},
    "update_memory_point": {
        "point_id": "pt_001",
        "base_version": 1,
        "content": "修改后的记忆点",
        "importance": 4,
        "reason": "修改原因",
    },
    "retire_memory_point": {
        "point_id": "pt_001",
        "base_version": 1,
        "reason": "遗忘原因",
    },
    "restore_memory_point": {
        "point_id": "pt_001",
        "base_version": 1,
        "reason": "恢复原因",
    },
    "revert_memory_point": {
        "point_id": "pt_001",
        "base_version": 2,
        "target_version": 1,
        "reason": "回退原因",
    },
}

# 远未来时间戳（3000-01-01），使 page_strength 的 age_days 恒为 0，便于独立推导强度字面量
_FUTURE_MS = 32_503_680_000_000


# ---------------------------------------------------------------------------
# 通用 helpers（生产 import 延迟）
# ---------------------------------------------------------------------------


def _enabled_settings() -> Any:
    from bookfriend.novel_app.memory.config import MemorySettings

    return MemorySettings.from_mapping(
        {
            "BOOKFRIEND_MEMORY_ENABLED": "true",
            "BOOKFRIEND_MEMORY_DB_PATH": "/tmp/unit-test-memory.sqlite3",
        }
    )


def _disabled_settings() -> Any:
    from bookfriend.novel_app.memory.config import MemorySettings

    return MemorySettings.from_mapping({"BOOKFRIEND_MEMORY_ENABLED": "false"})


def _box(service: Any, *, enabled: bool = True) -> Any:
    from bookfriend.novel_app.memory.lifecycle import MemoryRuntimeBox

    settings = _enabled_settings() if enabled else _disabled_settings()
    return MemoryRuntimeBox(settings=settings, service=service)


def _library_with_book(tmp_path: Path, *, title: str = "射雕英雄传") -> tuple[Any, str]:
    from bookfriend.novel.service import NovelLibrary

    library = NovelLibrary(tmp_path / "novel-library")
    raw = "第一回 初遇\n甲行\n乙行\n第二回 重逢\n丙行\n".encode("utf-8")
    imported = library.import_upload(raw, "book.txt", title=title, author="金庸")
    return library, imported["book"]["id"]


def _context_with_metadata(
    metadata: dict[str, Any],
    *,
    origin: str | None = None,
    session_id: str = "sess-1",
) -> Any:
    header = SimpleNamespace(metadata=metadata, origin=origin)
    session = SimpleNamespace(id=session_id, header=header)
    agent = SimpleNamespace(session=session)
    return SimpleNamespace(agent=agent)


def _admin_tool_context(
    *,
    book_id: str | None = None,
    agent_kind: str = "memory_admin",
    origin: str | None = None,
    include_agent_kind: bool = True,
) -> Any:
    metadata: dict[str, Any] = {}
    if include_agent_kind:
        metadata["agentKind"] = agent_kind
    if book_id is not None:
        metadata["bookId"] = book_id
    return _context_with_metadata(metadata, origin=origin, session_id="sess-admin")


def _render_prompt_context(
    context: Any,
    *,
    metadata: dict[str, Any],
    origin: str | None = None,
    session_id: str = "sess-ctx",
) -> str:
    header = SimpleNamespace(metadata=metadata, origin=origin)
    session = SimpleNamespace(id=session_id, header=header)
    assembly = SimpleNamespace(session=session, turn=1, step=1, tools=(), variables={})
    text = context.text
    assert callable(text)
    return text(assembly)


def _dummy_tool(name: str) -> Any:
    from bookfriend.harness.llm import TextBlock
    from bookfriend.harness.tools import ToolDefinition, ToolOutput

    return ToolDefinition(
        name=name,
        description="dummy tool for policy filter checks",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        output=ToolOutput(
            schema={"type": "object", "properties": {}, "additionalProperties": False},
            render=lambda _args, _value: (TextBlock("dummy"),),
        ),
        execute=lambda _args, _context: {},
    )


def _iter_subschemas(node: Any, path: str):
    if not isinstance(node, dict):
        return
    yield path, node
    properties = node.get("properties")
    if isinstance(properties, dict):
        for name, child in properties.items():
            yield from _iter_subschemas(child, f"{path}.properties.{name}")
    items = node.get("items")
    if isinstance(items, dict):
        yield from _iter_subschemas(items, f"{path}.items")
    one_of = node.get("oneOf")
    if isinstance(one_of, (list, tuple)):
        for index, branch in enumerate(one_of):
            yield from _iter_subschemas(branch, f"{path}.oneOf[{index}]")


# ---------------------------------------------------------------------------
# 仓储 / 门面 helpers
# ---------------------------------------------------------------------------


def _new_repo() -> Any:
    from support.memory_inmemory import InMemoryMemoryRepo

    return InMemoryMemoryRepo()


def _insert_messages(
    repo: Any,
    contents: list[str],
    *,
    book_id: str = "book-A",
    session_id: str = "seed-session",
) -> list[int]:
    from bookfriend.novel_app.memory.repo import DialogueMessageInput

    rows = [
        DialogueMessageInput(
            session_id=session_id,
            seq=index,
            book_id=book_id,
            turn_index=index + 1,
            role="user",
            kind="user",
            content=text,
            created_at_ms=1000 + index,
        )
        for index, text in enumerate(contents)
    ]
    repo.commit_ingest_batch(
        session_id=session_id,
        book_id=book_id,
        rows=rows,
        next_last_seq=max(len(rows) - 1, 0),
        byte_offset=0,
        turn_counter=0,
        now_ms=1000,
    )
    batch = repo.fetch_unprocessed_batch(
        book_id=book_id,
        max_messages=1000,
        max_dialogue_chars=10_000_000,
        context_per_message_chars=6000,
    )
    ids = [message.id for message in batch if message.session_id == session_id]
    assert len(ids) == len(contents)
    return ids


def _op(
    action: str,
    *,
    scope: str,
    book_id: str | None = None,
    target_page_id: str | None = None,
    title: str | None = None,
    summary: str | None = None,
    body_markdown: str | None = None,
    reason: str | None = None,
    evidence_message_ids: tuple[int, ...] | list[int] = (),
    importance: int | None = None,
) -> Any:
    from bookfriend.novel_app.memory.repo import MemoryOperationInput

    return MemoryOperationInput(
        action=action,
        scope=scope,
        book_id=book_id,
        target_page_id=target_page_id,
        title=title,
        summary=summary,
        body_markdown=body_markdown,
        reason=reason,
        evidence_message_ids=tuple(evidence_message_ids),
        importance=importance,
    )


def _apply(
    repo: Any,
    operations: list[Any],
    *,
    expected_versions: dict[str, int] | None = None,
    message_ids_to_mark: list[int] | None = None,
    now_ms: int = 5000,
) -> list[Any]:
    return repo.apply_extraction_result(
        operations=operations,
        expected_versions=expected_versions or {},
        message_ids_to_mark=message_ids_to_mark or [],
        prompt_version="memory-b-v0.2",
        now_ms=now_ms,
    )


def _create_page(
    repo: Any,
    *,
    title: str,
    summary: str = "摘要",
    body: str = "正文",
    scope: str = "book",
    book_id: str | None = "book-A",
    origin: str = "auto",
    evidence: tuple[int, ...] | list[int] = (),
    importance: int | None = None,
    now_ms: int = 1000,
) -> Any:
    if origin == "explicit":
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
    return _apply(
        repo,
        [
            _op(
                "create",
                scope=scope,
                book_id=book_id,
                title=title,
                summary=summary,
                body_markdown=body,
                evidence_message_ids=tuple(evidence),
                importance=importance,
            )
        ],
        now_ms=now_ms,
    )[0]


def _dormant(repo: Any, page: Any, *, now_ms: int = 2000, reason: str = "自动休眠") -> Any:
    return repo.mark_page_dormant(
        page_id=page.id,
        expected_version=page.version,
        now_ms=now_ms,
        reason=reason,
    )


def _retire_via_b(repo: Any, page: Any, *, now_ms: int = 5000, reason: str = "旧结论被推翻") -> Any:
    return _apply(
        repo,
        [
            _op(
                "retire",
                scope=page.scope,
                book_id=page.book_id,
                target_page_id=page.id,
                reason=reason,
            )
        ],
        expected_versions={page.id: page.version},
        now_ms=now_ms,
    )[0]


def _evidence_tuples(repo: Any, page_id: str, version: int | None = None) -> list[tuple[int, int, str, int]]:
    return [
        (item.version, item.message_id, item.quote, item.created_at_ms)
        for item in repo.list_page_evidence(page_id=page_id, version=version)
    ]


def _revision(repo: Any, page_id: str, version: int) -> Any:
    revisions = repo.list_recent_revisions(page_id=page_id, limit=100)
    for revision in revisions:
        if revision.version == version:
            return revision
    raise AssertionError(f"revision v{version} not found for page {page_id}")

def _page_signature(page: Any) -> tuple[Any, ...]:
    return (
        page.version,
        page.status,
        page.title,
        page.summary,
        page.body_markdown,
        page.origin,
        page.importance,
        page.scope,
        page.book_id,
    )


def _facade(repo: Any, *, now_ms: int = 9000) -> Any:
    from bookfriend.novel_app.memory.lifecycle import MemoryServiceFacade
    from bookfriend.novel_app.memory.wiki_store import WikiStore

    stub = SimpleNamespace()
    return MemoryServiceFacade(
        settings=_enabled_settings(),
        repo=repo,
        wiki_store=WikiStore(repo),
        extractor=stub,
        worker=stub,
        search_engine=stub,
        projector=SimpleNamespace(reconcile_all=lambda: 0, last_errors=lambda: []),
        list_session_ids=lambda: [],
        clock_ms=lambda: now_ms,
    )


# ---------------------------------------------------------------------------
# 工具 / 假服务 helpers
# ---------------------------------------------------------------------------


def _make_page(**overrides: Any) -> Any:
    from bookfriend.novel_app.memory.repo import WikiPage

    fields: dict[str, Any] = {
        "id": "mem_page_001",
        "scope": "user",
        "book_id": None,
        "title": "阅读偏好",
        "summary": "喜欢武侠",
        "body_markdown": "正文原样",
        "origin": "explicit",
        "status": "active",
        "version": 3,
        "created_at_ms": 1_700_000_000_000,
        "updated_at_ms": 1_700_000_005_000,
        "importance": 4,
        "access_count": 2,
        "last_accessed_at_ms": 1_700_000_001_000,
    }
    fields.update(overrides)
    return WikiPage(**fields)


class _FakeAdminService:
    """带调用记录与故障注入的门面替身，方法签名对齐 MemoryServiceFacade.admin_*。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.errors: dict[str, BaseException] = {}
        self.list_result: tuple[list[Any], int] = ([], 0)
        self.read_result: Any = None
        self.update_result: Any = None
        self.merge_result: Any = None
        self.retire_result: Any = None
        self.restore_result: Any = None
        self.revert_result: Any = None
        self.list_points_result: tuple[list[Any], int] = ([], 0)
        self.read_point_result: Any = None
        self.update_point_result: Any = None
        self.retire_point_result: Any = None
        self.restore_point_result: Any = None
        self.revert_point_result: Any = None

    def _record(self, name: str, payload: dict[str, Any], result: Any) -> Any:
        self.calls.append((name, payload))
        error = self.errors.get(name)
        if error is not None:
            raise error
        return result

    def admin_list_pages(
        self,
        *,
        bound_book_id: str | None,
        scope: str = "context",
        status: str = "all",
        query: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> Any:
        return self._record(
            "admin_list_pages",
            {
                "bound_book_id": bound_book_id,
                "scope": scope,
                "status": status,
                "query": query,
                "limit": limit,
                "offset": offset,
            },
            self.list_result,
        )

    def admin_read_page(self, *, bound_book_id: str | None, page_id: str) -> Any:
        return self._record(
            "admin_read_page",
            {"bound_book_id": bound_book_id, "page_id": page_id},
            self.read_result,
        )

    def admin_update_page(
        self,
        *,
        bound_book_id: str | None,
        page_id: str,
        base_version: int,
        title: str | None = None,
        summary: str | None = None,
        body_markdown: str | None = None,
        importance: int | None = None,
        scope: str | None = None,
        book_id: str | None = None,
        reason: str,
    ) -> Any:
        return self._record(
            "admin_update_page",
            {
                "bound_book_id": bound_book_id,
                "page_id": page_id,
                "base_version": base_version,
                "title": title,
                "summary": summary,
                "body_markdown": body_markdown,
                "importance": importance,
                "scope": scope,
                "book_id": book_id,
                "reason": reason,
            },
            self.update_result,
        )

    def admin_merge_pages(
        self,
        *,
        bound_book_id: str | None,
        page_ids: Any,
        versions: Any,
        target_page_id: str,
        title: str,
        summary: str,
        body_markdown: str,
        importance: int | None = None,
        reason: str,
    ) -> Any:
        return self._record(
            "admin_merge_pages",
            {
                "bound_book_id": bound_book_id,
                "page_ids": page_ids,
                "versions": versions,
                "target_page_id": target_page_id,
                "title": title,
                "summary": summary,
                "body_markdown": body_markdown,
                "importance": importance,
                "reason": reason,
            },
            self.merge_result,
        )

    def admin_retire_page(
        self,
        *,
        bound_book_id: str | None,
        page_id: str,
        base_version: int,
        reason: str,
    ) -> Any:
        return self._record(
            "admin_retire_page",
            {
                "bound_book_id": bound_book_id,
                "page_id": page_id,
                "base_version": base_version,
                "reason": reason,
            },
            self.retire_result,
        )

    def admin_restore_page(
        self,
        *,
        bound_book_id: str | None,
        page_id: str,
        base_version: int,
        reason: str,
    ) -> Any:
        return self._record(
            "admin_restore_page",
            {
                "bound_book_id": bound_book_id,
                "page_id": page_id,
                "base_version": base_version,
                "reason": reason,
            },
            self.restore_result,
        )

    def admin_revert_page(
        self,
        *,
        bound_book_id: str | None,
        page_id: str,
        base_version: int,
        target_version: int,
        reason: str,
    ) -> Any:
        return self._record(
            "admin_revert_page",
            {
                "bound_book_id": bound_book_id,
                "page_id": page_id,
                "base_version": base_version,
                "target_version": target_version,
                "reason": reason,
            },
            self.revert_result,
        )

    def admin_list_points(
        self,
        *,
        bound_book_id: str | None,
        scope: str = "context",
        status: str = "all",
        limit: int = 20,
        offset: int = 0,
    ) -> Any:
        return self._record(
            "admin_list_points",
            {
                "bound_book_id": bound_book_id,
                "scope": scope,
                "status": status,
                "limit": limit,
                "offset": offset,
            },
            self.list_points_result,
        )

    def admin_read_point(self, *, bound_book_id: str | None, point_id: str) -> Any:
        return self._record(
            "admin_read_point",
            {"bound_book_id": bound_book_id, "point_id": point_id},
            self.read_point_result,
        )

    def admin_update_point(
        self,
        *,
        bound_book_id: str | None,
        point_id: str,
        base_version: int,
        content: str | None = None,
        importance: int | None = None,
        reason: str,
    ) -> Any:
        return self._record(
            "admin_update_point",
            {
                "bound_book_id": bound_book_id,
                "point_id": point_id,
                "base_version": base_version,
                "content": content,
                "importance": importance,
                "reason": reason,
            },
            self.update_point_result,
        )

    def admin_retire_point(
        self,
        *,
        bound_book_id: str | None,
        point_id: str,
        base_version: int,
        reason: str,
    ) -> Any:
        return self._record(
            "admin_retire_point",
            {
                "bound_book_id": bound_book_id,
                "point_id": point_id,
                "base_version": base_version,
                "reason": reason,
            },
            self.retire_point_result,
        )

    def admin_restore_point(
        self,
        *,
        bound_book_id: str | None,
        point_id: str,
        base_version: int,
        reason: str,
    ) -> Any:
        return self._record(
            "admin_restore_point",
            {
                "bound_book_id": bound_book_id,
                "point_id": point_id,
                "base_version": base_version,
                "reason": reason,
            },
            self.restore_point_result,
        )

    def admin_revert_point(
        self,
        *,
        bound_book_id: str | None,
        point_id: str,
        base_version: int,
        target_version: int,
        reason: str,
    ) -> Any:
        return self._record(
            "admin_revert_point",
            {
                "bound_book_id": bound_book_id,
                "point_id": point_id,
                "base_version": base_version,
                "target_version": target_version,
                "reason": reason,
            },
            self.revert_point_result,
        )


def _build_admin_tools(box: Any) -> tuple[Any, ...]:
    from bookfriend.novel_app.memory_admin.tools import build_memory_admin_tools

    return build_memory_admin_tools(box)


def _build_admin_tools_map(box: Any) -> dict[str, Any]:
    return {tool.name: tool for tool in _build_admin_tools(box)}


def _render_text(tool: Any, args: dict[str, Any], value: Any) -> str:
    blocks = tool.output.render(dict(args), value)
    return "\n".join(str(getattr(block, "text", "")) for block in blocks)


def _assert_error_envelope(response: Any, *, status: int, code: str, retryable: bool) -> None:
    assert response.status_code == status
    body = response.json()
    assert isinstance(body, dict)
    assert set(body) == {"detail", "error"}
    detail = body.get("detail")
    error = body.get("error")
    assert isinstance(detail, str) and detail.strip() != ""
    assert isinstance(error, dict)
    assert set(error) == {"code", "message", "retryable"}
    assert error.get("code") == code
    assert error.get("message") == detail
    assert error.get("retryable") is retryable


# ---------------------------------------------------------------------------
# A. memory_admin/constants.py（§4 常量登记）
# ---------------------------------------------------------------------------


def test_memory_admin_scalar_constants_values_and_types() -> None:
    """锚点：memory-admin-architecture §4（13 个常量中的 11 个标量值/类型逐一核对）。"""
    from bookfriend.novel_app.memory_admin import constants

    expected = {
        "MEMORY_ADMIN_AGENT_KIND": "memory_admin",
        "MEMORY_ADMIN_PROMPT_VERSION": "memory-admin-v0.1",
        "MEMORY_ADMIN_DOMAIN_ID": "novel-memory-admin",
        "MEMORY_ADMIN_CONTEXT_NAME": "memory-admin-domain",
        "ADMIN_LIST_PAGES_DEFAULT_LIMIT": 20,
        "ADMIN_LIST_PAGES_MAX_LIMIT": 50,
        "ADMIN_PAGE_REVISIONS_LIMIT": 20,
        "ADMIN_REASON_MAX_CHARS": 500,
        "ADMIN_QUERY_MAX_CHARS": 100,
        "ADMIN_MERGE_MAX_PAGES": 8,
        "ADMIN_TOOL_TIMEOUT_S": 30.0,
    }
    assert len(expected) == 11
    for name, value in expected.items():
        assert hasattr(constants, name), f"missing constant {name}"
        actual = getattr(constants, name)
        assert actual == value, f"{name}: {actual!r} != {value!r}"
        assert type(actual) is type(value), (
            f"{name}: expected {type(value).__name__}, got {type(actual).__name__}"
        )


def test_memory_admin_tool_name_constants_order_and_values() -> None:
    """锚点：memory-admin-architecture §2.2/§4（ADMIN_ONLY 7 元组与 9 白名单元组精确顺序）。"""
    from bookfriend.novel_app.memory_admin import constants

    assert constants.ADMIN_ONLY_TOOL_NAMES == _ADMIN_ONLY_TOOL_NAMES
    assert type(constants.ADMIN_ONLY_TOOL_NAMES) is tuple
    assert len(constants.ADMIN_ONLY_TOOL_NAMES) == 13
    assert constants.MEMORY_ADMIN_TOOL_NAMES == _ADMIN_WHITELIST_TOOL_NAMES
    assert type(constants.MEMORY_ADMIN_TOOL_NAMES) is tuple
    assert len(constants.MEMORY_ADMIN_TOOL_NAMES) == 15
    assert set(constants.ADMIN_ONLY_TOOL_NAMES) < set(constants.MEMORY_ADMIN_TOOL_NAMES)
    shared = set(constants.MEMORY_ADMIN_TOOL_NAMES) - set(constants.ADMIN_ONLY_TOOL_NAMES)
    assert shared == {"search_conversation", "search_wiki"}


# ---------------------------------------------------------------------------
# B. NovelSessionPolicy（§2.2）
# ---------------------------------------------------------------------------


def test_policy_prepare_metadata_default_behavior_and_book_id_validation(
    tmp_path: Path,
) -> None:
    """锚点：§2.2 prepare_metadata 缺省 agentKind 维持既有行为（校验 bookId、丢弃 mode、保留其他键）。"""
    from bookfriend.local.errors import LocalError, LocalValidationError
    from bookfriend.novel_app.policy import NovelSessionPolicy

    library, book_id = _library_with_book(tmp_path)
    policy = NovelSessionPolicy(library)

    prepared = policy.prepare_metadata(
        {"bookId": f"  {book_id}  ", "mode": "legacy", "theme": "dark"}
    )
    assert prepared == {"bookId": book_id, "theme": "dark"}
    assert "agentKind" not in prepared

    assert policy.prepare_metadata({"bookId": "   ", "mode": "old", "k": 1}) == {"k": 1}
    assert policy.prepare_metadata({"k": 1}) == {"k": 1}

    with pytest.raises(LocalValidationError) as bad_type:
        policy.prepare_metadata({"bookId": 123})
    assert bad_type.value.code == "INVALID_REQUEST"

    with pytest.raises(LocalError) as missing:
        policy.prepare_metadata({"bookId": "no-such-book"})
    assert missing.value.code == "BOOK_NOT_FOUND"

    with pytest.raises(LocalValidationError) as not_mapping:
        policy.prepare_metadata(["not", "mapping"])  # type: ignore[arg-type]
    assert not_mapping.value.code == "INVALID_REQUEST"


def test_policy_prepare_metadata_agent_kind_validation_and_admin_scopes(
    tmp_path: Path,
) -> None:
    """锚点：§2.2 agentKind 非字符串/非法字符串拒绝；memory_admin 合法 user/book 作用域且不写 memoryScope。"""
    from bookfriend.local.errors import LocalError, LocalValidationError
    from bookfriend.novel_app.policy import NovelSessionPolicy

    library, book_id = _library_with_book(tmp_path)
    policy = NovelSessionPolicy(library)

    user_scope = policy.prepare_metadata({"agentKind": "memory_admin"})
    assert user_scope == {"agentKind": "memory_admin"}
    assert "memoryScope" not in user_scope
    assert "bookId" not in user_scope

    book_scope = policy.prepare_metadata(
        {"agentKind": "memory_admin", "bookId": book_id, "other": "keep"}
    )
    assert book_scope == {"agentKind": "memory_admin", "bookId": book_id, "other": "keep"}
    assert "memoryScope" not in book_scope

    for non_string in (1, None, True, ["memory_admin"], {"kind": "memory_admin"}):
        with pytest.raises(LocalValidationError) as excinfo:
            policy.prepare_metadata({"agentKind": non_string})
        assert excinfo.value.code == "INVALID_REQUEST"
        assert str(excinfo.value) == "agentKind 必须是字符串"

    for invalid in ("friend", "", "MEMORY_ADMIN", "memory-admin", " memory_admin "):
        with pytest.raises(LocalValidationError) as excinfo:
            policy.prepare_metadata({"agentKind": invalid})
        assert excinfo.value.code == "INVALID_REQUEST"
        assert str(excinfo.value) == "agentKind 只能是 memory_admin"

    with pytest.raises(LocalValidationError) as admin_bad_book_type:
        policy.prepare_metadata({"agentKind": "memory_admin", "bookId": 42})
    assert admin_bad_book_type.value.code == "INVALID_REQUEST"

    with pytest.raises(LocalError) as admin_missing_book:
        policy.prepare_metadata({"agentKind": "memory_admin", "bookId": "no-such-book"})
    assert admin_missing_book.value.code == "BOOK_NOT_FOUND"

    assert policy.prepare_metadata({"agentKind": "memory_admin", "bookId": "  "}) == {
        "agentKind": "memory_admin"
    }


def test_policy_is_memory_admin_header() -> None:
    """锚点：§2.2 policy.py 导出 is_memory_admin_header(header)。"""
    from bookfriend.novel_app.policy import is_memory_admin_header

    assert is_memory_admin_header(SimpleNamespace(metadata={"agentKind": "memory_admin"})) is True
    assert (
        is_memory_admin_header(
            SimpleNamespace(metadata={"agentKind": "memory_admin", "bookId": "book-A"})
        )
        is True
    )
    assert is_memory_admin_header(SimpleNamespace(metadata={"agentKind": "friend"})) is False
    assert is_memory_admin_header(SimpleNamespace(metadata={"agentKind": None})) is False
    assert is_memory_admin_header(SimpleNamespace(metadata={})) is False
    assert is_memory_admin_header(SimpleNamespace(metadata=None)) is False
    assert is_memory_admin_header(SimpleNamespace()) is False


def test_policy_view_fields_admin_and_non_admin() -> None:
    """锚点：§2.2 view_fields 非管理员只返回 bookId；管理员追加 agentKind/memoryScope。"""
    from bookfriend.novel_app.policy import NovelSessionPolicy

    policy = NovelSessionPolicy(None)

    friend = dict(policy.view_fields(SimpleNamespace(metadata={"bookId": "book-A"})))
    assert friend == {"bookId": "book-A"}
    assert set(friend) == {"bookId"}

    friend_missing = dict(policy.view_fields(SimpleNamespace(metadata={})))
    assert friend_missing == {"bookId": None}
    assert set(friend_missing) == {"bookId"}

    admin_user = dict(policy.view_fields(SimpleNamespace(metadata={"agentKind": "memory_admin"})))
    assert admin_user == {
        "bookId": None,
        "agentKind": "memory_admin",
        "memoryScope": "user",
    }
    assert set(admin_user) == {"bookId", "agentKind", "memoryScope"}

    admin_blank_book = dict(
        policy.view_fields(
            SimpleNamespace(metadata={"agentKind": "memory_admin", "bookId": "  "})
        )
    )
    assert admin_blank_book == {
        "bookId": None,
        "agentKind": "memory_admin",
        "memoryScope": "user",
    }

    admin_book = dict(
        policy.view_fields(
            SimpleNamespace(metadata={"agentKind": "memory_admin", "bookId": "book-A"})
        )
    )
    assert admin_book == {
        "bookId": "book-A",
        "agentKind": "memory_admin",
        "memoryScope": "book",
    }


def test_policy_tool_filter_admin_whitelist_and_non_admin_exclusions() -> None:
    """锚点：§2.2 tool_filter 管理员固定 9 白名单（bind 前后）；非管理员排除 ADMIN_ONLY 与 HIDDEN 保留共享只读。"""
    from bookfriend.harness.tools import ToolRegistry
    from bookfriend.novel_app.policy import NovelSessionPolicy

    policy = NovelSessionPolicy(None)
    admin_header = SimpleNamespace(metadata={"agentKind": "memory_admin"})
    admin_book_header = SimpleNamespace(metadata={"agentKind": "memory_admin", "bookId": "book-A"})
    friend_header = SimpleNamespace(metadata={"bookId": "book-A"})

    assert policy.tool_filter(admin_header) == _ADMIN_WHITELIST_TOOL_NAMES
    assert policy.tool_filter(admin_book_header) == _ADMIN_WHITELIST_TOOL_NAMES
    assert policy.tool_filter(friend_header) == _BASE_NOVEL_TOOL_NAMES

    registry = ToolRegistry()
    for name in (*_BASE_NOVEL_TOOL_NAMES, *_ADMIN_ONLY_TOOL_NAMES, *_HIDDEN_TOOL_NAMES):
        registry.register(_dummy_tool(name))
    policy.bind_tools(registry)

    assert policy.tool_filter(admin_header) == _ADMIN_WHITELIST_TOOL_NAMES
    assert policy.tool_filter(admin_book_header) == _ADMIN_WHITELIST_TOOL_NAMES

    filtered = policy.tool_filter(friend_header)
    assert filtered is not None
    assert len(filtered) == 9
    assert set(filtered) == set(_BASE_NOVEL_TOOL_NAMES)
    for name in (*_ADMIN_ONLY_TOOL_NAMES, *_HIDDEN_TOOL_NAMES):
        assert name not in filtered
    assert "search_conversation" in filtered
    assert "search_wiki" in filtered


# ---------------------------------------------------------------------------
# C. 提示词上下文（§2.3）
# ---------------------------------------------------------------------------


class _FakeIndexService:
    def __init__(self, text: str = "目录快照文本") -> None:
        self.text = text
        self.index_calls: list[tuple[Any, Any]] = []

    def render_index(self, current_book_id: str | None, book_title: str | None = None) -> str:
        self.index_calls.append((current_book_id, book_title))
        return self.text


def test_memory_admin_prompt_context_metadata_and_user_scope_render() -> None:
    """锚点：§2.3 PromptContext 元数据 + 管理员 user 作用域渲染包含关键准则短语与精确范围行。"""
    from bookfriend.harness.context import PromptContext
    from bookfriend.novel_app.memory_admin.context import build_memory_admin_prompt_context

    box = _box(_FakeAdminService(), enabled=True)
    context = build_memory_admin_prompt_context(box)
    assert isinstance(context, PromptContext)
    assert context.name == "memory-admin-domain"
    assert context.order == 20
    assert context.interpolate is False
    assert context.channel == "memory-admin"
    assert callable(context.text)

    rendered = _render_prompt_context(context, metadata={"agentKind": "memory_admin"})
    user_scope_line = (
        "当前管理范围：跨书通用（user）记忆页。"
        "只能查看、修改、合并、遗忘、恢复或回退 user 作用域记忆页。"
    )
    assert user_scope_line in rendered
    for phrase in (
        "记忆管理员",
        "独立于书友对话",
        "不读原著正文",
        "证据",
        "确认卡片",
        "不提供物理删除",
        "base_version",
        "MEMORY_CONFLICT",
    ):
        assert phrase in rendered, f"prompt missing phrase: {phrase}"
    for tool_name in _ADMIN_WHITELIST_TOOL_NAMES:
        assert tool_name in rendered, f"prompt missing tool name: {tool_name}"
    assert "书友准则" not in rendered
    assert "以下为最新记忆目录" not in rendered


def test_memory_admin_prompt_context_book_scope_uses_resolved_title() -> None:
    """锚点：§2.3 book 作用域精确范围行（书名解析成功）。"""
    from bookfriend.novel_app.memory_admin.context import build_memory_admin_prompt_context

    box = _box(_FakeAdminService(), enabled=True)
    context = build_memory_admin_prompt_context(
        box,
        book_title_resolver=lambda book_id: "射雕英雄传" if book_id == "book-A" else None,
    )
    rendered = _render_prompt_context(
        context, metadata={"agentKind": "memory_admin", "bookId": "book-A"}
    )
    expected_scope = (
        "当前管理范围：《射雕英雄传》（book_id=book-A）这本书的记忆页，"
        "以及与这本书一起生效的跨书通用（user）记忆页。"
        "作用域调整只能在这本书与跨书通用之间进行。"
    )
    assert expected_scope in rendered
    assert "当前管理范围：跨书通用（user）记忆页。" not in rendered


@pytest.mark.parametrize("mode", ["missing", "none", "blank", "runtime"])
def test_memory_admin_prompt_context_book_scope_falls_back_to_book_id(mode: str) -> None:
    """锚点：§2.3 书名解析失败/为空/缺失时回退 book_id，不抛异常。"""
    from bookfriend.novel_app.memory_admin.context import build_memory_admin_prompt_context

    def resolver(book_id: str) -> str | None:
        if mode == "none":
            return None
        if mode == "blank":
            return "   "
        raise RuntimeError("书库读取失败")

    box = _box(_FakeAdminService(), enabled=True)
    if mode == "missing":
        context = build_memory_admin_prompt_context(box)
    else:
        context = build_memory_admin_prompt_context(box, book_title_resolver=resolver)
    rendered = _render_prompt_context(
        context, metadata={"agentKind": "memory_admin", "bookId": "book-A"}
    )
    expected_scope = (
        "当前管理范围：《book-A》（book_id=book-A）这本书的记忆页，"
        "以及与这本书一起生效的跨书通用（user）记忆页。"
        "作用域调整只能在这本书与跨书通用之间进行。"
    )
    assert expected_scope in rendered


def test_memory_admin_prompt_context_appends_disabled_notice() -> None:
    """锚点：§2.3 settings.enabled is False 时在作用域行后追加精确未启用文案。"""
    from bookfriend.novel_app.memory_admin.context import build_memory_admin_prompt_context

    box = _box(None, enabled=False)
    context = build_memory_admin_prompt_context(box)
    disabled_line = (
        "记忆系统当前未启用：你暂时无法读取或修改任何记忆页；"
        "如读者询问，请如实说明记忆功能未启用，不要编造记忆内容。"
    )
    rendered_user = _render_prompt_context(context, metadata={"agentKind": "memory_admin"})
    assert "当前管理范围：跨书通用（user）记忆页。" in rendered_user
    assert disabled_line in rendered_user

    rendered_book = _render_prompt_context(
        context, metadata={"agentKind": "memory_admin", "bookId": "book-A"}
    )
    assert disabled_line in rendered_book


def test_memory_admin_prompt_context_empty_for_non_admin_and_subagent() -> None:
    """锚点：§2.3 非管理员会话与子代理 origin 返回空串且不抛异常。"""
    from bookfriend.novel_app.memory_admin.context import build_memory_admin_prompt_context

    box = _box(_FakeAdminService(), enabled=True)
    context = build_memory_admin_prompt_context(box)
    assert _render_prompt_context(context, metadata={"bookId": "book-A"}) == ""
    assert _render_prompt_context(context, metadata={}) == ""
    assert _render_prompt_context(context, metadata={"agentKind": "friend"}) == ""
    assert (
        _render_prompt_context(
            context, metadata={"agentKind": "memory_admin"}, origin="subagent"
        )
        == ""
    )
    assert (
        _render_prompt_context(
            context,
            metadata={"agentKind": "memory_admin", "bookId": "book-A"},
            origin="subagent",
        )
        == ""
    )


def test_novel_domain_context_empty_for_admin_but_keeps_friend(tmp_path: Path) -> None:
    """锚点：§2.3 书友侧抑制：novel-domain 对管理员返回空串，书友会话仍非空。"""
    from bookfriend.novel_app.domain import create_novel_domain

    library, book_id = _library_with_book(tmp_path)
    domain = create_novel_domain(library)
    context = next(item for item in domain.prompt_contexts if item.name == "novel-domain")

    friend = _render_prompt_context(context, metadata={"bookId": book_id})
    assert "书友" in friend
    assert "射雕英雄传" in friend

    assert (
        _render_prompt_context(
            context, metadata={"agentKind": "memory_admin", "bookId": book_id}
        )
        == ""
    )
    assert _render_prompt_context(context, metadata={"agentKind": "memory_admin"}) == ""


def test_wiki_index_context_empty_for_admin_without_render_call() -> None:
    """锚点：§2.3 memory-wiki-index 对管理员返回空串且不调用 render_index；书友仍按原规则。"""
    from bookfriend.novel_app.memory.context import build_wiki_index_prompt_context

    service = _FakeIndexService("目录快照文本")
    box = _box(service, enabled=True)
    context = build_wiki_index_prompt_context(box)

    assert (
        _render_prompt_context(
            context,
            metadata={"agentKind": "memory_admin", "bookId": "book-A"},
            session_id="sess-admin",
        )
        == ""
    )
    assert (
        _render_prompt_context(
            context,
            metadata={"agentKind": "memory_admin"},
            session_id="sess-admin-user",
        )
        == ""
    )
    assert service.index_calls == []

    rendered_friend = _render_prompt_context(
        context,
        metadata={"bookId": "book-A"},
        session_id="sess-friend",
    )
    assert rendered_friend.strip() == "目录快照文本"
    assert service.index_calls == [("book-A", None)]


# ---------------------------------------------------------------------------
# D. 摄入隔离（§2.1）
# ---------------------------------------------------------------------------


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(json.dumps(record, ensure_ascii=False) for record in records)
    path.write_text(text + "\n", encoding="utf-8")


def _jsonl_header(
    session_id: str,
    metadata: dict[str, Any],
    *,
    origin: str | None = None,
) -> dict[str, Any]:
    header: dict[str, Any] = {
        "version": 1,
        "id": session_id,
        "createdAt": 1_700_000_000_000,
        "metadata": metadata,
    }
    if origin is not None:
        header["origin"] = origin
    return {"type": "session/header", "header": header}


def _jsonl_turn(
    user_text: str = "读者提问", assistant_text: str = "书友回答"
) -> list[dict[str, Any]]:
    return [
        {"seq": 0, "time": 1_700_000_000_000, "type": "turn/start", "data": {}},
        {
            "seq": 1,
            "time": 1_700_000_000_100,
            "type": "user/message",
            "data": {"role": "user", "content": [{"type": "text", "text": user_text}]},
        },
        {
            "seq": 2,
            "time": 1_700_000_000_200,
            "type": "assistant/message",
            "data": {
                "turn": 1,
                "step": 1,
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": assistant_text}],
                },
            },
        },
        {"seq": 3, "time": 1_700_000_000_300, "type": "turn/end", "data": {}},
    ]


def _projector(repo: Any, paths: dict[str, Path]) -> Any:
    from bookfriend.novel_app.memory.ingest import ConversationProjector

    return ConversationProjector(
        repo,
        list_session_ids=lambda: list(paths.keys()),
        session_file_path=lambda session_id: paths[session_id],
        clock_ms=lambda: 1_700_000_000_000,
    )


def test_projector_skips_memory_admin_session_without_side_effects(tmp_path: Path) -> None:
    """锚点：§2.1 ConversationProjector 对 agentKind=memory_admin 返回 0、不落库、不推进游标、无 errors。"""
    repo = _new_repo()
    book_path = tmp_path / "admin-book.jsonl"
    _write_jsonl(
        book_path,
        [
            _jsonl_header(
                "sess-admin-book", {"agentKind": "memory_admin", "bookId": "book-A"}
            ),
            *_jsonl_turn("管理员提问", "管理员回答"),
        ],
    )
    user_path = tmp_path / "admin-user.jsonl"
    _write_jsonl(
        user_path,
        [
            _jsonl_header("sess-admin-user", {"agentKind": "memory_admin"}),
            *_jsonl_turn("管理对话问题", "管理对话回答"),
        ],
    )
    projector = _projector(
        repo, {"sess-admin-book": book_path, "sess-admin-user": user_path}
    )
    result = projector.reconcile_all()
    assert result == {"sess-admin-book": 0, "sess-admin-user": 0}
    assert projector.last_errors() == []
    assert repo.get_ingest_cursor("sess-admin-book") == -1
    assert repo.get_ingest_cursor("sess-admin-user") == -1
    assert repo.stats_snapshot()["total_conversations"] == 0
    assert repo.count_unprocessed_closed_turns() == {}
    assert (
        repo.fetch_unprocessed_batch(
            book_id="book-A",
            max_messages=100,
            max_dialogue_chars=100_000,
            context_per_message_chars=6000,
        )
        == []
    )
    assert (
        repo.fetch_unprocessed_batch(
            book_id=None,
            max_messages=100,
            max_dialogue_chars=100_000,
            context_per_message_chars=6000,
        )
        == []
    )


def test_projector_ingests_friend_skips_admin_and_keeps_subagent_skip(
    tmp_path: Path,
) -> None:
    """锚点：§2.1 同一轮对账中正常书友会话仍正常摄入，管理员与子代理会话均被跳过且光标不推进。"""
    repo = _new_repo()
    friend_path = tmp_path / "friend.jsonl"
    _write_jsonl(
        friend_path,
        [_jsonl_header("sess-friend", {"bookId": "book-A"}), *_jsonl_turn("读者提问", "书友回答")],
    )
    admin_path = tmp_path / "admin.jsonl"
    _write_jsonl(
        admin_path,
        [
            _jsonl_header(
                "sess-admin", {"agentKind": "memory_admin", "bookId": "book-A"}
            ),
            *_jsonl_turn("管理员提问", "管理员回答"),
        ],
    )
    subagent_path = tmp_path / "subagent.jsonl"
    _write_jsonl(
        subagent_path,
        [
            _jsonl_header("sess-child", {"bookId": "book-A"}, origin="subagent"),
            *_jsonl_turn("子代理提问", "子代理回答"),
        ],
    )
    projector = _projector(
        repo,
        {
            "sess-friend": friend_path,
            "sess-admin": admin_path,
            "sess-child": subagent_path,
        },
    )
    result = projector.reconcile_all()
    assert result == {"sess-friend": 2, "sess-admin": 0, "sess-child": 0}
    assert projector.last_errors() == []
    assert repo.get_ingest_cursor("sess-friend") == 3
    assert repo.get_ingest_cursor("sess-admin") == -1
    assert repo.get_ingest_cursor("sess-child") == -1
    messages = repo.fetch_unprocessed_batch(
        book_id="book-A",
        max_messages=100,
        max_dialogue_chars=100_000,
        context_per_message_chars=6000,
    )
    assert [(message.session_id, message.kind, message.content) for message in messages] == [
        ("sess-friend", "user", "读者提问"),
        ("sess-friend", "reply", "书友回答"),
    ]
    assert repo.stats_snapshot()["total_conversations"] == 2
    assert repo.count_unprocessed_closed_turns().get("book-A") == 1


# ---------------------------------------------------------------------------
# E. InMemoryMemoryRepo admin_*（§5.2）
# ---------------------------------------------------------------------------


def test_repo_admin_get_page_returns_any_status_and_missing_raises() -> None:
    """锚点：§5.2 admin_get_page 返回任意作用域/状态页；不存在抛 MemoryPageNotFoundError。"""
    from bookfriend.novel_app.memory.repo import MemoryPageNotFoundError

    repo = _new_repo()
    ids = _insert_messages(repo, ["证据一"])
    active = _create_page(
        repo, title="活跃页", scope="user", book_id=None, evidence=(ids[0],), now_ms=1000
    )
    dormant = _dormant(repo, _create_page(repo, title="休眠页", now_ms=1100), now_ms=1200)
    retired = _retire_via_b(repo, _create_page(repo, title="已遗忘页", now_ms=1300), now_ms=1400)
    explicit = _create_page(
        repo, title="显式页", origin="explicit", scope="user", book_id=None, now_ms=1500
    )

    assert repo.admin_get_page(page_id=active.id).id == active.id
    assert repo.admin_get_page(page_id=dormant.id).status == "dormant"
    assert repo.admin_get_page(page_id=retired.id).status == "retired"
    fetched_explicit = repo.admin_get_page(page_id=explicit.id)
    assert fetched_explicit.origin == "explicit"
    assert fetched_explicit.title == "显式页"

    with pytest.raises(MemoryPageNotFoundError) as excinfo:
        repo.admin_get_page(page_id="no-such-page")
    assert excinfo.value.code == "MEMORY_PAGE_NOT_FOUND"


def test_repo_admin_list_pages_scope_semantics_and_book_requires_bound() -> None:
    """锚点：§5.2 admin_list_pages scope context/user/book；bound None 时 book 抛 MemoryInvalidInputError。"""
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError

    repo = _new_repo()
    user_page = _create_page(repo, title="跨书页", scope="user", book_id=None, now_ms=1000)
    book_a = _create_page(repo, title="A书页", scope="book", book_id="book-A", now_ms=2000)
    book_b = _create_page(repo, title="B书页", scope="book", book_id="book-B", now_ms=3000)
    dormant_a = _dormant(
        repo, _create_page(repo, title="A休眠页", scope="book", book_id="book-A", now_ms=2500), now_ms=2600
    )
    retired_a = _retire_via_b(
        repo, _create_page(repo, title="A遗忘页", scope="book", book_id="book-A", now_ms=2700), now_ms=2800
    )

    pages, total = repo.admin_list_pages(
        scope="context", bound_book_id="book-A", status=None, query=None, limit=50, offset=0
    )
    assert total == 4
    assert {p.id for p in pages} == {user_page.id, book_a.id, dormant_a.id, retired_a.id}
    assert all(p.id != book_b.id for p in pages)

    pages_none, total_none = repo.admin_list_pages(
        scope="context", bound_book_id=None, status=None, query=None, limit=50, offset=0
    )
    assert total_none == 1
    assert [p.id for p in pages_none] == [user_page.id]

    user_only, user_total = repo.admin_list_pages(
        scope="user", bound_book_id="book-A", status=None, query=None, limit=50, offset=0
    )
    assert [p.id for p in user_only] == [user_page.id]
    assert user_total == 1

    book_only, book_total = repo.admin_list_pages(
        scope="book", bound_book_id="book-A", status=None, query=None, limit=50, offset=0
    )
    assert book_total == 3
    assert {p.id for p in book_only} == {book_a.id, dormant_a.id, retired_a.id}

    with pytest.raises(MemoryInvalidInputError) as exc_book:
        repo.admin_list_pages(
            scope="book", bound_book_id=None, status=None, query=None, limit=10, offset=0
        )
    assert exc_book.value.code == "MEMORY_INVALID_INPUT"

    for bad_scope in ("all", "", 3):
        with pytest.raises(MemoryInvalidInputError):
            repo.admin_list_pages(
                scope=bad_scope,
                bound_book_id="book-A",
                status=None,
                query=None,
                limit=10,
                offset=0,
            )


def test_repo_admin_list_pages_filters_status_query_casefold_and_literal_wildcards() -> None:
    """锚点：§5.2 status 过滤；query 大小写不敏感子串且 %/_ 按字面处理（非 LIKE 通配符）。"""
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError

    repo = _new_repo()
    p_upper = _create_page(
        repo, title="Reading Preference", summary="Likes Mystery", body="base", scope="user", book_id=None, now_ms=1000
    )
    p_pct = _create_page(
        repo, title="折扣偏好", summary="满减", body="折扣100%满意", scope="user", book_id=None, now_ms=1100
    )
    p_pct_like = _create_page(
        repo, title="折扣干扰", summary="满减", body="折扣1000满意", scope="user", book_id=None, now_ms=1200
    )
    p_underscore = _create_page(
        repo, title="a_b 标题", summary="下划线", body="正文", scope="user", book_id=None, now_ms=1300
    )
    p_underscore_any = _create_page(
        repo, title="axb 标题", summary="下划线", body="正文", scope="user", book_id=None, now_ms=1400
    )
    dormant_hidden = _dormant(
        repo,
        _create_page(
            repo, title="mystery dormant", summary="s", body="b", scope="user", book_id=None, now_ms=1500
        ),
        now_ms=1600,
    )

    pages, total = repo.admin_list_pages(
        scope="user", bound_book_id=None, status="active", query="READING preference", limit=50, offset=0
    )
    assert [p.id for p in pages] == [p_upper.id]
    assert total == 1

    pages_summary, total_summary = repo.admin_list_pages(
        scope="user", bound_book_id=None, status=None, query="MYSTERY", limit=50, offset=0
    )
    assert [p.id for p in pages_summary] == [dormant_hidden.id, p_upper.id]
    assert total_summary == 2

    pages_pct, total_pct = repo.admin_list_pages(
        scope="user", bound_book_id=None, status=None, query="100%", limit=50, offset=0
    )
    assert total_pct == 1
    assert [p.id for p in pages_pct] == [p_pct.id]
    assert p_pct_like.id != p_pct.id

    pages_under, total_under = repo.admin_list_pages(
        scope="user", bound_book_id=None, status=None, query="a_b", limit=50, offset=0
    )
    assert total_under == 1
    assert [p.id for p in pages_under] == [p_underscore.id]
    assert p_underscore_any.id != p_underscore.id

    dormant_pages, dormant_total = repo.admin_list_pages(
        scope="user", bound_book_id=None, status="dormant", query=None, limit=50, offset=0
    )
    assert [p.id for p in dormant_pages] == [dormant_hidden.id]
    assert dormant_total == 1

    for bad_status in ("enabled", "", 5):
        with pytest.raises(MemoryInvalidInputError):
            repo.admin_list_pages(
                scope="user", bound_book_id=None, status=bad_status, query=None, limit=10, offset=0
            )
    for bad_query in ("", 5):
        with pytest.raises(MemoryInvalidInputError):
            repo.admin_list_pages(
                scope="user", bound_book_id=None, status=None, query=bad_query, limit=10, offset=0
            )


def test_repo_admin_list_pages_orders_paginates_total_and_rejects_negative_paging() -> None:
    """锚点：§5.2 排序 updated_at_ms DESC, id ASC；total 不受 limit/offset 影响；负 limit/offset 拒绝。"""
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError

    repo = _new_repo()
    p1 = _create_page(repo, title="页一", scope="user", book_id=None, now_ms=1000)
    p2 = _create_page(repo, title="页二", scope="user", book_id=None, now_ms=3000)
    p3 = _create_page(repo, title="页三", scope="user", book_id=None, now_ms=2000)
    p4 = _create_page(repo, title="页四", scope="user", book_id=None, now_ms=3000)
    expected_order = sorted([p1, p2, p3, p4], key=lambda page: (-page.updated_at_ms, page.id))

    all_pages, total = repo.admin_list_pages(
        scope="user", bound_book_id=None, status=None, query=None, limit=50, offset=0
    )
    assert total == 4
    assert [p.id for p in all_pages] == [p.id for p in expected_order]

    mid_page, mid_total = repo.admin_list_pages(
        scope="user", bound_book_id=None, status=None, query=None, limit=2, offset=1
    )
    assert mid_total == 4
    assert [p.id for p in mid_page] == [p.id for p in expected_order[1:3]]

    tail_page, tail_total = repo.admin_list_pages(
        scope="user", bound_book_id=None, status=None, query=None, limit=10, offset=10
    )
    assert tail_page == []
    assert tail_total == 4

    for limit, offset in ((-1, 0), (10, -1)):
        with pytest.raises(MemoryInvalidInputError):
            repo.admin_list_pages(
                scope="user", bound_book_id=None, status=None, query=None, limit=limit, offset=offset
            )


def test_repo_admin_update_page_updates_fields_revision_evidence_and_allows_explicit() -> None:
    """锚点：§5.2 admin_update_page 字段/版本/时间更新、保持 origin/status/access/created、修订快照更新后内容、复制证据；显式页允许。"""
    repo = _new_repo()
    ids = _insert_messages(repo, ["读者喜欢对照分析", "读者不喜欢冗长描写"])
    page = _create_page(
        repo,
        title="原始标题",
        summary="原始摘要",
        body="原始正文",
        importance=2,
        evidence=(ids[0],),
        now_ms=1000,
    )
    repo.touch_page_access(page_id=page.id, now_ms=1500)
    updated = repo.admin_update_page(
        page_id=page.id,
        expected_version=1,
        title="新标题",
        summary="新摘要",
        body_markdown="新正文",
        importance=5,
        scope="user",
        book_id=None,
        reason="读者校正记忆",
        now_ms=9000,
    )
    assert updated.id == page.id
    assert updated.scope == "user" and updated.book_id is None
    assert updated.title == "新标题"
    assert updated.summary == "新摘要"
    assert updated.body_markdown == "新正文"
    assert updated.importance == 5
    assert updated.origin == "auto"
    assert updated.status == "active"
    assert updated.version == 2
    assert updated.created_at_ms == 1000
    assert updated.updated_at_ms == 9000
    assert updated.access_count == 1
    assert updated.last_accessed_at_ms == 1500

    revision = _revision(repo, page.id, 2)
    assert revision.action == "update"
    assert revision.actor == "memory_admin"
    assert revision.reason == "读者校正记忆"
    assert revision.snapshot_title == "新标题"
    assert revision.snapshot_summary == "新摘要"
    assert revision.snapshot_body == "新正文"
    assert revision.created_at_ms == 9000
    assert _revision(repo, page.id, 1).action == "create"

    assert _evidence_tuples(repo, page.id, 1) == [(1, ids[0], "读者喜欢对照分析", 1000)]
    assert _evidence_tuples(repo, page.id, 2) == [(2, ids[0], "读者喜欢对照分析", 1000)]

    explicit_page = _create_page(
        repo,
        title="显式页",
        summary="显式摘要",
        body="显式正文",
        origin="explicit",
        now_ms=1100,
    )
    explicit_updated = repo.admin_update_page(
        page_id=explicit_page.id,
        expected_version=1,
        title="显式新标题",
        summary="显式新摘要",
        body_markdown="显式新正文",
        importance=3,
        scope="book",
        book_id="book-A",
        reason="读者要求修改显式记忆",
        now_ms=9500,
    )
    assert explicit_updated.origin == "explicit"
    assert explicit_updated.version == 2
    assert explicit_updated.title == "显式新标题"
    explicit_revision = _revision(repo, explicit_page.id, 2)
    assert explicit_revision.action == "update"
    assert explicit_revision.actor == "memory_admin"
    assert explicit_revision.reason == "读者要求修改显式记忆"


def test_repo_admin_update_page_errors_missing_conflict_status_and_scope() -> None:
    """锚点：§5.2 不存在→NotFound；版本冲突/非 active→Conflict；scope-book 约束非法→InvalidInput；失败零副作用。"""
    from bookfriend.novel_app.memory.repo import (
        MemoryInvalidInputError,
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
    )

    repo = _new_repo()
    page = _create_page(repo, title="活跃页", now_ms=1000)
    with pytest.raises(MemoryPageNotFoundError):
        repo.admin_update_page(
            page_id="missing-page",
            expected_version=1,
            title="x",
            summary="s",
            body_markdown="b",
            importance=3,
            scope="book",
            book_id="book-A",
            reason="r",
            now_ms=2000,
        )

    with pytest.raises(MemoryRepoConflictError):
        repo.admin_update_page(
            page_id=page.id,
            expected_version=99,
            title="不应写入",
            summary="s",
            body_markdown="b",
            importance=3,
            scope="book",
            book_id="book-A",
            reason="r",
            now_ms=2000,
        )
    assert repo.admin_get_page(page_id=page.id).version == 1
    assert repo.admin_get_page(page_id=page.id).title == "活跃页"
    assert len(repo.list_recent_revisions(page_id=page.id, limit=10)) == 1

    dormant_page = _dormant(repo, _create_page(repo, title="休眠页", now_ms=2100), now_ms=2200)
    with pytest.raises(MemoryRepoConflictError):
        repo.admin_update_page(
            page_id=dormant_page.id,
            expected_version=dormant_page.version,
            title="不应写入",
            summary="s",
            body_markdown="b",
            importance=3,
            scope="book",
            book_id="book-A",
            reason="r",
            now_ms=3000,
        )
    assert repo.admin_get_page(page_id=dormant_page.id).status == "dormant"
    assert repo.admin_get_page(page_id=dormant_page.id).version == dormant_page.version

    retired_page = _retire_via_b(repo, _create_page(repo, title="将遗忘", now_ms=2300), now_ms=2400)
    revision_count = len(repo.list_recent_revisions(page_id=retired_page.id, limit=20))
    with pytest.raises(MemoryRepoConflictError):
        repo.admin_update_page(
            page_id=retired_page.id,
            expected_version=retired_page.version,
            title="不应写入",
            summary="s",
            body_markdown="b",
            importance=3,
            scope="book",
            book_id="book-A",
            reason="r",
            now_ms=3000,
        )
    assert repo.admin_get_page(page_id=retired_page.id).status == "retired"
    assert len(repo.list_recent_revisions(page_id=retired_page.id, limit=20)) == revision_count

    for bad_scope, bad_book in (
        ("book", None),
        ("book", ""),
        ("user", "book-A"),
        ("context", None),
        ("other", "book-A"),
    ):
        with pytest.raises(MemoryInvalidInputError):
            repo.admin_update_page(
                page_id=page.id,
                expected_version=1,
                title="不应写入",
                summary="s",
                body_markdown="b",
                importance=3,
                scope=bad_scope,
                book_id=bad_book,
                reason="r",
                now_ms=4000,
            )
    current = repo.admin_get_page(page_id=page.id)
    assert (current.version, current.title, current.scope, current.book_id) == (
        1,
        "活跃页",
        "book",
        "book-A",
    )
    assert len(repo.list_recent_revisions(page_id=page.id, limit=10)) == 1


def test_repo_admin_merge_pages_merges_retires_evidence_and_promotes_explicit() -> None:
    """锚点：§5.2 admin_merge_pages 目标更新/源页 retire（reason 前缀）/证据并集去重保序/源页复制自身证据/explicit 提升。"""
    repo = _new_repo()
    ids = _insert_messages(repo, ["证据一", "证据二", "证据三", "证据四"])
    target = _create_page(
        repo, title="目标页", summary="目标摘要", body="目标正文", importance=2, evidence=(ids[1],), now_ms=1500
    )
    source_one = _create_page(
        repo,
        title="源页一",
        summary="摘要一",
        body="正文一",
        importance=3,
        evidence=(ids[0], ids[1]),
        now_ms=1000,
    )
    source_two = _create_page(
        repo,
        title="源页二",
        summary="摘要二",
        body="正文二",
        origin="explicit",
        now_ms=1200,
    )
    repo.touch_page_access(page_id=target.id, now_ms=1600)

    merged_target, retired_sources = repo.admin_merge_pages(
        target_page_id=target.id,
        page_versions=[(source_one.id, 1), (target.id, 1), (source_two.id, 1)],
        title="合并后标题",
        summary="合并后摘要",
        body_markdown="合并后正文",
        importance=5,
        reason="合并重复页",
        now_ms=9000,
    )
    assert merged_target.id == target.id
    assert merged_target.title == "合并后标题"
    assert merged_target.summary == "合并后摘要"
    assert merged_target.body_markdown == "合并后正文"
    assert merged_target.importance == 5
    assert merged_target.origin == "explicit"
    assert merged_target.status == "active"
    assert merged_target.scope == "book" and merged_target.book_id == "book-A"
    assert merged_target.version == 2
    assert merged_target.created_at_ms == 1500
    assert merged_target.updated_at_ms == 9000
    assert merged_target.access_count == 1
    assert merged_target.last_accessed_at_ms == 1600

    assert [p.id for p in retired_sources] == [source_one.id, source_two.id]
    s1, s2 = retired_sources
    assert s1.status == "retired" and s1.version == 2
    assert s1.title == "源页一"
    assert s1.summary == "摘要一"
    assert s1.body_markdown == "正文一"
    assert s1.importance == 3
    assert s1.origin == "auto"
    assert s1.updated_at_ms == 9000
    assert s1.created_at_ms == 1000
    assert s2.status == "retired" and s2.version == 2
    assert s2.title == "源页二"
    assert s2.origin == "explicit"
    assert s2.updated_at_ms == 9000

    target_rev = _revision(repo, target.id, 2)
    assert target_rev.action == "update"
    assert target_rev.actor == "memory_admin"
    assert target_rev.reason == "合并重复页"
    assert target_rev.snapshot_title == "合并后标题"
    assert target_rev.snapshot_summary == "合并后摘要"
    assert target_rev.snapshot_body == "合并后正文"
    assert target_rev.created_at_ms == 9000

    s1_rev = _revision(repo, source_one.id, 2)
    assert s1_rev.action == "retire"
    assert s1_rev.actor == "memory_admin"
    assert s1_rev.reason == f"合并至 {target.id}：合并重复页"
    assert s1_rev.snapshot_title == "源页一"
    assert s1_rev.snapshot_body == "正文一"
    assert s1_rev.created_at_ms == 9000
    s2_rev = _revision(repo, source_two.id, 2)
    assert s2_rev.action == "retire"
    assert s2_rev.actor == "memory_admin"
    assert s2_rev.reason == f"合并至 {target.id}：合并重复页"
    assert s2_rev.snapshot_title == "源页二"
    assert s2_rev.snapshot_body == "正文二"

    assert _evidence_tuples(repo, target.id, 2) == [
        (2, ids[0], "证据一", 1000),
        (2, ids[1], "证据二", 1000),
    ]
    assert _evidence_tuples(repo, target.id, 1) == [(1, ids[1], "证据二", 1500)]
    assert _evidence_tuples(repo, source_one.id, 1) == [
        (1, ids[0], "证据一", 1000),
        (1, ids[1], "证据二", 1000),
    ]
    assert _evidence_tuples(repo, source_one.id, 2) == [
        (2, ids[0], "证据一", 1000),
        (2, ids[1], "证据二", 1000),
    ]
    assert _evidence_tuples(repo, source_two.id, 2) == []

    # 无 explicit 源时保持目标原 origin=auto，并使用入参 importance
    auto_target = _create_page(repo, title="自动目标", importance=3, now_ms=3000)
    auto_source = _create_page(repo, title="自动源", importance=5, now_ms=3100)
    auto_merged, auto_sources = repo.admin_merge_pages(
        target_page_id=auto_target.id,
        page_versions=[(auto_target.id, 1), (auto_source.id, 1)],
        title="自动合并",
        summary="自动摘要",
        body_markdown="自动正文",
        importance=2,
        reason="自动合并",
        now_ms=9600,
    )
    assert auto_merged.origin == "auto"
    assert auto_merged.importance == 2
    assert auto_merged.version == 2
    assert [p.id for p in auto_sources] == [auto_source.id]
    assert auto_sources[0].status == "retired" and auto_sources[0].version == 2


def test_repo_admin_merge_pages_rejects_missing_target_duplicate_and_too_few() -> None:
    """锚点：§5.2 合并参数结构错误：数量不足/target 不在/重复→InvalidInput；页不存在→NotFound；零副作用。"""
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError, MemoryPageNotFoundError

    repo = _new_repo()
    target = _create_page(repo, title="目标", now_ms=1000)
    source_one = _create_page(repo, title="源一", now_ms=1100)
    source_two = _create_page(repo, title="源二", now_ms=1200)
    before = {p.id: _page_signature(p) for p in (target, source_one, source_two)}

    invalid_cases = [
        dict(target_page_id=target.id, page_versions=[(target.id, 1)]),
        dict(target_page_id=target.id, page_versions=[]),
        dict(target_page_id=target.id, page_versions=[(source_one.id, 1), (source_two.id, 1)]),
        dict(target_page_id="missing-target", page_versions=[(target.id, 1), (source_one.id, 1)]),
        dict(
            target_page_id=target.id,
            page_versions=[(target.id, 1), (source_one.id, 1), (source_one.id, 1)],
        ),
    ]
    for kwargs in invalid_cases:
        with pytest.raises(MemoryInvalidInputError):
            repo.admin_merge_pages(
                **kwargs,
                title="合并",
                summary="摘要",
                body_markdown="正文",
                importance=3,
                reason="合并",
                now_ms=5000,
            )

    with pytest.raises(MemoryPageNotFoundError):
        repo.admin_merge_pages(
            target_page_id=target.id,
            page_versions=[(target.id, 1), ("ghost-page", 1)],
            title="合并",
            summary="摘要",
            body_markdown="正文",
            importance=3,
            reason="合并",
            now_ms=5000,
        )

    for page in (target, source_one, source_two):
        current = repo.admin_get_page(page_id=page.id)
        assert _page_signature(current) == before[page.id]
        assert len(repo.list_recent_revisions(page_id=page.id, limit=20)) == 1


def test_repo_admin_merge_pages_conflicts_and_rolls_back_all() -> None:
    """锚点：§5.2 任一非 active / 混合 scope / 版本不符→Conflict，全有或全无回滚（状态/修订/证据不变）。"""

    from bookfriend.novel_app.memory.repo import MemoryRepoConflictError

    def setup():
        repo = _new_repo()
        target = _create_page(repo, title="目标", now_ms=1000)
        source_one = _create_page(repo, title="源一", now_ms=1100)
        source_two = _create_page(repo, title="源二", now_ms=1200)
        return repo, target, source_one, source_two

    # 1) 源页 dormant
    repo, target, s1, s2 = setup()
    dormant_s2 = _dormant(repo, s2, now_ms=1300)
    tracked = (target, s1, dormant_s2)
    snapshot = {p.id: _page_signature(repo.admin_get_page(page_id=p.id)) for p in tracked}
    revisions_before = {p.id: len(repo.list_recent_revisions(page_id=p.id, limit=50)) for p in tracked}
    with pytest.raises(MemoryRepoConflictError):
        repo.admin_merge_pages(
            target_page_id=target.id,
            page_versions=[(target.id, 1), (s1.id, 1), (s2.id, dormant_s2.version)],
            title="合并",
            summary="摘要",
            body_markdown="正文",
            importance=3,
            reason="合并",
            now_ms=5000,
        )
    for pid in snapshot:
        assert _page_signature(repo.admin_get_page(page_id=pid)) == snapshot[pid]
        assert len(repo.list_recent_revisions(page_id=pid, limit=50)) == revisions_before[pid]

    # 2) 混合作用域（user + book）
    repo, target, s1, s2 = setup()
    user_page = _create_page(
        repo, title="跨书页", scope="user", book_id=None, now_ms=1350
    )
    tracked = (target, s1, user_page)
    snapshot = {p.id: _page_signature(repo.admin_get_page(page_id=p.id)) for p in tracked}
    with pytest.raises(MemoryRepoConflictError):
        repo.admin_merge_pages(
            target_page_id=target.id,
            page_versions=[(target.id, 1), (s1.id, 1), (user_page.id, 1)],
            title="合并",
            summary="摘要",
            body_markdown="正文",
            importance=3,
            reason="合并",
            now_ms=5000,
        )
    for pid in snapshot:
        assert _page_signature(repo.admin_get_page(page_id=pid)) == snapshot[pid]

    # 3) 混合 book 作用域（book-A + book-B）
    repo, target, s1, s2 = setup()
    other_book = _create_page(
        repo, title="他书页", scope="book", book_id="book-B", now_ms=1400
    )
    tracked = (target, s1, other_book)
    snapshot = {p.id: _page_signature(repo.admin_get_page(page_id=p.id)) for p in tracked}
    with pytest.raises(MemoryRepoConflictError):
        repo.admin_merge_pages(
            target_page_id=target.id,
            page_versions=[(target.id, 1), (s1.id, 1), (other_book.id, 1)],
            title="合并",
            summary="摘要",
            body_markdown="正文",
            importance=3,
            reason="合并",
            now_ms=5000,
        )
    for pid in snapshot:
        assert _page_signature(repo.admin_get_page(page_id=pid)) == snapshot[pid]

    # 4) 版本不符
    repo, target, s1, s2 = setup()
    tracked = (target, s1, s2)
    snapshot = {p.id: _page_signature(repo.admin_get_page(page_id=p.id)) for p in tracked}
    with pytest.raises(MemoryRepoConflictError):
        repo.admin_merge_pages(
            target_page_id=target.id,
            page_versions=[(target.id, 1), (s1.id, 99), (s2.id, 1)],
            title="合并",
            summary="摘要",
            body_markdown="正文",
            importance=3,
            reason="合并",
            now_ms=5000,
        )
    for pid in snapshot:
        assert _page_signature(repo.admin_get_page(page_id=pid)) == snapshot[pid]

    # 5) 源页已 retired
    repo, target, s1, s2 = setup()
    retired_s2 = _retire_via_b(repo, s2, now_ms=1450)
    tracked = (target, s1, retired_s2)
    snapshot = {p.id: _page_signature(repo.admin_get_page(page_id=p.id)) for p in tracked}
    with pytest.raises(MemoryRepoConflictError):
        repo.admin_merge_pages(
            target_page_id=target.id,
            page_versions=[(target.id, 1), (s1.id, 1), (s2.id, retired_s2.version)],
            title="合并",
            summary="摘要",
            body_markdown="正文",
            importance=3,
            reason="合并",
            now_ms=5000,
        )
    for pid in snapshot:
        assert _page_signature(repo.admin_get_page(page_id=pid)) == snapshot[pid]


def test_repo_admin_retire_page_from_active_and_dormant_success() -> None:
    """锚点：§5.2 admin_retire_page 允许 active/dormant；version+1；revision retire/memory_admin；证据复制；保持其他字段与访问统计。"""
    repo = _new_repo()
    ids = _insert_messages(repo, ["证据一"])
    active = _create_page(
        repo,
        title="活跃页",
        summary="活跃摘要",
        body="活跃正文",
        importance=4,
        evidence=(ids[0],),
        now_ms=1000,
    )
    repo.touch_page_access(page_id=active.id, now_ms=1500)
    retired = repo.admin_retire_page(
        page_id=active.id, expected_version=1, reason="读者要求遗忘", now_ms=9000
    )
    assert retired.status == "retired"
    assert retired.version == 2
    assert retired.updated_at_ms == 9000
    assert retired.title == "活跃页"
    assert retired.summary == "活跃摘要"
    assert retired.body_markdown == "活跃正文"
    assert retired.importance == 4
    assert retired.origin == "auto"
    assert retired.created_at_ms == 1000
    assert retired.access_count == 1
    assert retired.last_accessed_at_ms == 1500
    revision = _revision(repo, active.id, 2)
    assert revision.action == "retire"
    assert revision.actor == "memory_admin"
    assert revision.reason == "读者要求遗忘"
    assert revision.snapshot_title == "活跃页"
    assert revision.snapshot_body == "活跃正文"
    assert revision.created_at_ms == 9000
    assert _evidence_tuples(repo, active.id, 2) == [(2, ids[0], "证据一", 1000)]

    dormant_page = _dormant(repo, _create_page(repo, title="休眠页", now_ms=1100), now_ms=2000)
    assert dormant_page.version == 2 and dormant_page.status == "dormant"
    retired_dormant = repo.admin_retire_page(
        page_id=dormant_page.id, expected_version=2, reason="遗忘休眠页", now_ms=9500
    )
    assert retired_dormant.status == "retired"
    assert retired_dormant.version == 3
    assert retired_dormant.updated_at_ms == 9500
    dormant_rev = _revision(repo, dormant_page.id, 3)
    assert dormant_rev.action == "retire"
    assert dormant_rev.actor == "memory_admin"
    assert dormant_rev.reason == "遗忘休眠页"


def test_repo_admin_retire_and_restore_errors() -> None:
    """锚点：§5.2 retire 不允许 retired/版本冲突/不存在；restore 不允许 active/版本冲突/不存在，失败零副作用。"""
    from bookfriend.novel_app.memory.repo import MemoryPageNotFoundError, MemoryRepoConflictError

    repo = _new_repo()
    page = _create_page(repo, title="活跃页", now_ms=1000)
    first = repo.admin_retire_page(
        page_id=page.id, expected_version=1, reason="先遗忘", now_ms=2000
    )
    rev_count = len(repo.list_recent_revisions(page_id=page.id, limit=50))
    with pytest.raises(MemoryRepoConflictError):
        repo.admin_retire_page(
            page_id=page.id, expected_version=first.version, reason="重复遗忘", now_ms=3000
        )
    assert repo.admin_get_page(page_id=page.id).status == "retired"
    assert repo.admin_get_page(page_id=page.id).version == 2
    assert len(repo.list_recent_revisions(page_id=page.id, limit=50)) == rev_count

    with pytest.raises(MemoryPageNotFoundError):
        repo.admin_retire_page(page_id="missing-page", expected_version=1, reason="不存在", now_ms=4000)

    active_two = _create_page(repo, title="另一页", now_ms=1100)
    with pytest.raises(MemoryRepoConflictError):
        repo.admin_retire_page(
            page_id=active_two.id, expected_version=99, reason="版本过期", now_ms=5000
        )
    assert repo.admin_get_page(page_id=active_two.id).status == "active"
    assert repo.admin_get_page(page_id=active_two.id).version == 1
    assert len(repo.list_recent_revisions(page_id=active_two.id, limit=50)) == 1

    with pytest.raises(MemoryRepoConflictError):
        repo.admin_restore_page(
            page_id=active_two.id, expected_version=1, reason="活跃不可恢复", now_ms=6000
        )
    assert repo.admin_get_page(page_id=active_two.id).status == "active"
    assert repo.admin_get_page(page_id=active_two.id).version == 1
    assert len(repo.list_recent_revisions(page_id=active_two.id, limit=50)) == 1

    dormant_page = _dormant(repo, _create_page(repo, title="休眠页", now_ms=2100), now_ms=2200)
    dormant_rev_count = len(repo.list_recent_revisions(page_id=dormant_page.id, limit=50))
    with pytest.raises(MemoryRepoConflictError):
        repo.admin_restore_page(
            page_id=dormant_page.id, expected_version=99, reason="版本不符", now_ms=7000
        )
    assert repo.admin_get_page(page_id=dormant_page.id).status == "dormant"
    assert len(repo.list_recent_revisions(page_id=dormant_page.id, limit=50)) == dormant_rev_count

    with pytest.raises(MemoryPageNotFoundError):
        repo.admin_restore_page(page_id="missing-page", expected_version=1, reason="不存在", now_ms=7000)


def test_repo_admin_restore_page_from_dormant_retired_and_explicit() -> None:
    """锚点：§5.2 admin_restore_page 允许 dormant/retired（含 explicit）；version+1；revive 修订；不改 access/last_accessed；复制证据。"""
    repo = _new_repo()
    ids = _insert_messages(repo, ["证据一"])
    dormant_source = _create_page(
        repo, title="休眠页", summary="休眠摘要", body="休眠正文", importance=4, now_ms=1000
    )
    repo.touch_page_access(page_id=dormant_source.id, now_ms=1500)
    dormant_page = _dormant(repo, dormant_source, now_ms=2000)
    restored = repo.admin_restore_page(
        page_id=dormant_page.id, expected_version=2, reason="读者想恢复", now_ms=9000
    )
    assert restored.status == "active"
    assert restored.version == 3
    assert restored.updated_at_ms == 9000
    assert restored.access_count == 1
    assert restored.last_accessed_at_ms == 1500
    assert restored.title == "休眠页"
    assert restored.importance == 4
    revive_revision = _revision(repo, dormant_page.id, 3)
    assert revive_revision.action == "revive"
    assert revive_revision.actor == "memory_admin"
    assert revive_revision.reason == "读者想恢复"
    assert revive_revision.snapshot_title == "休眠页"

    retired_source = _create_page(
        repo, title="已遗忘页", evidence=(ids[0],), now_ms=1100
    )
    retired_page = repo.admin_retire_page(
        page_id=retired_source.id, expected_version=1, reason="先遗忘", now_ms=2000
    )
    restored_retired = repo.admin_restore_page(
        page_id=retired_page.id, expected_version=2, reason="恢复已遗忘页", now_ms=9500
    )
    assert restored_retired.status == "active"
    assert restored_retired.version == 3
    assert restored_retired.updated_at_ms == 9500
    assert _evidence_tuples(repo, retired_page.id, 3) == [(3, ids[0], "证据一", 1100)]
    retired_revive = _revision(repo, retired_page.id, 3)
    assert retired_revive.action == "revive"
    assert retired_revive.actor == "memory_admin"
    assert retired_revive.reason == "恢复已遗忘页"

    explicit_page = _create_page(repo, title="显式页", origin="explicit", now_ms=1200)
    explicit_retired = repo.admin_retire_page(
        page_id=explicit_page.id, expected_version=1, reason="显式遗忘", now_ms=2000
    )
    explicit_restored = repo.admin_restore_page(
        page_id=explicit_retired.id, expected_version=2, reason="显式恢复", now_ms=9600
    )
    assert explicit_restored.origin == "explicit"
    assert explicit_restored.status == "active"
    assert explicit_restored.version == 3
    assert explicit_restored.title == "显式页"


def test_repo_admin_revert_page_restores_only_content_and_copies_evidence() -> None:
    """锚点：§5.2 admin_revert_page 仅恢复 title/summary/body；保持 scope/book_id/importance/status/origin；reason 前缀；复制当前证据。"""
    repo = _new_repo()
    ids = _insert_messages(repo, ["证据一"])
    initial = _create_page(
        repo,
        title="初版标题",
        summary="初版摘要",
        body="初版正文",
        importance=2,
        evidence=(ids[0],),
        now_ms=1000,
    )
    updated = repo.admin_update_page(
        page_id=initial.id,
        expected_version=1,
        title="第二版标题",
        summary="第二版摘要",
        body_markdown="第二版正文",
        importance=4,
        scope="user",
        book_id=None,
        reason="改版",
        now_ms=2000,
    )
    assert updated.version == 2 and updated.scope == "user"
    repo.touch_page_access(page_id=initial.id, now_ms=2500)
    reverted = repo.admin_revert_page(
        page_id=initial.id, expected_version=2, target_version=1, reason="回到初版", now_ms=9000
    )
    assert reverted.id == initial.id
    assert reverted.title == "初版标题"
    assert reverted.summary == "初版摘要"
    assert reverted.body_markdown == "初版正文"
    assert reverted.scope == "user"
    assert reverted.book_id is None
    assert reverted.importance == 4
    assert reverted.status == "active"
    assert reverted.origin == "auto"
    assert reverted.version == 3
    assert reverted.created_at_ms == 1000
    assert reverted.updated_at_ms == 9000
    assert reverted.access_count == 1
    assert reverted.last_accessed_at_ms == 2500
    revision = _revision(repo, initial.id, 3)
    assert revision.action == "update"
    assert revision.actor == "memory_admin"
    assert revision.reason == "回退至 v1：回到初版"
    assert revision.snapshot_title == "初版标题"
    assert revision.snapshot_summary == "初版摘要"
    assert revision.snapshot_body == "初版正文"
    assert revision.created_at_ms == 9000
    assert _evidence_tuples(repo, initial.id, 2) == [(2, ids[0], "证据一", 1000)]
    assert _evidence_tuples(repo, initial.id, 3) == [(3, ids[0], "证据一", 1000)]


def test_repo_admin_revert_page_errors() -> None:
    """锚点：§5.2 admin_revert_page 不存在→NotFound；非 active/target 非正/>=当前/版本不符→Conflict；失败零副作用。"""
    from bookfriend.novel_app.memory.repo import MemoryPageNotFoundError, MemoryRepoConflictError

    repo = _new_repo()
    page = _create_page(repo, title="初版", now_ms=1000)
    repo.admin_update_page(
        page_id=page.id,
        expected_version=1,
        title="第二版",
        summary="摘要",
        body_markdown="正文",
        importance=3,
        scope="book",
        book_id="book-A",
        reason="更新",
        now_ms=2000,
    )
    rev_count = len(repo.list_recent_revisions(page_id=page.id, limit=50))
    with pytest.raises(MemoryPageNotFoundError):
        repo.admin_revert_page(
            page_id="missing-page", expected_version=2, target_version=1, reason="不存在", now_ms=3000
        )
    for expected_version, target_version in ((2, 0), (2, -1), (2, 2), (2, 3), (99, 1)):
        with pytest.raises(MemoryRepoConflictError):
            repo.admin_revert_page(
                page_id=page.id,
                expected_version=expected_version,
                target_version=target_version,
                reason="非法回退",
                now_ms=4000,
            )
    current = repo.admin_get_page(page_id=page.id)
    assert (current.version, current.title, current.status) == (2, "第二版", "active")
    assert len(repo.list_recent_revisions(page_id=page.id, limit=50)) == rev_count

    dormant_page = _dormant(repo, _create_page(repo, title="休眠页", now_ms=1100), now_ms=1200)
    with pytest.raises(MemoryRepoConflictError):
        repo.admin_revert_page(
            page_id=dormant_page.id, expected_version=2, target_version=1, reason="休眠不可回退", now_ms=5000
        )
    assert repo.admin_get_page(page_id=dormant_page.id).status == "dormant"
    retired_page = _retire_via_b(repo, _create_page(repo, title="已遗忘页", now_ms=1300), now_ms=1400)
    with pytest.raises(MemoryRepoConflictError):
        repo.admin_revert_page(
            page_id=retired_page.id, expected_version=2, target_version=1, reason="已遗忘不可回退", now_ms=5000
        )
    assert repo.admin_get_page(page_id=retired_page.id).status == "retired"


# ---------------------------------------------------------------------------
# F. MemoryServiceFacade admin_*（§5.1 / §5.3）
# ---------------------------------------------------------------------------


def test_facade_admin_read_page_access_rules_and_no_access_touch() -> None:
    """锚点：§5.1/§5.3 单页可见性（user 页/绑定书页；越界统一 NotFound）；读取不触碰 access_count。"""
    from bookfriend.novel_app.memory.repo import MemoryPageNotFoundError

    repo = _new_repo()
    ids = _insert_messages(repo, ["证据一"])
    user_page = _create_page(
        repo, title="跨书页", scope="user", book_id=None, evidence=(ids[0],), now_ms=1000
    )
    repo.touch_page_access(page_id=user_page.id, now_ms=1500)
    book_a = _create_page(repo, title="A书页", scope="book", book_id="book-A", now_ms=2000)
    book_b = _create_page(repo, title="B书页", scope="book", book_id="book-B", now_ms=3000)
    facade = _facade(repo, now_ms=9000)

    page, evidence, revisions = facade.admin_read_page(
        bound_book_id=None, page_id=user_page.id
    )
    assert page.id == user_page.id
    assert page.access_count == 1
    assert page.last_accessed_at_ms == 1500
    assert [(e.version, e.message_id, e.quote, e.created_at_ms) for e in evidence] == [
        (1, ids[0], "证据一", 1000)
    ]
    assert [(r.version, r.action, r.actor) for r in revisions] == [(1, "create", "b_auto")]

    again, _, _ = facade.admin_read_page(bound_book_id="book-A", page_id=user_page.id)
    assert again.access_count == 1 and again.last_accessed_at_ms == 1500
    assert repo.admin_get_page(page_id=user_page.id).access_count == 1

    page_a, evidence_a, revisions_a = facade.admin_read_page(
        bound_book_id="book-A", page_id=book_a.id
    )
    assert page_a.id == book_a.id
    assert page_a.access_count == 0 and page_a.last_accessed_at_ms is None
    assert evidence_a == []
    assert [(r.version, r.action, r.actor) for r in revisions_a] == [
        (1, "create", "b_auto")
    ]

    for bound, page_id in (
        (None, book_a.id),
        (None, book_b.id),
        ("book-A", book_b.id),
        ("book-A", "missing-page"),
        (None, "missing-page"),
    ):
        with pytest.raises(MemoryPageNotFoundError) as excinfo:
            facade.admin_read_page(bound_book_id=bound, page_id=page_id)
        assert excinfo.value.code == "MEMORY_PAGE_NOT_FOUND"


def test_facade_admin_list_pages_scope_semantics() -> None:
    """锚点：§5.1/§5.3 admin_list_pages scope context/user/book；无绑定书时 book 拒绝、context 等同 user。"""
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError

    repo = _new_repo()
    user_page = _create_page(repo, title="跨书页", scope="user", book_id=None, now_ms=1000)
    book_a = _create_page(repo, title="A书页", scope="book", book_id="book-A", now_ms=2000)
    book_b = _create_page(repo, title="B书页", scope="book", book_id="book-B", now_ms=3000)
    facade = _facade(repo, now_ms=9000)

    pages, total = facade.admin_list_pages(bound_book_id=None)
    assert total == 1 and [p.id for p in pages] == [user_page.id]

    pages_ctx, total_ctx = facade.admin_list_pages(bound_book_id="book-A", scope="context")
    assert total_ctx == 2
    assert [p.id for p in pages_ctx] == [book_a.id, user_page.id]
    assert all(p.id != book_b.id for p in pages_ctx)

    pages_user, total_user = facade.admin_list_pages(bound_book_id="book-A", scope="user")
    assert total_user == 1 and [p.id for p in pages_user] == [user_page.id]

    pages_book, total_book = facade.admin_list_pages(bound_book_id="book-A", scope="book")
    assert total_book == 1 and [p.id for p in pages_book] == [book_a.id]

    with pytest.raises(MemoryInvalidInputError):
        facade.admin_list_pages(bound_book_id=None, scope="book")
    for bad_scope in ("all", "", 5):
        with pytest.raises(MemoryInvalidInputError):
            facade.admin_list_pages(bound_book_id="book-A", scope=bad_scope)


def test_facade_admin_list_pages_status_query_and_validation() -> None:
    """锚点：§5.3 status 映射与 all、query/limit/offset 类型与边界校验、total 不受分页影响。"""
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError

    repo = _new_repo()
    active = _create_page(repo, title="活跃偏好", summary="喜欢武侠", scope="user", book_id=None, now_ms=1000)
    dormant = _dormant(
        repo,
        _create_page(repo, title="休眠偏好", summary="旧兴趣", scope="user", book_id=None, now_ms=1100),
        now_ms=1200,
    )
    retired = _retire_via_b(
        repo,
        _create_page(repo, title="已遗忘偏好", summary="已否定", scope="user", book_id=None, now_ms=1300),
        now_ms=1400,
    )
    extra = _create_page(repo, title="第二条活跃", summary="喜欢推理", scope="user", book_id=None, now_ms=1500)
    facade = _facade(repo, now_ms=9000)

    pages_all, total_all = facade.admin_list_pages(bound_book_id=None)
    assert total_all == 4
    assert {p.id for p in pages_all} == {active.id, dormant.id, retired.id, extra.id}

    pages_active, total_active = facade.admin_list_pages(bound_book_id=None, status="active")
    assert total_active == 2
    assert {p.id for p in pages_active} == {active.id, extra.id}

    pages_dormant, total_dormant = facade.admin_list_pages(bound_book_id=None, status="dormant")
    assert total_dormant == 1 and [p.id for p in pages_dormant] == [dormant.id]

    pages_retired, total_retired = facade.admin_list_pages(bound_book_id=None, status="retired")
    assert total_retired == 1 and [p.id for p in pages_retired] == [retired.id]

    page_one, total_one = facade.admin_list_pages(
        bound_book_id=None, status="active", limit=1, offset=1
    )
    assert total_one == 2 and len(page_one) == 1

    queried, query_total = facade.admin_list_pages(
        bound_book_id=None, status="active", query="推理"
    )
    assert query_total == 1 and [p.id for p in queried] == [extra.id]

    for kwargs in (
        dict(scope="bad"),
        dict(status="bad"),
        dict(query=""),
        dict(query="   "),
        dict(query=5),
        dict(query="字" * 101),
        dict(limit=0),
        dict(limit=51),
        dict(limit=True),
        dict(limit="20"),
        dict(offset=-1),
        dict(offset=True),
        dict(offset="0"),
    ):
        with pytest.raises(MemoryInvalidInputError):
            facade.admin_list_pages(bound_book_id=None, **kwargs)

    ok_query, _ = facade.admin_list_pages(bound_book_id=None, query="字" * 100)
    assert ok_query == []
    assert facade.admin_list_pages(bound_book_id=None, limit=1)[1] == 4
    assert facade.admin_list_pages(bound_book_id=None, limit=50)[1] == 4


def test_facade_admin_update_page_success_strips_fields_and_preserves_access() -> None:
    """锚点：§5.3 admin_update_page 成功：strip 字符串、保持未提供字段、version+1、修订、证据复制、不改 access。"""
    repo = _new_repo()
    ids = _insert_messages(repo, ["证据一"])
    page = _create_page(
        repo,
        title="原标题",
        summary="原摘要",
        body="原正文",
        scope="user",
        book_id=None,
        importance=2,
        evidence=(ids[0],),
        now_ms=1000,
    )
    repo.touch_page_access(page_id=page.id, now_ms=1500)
    facade = _facade(repo, now_ms=9000)

    updated = facade.admin_update_page(
        bound_book_id=None,
        page_id=page.id,
        base_version=1,
        title="  新标题  ",
        summary=" 新摘要 ",
        body_markdown=" 新正文 ",
        importance=5,
        reason="读者校正",
    )
    assert updated.id == page.id
    assert updated.title == "新标题"
    assert updated.summary == "新摘要"
    assert updated.body_markdown == "新正文"
    assert updated.importance == 5
    assert updated.scope == "user" and updated.book_id is None
    assert updated.origin == "auto" and updated.status == "active"
    assert updated.version == 2
    assert updated.updated_at_ms == 9000
    assert updated.created_at_ms == 1000
    assert updated.access_count == 1 and updated.last_accessed_at_ms == 1500
    revision = _revision(repo, page.id, 2)
    assert revision.action == "update" and revision.actor == "memory_admin"
    assert revision.reason == "读者校正"
    assert revision.snapshot_title == "新标题"
    assert revision.snapshot_summary == "新摘要"
    assert revision.snapshot_body == "新正文"
    assert _evidence_tuples(repo, page.id, 2) == [(2, ids[0], "证据一", 1000)]

    only_title = facade.admin_update_page(
        bound_book_id=None,
        page_id=page.id,
        base_version=2,
        title="只改标题",
        reason="只改标题",
    )
    assert only_title.title == "只改标题"
    assert only_title.summary == "新摘要"
    assert only_title.body_markdown == "新正文"
    assert only_title.importance == 5
    assert only_title.version == 3
    assert only_title.access_count == 1 and only_title.last_accessed_at_ms == 1500


def test_facade_admin_update_page_field_validation() -> None:
    """锚点：§5.3 至少一个字段、无实际变化拒绝、空串/超长(40/120/6000)、importance 类型与范围、reason/base_version 校验。"""
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError

    repo = _new_repo()
    page = _create_page(
        repo, title="原标题", summary="原摘要", body="原正文", importance=3, scope="user", book_id=None, now_ms=1000
    )
    facade = _facade(repo, now_ms=9000)

    with pytest.raises(MemoryInvalidInputError) as no_field:
        facade.admin_update_page(
            bound_book_id=None, page_id=page.id, base_version=1, reason="什么都没改"
        )
    assert "没有需要修改的内容" in str(no_field.value)

    invalid_overrides = [
        dict(title="原标题"),
        dict(summary="原摘要"),
        dict(body_markdown="原正文"),
        dict(title=""),
        dict(title="   "),
        dict(title="题" * 41),
        dict(summary=""),
        dict(summary="摘" * 121),
        dict(body_markdown=""),
        dict(body_markdown="文" * 6001),
        dict(title="新标题", importance=0),
        dict(title="新标题", importance=6),
        dict(title="新标题", importance=True),
        dict(title="新标题", importance="3"),
        dict(title="新标题", importance=2.5),
        dict(title="新标题", reason=""),
        dict(title="新标题", reason="   "),
        dict(title="新标题", reason="因" * 501),
        dict(title="新标题", reason=None),
        dict(title="新标题", reason=5),
        dict(title="新标题", base_version=0),
        dict(title="新标题", base_version=-1),
        dict(title="新标题", base_version=True),
        dict(title="新标题", base_version="1"),
        dict(title="新标题", base_version=None),
    ]
    for override in invalid_overrides:
        call_kwargs: dict[str, Any] = {
            "bound_book_id": None,
            "page_id": page.id,
            "base_version": 1,
            "reason": "合法原因",
        }
        call_kwargs.update(override)
        with pytest.raises(MemoryInvalidInputError):
            facade.admin_update_page(**call_kwargs)
    unchanged = repo.admin_get_page(page_id=page.id)
    assert (
        unchanged.version,
        unchanged.title,
        unchanged.summary,
        unchanged.body_markdown,
        unchanged.importance,
    ) == (1, "原标题", "原摘要", "原正文", 3)
    assert len(repo.list_recent_revisions(page_id=page.id, limit=20)) == 1

    accepted = facade.admin_update_page(
        bound_book_id=None,
        page_id=page.id,
        base_version=1,
        title="边界原因",
        reason="因" * 500,
    )
    assert accepted.version == 2 and accepted.title == "边界原因"
    accepted_bounds = facade.admin_update_page(
        bound_book_id=None,
        page_id=page.id,
        base_version=2,
        title="题" * 40,
        summary="摘" * 120,
        body_markdown="文" * 6000,
        importance=1,
        reason="边界长度",
    )
    assert accepted_bounds.version == 3
    assert accepted_bounds.importance == 1


def test_facade_admin_update_page_scope_rules() -> None:
    """锚点：§5.1/§5.3 作用域调整：只传 book_id 拒绝；user 会话不可改 book；book 会话仅本书；scope=user 必须无 book_id。"""
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError, MemoryPageNotFoundError

    repo = _new_repo()
    user_page = _create_page(repo, title="跨书页", scope="user", book_id=None, now_ms=1000)
    book_a = _create_page(repo, title="A书页", scope="book", book_id="book-A", now_ms=1100)
    book_a2 = _create_page(repo, title="A书页二", scope="book", book_id="book-A", now_ms=1200)
    book_b = _create_page(repo, title="B书页", scope="book", book_id="book-B", now_ms=1300)
    facade = _facade(repo, now_ms=9000)

    with pytest.raises(MemoryInvalidInputError):
        facade.admin_update_page(
            bound_book_id="book-A",
            page_id=book_a.id,
            base_version=1,
            title="改标题",
            book_id="book-A",
            reason="只传书",
        )
    with pytest.raises(MemoryInvalidInputError):
        facade.admin_update_page(
            bound_book_id=None,
            page_id=user_page.id,
            base_version=1,
            title="改标题",
            scope="book",
            book_id="book-A",
            reason="越权",
        )
    with pytest.raises(MemoryInvalidInputError):
        facade.admin_update_page(
            bound_book_id="book-A",
            page_id=book_a.id,
            base_version=1,
            title="改标题",
            scope="book",
            book_id="book-B",
            reason="跨书",
        )
    with pytest.raises(MemoryInvalidInputError):
        facade.admin_update_page(
            bound_book_id="book-A",
            page_id=book_a.id,
            base_version=1,
            title="改标题",
            scope="book",
            reason="缺书 id",
        )
    with pytest.raises(MemoryInvalidInputError):
        facade.admin_update_page(
            bound_book_id="book-A",
            page_id=book_a.id,
            base_version=1,
            title="改标题",
            scope="user",
            book_id="book-A",
            reason="user 带书",
        )
    with pytest.raises(MemoryPageNotFoundError):
        facade.admin_update_page(
            bound_book_id="book-A",
            page_id=book_b.id,
            base_version=1,
            title="改标题",
            reason="跨书页",
        )
    with pytest.raises(MemoryPageNotFoundError):
        facade.admin_update_page(
            bound_book_id=None,
            page_id=book_a.id,
            base_version=1,
            title="改标题",
            reason="无书会话",
        )
    for pid in (user_page.id, book_a.id, book_a2.id):
        assert repo.admin_get_page(page_id=pid).version == 1
        assert repo.admin_get_page(page_id=pid).status == "active"

    moved_to_user = facade.admin_update_page(
        bound_book_id="book-A",
        page_id=book_a.id,
        base_version=1,
        title="移到跨书",
        scope="user",
        reason="改为跨书通用",
    )
    assert moved_to_user.scope == "user" and moved_to_user.book_id is None
    assert moved_to_user.version == 2

    kept_book = facade.admin_update_page(
        bound_book_id="book-A",
        page_id=book_a2.id,
        base_version=1,
        title="保持本书",
        scope="book",
        book_id="book-A",
        reason="保持本书",
    )
    assert kept_book.scope == "book" and kept_book.book_id == "book-A"
    assert kept_book.version == 2

    user_only = facade.admin_update_page(
        bound_book_id=None,
        page_id=user_page.id,
        base_version=1,
        title="跨书改名",
        scope="user",
        reason="跨书修改",
    )
    assert user_only.scope == "user" and user_only.book_id is None
    assert user_only.version == 2


def test_facade_admin_update_page_status_version_and_access_errors() -> None:
    """锚点：§5.1/§5.3 update 仅 active 可改（dormant/retired→Conflict）；版本冲突→Conflict；越界/不存在→NotFound。"""
    from bookfriend.novel_app.memory.repo import (
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
    )

    repo = _new_repo()
    facade = _facade(repo, now_ms=9000)
    dormant_page = _dormant(repo, _create_page(repo, title="休眠页", now_ms=1000), now_ms=1100)
    with pytest.raises(MemoryRepoConflictError):
        facade.admin_update_page(
            bound_book_id="book-A",
            page_id=dormant_page.id,
            base_version=2,
            title="不应写入",
            reason="休眠",
        )
    assert repo.admin_get_page(page_id=dormant_page.id).status == "dormant"
    assert repo.admin_get_page(page_id=dormant_page.id).version == 2

    retired_source = _create_page(repo, title="将遗忘", now_ms=1200)
    retired_page = repo.admin_retire_page(
        page_id=retired_source.id, expected_version=1, reason="先遗忘", now_ms=2000
    )
    with pytest.raises(MemoryRepoConflictError):
        facade.admin_update_page(
            bound_book_id="book-A",
            page_id=retired_page.id,
            base_version=2,
            title="不应写入",
            reason="已遗忘",
        )
    assert repo.admin_get_page(page_id=retired_page.id).status == "retired"
    assert repo.admin_get_page(page_id=retired_page.id).version == 2

    active = _create_page(repo, title="活跃页", now_ms=1300)
    with pytest.raises(MemoryRepoConflictError):
        facade.admin_update_page(
            bound_book_id="book-A",
            page_id=active.id,
            base_version=99,
            title="不应写入",
            reason="版本冲突",
        )
    assert repo.admin_get_page(page_id=active.id).version == 1
    assert repo.admin_get_page(page_id=active.id).title == "活跃页"
    assert len(repo.list_recent_revisions(page_id=active.id, limit=20)) == 1

    other_book = _create_page(
        repo, title="B书页", scope="book", book_id="book-B", now_ms=1400
    )
    with pytest.raises(MemoryPageNotFoundError):
        facade.admin_update_page(
            bound_book_id="book-A",
            page_id=other_book.id,
            base_version=1,
            title="不应写入",
            reason="跨书",
        )
    with pytest.raises(MemoryPageNotFoundError):
        facade.admin_update_page(
            bound_book_id=None,
            page_id=other_book.id,
            base_version=1,
            title="不应写入",
            reason="无书会话",
        )
    with pytest.raises(MemoryPageNotFoundError):
        facade.admin_update_page(
            bound_book_id="book-A",
            page_id="missing-page",
            base_version=1,
            title="不应写入",
            reason="不存在",
        )
    assert repo.admin_get_page(page_id=other_book.id).version == 1


def test_facade_admin_merge_pages_success_default_importance_and_explicit_promotion() -> None:
    """锚点：§5.3 merge 成功：importance 缺省取 max、explicit 提升、源页按输入顺序 retire、证据并集、不改 access；显式 importance 覆盖与 auto 保持。"""
    repo = _new_repo()
    ids = _insert_messages(repo, ["证据一", "证据二"])
    target = _create_page(
        repo, title="目标页", summary="目标摘要", body="目标正文", importance=5, evidence=(ids[1],), now_ms=1500
    )
    source_one = _create_page(
        repo,
        title="源页一",
        summary="摘要一",
        body="正文一",
        importance=2,
        evidence=(ids[0], ids[1]),
        now_ms=1000,
    )
    source_two = _create_page(
        repo, title="源页二", summary="摘要二", body="正文二", origin="explicit", now_ms=1200
    )
    repo.touch_page_access(page_id=target.id, now_ms=1600)
    facade = _facade(repo, now_ms=9000)
    merged_target, retired_sources = facade.admin_merge_pages(
        bound_book_id="book-A",
        page_ids=[source_one.id, target.id, source_two.id],
        versions=[(source_one.id, 1), (target.id, 1), (source_two.id, 1)],
        target_page_id=target.id,
        title="合并后标题",
        summary="合并后摘要",
        body_markdown="合并后正文",
        importance=None,
        reason="合并重复页",
    )
    assert merged_target.id == target.id
    assert merged_target.title == "合并后标题"
    assert merged_target.importance == 5
    assert merged_target.origin == "explicit"
    assert merged_target.version == 2
    assert merged_target.status == "active"
    assert merged_target.updated_at_ms == 9000
    assert merged_target.access_count == 1 and merged_target.last_accessed_at_ms == 1600
    assert [p.id for p in retired_sources] == [source_one.id, source_two.id]
    assert all(p.status == "retired" and p.version == 2 for p in retired_sources)
    assert retired_sources[0].access_count == 0 and retired_sources[1].access_count == 0
    assert _evidence_tuples(repo, target.id, 2) == [
        (2, ids[0], "证据一", 1000),
        (2, ids[1], "证据二", 1000),
    ]

    repo2 = _new_repo()
    auto_target = _create_page(repo2, title="目标", importance=2, now_ms=1000)
    auto_source = _create_page(repo2, title="源", importance=5, now_ms=1100)
    facade2 = _facade(repo2, now_ms=9000)
    merged_auto, retired_auto = facade2.admin_merge_pages(
        bound_book_id="book-A",
        page_ids=[auto_target.id, auto_source.id],
        versions=[(auto_target.id, 1), (auto_source.id, 1)],
        target_page_id=auto_target.id,
        title="合并标题",
        summary="合并摘要",
        body_markdown="合并正文",
        importance=4,
        reason="合并",
    )
    assert merged_auto.importance == 4
    assert merged_auto.origin == "auto"
    assert [p.id for p in retired_auto] == [auto_source.id]


def test_facade_admin_merge_pages_validation_and_access_errors() -> None:
    """锚点：§5.3 merge 校验 2..8/无重复/target 在内/versions 完全匹配且正整数/字段与 reason；越界/不存在→NotFound；提前失败零副作用。"""
    from bookfriend.novel_app.memory.repo import (
        MemoryInvalidInputError,
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
    )

    repo = _new_repo()
    target = _create_page(repo, title="目标", now_ms=1000)
    source = _create_page(repo, title="源", now_ms=1100)
    other_book = _create_page(repo, title="B书页", scope="book", book_id="book-B", now_ms=1200)
    extra_pages = [
        _create_page(repo, title=f"附加{i}", now_ms=1300 + i) for i in range(7)
    ]
    facade = _facade(repo, now_ms=9000)

    base: dict[str, Any] = {
        "bound_book_id": "book-A",
        "page_ids": [target.id, source.id],
        "versions": [(target.id, 1), (source.id, 1)],
        "target_page_id": target.id,
        "title": "合并标题",
        "summary": "合并摘要",
        "body_markdown": "合并正文",
        "importance": 3,
        "reason": "合并",
    }
    invalid_overrides = [
        dict(page_ids=[target.id]),
        dict(page_ids=[target.id, source.id], versions=[(target.id, 1)]),
        dict(
            page_ids=[target.id, source.id],
            versions=[(target.id, 1), (source.id, 1), ("ghost", 1)],
        ),
        dict(page_ids=[target.id, source.id], versions=[(target.id, 1), (target.id, 1)]),
        dict(page_ids=[target.id, source.id], versions=[(target.id, 0), (source.id, 1)]),
        dict(page_ids=[target.id, source.id], versions=[(target.id, -1), (source.id, 1)]),
        dict(page_ids=[target.id, source.id], versions=[(target.id, True), (source.id, 1)]),
        dict(page_ids=[target.id, source.id], versions=[(target.id, "1"), (source.id, 1)]),
        dict(page_ids=[target.id, ""], versions=[(target.id, 1), ("", 1)]),
        dict(page_ids=[target.id, target.id]),
        dict(target_page_id="not-in-page-ids"),
        dict(title=""),
        dict(title="题" * 41),
        dict(summary=""),
        dict(summary="摘" * 121),
        dict(body_markdown=""),
        dict(body_markdown="文" * 6001),
        dict(importance=0),
        dict(importance=6),
        dict(importance=True),
        dict(importance="3"),
        dict(reason=""),
        dict(reason="   "),
        dict(reason="因" * 501),
    ]
    for override in invalid_overrides:
        call_kwargs = dict(base)
        call_kwargs.update(override)
        with pytest.raises(MemoryInvalidInputError):
            facade.admin_merge_pages(**call_kwargs)

    nine_pages = [target.id, source.id, *[page.id for page in extra_pages]]
    nine_versions = [(page_id, 1) for page_id in nine_pages]
    with pytest.raises(MemoryInvalidInputError):
        facade.admin_merge_pages(
            bound_book_id="book-A",
            page_ids=nine_pages,
            versions=nine_versions,
            target_page_id=target.id,
            title="合并标题",
            summary="合并摘要",
            body_markdown="合并正文",
            importance=3,
            reason="合并",
        )

    with pytest.raises(MemoryPageNotFoundError):
        facade.admin_merge_pages(
            bound_book_id="book-A",
            page_ids=[target.id, "ghost-page"],
            versions=[(target.id, 1), ("ghost-page", 1)],
            target_page_id=target.id,
            title="合并标题",
            summary="合并摘要",
            body_markdown="合并正文",
            importance=3,
            reason="合并",
        )
    with pytest.raises(MemoryPageNotFoundError):
        facade.admin_merge_pages(
            bound_book_id="book-A",
            page_ids=[target.id, other_book.id],
            versions=[(target.id, 1), (other_book.id, 1)],
            target_page_id=target.id,
            title="合并标题",
            summary="合并摘要",
            body_markdown="合并正文",
            importance=3,
            reason="合并",
        )
    with pytest.raises(MemoryPageNotFoundError):
        facade.admin_merge_pages(
            bound_book_id=None,
            page_ids=[target.id, source.id],
            versions=[(target.id, 1), (source.id, 1)],
            target_page_id=target.id,
            title="合并标题",
            summary="合并摘要",
            body_markdown="合并正文",
            importance=3,
            reason="合并",
        )
    with pytest.raises(MemoryRepoConflictError):
        facade.admin_merge_pages(
            bound_book_id="book-A",
            page_ids=[target.id, source.id],
            versions=[(target.id, 1), (source.id, 99)],
            target_page_id=target.id,
            title="合并标题",
            summary="合并摘要",
            body_markdown="合并正文",
            importance=3,
            reason="合并",
        )
    for page in (target, source, other_book):
        current = repo.admin_get_page(page_id=page.id)
        assert (current.version, current.status, current.title) == (1, "active", page.title)
        assert len(repo.list_recent_revisions(page_id=page.id, limit=20)) == 1


def test_facade_admin_merge_pages_mixed_scope_conflict_rolls_back() -> None:
    """锚点：§5.1/§5.2 混合 (scope, book_id) 合并→MemoryRepoConflictError 且全有或全无回滚。"""
    from bookfriend.novel_app.memory.repo import MemoryRepoConflictError

    repo = _new_repo()
    target = _create_page(repo, title="目标", now_ms=1000)
    source = _create_page(repo, title="源", now_ms=1100)
    user_page = _create_page(repo, title="跨书页", scope="user", book_id=None, now_ms=1200)
    facade = _facade(repo, now_ms=9000)
    with pytest.raises(MemoryRepoConflictError):
        facade.admin_merge_pages(
            bound_book_id="book-A",
            page_ids=[target.id, source.id, user_page.id],
            versions=[(target.id, 1), (source.id, 1), (user_page.id, 1)],
            target_page_id=target.id,
            title="混合合并",
            summary="摘要",
            body_markdown="正文",
            importance=3,
            reason="混合作用域",
        )
    for page in (target, source, user_page):
        current = repo.admin_get_page(page_id=page.id)
        assert current.version == 1 and current.status == "active"
        assert len(repo.list_recent_revisions(page_id=page.id, limit=20)) == 1


def test_facade_admin_retire_restore_revert_success_and_access_preserved() -> None:
    """锚点：§5.3 retire/restore/revert 委托成功、修订 actor=memory_admin、不改 access_count/last_accessed。"""
    repo = _new_repo()
    ids = _insert_messages(repo, ["证据一"])
    page = _create_page(
        repo,
        title="阅读偏好",
        summary="喜欢武侠",
        body="正文",
        scope="user",
        book_id=None,
        importance=4,
        evidence=(ids[0],),
        now_ms=1000,
    )
    repo.touch_page_access(page_id=page.id, now_ms=1500)
    facade = _facade(repo, now_ms=9000)

    retired = facade.admin_retire_page(
        bound_book_id=None, page_id=page.id, base_version=1, reason="读者想忘掉"
    )
    assert retired.status == "retired"
    assert retired.version == 2
    assert retired.updated_at_ms == 9000
    assert retired.access_count == 1 and retired.last_accessed_at_ms == 1500
    retire_rev = _revision(repo, page.id, 2)
    assert retire_rev.action == "retire" and retire_rev.actor == "memory_admin"
    assert retire_rev.reason == "读者想忘掉"
    assert _evidence_tuples(repo, page.id, 2) == [(2, ids[0], "证据一", 1000)]

    restored = facade.admin_restore_page(
        bound_book_id=None, page_id=page.id, base_version=2, reason="读者想恢复"
    )
    assert restored.status == "active"
    assert restored.version == 3
    assert restored.updated_at_ms == 9000
    assert restored.access_count == 1 and restored.last_accessed_at_ms == 1500
    revive = _revision(repo, page.id, 3)
    assert revive.action == "revive" and revive.actor == "memory_admin"
    assert revive.reason == "读者想恢复"

    revert_page = _create_page(
        repo, title="初版标题", summary="初版摘要", body="初版正文", scope="user", book_id=None, now_ms=1100
    )
    repo.touch_page_access(page_id=revert_page.id, now_ms=1500)
    facade.admin_update_page(
        bound_book_id=None,
        page_id=revert_page.id,
        base_version=1,
        title="第二版标题",
        summary="第二版摘要",
        body_markdown="第二版正文",
        reason="改版",
    )
    assert repo.admin_get_page(page_id=revert_page.id).access_count == 1
    reverted = facade.admin_revert_page(
        bound_book_id=None,
        page_id=revert_page.id,
        base_version=2,
        target_version=1,
        reason="回退旧内容",
    )
    assert reverted.title == "初版标题"
    assert reverted.summary == "初版摘要"
    assert reverted.body_markdown == "初版正文"
    assert reverted.version == 3
    assert reverted.access_count == 1 and reverted.last_accessed_at_ms == 1500
    revert_rev = _revision(repo, revert_page.id, 3)
    assert revert_rev.action == "update" and revert_rev.actor == "memory_admin"
    assert revert_rev.reason == "回退至 v1：回退旧内容"


def test_facade_admin_retire_restore_revert_validation_and_access_errors() -> None:
    """锚点：§5.3 retire/restore/revert 参数校验（InvalidInput）与访问/状态/版本错误（NotFound/Conflict），失败零副作用。"""
    from bookfriend.novel_app.memory.repo import (
        MemoryInvalidInputError,
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
    )

    repo = _new_repo()
    active = _create_page(repo, title="活跃页", now_ms=1000)
    other_book = _create_page(repo, title="B书页", scope="book", book_id="book-B", now_ms=1100)
    dormant_page = _dormant(repo, _create_page(repo, title="休眠页", now_ms=1200), now_ms=1300)
    facade = _facade(repo, now_ms=9000)

    for override in (
        dict(base_version=0),
        dict(base_version=-1),
        dict(base_version=True),
        dict(base_version="1"),
        dict(base_version=None),
        dict(reason=""),
        dict(reason="   "),
        dict(reason="因" * 501),
        dict(reason=None),
    ):
        call_kwargs: dict[str, Any] = {
            "bound_book_id": "book-A",
            "page_id": active.id,
            "base_version": 1,
            "reason": "合法原因",
        }
        call_kwargs.update(override)
        with pytest.raises(MemoryInvalidInputError):
            facade.admin_retire_page(**call_kwargs)
    with pytest.raises(MemoryPageNotFoundError):
        facade.admin_retire_page(
            bound_book_id="book-A", page_id=other_book.id, base_version=1, reason="跨书"
        )
    with pytest.raises(MemoryPageNotFoundError):
        facade.admin_retire_page(
            bound_book_id="book-A", page_id="missing-page", base_version=1, reason="不存在"
        )
    with pytest.raises(MemoryRepoConflictError):
        facade.admin_retire_page(
            bound_book_id="book-A", page_id=active.id, base_version=99, reason="版本过期"
        )
    assert repo.admin_get_page(page_id=active.id).status == "active"
    assert repo.admin_get_page(page_id=active.id).version == 1

    for override in (
        dict(base_version=0),
        dict(base_version=True),
        dict(base_version="1"),
        dict(reason=""),
        dict(reason="因" * 501),
    ):
        call_kwargs = {
            "bound_book_id": "book-A",
            "page_id": dormant_page.id,
            "base_version": 2,
            "reason": "合法原因",
        }
        call_kwargs.update(override)
        with pytest.raises(MemoryInvalidInputError):
            facade.admin_restore_page(**call_kwargs)
    with pytest.raises(MemoryRepoConflictError):
        facade.admin_restore_page(
            bound_book_id="book-A", page_id=active.id, base_version=1, reason="活跃不可恢复"
        )
    with pytest.raises(MemoryRepoConflictError):
        facade.admin_restore_page(
            bound_book_id="book-A", page_id=dormant_page.id, base_version=99, reason="版本过期"
        )
    with pytest.raises(MemoryPageNotFoundError):
        facade.admin_restore_page(
            bound_book_id="book-A", page_id=other_book.id, base_version=1, reason="跨书"
        )
    assert repo.admin_get_page(page_id=dormant_page.id).status == "dormant"
    assert repo.admin_get_page(page_id=dormant_page.id).version == 2

    for override in (
        dict(base_version=0),
        dict(base_version=True),
        dict(base_version="1"),
        dict(reason=""),
        dict(reason="因" * 501),
    ):
        call_kwargs = {
            "bound_book_id": "book-A",
            "page_id": active.id,
            "base_version": 2,
            "target_version": 1,
            "reason": "合法原因",
        }
        call_kwargs.update(override)
        with pytest.raises(MemoryInvalidInputError):
            facade.admin_revert_page(**call_kwargs)
    with pytest.raises(MemoryPageNotFoundError):
        facade.admin_revert_page(
            bound_book_id="book-A",
            page_id=other_book.id,
            base_version=2,
            target_version=1,
            reason="跨书",
        )
    with pytest.raises(MemoryRepoConflictError):
        facade.admin_revert_page(
            bound_book_id="book-A",
            page_id=active.id,
            base_version=99,
            target_version=1,
            reason="版本过期",
        )
    assert repo.admin_get_page(page_id=active.id).version == 1
    assert repo.admin_get_page(page_id=active.id).status == "active"


# ---------------------------------------------------------------------------
# G. 管理员工具（§5.4）
# ---------------------------------------------------------------------------


def test_memory_admin_package_exports_and_tools_order() -> None:
    """锚点：§2.3/§4/§5.4 包导出 build_memory_admin_tools/prompt_context/domain；7 工具固定顺序且不设 guidance。"""
    from bookfriend.harness.tools import ToolDefinition
    import bookfriend.novel_app.memory_admin as admin_package

    assert callable(getattr(admin_package, "build_memory_admin_tools", None))
    assert callable(getattr(admin_package, "build_memory_admin_prompt_context", None))
    assert callable(getattr(admin_package, "build_memory_admin_domain", None))
    box = _box(_FakeAdminService(), enabled=True)
    tools = _build_admin_tools(box)
    assert isinstance(tools, tuple)
    assert len(tools) == 13
    assert tuple(tool.name for tool in tools) == _ADMIN_ONLY_TOOL_NAMES
    assert all(isinstance(tool, ToolDefinition) for tool in tools)
    assert all(callable(tool.execute) and callable(tool.output.render) for tool in tools)
    assert all(tool.guidance is None for tool in tools)


def test_admin_tool_flags_timeouts_and_present_call() -> None:
    """锚点：§5.4 read/list 只读幂等；5 写工具非只读非幂等；仅 merge/retire destructive；timeout=30；标题/kind。"""
    box = _box(_FakeAdminService(), enabled=True)
    tools = _build_admin_tools_map(box)
    read_only_names = (
        "list_memory_pages",
        "list_memory_points",
        "read_memory_page",
        "read_memory_point",
    )
    destructive_names = (
        "merge_memory_pages",
        "retire_memory_page",
        "retire_memory_point",
    )
    for name in _ADMIN_ONLY_TOOL_NAMES:
        tool = tools[name]
        assert tool.timeout_s == 30.0
        assert tool.guidance is None
        assert callable(tool.concurrency_safe)
        assert tool.concurrency_safe({}) is True
        if name in read_only_names:
            assert tool.read_only is True
            assert tool.idempotent is True
            assert tool.destructive is False
        else:
            assert tool.read_only is False
            assert tool.idempotent is False
            assert tool.destructive is (name in destructive_names)

    expected_present = {
        "list_memory_pages": ("查看记忆列表", "read"),
        "read_memory_page": ("读取记忆页", "read"),
        "update_memory_page": ("修改记忆页", "edit"),
        "merge_memory_pages": ("合并记忆页", "edit"),
        "retire_memory_page": ("遗忘记忆页", "edit"),
        "restore_memory_page": ("恢复记忆页", "edit"),
        "revert_memory_page": ("回退记忆页", "edit"),
        "list_memory_points": ("查看记忆点列表", "read"),
        "read_memory_point": ("读取记忆点", "read"),
        "update_memory_point": ("修改记忆点", "edit"),
        "retire_memory_point": ("遗忘记忆点", "edit"),
        "restore_memory_point": ("恢复记忆点", "edit"),
        "revert_memory_point": ("回退记忆点", "edit"),
    }
    for name, (title, kind) in expected_present.items():
        view = tools[name].present_call({"x": 1})
        assert view is not None
        assert view.title == title
        assert view.kind == kind
        assert dict(view.raw_input) == {"x": 1}


def test_admin_tool_parameter_and_output_schemas_contract() -> None:
    """锚点：§5.4 参数/输出 schema 精确键集、required、additionalProperties=false、nullable 用 oneOf。"""
    tools = _build_admin_tools_map(_box(_FakeAdminService(), enabled=True))
    expected_props = {
        "list_memory_pages": {"scope", "status", "query", "limit", "offset"},
        "read_memory_page": {"page_id"},
        "update_memory_page": {
            "page_id",
            "base_version",
            "title",
            "summary",
            "body_markdown",
            "importance",
            "scope",
            "book_id",
            "reason",
        },
        "merge_memory_pages": {
            "target_page_id",
            "page_ids",
            "versions",
            "title",
            "summary",
            "body_markdown",
            "importance",
            "reason",
        },
        "retire_memory_page": {"page_id", "base_version", "reason"},
        "restore_memory_page": {"page_id", "base_version", "reason"},
        "revert_memory_page": {"page_id", "base_version", "target_version", "reason"},
        "list_memory_points": {"scope", "status", "limit", "offset"},
        "read_memory_point": {"point_id"},
        "update_memory_point": {"point_id", "base_version", "content", "importance", "reason"},
        "retire_memory_point": {"point_id", "base_version", "reason"},
        "restore_memory_point": {"point_id", "base_version", "reason"},
        "revert_memory_point": {"point_id", "base_version", "target_version", "reason"},
    }
    expected_required = {
        "list_memory_pages": set(),
        "read_memory_page": {"page_id"},
        "update_memory_page": {"page_id", "base_version", "reason"},
        "merge_memory_pages": {
            "target_page_id",
            "page_ids",
            "versions",
            "title",
            "summary",
            "body_markdown",
            "reason",
        },
        "retire_memory_page": {"page_id", "base_version", "reason"},
        "restore_memory_page": {"page_id", "base_version", "reason"},
        "revert_memory_page": {"page_id", "base_version", "target_version", "reason"},
        "list_memory_points": set(),
        "read_memory_point": {"point_id"},
        "update_memory_point": {"point_id", "base_version", "reason"},
        "retire_memory_point": {"point_id", "base_version", "reason"},
        "restore_memory_point": {"point_id", "base_version", "reason"},
        "revert_memory_point": {"point_id", "base_version", "target_version", "reason"},
    }
    for name in _ADMIN_ONLY_TOOL_NAMES:
        params = tools[name].parameters
        assert params["type"] == "object"
        assert params["additionalProperties"] is False
        assert set(params["properties"]) == expected_props[name]
        assert set(params.get("required", ())) == expected_required[name]
        for path, node in _iter_subschemas(params, f"{name}.parameters"):
            assert not isinstance(node.get("type"), (list, tuple)), path
            if "oneOf" in node:
                assert "type" not in node, path
                branches = node["oneOf"]
                assert len(branches) == 2, path
                assert {branch["type"] for branch in branches} == {"string", "null"}, path
            if node.get("type") == "object":
                assert node.get("additionalProperties") is False, path

    list_params = tools["list_memory_pages"].parameters["properties"]
    assert set(list_params["scope"]["enum"]) == {"context", "user", "book"}
    assert set(list_params["status"]["enum"]) == {"all", "active", "dormant", "retired"}
    assert list_params["query"]["type"] == "string"
    assert list_params["limit"]["type"] == "integer"
    assert list_params["offset"]["type"] == "integer"

    update_params = tools["update_memory_page"].parameters["properties"]
    assert update_params["base_version"]["type"] == "integer"
    assert update_params["importance"]["type"] == "integer"
    assert set(update_params["scope"]["enum"]) == {"user", "book"}
    book_id_node = update_params["book_id"]
    assert "type" not in book_id_node
    assert {branch["type"] for branch in book_id_node["oneOf"]} == {"string", "null"}
    for key in ("page_id", "title", "summary", "body_markdown", "reason"):
        assert update_params[key]["type"] == "string"

    merge_params = tools["merge_memory_pages"].parameters["properties"]
    assert merge_params["page_ids"]["type"] == "array"
    assert merge_params["page_ids"]["items"] == {"type": "string"}
    versions_schema = merge_params["versions"]
    assert versions_schema["type"] == "array"
    item_schema = versions_schema["items"]
    assert item_schema["type"] == "object"
    assert item_schema["additionalProperties"] is False
    assert set(item_schema["properties"]) == {"pageId", "version"}
    assert set(item_schema["required"]) == {"pageId", "version"}
    assert item_schema["properties"]["pageId"]["type"] == "string"
    assert item_schema["properties"]["version"]["type"] == "integer"

    revert_params = tools["revert_memory_page"].parameters["properties"]
    assert revert_params["base_version"]["type"] == "integer"
    assert revert_params["target_version"]["type"] == "integer"

    page_summary_keys = {
        "id",
        "scope",
        "bookId",
        "title",
        "summary",
        "origin",
        "status",
        "version",
        "importance",
        "accessCount",
        "lastAccessedAtMs",
        "createdAtMs",
        "updatedAtMs",
        "strength",
    }
    expected_output_keys = {
        "list_memory_pages": {
            "scope",
            "bookId",
            "status",
            "query",
            "total",
            "limit",
            "offset",
            "pages",
        },
        "read_memory_page": page_summary_keys | {"bodyMarkdown", "evidence", "revisions"},
        "update_memory_page": {
            "pageId",
            "title",
            "summary",
            "scope",
            "bookId",
            "origin",
            "status",
            "importance",
            "version",
            "previousVersion",
        },
        "merge_memory_pages": {
            "targetPageId",
            "targetVersion",
            "previousVersion",
            "retiredPageIds",
            "title",
            "scope",
            "bookId",
            "origin",
            "importance",
        },
        "retire_memory_page": {"pageId", "title", "status", "version", "previousVersion"},
        "restore_memory_page": {"pageId", "title", "status", "version", "previousVersion"},
        "revert_memory_page": {
            "pageId",
            "title",
            "version",
            "previousVersion",
            "restoredFromVersion",
        },
        "list_memory_points": {
            "scope",
            "bookId",
            "status",
            "total",
            "limit",
            "offset",
            "points",
        },
        "read_memory_point": {
            "pointId",
            "scope",
            "bookId",
            "content",
            "importance",
            "status",
            "version",
            "updatedAtMs",
            "evidence",
            "revisions",
        },
        "update_memory_point": {
            "pointId",
            "content",
            "importance",
            "status",
            "version",
            "previousVersion",
        },
        "retire_memory_point": {
            "pointId",
            "content",
            "importance",
            "status",
            "version",
            "previousVersion",
        },
        "restore_memory_point": {
            "pointId",
            "content",
            "importance",
            "status",
            "version",
            "previousVersion",
        },
        "revert_memory_point": {
            "pointId",
            "content",
            "importance",
            "status",
            "version",
            "previousVersion",
            "restoredFromVersion",
        },
    }
    for name in _ADMIN_ONLY_TOOL_NAMES:
        out = tools[name].output.schema
        assert out["type"] == "object"
        assert out["additionalProperties"] is False
        assert set(out["properties"]) == expected_output_keys[name], name
        assert set(out["required"]) == expected_output_keys[name], name
        for path, node in _iter_subschemas(out, f"{name}.output.schema"):
            assert not isinstance(node.get("type"), (list, tuple)), path
            if "oneOf" in node:
                assert "type" not in node, path
                branches = node["oneOf"]
                assert len(branches) == 2, path
                assert {branch["type"] for branch in branches} in (
                    {"string", "null"},
                    {"integer", "null"},
                    {"number", "null"},
                ), path
            if node.get("type") == "object":
                assert node.get("additionalProperties") is False, path
                properties = node.get("properties")
                required = node.get("required")
                assert isinstance(properties, dict), path
                assert set(required) == set(properties), path

    list_pages_schema = tools["list_memory_pages"].output.schema["properties"]["pages"]["items"]
    assert set(list_pages_schema["properties"]) == page_summary_keys
    assert set(list_pages_schema["required"]) == page_summary_keys
    assert list_pages_schema["properties"]["version"]["type"] == "integer"
    assert list_pages_schema["properties"]["importance"]["type"] == "integer"
    assert list_pages_schema["properties"]["strength"]["type"] == "number"

    read_out = tools["read_memory_page"].output.schema["properties"]
    assert set(read_out["evidence"]["items"]["properties"]) == {
        "version",
        "messageId",
        "quote",
        "createdAtMs",
    }
    assert set(read_out["revisions"]["items"]["properties"]) == {
        "version",
        "action",
        "actor",
        "reason",
        "createdAtMs",
        "snapshotTitle",
        "snapshotSummary",
        "snapshotBody",
    }
    merge_out = tools["merge_memory_pages"].output.schema["properties"]
    assert merge_out["retiredPageIds"]["type"] == "array"
    assert merge_out["retiredPageIds"]["items"] == {"type": "string"}
    revert_out = tools["revert_memory_page"].output.schema["properties"]
    assert revert_out["restoredFromVersion"]["type"] == "integer"


def test_admin_tools_guard_rejects_non_admin_and_subagent() -> None:
    """锚点：§5.4 所有工具先校验会话 agentKind=memory_admin 且非子代理，否则 INVALID_ARGS 且不调用服务。"""
    from bookfriend.harness.tools import ToolRuntimeError

    service = _FakeAdminService()
    box = _box(service, enabled=True)
    tools = _build_admin_tools_map(box)
    non_admin = _admin_tool_context(book_id="book-A", include_agent_kind=False)
    invalid_kind = _admin_tool_context(book_id="book-A", agent_kind="friend")
    subagent = _admin_tool_context(book_id="book-A", origin="subagent")
    for name in _ADMIN_ONLY_TOOL_NAMES:
        args = _VALID_ADMIN_TOOL_ARGS[name]
        for context in (non_admin, invalid_kind, subagent):
            with pytest.raises(ToolRuntimeError) as excinfo:
                tools[name].execute(dict(args), context)
            assert excinfo.value.code == "INVALID_ARGS"
            assert str(excinfo.value).strip() != ""
    assert service.calls == []


def test_admin_tools_unavailable_when_disabled_or_service_missing() -> None:
    """锚点：§5.4 enabled=false→MEMORY_UNAVAILABLE+未启用；service None→MEMORY_UNAVAILABLE+尚未就绪；不伪装空成功。"""
    from bookfriend.harness.tools import ToolRuntimeError

    service = _FakeAdminService()
    context = _admin_tool_context(book_id="book-A")
    disabled_tools = _build_admin_tools_map(_box(service, enabled=False))
    for name in _ADMIN_ONLY_TOOL_NAMES:
        with pytest.raises(ToolRuntimeError) as excinfo:
            disabled_tools[name].execute(dict(_VALID_ADMIN_TOOL_ARGS[name]), context)
        assert excinfo.value.code == "MEMORY_UNAVAILABLE"
        assert "未启用" in str(excinfo.value)
    assert service.calls == []

    missing_tools = _build_admin_tools_map(_box(None, enabled=True))
    for name in _ADMIN_ONLY_TOOL_NAMES:
        with pytest.raises(ToolRuntimeError) as excinfo:
            missing_tools[name].execute(dict(_VALID_ADMIN_TOOL_ARGS[name]), context)
        assert excinfo.value.code == "MEMORY_UNAVAILABLE"
        assert "未就绪" in str(excinfo.value)


def test_admin_list_memory_pages_success_defaults_output_and_render() -> None:
    """锚点：§5.4 list_memory_pages 默认参数、PAGE_SUMMARY 输出与 strength 舍入、中文 render 与空集文案。"""
    from bookfriend.harness.tools import validate_schema_value

    service = _FakeAdminService()
    explicit_page = _make_page()
    auto_page = _make_page(
        id="mem_auto",
        scope="book",
        book_id="book-A",
        title="周伯通态度",
        summary="读者不喜欢周伯通",
        origin="auto",
        status="active",
        version=1,
        importance=5,
        access_count=1,
        last_accessed_at_ms=None,
        created_at_ms=1_700_000_000_000,
        updated_at_ms=_FUTURE_MS,
    )
    service.list_result = ([explicit_page, auto_page], 2)
    tool = _build_admin_tools_map(_box(service, enabled=True))["list_memory_pages"]
    context = _admin_tool_context(book_id="book-A")

    result = tool.execute({}, context)
    assert service.calls == [
        (
            "admin_list_pages",
            {
                "bound_book_id": "book-A",
                "scope": "context",
                "status": "all",
                "query": None,
                "limit": 20,
                "offset": 0,
            },
        )
    ]
    expected_summary_explicit = {
        "id": "mem_page_001",
        "scope": "user",
        "bookId": None,
        "title": "阅读偏好",
        "summary": "喜欢武侠",
        "origin": "explicit",
        "status": "active",
        "version": 3,
        "importance": 4,
        "accessCount": 2,
        "lastAccessedAtMs": 1_700_000_001_000,
        "createdAtMs": 1_700_000_000_000,
        "updatedAtMs": 1_700_000_005_000,
        "strength": 1.0,
    }
    expected_summary_auto = {
        "id": "mem_auto",
        "scope": "book",
        "bookId": "book-A",
        "title": "周伯通态度",
        "summary": "读者不喜欢周伯通",
        "origin": "auto",
        "status": "active",
        "version": 1,
        "importance": 5,
        "accessCount": 1,
        "lastAccessedAtMs": None,
        "createdAtMs": 1_700_000_000_000,
        "updatedAtMs": _FUTURE_MS,
        "strength": 2.0833,
    }
    assert result == {
        "scope": "context",
        "bookId": "book-A",
        "status": "all",
        "query": None,
        "total": 2,
        "limit": 20,
        "offset": 0,
        "pages": [expected_summary_explicit, expected_summary_auto],
    }
    assert validate_schema_value(tool.output.schema, result) == ()
    rendered = _render_text(tool, {}, result)
    first_line = rendered.splitlines()[0]
    assert "当前书及跨书通用" in first_line
    assert "共 2 页" in first_line
    assert "- [mem_page_001] 《阅读偏好》" in rendered
    assert "重要度 4" in rendered
    assert "v3" in rendered
    assert "喜欢武侠" in rendered
    assert "- [mem_auto] 《周伯通态度》" in rendered
    assert "重要度 5" in rendered
    assert "v1" in rendered

    service.list_result = ([], 0)
    result_empty = tool.execute(
        {"scope": "user", "status": "active", "query": "  周伯通  ", "limit": 5, "offset": 1},
        context,
    )
    assert service.calls[-1] == (
        "admin_list_pages",
        {
            "bound_book_id": "book-A",
            "scope": "user",
            "status": "active",
            "query": "周伯通",
            "limit": 5,
            "offset": 1,
        },
    )
    assert result_empty == {
        "scope": "user",
        "bookId": "book-A",
        "status": "active",
        "query": "周伯通",
        "total": 0,
        "limit": 5,
        "offset": 1,
        "pages": [],
    }
    assert validate_schema_value(tool.output.schema, result_empty) == ()
    rendered_empty = _render_text(tool, {"scope": "user"}, result_empty)
    assert "跨书通用" in rendered_empty
    assert "共 0 页" in rendered_empty
    assert "没有符合条件的记忆页。" in rendered_empty


def test_admin_read_memory_page_success_output_and_render() -> None:
    """锚点：§5.4 read_memory_page 输出 PAGE_SUMMARY+正文+证据+修订；render 逐条证据/修订与暂无证据文案。"""
    from bookfriend.harness.tools import validate_schema_value
    from bookfriend.novel_app.memory.repo import MemoryEvidence, WikiRevision

    service = _FakeAdminService()
    page = _make_page()
    evidence = [
        MemoryEvidence(
            page_id="mem_page_001",
            version=3,
            message_id=7,
            quote="我读武侠最看重动机自洽",
            created_at_ms=1_700_000_002_000,
        ),
        MemoryEvidence(
            page_id="mem_page_001",
            version=2,
            message_id=5,
            quote="旧版原话",
            created_at_ms=1_700_000_001_000,
        ),
    ]
    revisions = [
        WikiRevision(
            page_id="mem_page_001",
            version=3,
            action="update",
            actor="memory_admin",
            snapshot_title="阅读偏好",
            snapshot_summary="喜欢武侠",
            snapshot_body="正文原样",
            reason="读者要求修订",
            created_at_ms=1_700_000_005_000,
        )
    ]
    service.read_result = (page, evidence, revisions)
    tool = _build_admin_tools_map(_box(service, enabled=True))["read_memory_page"]
    context = _admin_tool_context(book_id="book-A")
    result = tool.execute({"page_id": "mem_page_001"}, context)
    assert service.calls == [
        ("admin_read_page", {"bound_book_id": "book-A", "page_id": "mem_page_001"})
    ]
    expected = {
        "id": "mem_page_001",
        "scope": "user",
        "bookId": None,
        "title": "阅读偏好",
        "summary": "喜欢武侠",
        "origin": "explicit",
        "status": "active",
        "version": 3,
        "importance": 4,
        "accessCount": 2,
        "lastAccessedAtMs": 1_700_000_001_000,
        "createdAtMs": 1_700_000_000_000,
        "updatedAtMs": 1_700_000_005_000,
        "strength": 1.0,
        "bodyMarkdown": "正文原样",
        "evidence": [
            {
                "version": 3,
                "messageId": 7,
                "quote": "我读武侠最看重动机自洽",
                "createdAtMs": 1_700_000_002_000,
            },
            {
                "version": 2,
                "messageId": 5,
                "quote": "旧版原话",
                "createdAtMs": 1_700_000_001_000,
            },
        ],
        "revisions": [
            {
                "version": 3,
                "action": "update",
                "actor": "memory_admin",
                "reason": "读者要求修订",
                "createdAtMs": 1_700_000_005_000,
                "snapshotTitle": "阅读偏好",
                "snapshotSummary": "喜欢武侠",
                "snapshotBody": "正文原样",
            }
        ],
    }
    assert result == expected
    assert validate_schema_value(tool.output.schema, result) == ()
    rendered = _render_text(tool, {"page_id": "mem_page_001"}, result)
    assert "阅读偏好" in rendered
    assert "正文原样" in rendered
    assert "- v3 [msg 7] 我读武侠最看重动机自洽" in rendered
    assert "- v2 [msg 5] 旧版原话" in rendered
    assert "- v3 update（memory_admin）：读者要求修订" in rendered

    service.read_result = (page, [], [])
    empty_result = tool.execute({"page_id": "mem_page_001"}, context)
    assert empty_result["evidence"] == []
    assert empty_result["revisions"] == []
    empty_rendered = _render_text(tool, {"page_id": "mem_page_001"}, empty_result)
    assert "（暂无原话证据）" in empty_rendered


def test_admin_update_memory_page_success_output_and_render() -> None:
    """锚点：§5.4 update_memory_page 输出 10 键、previousVersion=base_version、中文 render。"""
    from bookfriend.harness.tools import validate_schema_value

    service = _FakeAdminService()
    service.update_result = _make_page(
        id="mem_page_001",
        scope="user",
        book_id=None,
        title="新标题",
        summary="新摘要",
        body_markdown="新正文",
        origin="auto",
        status="active",
        version=2,
        importance=4,
        access_count=0,
        last_accessed_at_ms=None,
    )
    tool = _build_admin_tools_map(_box(service, enabled=True))["update_memory_page"]
    context = _admin_tool_context(book_id=None)
    args = {
        "page_id": "mem_page_001",
        "base_version": 1,
        "title": "新标题",
        "summary": "新摘要",
        "importance": 4,
        "reason": "读者要求修改",
    }
    result = tool.execute(args, context)
    assert result == {
        "pageId": "mem_page_001",
        "title": "新标题",
        "summary": "新摘要",
        "scope": "user",
        "bookId": None,
        "origin": "auto",
        "status": "active",
        "importance": 4,
        "version": 2,
        "previousVersion": 1,
    }
    assert validate_schema_value(tool.output.schema, result) == ()
    calls = [call for call in service.calls if call[0] == "admin_update_page"]
    assert len(calls) == 1
    recorded = calls[0][1]
    assert recorded["bound_book_id"] is None
    assert recorded["page_id"] == "mem_page_001"
    assert recorded["base_version"] == 1
    assert recorded["title"] == "新标题"
    assert recorded["summary"] == "新摘要"
    assert recorded["importance"] == 4
    assert recorded["reason"] == "读者要求修改"
    rendered = _render_text(tool, args, result)
    assert "已更新记忆页《新标题》" in rendered
    assert "跨书通用" in rendered
    assert "v1→v2" in rendered


def test_admin_merge_memory_pages_success_output_and_render() -> None:
    """锚点：§5.4 merge_memory_pages 输出 9 键、retiredPageIds 按输入顺序、render 文案与可恢复语义。"""
    from bookfriend.harness.tools import validate_schema_value

    service = _FakeAdminService()
    target_page = _make_page(
        id="mem_t",
        scope="book",
        book_id="book-A",
        title="合并后标题",
        summary="合并后摘要",
        body_markdown="合并后正文",
        origin="explicit",
        status="active",
        version=3,
        importance=5,
    )
    source_retired = [
        _make_page(id="mem_s1", scope="book", book_id="book-A", status="retired", version=2),
        _make_page(id="mem_s2", scope="book", book_id="book-A", status="retired", version=2),
    ]
    service.merge_result = (target_page, source_retired)
    tool = _build_admin_tools_map(_box(service, enabled=True))["merge_memory_pages"]
    context = _admin_tool_context(book_id="book-A")
    args = {
        "target_page_id": "mem_t",
        "page_ids": ["mem_s1", "mem_t", "mem_s2"],
        "versions": [
            {"pageId": "mem_s1", "version": 1},
            {"pageId": "mem_t", "version": 2},
            {"pageId": "mem_s2", "version": 1},
        ],
        "title": "合并后标题",
        "summary": "合并后摘要",
        "body_markdown": "合并后正文",
        "reason": "合并整理",
    }
    result = tool.execute(args, context)
    assert result == {
        "targetPageId": "mem_t",
        "targetVersion": 3,
        "previousVersion": 2,
        "retiredPageIds": ["mem_s1", "mem_s2"],
        "title": "合并后标题",
        "scope": "book",
        "bookId": "book-A",
        "origin": "explicit",
        "importance": 5,
    }
    assert validate_schema_value(tool.output.schema, result) == ()
    calls = [call for call in service.calls if call[0] == "admin_merge_pages"]
    assert len(calls) == 1
    recorded = calls[0][1]
    assert recorded["bound_book_id"] == "book-A"
    assert recorded["target_page_id"] == "mem_t"
    assert list(recorded["page_ids"]) == ["mem_s1", "mem_t", "mem_s2"]
    assert [(item[0], item[1]) for item in recorded["versions"]] == [
        ("mem_s1", 1),
        ("mem_t", 2),
        ("mem_s2", 1),
    ]
    assert recorded["title"] == "合并后标题"
    assert recorded["summary"] == "合并后摘要"
    assert recorded["body_markdown"] == "合并后正文"
    assert recorded["reason"] == "合并整理"
    rendered = _render_text(tool, args, result)
    assert re.search(r"已合并 \d+ 页到《合并后标题》", rendered), rendered
    assert "v2→v3" in rendered
    assert "可恢复" in rendered
    assert "遗忘" in rendered
    assert rendered.find("mem_s1") < rendered.find("mem_s2")


def test_admin_retire_restore_revert_success_outputs_and_renders() -> None:
    """锚点：§5.4 retire/restore/revert 输出键集与精确中文 render 文案。"""
    from bookfriend.harness.tools import validate_schema_value

    service = _FakeAdminService()
    context = _admin_tool_context(book_id=None)
    tool_map = _build_admin_tools_map(_box(service, enabled=True))

    service.retire_result = _make_page(
        id="mem_page_001", scope="user", book_id=None, title="阅读偏好", status="retired", version=4
    )
    retire_args = {"page_id": "mem_page_001", "base_version": 3, "reason": "读者想忘掉"}
    retire_result = tool_map["retire_memory_page"].execute(retire_args, context)
    assert retire_result == {
        "pageId": "mem_page_001",
        "title": "阅读偏好",
        "status": "retired",
        "version": 4,
        "previousVersion": 3,
    }
    assert validate_schema_value(tool_map["retire_memory_page"].output.schema, retire_result) == ()
    assert _render_text(tool_map["retire_memory_page"], retire_args, retire_result) == (
        "已遗忘记忆页《阅读偏好》（v3→v4）。之后书友不会再检索到它；需要时可以恢复。"
    )

    service.restore_result = _make_page(
        id="mem_page_001", scope="user", book_id=None, title="阅读偏好", status="active", version=5
    )
    restore_args = {"page_id": "mem_page_001", "base_version": 4, "reason": "读者想恢复"}
    restore_result = tool_map["restore_memory_page"].execute(restore_args, context)
    assert restore_result == {
        "pageId": "mem_page_001",
        "title": "阅读偏好",
        "status": "active",
        "version": 5,
        "previousVersion": 4,
    }
    assert validate_schema_value(tool_map["restore_memory_page"].output.schema, restore_result) == ()
    assert _render_text(tool_map["restore_memory_page"], restore_args, restore_result) == (
        "已恢复记忆页《阅读偏好》（v4→v5）。"
    )

    service.revert_result = _make_page(
        id="mem_page_001", scope="user", book_id=None, title="旧标题", status="active", version=6
    )
    revert_args = {
        "page_id": "mem_page_001",
        "base_version": 5,
        "target_version": 2,
        "reason": "回退旧内容",
    }
    revert_result = tool_map["revert_memory_page"].execute(revert_args, context)
    assert revert_result == {
        "pageId": "mem_page_001",
        "title": "旧标题",
        "version": 6,
        "previousVersion": 5,
        "restoredFromVersion": 2,
    }
    assert validate_schema_value(tool_map["revert_memory_page"].output.schema, revert_result) == ()
    assert _render_text(tool_map["revert_memory_page"], revert_args, revert_result) == (
        "已将记忆页《旧标题》的标题/摘要/正文改回 v2（当前 v6）；作用域与重要度保持不变。"
    )

    recorded = {name: payload for name, payload in service.calls}
    assert recorded["admin_retire_page"]["page_id"] == "mem_page_001"
    assert recorded["admin_retire_page"]["base_version"] == 3
    assert recorded["admin_retire_page"]["reason"] == "读者想忘掉"
    assert recorded["admin_restore_page"]["base_version"] == 4
    assert recorded["admin_revert_page"]["base_version"] == 5
    assert recorded["admin_revert_page"]["target_version"] == 2


@pytest.mark.parametrize(
    ("tool_name", "args"),
    [
        ("list_memory_pages", {"scope": "bad"}),
        ("list_memory_pages", {"status": "enabled"}),
        ("list_memory_pages", {"query": ""}),
        ("list_memory_pages", {"query": "   "}),
        ("list_memory_pages", {"query": 5}),
        ("list_memory_pages", {"query": "字" * 101}),
        ("list_memory_pages", {"limit": 0}),
        ("list_memory_pages", {"limit": 51}),
        ("list_memory_pages", {"limit": True}),
        ("list_memory_pages", {"limit": "10"}),
        ("list_memory_pages", {"offset": -1}),
        ("list_memory_pages", {"offset": True}),
        ("list_memory_pages", {"offset": "0"}),
        ("read_memory_page", {}),
        ("read_memory_page", {"page_id": ""}),
        ("read_memory_page", {"page_id": "   "}),
        ("read_memory_page", {"page_id": 123}),
        ("read_memory_page", {"page_id": None}),
    ],
)
def test_admin_list_and_read_invalid_arguments_rejected(
    tool_name: str, args: dict[str, Any]
) -> None:
    """锚点：§5.4 list/read 参数错误/缺失/类型不符/越界→INVALID_ARGS，且不调用服务。"""
    from bookfriend.harness.tools import ToolRuntimeError

    service = _FakeAdminService()
    service.list_result = ([], 0)
    service.read_result = (_make_page(), [], [])
    tool = _build_admin_tools_map(_box(service, enabled=True))[tool_name]
    with pytest.raises(ToolRuntimeError) as excinfo:
        tool.execute(dict(args), _admin_tool_context(book_id="book-A"))
    assert excinfo.value.code == "INVALID_ARGS"
    assert str(excinfo.value).strip() != ""
    assert service.calls == []


def test_admin_update_memory_page_invalid_arguments_rejected() -> None:
    """锚点：§5.4 update 参数校验（必填/base_version/字段上限/importance/scope/book_id/额外字段）→INVALID_ARGS 不调服务。"""
    from bookfriend.harness.tools import ToolRuntimeError

    service = _FakeAdminService()
    tool = _build_admin_tools_map(_box(service, enabled=True))["update_memory_page"]
    context = _admin_tool_context(book_id="book-A")
    base = {
        "page_id": "mem_page_001",
        "base_version": 1,
        "title": "新标题",
        "reason": "修改原因",
    }
    invalid_overrides = [
        {"page_id": ""},
        {"page_id": 123},
        {"base_version": 0},
        {"base_version": -1},
        {"base_version": True},
        {"base_version": "1"},
        {"title": None},
        {"title": ""},
        {"title": "   "},
        {"title": "题" * 41},
        {"summary": ""},
        {"summary": "摘" * 121},
        {"body_markdown": ""},
        {"body_markdown": "文" * 6001},
        {"importance": 0},
        {"importance": 6},
        {"importance": True},
        {"importance": "3"},
        {"scope": "context"},
        {"scope": "book"},
        {"scope": "book", "book_id": "book-B"},
        {"scope": "user", "book_id": "book-A"},
        {"reason": ""},
        {"reason": "   "},
        {"reason": "因" * 501},
        {"reason": 5},
        {"extra_field": "x"},
    ]
    for override in invalid_overrides:
        call_args = dict(base)
        call_args.update(override)
        with pytest.raises(ToolRuntimeError) as excinfo:
            tool.execute(call_args, context)
        assert excinfo.value.code == "INVALID_ARGS"
        assert str(excinfo.value).strip() != ""

    missing_cases = [
        {"base_version": 1, "title": "新标题", "reason": "修改原因"},
        {"page_id": "mem_page_001", "title": "新标题", "reason": "修改原因"},
        {"page_id": "mem_page_001", "base_version": 1, "title": "新标题"},
        {"page_id": "mem_page_001", "base_version": 1, "reason": "修改原因"},
        {
            "page_id": "mem_page_001",
            "base_version": 1,
            "title": "新标题",
            "reason": "修改原因",
            "book_id": "book-A",
        },
    ]
    for call_args in missing_cases:
        with pytest.raises(ToolRuntimeError) as excinfo:
            tool.execute(call_args, context)
        assert excinfo.value.code == "INVALID_ARGS"
    assert service.calls == []

    service.update_result = _make_page(
        id="mem_page_001",
        status="active",
        version=2,
        scope="book",
        book_id="book-A",
        title="新标题",
    )
    result = tool.execute(
        {
            "page_id": "mem_page_001",
            "base_version": 1,
            "title": "新标题",
            "scope": "book",
            "book_id": "book-A",
            "reason": "修改原因",
        },
        context,
    )
    assert result["scope"] == "book" and result["bookId"] == "book-A"
    assert len(service.calls) == 1


def test_admin_merge_memory_pages_invalid_arguments_rejected() -> None:
    """锚点：§5.4 merge 参数校验（页数 2..8、重复、target 在内、versions 一一对应且正整数、字段/reason）→INVALID_ARGS。"""
    from bookfriend.harness.tools import ToolRuntimeError

    service = _FakeAdminService()
    tool = _build_admin_tools_map(_box(service, enabled=True))["merge_memory_pages"]
    context = _admin_tool_context(book_id="book-A")
    base = {
        "target_page_id": "mem_t",
        "page_ids": ["mem_t", "mem_s1"],
        "versions": [
            {"pageId": "mem_t", "version": 1},
            {"pageId": "mem_s1", "version": 1},
        ],
        "title": "合并标题",
        "summary": "合并摘要",
        "body_markdown": "合并正文",
        "reason": "合并原因",
    }
    too_many_ids = ["mem_t", *[f"mem_s{i}" for i in range(1, 9)]]
    too_many_versions = [{"pageId": page_id, "version": 1} for page_id in too_many_ids]
    invalid_overrides = [
        {"target_page_id": ""},
        {"target_page_id": 5},
        {"target_page_id": "not-in-list"},
        {"page_ids": ["mem_t"]},
        {"page_ids": []},
        {"page_ids": too_many_ids, "versions": too_many_versions},
        {"page_ids": ["mem_t", "mem_t"]},
        {"page_ids": ["mem_t", ""]},
        {"page_ids": ["mem_t", 5]},
        {"versions": [{"pageId": "mem_t", "version": 1}]},
        {
            "versions": [
                {"pageId": "mem_t", "version": 1},
                {"pageId": "mem_s1", "version": 1},
                {"pageId": "ghost", "version": 1},
            ]
        },
        {
            "versions": [
                {"pageId": "mem_t", "version": 1},
                {"pageId": "mem_t", "version": 1},
            ]
        },
        {
            "versions": [
                {"pageId": "mem_t", "version": 0},
                {"pageId": "mem_s1", "version": 1},
            ]
        },
        {
            "versions": [
                {"pageId": "mem_t", "version": -1},
                {"pageId": "mem_s1", "version": 1},
            ]
        },
        {
            "versions": [
                {"pageId": "mem_t", "version": True},
                {"pageId": "mem_s1", "version": 1},
            ]
        },
        {
            "versions": [
                {"pageId": "mem_t", "version": "1"},
                {"pageId": "mem_s1", "version": 1},
            ]
        },
        {
            "versions": [
                {"pageId": "mem_t"},
                {"pageId": "mem_s1", "version": 1},
            ]
        },
        {"title": ""},
        {"title": "题" * 41},
        {"summary": ""},
        {"summary": "摘" * 121},
        {"body_markdown": ""},
        {"body_markdown": "文" * 6001},
        {"importance": 0},
        {"importance": 6},
        {"importance": True},
        {"importance": "3"},
        {"reason": ""},
        {"reason": "   "},
        {"reason": "因" * 501},
        {"reason": 5},
    ]
    for override in invalid_overrides:
        call_args = dict(base)
        call_args.update(override)
        with pytest.raises(ToolRuntimeError) as excinfo:
            tool.execute(call_args, context)
        assert excinfo.value.code == "INVALID_ARGS"
        assert str(excinfo.value).strip() != ""
    for required_key in (
        "target_page_id",
        "page_ids",
        "versions",
        "title",
        "summary",
        "body_markdown",
        "reason",
    ):
        call_args = dict(base)
        del call_args[required_key]
        with pytest.raises(ToolRuntimeError) as excinfo:
            tool.execute(call_args, context)
        assert excinfo.value.code == "INVALID_ARGS"
    assert service.calls == []


def test_admin_retire_restore_revert_invalid_arguments_rejected() -> None:
    """锚点：§5.4 retire/restore/revert 参数缺失/空串/超长/类型/bool 冒充 int/target_version>=base_version → INVALID_ARGS。"""
    from bookfriend.harness.tools import ToolRuntimeError

    service = _FakeAdminService()
    tool_map = _build_admin_tools_map(_box(service, enabled=True))
    context = _admin_tool_context(book_id="book-A")

    for tool_name, base in (
        ("retire_memory_page", {"page_id": "mem_page_001", "base_version": 1, "reason": "遗忘原因"}),
        ("restore_memory_page", {"page_id": "mem_page_001", "base_version": 1, "reason": "恢复原因"}),
    ):
        tool = tool_map[tool_name]
        for override in (
            {"page_id": ""},
            {"page_id": "   "},
            {"page_id": 5},
            {"page_id": None},
            {"base_version": 0},
            {"base_version": -1},
            {"base_version": True},
            {"base_version": "1"},
            {"base_version": None},
            {"reason": ""},
            {"reason": "   "},
            {"reason": "因" * 501},
            {"reason": 5},
        ):
            call_args = dict(base)
            call_args.update(override)
            with pytest.raises(ToolRuntimeError) as excinfo:
                tool.execute(call_args, context)
            assert excinfo.value.code == "INVALID_ARGS"
        for key in ("page_id", "base_version", "reason"):
            call_args = dict(base)
            del call_args[key]
            with pytest.raises(ToolRuntimeError) as excinfo:
                tool.execute(call_args, context)
            assert excinfo.value.code == "INVALID_ARGS"

    revert_tool = tool_map["revert_memory_page"]
    revert_base = {
        "page_id": "mem_page_001",
        "base_version": 2,
        "target_version": 1,
        "reason": "回退原因",
    }
    for override in (
        {"page_id": ""},
        {"page_id": 5},
        {"base_version": 0},
        {"base_version": True},
        {"base_version": "2"},
        {"target_version": 0},
        {"target_version": -1},
        {"target_version": True},
        {"target_version": "1"},
        {"target_version": 2},
        {"target_version": 3},
        {"reason": ""},
        {"reason": "   "},
        {"reason": "因" * 501},
    ):
        call_args = dict(revert_base)
        call_args.update(override)
        with pytest.raises(ToolRuntimeError) as excinfo:
            revert_tool.execute(call_args, context)
        assert excinfo.value.code == "INVALID_ARGS"
    for key in ("page_id", "base_version", "target_version", "reason"):
        call_args = dict(revert_base)
        del call_args[key]
        with pytest.raises(ToolRuntimeError) as excinfo:
            revert_tool.execute(call_args, context)
        assert excinfo.value.code == "INVALID_ARGS"
    assert service.calls == []


def test_admin_tools_map_service_errors_to_codes() -> None:
    """锚点：§5.4 服务异常映射：NotFound→MEMORY_PAGE_NOT_FOUND；Conflict→MEMORY_CONFLICT；InvalidInput→INVALID_ARGS；RuntimeError→MEMORY_UNAVAILABLE。"""
    from bookfriend.harness.tools import ToolRuntimeError
    from bookfriend.novel_app.memory.repo import (
        MemoryInvalidInputError,
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
    )

    method_by_tool = {
        "list_memory_pages": "admin_list_pages",
        "read_memory_page": "admin_read_page",
        "update_memory_page": "admin_update_page",
        "merge_memory_pages": "admin_merge_pages",
        "retire_memory_page": "admin_retire_page",
        "restore_memory_page": "admin_restore_page",
        "revert_memory_page": "admin_revert_page",
        "list_memory_points": "admin_list_points",
        "read_memory_point": "admin_read_point",
        "update_memory_point": "admin_update_point",
        "retire_memory_point": "admin_retire_point",
        "restore_memory_point": "admin_restore_point",
        "revert_memory_point": "admin_revert_point",
    }
    error_cases = (
        (MemoryPageNotFoundError("记忆页不存在"), "MEMORY_PAGE_NOT_FOUND"),
        (MemoryRepoConflictError("版本冲突"), "MEMORY_CONFLICT"),
        (MemoryInvalidInputError("参数不合法"), "INVALID_ARGS"),
        (RuntimeError("连接中断"), "MEMORY_UNAVAILABLE"),
    )
    context = _admin_tool_context(book_id="book-A")
    for tool_name in _ADMIN_ONLY_TOOL_NAMES:
        service = _FakeAdminService()
        tool = _build_admin_tools_map(_box(service, enabled=True))[tool_name]
        args = _VALID_ADMIN_TOOL_ARGS[tool_name]
        for error, expected_code in error_cases:
            service.errors = {method_by_tool[tool_name]: error}
            with pytest.raises(ToolRuntimeError) as excinfo:
                tool.execute(dict(args), context)
            assert excinfo.value.code == expected_code, (tool_name, expected_code)
            assert str(excinfo.value).strip() != ""
            assert service.calls
            service.calls.clear()


def test_admin_read_and_list_tools_do_not_touch_access_count() -> None:
    """锚点：§5.3/§5.4 管理员 list/read 只读不改 access_count/last_accessed_at_ms（经真实门面+InMemory 仓储）。"""
    repo = _new_repo()
    page = _create_page(
        repo,
        title="阅读偏好",
        summary="喜欢武侠",
        body="正文",
        origin="explicit",
        scope="user",
        book_id=None,
        now_ms=1000,
    )
    facade = _facade(repo, now_ms=9000)
    tool_map = _build_admin_tools_map(_box(facade, enabled=True))
    context = _admin_tool_context(book_id=None)

    list_result = tool_map["list_memory_pages"].execute({}, context)
    assert list_result["total"] == 1
    assert list_result["pages"][0]["accessCount"] == 0
    assert list_result["pages"][0]["lastAccessedAtMs"] is None

    read_result = tool_map["read_memory_page"].execute({"page_id": page.id}, context)
    assert read_result["id"] == page.id
    assert read_result["accessCount"] == 0
    assert read_result["lastAccessedAtMs"] is None
    assert read_result["bodyMarkdown"] == "正文"
    assert read_result["evidence"] == []
    assert [item["action"] for item in read_result["revisions"]] == ["create"]

    tool_map["read_memory_page"].execute({"page_id": page.id}, context)
    stored = repo.admin_get_page(page_id=page.id)
    assert stored.access_count == 0
    assert stored.last_accessed_at_ms is None
    assert stored.version == 1


def test_memory_admin_domain_build_and_shared_tools_not_duplicated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """锚点：§4 DomainPack id/name/order=16/tools/prompt_contexts；共享只读工具留在 memory 域、管理员域不重复；feature 装配追加。"""
    from bookfriend.harness.domain import DomainPack
    from bookfriend.novel_app.memory.lifecycle import build_memory_components
    from bookfriend.novel_app.memory_admin import (
        build_memory_admin_domain,
        build_memory_admin_prompt_context,
        build_memory_admin_tools,
    )

    monkeypatch.setenv("BOOKFRIEND_MEMORY_ENABLED", "false")
    box = _box(None, enabled=False)
    domain = build_memory_admin_domain(box)
    assert isinstance(domain, DomainPack)
    assert domain.id == "novel-memory-admin"
    assert domain.name == "记忆管理员"
    assert domain.order == 16
    assert domain.tool_names() == _ADMIN_ONLY_TOOL_NAMES
    assert len(domain.prompt_contexts) == 1
    context = domain.prompt_contexts[0]
    assert context.name == "memory-admin-domain"
    assert context.order == 20
    assert context.channel == "memory-admin"
    assert context.interpolate is False
    assert build_memory_admin_prompt_context(box).name == "memory-admin-domain"
    assert tuple(tool.name for tool in build_memory_admin_tools(box)) == _ADMIN_ONLY_TOOL_NAMES
    for forbidden in (
        "read_wiki_page",
        "save_memory",
        "search_conversation",
        "search_wiki",
    ):
        assert forbidden not in domain.tool_names()

    memory_components = build_memory_components(
        _disabled_settings(), library=None, data_dir=tmp_path
    )
    memory_domain = memory_components.domain
    assert memory_domain.tool_names() == (
        "read_wiki_page",
        "save_memory",
        "search_conversation",
        "search_wiki",
        "search_memory_points",
    )
    memory_components.lifecycle.close()

    from bookfriend.novel_app.feature import build_novel_feature
    from support.local import local_settings

    feature = build_novel_feature(local_settings(tmp_path / "data"))
    domain_ids = [item.id for item in feature.domains]
    assert "novel-memory" in domain_ids
    assert "novel-memory-admin" in domain_ids
    assert domain_ids.index("novel-memory") < domain_ids.index("novel-memory-admin")
    admin_domain = next(item for item in feature.domains if item.id == "novel-memory-admin")
    assert admin_domain.name == "记忆管理员"
    assert admin_domain.order == 16
    assert admin_domain.tool_names() == _ADMIN_ONLY_TOOL_NAMES


# ---------------------------------------------------------------------------
# H. 策略 / HTTP（§2.2）
# ---------------------------------------------------------------------------


def test_http_memory_admin_sessions_views_list_and_invalid_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """锚点：§2.2 POST/GET /api/sessions 创建管理员 user/book 会话并带出 agentKind/memoryScope/bookId；非管理员不带；非法 agentKind/bookId 拒绝。"""
    monkeypatch.setenv("BOOKFRIEND_MEMORY_ENABLED", "false")
    from fastapi.testclient import TestClient

    from bookfriend.local.server import create_app
    from support.local import make_novel_runtime

    runtime, _adapter, feature = make_novel_runtime(tmp_path / "data")
    library = feature.session_policy.library
    imported = library.import_upload(
        "第一回 初遇\n甲行\n乙行\n第二回 重逢\n丙行\n".encode("utf-8"),
        "book.txt",
        title="射雕英雄传",
        author="金庸",
    )
    book_id = imported["book"]["id"]
    client = TestClient(
        create_app(runtime, features=(feature,)), base_url="http://127.0.0.1:8000"
    )
    try:
        user_resp = client.post(
            "/api/sessions", json={"metadata": {"agentKind": "memory_admin"}}
        )
        assert user_resp.status_code == 201
        user_view = user_resp.json()
        user_id = user_view["id"]
        assert user_view["agentKind"] == "memory_admin"
        assert user_view["memoryScope"] == "user"
        assert user_view["bookId"] is None

        book_resp = client.post(
            "/api/sessions",
            json={"metadata": {"agentKind": "memory_admin", "bookId": book_id}},
        )
        assert book_resp.status_code == 201
        book_view = book_resp.json()
        book_session_id = book_view["id"]
        assert book_view["agentKind"] == "memory_admin"
        assert book_view["memoryScope"] == "book"
        assert book_view["bookId"] == book_id

        detail = client.get(f"/api/sessions/{book_session_id}")
        assert detail.status_code == 200
        detail_body = detail.json()
        assert detail_body["agentKind"] == "memory_admin"
        assert detail_body["memoryScope"] == "book"
        assert detail_body["bookId"] == book_id

        listing = client.get("/api/sessions")
        assert listing.status_code == 200
        sessions = listing.json()["sessions"]
        by_id = {item["id"]: item for item in sessions}
        assert {user_id, book_session_id} <= set(by_id)
        assert by_id[user_id]["agentKind"] == "memory_admin"
        assert by_id[user_id]["memoryScope"] == "user"
        assert by_id[user_id]["bookId"] is None
        assert by_id[book_session_id]["agentKind"] == "memory_admin"
        assert by_id[book_session_id]["memoryScope"] == "book"
        assert by_id[book_session_id]["bookId"] == book_id

        friend_resp = client.post(
            "/api/sessions", json={"metadata": {"bookId": book_id}}
        )
        assert friend_resp.status_code == 201
        friend_view = friend_resp.json()
        friend_id = friend_view["id"]
        assert friend_view["bookId"] == book_id
        assert "agentKind" not in friend_view
        assert "memoryScope" not in friend_view
        sessions_with_friend = client.get("/api/sessions").json()["sessions"]
        friend_item = next(
            item for item in sessions_with_friend if item["id"] == friend_id
        )
        assert friend_item["bookId"] == book_id
        assert "agentKind" not in friend_item
        assert "memoryScope" not in friend_item

        for payload in (
            {"metadata": {"agentKind": "friend"}},
            {"metadata": {"agentKind": 5}},
            {"metadata": {"agentKind": None}},
        ):
            resp = client.post("/api/sessions", json=payload)
            _assert_error_envelope(
                resp, status=400, code="INVALID_REQUEST", retryable=False
            )
        missing_book = client.post(
            "/api/sessions",
            json={"metadata": {"agentKind": "memory_admin", "bookId": "no-such-book"}},
        )
        _assert_error_envelope(
            missing_book, status=404, code="BOOK_NOT_FOUND", retryable=False
        )
        final_ids = [item["id"] for item in client.get("/api/sessions").json()["sessions"]]
        assert set(final_ids) == {user_id, book_session_id, friend_id}
    finally:
        client.close()
        runtime.close()
