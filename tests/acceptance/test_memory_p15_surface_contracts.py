"""Independent acceptance contracts for the memory P1.5 surface (tools / context / HTTP / wiring).

Contract anchors:
- docs/memory-coding-spec.md §10.1–§10.6（A 侧工具、目录上下文与 HTTP 接口）
- docs/memory-coding-spec.md §11.1–§11.2（MemoryRuntimeBox、MemoryServiceFacade、装配）
- docs/memory-coding-spec.md §12（工具错误码与 HTTP 统一错误信封）
- docs/memory-coding-spec.md §13.2「工具与目录（P1.5）」
- docs/memory-development-plan.md P1.5 任务包

P1.5 尚未实现时全部用例先红：`bookfriend.novel_app.memory.*` 只在测试函数或 helper 内延迟 import。
本文件不连接真实 PG、不加载真实 ONNX 模型。
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from bookfriend.harness.context import PromptContext
from bookfriend.harness.llm import TextBlock
from bookfriend.harness.tools import (
    ToolDefinition,
    ToolOutput,
    ToolRegistry,
    ToolRuntimeError,
    validate_schema_value,
)
from bookfriend.local.errors import LocalError, http_error_envelope
from bookfriend.novel_app.policy import NOVEL_TOOL_NAMES, NovelSessionPolicy

READ_REMINDER = (
    "以上是读者历史偏好/看法，若与读者本轮原话冲突以本轮原话为准；"
    "小说情节事实请以原著为准"
)
WRITE_CONFIRMATION = "后续自动整理不会改动它"
INDEX_HEADER = "以下为最新记忆目录；若上下文中存在更早的记忆目录，一律以本份为准。"
CLEARED_INDEX_TEXT = (
    "以下为最新记忆目录；若上下文中存在更早的记忆目录，一律以本份为准。\n"
    "（当前长期记忆目录暂无条目。）"
)
HIDDEN_TOOL_NAMES = (
    "subagent",
    "send_message",
    "list_agents",
    "interrupt_agent",
    "wait_agent",
    "job_output",
    "job_list",
    "job_kill",
)


# ---------------------------------------------------------------------------
# Helpers（延迟 import memory 包，保证先红阶段可收集）
# ---------------------------------------------------------------------------


def _disabled_settings() -> Any:
    from bookfriend.novel_app.memory.config import MemorySettings

    return MemorySettings.from_mapping({"BOOKFRIEND_MEMORY_ENABLED": "false"})


def _enabled_settings() -> Any:
    from bookfriend.novel_app.memory.config import MemorySettings

    return MemorySettings.from_mapping(
        {
            "BOOKFRIEND_MEMORY_ENABLED": "true",
            "BOOKFRIEND_MEMORY_PG_PASSWORD": "unit-test-placeholder",
        }
    )


def _make_box(settings: Any, service: Any = None) -> Any:
    from bookfriend.novel_app.memory.lifecycle import MemoryRuntimeBox

    return MemoryRuntimeBox(settings=settings, service=service)


def _box_with_service(service: Any, *, enabled: bool = True) -> Any:
    settings = _enabled_settings() if enabled else _disabled_settings()
    return _make_box(settings, service)


def _build_tools(box: Any) -> tuple[ToolDefinition, ...]:
    from bookfriend.novel_app.memory.tools import build_memory_tools

    return build_memory_tools(box)


def _tools_by_name(
    box: Any,
) -> dict[str, ToolDefinition]:
    return {tool.name: tool for tool in _build_tools(box)}


def _build_index_context(box: Any, *, book_title_resolver: Any = None) -> PromptContext:
    from bookfriend.novel_app.memory.context import build_wiki_index_prompt_context

    if book_title_resolver is None:
        return build_wiki_index_prompt_context(box)
    return build_wiki_index_prompt_context(box, book_title_resolver=book_title_resolver)


def _tool_context(
    *,
    book_id: str | None = "book-A",
    session_id: str = "sess-main",
    origin: str | None = None,
) -> Any:
    metadata = {"bookId": book_id} if book_id is not None else {}
    header = SimpleNamespace(metadata=metadata, origin=origin)
    session = SimpleNamespace(id=session_id, header=header)
    agent = SimpleNamespace(session=session)
    return SimpleNamespace(agent=agent)


def _render_wiki_context(
    context: PromptContext,
    *,
    session_id: str = "sess-main",
    book_id: str | None = "book-A",
    origin: str | None = None,
) -> str:
    metadata = {"bookId": book_id} if book_id is not None else {}
    session = SimpleNamespace(
        id=session_id,
        header=SimpleNamespace(origin=origin, metadata=metadata),
    )
    assembly = SimpleNamespace(session=session, turn=1, step=1, tools=(), variables={})
    text = context.text
    assert callable(text)
    return text(assembly)


def _tool_error(tool: ToolDefinition, args: Mapping[str, Any], context: Any) -> ToolRuntimeError:
    with pytest.raises(ToolRuntimeError) as exc_info:
        tool.execute(dict(args), context)
    return exc_info.value


def _render_text(tool: ToolDefinition, args: Mapping[str, Any], value: Any) -> str:
    blocks = tool.output.render(dict(args), value)
    parts = [getattr(block, "text", "") for block in blocks]
    return "\n".join(str(part) for part in parts)


def _assert_scope_mentioned(text: str, scope: str) -> None:
    if scope == "user":
        assert ("user" in text) or ("跨书" in text) or ("通用" in text), text
    else:
        assert ("book" in text) or ("本书" in text) or ("当前书" in text), text


def _make_wiki_page(**overrides: Any) -> Any:
    from bookfriend.novel_app.memory.repo import WikiPage

    fields: dict[str, Any] = {
        "id": "mem_page_001",
        "scope": "user",
        "book_id": None,
        "title": "读者阅读偏好",
        "summary": "读者偏好金庸早期作品",
        "body_markdown": "读者偏好：喜欢金庸早期作品，尤其《射雕》与《天龙八部》。",
        "origin": "explicit",
        "status": "active",
        "version": 3,
        "created_at_ms": 1700000000000,
        "updated_at_ms": 1700000005000,
    }
    fields.update(overrides)
    return WikiPage(**fields)


def _backend_error(kind: str) -> BaseException:
    if kind == "service":
        from bookfriend.novel_app.memory.repo import MemoryServiceError

        return MemoryServiceError("模拟记忆存储故障")
    if kind == "runtime":
        return RuntimeError("模拟连接中断")
    if kind == "conflict":
        from bookfriend.novel_app.memory.repo import MemoryRepoConflictError

        return MemoryRepoConflictError("模拟版本冲突")
    raise AssertionError(f"unknown error kind: {kind}")


def _search_outcome(hits: list[dict[str, Any]], vector_hits: int, bm25_hits: int) -> Any:
    from bookfriend.novel_app.memory.retrieval import SearchOutcome

    return SearchOutcome(hits=hits, vector_hits=vector_hits, bm25_hits=bm25_hits)


def _sample_hits() -> list[dict[str, Any]]:
    return [
        {
            "messageId": 101,
            "role": "user",
            "speaker": "读者",
            "bookId": "book-A",
            "sessionId": "sess-1",
            "createdAtMs": 1766880000000,
            "rerankScore": 0.9123,
            "similarity": 0.8123,
            "text": "我上次说过不太喜欢郭靖的迂腐",
            "truncated": False,
        },
        {
            "messageId": 102,
            "role": "assistant",
            "speaker": "书友",
            "bookId": "book-A",
            "sessionId": "sess-1",
            "createdAtMs": 1766880005000,
            "rerankScore": 0.5,
            "similarity": None,
            "text": "上次我们聊到郭靖的迂腐和责任感是一体两面",
            "truncated": True,
        },
    ]


def _status_payload_literal() -> dict[str, Any]:
    return {
        "enabled": True,
        "workerAlive": True,
        "pendingIngestSessions": 2,
        "ingestErrors": [
            {
                "sessionId": "sess-bad",
                "code": "INGEST_CORRUPT",
                "message": "会话文件损坏，已跳过",
            }
        ],
        "stats": {
            "totalConversations": 42,
            "unprocessedMessages": 7,
            "unembeddedMessages": 3,
            "activeWikiPages": 5,
            "userWikiPages": 2,
            "bookWikiPages": 3,
            "explicitWikiPages": 1,
        },
        "cooldown": {"active": False, "untilMs": None, "lastError": None},
        "lastEmbeddingError": None,
        "lastWorkerError": None,
        "embeddingModel": "ritrieve-zh-v1-onnx-int8",
        "rerankModel": "bge-reranker-v2-m3-onnx-int8",
    }


def _pages_payload_literal() -> dict[str, Any]:
    return {
        "pages": [
            {
                "id": "mem_001",
                "scope": "user",
                "bookId": None,
                "title": "读者阅读偏好",
                "summary": "读者偏好金庸早期作品",
                "origin": "explicit",
                "status": "active",
                "version": 2,
                "createdAtMs": 1700000000000,
                "updatedAtMs": 1700000005000,
            }
        ],
        "total": 1,
        "limit": 10,
        "offset": 0,
    }


def _page_payload_literal() -> dict[str, Any]:
    return {
        "id": "mem_001",
        "scope": "user",
        "bookId": None,
        "title": "读者阅读偏好",
        "summary": "读者偏好金庸早期作品",
        "bodyMarkdown": "读者偏好：喜欢金庸早期作品，尤其《射雕》。",
        "origin": "explicit",
        "status": "active",
        "version": 2,
        "createdAtMs": 1700000000000,
        "updatedAtMs": 1700000005000,
        "revisions": [
            {
                "version": 2,
                "action": "update",
                "actor": "explicit_tool",
                "createdAtMs": 1700000005000,
                "reason": "",
            }
        ],
    }


class _FakeMemoryService:
    """带调用记录与故障注入的记忆门面替身，方法签名对齐公开 facade。"""

    def __init__(self) -> None:
        self.pages: dict[str, Any] = {}
        self.read_page_result: Any = None
        self.read_page_error: BaseException | None = None
        self.read_page_calls: list[dict[str, Any]] = []
        self.read_page_evidence_result: list[Any] = []
        self.read_page_evidence_error: BaseException | None = None
        self.read_page_evidence_calls: list[dict[str, Any]] = []
        self.explicit_save_result: tuple[Any, bool] | None = None
        self.explicit_save_error: BaseException | None = None
        self.explicit_save_calls: list[dict[str, Any]] = []
        self.search_result: Any = None
        self.search_error: BaseException | None = None
        self.search_calls: list[dict[str, Any]] = []
        self.search_wiki_result: Any = SimpleNamespace(
            hits=[], vector_hits=0, bm25_hits=0
        )
        self.search_wiki_error: BaseException | None = None
        self.search_wiki_calls: list[dict[str, Any]] = []
        self.index_text = ""
        self.index_script: list[Any] = []
        self.index_error: BaseException | None = None
        self.index_calls: list[tuple[Any, Any]] = []
        self.trigger_extract_calls: list[Any] = []
        self.trigger_vectorize_calls = 0
        self.trigger_review_result: Any = None
        self.trigger_review_error: BaseException | None = None
        self.trigger_review_calls: list[dict[str, Any]] = []
        self.status_result: Any = None
        self.status_error: BaseException | None = None
        self.status_calls = 0
        self.pages_payload_result: Any = None
        self.pages_payload_error: BaseException | None = None
        self.pages_payload_calls: list[dict[str, Any]] = []
        self.page_payload_result: Any = None
        self.page_payload_error: BaseException | None = None
        self.page_payload_calls: list[Any] = []

    def read_page(self, page_id: str, *, current_book_id: str | None) -> Any:
        self.read_page_calls.append(
            {"page_id": page_id, "current_book_id": current_book_id}
        )
        if self.read_page_error is not None:
            raise self.read_page_error
        return self.read_page_result

    def read_page_evidence(
        self, page_id: str, *, version: int | None = None
    ) -> list[Any]:
        self.read_page_evidence_calls.append(
            {"page_id": page_id, "version": version}
        )
        if self.read_page_evidence_error is not None:
            raise self.read_page_evidence_error
        return list(self.read_page_evidence_result)

    def explicit_save(
        self,
        *,
        scope: str,
        book_id: str | None,
        title: str,
        summary: str,
        body_markdown: str,
        target_page_id: str | None = None,
    ) -> tuple[Any, bool]:
        self.explicit_save_calls.append(
            {
                "scope": scope,
                "book_id": book_id,
                "title": title,
                "summary": summary,
                "body_markdown": body_markdown,
                "target_page_id": target_page_id,
            }
        )
        if self.explicit_save_error is not None:
            raise self.explicit_save_error
        if self.explicit_save_result is not None:
            page, created = self.explicit_save_result
            self.pages[page.id] = page
            return page, created
        from bookfriend.novel_app.memory.repo import WikiPage

        page_id = f"mem_fake_{len(self.pages) + 1:03d}"
        page = WikiPage(
            id=page_id,
            scope=scope,
            book_id=book_id,
            title=title,
            summary=summary,
            body_markdown=body_markdown,
            origin="explicit",
            status="active",
            version=1,
            created_at_ms=1700000000000,
            updated_at_ms=1700000000000,
        )
        self.pages[page.id] = page
        return page, True

    def search_conversation(
        self,
        *,
        query: str,
        current_book_id: str | None,
        scope: str = "book",
        limit: int = 5,
    ) -> Any:
        self.search_calls.append(
            {
                "query": query,
                "current_book_id": current_book_id,
                "scope": scope,
                "limit": limit,
            }
        )
        if self.search_error is not None:
            raise self.search_error
        return self.search_result

    def search_wiki(
        self,
        *,
        query: str,
        current_book_id: str | None,
        scope: str = "context",
        limit: int = 5,
    ) -> Any:
        self.search_wiki_calls.append(
            {
                "query": query,
                "current_book_id": current_book_id,
                "scope": scope,
                "limit": limit,
            }
        )
        if self.search_wiki_error is not None:
            raise self.search_wiki_error
        return self.search_wiki_result

    def render_index(
        self, current_book_id: str | None, book_title: str | None = None
    ) -> str:
        self.index_calls.append((current_book_id, book_title))
        if self.index_script:
            item = self.index_script.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        if self.index_error is not None:
            raise self.index_error
        if self.index_text:
            return self.index_text
        if self.pages:
            titles = "、".join(str(page.title) for page in self.pages.values())
            return f"{INDEX_HEADER}\n<page>{titles}</page>"
        return ""

    def trigger_extract(self, book_id: str | None = None) -> None:
        self.trigger_extract_calls.append(book_id)

    def trigger_vectorize(self) -> None:
        self.trigger_vectorize_calls += 1

    def trigger_review(self) -> Any:
        self.trigger_review_calls.append({})
        if self.trigger_review_error is not None:
            raise self.trigger_review_error
        if self.trigger_review_result is not None:
            return self.trigger_review_result
        return {
            "evaluated": 0,
            "dormantCount": 0,
            "dormantPageIds": [],
            "skippedExplicit": 0,
            "skippedConflicts": 0,
        }

    def status_payload(self) -> dict[str, Any]:
        self.status_calls += 1
        if self.status_error is not None:
            raise self.status_error
        if self.status_result is None:
            return _status_payload_literal()
        return self.status_result

    def pages_payload(
        self,
        *,
        scope: str | None,
        status: str | None,
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        self.pages_payload_calls.append(
            {"scope": scope, "status": status, "limit": limit, "offset": offset}
        )
        if self.pages_payload_error is not None:
            raise self.pages_payload_error
        if self.pages_payload_result is not None:
            return self.pages_payload_result
        return {"pages": [], "total": 0, "limit": limit, "offset": offset}

    def page_payload(self, page_id: str) -> dict[str, Any]:
        self.page_payload_calls.append(page_id)
        if self.page_payload_error is not None:
            raise self.page_payload_error
        return self.page_payload_result


def _register_local_error_handler(app: FastAPI) -> None:
    @app.exception_handler(LocalError)
    async def _local_error_handler(_request: Any, exc: LocalError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=http_error_envelope(exc.code, str(exc)),
        )


def _client_for_router(router: Any) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    _register_local_error_handler(app)
    return TestClient(app)


def _memory_client(box: Any) -> TestClient:
    from bookfriend.novel_app.memory.http import create_memory_router

    return _client_for_router(create_memory_router(box))


def _assert_error_envelope(
    response: Any, *, status: int, code: str, retryable: bool
) -> None:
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


def _iter_subschemas(node: Any, path: str):
    if not isinstance(node, Mapping):
        return
    yield path, node
    properties = node.get("properties")
    if isinstance(properties, Mapping):
        for name, child in properties.items():
            yield from _iter_subschemas(child, f"{path}.properties.{name}")
    items = node.get("items")
    if isinstance(items, Mapping):
        yield from _iter_subschemas(items, f"{path}.items")
    one_of = node.get("oneOf")
    if isinstance(one_of, (list, tuple)):
        for index, branch in enumerate(one_of):
            yield from _iter_subschemas(branch, f"{path}.oneOf[{index}]")


def _dummy_tool(name: str) -> ToolDefinition:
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


# ---------------------------------------------------------------------------
# A. 工具注册、schema 与策略
# ---------------------------------------------------------------------------


def test_build_memory_tools_returns_four_tools_in_fixed_order() -> None:
    """锚点：§10.2–§10.4 + V3 §5.3 search_wiki 与 build_memory_tools 固定返回顺序（4 元组）。"""
    box = _box_with_service(_FakeMemoryService())
    tools = _build_tools(box)
    assert isinstance(tools, tuple)
    assert len(tools) == 4
    assert tuple(tool.name for tool in tools) == (
        "read_wiki_page",
        "save_memory",
        "search_conversation",
        "search_wiki",
    )
    assert all(isinstance(tool, ToolDefinition) for tool in tools)
    assert all(callable(tool.execute) for tool in tools)
    assert all(callable(tool.output.render) for tool in tools)


def test_memory_tool_metadata_flags_and_timeout() -> None:
    """锚点：§10.2 read_only/idempotent、§10.3 显式写入元数据、§10.4 timeout_s=30 与 concurrency_safe；§13.2。"""
    tools = _tools_by_name(_box_with_service(_FakeMemoryService()))
    read_tool = tools["read_wiki_page"]
    save_tool = tools["save_memory"]
    search_tool = tools["search_conversation"]
    wiki_search_tool = tools["search_wiki"]

    assert read_tool.read_only is True
    assert read_tool.idempotent is True

    assert save_tool.read_only is False
    assert save_tool.destructive is False
    assert save_tool.requires_approval is False

    assert search_tool.read_only is True
    assert search_tool.idempotent is True
    assert search_tool.timeout_s == 30.0
    assert callable(search_tool.concurrency_safe)
    assert search_tool.concurrency_safe({}) is True

    assert wiki_search_tool.read_only is True
    assert wiki_search_tool.idempotent is True
    assert wiki_search_tool.timeout_s == 30.0
    assert callable(wiki_search_tool.concurrency_safe)
    assert wiki_search_tool.concurrency_safe({}) is True


def test_all_memory_tool_schemas_forbid_type_arrays_and_require_closed_objects() -> None:
    """锚点：§10.4 所有可空字段严禁 type 数组（必须 oneOf 分支仅 type）、object 必须 additionalProperties=false；§13.2。"""
    tools = _build_tools(_box_with_service(_FakeMemoryService()))
    for tool in tools:
        for label, schema in (
            ("parameters", tool.parameters),
            ("output.schema", tool.output.schema),
        ):
            for path, node in _iter_subschemas(schema, f"{tool.name}.{label}"):
                assert not isinstance(
                    node.get("type"), (list, tuple)
                ), f"{path} must not use array type"
                if "oneOf" in node:
                    assert "type" not in node, f"{path} oneOf must not declare type"
                    branches = node["oneOf"]
                    assert isinstance(branches, (list, tuple))
                    assert len(branches) >= 2
                    for index, branch in enumerate(branches):
                        assert isinstance(branch, dict), f"{path}.oneOf[{index}]"
                        assert set(branch) == {"type"}, f"{path}.oneOf[{index}]"
                        assert isinstance(branch["type"], str)
                if node.get("type") == "object":
                    assert (
                        node.get("additionalProperties") is False
                    ), f"{path} must set additionalProperties=false"


def test_all_memory_tool_output_schemas_require_every_property() -> None:
    """锚点：§10.2–§10.4 output.schema 的 required 列出全部属性键（含 hits 元素 10 键）；§13.2。"""
    tools = _build_tools(_box_with_service(_FakeMemoryService()))
    for tool in tools:
        for path, node in _iter_subschemas(
            tool.output.schema, f"{tool.name}.output.schema"
        ):
            if node.get("type") != "object":
                continue
            properties = node.get("properties")
            required = node.get("required")
            assert isinstance(properties, Mapping), path
            assert isinstance(required, (list, tuple)), path
            assert set(required) == set(properties), path


def test_read_wiki_page_schema_contract() -> None:
    """锚点：§10.2 read_wiki_page parameters 与 output.schema 精确键集合、nullable oneOf；§13.2。"""
    tool = _tools_by_name(_box_with_service(_FakeMemoryService()))["read_wiki_page"]
    params = tool.parameters
    assert params["type"] == "object"
    assert params["additionalProperties"] is False
    assert set(params["properties"]) == {"page_id"}
    assert list(params["required"]) == ["page_id"]
    assert params["properties"]["page_id"]["type"] == "string"

    out = tool.output.schema
    assert out["type"] == "object"
    assert out["additionalProperties"] is False
    expected_keys = {
        "id",
        "scope",
        "bookId",
        "title",
        "summary",
        "bodyMarkdown",
        "origin",
        "version",
        "updatedAtMs",
        "evidence",
    }
    assert set(out["properties"]) == expected_keys
    assert set(out["required"]) == expected_keys
    properties = out["properties"]
    for key in ("id", "scope", "title", "summary", "bodyMarkdown", "origin"):
        assert properties[key]["type"] == "string", key
    assert properties["version"]["type"] == "integer"
    assert properties["updatedAtMs"]["type"] == "integer"
    book_node = properties["bookId"]
    assert "type" not in book_node
    assert {branch["type"] for branch in book_node["oneOf"]} == {"string", "null"}
    evidence_node = properties["evidence"]
    assert evidence_node["type"] == "array"
    evidence_item = evidence_node["items"]
    assert evidence_item["type"] == "object"
    assert evidence_item["additionalProperties"] is False
    assert set(evidence_item["properties"]) == {
        "messageId",
        "quote",
        "createdAtMs",
    }
    assert set(evidence_item["required"]) == {
        "messageId",
        "quote",
        "createdAtMs",
    }
    assert evidence_item["properties"]["messageId"]["type"] == "integer"
    assert evidence_item["properties"]["quote"]["type"] == "string"
    assert evidence_item["properties"]["createdAtMs"]["type"] == "integer"


def test_save_memory_schema_contract() -> None:
    """锚点：§10.3 save_memory parameters（content 必填、scope enum、title 可选）与 output.schema；§13.2。"""
    tool = _tools_by_name(_box_with_service(_FakeMemoryService()))["save_memory"]
    params = tool.parameters
    assert params["type"] == "object"
    assert params["additionalProperties"] is False
    assert set(params["properties"]) == {"content", "scope", "title"}
    assert list(params["required"]) == ["content"]
    assert params["properties"]["content"]["type"] == "string"
    assert params["properties"]["title"]["type"] == "string"
    scope_node = params["properties"]["scope"]
    assert scope_node["type"] == "string"
    assert set(scope_node["enum"]) == {"book", "user"}

    out = tool.output.schema
    assert out["type"] == "object"
    assert out["additionalProperties"] is False
    expected_keys = {"pageId", "scope", "bookId", "title", "version", "created"}
    assert set(out["properties"]) == expected_keys
    assert set(out["required"]) == expected_keys
    properties = out["properties"]
    assert properties["pageId"]["type"] == "string"
    assert properties["scope"]["type"] == "string"
    assert properties["title"]["type"] == "string"
    assert properties["version"]["type"] == "integer"
    assert properties["created"]["type"] == "boolean"
    book_node = properties["bookId"]
    assert "type" not in book_node
    assert {branch["type"] for branch in book_node["oneOf"]} == {"string", "null"}


def test_search_conversation_schema_contract() -> None:
    """锚点：§10.4 search_conversation parameters、output.schema 与 hits 元素 10 键齐全且 similarity/bookId 用 oneOf；§13.2。"""
    tool = _tools_by_name(_box_with_service(_FakeMemoryService()))["search_conversation"]
    params = tool.parameters
    assert params["type"] == "object"
    assert params["additionalProperties"] is False
    assert set(params["properties"]) == {"query", "scope", "limit"}
    assert list(params["required"]) == ["query"]
    assert params["properties"]["query"]["type"] == "string"
    assert params["properties"]["limit"]["type"] == "integer"
    scope_node = params["properties"]["scope"]
    assert scope_node["type"] == "string"
    assert set(scope_node["enum"]) == {"book", "all"}

    out = tool.output.schema
    assert out["type"] == "object"
    assert out["additionalProperties"] is False
    expected_keys = {
        "query",
        "scope",
        "bookId",
        "count",
        "vectorHits",
        "bm25Hits",
        "hits",
    }
    assert set(out["properties"]) == expected_keys
    assert set(out["required"]) == expected_keys
    properties = out["properties"]
    assert properties["query"]["type"] == "string"
    assert properties["scope"]["type"] == "string"
    assert properties["count"]["type"] == "integer"
    assert properties["vectorHits"]["type"] == "integer"
    assert properties["bm25Hits"]["type"] == "integer"
    book_node = properties["bookId"]
    assert "type" not in book_node
    assert {branch["type"] for branch in book_node["oneOf"]} == {"string", "null"}

    hits_node = properties["hits"]
    assert hits_node["type"] == "array"
    hit_schema = hits_node["items"]
    assert hit_schema["type"] == "object"
    assert hit_schema["additionalProperties"] is False
    hit_keys = {
        "messageId",
        "role",
        "speaker",
        "bookId",
        "sessionId",
        "createdAtMs",
        "rerankScore",
        "similarity",
        "text",
        "truncated",
    }
    assert set(hit_schema["properties"]) == hit_keys
    assert set(hit_schema["required"]) == hit_keys
    hit_properties = hit_schema["properties"]
    assert hit_properties["messageId"]["type"] == "integer"
    assert hit_properties["role"]["type"] == "string"
    assert hit_properties["speaker"]["type"] == "string"
    assert hit_properties["sessionId"]["type"] == "string"
    assert hit_properties["createdAtMs"]["type"] == "integer"
    assert hit_properties["rerankScore"]["type"] == "number"
    assert hit_properties["text"]["type"] == "string"
    assert hit_properties["truncated"]["type"] == "boolean"
    hit_book = hit_properties["bookId"]
    assert "type" not in hit_book
    assert {branch["type"] for branch in hit_book["oneOf"]} == {"string", "null"}
    hit_similarity = hit_properties["similarity"]
    assert "type" not in hit_similarity
    assert {branch["type"] for branch in hit_similarity["oneOf"]} == {
        "number",
        "null",
    }


def test_novel_tool_names_append_memory_tools() -> None:
    """锚点：§3.3 policy.py + V3 §5.3 向 NOVEL_TOOL_NAMES 末尾追加四个记忆工具名（含 search_wiki）。"""
    for name in (
        "read_wiki_page",
        "save_memory",
        "search_conversation",
        "search_wiki",
    ):
        assert name in NOVEL_TOOL_NAMES
    assert tuple(NOVEL_TOOL_NAMES[-4:]) == (
        "read_wiki_page",
        "save_memory",
        "search_conversation",
        "search_wiki",
    )
    for legacy in ("list_books", "list_chapters", "read_chapter", "search_text"):
        assert legacy in NOVEL_TOOL_NAMES


def test_novel_session_policy_tool_filter_allows_memory_tools_and_hides_subagent_tools() -> None:
    """锚点：§13.2 书友 tool_filter 放行四个记忆工具且仍过滤 subagent/job 工具；§3.3。"""
    policy = NovelSessionPolicy(None)
    header = SimpleNamespace(metadata={"bookId": "book-A"}, origin=None)
    allowed = policy.tool_filter(header)
    assert allowed is not None
    for name in (
        "read_wiki_page",
        "save_memory",
        "search_conversation",
        "search_wiki",
    ):
        assert name in allowed
    for hidden in HIDDEN_TOOL_NAMES:
        assert hidden not in allowed

    registry = ToolRegistry()
    for tool in _build_tools(_box_with_service(_FakeMemoryService())):
        registry.register(tool)
    registry.register(_dummy_tool("subagent"))
    registry.register(_dummy_tool("job_output"))
    policy.bind_tools(registry)
    filtered = policy.tool_filter(header)
    assert filtered is not None
    assert set(filtered) == {
        "read_wiki_page",
        "save_memory",
        "search_conversation",
        "search_wiki",
    }


# ---------------------------------------------------------------------------
# B. read_wiki_page 工具
# ---------------------------------------------------------------------------


def test_read_wiki_page_success_returns_output_dict_and_explicit_render() -> None:
    """锚点：§10.2 read_wiki_page 成功输出字段、来源标记「用户明确要求记住」与固定提醒；§13.2。"""
    service = _FakeMemoryService()
    page = _make_wiki_page()
    service.read_page_result = page
    tool = _tools_by_name(_box_with_service(service))["read_wiki_page"]
    context = _tool_context(book_id="book-A")

    result = tool.execute({"page_id": "mem_page_001"}, context)
    assert service.read_page_calls == [
        {"page_id": "mem_page_001", "current_book_id": "book-A"}
    ]
    assert result == {
        "id": "mem_page_001",
        "scope": "user",
        "bookId": None,
        "title": "读者阅读偏好",
        "summary": "读者偏好金庸早期作品",
        "bodyMarkdown": "读者偏好：喜欢金庸早期作品，尤其《射雕》与《天龙八部》。",
        "origin": "explicit",
        "version": 3,
        "updatedAtMs": 1700000005000,
        "evidence": [],
    }
    assert validate_schema_value(tool.output.schema, result) == ()
    assert service.read_page_evidence_calls == [
        {"page_id": "mem_page_001", "version": 3}
    ]

    rendered = _render_text(tool, {"page_id": "mem_page_001"}, result)
    assert "依据原话" not in rendered
    assert "读者阅读偏好" in rendered
    assert "读者偏好：喜欢金庸早期作品，尤其《射雕》与《天龙八部》。" in rendered
    assert "用户明确要求记住" in rendered
    assert "自动整理" not in rendered
    assert READ_REMINDER in rendered
    _assert_scope_mentioned(rendered, "user")


def test_read_wiki_page_auto_origin_uses_auto_marker_and_book_scope() -> None:
    """锚点：§10.2 read_wiki_page 渲染来源标记「自动整理」与 book 作用域 bookId 输出；§13.2。"""
    service = _FakeMemoryService()
    page = _make_wiki_page(
        id="mem_book_007",
        scope="book",
        book_id="book-A",
        title="本书人物看法：周伯通",
        summary="读者认为周伯通是装疯卖傻的聪明人",
        body_markdown="读者对周伯通的核心看法：看似天真，实则大智若愚。",
        origin="auto",
        version=1,
    )
    service.read_page_result = page
    tool = _tools_by_name(_box_with_service(service))["read_wiki_page"]

    result = tool.execute({"page_id": "mem_book_007"}, _tool_context(book_id="book-A"))
    assert result["id"] == "mem_book_007"
    assert result["scope"] == "book"
    assert result["bookId"] == "book-A"
    assert result["origin"] == "auto"
    assert result["evidence"] == []
    assert validate_schema_value(tool.output.schema, result) == ()

    rendered = _render_text(tool, {"page_id": "mem_book_007"}, result)
    assert "本书人物看法：周伯通" in rendered
    assert "看似天真，实则大智若愚" in rendered
    assert "自动整理" in rendered
    assert "用户明确要求记住" not in rendered
    assert READ_REMINDER in rendered
    _assert_scope_mentioned(rendered, "book")


def test_read_wiki_page_cross_book_or_missing_maps_to_page_not_found() -> None:
    """锚点：§10.1/§10.2 跨书或不存在页返回工具错误码 MEMORY_PAGE_NOT_FOUND；§13.2。"""
    from bookfriend.novel_app.memory.repo import MemoryPageNotFoundError

    service = _FakeMemoryService()
    service.read_page_error = MemoryPageNotFoundError("记忆页不存在或不属于当前书籍")
    tool = _tools_by_name(_box_with_service(service))["read_wiki_page"]

    error = _tool_error(
        tool, {"page_id": "mem_other_book"}, _tool_context(book_id="book-A")
    )
    assert error.code == "MEMORY_PAGE_NOT_FOUND"
    assert str(error).strip() != ""
    assert service.read_page_calls == [
        {"page_id": "mem_other_book", "current_book_id": "book-A"}
    ]


@pytest.mark.parametrize("error_kind", ["service", "runtime"])
def test_read_wiki_page_backend_failure_maps_to_memory_unavailable(
    error_kind: str,
) -> None:
    """锚点：§10.1 存储/后端异常不得伪装空成功，必须抛 ToolRuntimeError MEMORY_UNAVAILABLE；§13.2。"""
    service = _FakeMemoryService()
    service.read_page_error = _backend_error(error_kind)
    tool = _tools_by_name(_box_with_service(service))["read_wiki_page"]

    error = _tool_error(tool, {"page_id": "mem_page_001"}, _tool_context())
    assert error.code == "MEMORY_UNAVAILABLE"
    assert str(error).strip() != ""


def test_read_wiki_page_subagent_session_rejected() -> None:
    """锚点：§10.1 子代理会话（origin=subagent）拒绝记忆工具，抛 INVALID_ARGS 且不调用服务；§13.2。"""
    service = _FakeMemoryService()
    service.read_page_result = _make_wiki_page()
    tool = _tools_by_name(_box_with_service(service))["read_wiki_page"]

    error = _tool_error(
        tool,
        {"page_id": "mem_page_001"},
        _tool_context(origin="subagent"),
    )
    assert error.code == "INVALID_ARGS"
    assert service.read_page_calls == []


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"page_id": ""},
        {"page_id": "   "},
        {"page_id": 123},
    ],
)
def test_read_wiki_page_invalid_arguments_rejected(args: dict[str, Any]) -> None:
    """锚点：§10.1 参数非法抛 ToolRuntimeError INVALID_ARGS（page_id 缺失/空/非字符串）；§13.2。"""
    service = _FakeMemoryService()
    service.read_page_result = _make_wiki_page()
    tool = _tools_by_name(_box_with_service(service))["read_wiki_page"]

    error = _tool_error(tool, args, _tool_context())
    assert error.code == "INVALID_ARGS"
    assert service.read_page_calls == []


# ---------------------------------------------------------------------------
# C. save_memory 工具
# ---------------------------------------------------------------------------


def test_save_memory_default_scope_auto_title_output_and_render() -> None:
    """锚点：§10.3 save_memory 默认 scope=book、title 缺省取 content 前 24 字、输出映射与确认语；§13.2。"""
    service = _FakeMemoryService()
    page = _make_wiki_page(
        id="mem_explicit_001",
        scope="book",
        book_id="book-A",
        title="喜欢金庸早期作品",
        summary="喜欢金庸早期作品",
        body_markdown="喜欢金庸早期作品",
        origin="explicit",
        version=1,
    )
    service.explicit_save_result = (page, True)
    tool = _tools_by_name(_box_with_service(service))["save_memory"]
    args = {"content": "喜欢金庸早期作品"}

    result = tool.execute(args, _tool_context(book_id="book-A"))
    assert service.explicit_save_calls == [
        {
            "scope": "book",
            "book_id": "book-A",
            "title": "喜欢金庸早期作品",
            "summary": "喜欢金庸早期作品",
            "body_markdown": "喜欢金庸早期作品",
            "target_page_id": None,
        }
    ]
    assert result == {
        "pageId": "mem_explicit_001",
        "scope": "book",
        "bookId": "book-A",
        "title": "喜欢金庸早期作品",
        "version": 1,
        "created": True,
    }
    assert validate_schema_value(tool.output.schema, result) == ()

    rendered = _render_text(tool, args, result)
    assert "喜欢金庸早期作品" in rendered
    assert ("已保存" in rendered) or ("已更新" in rendered), rendered
    assert WRITE_CONFIRMATION in rendered
    _assert_scope_mentioned(rendered, "book")


def test_save_memory_trims_content_and_truncates_long_summary() -> None:
    """锚点：§10.3 summary 取 content.strip()，超过 120 字符截断加「…」，body_markdown=content.strip()，title 取前 24 字。"""
    service = _FakeMemoryService()
    page = _make_wiki_page(
        id="mem_explicit_002",
        scope="book",
        book_id="book-A",
        title="对话语气约定",
        summary="摘要",
        body_markdown="正文",
        origin="explicit",
        version=1,
    )
    service.explicit_save_result = (page, True)
    tool = _tools_by_name(_box_with_service(service))["save_memory"]
    context = _tool_context(book_id="book-A")

    tool.execute(
        {
            "content": "  读者希望对话少用感叹号  ",
            "title": "对话语气约定",
        },
        context,
    )
    long_content = "长" * 130
    tool.execute({"content": long_content}, context)

    assert service.explicit_save_calls == [
        {
            "scope": "book",
            "book_id": "book-A",
            "title": "对话语气约定",
            "summary": "读者希望对话少用感叹号",
            "body_markdown": "读者希望对话少用感叹号",
            "target_page_id": None,
        },
        {
            "scope": "book",
            "book_id": "book-A",
            "title": "长" * 24,
            "summary": "长" * 120 + "…",
            "body_markdown": "长" * 130,
            "target_page_id": None,
        },
    ]


def test_save_memory_user_scope_and_explicit_title_maps_update_result() -> None:
    """锚点：§10.3 save_memory 支持 scope=user（book_id=None）、title 透传、created=false 输出与确认语；§13.2。"""
    service = _FakeMemoryService()
    page = _make_wiki_page(
        id="mem_user_004",
        scope="user",
        book_id=None,
        title="跨书称呼约定",
        summary="以后聊天叫我老书虫就行",
        body_markdown="以后聊天叫我老书虫就行",
        origin="explicit",
        version=4,
    )
    service.explicit_save_result = (page, False)
    tool = _tools_by_name(_box_with_service(service))["save_memory"]
    args = {
        "content": "以后聊天叫我老书虫就行",
        "scope": "user",
        "title": "跨书称呼约定",
    }

    result = tool.execute(args, _tool_context(book_id="book-A"))
    assert service.explicit_save_calls == [
        {
            "scope": "user",
            "book_id": None,
            "title": "跨书称呼约定",
            "summary": "以后聊天叫我老书虫就行",
            "body_markdown": "以后聊天叫我老书虫就行",
            "target_page_id": None,
        }
    ]
    assert result == {
        "pageId": "mem_user_004",
        "scope": "user",
        "bookId": None,
        "title": "跨书称呼约定",
        "version": 4,
        "created": False,
    }
    assert validate_schema_value(tool.output.schema, result) == ()

    rendered = _render_text(tool, args, result)
    assert "跨书称呼约定" in rendered
    assert ("已保存" in rendered) or ("已更新" in rendered), rendered
    assert WRITE_CONFIRMATION in rendered
    _assert_scope_mentioned(rendered, "user")


def test_save_memory_book_scope_without_bound_book_rejected_without_write() -> None:
    """锚点：§10.3 scope=book 且当前会话未绑定 book_id 抛 INVALID_ARGS 且不调用写入；§13.2。"""
    service = _FakeMemoryService()
    service.explicit_save_result = (_make_wiki_page(scope="book", book_id="book-A"), True)
    tool = _tools_by_name(_box_with_service(service))["save_memory"]

    error = _tool_error(
        tool, {"content": "喜欢金庸早期作品"}, _tool_context(book_id=None)
    )
    assert error.code == "INVALID_ARGS"
    assert service.explicit_save_calls == []


def test_save_memory_title_longer_than_40_chars_rejected() -> None:
    """锚点：§10.3 title 超过 40 字符（B_TITLE_MAX_CHARS）抛 INVALID_ARGS 且不写入。"""
    service = _FakeMemoryService()
    tool = _tools_by_name(_box_with_service(service))["save_memory"]

    error = _tool_error(
        tool,
        {"content": "喜欢金庸早期作品", "title": "题" * 41},
        _tool_context(book_id="book-A"),
    )
    assert error.code == "INVALID_ARGS"
    assert service.explicit_save_calls == []


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"content": ""},
        {"content": "   "},
        {"content": 123},
        {"content": None},
    ],
)
def test_save_memory_content_must_be_non_empty_string(args: dict[str, Any]) -> None:
    """锚点：§10.3 content 必填非空字符串，非法抛 INVALID_ARGS 且不写入；§10.1。"""
    service = _FakeMemoryService()
    tool = _tools_by_name(_box_with_service(service))["save_memory"]

    error = _tool_error(tool, args, _tool_context(book_id="book-A"))
    assert error.code == "INVALID_ARGS"
    assert service.explicit_save_calls == []


def test_save_memory_invalid_scope_rejected() -> None:
    """锚点：§10.3 scope 仅允许 book/user，非法枚举抛 INVALID_ARGS 且不写入。"""
    service = _FakeMemoryService()
    tool = _tools_by_name(_box_with_service(service))["save_memory"]

    error = _tool_error(
        tool,
        {"content": "喜欢金庸早期作品", "scope": "global"},
        _tool_context(book_id="book-A"),
    )
    assert error.code == "INVALID_ARGS"
    assert service.explicit_save_calls == []


@pytest.mark.parametrize(
    ("error_kind", "expected_code"),
    [
        ("service", "MEMORY_UNAVAILABLE"),
        ("runtime", "MEMORY_UNAVAILABLE"),
        ("conflict", "MEMORY_CONFLICT"),
    ],
)
def test_save_memory_maps_conflict_and_storage_errors(
    error_kind: str, expected_code: str
) -> None:
    """锚点：§10.1/§10.3 存储异常→MEMORY_UNAVAILABLE、版本冲突→MEMORY_CONFLICT；§13.2。"""
    service = _FakeMemoryService()
    service.explicit_save_error = _backend_error(error_kind)
    tool = _tools_by_name(_box_with_service(service))["save_memory"]

    error = _tool_error(
        tool,
        {"content": "喜欢金庸早期作品"},
        _tool_context(book_id="book-A"),
    )
    assert error.code == expected_code
    assert str(error).strip() != ""


def test_save_memory_subagent_session_rejected() -> None:
    """锚点：§10.1 子代理会话保存长期记忆直接拒绝 INVALID_ARGS 且不写入；§13.2。"""
    service = _FakeMemoryService()
    tool = _tools_by_name(_box_with_service(service))["save_memory"]

    error = _tool_error(
        tool,
        {"content": "喜欢金庸早期作品"},
        _tool_context(book_id="book-A", origin="subagent"),
    )
    assert error.code == "INVALID_ARGS"
    assert service.explicit_save_calls == []


def test_save_memory_then_wiki_index_context_contains_new_title() -> None:
    """锚点：§10.3/§10.5 save_memory 写成功后同一 box.service 的目录快照立即包含新页标题；§13.2。"""
    service = _FakeMemoryService()
    box = _box_with_service(service)
    tools = _tools_by_name(box)
    context = _build_index_context(box)

    assert _render_wiki_context(context, session_id="sess-write") == ""

    result = tools["save_memory"].execute(
        {"content": "我喜欢历史考据"}, _tool_context(book_id="book-A")
    )
    assert result == {
        "pageId": "mem_fake_001",
        "scope": "book",
        "bookId": "book-A",
        "title": "我喜欢历史考据",
        "version": 1,
        "created": True,
    }
    assert len(service.pages) == 1

    rendered = _render_wiki_context(context, session_id="sess-write")
    assert rendered.strip() != ""
    assert "我喜欢历史考据" in rendered
    assert service.index_calls == [("book-A", None), ("book-A", None)]


# ---------------------------------------------------------------------------
# D. search_conversation 工具
# ---------------------------------------------------------------------------


def test_search_conversation_returns_hits_payload_and_render() -> None:
    """锚点：§10.4 search_conversation 输出 query/scope/bookId/count/vectorHits/bm25Hits/hits 与命中渲染；§13.2。"""
    service = _FakeMemoryService()
    hits = _sample_hits()
    service.search_result = _search_outcome(hits, vector_hits=3, bm25_hits=2)
    tool = _tools_by_name(_box_with_service(service))["search_conversation"]
    query = "周伯通 为什么离开大理"
    args = {"query": query}

    result = tool.execute(args, _tool_context(book_id="book-A"))
    assert service.search_calls == [
        {
            "query": query,
            "current_book_id": "book-A",
            "scope": "book",
            "limit": 5,
        }
    ]
    assert result == {
        "query": query,
        "scope": "book",
        "bookId": "book-A",
        "count": 2,
        "vectorHits": 3,
        "bm25Hits": 2,
        "hits": hits,
    }
    assert validate_schema_value(tool.output.schema, result) == ()

    rendered = _render_text(tool, args, result)
    assert "读者" in rendered
    assert "书友" in rendered
    assert "我上次说过不太喜欢郭靖的迂腐" in rendered
    assert "上次我们聊到郭靖的迂腐和责任感是一体两面" in rendered
    assert "0.9123" in rendered
    assert "0.5" in rendered


def test_search_conversation_empty_outcome_renders_zero_counts() -> None:
    """锚点：§10.4 未命中输出 count=0/hits=[] 且渲染明确「未检索到」与精确 0 计数，不给假数据；§13.2。"""
    service = _FakeMemoryService()
    service.search_result = _search_outcome([], vector_hits=0, bm25_hits=0)
    tool = _tools_by_name(_box_with_service(service))["search_conversation"]
    args = {"query": "林月如 结局"}

    result = tool.execute(args, _tool_context(book_id="book-A"))
    assert result == {
        "query": "林月如 结局",
        "scope": "book",
        "bookId": "book-A",
        "count": 0,
        "vectorHits": 0,
        "bm25Hits": 0,
        "hits": [],
    }
    assert validate_schema_value(tool.output.schema, result) == ()

    rendered = _render_text(tool, args, result)
    assert "未检索到" in rendered
    assert "向量命中 0" in rendered
    assert "关键词命中 0" in rendered


def test_search_conversation_passes_scope_and_limit_and_defaults() -> None:
    """锚点：§10.4 scope="all" 透传、limit 透传、缺省 scope="book"/limit=5；§13.2。"""
    service = _FakeMemoryService()
    hits = _sample_hits()
    service.search_result = _search_outcome(hits, vector_hits=4, bm25_hits=1)
    tool = _tools_by_name(_box_with_service(service))["search_conversation"]
    context = _tool_context(book_id="book-A")
    query = "周伯通 离开 大理"

    result_all = tool.execute(
        {"query": query, "scope": "all", "limit": 10}, context
    )
    result_default = tool.execute({"query": query}, context)

    assert service.search_calls == [
        {
            "query": query,
            "current_book_id": "book-A",
            "scope": "all",
            "limit": 10,
        },
        {
            "query": query,
            "current_book_id": "book-A",
            "scope": "book",
            "limit": 5,
        },
    ]
    assert result_all["scope"] == "all"
    assert result_all["bookId"] == "book-A"
    assert result_all["count"] == len(hits)
    assert result_all["vectorHits"] == 4
    assert result_all["bm25Hits"] == 1
    assert result_default["scope"] == "book"
    assert result_default["count"] == len(hits)


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"query": ""},
        {"query": "   "},
        {"query": 123},
        {"query": "周伯通", "scope": "user"},
        {"query": "周伯通", "limit": 0},
        {"query": "周伯通", "limit": 11},
        {"query": "周伯通", "limit": True},
        {"query": "周伯通", "limit": "5"},
    ],
)
def test_search_conversation_invalid_arguments_rejected(args: dict[str, Any]) -> None:
    """锚点：§10.4/§9.3.1 非法 query/scope/limit（含 bool、字符串）抛 INVALID_ARGS，不静默 clamp、不调服务。"""
    service = _FakeMemoryService()
    service.search_result = _search_outcome([], vector_hits=0, bm25_hits=0)
    tool = _tools_by_name(_box_with_service(service))["search_conversation"]

    error = _tool_error(tool, args, _tool_context(book_id="book-A"))
    assert error.code == "INVALID_ARGS"
    assert service.search_calls == []


@pytest.mark.parametrize("error_kind", ["service", "runtime"])
def test_search_conversation_backend_failure_is_unavailable_not_empty(
    error_kind: str,
) -> None:
    """锚点：§10.1/§10.4 存储或模型异常必须抛 ToolRuntimeError MEMORY_UNAVAILABLE，绝不返回空 hits；§13.2。"""
    service = _FakeMemoryService()
    service.search_error = _backend_error(error_kind)
    tool = _tools_by_name(_box_with_service(service))["search_conversation"]

    error = _tool_error(tool, {"query": "周伯通 离开 大理"}, _tool_context())
    assert error.code == "MEMORY_UNAVAILABLE"
    assert str(error).strip() != ""


def test_search_conversation_subagent_session_rejected() -> None:
    """锚点：§10.1 子代理会话拒绝 search_conversation，抛 INVALID_ARGS 且不调用检索；§13.2。"""
    service = _FakeMemoryService()
    service.search_result = _search_outcome([], vector_hits=0, bm25_hits=0)
    tool = _tools_by_name(_box_with_service(service))["search_conversation"]

    error = _tool_error(
        tool,
        {"query": "周伯通 离开 大理"},
        _tool_context(origin="subagent"),
    )
    assert error.code == "INVALID_ARGS"
    assert service.search_calls == []


# ---------------------------------------------------------------------------
# E. service is None 与 disabled 行为（工具与目录上下文）
# ---------------------------------------------------------------------------


def test_tools_report_memory_unavailable_when_enabled_service_missing() -> None:
    """锚点：§11.1 已启用但 box.service is None 时三个工具均抛 MEMORY_UNAVAILABLE，不返回空成功；§13.2。"""
    box = _make_box(_enabled_settings(), None)
    tools = _tools_by_name(box)
    context = _tool_context(book_id="book-A")
    calls = [
        ("read_wiki_page", {"page_id": "mem_page_001"}),
        ("save_memory", {"content": "喜欢金庸早期作品"}),
        ("search_conversation", {"query": "周伯通 离开 大理"}),
        ("search_wiki", {"query": "周伯通 离开 大理"}),
    ]
    for name, args in calls:
        error = _tool_error(tools[name], args, context)
        assert error.code == "MEMORY_UNAVAILABLE"
        assert str(error).strip() != ""


def test_tools_report_memory_disabled_when_settings_disabled() -> None:
    """锚点：§11.1 enabled=false 时工具抛 ToolRuntimeError("记忆功能未启用","MEMORY_UNAVAILABLE")；§13.2。"""
    box = _make_box(_disabled_settings(), None)
    tools = _tools_by_name(box)
    context = _tool_context(book_id="book-A")
    calls = [
        ("read_wiki_page", {"page_id": "mem_page_001"}),
        ("save_memory", {"content": "喜欢金庸早期作品"}),
        ("search_conversation", {"query": "周伯通 离开 大理"}),
        ("search_wiki", {"query": "周伯通 离开 大理"}),
    ]
    for name, args in calls:
        error = _tool_error(tools[name], args, context)
        assert error.code == "MEMORY_UNAVAILABLE"
        assert "未启用" in str(error)


def test_context_reports_read_failure_notice_when_enabled_service_missing() -> None:
    """锚点：§10.5/§11.1 enabled=true 且 box.service is None 时目录返回固定非空读取失败宣告文本；§13.2。"""
    box = _make_box(_enabled_settings(), None)
    context = _build_index_context(box)

    rendered = _render_wiki_context(context, session_id="sess-no-service")
    assert isinstance(rendered, str)
    assert rendered.strip() != ""
    assert "以本份为准" in rendered
    assert "长期记忆目录本次读取失败" in rendered


def test_context_returns_empty_when_memory_disabled() -> None:
    """锚点：§10.5/§11.1 enabled=false 时目录上下文返回空串（不污染提示词）；§13.2。"""
    box = _make_box(_disabled_settings(), None)
    context = _build_index_context(box)

    assert _render_wiki_context(context, session_id="sess-disabled") == ""


# ---------------------------------------------------------------------------
# F. 目录上下文 context.py
# ---------------------------------------------------------------------------


def test_wiki_index_prompt_context_metadata() -> None:
    """锚点：§10.5 PromptContext(name="memory-wiki-index", order=25, channel="wiki-index", interpolate=False, required=False)。"""
    context = _build_index_context(_box_with_service(_FakeMemoryService()))
    assert isinstance(context, PromptContext)
    assert context.name == "memory-wiki-index"
    assert context.order == 25
    assert context.interpolate is False
    assert context.channel == "wiki-index"
    assert context.required is False
    assert callable(context.text)


def test_wiki_index_context_returns_index_text_then_override_when_cleared() -> None:
    """锚点：§10.5 目录非空→原样返回；同一会话从有变无时返回固定「以本份为准」非空覆盖快照；§13.2。"""
    service = _FakeMemoryService()
    index_text = f"{INDEX_HEADER}\n<user_wiki_index><page>读者偏好</page></user_wiki_index>"
    service.index_text = index_text
    context = _build_index_context(_box_with_service(service))

    first = _render_wiki_context(context, session_id="sess-a")
    assert first.strip() == index_text.strip()

    service.index_text = ""
    second = _render_wiki_context(context, session_id="sess-a")
    assert second.strip() == CLEARED_INDEX_TEXT.strip()
    assert "读者偏好" not in second


def test_wiki_index_context_first_empty_is_per_session_empty() -> None:
    """锚点：§10.5 从未发出过快照的会话首次为空返回 ""；emitted_sessions 按 session 独立记录；§13.2。"""
    service = _FakeMemoryService()
    service.index_text = ""
    context = _build_index_context(_box_with_service(service))

    assert _render_wiki_context(context, session_id="sess-fresh") == ""

    service.index_text = "目录快照内容"
    assert _render_wiki_context(context, session_id="sess-snap").strip() == "目录快照内容"

    service.index_text = ""
    cleared = _render_wiki_context(context, session_id="sess-snap")
    assert cleared.strip() == CLEARED_INDEX_TEXT.strip()
    assert _render_wiki_context(context, session_id="sess-fresh") == ""


@pytest.mark.parametrize("error_kind", ["service", "runtime"])
def test_wiki_index_context_service_error_returns_override_notice(error_kind: str) -> None:
    """锚点：§10.5/§11.1 目录读取异常不抛出，返回固定非空失败宣告文本覆盖旧快照；§13.2。"""
    service = _FakeMemoryService()
    stale_text = "旧目录文本：不应出现在失败提示里"
    service.index_script = [stale_text, _backend_error(error_kind)]
    context = _build_index_context(_box_with_service(service))

    first = _render_wiki_context(context, session_id="sess-error")
    assert first.strip() == stale_text.strip()

    second = _render_wiki_context(context, session_id="sess-error")
    assert isinstance(second, str)
    assert second.strip() != ""
    assert "以本份为准" in second
    assert "长期记忆目录本次读取失败" in second
    assert stale_text not in second


def test_wiki_index_context_subagent_session_returns_empty() -> None:
    """锚点：§10.5 origin=="subagent" 的会话目录上下文返回空串；§13.2。"""
    service = _FakeMemoryService()
    service.index_text = "目录文本"
    context = _build_index_context(_box_with_service(service))

    assert (
        _render_wiki_context(context, session_id="sess-child", origin="subagent") == ""
    )


def test_wiki_index_context_passes_resolved_book_title() -> None:
    """锚点：§10.5 book_title_resolver 解析 bookId→书名并传入 render_index；§13.2。"""
    service = _FakeMemoryService()
    service.index_text = "目录文本"
    context = _build_index_context(
        _box_with_service(service),
        book_title_resolver=lambda book_id: "射雕英雄传" if book_id == "book-A" else None,
    )

    rendered = _render_wiki_context(context, session_id="sess-title", book_id="book-A")
    assert rendered.strip() == "目录文本"
    assert service.index_calls == [("book-A", "射雕英雄传")]


@pytest.mark.parametrize("mode", ["none", "runtime", "novel_error"])
def test_wiki_index_context_book_title_resolver_fallbacks_to_book_id(mode: str) -> None:
    """锚点：§10.5/§11.1 book_title_resolver 失败或返回 None 时书名回退为 book_id 字符串；§13.2。"""

    def resolver(book_id: str) -> str | None:
        if mode == "none":
            return None
        if mode == "runtime":
            raise RuntimeError("书库读取失败")
        from bookfriend.novel.errors import NovelError

        raise NovelError("BOOK_NOT_FOUND", "书不存在")

    service = _FakeMemoryService()
    service.index_text = "目录文本"
    context = _build_index_context(
        _box_with_service(service), book_title_resolver=resolver
    )

    rendered = _render_wiki_context(context, session_id="sess-fallback", book_id="book-A")
    assert rendered.strip() == "目录文本"
    assert service.index_calls == [("book-A", "book-A")]


# ---------------------------------------------------------------------------
# G. HTTP 接口 http.py
# ---------------------------------------------------------------------------


def test_http_disabled_status_ok_and_other_endpoints_unavailable() -> None:
    """锚点：§10.6/§11.1 disabled 时 /status 200 enabled=false，其余端点 503 MEMORY_UNAVAILABLE 统一信封；§13.2。"""
    box = _make_box(_disabled_settings(), None)
    with _memory_client(box) as client:
        status_resp = client.get("/api/memory/status")
        assert status_resp.status_code == 200
        status_body = status_resp.json()
        assert isinstance(status_body, dict)
        assert status_body.get("enabled") is False

        _assert_error_envelope(
            client.get("/api/memory/pages"),
            status=503,
            code="MEMORY_UNAVAILABLE",
            retryable=True,
        )
        _assert_error_envelope(
            client.get("/api/memory/pages/mem_001"),
            status=503,
            code="MEMORY_UNAVAILABLE",
            retryable=True,
        )
        _assert_error_envelope(
            client.post("/api/memory/extract", json={}),
            status=503,
            code="MEMORY_UNAVAILABLE",
            retryable=True,
        )
        _assert_error_envelope(
            client.post("/api/memory/vectorize"),
            status=503,
            code="MEMORY_UNAVAILABLE",
            retryable=True,
        )
        _assert_error_envelope(
            client.post("/api/memory/review"),
            status=503,
            code="MEMORY_UNAVAILABLE",
            retryable=True,
        )


def test_http_enabled_without_service_returns_unavailable_envelope() -> None:
    """锚点：§11.1 enabled=true 但 box.service is None 时 HTTP 全部端点（含 /status）503 MEMORY_UNAVAILABLE 统一信封。"""
    box = _make_box(_enabled_settings(), None)
    with _memory_client(box) as client:
        _assert_error_envelope(
            client.get("/api/memory/status"),
            status=503,
            code="MEMORY_UNAVAILABLE",
            retryable=True,
        )
        _assert_error_envelope(
            client.get("/api/memory/pages"),
            status=503,
            code="MEMORY_UNAVAILABLE",
            retryable=True,
        )
        _assert_error_envelope(
            client.get("/api/memory/pages/mem_001"),
            status=503,
            code="MEMORY_UNAVAILABLE",
            retryable=True,
        )
        _assert_error_envelope(
            client.post("/api/memory/extract", json={}),
            status=503,
            code="MEMORY_UNAVAILABLE",
            retryable=True,
        )
        _assert_error_envelope(
            client.post("/api/memory/vectorize"),
            status=503,
            code="MEMORY_UNAVAILABLE",
            retryable=True,
        )
        _assert_error_envelope(
            client.post("/api/memory/review"),
            status=503,
            code="MEMORY_UNAVAILABLE",
            retryable=True,
        )


def test_http_status_returns_service_payload_when_enabled() -> None:
    """锚点：§10.6 GET /api/memory/status enabled+fake service 200 且字段齐全（严格按字面量 payload 返回）；§13.2。"""
    service = _FakeMemoryService()
    payload = _status_payload_literal()
    service.status_result = payload
    box = _box_with_service(service)
    with _memory_client(box) as client:
        resp = client.get("/api/memory/status")
        assert resp.status_code == 200
        body = resp.json()
        assert service.status_calls == 1
        assert body == payload
        assert body["enabled"] is True


def test_http_pages_valid_query_passes_through_to_service() -> None:
    """锚点：§10.6 GET /api/memory/pages 合法 query 透传 pages_payload 并返回其 dict；§13.2。"""
    service = _FakeMemoryService()
    payload = _pages_payload_literal()
    service.pages_payload_result = payload
    box = _box_with_service(service)
    with _memory_client(box) as client:
        resp = client.get(
            "/api/memory/pages", params={"scope": "user", "status": "active", "limit": 10, "offset": 0}
        )
        assert resp.status_code == 200
        assert resp.json() == payload
    assert service.pages_payload_calls == [
        {"scope": "user", "status": "active", "limit": 10, "offset": 0}
    ]


def test_http_pages_default_pagination() -> None:
    """锚点：§10.6 GET /api/memory/pages 默认分页 limit=50、offset=0，scope/status 缺省不限定；§13.2。"""
    service = _FakeMemoryService()
    service.pages_payload_result = {"pages": [], "total": 0, "limit": 50, "offset": 0}
    box = _box_with_service(service)
    with _memory_client(box) as client:
        resp = client.get("/api/memory/pages")
        assert resp.status_code == 200
        assert resp.json() == {"pages": [], "total": 0, "limit": 50, "offset": 0}
    assert service.pages_payload_calls == [
        {"scope": None, "status": None, "limit": 50, "offset": 0}
    ]


@pytest.mark.parametrize(
    "query",
    [
        "scope=other",
        "status=bad",
        "limit=0",
        "limit=201",
        "offset=-1",
    ],
)
def test_http_pages_invalid_query_rejected_without_service_call(query: str) -> None:
    """锚点：§10.6/§12 非法 scope/status/limit/offset 返回 400 MEMORY_INVALID_INPUT（retryable=false）且不调用服务。"""
    service = _FakeMemoryService()
    box = _box_with_service(service)
    with _memory_client(box) as client:
        resp = client.get(f"/api/memory/pages?{query}")
        _assert_error_envelope(
            resp, status=400, code="MEMORY_INVALID_INPUT", retryable=False
        )
    assert service.pages_payload_calls == []


def test_http_page_detail_returns_payload_and_not_found_404() -> None:
    """锚点：§10.6 GET /api/memory/pages/{page_id} 200 返回页+修订；不存在/跨书 404 MEMORY_PAGE_NOT_FOUND；§12；§13.2。"""
    from bookfriend.novel_app.memory.repo import MemoryPageNotFoundError

    service = _FakeMemoryService()
    payload = _page_payload_literal()
    service.page_payload_result = payload
    box = _box_with_service(service)
    with _memory_client(box) as client:
        ok = client.get("/api/memory/pages/mem_001")
        assert ok.status_code == 200
        assert ok.json() == payload

        service.page_payload_error = MemoryPageNotFoundError("记忆页不存在")
        missing = client.get("/api/memory/pages/mem_missing")
        _assert_error_envelope(
            missing, status=404, code="MEMORY_PAGE_NOT_FOUND", retryable=False
        )
    assert service.page_payload_calls == ["mem_001", "mem_missing"]


@pytest.mark.parametrize("error_kind", ["service", "runtime"])
def test_http_page_detail_backend_failure_returns_503_envelope(error_kind: str) -> None:
    """锚点：§10.6/§12 页详情存储异常返回 503 MEMORY_UNAVAILABLE（retryable=true），不返回空对象；§13.2。"""
    service = _FakeMemoryService()
    service.page_payload_error = _backend_error(error_kind)
    box = _box_with_service(service)
    with _memory_client(box) as client:
        resp = client.get("/api/memory/pages/mem_001")
        _assert_error_envelope(
            resp, status=503, code="MEMORY_UNAVAILABLE", retryable=True
        )
        body = resp.json()
        assert "revisions" not in body and "id" not in body


def test_http_extract_accepts_optional_body_and_returns_202() -> None:
    """锚点：§10.6/§8.3 POST /api/memory/extract 可选 body，202 固定 accepted+message 并触发 trigger_extract；§13.2。"""
    service = _FakeMemoryService()
    box = _box_with_service(service)
    expected = {
        "accepted": True,
        "message": "已触发后台记忆整理，可通过 /api/memory/status 查看进度",
    }
    with _memory_client(box) as client:
        no_body = client.post("/api/memory/extract")
        assert no_body.status_code == 202
        assert no_body.json() == expected

        empty_body = client.post("/api/memory/extract", json={})
        assert empty_body.status_code == 202
        assert empty_body.json() == expected

        with_book = client.post("/api/memory/extract", json={"book_id": "book-A"})
        assert with_book.status_code == 202
        assert with_book.json() == expected
    assert service.trigger_extract_calls == [None, None, "book-A"]


@pytest.mark.parametrize("body", [{"book_id": 123}, {"book_id": ["book-A"]}])
def test_http_extract_invalid_body_returns_400_invalid_input(body: dict[str, Any]) -> None:
    """锚点：§10.6/§12/§13.2 POST /api/memory/extract 非法 body（book_id 非字符串）400 MEMORY_INVALID_INPUT 且不触发。"""
    service = _FakeMemoryService()
    box = _box_with_service(service)
    with _memory_client(box) as client:
        resp = client.post("/api/memory/extract", json=body)
        _assert_error_envelope(
            resp, status=400, code="MEMORY_INVALID_INPUT", retryable=False
        )
    assert service.trigger_extract_calls == []


def test_http_vectorize_returns_202_and_triggers_service() -> None:
    """锚点：§10.6 POST /api/memory/vectorize 返回 202 {"accepted": true} 并调用 trigger_vectorize；§13.2。"""
    service = _FakeMemoryService()
    box = _box_with_service(service)
    with _memory_client(box) as client:
        resp = client.post("/api/memory/vectorize")
        assert resp.status_code == 202
        assert resp.json() == {"accepted": True}
    assert service.trigger_vectorize_calls == 1


# ---------------------------------------------------------------------------
# H. build_memory_components 与 lifecycle 装配
# ---------------------------------------------------------------------------


def test_build_memory_components_disabled_wires_domain_router_lifecycle(
    tmp_path: Path,
) -> None:
    """锚点：§11.1/§3.2 build_memory_components 返回 MemoryComponents(domain/router/lifecycle) 且 disabled 不碰 PG/模型；§13.2。"""
    from bookfriend.novel_app.memory import build_memory_components
    from bookfriend.novel_app.memory.lifecycle import (
        build_memory_components as lifecycle_build,
    )

    assert build_memory_components is lifecycle_build

    components = build_memory_components(
        _disabled_settings(), library=None, data_dir=tmp_path
    )
    domain = components.domain
    assert domain.id == "novel-memory"
    assert domain.name == "记忆"
    assert domain.order == 15
    assert domain.tool_names() == (
        "read_wiki_page",
        "save_memory",
        "search_conversation",
        "search_wiki",
    )
    assert len(domain.prompt_contexts) == 1
    index_context = domain.prompt_contexts[0]
    assert isinstance(index_context, PromptContext)
    assert index_context.name == "memory-wiki-index"
    assert index_context.order == 25
    assert index_context.channel == "wiki-index"

    router = components.router
    assert router.prefix == "/api/memory"
    routes = {
        route.path: set(getattr(route, "methods", ()) or ())
        for route in router.routes
    }
    assert set(routes) == {
        "/api/memory/status",
        "/api/memory/pages",
        "/api/memory/pages/{page_id}",
        "/api/memory/extract",
        "/api/memory/vectorize",
        "/api/memory/review",
    }
    assert "GET" in routes["/api/memory/status"]
    assert "GET" in routes["/api/memory/pages"]
    assert "GET" in routes["/api/memory/pages/{page_id}"]
    assert "POST" in routes["/api/memory/extract"]
    assert "POST" in routes["/api/memory/vectorize"]
    assert "POST" in routes["/api/memory/review"]

    lifecycle = components.lifecycle
    assert callable(getattr(lifecycle, "attach", None))
    assert callable(getattr(lifecycle, "close", None))
    lifecycle.close()


def test_disabled_lifecycle_attach_clears_service_and_tools_report_disabled() -> None:
    """锚点：§11.1 disabled 时 MemoryFeatureLifecycle.attach 置 box.service=None、不连 PG/模型，工具报「未启用」；§13.2。"""
    from bookfriend.novel_app.memory.lifecycle import MemoryFeatureLifecycle

    settings = _disabled_settings()
    box = _make_box(settings, _FakeMemoryService())
    lifecycle = MemoryFeatureLifecycle(
        settings,
        box=box,
        llm=None,
        route_plan=None,
        persistence=None,
        library=None,
    )
    runtime = SimpleNamespace(llm=None, route_plan=None, persistence=None, library=None)
    lifecycle.attach(runtime)
    assert box.service is None

    tools = _tools_by_name(box)
    context = _tool_context(book_id="book-A")
    for name, args in (
        ("read_wiki_page", {"page_id": "mem_page_001"}),
        ("save_memory", {"content": "喜欢金庸早期作品"}),
        ("search_conversation", {"query": "周伯通 离开 大理"}),
        ("search_wiki", {"query": "周伯通 离开 大理"}),
    ):
        error = _tool_error(tools[name], args, context)
        assert error.code == "MEMORY_UNAVAILABLE"
        assert "未启用" in str(error)
    lifecycle.close()


def test_build_memory_components_disabled_black_box_tools_context_and_router(
    tmp_path: Path,
) -> None:
    """锚点：§11.1–§11.2 装配黑盒：disabled components 的 domain 工具/目录与 router 均显式 unavailable/enabled=false；§13.2。"""
    from bookfriend.novel_app.memory.lifecycle import build_memory_components

    components = build_memory_components(
        _disabled_settings(), library=None, data_dir=tmp_path
    )
    runtime = SimpleNamespace(llm=None, route_plan=None, persistence=None, library=None)
    components.lifecycle.attach(runtime)

    tools = {tool.name: tool for tool in components.domain.tools}
    context = _tool_context(book_id="book-A")
    for name, args in (
        ("read_wiki_page", {"page_id": "mem_page_001"}),
        ("save_memory", {"content": "喜欢金庸早期作品"}),
        ("search_conversation", {"query": "周伯通 离开 大理"}),
        ("search_wiki", {"query": "周伯通 离开 大理"}),
    ):
        error = _tool_error(tools[name], args, context)
        assert error.code == "MEMORY_UNAVAILABLE"
        assert "未启用" in str(error)

    index_context = components.domain.prompt_contexts[0]
    assert _render_wiki_context(index_context, session_id="sess-component") == ""

    client = _client_for_router(components.router)
    with client:
        status_resp = client.get("/api/memory/status")
        assert status_resp.status_code == 200
        assert status_resp.json().get("enabled") is False

        _assert_error_envelope(
            client.get("/api/memory/pages"),
            status=503,
            code="MEMORY_UNAVAILABLE",
            retryable=True,
        )
        _assert_error_envelope(
            client.post("/api/memory/extract", json={}),
            status=503,
            code="MEMORY_UNAVAILABLE",
            retryable=True,
        )
        _assert_error_envelope(
            client.post("/api/memory/review"),
            status=503,
            code="MEMORY_UNAVAILABLE",
            retryable=True,
        )
    components.lifecycle.close()
