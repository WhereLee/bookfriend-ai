from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse

from ..novel.errors import NovelError

NOVEL_ERROR_STATUS: dict[str, int] = {
    "NEEDS_CHAPTER_FORMAT": 422,
    "SAMPLE_INVALID": 422,
    "CHAPTER_FORMAT_FAILED": 422,
    "ENCODING_ERROR": 422,
    "EMPTY_FILE": 422,
    "INVALID_ARGUMENTS": 400,
    "INVALID_BOOK_ID": 400,
    "INVALID_LINE_RANGE": 400,
    "BUILTIN_RULE": 400,
    "BOOK_NOT_FOUND": 404,
    "CHAPTER_NOT_FOUND": 404,
    "RULE_NOT_FOUND": 404,
    "STORAGE_ERROR": 500,
    "BOOK_CORRUPT": 500,
    "RULES_CORRUPT": 500,
}
NOVEL_PUBLIC_MESSAGES: dict[str, str] = {
    "STORAGE_ERROR": "本地存储操作失败，请稍后重试。",
    "RULES_CORRUPT": "规则库文件损坏或无法读取。",
}
NOVEL_RETRYABLE_CODES = frozenset({"STORAGE_ERROR"})


def novel_error_payload(error: NovelError) -> dict[str, Any]:
    message = NOVEL_PUBLIC_MESSAGES.get(error.code, error.message)
    body: dict[str, Any] = {
        "code": error.code,
        "message": message,
        "retryable": error.code in NOVEL_RETRYABLE_CODES,
    }
    if error.code == "NEEDS_CHAPTER_FORMAT" and error.prompt is not None:
        body["prompt"] = error.prompt
    return {"detail": message, "error": body}


def novel_error_response(error: NovelError) -> JSONResponse:
    status = NOVEL_ERROR_STATUS.get(error.code, 400)
    return JSONResponse(status_code=status, content=novel_error_payload(error))


__all__ = [
    "NOVEL_ERROR_STATUS",
    "NOVEL_PUBLIC_MESSAGES",
    "NOVEL_RETRYABLE_CODES",
    "novel_error_payload",
    "novel_error_response",
]
