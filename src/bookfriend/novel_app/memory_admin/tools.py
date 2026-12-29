"""记忆管理员专属工具（docs/memory-admin-architecture.md §5.4）。

13 个管理员专属工具闭包只捕获实现 ``MemoryAdminBox`` 端口的运行时持有者，通过
``MemoryAdminService`` Protocol 调用记忆管理能力，不依赖具体门面类；
每次调用都重新校验会话身份、参数、服务可用性与异常映射；不声明 guidance，
避免污染书友会话提示词。
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable, Mapping
from typing import Any, TypeVar

from bookfriend.harness.llm import TextBlock
from bookfriend.harness.tools import (
    INVALID_ARGS,
    GenericCallView,
    ToolDefinition,
    ToolOutput,
    ToolRuntimeError,
)

from ..memory import constants as memory_constants
from ..memory.repo import (
    MemoryInvalidInputError,
    MemoryPageNotFoundError,
    MemoryPointNotFoundError,
    MemoryRepoConflictError,
    MemoryServiceError,
)
from ..memory.review import page_strength
from ..tool_support import call_service, make_call_view, require_service
from ..shared_contracts import (
    BOOK_ID_METADATA_KEY,
    is_memory_admin_header,
)
from .constants import (
    ADMIN_LIST_PAGES_DEFAULT_LIMIT,
    ADMIN_LIST_PAGES_MAX_LIMIT,
    ADMIN_MERGE_MAX_PAGES,
    ADMIN_QUERY_MAX_CHARS,
    ADMIN_REASON_MAX_CHARS,
    ADMIN_TOOL_TIMEOUT_S,
)
from .ports import MemoryAdminBox, MemoryAdminService

log = logging.getLogger(__name__)

_T = TypeVar("_T")

_SUBAGENT_ORIGIN = "subagent"
_DISABLED_MESSAGE = "记忆功能未启用"
_NOT_READY_MESSAGE = "记忆服务尚未就绪，请稍后重试"
_PAGE_NOT_FOUND_MESSAGE = "未找到该记忆页，或该页不属于当前作用域/已失效"
_POINT_NOT_FOUND_MESSAGE = "未找到该记忆点，或该点不在当前管理范围"
_CONFLICT_MESSAGE = "记忆页已被其他操作更新或当前状态不允许此操作，请重新读取后再试"
_UNAVAILABLE_MESSAGE = "记忆服务暂时不可用，请稍后重试"

_NULLABLE_STRING: Mapping[str, Any] = {
    "oneOf": [{"type": "string"}, {"type": "null"}]
}
_NULLABLE_INTEGER: Mapping[str, Any] = {
    "oneOf": [{"type": "integer"}, {"type": "null"}]
}


# ---------------------------------------------------------------------------
# 会话上下文与服务调用
# ---------------------------------------------------------------------------


def _session_from_context(context: Any) -> Any:
    agent = getattr(context, "agent", None)
    return getattr(agent, "session", None)


def _header_from_context(context: Any) -> Any:
    return getattr(_session_from_context(context), "header", None)


def _metadata_from_context(context: Any) -> Mapping[str, Any]:
    header = _header_from_context(context)
    metadata = getattr(header, "metadata", None)
    if isinstance(metadata, Mapping):
        return metadata
    return {}


def _require_admin_context(context: Any) -> None:
    header = _header_from_context(context)
    if header is None:
        raise ToolRuntimeError("只有记忆管理员会话可以调用该工具", INVALID_ARGS)
    if getattr(header, "origin", None) == _SUBAGENT_ORIGIN:
        raise ToolRuntimeError("记忆管理员工具不支持子代理会话", INVALID_ARGS)
    if not is_memory_admin_header(header):
        raise ToolRuntimeError("只有记忆管理员会话可以调用该工具", INVALID_ARGS)


def _bound_book_id(context: Any) -> str | None:
    raw = _metadata_from_context(context).get(BOOK_ID_METADATA_KEY)
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def _require_service(box: MemoryAdminBox) -> MemoryAdminService:
    return require_service(
        box,
        disabled_message=_DISABLED_MESSAGE,
        not_ready_message=_NOT_READY_MESSAGE,
    )


def _call_service(call: Callable[[], _T]) -> _T:
    return call_service(
        call,
        log_event="memory admin tool service call failed",
        infra=(MemoryServiceError, sqlite3.Error, RuntimeError, ValueError, OSError),
        unavailable_message=_UNAVAILABLE_MESSAGE,
        not_found=(
            (
                (MemoryPointNotFoundError,),
                _POINT_NOT_FOUND_MESSAGE,
                "MEMORY_POINT_NOT_FOUND",
            ),
            ((MemoryPageNotFoundError,), _PAGE_NOT_FOUND_MESSAGE, "MEMORY_PAGE_NOT_FOUND"),
        ),
        conflict=((MemoryRepoConflictError,), _CONFLICT_MESSAGE, "MEMORY_CONFLICT"),
        invalid=((MemoryInvalidInputError,), "参数不合法", INVALID_ARGS),
    )


def _admin_call(
    box: MemoryAdminBox,
    context: Any,
    call: Callable[[MemoryAdminService, str | None], _T],
) -> _T:
    service = _require_service(box)
    bound_book_id = _bound_book_id(context)
    return _call_service(lambda: call(service, bound_book_id))


# ---------------------------------------------------------------------------
# 参数校验辅助
# ---------------------------------------------------------------------------


def _reject_unknown_args(args: Mapping[str, Any], allowed: set[str]) -> None:
    for key in args:
        if key not in allowed:
            raise ToolRuntimeError(f"不支持的参数：{key}", INVALID_ARGS)


def _require_text(
    args: Mapping[str, Any],
    name: str,
    *,
    max_chars: int | None = None,
) -> str:
    if name not in args:
        raise ToolRuntimeError(f"缺少必填参数 {name}", INVALID_ARGS)
    raw = args[name]
    if not isinstance(raw, str):
        raise ToolRuntimeError(f"参数 {name} 必须是字符串", INVALID_ARGS)
    cleaned = raw.strip()
    if not cleaned:
        raise ToolRuntimeError(f"参数 {name} 不能为空", INVALID_ARGS)
    if max_chars is not None and len(cleaned) > max_chars:
        raise ToolRuntimeError(
            f"参数 {name} 不能超过 {max_chars} 个字符", INVALID_ARGS
        )
    return cleaned


def _optional_text(
    args: Mapping[str, Any],
    name: str,
    *,
    max_chars: int,
) -> str | None:
    if name not in args:
        return None
    raw = args[name]
    if not isinstance(raw, str):
        raise ToolRuntimeError(f"参数 {name} 必须是字符串", INVALID_ARGS)
    cleaned = raw.strip()
    if not cleaned:
        raise ToolRuntimeError(f"参数 {name} 不能为空", INVALID_ARGS)
    if len(cleaned) > max_chars:
        raise ToolRuntimeError(
            f"参数 {name} 不能超过 {max_chars} 个字符", INVALID_ARGS
        )
    return cleaned


def _require_positive_int(args: Mapping[str, Any], name: str) -> int:
    if name not in args:
        raise ToolRuntimeError(f"缺少必填参数 {name}", INVALID_ARGS)
    raw = args[name]
    if type(raw) is not int or raw < 1:
        raise ToolRuntimeError(f"参数 {name} 必须是正整数", INVALID_ARGS)
    return raw


def _optional_importance(args: Mapping[str, Any]) -> int | None:
    if "importance" not in args:
        return None
    raw = args["importance"]
    if type(raw) is not int or not (
        memory_constants.WIKI_IMPORTANCE_MIN
        <= raw
        <= memory_constants.WIKI_IMPORTANCE_MAX
    ):
        raise ToolRuntimeError(
            "参数 importance 必须是 "
            f"{memory_constants.WIKI_IMPORTANCE_MIN} 到 "
            f"{memory_constants.WIKI_IMPORTANCE_MAX} 之间的整数",
            INVALID_ARGS,
        )
    return raw


def _require_reason(args: Mapping[str, Any]) -> str:
    if "reason" not in args:
        raise ToolRuntimeError("缺少必填参数 reason", INVALID_ARGS)
    raw = args["reason"]
    if not isinstance(raw, str):
        raise ToolRuntimeError("参数 reason 必须是字符串", INVALID_ARGS)
    cleaned = raw.strip()
    if not cleaned:
        raise ToolRuntimeError("参数 reason 不能为空", INVALID_ARGS)
    if len(cleaned) > ADMIN_REASON_MAX_CHARS:
        raise ToolRuntimeError(
            f"参数 reason 不能超过 {ADMIN_REASON_MAX_CHARS} 个字符", INVALID_ARGS
        )
    return cleaned


def _call_view(title: str, kind: str) -> Callable[[Mapping[str, Any]], GenericCallView]:
    return make_call_view(title, kind)


# ---------------------------------------------------------------------------
# 输出序列化与 schema
# ---------------------------------------------------------------------------


def _page_summary_payload(page: Any, now_ms: int) -> dict[str, Any]:
    return {
        "id": page.id,
        "scope": page.scope,
        "bookId": page.book_id,
        "title": page.title,
        "summary": page.summary,
        "origin": page.origin,
        "status": page.status,
        "version": page.version,
        "importance": page.importance,
        "accessCount": page.access_count,
        "lastAccessedAtMs": page.last_accessed_at_ms,
        "createdAtMs": page.created_at_ms,
        "updatedAtMs": page.updated_at_ms,
        "strength": round(float(page_strength(page, now_ms)), 4),
    }


_PAGE_SUMMARY_PROPERTIES: dict[str, Any] = {
    "id": {"type": "string"},
    "scope": {"type": "string"},
    "bookId": dict(_NULLABLE_STRING),
    "title": {"type": "string"},
    "summary": {"type": "string"},
    "origin": {"type": "string"},
    "status": {"type": "string"},
    "version": {"type": "integer"},
    "importance": {"type": "integer"},
    "accessCount": {"type": "integer"},
    "lastAccessedAtMs": dict(_NULLABLE_INTEGER),
    "createdAtMs": {"type": "integer"},
    "updatedAtMs": {"type": "integer"},
    "strength": {"type": "number"},
}
_PAGE_SUMMARY_REQUIRED = list(_PAGE_SUMMARY_PROPERTIES)

_PAGE_SUMMARY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": dict(_PAGE_SUMMARY_PROPERTIES),
    "required": list(_PAGE_SUMMARY_REQUIRED),
}

_EVIDENCE_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "version": {"type": "integer"},
        "messageId": {"type": "integer"},
        "quote": {"type": "string"},
        "createdAtMs": {"type": "integer"},
    },
    "required": ["version", "messageId", "quote", "createdAtMs"],
}

_REVISION_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "version": {"type": "integer"},
        "action": {"type": "string"},
        "actor": {"type": "string"},
        "reason": {"type": "string"},
        "createdAtMs": {"type": "integer"},
        "snapshotTitle": {"type": "string"},
        "snapshotSummary": {"type": "string"},
        "snapshotBody": {"type": "string"},
    },
    "required": [
        "version",
        "action",
        "actor",
        "reason",
        "createdAtMs",
        "snapshotTitle",
        "snapshotSummary",
        "snapshotBody",
    ],
}

_READ_OUTPUT_PROPERTIES: dict[str, Any] = {
    **{key: dict(value) for key, value in _PAGE_SUMMARY_PROPERTIES.items()},
    "bodyMarkdown": {"type": "string"},
    "evidence": {"type": "array", "items": _EVIDENCE_ITEM_SCHEMA},
    "revisions": {"type": "array", "items": _REVISION_ITEM_SCHEMA},
}
_READ_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": _READ_OUTPUT_PROPERTIES,
    "required": list(_READ_OUTPUT_PROPERTIES),
}


# ---------------------------------------------------------------------------
# 输出格式化辅助
# ---------------------------------------------------------------------------


def _scope_label(scope: Any) -> str:
    return "跨书通用" if scope == "user" else "当前书"


def _list_scope_label(scope: Any) -> str:
    return "跨书通用" if scope == "user" else "当前书及跨书通用"


def _status_label(status: Any) -> str:
    return {"active": "启用", "dormant": "休眠", "retired": "已遗忘"}.get(
        status, str(status)
    )


def _origin_label(origin: Any) -> str:
    return "用户明确要求记住" if origin == "explicit" else "自动整理"


def _render_lines(lines: list[str]) -> tuple[TextBlock, ...]:
    return (TextBlock("\n".join(lines)),)


# ---------------------------------------------------------------------------
# 工具 1：list_memory_pages
# ---------------------------------------------------------------------------

_LIST_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "scope": {
            "type": "string",
            "enum": ["context", "user", "book"],
            "description": "查看范围：context 当前书及跨书通用（默认）；user 仅跨书通用；book 仅当前书。",
        },
        "status": {
            "type": "string",
            "enum": ["all", "active", "dormant", "retired"],
            "description": "按状态筛选：all 全部（默认）、active 启用、dormant 休眠、retired 已遗忘。",
        },
        "query": {
            "type": "string",
            "description": (
                "按标题/摘要/正文做大小写不敏感的子串筛选；"
                f"去空白后不能为空，最长 {ADMIN_QUERY_MAX_CHARS} 个字符。"
            ),
        },
        "limit": {
            "type": "integer",
            "description": (
                f"每页返回条数（默认 {ADMIN_LIST_PAGES_DEFAULT_LIMIT}，"
                f"范围 1..{ADMIN_LIST_PAGES_MAX_LIMIT}）。"
            ),
        },
        "offset": {
            "type": "integer",
            "description": "从第几条开始返回（0-based，默认 0）。",
        },
    },
}

_LIST_OUTPUT_PROPERTIES: dict[str, Any] = {
    "scope": {"type": "string"},
    "bookId": dict(_NULLABLE_STRING),
    "status": {"type": "string"},
    "query": dict(_NULLABLE_STRING),
    "total": {"type": "integer"},
    "limit": {"type": "integer"},
    "offset": {"type": "integer"},
    "pages": {"type": "array", "items": _PAGE_SUMMARY_SCHEMA},
}
_LIST_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": _LIST_OUTPUT_PROPERTIES,
    "required": list(_LIST_OUTPUT_PROPERTIES),
}


def _render_list_pages(
    _args: Mapping[str, Any], value: Any
) -> tuple[TextBlock, ...]:
    lines = [
        f"当前范围：{_list_scope_label(value['scope'])}；"
        f"状态：{_status_label(value['status'])}；"
        f"共 {value['total']} 页"
        f"（limit={value['limit']}，offset={value['offset']}）。"
    ]
    pages = value["pages"]
    if not pages:
        lines.append("没有符合条件的记忆页。")
        return _render_lines(lines)
    for page in pages:
        lines.append(
            f"- [{page['id']}] 《{page['title']}》"
            f"（{_status_label(page['status'])}，"
            f"{_origin_label(page['origin'])}，"
            f"重要度 {page['importance']}，v{page['version']}）："
            f"{page['summary']}"
        )
    return _render_lines(lines)


def _build_list_memory_pages(box: "MemoryAdminBox") -> ToolDefinition:
    allowed = {"scope", "status", "query", "limit", "offset"}

    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _require_admin_context(context)
        _reject_unknown_args(args, allowed)

        if "scope" in args:
            scope_raw = args["scope"]
            if not isinstance(scope_raw, str) or scope_raw not in (
                "context",
                "user",
                "book",
            ):
                raise ToolRuntimeError(
                    "参数 scope 只能是 context、user 或 book", INVALID_ARGS
                )
            scope = scope_raw
        else:
            scope = "context"

        if "status" in args:
            status_raw = args["status"]
            if not isinstance(status_raw, str) or status_raw not in (
                "all",
                "active",
                "dormant",
                "retired",
            ):
                raise ToolRuntimeError(
                    "参数 status 只能是 all、active、dormant 或 retired",
                    INVALID_ARGS,
                )
            status = status_raw
        else:
            status = "all"

        query: str | None = None
        if "query" in args:
            query_raw = args["query"]
            if not isinstance(query_raw, str):
                raise ToolRuntimeError("参数 query 必须是字符串", INVALID_ARGS)
            cleaned_query = query_raw.strip()
            if not cleaned_query:
                raise ToolRuntimeError("参数 query 不能为空", INVALID_ARGS)
            if len(cleaned_query) > ADMIN_QUERY_MAX_CHARS:
                raise ToolRuntimeError(
                    f"参数 query 不能超过 {ADMIN_QUERY_MAX_CHARS} 个字符",
                    INVALID_ARGS,
                )
            query = cleaned_query

        if "limit" in args:
            limit_raw = args["limit"]
            if type(limit_raw) is not int or not (
                1 <= limit_raw <= ADMIN_LIST_PAGES_MAX_LIMIT
            ):
                raise ToolRuntimeError(
                    "参数 limit 必须是 1 到 "
                    f"{ADMIN_LIST_PAGES_MAX_LIMIT} 之间的整数",
                    INVALID_ARGS,
                )
            limit = limit_raw
        else:
            limit = ADMIN_LIST_PAGES_DEFAULT_LIMIT

        if "offset" in args:
            offset_raw = args["offset"]
            if type(offset_raw) is not int or offset_raw < 0:
                raise ToolRuntimeError(
                    "参数 offset 必须是非负整数", INVALID_ARGS
                )
            offset = offset_raw
        else:
            offset = 0

        pages, total = _admin_call(
            box,
            context,
            lambda service, bound_book_id: service.admin_list_pages(
                bound_book_id=bound_book_id,
                scope=scope,
                status=status,
                query=query,
                limit=limit,
                offset=offset,
            ),
        )
        now_ms = int(time.time() * 1000)
        return {
            "scope": scope,
            "bookId": _bound_book_id(context),
            "status": status,
            "query": query,
            "total": int(total),
            "limit": limit,
            "offset": offset,
            "pages": [_page_summary_payload(page, now_ms) for page in pages],
        }

    return ToolDefinition(
        name="list_memory_pages",
        description=(
            "分页列出当前管理范围内的长期记忆页（可按 scope、status、query 过滤），"
            "返回每页的摘要、状态、来源、重要度、版本与强度。"
            "修改、合并、遗忘、恢复或回退前先用它查明目标 page_id 与最新版本。"
        ),
        parameters=_LIST_PARAMETERS,
        output=ToolOutput(schema=_LIST_OUTPUT_SCHEMA, render=_render_list_pages),
        execute=execute,
        timeout_s=ADMIN_TOOL_TIMEOUT_S,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("查看记忆列表", "read"),
        read_only=True,
        idempotent=True,
    )


# ---------------------------------------------------------------------------
# 工具 2：read_memory_page
# ---------------------------------------------------------------------------

_READ_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "page_id": {
            "type": "string",
            "description": "要读取的记忆页 id（来自 list_memory_pages）。",
        },
    },
    "required": ["page_id"],
}


def _render_read_page(_args: Mapping[str, Any], value: Any) -> tuple[TextBlock, ...]:
    lines = [
        f"记忆页《{value['title']}》（{_scope_label(value['scope'])}，"
        f"{_status_label(value['status'])}，"
        f"来源：{_origin_label(value['origin'])}，"
        f"版本 v{value['version']}，重要度 {value['importance']}）"
    ]
    if value["summary"]:
        lines.append(f"摘要：{value['summary']}")
    lines.append("")
    lines.append(value["bodyMarkdown"])
    lines.append("")
    lines.append("依据原话：")
    evidence = value["evidence"]
    if evidence:
        for item in evidence:
            lines.append(
                f"- v{item['version']} [msg {item['messageId']}] {item['quote']}"
            )
    else:
        lines.append("（暂无原话证据）")
    lines.append("")
    lines.append("修订记录：")
    revisions = value["revisions"]
    if revisions:
        for revision in revisions:
            lines.append(
                f"- v{revision['version']} {revision['action']}"
                f"（{revision['actor']}）：{revision['reason']}"
            )
    else:
        lines.append("（暂无修订记录）")
    return _render_lines(lines)


def _build_read_memory_page(box: "MemoryAdminBox") -> ToolDefinition:
    allowed = {"page_id"}

    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _require_admin_context(context)
        _reject_unknown_args(args, allowed)
        page_id = _require_text(args, "page_id")

        page, evidence_items, revision_items = _admin_call(
            box,
            context,
            lambda service, bound_book_id: service.admin_read_page(
                bound_book_id=bound_book_id, page_id=page_id
            ),
        )
        now_ms = int(time.time() * 1000)
        payload = _page_summary_payload(page, now_ms)
        payload["bodyMarkdown"] = page.body_markdown
        payload["evidence"] = [
            {
                "version": item.version,
                "messageId": item.message_id,
                "quote": item.quote,
                "createdAtMs": item.created_at_ms,
            }
            for item in evidence_items
        ]
        payload["revisions"] = [
            {
                "version": revision.version,
                "action": revision.action,
                "actor": revision.actor,
                "reason": revision.reason,
                "createdAtMs": revision.created_at_ms,
                "snapshotTitle": revision.snapshot_title,
                "snapshotSummary": revision.snapshot_summary,
                "snapshotBody": revision.snapshot_body,
            }
            for revision in revision_items
        ]
        return payload

    return ToolDefinition(
        name="read_memory_page",
        description=(
            "按 page_id 读取一条长期记忆页的完整内容、原话证据与最近修订记录；"
            "只读，不强化访问计数，也不修改任何状态。"
        ),
        parameters=_READ_PARAMETERS,
        output=ToolOutput(schema=_READ_OUTPUT_SCHEMA, render=_render_read_page),
        execute=execute,
        timeout_s=ADMIN_TOOL_TIMEOUT_S,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("读取记忆页", "read"),
        read_only=True,
        idempotent=True,
    )


# ---------------------------------------------------------------------------
# 工具 3：update_memory_page
# ---------------------------------------------------------------------------

_UPDATE_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "page_id": {"type": "string", "description": "要修改的记忆页 id。"},
        "base_version": {
            "type": "integer",
            "description": "刚读取到的记忆页最新版本号（必须 ≥ 1）。",
        },
        "title": {
            "type": "string",
            "description": (
                f"新标题（可选，去空白后非空且不超过 "
                f"{memory_constants.B_TITLE_MAX_CHARS} 字）。"
            ),
        },
        "summary": {
            "type": "string",
            "description": (
                f"新摘要（可选，去空白后非空且不超过 "
                f"{memory_constants.B_SUMMARY_MAX_CHARS} 字）。"
            ),
        },
        "body_markdown": {
            "type": "string",
            "description": (
                f"新正文（可选，去空白后非空且不超过 "
                f"{memory_constants.B_BODY_MAX_CHARS} 字）。"
            ),
        },
        "importance": {
            "type": "integer",
            "description": (
                f"新重要度（可选，{memory_constants.WIKI_IMPORTANCE_MIN}.."
                f"{memory_constants.WIKI_IMPORTANCE_MAX} 的整数）。"
            ),
        },
        "scope": {
            "type": "string",
            "enum": ["user", "book"],
            "description": "调整作用域：user 跨书通用；book 当前绑定书（需同时给出 book_id）。",
        },
        "book_id": {
            **_NULLABLE_STRING,
            "description": "scope=book 时必须等于当前会话绑定的书 id；scope=user 时省略或为 null。",
        },
        "reason": {
            "type": "string",
            "description": f"修改原因（必填，非空且不超过 {ADMIN_REASON_MAX_CHARS} 字）。",
        },
    },
    "required": ["page_id", "base_version", "reason"],
}

_UPDATE_OUTPUT_PROPERTIES: dict[str, Any] = {
    "pageId": {"type": "string"},
    "title": {"type": "string"},
    "summary": {"type": "string"},
    "scope": {"type": "string"},
    "bookId": dict(_NULLABLE_STRING),
    "origin": {"type": "string"},
    "status": {"type": "string"},
    "importance": {"type": "integer"},
    "version": {"type": "integer"},
    "previousVersion": {"type": "integer"},
}
_UPDATE_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": _UPDATE_OUTPUT_PROPERTIES,
    "required": list(_UPDATE_OUTPUT_PROPERTIES),
}


def _render_update_page(
    _args: Mapping[str, Any], value: Any
) -> tuple[TextBlock, ...]:
    return _render_lines(
        [
            f"已更新记忆页《{value['title']}》"
            f"（{_scope_label(value['scope'])}，"
            f"v{value['previousVersion']}→v{value['version']}）。"
        ]
    )


def _parse_update_page_args(
    args: Mapping[str, Any], context: Any
) -> tuple[
    str,
    int,
    str,
    str | None,
    str | None,
    str | None,
    int | None,
    str | None,
    str | None,
]:
    page_id = _require_text(args, "page_id")
    base_version = _require_positive_int(args, "base_version")
    reason = _require_reason(args)
    title = _optional_text(
        args, "title", max_chars=memory_constants.B_TITLE_MAX_CHARS
    )
    summary = _optional_text(
        args, "summary", max_chars=memory_constants.B_SUMMARY_MAX_CHARS
    )
    body_markdown = _optional_text(
        args, "body_markdown", max_chars=memory_constants.B_BODY_MAX_CHARS
    )
    importance = _optional_importance(args)

    scope: str | None = None
    if "scope" in args:
        scope_raw = args["scope"]
        if not isinstance(scope_raw, str) or scope_raw not in ("user", "book"):
            raise ToolRuntimeError(
                "参数 scope 只能是 user 或 book", INVALID_ARGS
            )
        scope = scope_raw

    book_id: str | None = None
    if "book_id" in args:
        book_raw = args["book_id"]
        if book_raw is None:
            book_id = None
        elif isinstance(book_raw, str):
            cleaned_book = book_raw.strip()
            if not cleaned_book:
                raise ToolRuntimeError(
                    "参数 book_id 不能为空字符串", INVALID_ARGS
                )
            book_id = cleaned_book
        else:
            raise ToolRuntimeError(
                "参数 book_id 必须是字符串或 null", INVALID_ARGS
            )

    has_change = any(
        key in args
        for key in ("title", "summary", "body_markdown", "importance", "scope")
    )
    if not has_change:
        raise ToolRuntimeError(
            "至少需要提供 title、summary、body_markdown、importance 或 scope 之一",
            INVALID_ARGS,
        )
    if scope is None and book_id is not None:
        raise ToolRuntimeError(
            "指定 book_id 时必须同时指定 scope", INVALID_ARGS
        )
    if scope == "user":
        if book_id is not None:
            raise ToolRuntimeError(
                "scope 为 user 时不能指定 book_id", INVALID_ARGS
            )
    elif scope == "book":
        bound_book_id = _bound_book_id(context)
        if not book_id:
            raise ToolRuntimeError(
                "scope 为 book 时必须提供非空的 book_id", INVALID_ARGS
            )
        if bound_book_id is None or book_id != bound_book_id:
            raise ToolRuntimeError(
                "scope 为 book 时 book_id 必须是当前会话绑定的书",
                INVALID_ARGS,
            )
    return (
        page_id,
        base_version,
        reason,
        title,
        summary,
        body_markdown,
        importance,
        scope,
        book_id,
    )


def _build_update_memory_page(box: "MemoryAdminBox") -> ToolDefinition:
    allowed = {
        "page_id",
        "base_version",
        "title",
        "summary",
        "body_markdown",
        "importance",
        "scope",
        "book_id",
        "reason",
    }

    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _require_admin_context(context)
        _reject_unknown_args(args, allowed)
        (
            page_id,
            base_version,
            reason,
            title,
            summary,
            body_markdown,
            importance,
            scope,
            book_id,
        ) = _parse_update_page_args(args, context)
        page = _admin_call(
            box,
            context,
            lambda service, bound_book_id: service.admin_update_page(
                bound_book_id=bound_book_id,
                page_id=page_id,
                base_version=base_version,
                title=title,
                summary=summary,
                body_markdown=body_markdown,
                importance=importance,
                scope=scope,
                book_id=book_id,
                reason=reason,
            ),
        )
        return {
            "pageId": page.id,
            "title": page.title,
            "summary": page.summary,
            "scope": page.scope,
            "bookId": page.book_id,
            "origin": page.origin,
            "status": page.status,
            "importance": page.importance,
            "version": page.version,
            "previousVersion": base_version,
        }

    return ToolDefinition(
        name="update_memory_page",
        description=(
            "修改一条记忆页的标题、摘要、正文、重要度或作用域；只传需要改动的字段，"
            "必须带刚读取到的 base_version 与修改原因 reason。"
            "调用前先用中文向读者说明要改什么、为什么改，写操作会弹出确认卡片。"
        ),
        parameters=_UPDATE_PARAMETERS,
        output=ToolOutput(schema=_UPDATE_OUTPUT_SCHEMA, render=_render_update_page),
        execute=execute,
        timeout_s=ADMIN_TOOL_TIMEOUT_S,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("修改记忆页", "edit"),
        read_only=False,
        idempotent=False,
        destructive=False,
    )


# ---------------------------------------------------------------------------
# 工具 4：merge_memory_pages
# ---------------------------------------------------------------------------

_MERGE_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "target_page_id": {
            "type": "string",
            "description": "合并后保留的目标记忆页 id（必须在 page_ids 中）。",
        },
        "page_ids": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                f"参与合并的记忆页 id（2..{ADMIN_MERGE_MAX_PAGES} 个，不重复，含 target）。"
            ),
        },
        "versions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "pageId": {"type": "string"},
                    "version": {"type": "integer"},
                },
                "required": ["pageId", "version"],
            },
            "description": "与 page_ids 一一对应的当前版本列表（每项 {pageId, version}）。",
        },
        "title": {
            "type": "string",
            "description": (
                f"合并后的标题（非空，不超过 {memory_constants.B_TITLE_MAX_CHARS} 字）。"
            ),
        },
        "summary": {
            "type": "string",
            "description": (
                f"合并后的摘要（非空，不超过 {memory_constants.B_SUMMARY_MAX_CHARS} 字）。"
            ),
        },
        "body_markdown": {
            "type": "string",
            "description": (
                f"合并后的正文（非空，不超过 {memory_constants.B_BODY_MAX_CHARS} 字）。"
            ),
        },
        "importance": {
            "type": "integer",
            "description": (
                "合并后的重要度（可选，"
                f"{memory_constants.WIKI_IMPORTANCE_MIN}.."
                f"{memory_constants.WIKI_IMPORTANCE_MAX}；省略时取参与页面的最大值）。"
            ),
        },
        "reason": {
            "type": "string",
            "description": f"合并原因（必填，非空且不超过 {ADMIN_REASON_MAX_CHARS} 字）。",
        },
    },
    "required": [
        "target_page_id",
        "page_ids",
        "versions",
        "title",
        "summary",
        "body_markdown",
        "reason",
    ],
}

_MERGE_OUTPUT_PROPERTIES: dict[str, Any] = {
    "targetPageId": {"type": "string"},
    "targetVersion": {"type": "integer"},
    "previousVersion": {"type": "integer"},
    "retiredPageIds": {"type": "array", "items": {"type": "string"}},
    "title": {"type": "string"},
    "scope": {"type": "string"},
    "bookId": dict(_NULLABLE_STRING),
    "origin": {"type": "string"},
    "importance": {"type": "integer"},
}
_MERGE_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": _MERGE_OUTPUT_PROPERTIES,
    "required": list(_MERGE_OUTPUT_PROPERTIES),
}


def _render_merge_pages(
    _args: Mapping[str, Any], value: Any
) -> tuple[TextBlock, ...]:
    retired = "、".join(value["retiredPageIds"])
    return _render_lines(
        [
            f"已合并 {len(value['retiredPageIds'])} 页到《{value['title']}》"
            f"（{_scope_label(value['scope'])}，"
            f"v{value['previousVersion']}→v{value['targetVersion']}），"
            f"原页已进入可恢复的已遗忘状态：{retired}。"
        ]
    )


def _parse_merge_page_ids(
    args: Mapping[str, Any], target_page_id: str
) -> tuple[list[str], set[str]]:
    if "page_ids" not in args:
        raise ToolRuntimeError("缺少必填参数 page_ids", INVALID_ARGS)
    raw_page_ids = args["page_ids"]
    if not isinstance(raw_page_ids, (list, tuple)):
        raise ToolRuntimeError("参数 page_ids 必须是字符串数组", INVALID_ARGS)
    page_ids: list[str] = []
    seen_ids: set[str] = set()
    for raw_id in raw_page_ids:
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise ToolRuntimeError(
                "参数 page_ids 中每一项都必须是非空字符串", INVALID_ARGS
            )
        cleaned_id = raw_id.strip()
        if cleaned_id in seen_ids:
            raise ToolRuntimeError(
                "参数 page_ids 不能包含重复的记忆页", INVALID_ARGS
            )
        seen_ids.add(cleaned_id)
        page_ids.append(cleaned_id)
    if not (2 <= len(page_ids) <= ADMIN_MERGE_MAX_PAGES):
        raise ToolRuntimeError(
            "参数 page_ids 的数量必须在 2 到 "
            f"{ADMIN_MERGE_MAX_PAGES} 之间",
            INVALID_ARGS,
        )
    if target_page_id not in seen_ids:
        raise ToolRuntimeError(
            "参数 target_page_id 必须在 page_ids 中", INVALID_ARGS
        )
    return page_ids, seen_ids


def _parse_merge_versions(
    args: Mapping[str, Any], page_ids: list[str], seen_ids: set[str]
) -> tuple[dict[str, int], list[tuple[str, int]]]:
    if "versions" not in args:
        raise ToolRuntimeError("缺少必填参数 versions", INVALID_ARGS)
    raw_versions = args["versions"]
    if not isinstance(raw_versions, (list, tuple)):
        raise ToolRuntimeError(
            "参数 versions 必须是 {pageId, version} 数组", INVALID_ARGS
        )
    version_by_id: dict[str, int] = {}
    version_tuples: list[tuple[str, int]] = []
    for item in raw_versions:
        if not isinstance(item, Mapping):
            raise ToolRuntimeError(
                "参数 versions 的每一项必须是 {pageId, version} 对象",
                INVALID_ARGS,
            )
        if set(item.keys()) != {"pageId", "version"}:
            raise ToolRuntimeError(
                "参数 versions 的每一项必须且只能包含 pageId 与 version",
                INVALID_ARGS,
            )
        raw_pid = item["pageId"]
        raw_ver = item["version"]
        if not isinstance(raw_pid, str) or not raw_pid.strip():
            raise ToolRuntimeError(
                "参数 versions 中的 pageId 必须是非空字符串", INVALID_ARGS
            )
        if type(raw_ver) is not int or raw_ver < 1:
            raise ToolRuntimeError(
                "参数 versions 中的 version 必须是正整数", INVALID_ARGS
            )
        cleaned_pid = raw_pid.strip()
        if cleaned_pid in version_by_id:
            raise ToolRuntimeError(
                "参数 versions 不能包含重复的 pageId", INVALID_ARGS
            )
        version_by_id[cleaned_pid] = raw_ver
        version_tuples.append((cleaned_pid, raw_ver))
    if len(version_tuples) != len(page_ids) or set(version_by_id) != seen_ids:
        raise ToolRuntimeError(
            "参数 versions 必须与 page_ids 一一对应", INVALID_ARGS
        )
    return version_by_id, version_tuples


def _build_merge_memory_pages(box: "MemoryAdminBox") -> ToolDefinition:
    allowed = {
        "target_page_id",
        "page_ids",
        "versions",
        "title",
        "summary",
        "body_markdown",
        "importance",
        "reason",
    }

    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _require_admin_context(context)
        _reject_unknown_args(args, allowed)

        target_page_id = _require_text(args, "target_page_id")
        page_ids, seen_ids = _parse_merge_page_ids(args, target_page_id)
        version_by_id, version_tuples = _parse_merge_versions(
            args, page_ids, seen_ids
        )

        title = _require_text(
            args, "title", max_chars=memory_constants.B_TITLE_MAX_CHARS
        )
        summary = _require_text(
            args, "summary", max_chars=memory_constants.B_SUMMARY_MAX_CHARS
        )
        body_markdown = _require_text(
            args, "body_markdown", max_chars=memory_constants.B_BODY_MAX_CHARS
        )
        importance = _optional_importance(args)
        reason = _require_reason(args)

        target_page, retired_sources = _admin_call(
            box,
            context,
            lambda service, bound_book_id: service.admin_merge_pages(
                bound_book_id=bound_book_id,
                page_ids=list(page_ids),
                versions=version_tuples,
                target_page_id=target_page_id,
                title=title,
                summary=summary,
                body_markdown=body_markdown,
                importance=importance,
                reason=reason,
            ),
        )
        del retired_sources  # 顺序由输入 page_ids 决定，见下方 retiredPageIds
        retired_page_ids = [pid for pid in page_ids if pid != target_page_id]
        return {
            "targetPageId": target_page.id,
            "targetVersion": target_page.version,
            "previousVersion": version_by_id[target_page_id],
            "retiredPageIds": retired_page_ids,
            "title": target_page.title,
            "scope": target_page.scope,
            "bookId": target_page.book_id,
            "origin": target_page.origin,
            "importance": target_page.importance,
        }

    return ToolDefinition(
        name="merge_memory_pages",
        description=(
            "把 2 到 8 条重复或相关的记忆页合并到 target_page_id：目标页更新为合并后的内容，"
            "其余源页进入可恢复的已遗忘状态，证据合并去重保留。"
            "调用前必须先读齐所有页面并提供每个页面的最新版本 versions。"
        ),
        parameters=_MERGE_PARAMETERS,
        output=ToolOutput(schema=_MERGE_OUTPUT_SCHEMA, render=_render_merge_pages),
        execute=execute,
        timeout_s=ADMIN_TOOL_TIMEOUT_S,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("合并记忆页", "edit"),
        read_only=False,
        idempotent=False,
        destructive=True,
    )


# ---------------------------------------------------------------------------
# 工具 5/6：retire_memory_page / restore_memory_page
# ---------------------------------------------------------------------------

_PAGE_ACTION_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "page_id": {"type": "string", "description": "目标记忆页 id。"},
        "base_version": {
            "type": "integer",
            "description": "刚读取到的记忆页最新版本号（必须 ≥ 1）。",
        },
        "reason": {
            "type": "string",
            "description": f"原因（必填，非空且不超过 {ADMIN_REASON_MAX_CHARS} 字）。",
        },
    },
    "required": ["page_id", "base_version", "reason"],
}

_PAGE_ACTION_OUTPUT_PROPERTIES: dict[str, Any] = {
    "pageId": {"type": "string"},
    "title": {"type": "string"},
    "status": {"type": "string"},
    "version": {"type": "integer"},
    "previousVersion": {"type": "integer"},
}
_PAGE_ACTION_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": _PAGE_ACTION_OUTPUT_PROPERTIES,
    "required": list(_PAGE_ACTION_OUTPUT_PROPERTIES),
}

_RETIRE_ALLOWED = {"page_id", "base_version", "reason"}


def _render_retire_page(
    _args: Mapping[str, Any], value: Any
) -> tuple[TextBlock, ...]:
    return _render_lines(
        [
            f"已遗忘记忆页《{value['title']}》"
            f"（v{value['previousVersion']}→v{value['version']}）。"
            "之后书友不会再检索到它；需要时可以恢复。"
        ]
    )


def _render_restore_page(
    _args: Mapping[str, Any], value: Any
) -> tuple[TextBlock, ...]:
    return _render_lines(
        [
            f"已恢复记忆页《{value['title']}》"
            f"（v{value['previousVersion']}→v{value['version']}）。"
        ]
    )


def _build_retire_memory_page(box: "MemoryAdminBox") -> ToolDefinition:
    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _require_admin_context(context)
        _reject_unknown_args(args, _RETIRE_ALLOWED)
        page_id = _require_text(args, "page_id")
        base_version = _require_positive_int(args, "base_version")
        reason = _require_reason(args)

        page = _admin_call(
            box,
            context,
            lambda service, bound_book_id: service.admin_retire_page(
                bound_book_id=bound_book_id,
                page_id=page_id,
                base_version=base_version,
                reason=reason,
            ),
        )
        return {
            "pageId": page.id,
            "title": page.title,
            "status": page.status,
            "version": page.version,
            "previousVersion": base_version,
        }

    return ToolDefinition(
        name="retire_memory_page",
        description=(
            "可恢复地遗忘一条记忆页：之后书友不会再在目录、检索或推荐中看到它，"
            "但内容、证据与修订历史保留，可随时恢复；不提供物理删除。"
            "必须带刚读取到的 base_version 与原因 reason；调用前先用中文说明。"
        ),
        parameters=_PAGE_ACTION_PARAMETERS,
        output=ToolOutput(schema=_PAGE_ACTION_OUTPUT_SCHEMA, render=_render_retire_page),
        execute=execute,
        timeout_s=ADMIN_TOOL_TIMEOUT_S,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("遗忘记忆页", "edit"),
        read_only=False,
        idempotent=False,
        destructive=True,
    )


def _build_restore_memory_page(box: "MemoryAdminBox") -> ToolDefinition:
    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _require_admin_context(context)
        _reject_unknown_args(args, _RETIRE_ALLOWED)
        page_id = _require_text(args, "page_id")
        base_version = _require_positive_int(args, "base_version")
        reason = _require_reason(args)

        page = _admin_call(
            box,
            context,
            lambda service, bound_book_id: service.admin_restore_page(
                bound_book_id=bound_book_id,
                page_id=page_id,
                base_version=base_version,
                reason=reason,
            ),
        )
        return {
            "pageId": page.id,
            "title": page.title,
            "status": page.status,
            "version": page.version,
            "previousVersion": base_version,
        }

    return ToolDefinition(
        name="restore_memory_page",
        description=(
            "恢复一条休眠或已遗忘的记忆页，使其重新生效并回到书友可检索范围。"
            "必须带刚读取到的 base_version 与原因 reason；调用前先用中文说明。"
        ),
        parameters=_PAGE_ACTION_PARAMETERS,
        output=ToolOutput(
            schema=_PAGE_ACTION_OUTPUT_SCHEMA, render=_render_restore_page
        ),
        execute=execute,
        timeout_s=ADMIN_TOOL_TIMEOUT_S,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("恢复记忆页", "edit"),
        read_only=False,
        idempotent=False,
        destructive=False,
    )


# ---------------------------------------------------------------------------
# 工具 7：revert_memory_page
# ---------------------------------------------------------------------------

_REVERT_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "page_id": {"type": "string", "description": "目标记忆页 id。"},
        "base_version": {
            "type": "integer",
            "description": "刚读取到的记忆页最新版本号（必须 ≥ 1）。",
        },
        "target_version": {
            "type": "integer",
            "description": "要回退到的旧版本号（必须 ≥ 1 且小于 base_version）。",
        },
        "reason": {
            "type": "string",
            "description": f"回退原因（必填，非空且不超过 {ADMIN_REASON_MAX_CHARS} 字）。",
        },
    },
    "required": ["page_id", "base_version", "target_version", "reason"],
}

_REVERT_OUTPUT_PROPERTIES: dict[str, Any] = {
    "pageId": {"type": "string"},
    "title": {"type": "string"},
    "version": {"type": "integer"},
    "previousVersion": {"type": "integer"},
    "restoredFromVersion": {"type": "integer"},
}
_REVERT_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": _REVERT_OUTPUT_PROPERTIES,
    "required": list(_REVERT_OUTPUT_PROPERTIES),
}


def _render_revert_page(
    _args: Mapping[str, Any], value: Any
) -> tuple[TextBlock, ...]:
    return _render_lines(
        [
            f"已将记忆页《{value['title']}》的标题/摘要/正文"
            f"改回 v{value['restoredFromVersion']}（当前 v{value['version']}）；"
            "作用域与重要度保持不变。"
        ]
    )


def _build_revert_memory_page(box: "MemoryAdminBox") -> ToolDefinition:
    allowed = {"page_id", "base_version", "target_version", "reason"}

    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _require_admin_context(context)
        _reject_unknown_args(args, allowed)
        page_id = _require_text(args, "page_id")
        base_version = _require_positive_int(args, "base_version")
        target_version = _require_positive_int(args, "target_version")
        if target_version >= base_version:
            raise ToolRuntimeError(
                "参数 target_version 必须小于 base_version", INVALID_ARGS
            )
        reason = _require_reason(args)

        page = _admin_call(
            box,
            context,
            lambda service, bound_book_id: service.admin_revert_page(
                bound_book_id=bound_book_id,
                page_id=page_id,
                base_version=base_version,
                target_version=target_version,
                reason=reason,
            ),
        )
        return {
            "pageId": page.id,
            "title": page.title,
            "version": page.version,
            "previousVersion": base_version,
            "restoredFromVersion": target_version,
        }

    return ToolDefinition(
        name="revert_memory_page",
        description=(
            "把一条记忆页的标题、摘要、正文改回某个旧版本的内容；只恢复这三项，"
            "作用域与重要度保持不变，并生成新的修订记录。"
            "必须带刚读取到的 base_version、更小的 target_version 与原因 reason。"
        ),
        parameters=_REVERT_PARAMETERS,
        output=ToolOutput(schema=_REVERT_OUTPUT_SCHEMA, render=_render_revert_page),
        execute=execute,
        timeout_s=ADMIN_TOOL_TIMEOUT_S,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("回退记忆页", "edit"),
        read_only=False,
        idempotent=False,
        destructive=False,
    )


# ---------------------------------------------------------------------------
# 记忆点管理员工具（list/read/update/retire/restore/revert_memory_point）
# ---------------------------------------------------------------------------

_POINT_SUMMARY_SCHEMA: dict[str, Any] = {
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
    ],
}


def _point_summary_payload(point: Any) -> dict[str, Any]:
    return {
        "pointId": point.id,
        "scope": point.scope,
        "bookId": point.book_id,
        "content": point.content,
        "importance": point.importance,
        "status": point.status,
        "version": point.version,
        "updatedAtMs": point.updated_at_ms,
    }


_POINT_LIST_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "scope": {
            "type": "string",
            "enum": ["context", "user", "book"],
            "description": "查看范围：context 当前书及跨书通用（默认）；user 仅跨书通用；book 仅当前书。",
        },
        "status": {
            "type": "string",
            "enum": ["all", "active", "dormant", "retired"],
            "description": "按状态筛选：all 全部（默认）、active 启用、dormant 休眠、retired 已遗忘。",
        },
        "limit": {
            "type": "integer",
            "description": (
                f"每页返回条数（默认 {ADMIN_LIST_PAGES_DEFAULT_LIMIT}，"
                f"范围 1..{ADMIN_LIST_PAGES_MAX_LIMIT}）。"
            ),
        },
        "offset": {
            "type": "integer",
            "description": "从第几条开始返回（0-based，默认 0）。",
        },
    },
}

_POINT_LIST_OUTPUT_PROPERTIES: dict[str, Any] = {
    "scope": {"type": "string"},
    "bookId": dict(_NULLABLE_STRING),
    "status": {"type": "string"},
    "total": {"type": "integer"},
    "limit": {"type": "integer"},
    "offset": {"type": "integer"},
    "points": {"type": "array", "items": _POINT_SUMMARY_SCHEMA},
}
_POINT_LIST_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": _POINT_LIST_OUTPUT_PROPERTIES,
    "required": list(_POINT_LIST_OUTPUT_PROPERTIES),
}


def _render_list_points(
    _args: Mapping[str, Any], value: Any
) -> tuple[TextBlock, ...]:
    lines = [
        f"当前范围：{_list_scope_label(value['scope'])}；"
        f"状态：{_status_label(value['status'])}；"
        f"共 {value['total']} 条记忆点"
        f"（limit={value['limit']}，offset={value['offset']}）。"
    ]
    points = value["points"]
    if not points:
        lines.append("没有符合条件的记忆点。")
        return _render_lines(lines)
    for point in points:
        lines.append(
            f"- [{point['pointId']}]（{_scope_label(point['scope'])}，"
            f"{_status_label(point['status'])}，重要度 {point['importance']}，"
            f"v{point['version']}）：{point['content']}"
        )
    return _render_lines(lines)


def _build_list_memory_points(box: "MemoryAdminBox") -> ToolDefinition:
    allowed = {"scope", "status", "limit", "offset"}

    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _require_admin_context(context)
        _reject_unknown_args(args, allowed)
        scope = args.get("scope", "context")
        if not isinstance(scope, str) or scope not in ("context", "user", "book"):
            raise ToolRuntimeError(
                "参数 scope 只能是 context、user 或 book", INVALID_ARGS
            )
        status = args.get("status", "all")
        if not isinstance(status, str) or status not in (
            "all",
            "active",
            "dormant",
            "retired",
        ):
            raise ToolRuntimeError(
                "参数 status 只能是 all、active、dormant 或 retired", INVALID_ARGS
            )
        limit = args.get("limit", ADMIN_LIST_PAGES_DEFAULT_LIMIT)
        if type(limit) is not int or not (1 <= limit <= ADMIN_LIST_PAGES_MAX_LIMIT):
            raise ToolRuntimeError(
                f"参数 limit 必须是 1 到 {ADMIN_LIST_PAGES_MAX_LIMIT} 之间的整数",
                INVALID_ARGS,
            )
        offset = args.get("offset", 0)
        if type(offset) is not int or offset < 0:
            raise ToolRuntimeError("参数 offset 必须是非负整数", INVALID_ARGS)

        points, total = _admin_call(
            box,
            context,
            lambda service, bound_book_id: service.admin_list_points(
                bound_book_id=bound_book_id,
                scope=scope,
                status=status,
                limit=limit,
                offset=offset,
            ),
        )
        return {
            "scope": scope,
            "bookId": _bound_book_id(context),
            "status": status,
            "total": int(total),
            "limit": limit,
            "offset": offset,
            "points": [_point_summary_payload(point) for point in points],
        }

    return ToolDefinition(
        name="list_memory_points",
        description=(
            "分页列出当前管理范围内的独立记忆点（按 scope、status 过滤），"
            "返回每条记忆点的 point_id、作用域、内容、重要度、状态与版本。"
            "修改、遗忘、恢复或回退记忆点前先用它查明目标 point_id 与最新版本。"
        ),
        parameters=_POINT_LIST_PARAMETERS,
        output=ToolOutput(schema=_POINT_LIST_OUTPUT_SCHEMA, render=_render_list_points),
        execute=execute,
        timeout_s=ADMIN_TOOL_TIMEOUT_S,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("查看记忆点列表", "read"),
        read_only=True,
        idempotent=True,
    )


_READ_POINT_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "point_id": {
            "type": "string",
            "description": "要读取的记忆点 id（来自 list_memory_points）。",
        },
    },
    "required": ["point_id"],
}

_READ_POINT_OUTPUT_PROPERTIES: dict[str, Any] = {
    "pointId": {"type": "string"},
    "scope": {"type": "string"},
    "bookId": dict(_NULLABLE_STRING),
    "content": {"type": "string"},
    "importance": {"type": "integer"},
    "status": {"type": "string"},
    "version": {"type": "integer"},
    "updatedAtMs": {"type": "integer"},
    "evidence": {
        "type": "array",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "version": {"type": "integer"},
                "messageId": {"type": "integer"},
                "quote": {"type": "string"},
                "createdAtMs": {"type": "integer"},
            },
            "required": ["version", "messageId", "quote", "createdAtMs"],
        },
    },
    "revisions": {
        "type": "array",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "version": {"type": "integer"},
                "action": {"type": "string"},
                "actor": {"type": "string"},
                "reason": {"type": "string"},
                "createdAtMs": {"type": "integer"},
                "snapshotContent": {"type": "string"},
                "snapshotImportance": {"type": "integer"},
            },
            "required": [
                "version",
                "action",
                "actor",
                "reason",
                "createdAtMs",
                "snapshotContent",
                "snapshotImportance",
            ],
        },
    },
}
_READ_POINT_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": _READ_POINT_OUTPUT_PROPERTIES,
    "required": list(_READ_POINT_OUTPUT_PROPERTIES),
}


def _render_read_point(
    _args: Mapping[str, Any], value: Any
) -> tuple[TextBlock, ...]:
    lines = [
        f"记忆点 {value['pointId']}（{_scope_label(value['scope'])}，"
        f"{_status_label(value['status'])}，重要度 {value['importance']}，"
        f"版本 v{value['version']}）",
        value["content"],
        "",
        "依据原话：",
    ]
    evidence = value["evidence"]
    if evidence:
        for item in evidence:
            lines.append(
                f"- v{item['version']} [msg {item['messageId']}] {item['quote']}"
            )
    else:
        lines.append("（暂无原话证据）")
    lines.append("")
    lines.append("修订记录：")
    revisions = value["revisions"]
    if revisions:
        for revision in revisions:
            lines.append(
                f"- v{revision['version']} {revision['action']}"
                f"（{revision['actor']}）：{revision['reason']}"
            )
    else:
        lines.append("（暂无修订记录）")
    return _render_lines(lines)


def _build_read_memory_point(box: "MemoryAdminBox") -> ToolDefinition:
    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _require_admin_context(context)
        _reject_unknown_args(args, {"point_id"})
        point_id = _require_text(args, "point_id")
        point, evidence_items, revision_items = _admin_call(
            box,
            context,
            lambda service, bound_book_id: service.admin_read_point(
                bound_book_id=bound_book_id, point_id=point_id
            ),
        )
        payload = _point_summary_payload(point)
        payload["evidence"] = [
            {
                "version": item.version,
                "messageId": item.message_id,
                "quote": item.quote,
                "createdAtMs": item.created_at_ms,
            }
            for item in evidence_items
        ]
        payload["revisions"] = [
            {
                "version": revision.version,
                "action": revision.action,
                "actor": revision.actor,
                "reason": revision.reason,
                "createdAtMs": revision.created_at_ms,
                "snapshotContent": revision.snapshot_content,
                "snapshotImportance": revision.snapshot_importance,
            }
            for revision in revision_items
        ]
        return payload

    return ToolDefinition(
        name="read_memory_point",
        description=(
            "按 point_id 读取一条独立记忆点的完整内容、原话证据与最近修订记录；"
            "只读，不强化访问计数，也不修改任何状态。"
        ),
        parameters=_READ_POINT_PARAMETERS,
        output=ToolOutput(schema=_READ_POINT_OUTPUT_SCHEMA, render=_render_read_point),
        execute=execute,
        timeout_s=ADMIN_TOOL_TIMEOUT_S,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("读取记忆点", "read"),
        read_only=True,
        idempotent=True,
    )


_POINT_UPDATE_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "point_id": {"type": "string", "description": "要修改的记忆点 id。"},
        "base_version": {
            "type": "integer",
            "description": "刚读取到的记忆点最新版本号（必须 ≥ 1）。",
        },
        "content": {
            "type": "string",
            "description": (
                "新内容（可选，去空白后非空且不超过 "
                f"{memory_constants.MEMORY_POINT_CONTENT_MAX_CHARS} 字）。"
            ),
        },
        "importance": {
            "type": "integer",
            "description": (
                f"新重要度（可选，{memory_constants.WIKI_IMPORTANCE_MIN}.."
                f"{memory_constants.WIKI_IMPORTANCE_MAX} 的整数）。"
            ),
        },
        "reason": {
            "type": "string",
            "description": f"修改原因（必填，非空且不超过 {ADMIN_REASON_MAX_CHARS} 字）。",
        },
    },
    "required": ["point_id", "base_version", "reason"],
}
_POINT_ACTION_OUTPUT_PROPERTIES: dict[str, Any] = {
    "pointId": {"type": "string"},
    "content": {"type": "string"},
    "importance": {"type": "integer"},
    "status": {"type": "string"},
    "version": {"type": "integer"},
    "previousVersion": {"type": "integer"},
}
_POINT_ACTION_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": _POINT_ACTION_OUTPUT_PROPERTIES,
    "required": list(_POINT_ACTION_OUTPUT_PROPERTIES),
}


def _build_update_memory_point(box: "MemoryAdminBox") -> ToolDefinition:
    allowed = {"point_id", "base_version", "content", "importance", "reason"}

    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _require_admin_context(context)
        _reject_unknown_args(args, allowed)
        point_id = _require_text(args, "point_id")
        base_version = _require_positive_int(args, "base_version")
        content = _optional_text(
            args,
            "content",
            max_chars=memory_constants.MEMORY_POINT_CONTENT_MAX_CHARS,
        )
        importance = _optional_importance(args)
        if content is None and importance is None:
            raise ToolRuntimeError("至少需要提供 content 或 importance 之一", INVALID_ARGS)
        reason = _require_reason(args)
        point = _admin_call(
            box,
            context,
            lambda service, bound_book_id: service.admin_update_point(
                bound_book_id=bound_book_id,
                point_id=point_id,
                base_version=base_version,
                content=content,
                importance=importance,
                reason=reason,
            ),
        )
        return {
            "pointId": point.id,
            "content": point.content,
            "importance": point.importance,
            "status": point.status,
            "version": point.version,
            "previousVersion": base_version,
        }

    return ToolDefinition(
        name="update_memory_point",
        description=(
            "修改一条独立记忆点的内容或重要度；只传需要改动的字段，未传字段保持原值，"
            "必须带刚读取到的 base_version 与原因 reason；调用前先用中文说明。"
        ),
        parameters=_POINT_UPDATE_PARAMETERS,
        output=ToolOutput(
            schema=_POINT_ACTION_OUTPUT_SCHEMA,
            render=lambda _a, v: _render_lines(
                [
                    f"已更新记忆点 v{v['previousVersion']} → v{v['version']}"
                    f"（重要度 {v['importance']}）：{v['content']}"
                ]
            ),
        ),
        execute=execute,
        timeout_s=ADMIN_TOOL_TIMEOUT_S,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("修改记忆点", "edit"),
        read_only=False,
        idempotent=False,
        destructive=False,
    )


_POINT_ACTION_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "point_id": {"type": "string", "description": "目标记忆点 id。"},
        "base_version": {
            "type": "integer",
            "description": "刚读取到的记忆点最新版本号（必须 ≥ 1）。",
        },
        "reason": {
            "type": "string",
            "description": f"原因（必填，非空且不超过 {ADMIN_REASON_MAX_CHARS} 字）。",
        },
    },
    "required": ["point_id", "base_version", "reason"],
}


def _build_retire_memory_point(box: "MemoryAdminBox") -> ToolDefinition:
    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _require_admin_context(context)
        _reject_unknown_args(args, {"point_id", "base_version", "reason"})
        point_id = _require_text(args, "point_id")
        base_version = _require_positive_int(args, "base_version")
        reason = _require_reason(args)
        point = _admin_call(
            box,
            context,
            lambda service, bound_book_id: service.admin_retire_point(
                bound_book_id=bound_book_id,
                point_id=point_id,
                base_version=base_version,
                reason=reason,
            ),
        )
        return {
            "pointId": point.id,
            "content": point.content,
            "importance": point.importance,
            "status": point.status,
            "version": point.version,
            "previousVersion": base_version,
        }

    return ToolDefinition(
        name="retire_memory_point",
        description=(
            "可恢复地遗忘一条独立记忆点：之后书友不会再在上下文、检索或推荐中看到它，"
            "但内容、证据与修订历史保留，可随时恢复；不提供物理删除。"
            "必须带刚读取到的 base_version 与原因 reason；调用前先用中文说明。"
        ),
        parameters=_POINT_ACTION_PARAMETERS,
        output=ToolOutput(
            schema=_POINT_ACTION_OUTPUT_SCHEMA,
            render=lambda _a, v: _render_lines(
                [f"已遗忘记忆点 {v['pointId']}（v{v['version']}），可随时恢复。"]
            ),
        ),
        execute=execute,
        timeout_s=ADMIN_TOOL_TIMEOUT_S,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("遗忘记忆点", "edit"),
        read_only=False,
        idempotent=False,
        destructive=True,
    )


def _build_restore_memory_point(box: "MemoryAdminBox") -> ToolDefinition:
    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _require_admin_context(context)
        _reject_unknown_args(args, {"point_id", "base_version", "reason"})
        point_id = _require_text(args, "point_id")
        base_version = _require_positive_int(args, "base_version")
        reason = _require_reason(args)
        point = _admin_call(
            box,
            context,
            lambda service, bound_book_id: service.admin_restore_point(
                bound_book_id=bound_book_id,
                point_id=point_id,
                base_version=base_version,
                reason=reason,
            ),
        )
        return {
            "pointId": point.id,
            "content": point.content,
            "importance": point.importance,
            "status": point.status,
            "version": point.version,
            "previousVersion": base_version,
        }

    return ToolDefinition(
        name="restore_memory_point",
        description=(
            "恢复一条休眠或已遗忘的记忆点，使其重新生效并回到书友可读范围。"
            "必须带刚读取到的 base_version 与原因 reason；调用前先用中文说明。"
        ),
        parameters=_POINT_ACTION_PARAMETERS,
        output=ToolOutput(
            schema=_POINT_ACTION_OUTPUT_SCHEMA,
            render=lambda _a, v: _render_lines(
                [f"已恢复记忆点 {v['pointId']}（当前 v{v['version']}）。"]
            ),
        ),
        execute=execute,
        timeout_s=ADMIN_TOOL_TIMEOUT_S,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("恢复记忆点", "edit"),
        read_only=False,
        idempotent=False,
        destructive=False,
    )


_POINT_REVERT_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "point_id": {"type": "string", "description": "目标记忆点 id。"},
        "base_version": {
            "type": "integer",
            "description": "刚读取到的记忆点最新版本号（必须 ≥ 1）。",
        },
        "target_version": {
            "type": "integer",
            "description": "要回退到的旧版本号（必须 ≥ 1 且小于 base_version）。",
        },
        "reason": {
            "type": "string",
            "description": f"回退原因（必填，非空且不超过 {ADMIN_REASON_MAX_CHARS} 字）。",
        },
    },
    "required": ["point_id", "base_version", "target_version", "reason"],
}
_POINT_REVERT_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "pointId": {"type": "string"},
        "content": {"type": "string"},
        "importance": {"type": "integer"},
        "status": {"type": "string"},
        "version": {"type": "integer"},
        "previousVersion": {"type": "integer"},
        "restoredFromVersion": {"type": "integer"},
    },
    "required": [
        "pointId",
        "content",
        "importance",
        "status",
        "version",
        "previousVersion",
        "restoredFromVersion",
    ],
}


def _build_revert_memory_point(box: "MemoryAdminBox") -> ToolDefinition:
    allowed = {"point_id", "base_version", "target_version", "reason"}

    def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        _require_admin_context(context)
        _reject_unknown_args(args, allowed)
        point_id = _require_text(args, "point_id")
        base_version = _require_positive_int(args, "base_version")
        target_version = _require_positive_int(args, "target_version")
        if target_version >= base_version:
            raise ToolRuntimeError(
                "参数 target_version 必须小于 base_version", INVALID_ARGS
            )
        reason = _require_reason(args)
        point = _admin_call(
            box,
            context,
            lambda service, bound_book_id: service.admin_revert_point(
                bound_book_id=bound_book_id,
                point_id=point_id,
                base_version=base_version,
                target_version=target_version,
                reason=reason,
            ),
        )
        return {
            "pointId": point.id,
            "content": point.content,
            "importance": point.importance,
            "status": point.status,
            "version": point.version,
            "previousVersion": base_version,
            "restoredFromVersion": target_version,
        }

    return ToolDefinition(
        name="revert_memory_point",
        description=(
            "把一条记忆点的内容与重要度改回某个旧版本的状态，并生成新的修订记录。"
            "必须带刚读取到的 base_version、更小的 target_version 与原因 reason。"
        ),
        parameters=_POINT_REVERT_PARAMETERS,
        output=ToolOutput(
            schema=_POINT_REVERT_OUTPUT_SCHEMA,
            render=lambda _a, v: _render_lines(
                [
                    f"已将记忆点 {v['pointId']} 回退到 v{v['restoredFromVersion']} 的内容"
                    f"（当前 v{v['version']}，重要度 {v['importance']}）。"
                ]
            ),
        ),
        execute=execute,
        timeout_s=ADMIN_TOOL_TIMEOUT_S,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("回退记忆点", "edit"),
        read_only=False,
        idempotent=False,
        destructive=False,
    )


def build_memory_admin_tools(
    box: "MemoryAdminBox",
) -> tuple[ToolDefinition, ...]:
    """按固定顺序构造 13 个管理员专属工具（不包含共享只读工具）。"""
    return (
        _build_list_memory_pages(box),
        _build_list_memory_points(box),
        _build_read_memory_page(box),
        _build_read_memory_point(box),
        _build_update_memory_page(box),
        _build_merge_memory_pages(box),
        _build_retire_memory_page(box),
        _build_restore_memory_page(box),
        _build_revert_memory_page(box),
        _build_update_memory_point(box),
        _build_retire_memory_point(box),
        _build_restore_memory_point(box),
        _build_revert_memory_point(box),
    )


__all__ = ["build_memory_admin_tools"]
