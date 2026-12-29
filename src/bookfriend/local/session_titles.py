from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


class SessionTitleStore:
    """Persistent per-session title overrides (explicit renames) outside the append-only log."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._lock = threading.RLock()
        self._titles: dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except (OSError, UnicodeDecodeError):
            log.warning("failed to read session titles file", exc_info=True)
            return
        try:
            payload: Any = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            log.warning("session titles file is corrupt")
            return
        if not isinstance(payload, dict):
            log.warning("session titles file has invalid structure")
            return
        for key, value in payload.items():
            if isinstance(key, str) and isinstance(value, str) and value.strip():
                self._titles[key] = value

    def _persist(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temp = self._path.parent / f".{self._path.name}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            with temp.open("w", encoding="utf-8", newline="") as handle:
                json.dump(self._titles, handle, ensure_ascii=False, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, self._path)
        except OSError:
            try:
                temp.unlink()
            except OSError as exc:
                log.warning("session title temp file unlink failed: %s", type(exc).__name__, exc_info=True)
            raise

    def get(self, session_id: str) -> str | None:
        with self._lock:
            return self._titles.get(session_id)

    def set(self, session_id: str, title: str) -> None:
        with self._lock:
            updated = dict(self._titles)
            updated[session_id] = title
            previous = self._titles
            self._titles = updated
            try:
                self._persist()
            except OSError:
                self._titles = previous
                raise

    def remove(self, session_id: str) -> None:
        with self._lock:
            if session_id not in self._titles:
                return
            updated = dict(self._titles)
            updated.pop(session_id, None)
            previous = self._titles
            self._titles = updated
            try:
                self._persist()
            except OSError:
                self._titles = previous
                log.warning("failed to persist session titles after removal")


__all__ = ["SessionTitleStore"]
