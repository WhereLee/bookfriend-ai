
from __future__ import annotations

import re
import threading
from typing import Callable

from .errors import SubagentError

ROOT_AGENT_NAME = "lead"
_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9-]{0,31}$")


def is_agent_name(value: str) -> bool:
    return bool(_NAME_PATTERN.fullmatch(value)) and value != ROOT_AGENT_NAME


def join_agent_path(*segments: str | None) -> str | None:
    parts = [segment for segment in segments if segment]
    return "/".join(parts) if parts else None


class NameReservations:

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, set[str]] = {}

    def reserve(
        self, parent_id: str, committed: set[str], requested: str | None
    ) -> tuple[str, Callable[[], None]]:
        with self._lock:
            taken = self._pending.setdefault(parent_id, set())
            if requested is None:
                ordinal = 1
                while f"agent-{ordinal}" in committed or f"agent-{ordinal}" in taken:
                    ordinal += 1
                name = f"agent-{ordinal}"
            else:
                if not is_agent_name(requested):
                    raise SubagentError(
                        f"agent name {requested!r} is invalid; use 1-32 lower-case "
                        "letters, digits, or hyphens starting with a letter, other "
                        f"than {ROOT_AGENT_NAME!r}",
                        "INVALID_AGENT_NAME",
                    )
                if requested in committed or requested in taken:
                    raise SubagentError(
                        f"agent name {requested!r} is already used by another "
                        "subagent you created; choose another name",
                        "DUPLICATE_AGENT_NAME",
                    )
                name = requested
            taken.add(name)
            released = False

            def release() -> None:
                nonlocal released
                with self._lock:
                    if released:
                        return
                    released = True
                    names = self._pending.get(parent_id)
                    if names is not None:
                        names.discard(name)
                        if not names:
                            self._pending.pop(parent_id, None)

            return name, release


__all__ = [
    "ROOT_AGENT_NAME",
    "NameReservations",
    "is_agent_name",
    "join_agent_path",
]
