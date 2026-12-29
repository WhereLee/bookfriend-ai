"""记忆系统 HTTP 可观测接口（Spec v2 §10.6 / §12）。

全部端点通过闭包捕获 ``MemoryRuntimeBox``；错误统一抛 ``LocalError``，
由 ``local/server.py`` 的统一错误信封渲染。参数非法手工校验（不依赖 Pydantic
自动 422），读取异常显式转 503，绝不返回假空态。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from bookfriend.local.errors import LocalError

from . import constants
from .repo import MemoryPageNotFoundError

if TYPE_CHECKING:  # pragma: no cover - 仅供类型检查，避免与 lifecycle 循环导入
    from .lifecycle import MemoryRuntimeBox

log = logging.getLogger(__name__)

_UNAVAILABLE_MESSAGE = "记忆服务暂不可用，请稍后重试。"
_INVALID_INPUT_MESSAGE = "记忆请求参数不合法。"
_PAGE_NOT_FOUND_MESSAGE = "未找到指定的记忆页，或该页已失效。"
_EXTRACT_ACCEPTED_MESSAGE = "已触发后台记忆整理，可通过 /api/memory/status 查看进度"

_ALLOWED_SCOPES = ("user", "book")
_ALLOWED_STATUSES = ("active", "dormant", "retired")
_REVIEW_UNAVAILABLE_MESSAGE = "触发记忆复习失败，请稍后重试。"
_REVIEW_REPORT_KEYS = (
    "evaluated",
    "dormantCount",
    "dormantPageIds",
    "skippedExplicit",
    "skippedConflicts",
)

_STATS_ZERO: Mapping[str, int] = {
    "totalConversations": 0,
    "unprocessedMessages": 0,
    "activeWikiPages": 0,
    "userWikiPages": 0,
    "bookWikiPages": 0,
    "explicitWikiPages": 0,
}


def _disabled_status_payload(box: "MemoryRuntimeBox") -> dict[str, Any]:
    del box
    return {
        "enabled": False,
        "workerAlive": False,
        "pendingIngestSessions": 0,
        "ingestErrors": [],
        "stats": dict(_STATS_ZERO),
        "cooldown": {"active": False, "untilMs": None, "lastError": None},
        "lastWorkerError": None,
    }


def _require_service(box: "MemoryRuntimeBox") -> Any:
    if box.settings.enabled is False:
        raise LocalError(_UNAVAILABLE_MESSAGE, code="MEMORY_UNAVAILABLE")
    service = box.service
    if service is None:
        raise LocalError(_UNAVAILABLE_MESSAGE, code="MEMORY_UNAVAILABLE")
    return service


def _invalid_input(message: str = _INVALID_INPUT_MESSAGE) -> LocalError:
    return LocalError(message, code="MEMORY_INVALID_INPUT")


def _parse_optional_enum(raw: str | None, name: str, allowed: tuple[str, ...]) -> str | None:
    if raw is None:
        return None
    if raw not in allowed:
        raise _invalid_input(f"参数 {name} 只能是 {'/'.join(allowed)}")
    return raw


def _parse_int(raw: str | None, *, name: str, minimum: int, maximum: int | None) -> int | None:
    if raw is None:
        return None
    text = raw.strip()
    try:
        value = int(text)
    except (TypeError, ValueError):
        raise _invalid_input(f"参数 {name} 必须是整数") from None
    if value < minimum or (maximum is not None and value > maximum):
        if maximum is None:
            raise _invalid_input(f"参数 {name} 不能小于 {minimum}")
        raise _invalid_input(f"参数 {name} 必须在 {minimum}..{maximum} 之间")
    return value


def _backend_unavailable(message: str, exc: BaseException) -> LocalError:
    log.warning("memory http backend failure: %s", type(exc).__name__)
    return LocalError(message, code="MEMORY_UNAVAILABLE")


def _review_report_payload(report: Any) -> dict[str, Any]:
    """把门面返回的 ReviewReport（或已成形报告 dict）显式转成固定 5 键响应。

    无法识别或字段非法时上抛 ``LocalError``，绝不返回假成功的空报告。
    """
    if isinstance(report, Mapping) and all(
        key in report for key in _REVIEW_REPORT_KEYS
    ):
        return {
            "evaluated": int(report["evaluated"]),
            "dormantCount": int(report["dormantCount"]),
            "dormantPageIds": [str(item) for item in report["dormantPageIds"]],
            "dormantPointIds": [
                str(item) for item in report.get("dormantPointIds", [])
            ],
            "skippedExplicit": int(report["skippedExplicit"]),
            "skippedConflicts": int(report["skippedConflicts"]),
        }
    attribute_names = (
        "evaluated",
        "dormant_ids",
        "skipped_explicit",
        "skipped_conflicts",
    )
    if all(hasattr(report, name) for name in attribute_names):
        dormant_ids = [str(item) for item in report.dormant_ids]
        return {
            "evaluated": int(report.evaluated),
            "dormantCount": len(dormant_ids),
            "dormantPageIds": dormant_ids,
            "dormantPointIds": [
                str(item) for item in getattr(report, "dormant_point_ids", ())
            ],
            "skippedExplicit": int(report.skipped_explicit),
            "skippedConflicts": int(report.skipped_conflicts),
        }
    log.warning(
        "memory review returned unexpected report type: %s",
        type(report).__name__,
    )
    raise LocalError(_REVIEW_UNAVAILABLE_MESSAGE, code="MEMORY_UNAVAILABLE")


def create_memory_router(box: "MemoryRuntimeBox") -> APIRouter:
    router = APIRouter(prefix="/api/memory", tags=["memory"])
    _register_memory_query_routes(router, box)
    _register_memory_manage_routes(router, box)
    return router


def _register_memory_query_routes(router: APIRouter, box: "MemoryRuntimeBox") -> None:
    @router.get("/status")
    def memory_status() -> dict[str, Any]:
        if box.settings.enabled is False:
            return _disabled_status_payload(box)
        service = box.service
        if service is None:
            raise LocalError(_UNAVAILABLE_MESSAGE, code="MEMORY_UNAVAILABLE")
        try:
            payload = service.status_payload()
        except LocalError:
            raise
        except Exception as exc:
            raise _backend_unavailable("读取记忆状态失败，请稍后重试。", exc) from exc
        if not isinstance(payload, Mapping):
            raise LocalError(
                "读取记忆状态失败，请稍后重试。", code="MEMORY_UNAVAILABLE"
            )
        return dict(payload)

    @router.get("/pages")
    def memory_pages(
        scope: str | None = None,
        status: str | None = None,
        limit: str | None = None,
        offset: str | None = None,
    ) -> dict[str, Any]:
        service = _require_service(box)
        cleaned_scope = _parse_optional_enum(scope, "scope", _ALLOWED_SCOPES)
        cleaned_status = _parse_optional_enum(status, "status", _ALLOWED_STATUSES)
        parsed_limit = _parse_int(
            limit,
            name="limit",
            minimum=1,
            maximum=constants.MEMORY_HTTP_LIST_MAX_LIMIT,
        )
        parsed_offset = _parse_int(offset, name="offset", minimum=0, maximum=None)
        effective_limit = (
            parsed_limit
            if parsed_limit is not None
            else constants.MEMORY_HTTP_LIST_DEFAULT_LIMIT
        )
        effective_offset = parsed_offset if parsed_offset is not None else 0
        try:
            payload = service.pages_payload(
                scope=cleaned_scope,
                status=cleaned_status,
                limit=effective_limit,
                offset=effective_offset,
            )
        except LocalError:
            raise
        except Exception as exc:
            raise _backend_unavailable("读取记忆页列表失败，请稍后重试。", exc) from exc
        if not isinstance(payload, Mapping):
            raise LocalError(
                "读取记忆页列表失败，请稍后重试。", code="MEMORY_UNAVAILABLE"
            )
        return dict(payload)

    @router.get("/pages/{page_id}")
    def memory_page_detail(page_id: str) -> dict[str, Any]:
        service = _require_service(box)
        if not isinstance(page_id, str) or not page_id.strip():
            raise _invalid_input("参数 page_id 不能为空")
        try:
            payload = service.page_payload(page_id)
        except LocalError:
            raise
        except MemoryPageNotFoundError as exc:
            raise LocalError(_PAGE_NOT_FOUND_MESSAGE, code="MEMORY_PAGE_NOT_FOUND") from exc
        except Exception as exc:
            raise _backend_unavailable("读取记忆页详情失败，请稍后重试。", exc) from exc
        if not isinstance(payload, Mapping):
            raise LocalError(
                "读取记忆页详情失败，请稍后重试。", code="MEMORY_UNAVAILABLE"
            )
        return dict(payload)


def _register_memory_manage_routes(router: APIRouter, box: "MemoryRuntimeBox") -> None:
    @router.post("/extract")
    async def memory_extract(request: Request) -> JSONResponse:
        service = _require_service(box)
        raw_body = await request.body()
        book_id = _parse_extract_book_id(raw_body)
        try:
            service.trigger_extract(book_id)
        except LocalError:
            raise
        except Exception as exc:
            raise _backend_unavailable("触发记忆整理失败，请稍后重试。", exc) from exc
        return JSONResponse(
            status_code=202,
            content={
                "accepted": True,
                "message": _EXTRACT_ACCEPTED_MESSAGE,
                "scope": "book" if book_id is not None else "all",
                "bookId": book_id,
            },
        )

    @router.get("/profile")
    def memory_profile() -> dict[str, Any]:
        service = _require_service(box)
        try:
            return service.profile_items_payload()
        except LocalError:
            raise
        except Exception as exc:
            raise _backend_unavailable("读取用户画像失败，请稍后重试。", exc) from exc

    @router.get("/extract/jobs")
    def memory_extract_jobs() -> dict[str, Any]:
        service = _require_service(box)
        try:
            return service.extract_jobs_payload(
                limit=constants.MEMORY_HTTP_LIST_DEFAULT_LIMIT
            )
        except LocalError:
            raise
        except Exception as exc:
            raise _backend_unavailable("读取抽取任务失败，请稍后重试。", exc) from exc

    @router.get("/book-prompts/{book_id}")
    def memory_book_prompt(book_id: str) -> dict[str, Any]:
        service = _require_service(box)
        try:
            return service.book_prompt_payload(book_id)
        except LocalError:
            raise
        except Exception as exc:
            raise _backend_unavailable("读取书本提示词失败，请稍后重试。", exc) from exc

    @router.post("/book-prompts/{book_id}/revert")
    async def memory_book_prompt_revert(
        book_id: str, request: Request
    ) -> dict[str, Any]:
        service = _require_service(box)
        raw_body = await request.body()
        try:
            payload = json.loads(raw_body.decode("utf-8")) if raw_body.strip() else {}
        except (UnicodeDecodeError, ValueError):
            raise _invalid_input("请求体必须是合法 JSON") from None
        if not isinstance(payload, dict):
            raise _invalid_input("请求体必须是 JSON 对象")
        version = payload.get("version")
        if type(version) is not int or version <= 0:
            raise _invalid_input("参数 version 必须是正整数")
        try:
            return service.revert_book_prompt(book_id, version)
        except LocalError:
            raise
        except Exception as exc:
            detail = str(exc)
            if "不存在" in detail:
                raise _invalid_input("书本提示词或目标版本不存在") from exc
            raise _backend_unavailable("回退书本提示词失败，请稍后重试。", exc) from exc

    @router.post("/review")
    def memory_review() -> dict[str, Any]:
        service = _require_service(box)
        try:
            report = service.trigger_review()
            payload = _review_report_payload(report)
        except LocalError:
            raise
        except Exception as exc:
            raise _backend_unavailable(_REVIEW_UNAVAILABLE_MESSAGE, exc) from exc
        return payload


def _parse_extract_book_id(raw_body: bytes) -> str | None:
    if not raw_body or not raw_body.strip():
        return None
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _invalid_input("请求体必须是合法 JSON") from None
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise _invalid_input("请求体必须是 JSON 对象")
    raw_book = payload.get("book_id")
    if raw_book is None:
        return None
    if not isinstance(raw_book, str):
        raise _invalid_input("参数 book_id 必须是字符串或 null")
    cleaned = raw_book.strip()
    return cleaned or None


__all__ = ["create_memory_router"]
