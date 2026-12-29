from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from bookfriend.novel.errors import NovelError
from bookfriend.novel.service import NovelLibrary

from .errors import novel_error_response

API_PREFIX = "/api/novel"
UPLOAD_PATH = f"{API_PREFIX}/import"
UPLOAD_BODY_LIMIT_BYTES = 32 * 1024 * 1024


def _optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    return text or None


def _parse_line_number(value: str | None, name: str) -> int | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError as exc:
        raise NovelError("INVALID_ARGUMENTS", f"{name} 必须为整数。") from exc


def _parse_seq(book_id: str, value: str) -> int:
    try:
        return int(value.strip())
    except (TypeError, ValueError) as exc:
        raise NovelError(
            "CHAPTER_NOT_FOUND", f"找不到章节：{book_id} 第 {value} 节"
        ) from exc


def create_novel_router(library: NovelLibrary) -> APIRouter:
    router = APIRouter()
    _register_novel_write_routes(router, library)
    _register_novel_read_routes(router, library)
    return router


def _register_novel_write_routes(router: APIRouter, library: NovelLibrary) -> None:
    @router.post(UPLOAD_PATH)
    async def import_novel(
        request: Request,
        filename: str | None = Query(default=None),
        title: str | None = Query(default=None),
        author: str | None = Query(default=None),
        encoding: str | None = Query(default=None),
        sample: list[str] | None = Query(default=None),
    ) -> Any:
        if filename is None or not filename.strip():
            return novel_error_response(
                NovelError("INVALID_ARGUMENTS", "缺少 filename 参数（不能为空）。")
            )
        raw = await request.body()
        try:
            return await run_in_threadpool(
                library.import_upload,
                raw,
                filename,
                title=_optional_text(title),
                author=_optional_text(author),
                encoding=_optional_text(encoding),
                samples=list(sample) if sample else None,
            )
        except NovelError as exc:
            return novel_error_response(exc)

    @router.get(f"{API_PREFIX}/books")
    def list_books() -> Any:
        try:
            books = library.list_books()
            payload: dict[str, Any] = {"books": list(books)}
            errors = list(getattr(books, "errors", ()) or ())
            if errors:
                payload["errors"] = errors
            return payload
        except NovelError as exc:
            return novel_error_response(exc)

    @router.patch(f"{API_PREFIX}/books/{{book_id}}")
    async def update_book(book_id: str, request: Request) -> Any:
        raw = await request.body()
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return novel_error_response(
                NovelError("INVALID_ARGUMENTS", "请求体必须是合法 JSON。")
            )
        if not isinstance(payload, dict) or not payload:
            return novel_error_response(
                NovelError("INVALID_ARGUMENTS", "请求体必须是包含 title/author 的 JSON 对象。")
            )
        unknown = set(payload) - {"title", "author"}
        if unknown:
            return novel_error_response(
                NovelError("INVALID_ARGUMENTS", "请求体包含不支持的字段。")
            )
        try:
            meta = await run_in_threadpool(
                library.update_book_meta,
                book_id,
                title=payload.get("title") if "title" in payload else None,
                author=payload.get("author") if "author" in payload else None,
            )
            return JSONResponse(status_code=200, content={"book": meta})
        except NovelError as exc:
            return novel_error_response(exc)


def _register_novel_read_routes(router: APIRouter, library: NovelLibrary) -> None:
    @router.get(f"{API_PREFIX}/books/{{book_id}}/chapters")
    def list_chapters(book_id: str) -> Any:
        try:
            return library.chapters_payload(book_id)
        except NovelError as exc:
            return novel_error_response(exc)

    @router.get(f"{API_PREFIX}/books/{{book_id}}/chapters/{{seq}}")
    def read_chapter(
        book_id: str,
        seq: str,
        startLine: str | None = Query(default=None),
        endLine: str | None = Query(default=None),
    ) -> Any:
        try:
            seq_number = _parse_seq(book_id, seq)
            start = _parse_line_number(startLine, "startLine")
            end = _parse_line_number(endLine, "endLine")
            return library.read(
                book_id,
                seq_number,
                start_line=start,
                end_line=end,
            )
        except NovelError as exc:
            return novel_error_response(exc)

    @router.get(f"{API_PREFIX}/rules")
    def list_rules() -> Any:
        try:
            return {"rules": library.list_rules()}
        except NovelError as exc:
            return novel_error_response(exc)

    @router.delete(f"{API_PREFIX}/rules/{{rule_id}}")
    def delete_rule(rule_id: str) -> Any:
        try:
            return {"removed": library.remove_rule(rule_id)}
        except NovelError as exc:
            return novel_error_response(exc)

    @router.delete(f"{API_PREFIX}/books/{{book_id}}")
    def delete_book(book_id: str) -> Any:
        try:
            return {"removed": library.remove_book(book_id)}
        except NovelError as exc:
            return novel_error_response(exc)


__all__ = [
    "API_PREFIX",
    "UPLOAD_BODY_LIMIT_BYTES",
    "UPLOAD_PATH",
    "create_novel_router",
]
