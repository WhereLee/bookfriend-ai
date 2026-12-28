"""A 侧记忆工具（Spec v2 §10.1–§10.4 / V3 §5.3）。

四个工具闭包只捕获可变的 ``MemoryRuntimeBox``，不在构建时固化 service；
每次调用都重新检查 ``box.settings.enabled`` 与 ``box.service``，让
``FeatureLifecycle.attach`` 晚于 domain mount 的时序下仍能显式报告未启用/未就绪。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Callable, TypeVar

import psycopg

from bookfriend.harness.llm import TextBlock
from bookfriend.harness.tools import (
    INVALID_ARGS,
    GenericCallView,
    ToolDefinition,
    ToolOutput,
    ToolRuntimeError,
)

from . import constants
from .repo import (
    MemoryInvalidInputError,
    MemoryPageNotFoundError,
    MemoryRepoConflictError,
    MemoryServiceError,
)

if TYPE_CHECKING:  # pragma: no cover - 仅供类型检查，避免与 lifecycle 循环导入
    from .lifecycle import MemoryRuntimeBox

log = logging.getLogger(__name__)

_T = TypeVar("_T")

_BOOK_METADATA_KEY = "bookId"
_SUBAGENT_ORIGIN = "subagent"

_READ_REMINDER = (
    "以上是读者历史偏好/看法，若与读者本轮原话冲突以本轮原话为准；"
    "小说情节事实请以原著为准"
)
_WRITE_CONFIRMATION = "后续自动整理不会改动它"

_DISABLED_MESSAGE = "记忆功能未启用"
_NOT_READY_MESSAGE = "记忆服务尚未就绪，请稍后重试"
_SUBAGENT_MESSAGE = "记忆功能不支持子代理会话"
_PAGE_NOT_FOUND_MESSAGE = "未找到该记忆页，或该页不属于当前作用域/已失效"
_CONFLICT_MESSAGE = "记忆页已被其他操作更新，请重新读取后再试"
_UNAVAILABLE_MESSAGE = "记忆服务暂时读取失败，请稍后重试或先用 read_chapter 查原著"
_BOOK_REQUIRED_MESSAGE = (
    "当前会话未绑定小说，无法保存本书记忆，请改用 scope='user' 或先绑定小说"
)

_READ_WIKI_PAGE_DESCRIPTION = (
    "读取一条长期记忆 wiki 页的完整正文。长期记忆分两类：user（这位读者跨书通用的"
    "阅读偏好、口味与约定）与 book（对当前这本书的人物看法、心结、理解或本书专属约定）。"
    "当上下文尾部的记忆目录中有与当前话题相关的条目时调用；它不是小说原著设定，"
    "讨论原著事实仍需用 read_chapter/search_text 核对。"
)

_SAVE_MEMORY_DESCRIPTION = (
    "当读者明确要求“记住……”“以后都按……来”“把这点记下来”时，把这条长期有效的偏好、"
    "看法或约定写入长期记忆页（wiki），立即生效。仅写读者侧信息，不要把小说情节原文或"
    "角色百科当记忆写入。若只是读者随口聊到的观点、未明确要求记住，不用本工具"
    "（后台会自动整理到本书记忆）。"
)

_SEARCH_CONVERSATION_DESCRIPTION = (
    "在历史对话原话中做混合检索（向量语义 + 关键词 BM25 + 重排），找回读者或书友过去"
    "具体说过的原话片段。用途：读者提到“我之前说过”“上次聊过”“你还记得吗”等回忆诉求，"
    "或第二层 wiki 目录里没有找到相关记忆但需核对原话细节时。query 请补全代词和省略"
    "（例如把“上次说的那个缺点”写成“周伯通 大理 缺点”或完整问题），不要只传单个代词。"
    "平时不需要每轮调用；结果来自历史对话，不是小说原文依据，引用小说情节仍须用原著工具核实。"
)

_SEARCH_WIKI_DESCRIPTION = (
    "按主题检索长期记忆 wiki 页（向量语义 + 关键词 BM25 + 重排），适用于记忆目录没有列出"
    "相关条目、目录条目太多、或想按主题找读者偏好与本书观点时。默认 scope='context' 同时"
    "检索跨书通用 user 页与当前书 book 页，不检索其他书的 book 页；scope='user' 只检索跨书"
    "通用偏好。结果是记忆摘要与片段，不是原著证据，小说情节事实仍须用 read_chapter/"
    "search_text 等原著工具核实；需要全文时再用 read_wiki_page 读取。"
)

_NULLABLE_STRING: Mapping[str, Any] = {
    "oneOf": [{"type": "string"}, {"type": "null"}]
}
_NULLABLE_NUMBER: Mapping[str, Any] = {
    "oneOf": [{"type": "number"}, {"type": "null"}]
}


# ---------------------------------------------------------------------------
# 会话上下文辅助
# ---------------------------------------------------------------------------


def _session_from_context(context: Any) -> Any:
    agent = getattr(context, "agent", None)
    return getattr(agent, "session", None)


def _header_from_context(context: Any) -> Any:
    return getattr(_session_from_context(context), "header", None)


def _bound_book_id(context: Any) -> str | None:
    header = _header_from_context(context)
    metadata = getattr(header, "metadata", None)
    if not isinstance(metadata, Mapping):
        return None
    value = metadata.get(_BOOK_METADATA_KEY)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _session_origin(context: Any) -> Any:
    return getattr(_header_from_context(context), "origin", None)


def _session_id(context: Any) -> str | None:
    value = getattr(_session_from_context(context), "id", None)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _reject_subagent(context: Any) -> None:
    if _session_origin(context) == _SUBAGENT_ORIGIN:
        raise ToolRuntimeError(_SUBAGENT_MESSAGE, INVALID_ARGS)


# ---------------------------------------------------------------------------
# 服务可用性与异常转换
# ---------------------------------------------------------------------------


def _require_service(box: "MemoryRuntimeBox") -> Any:
    if box.settings.enabled is False:
        raise ToolRuntimeError(_DISABLED_MESSAGE, "MEMORY_UNAVAILABLE")
    service = box.service
    if service is None:
        raise ToolRuntimeError(
            _NOT_READY_MESSAGE, "MEMORY_UNAVAILABLE", name="MemoryServiceError"
        )
    return service


def _call_service(call: Callable[[], _T]) -> _T:
    """调用门面并严格转换异常：不把存储/模型故障伪装成空成功。"""
    try:
        return call()
    except MemoryPageNotFoundError as exc:
        raise ToolRuntimeError(
            _PAGE_NOT_FOUND_MESSAGE, "MEMORY_PAGE_NOT_FOUND", name="MemoryServiceError"
        ) from exc
    except MemoryRepoConflictError as exc:
        raise ToolRuntimeError(
            _CONFLICT_MESSAGE, "MEMORY_CONFLICT", name="MemoryServiceError"
        ) from exc
    except MemoryInvalidInputError as exc:
        raise ToolRuntimeError(
            exc.message, INVALID_ARGS, name="MemoryServiceError"
        ) from exc
    except (MemoryServiceError, psycopg.Error, RuntimeError, ValueError, OSError) as exc:
        log.warning("memory tool service call failed: %s", type(exc).__name__)
        raise ToolRuntimeError(
            _UNAVAILABLE_MESSAGE, "MEMORY_UNAVAILABLE", name="MemoryServiceError"
        ) from exc
    except Exception as exc:  # 模型推理/连接等未知异常同样显式 unavailable
        log.warning("memory tool service call failed: %s", type(exc).__name__)
        raise ToolRuntimeError(
            _UNAVAILABLE_MESSAGE, "MEMORY_UNAVAILABLE", name="MemoryServiceError"
        ) from exc


# ---------------------------------------------------------------------------
# 参数校验辅助
# ---------------------------------------------------------------------------


def _require_nonempty_text(args: Mapping[str, Any], name: str) -> str:
    raw = args.get(name)
    if not isinstance(raw, str) or not raw.strip():
        raise ToolRuntimeError(f"参数 {name} 必须是非空字符串", INVALID_ARGS)
    return raw.strip()


def _call_view(title: str, kind: str) -> Callable[[Mapping[str, Any]], GenericCallView]:
    def present(args: Mapping[str, Any]) -> GenericCallView:
        return GenericCallView(title=title, kind=kind, raw_input=dict(args))

    return present


# ---------------------------------------------------------------------------
# 工具 1：read_wiki_page
# ---------------------------------------------------------------------------


_READ_WIKI_PAGE_PARAMETERS: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "page_id": {
            "type": "string",
            "description": "记忆目录方括号中的 page_id，例如 mem_... 或目录列出的 id。",
        },
    },
    "required": ["page_id"],
}

_EVIDENCE_ITEM_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "messageId": {"type": "integer"},
        "quote": {"type": "string"},
        "createdAtMs": {"type": "integer"},
    },
    "required": ["messageId", "quote", "createdAtMs"],
}

_READ_WIKI_PAGE_OUTPUT_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "id": {"type": "string"},
        "scope": {"type": "string"},
        "bookId": dict(_NULLABLE_STRING),
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "bodyMarkdown": {"type": "string"},
        "origin": {"type": "string"},
        "version": {"type": "integer"},
        "updatedAtMs": {"type": "integer"},
        "evidence": {"type": "array", "items": _EVIDENCE_ITEM_SCHEMA},
    },
    "required": [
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
    ],
}


def _render_read_wiki_page(
    _args: Mapping[str, Any], value: Any
) -> tuple[TextBlock, ...]:
    origin_marker = (
        "用户明确要求记住" if value["origin"] == "explicit" else "自动整理"
    )
    if value["scope"] == "user":
        scope_label = "跨书通用"
    else:
        scope_label = "当前书"
    lines = [
        f"记忆页《{value['title']}》（{scope_label}，scope={value['scope']}；"
        f"来源：{origin_marker}；版本 v{value['version']}）"
    ]
    if value["summary"]:
        lines.append(f"摘要：{value['summary']}")
    lines.append("")
    lines.append(value["bodyMarkdown"])
    evidence = value.get("evidence") or []
    if evidence:
        lines.append("")
        lines.append("依据原话：")
        for item in evidence:
            lines.append(f"- {item['quote']}")
    lines.append("")
    lines.append(_READ_REMINDER)
    return (TextBlock("\n".join(lines)),)


def _build_read_wiki_page(box: "MemoryRuntimeBox") -> ToolDefinition:
    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _reject_subagent(context)
        page_id = _require_nonempty_text(args, "page_id")
        service = _require_service(box)
        book_id = _bound_book_id(context)
        page = _call_service(
            lambda: service.read_page(page_id, current_book_id=book_id)
        )
        raw_evidence = _call_service(
            lambda: service.read_page_evidence(page_id, version=page.version)
        )
        evidence = [
            {
                "messageId": item.message_id,
                "quote": item.quote,
                "createdAtMs": item.created_at_ms,
            }
            for item in raw_evidence
        ]
        return {
            "id": page.id,
            "scope": page.scope,
            "bookId": page.book_id,
            "title": page.title,
            "summary": page.summary,
            "bodyMarkdown": page.body_markdown,
            "origin": page.origin,
            "version": page.version,
            "updatedAtMs": page.updated_at_ms,
            "evidence": evidence,
        }

    return ToolDefinition(
        name="read_wiki_page",
        description=_READ_WIKI_PAGE_DESCRIPTION,
        parameters=_READ_WIKI_PAGE_PARAMETERS,
        output=ToolOutput(
            schema=_READ_WIKI_PAGE_OUTPUT_SCHEMA,
            render=_render_read_wiki_page,
        ),
        execute=execute,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("读取记忆页", "read"),
        read_only=True,
        idempotent=True,
    )


# ---------------------------------------------------------------------------
# 工具 2：save_memory
# ---------------------------------------------------------------------------


_SAVE_MEMORY_PARAMETERS: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "content": {
            "type": "string",
            "description": (
                "要长期记住的读者信息，整理成自包含、指代明确的自然陈述"
                "（不要带“读者说/你”指代不清的词）。"
            ),
        },
        "scope": {
            "type": "string",
            "enum": ["book", "user"],
            "description": (
                "book 表示只针对当前这本书（默认）；"
                "user 表示读者明确表示跨书通用/一贯的偏好。"
            ),
        },
        "title": {
            "type": "string",
            "description": (
                f"简短主题名（不超过 {constants.B_TITLE_MAX_CHARS} 字）；"
                f"省略时后端取 content 前 {constants.SAVE_MEMORY_AUTO_TITLE_CHARS} 字。"
            ),
        },
    },
    "required": ["content"],
}

_SAVE_MEMORY_OUTPUT_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "pageId": {"type": "string"},
        "scope": {"type": "string"},
        "bookId": dict(_NULLABLE_STRING),
        "title": {"type": "string"},
        "version": {"type": "integer"},
        "created": {"type": "boolean"},
    },
    "required": ["pageId", "scope", "bookId", "title", "version", "created"],
}


def _summary_from_content(content: str) -> str:
    if len(content) > constants.B_SUMMARY_MAX_CHARS:
        return content[: constants.B_SUMMARY_MAX_CHARS] + "…"
    return content


def _render_save_memory(
    _args: Mapping[str, Any], value: Any
) -> tuple[TextBlock, ...]:
    action = "已保存" if value["created"] else "已更新"
    if value["scope"] == "user":
        scope_label = "跨书通用"
    else:
        scope_label = "当前书"
    return (
        TextBlock(
            f"{action}记忆页《{value['title']}》（{scope_label}，"
            f"scope={value['scope']}，版本 v{value['version']}）。"
            f"{_WRITE_CONFIRMATION}。"
        ),
    )


def _build_save_memory(box: "MemoryRuntimeBox") -> ToolDefinition:
    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _reject_subagent(context)
        content = _require_nonempty_text(args, "content")

        scope_raw = args.get("scope")
        if scope_raw is None:
            scope = "book"
        elif isinstance(scope_raw, str) and scope_raw in ("book", "user"):
            scope = scope_raw
        else:
            raise ToolRuntimeError(
                "参数 scope 只能是 book 或 user", INVALID_ARGS
            )

        title_raw = args.get("title")
        explicit_title: str | None = None
        if title_raw is not None:
            if not isinstance(title_raw, str):
                raise ToolRuntimeError("参数 title 必须是字符串", INVALID_ARGS)
            cleaned_title = title_raw.strip()
            if cleaned_title:
                if len(cleaned_title) > constants.B_TITLE_MAX_CHARS:
                    raise ToolRuntimeError(
                        f"参数 title 不能超过 {constants.B_TITLE_MAX_CHARS} 个字符",
                        INVALID_ARGS,
                    )
                explicit_title = cleaned_title

        bound_book_id = _bound_book_id(context)
        if scope == "book":
            if bound_book_id is None:
                raise ToolRuntimeError(_BOOK_REQUIRED_MESSAGE, INVALID_ARGS)
            book_id: str | None = bound_book_id
        else:
            book_id = None

        title = explicit_title or content[: constants.SAVE_MEMORY_AUTO_TITLE_CHARS]
        summary = _summary_from_content(content)
        body_markdown = content

        service = _require_service(box)
        page, created = _call_service(
            lambda: service.explicit_save(
                scope=scope,
                book_id=book_id,
                title=title,
                summary=summary,
                body_markdown=body_markdown,
                target_page_id=None,
            )
        )
        return {
            "pageId": page.id,
            "scope": page.scope,
            "bookId": page.book_id,
            "title": page.title,
            "version": page.version,
            "created": bool(created),
        }

    return ToolDefinition(
        name="save_memory",
        description=_SAVE_MEMORY_DESCRIPTION,
        parameters=_SAVE_MEMORY_PARAMETERS,
        output=ToolOutput(
            schema=_SAVE_MEMORY_OUTPUT_SCHEMA,
            render=_render_save_memory,
        ),
        execute=execute,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("写入长期记忆", "edit"),
        read_only=False,
        idempotent=False,
        destructive=False,
        requires_approval=False,
    )


# ---------------------------------------------------------------------------
# 工具 3：search_conversation
# ---------------------------------------------------------------------------


_SEARCH_CONVERSATION_PARAMETERS: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "query": {
            "type": "string",
            "description": "要回忆的主题或完整问题（不能为空，补全代词和省略）。",
        },
        "scope": {
            "type": "string",
            "enum": ["book", "all"],
            "description": (
                "book 只搜当前这本书的对话（默认）；"
                "all 仅在读者明确要求跨书回忆时传入。"
            ),
        },
        "limit": {
            "type": "integer",
            "description": (
                f"最多返回多少条命中（默认 {constants.RAG_FINAL_LIMIT_DEFAULT}，"
                f"范围 1..{constants.RAG_FINAL_LIMIT_MAX}）。"
            ),
        },
    },
    "required": ["query"],
}

_HIT_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "messageId": {"type": "integer"},
        "role": {"type": "string"},
        "speaker": {"type": "string"},
        "bookId": dict(_NULLABLE_STRING),
        "sessionId": {"type": "string"},
        "createdAtMs": {"type": "integer"},
        "rerankScore": {"type": "number"},
        "similarity": dict(_NULLABLE_NUMBER),
        "text": {"type": "string"},
        "truncated": {"type": "boolean"},
    },
    "required": [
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
    ],
}

_SEARCH_CONVERSATION_OUTPUT_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "query": {"type": "string"},
        "scope": {"type": "string"},
        "bookId": dict(_NULLABLE_STRING),
        "count": {"type": "integer"},
        "vectorHits": {"type": "integer"},
        "bm25Hits": {"type": "integer"},
        "hits": {"type": "array", "items": _HIT_SCHEMA},
    },
    "required": [
        "query",
        "scope",
        "bookId",
        "count",
        "vectorHits",
        "bm25Hits",
        "hits",
    ],
}


def _render_search_conversation(
    _args: Mapping[str, Any], value: Any
) -> tuple[TextBlock, ...]:
    scope_name = "当前书范围" if value["scope"] == "book" else "全部对话范围"
    vector_hits = value["vectorHits"]
    bm25_hits = value["bm25Hits"]
    lines = [
        f"在{scope_name}内检索“{value['query']}”：共 {value['count']} 条"
        f"（向量命中 {vector_hits} / 关键词命中 {bm25_hits}）。"
    ]
    hits = value["hits"]
    if not hits:
        lines.append(
            f"在{scope_name}内未检索到相关历史对话原话"
            f"（向量命中 {vector_hits} / 关键词命中 {bm25_hits}）。"
        )
        return (TextBlock("\n".join(lines)),)
    for index, hit in enumerate(hits, start=1):
        lines.append(
            f"[#{index}] {hit['speaker']}（{scope_name}，"
            f"相关度 {hit['rerankScore']}）：{hit['text']}"
        )
    return (TextBlock("\n".join(lines)),)


def _build_search_conversation(box: "MemoryRuntimeBox") -> ToolDefinition:
    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _reject_subagent(context)
        query = _require_nonempty_text(args, "query")

        scope_raw = args.get("scope")
        if scope_raw is None:
            scope = "book"
        elif isinstance(scope_raw, str) and scope_raw in ("book", "all"):
            scope = scope_raw
        else:
            raise ToolRuntimeError("参数 scope 只能是 book 或 all", INVALID_ARGS)

        limit_raw = args.get("limit")
        if limit_raw is None:
            limit = constants.RAG_FINAL_LIMIT_DEFAULT
        elif (
            type(limit_raw) is int
            and 1 <= limit_raw <= constants.RAG_FINAL_LIMIT_MAX
        ):
            limit = limit_raw
        else:
            raise ToolRuntimeError(
                f"参数 limit 必须是 1 到 {constants.RAG_FINAL_LIMIT_MAX} 之间的整数",
                INVALID_ARGS,
            )

        service = _require_service(box)
        book_id = _bound_book_id(context)
        outcome = _call_service(
            lambda: service.search_conversation(
                query=query,
                current_book_id=book_id,
                scope=scope,
                limit=limit,
            )
        )
        hits = [dict(hit) for hit in outcome.hits]
        return {
            "query": query,
            "scope": scope,
            "bookId": book_id,
            "count": len(hits),
            "vectorHits": int(outcome.vector_hits),
            "bm25Hits": int(outcome.bm25_hits),
            "hits": hits,
        }

    return ToolDefinition(
        name="search_conversation",
        description=_SEARCH_CONVERSATION_DESCRIPTION,
        parameters=_SEARCH_CONVERSATION_PARAMETERS,
        output=ToolOutput(
            schema=_SEARCH_CONVERSATION_OUTPUT_SCHEMA,
            render=_render_search_conversation,
        ),
        execute=execute,
        timeout_s=constants.RAG_TOOL_TIMEOUT_S,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("检索历史对话", "search"),
        read_only=True,
        idempotent=True,
    )


# ---------------------------------------------------------------------------
# 工具 4：search_wiki
# ---------------------------------------------------------------------------


_SEARCH_WIKI_PARAMETERS: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "query": {
            "type": "string",
            "description": "要检索的主题或完整问题（不能为空，补全代词和省略）。",
        },
        "scope": {
            "type": "string",
            "enum": ["context", "user"],
            "description": (
                "context 检索跨书通用 user 页与当前书 book 页（默认）；"
                "user 只检索跨书通用 user 页。"
            ),
        },
        "limit": {
            "type": "integer",
            "description": (
                f"最多返回多少条命中（默认 {constants.WIKI_RAG_FINAL_LIMIT_DEFAULT}，"
                f"范围 1..{constants.WIKI_RAG_FINAL_LIMIT_MAX}）。"
            ),
        },
    },
    "required": ["query"],
}

_WIKI_HIT_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "pageId": {"type": "string"},
        "scope": {"type": "string"},
        "bookId": dict(_NULLABLE_STRING),
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "snippet": {"type": "string"},
        "updatedAtMs": {"type": "integer"},
        "importance": {"type": "integer"},
        "rerankScore": {"type": "number"},
        "similarity": dict(_NULLABLE_NUMBER),
    },
    "required": [
        "pageId",
        "scope",
        "bookId",
        "title",
        "summary",
        "snippet",
        "updatedAtMs",
        "importance",
        "rerankScore",
        "similarity",
    ],
}

_SEARCH_WIKI_OUTPUT_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "query": {"type": "string"},
        "scope": {"type": "string"},
        "bookId": dict(_NULLABLE_STRING),
        "count": {"type": "integer"},
        "vectorHits": {"type": "integer"},
        "bm25Hits": {"type": "integer"},
        "hits": {"type": "array", "items": _WIKI_HIT_SCHEMA},
    },
    "required": [
        "query",
        "scope",
        "bookId",
        "count",
        "vectorHits",
        "bm25Hits",
        "hits",
    ],
}

_SEARCH_WIKI_REMINDER = (
    "可用 read_wiki_page 按 pageId 读取全文；记忆页是历史摘要，原著事实仍以原著为准。"
)


def _render_search_wiki(
    _args: Mapping[str, Any], value: Any
) -> tuple[TextBlock, ...]:
    vector_hits = value["vectorHits"]
    bm25_hits = value["bm25Hits"]
    if value["scope"] == "user":
        scope_name = "跨书通用"
    else:
        scope_name = "当前书及跨书通用"
    hits = value["hits"]
    if not hits:
        lines = [
            f"在{scope_name}记忆页中未检索到相关条目"
            f"（向量命中 {vector_hits} / 关键词命中 {bm25_hits}）。",
            _SEARCH_WIKI_REMINDER,
        ]
        return (TextBlock("\n".join(lines)),)
    lines = [
        f"在{scope_name}记忆页中检索“{value['query']}”：共 {value['count']} 条"
        f"（向量命中 {vector_hits} / 关键词命中 {bm25_hits}）。"
    ]
    for index, hit in enumerate(hits, start=1):
        hit_scope_label = "跨书通用" if hit["scope"] == "user" else "当前书"
        lines.append(
            f"[#{index}] [{hit['pageId']}] {hit['title']}（{hit_scope_label}，"
            f"重要度 {hit['importance']}，相关度 {hit['rerankScore']}）："
            f"{hit['summary']}\n{hit['snippet']}"
        )
    lines.append(_SEARCH_WIKI_REMINDER)
    return (TextBlock("\n".join(lines)),)


def _build_search_wiki(box: "MemoryRuntimeBox") -> ToolDefinition:
    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _reject_subagent(context)
        query = _require_nonempty_text(args, "query")

        scope_raw = args.get("scope")
        if scope_raw is None:
            scope = "context"
        elif isinstance(scope_raw, str) and scope_raw in ("context", "user"):
            scope = scope_raw
        else:
            raise ToolRuntimeError(
                "参数 scope 只能是 context 或 user", INVALID_ARGS
            )

        limit_raw = args.get("limit")
        if limit_raw is None:
            limit = constants.WIKI_RAG_FINAL_LIMIT_DEFAULT
        elif (
            type(limit_raw) is int
            and 1 <= limit_raw <= constants.WIKI_RAG_FINAL_LIMIT_MAX
        ):
            limit = limit_raw
        else:
            raise ToolRuntimeError(
                f"参数 limit 必须是 1 到 {constants.WIKI_RAG_FINAL_LIMIT_MAX} 之间的整数",
                INVALID_ARGS,
            )

        service = _require_service(box)
        book_id = _bound_book_id(context)
        outcome = _call_service(
            lambda: service.search_wiki(
                query=query,
                current_book_id=book_id,
                scope=scope,
                limit=limit,
            )
        )
        hits = [dict(hit) for hit in outcome.hits]
        return {
            "query": query,
            "scope": scope,
            "bookId": book_id,
            "count": len(hits),
            "vectorHits": int(outcome.vector_hits),
            "bm25Hits": int(outcome.bm25_hits),
            "hits": hits,
        }

    return ToolDefinition(
        name="search_wiki",
        description=_SEARCH_WIKI_DESCRIPTION,
        parameters=_SEARCH_WIKI_PARAMETERS,
        output=ToolOutput(
            schema=_SEARCH_WIKI_OUTPUT_SCHEMA,
            render=_render_search_wiki,
        ),
        execute=execute,
        timeout_s=constants.WIKI_RAG_TOOL_TIMEOUT_S,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("检索长期记忆", "search"),
        read_only=True,
        idempotent=True,
    )


def build_memory_tools(
    box: "MemoryRuntimeBox",
) -> tuple[ToolDefinition, ToolDefinition, ToolDefinition, ToolDefinition]:
    """按固定顺序构造 (read_wiki_page, save_memory, search_conversation, search_wiki)。"""
    return (
        _build_read_wiki_page(box),
        _build_save_memory(box),
        _build_search_conversation(box),
        _build_search_wiki(box),
    )


__all__ = ["build_memory_tools"]
