from __future__ import annotations

from typing import Any

EXIT_OK = 0
EXIT_ERROR = 2


class NovelError(RuntimeError):
    """Expected, user-facing novel-domain failure (CLI exit code 2)."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        prompt: str | None = None,
    ) -> None:
        super().__init__(message)
        if not code:
            raise ValueError("error code must not be empty")
        self.code = code
        self.message = message
        self.prompt = prompt
        self.exit_code = EXIT_ERROR

    def to_error_dict(self) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.prompt is not None:
            error["prompt"] = self.prompt
        return {"error": error}


__all__ = ["EXIT_ERROR", "EXIT_OK", "NovelError"]
