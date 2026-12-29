"""A 侧记忆工具（Spec v2 §10.1–§10.4 / V3 §5.3）。

四个工具闭包只捕获可变的 ``MemoryRuntimeBox``，不在构建时固化 service；
每次调用都重新检查 ``box.settings.enabled`` 与 ``box.service``，让
``FeatureLifecycle.attach`` 晚于 domain mount 的时序下仍能显式报告未启用/未就绪。
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Callable, TypeVar

from bookfriend.harness.llm import TextBlock
from bookfriend.harness.tools import (
    INVALID_ARGS,
    GenericCallView,
    ToolDefinition,
    ToolOutput,
    ToolRuntimeError,
)

from ..tool_support import call_service, make_call_view, require_service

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
    return require_service(
        box,
        disabled_message=_DISABLED_MESSAGE,
        not_ready_message=_NOT_READY_MESSAGE,
    )


def _call_service(call: Callable[[], _T]) -> _T:
    return call_service(
        call,
        log_event="memory tool service call failed",
        infra=(MemoryServiceError, sqlite3.Error, RuntimeError, ValueError, OSError),
        unavailable_message=_UNAVAILABLE_MESSAGE,
        not_found=(
            ((MemoryPageNotFoundError,), _PAGE_NOT_FOUND_MESSAGE, "MEMORY_PAGE_NOT_FOUND"),
        ),
        conflict=((MemoryRepoConflictError,), _CONFLICT_MESSAGE, "MEMORY_CONFLICT"),
        invalid=((MemoryInvalidInputError,), "参数不合法", INVALID_ARGS),
    )


def _require_nonempty_text(args: Mapping[str, Any], name: str) -> str:
    raw = args.get(name)
    if not isinstance(raw, str) or not raw.strip():
        raise ToolRuntimeError(f"参数 {name} 必须是非空字符串", INVALID_ARGS)
    return raw.strip()


def _call_view(title: str, kind: str) -> Callable[[Mapping[str, Any]], GenericCallView]:
    return make_call_view(title, kind)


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
    max_chars = constants.B_SUMMARY_MAX_CHARS
    if len(content) > max_chars:
        return content[: max_chars - 1] + "…"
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
        if len(content) > constants.B_BODY_MAX_CHARS:
            raise ToolRuntimeError(
                f"参数 content 不能超过 {constants.B_BODY_MAX_CHARS} 个字符",
                INVALID_ARGS,
            )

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
# 工具 3：search_conversation（结构化翻阅，无关键词匹配）
# ---------------------------------------------------------------------------

_SEARCH_CONVERSATION_DESCRIPTION = (
    "按客观结构化条件翻阅历史对话原话记录（无关键词匹配/无向量检索）。"
    "当读者有明确回忆诉求（“我之前说过”“上次聊过”“你还记得吗”）或需要核对历史原话细节时使用："
    "先理解读者的问题与指代，再选择 scope/session_id/时间范围/role/kind 等客观过滤条件与 cursor 分页，"
    "阅读返回的记录原文后自行判断是否相关；可多次翻页核对。不要每轮调用；结果不是小说原文依据。"
)

_SEARCH_CONVERSATION_PARAMETERS: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "scope": {
            "type": "string",
            "enum": ["book", "all"],
            "description": "book 只翻阅当前这本书的对话（默认）；all 翻阅全部书的对话（仅读者明确要求跨书回忆时）。",
        },
        "session_id": {
            "type": "string",
            "description": "可选：只看某个会话的记录（不知道就省略，用游标顺序翻阅）。",
        },
        "role": {
            "type": "string",
            "enum": ["user", "assistant"],
            "description": "可选：只看读者（user）或书友（assistant）的发言。",
        },
        "kind": {
            "type": "string",
            "enum": ["user", "reply", "progress"],
            "description": "可选：user=读者原话；reply=书友正式回复；progress=书友查书过程播报。",
        },
        "after_ms": {
            "type": "integer",
            "description": "可选：起始时间（毫秒时间戳，闭区间）。",
        },
        "before_ms": {
            "type": "integer",
            "description": "可选：结束时间（毫秒时间戳，闭区间）。",
        },
        "cursor": {
            "type": "string",
            "description": "分页游标：上一页返回的 nextCursor；首页省略。",
        },
        "limit": {
            "type": "integer",
            "description": (
                f"每页返回多少条（默认 {constants.RECALL_CONVERSATION_LIMIT_DEFAULT}，"
                f"上限 {constants.RECALL_CONVERSATION_LIMIT_MAX}）。"
            ),
        },
    },
}

_CONVERSATION_HIT_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "messageId": {"type": "integer"},
        "sessionId": {"type": "string"},
        "bookId": dict(_NULLABLE_STRING),
        "turnIndex": {"type": "integer"},
        "role": {"type": "string"},
        "kind": {"type": "string"},
        "speaker": {"type": "string"},
        "createdAtMs": {"type": "integer"},
        "text": {"type": "string"},
        "truncated": {"type": "boolean"},
    },
    "required": [
        "messageId",
        "sessionId",
        "bookId",
        "turnIndex",
        "role",
        "kind",
        "speaker",
        "createdAtMs",
        "text",
        "truncated",
    ],
}

_SEARCH_CONVERSATION_OUTPUT_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "scope": {"type": "string"},
        "bookId": dict(_NULLABLE_STRING),
        "count": {"type": "integer"},
        "totalCount": {"type": "integer"},
        "nextCursor": dict(_NULLABLE_STRING),
        "hits": {"type": "array", "items": _CONVERSATION_HIT_SCHEMA},
    },
    "required": ["scope", "bookId", "count", "totalCount", "nextCursor", "hits"],
}


def _render_search_conversation(
    _args: Mapping[str, Any], value: Any
) -> tuple[TextBlock, ...]:
    scope_name = "当前书范围" if value["scope"] == "book" else "全部对话范围"
    lines = [
        f"在{scope_name}内按结构化条件翻阅历史对话：本页 {value['count']} 条 / "
        f"共 {value['totalCount']} 条（按时间升序）。"
    ]
    hits = value["hits"]
    if not hits:
        lines.append(
            f"在{scope_name}内没有符合条件的对话记录（可放宽过滤条件或用 nextCursor 翻页）。"
        )
    for index, hit in enumerate(hits, start=1):
        lines.append(
            f"[#{index}] msgId={hit['messageId']} · {hit['speaker']}"
            f"（{hit['role']}/{hit['kind']}） · 会话 {hit['sessionId']} · "
            f"{hit['createdAtMs']}：{hit['text']}"
        )
    if value.get("nextCursor"):
        lines.append(
            f"还有更多记录：下一页使用 cursor={value['nextCursor']} 继续翻阅。"
        )
    lines.append(
        "提示：以上是结构化翻阅到的历史对话记录；请阅读内容判断相关性并核对，不是小说原文依据。"
    )
    return (TextBlock("\n".join(lines)),)


def _build_search_conversation(box: "MemoryRuntimeBox") -> ToolDefinition:
    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _reject_subagent(context)
        unknown = set(args) - set(_SEARCH_CONVERSATION_PARAMETERS["properties"])
        if unknown:
            raise ToolRuntimeError(
                f"不支持的参数: {', '.join(sorted(map(str, unknown)))}", INVALID_ARGS
            )
        scope_raw = args.get("scope")
        if scope_raw is None:
            scope = "book"
        elif isinstance(scope_raw, str) and scope_raw in ("book", "all"):
            scope = scope_raw
        else:
            raise ToolRuntimeError("参数 scope 只能是 book 或 all", INVALID_ARGS)

        session_id = args.get("session_id")
        if session_id is not None:
            if not isinstance(session_id, str) or not session_id.strip():
                raise ToolRuntimeError("参数 session_id 必须是非空字符串", INVALID_ARGS)
            session_id = session_id.strip()

        role = args.get("role")
        if role is not None and (not isinstance(role, str) or role not in ("user", "assistant")):
            raise ToolRuntimeError("参数 role 只能是 user 或 assistant", INVALID_ARGS)
        kind = args.get("kind")
        if kind is not None and (
            not isinstance(kind, str) or kind not in ("user", "reply", "progress")
        ):
            raise ToolRuntimeError("参数 kind 只能是 user/reply/progress", INVALID_ARGS)

        bounds: dict[str, int | None] = {}
        for name in ("after_ms", "before_ms"):
            raw = args.get(name)
            if raw is None:
                bounds[name] = None
            elif type(raw) is int and raw >= 0:
                bounds[name] = raw
            else:
                raise ToolRuntimeError(f"参数 {name} 必须是非负整数毫秒时间戳", INVALID_ARGS)
        if (
            bounds["after_ms"] is not None
            and bounds["before_ms"] is not None
            and bounds["after_ms"] > bounds["before_ms"]
        ):
            raise ToolRuntimeError("参数 after_ms 不能大于 before_ms", INVALID_ARGS)

        cursor_raw = args.get("cursor")
        if cursor_raw is not None and not isinstance(cursor_raw, str):
            raise ToolRuntimeError("参数 cursor 必须是字符串", INVALID_ARGS)

        limit_raw = args.get("limit")
        if limit_raw is None:
            limit = constants.RECALL_CONVERSATION_LIMIT_DEFAULT
        elif (
            type(limit_raw) is int
            and 1 <= limit_raw <= constants.RECALL_CONVERSATION_LIMIT_MAX
        ):
            limit = limit_raw
        else:
            raise ToolRuntimeError(
                f"参数 limit 必须是 1 到 {constants.RECALL_CONVERSATION_LIMIT_MAX} 之间的整数",
                INVALID_ARGS,
            )

        service = _require_service(box)
        book_id = _bound_book_id(context)
        outcome = _call_service(
            lambda: service.search_conversation(
                current_book_id=book_id,
                scope=scope,
                session_id=session_id,
                role=role,
                kind=kind,
                after_ms=bounds["after_ms"],
                before_ms=bounds["before_ms"],
                cursor=cursor_raw,
                limit=limit,
            )
        )
        hits = [dict(hit) for hit in outcome.hits]
        return {
            "scope": scope,
            "bookId": book_id,
            "count": len(hits),
            "totalCount": outcome.total,
            "nextCursor": outcome.next_cursor,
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
        timeout_s=constants.RECALL_TOOL_TIMEOUT_S,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("翻阅历史对话", "search"),
        read_only=True,
        idempotent=True,
    )


# ---------------------------------------------------------------------------
# 工具 4：search_wiki（结构化浏览记忆页清单，无关键词匹配）
# ---------------------------------------------------------------------------

_SEARCH_WIKI_DESCRIPTION = (
    "按客观结构条件（scope/status/游标分页）浏览当前作用域的记忆页清单（无关键词匹配/无向量检索）。"
    "当记忆目录没列出相关条目、目录条目太多、或想按作用域/状态查看记忆页时使用：返回结构化页面清单"
    "（pageId/title/summary/重要度/状态/版本/更新时间），由你阅读后自行判断哪些相关；需要正文再用 "
    "read_wiki_page 读取。默认 scope=context 覆盖跨书通用 user 与当前书 book 页，不返回其他书的 book 页。"
)

_SEARCH_WIKI_PARAMETERS: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "scope": {
            "type": "string",
            "enum": ["context", "user"],
            "description": "context 浏览跨书通用 user + 当前书 book 页（默认）；user 只浏览跨书通用 user 页。",
        },
        "status": {
            "type": "string",
            "enum": ["active", "dormant"],
            "description": "active=生效中的记忆页（默认）；dormant=休眠页（读取命中会唤醒）。",
        },
        "cursor": {
            "type": "string",
            "description": "分页游标：上一页返回的 nextCursor；首页省略。",
        },
        "limit": {
            "type": "integer",
            "description": (
                f"每页返回多少条（默认 {constants.RECALL_WIKI_LIMIT_DEFAULT}，"
                f"上限 {constants.RECALL_WIKI_LIMIT_MAX}）。"
            ),
        },
    },
}

_WIKI_BROWSE_HIT_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "pageId": {"type": "string"},
        "scope": {"type": "string"},
        "bookId": dict(_NULLABLE_STRING),
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "updatedAtMs": {"type": "integer"},
        "importance": {"type": "integer"},
        "status": {"type": "string"},
        "version": {"type": "integer"},
    },
    "required": [
        "pageId",
        "scope",
        "bookId",
        "title",
        "summary",
        "updatedAtMs",
        "importance",
        "status",
        "version",
    ],
}

_SEARCH_WIKI_OUTPUT_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "scope": {"type": "string"},
        "bookId": dict(_NULLABLE_STRING),
        "status": {"type": "string"},
        "count": {"type": "integer"},
        "totalCount": {"type": "integer"},
        "nextCursor": dict(_NULLABLE_STRING),
        "hits": {"type": "array", "items": _WIKI_BROWSE_HIT_SCHEMA},
    },
    "required": [
        "scope",
        "bookId",
        "status",
        "count",
        "totalCount",
        "nextCursor",
        "hits",
    ],
}

_SEARCH_WIKI_REMINDER = (
    "需要正文请用 read_wiki_page(page_id=...); 记忆页是历史摘要，原著事实仍以原著为准。"
)


def _render_search_wiki(
    _args: Mapping[str, Any], value: Any
) -> tuple[TextBlock, ...]:
    scope_name = "当前书及跨书通用" if value["scope"] == "context" else "跨书通用"
    lines = [
        f"在{scope_name}中按结构化条件列出记忆页（status={value['status']}）："
        f"本页 {value['count']} 条 / 共 {value['totalCount']} 条。"
    ]
    hits = value["hits"]
    if not hits:
        lines.append("没有符合条件的记忆页（可切换 status 或翻页查看）。")
    for index, hit in enumerate(hits, start=1):
        hit_scope_label = "跨书通用" if hit["scope"] == "user" else "当前书"
        lines.append(
            f"[#{index}] [{hit['pageId']}] {hit['title']}（{hit_scope_label}，"
            f"重要度 {hit['importance']}，状态 {hit['status']}，v{hit['version']}）："
            f"{hit['summary']}"
        )
    if value.get("nextCursor"):
        lines.append(
            f"还有更多记忆页：下一页使用 cursor={value['nextCursor']} 继续浏览。"
        )
    lines.append(_SEARCH_WIKI_REMINDER)
    return (TextBlock("\n".join(lines)),)


def _build_search_wiki(box: "MemoryRuntimeBox") -> ToolDefinition:
    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _reject_subagent(context)
        unknown = set(args) - set(_SEARCH_WIKI_PARAMETERS["properties"])
        if unknown:
            raise ToolRuntimeError(
                f"不支持的参数: {', '.join(sorted(map(str, unknown)))}", INVALID_ARGS
            )
        scope_raw = args.get("scope")
        if scope_raw is None:
            scope = "context"
        elif isinstance(scope_raw, str) and scope_raw in ("context", "user"):
            scope = scope_raw
        else:
            raise ToolRuntimeError("参数 scope 只能是 context 或 user", INVALID_ARGS)

        status_raw = args.get("status")
        if status_raw is None:
            status = "active"
        elif isinstance(status_raw, str) and status_raw in ("active", "dormant"):
            status = status_raw
        else:
            raise ToolRuntimeError("参数 status 只能是 active 或 dormant", INVALID_ARGS)

        cursor_raw = args.get("cursor")
        if cursor_raw is not None and not isinstance(cursor_raw, str):
            raise ToolRuntimeError("参数 cursor 必须是字符串", INVALID_ARGS)

        limit_raw = args.get("limit")
        if limit_raw is None:
            limit = constants.RECALL_WIKI_LIMIT_DEFAULT
        elif (
            type(limit_raw) is int
            and 1 <= limit_raw <= constants.RECALL_WIKI_LIMIT_MAX
        ):
            limit = limit_raw
        else:
            raise ToolRuntimeError(
                f"参数 limit 必须是 1 到 {constants.RECALL_WIKI_LIMIT_MAX} 之间的整数",
                INVALID_ARGS,
            )

        service = _require_service(box)
        book_id = _bound_book_id(context)
        outcome = _call_service(
            lambda: service.search_wiki(
                current_book_id=book_id,
                scope=scope,
                status=status,
                cursor=cursor_raw,
                limit=limit,
            )
        )
        hits = [dict(hit) for hit in outcome.hits]
        return {
            "scope": scope,
            "bookId": book_id,
            "status": status,
            "count": len(hits),
            "totalCount": outcome.total,
            "nextCursor": outcome.next_cursor,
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
        timeout_s=constants.RECALL_TOOL_TIMEOUT_S,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("浏览记忆页", "search"),
        read_only=True,
        idempotent=True,
    )


# ---------------------------------------------------------------------------
# 工具 5：search_memory_points（结构化浏览独立记忆点，无关键词匹配）
# ---------------------------------------------------------------------------

_SEARCH_MEMORY_POINTS_DESCRIPTION = (
    "按客观结构条件（scope/status/游标分页）浏览当前作用域的独立记忆点清单（无关键词匹配/无向量检索）。"
    "记忆点是从读者原话中提炼的原子要点（带重要度与出处原话），独立于 wiki 长页与用户画像。"
    "当上下文中的记忆点摘要不够、想查看休眠记忆点、或需要核对某条要点及其证据原话时使用："
    "返回 pointId/scope/bookId/content/importance/status/version/updatedAtMs/evidence；"
    "默认 scope=context 覆盖跨书通用 user 与当前书 book 的记忆点，不返回其他书的 book 记忆点。"
)

_SEARCH_MEMORY_POINTS_PARAMETERS: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "scope": {
            "type": "string",
            "enum": ["context", "user"],
            "description": "context 浏览跨书通用 user + 当前书 book 记忆点（默认）；user 只浏览跨书通用 user 记忆点。",
        },
        "status": {
            "type": "string",
            "enum": ["active", "dormant"],
            "description": "active=生效中的记忆点（默认）；dormant=休眠记忆点（读取命中会唤醒）。",
        },
        "cursor": {
            "type": "string",
            "description": "分页游标：上一页返回的 nextCursor；首页省略。",
        },
        "limit": {
            "type": "integer",
            "description": (
                f"每页返回多少条（默认 {constants.RECALL_POINT_LIMIT_DEFAULT}，"
                f"上限 {constants.RECALL_POINT_LIMIT_MAX}）。"
            ),
        },
    },
}

_POINT_EVIDENCE_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "messageId": {"type": "integer"},
        "quote": {"type": "string"},
    },
    "required": ["messageId", "quote"],
}

_MEMORY_POINT_HIT_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "pointId": {"type": "string"},
        "scope": {"type": "string"},
        "bookId": dict(_NULLABLE_STRING),
        "content": {"type": "string"},
        "importance": {"type": "integer"},
        "status": {"type": "string"},
        "version": {"type": "integer"},
        "updatedAtMs": {"type": "integer"},
        "evidence": {"type": "array", "items": _POINT_EVIDENCE_SCHEMA},
    },
    "required": [
        "pointId",
        "scope",
        "bookId",
        "content",
        "importance",
        "status",
        "version",
        "updatedAtMs",
        "evidence",
    ],
}

_SEARCH_MEMORY_POINTS_OUTPUT_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "scope": {"type": "string"},
        "bookId": dict(_NULLABLE_STRING),
        "status": {"type": "string"},
        "count": {"type": "integer"},
        "totalCount": {"type": "integer"},
        "nextCursor": dict(_NULLABLE_STRING),
        "points": {"type": "array", "items": _MEMORY_POINT_HIT_SCHEMA},
    },
    "required": [
        "scope",
        "bookId",
        "status",
        "count",
        "totalCount",
        "nextCursor",
        "points",
    ],
}

_SEARCH_MEMORY_POINTS_REMINDER = (
    "记忆点是读者侧要点与出处线索，不是小说原文依据；原著事实仍以原著工具为准，"
    "与读者当轮原话冲突时以当轮原话为准。"
)


def _render_search_memory_points(
    _args: Mapping[str, Any], value: Any
) -> tuple[TextBlock, ...]:
    scope_name = "当前书及跨书通用" if value["scope"] == "context" else "跨书通用"
    lines = [
        f"在{scope_name}中按结构化条件列出记忆点（status={value['status']}）："
        f"本页 {value['count']} 条 / 共 {value['totalCount']} 条。"
    ]
    points = value["points"]
    if not points:
        lines.append("没有符合条件的记忆点（可切换 status 或翻页查看）。")
    for index, hit in enumerate(points, start=1):
        scope_label = "跨书通用" if hit["scope"] == "user" else "当前书"
        quote = ""
        if hit["evidence"]:
            quote = f"；出处：{hit['evidence'][0]['quote']}"
        lines.append(
            f"[#{index}] [{hit['pointId']}] {hit['content']}"
            f"（{scope_label}，重要度 {hit['importance']}，状态 {hit['status']}，"
            f"v{hit['version']}{quote}）"
        )
    if value.get("nextCursor"):
        lines.append(
            f"还有更多记忆点：下一页使用 cursor={value['nextCursor']} 继续浏览。"
        )
    lines.append(_SEARCH_MEMORY_POINTS_REMINDER)
    return (TextBlock("\n".join(lines)),)


def _build_search_memory_points(box: "MemoryRuntimeBox") -> ToolDefinition:
    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _reject_subagent(context)
        unknown = set(args) - set(_SEARCH_MEMORY_POINTS_PARAMETERS["properties"])
        if unknown:
            raise ToolRuntimeError(
                f"不支持的参数: {', '.join(sorted(map(str, unknown)))}", INVALID_ARGS
            )
        scope_raw = args.get("scope")
        if scope_raw is None:
            scope = "context"
        elif isinstance(scope_raw, str) and scope_raw in ("context", "user"):
            scope = scope_raw
        else:
            raise ToolRuntimeError("参数 scope 只能是 context 或 user", INVALID_ARGS)

        status_raw = args.get("status")
        if status_raw is None:
            status = "active"
        elif isinstance(status_raw, str) and status_raw in ("active", "dormant"):
            status = status_raw
        else:
            raise ToolRuntimeError("参数 status 只能是 active 或 dormant", INVALID_ARGS)

        cursor_raw = args.get("cursor")
        if cursor_raw is not None and not isinstance(cursor_raw, str):
            raise ToolRuntimeError("参数 cursor 必须是字符串", INVALID_ARGS)

        limit_raw = args.get("limit")
        if limit_raw is None:
            limit = constants.RECALL_POINT_LIMIT_DEFAULT
        elif (
            type(limit_raw) is int
            and 1 <= limit_raw <= constants.RECALL_POINT_LIMIT_MAX
        ):
            limit = limit_raw
        else:
            raise ToolRuntimeError(
                f"参数 limit 必须是 1 到 {constants.RECALL_POINT_LIMIT_MAX} 之间的整数",
                INVALID_ARGS,
            )

        service = _require_service(box)
        book_id = _bound_book_id(context)
        outcome = _call_service(
            lambda: service.search_memory_points(
                current_book_id=book_id,
                scope=scope,
                status=status,
                cursor=cursor_raw,
                limit=limit,
            )
        )
        points = [dict(hit) for hit in outcome.hits]
        return {
            "scope": scope,
            "bookId": book_id,
            "status": status,
            "count": len(points),
            "totalCount": outcome.total,
            "nextCursor": outcome.next_cursor,
            "points": points,
        }

    return ToolDefinition(
        name="search_memory_points",
        description=_SEARCH_MEMORY_POINTS_DESCRIPTION,
        parameters=_SEARCH_MEMORY_POINTS_PARAMETERS,
        output=ToolOutput(
            schema=_SEARCH_MEMORY_POINTS_OUTPUT_SCHEMA,
            render=_render_search_memory_points,
        ),
        execute=execute,
        timeout_s=constants.RECALL_TOOL_TIMEOUT_S,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("翻阅记忆点", "search"),
        read_only=True,
        idempotent=True,
    )


def build_memory_tools(
    box: "MemoryRuntimeBox",
) -> tuple[
    ToolDefinition,
    ToolDefinition,
    ToolDefinition,
    ToolDefinition,
    ToolDefinition,
]:
    """按固定顺序构造 (read_wiki_page, save_memory, search_conversation, search_wiki, search_memory_points)。"""
    return (
        _build_read_wiki_page(box),
        _build_save_memory(box),
        _build_search_conversation(box),
        _build_search_wiki(box),
        _build_search_memory_points(box),
    )


__all__ = ["build_memory_tools"]
