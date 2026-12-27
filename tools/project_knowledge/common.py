"""Shared constants, error records and small helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

SCHEMA_VERSION = 1

ERROR_CODES = (
    "registry",
    "links",
    "freshness",
    "benchmark",
    "index",
    "query",
    "usage",
)


def error(code: str, message: str) -> dict[str, str]:
    """Return a JSON-serialisable error record."""
    return {"code": code, "message": message}


class KnowledgeError(Exception):
    """Internal failure carrying a stable error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class MultiError(Exception):
    """Several structured errors discovered while validating a repository."""

    def __init__(self, errors: list[dict[str, str]]) -> None:
        super().__init__("; ".join(item.get("message", "") for item in errors))
        self.errors = errors


@dataclass
class CommandOutput:
    """Result of one CLI command: JSON payload, human text, exit code."""

    payload: dict[str, Any]
    text: str
    exit_code: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


def json_error(code: str, exc: KnowledgeError | str) -> dict[str, Any]:
    """Build a minimal error envelope for a failed command."""
    if isinstance(exc, KnowledgeError):
        return {"schemaVersion": SCHEMA_VERSION, "ok": False,
                "errors": [error(exc.code, exc.message)]}
    return {"schemaVersion": SCHEMA_VERSION, "ok": False,
            "errors": [error(code, exc)]}
