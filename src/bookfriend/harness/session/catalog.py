from __future__ import annotations

import copy
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

CATALOG_VERSION = 1


class SessionCatalog:

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._entries: dict[str, dict[str, Any]] = {}
        self._loaded = False
        self._dirty = False

    def _load_locked(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError:
            log.warning("failed to read session catalog %s", self.path, exc_info=True)
            return
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            log.warning("ignoring corrupt session catalog %s", self.path)
            return
        if not isinstance(data, dict) or data.get("version") != CATALOG_VERSION:
            return
        sessions = data.get("sessions")
        if not isinstance(sessions, dict):
            return
        for session_id, entry in sessions.items():
            if isinstance(session_id, str) and session_id and isinstance(entry, dict):
                self._entries[session_id] = entry

    def snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            self._load_locked()
            return copy.deepcopy(self._entries)

    def get(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            self._load_locked()
            entry = self._entries.get(session_id)
            return copy.deepcopy(entry) if entry is not None else None

    def put(self, session_id: str, entry: dict[str, Any]) -> None:
        with self._lock:
            self._load_locked()
            self._entries[session_id] = copy.deepcopy(entry)
            self._dirty = True

    def delete(self, session_id: str) -> None:
        with self._lock:
            self._load_locked()
            if self._entries.pop(session_id, None) is not None:
                self._dirty = True

    def flush(self) -> None:
        with self._lock:
            self._load_locked()
            if not self._dirty:
                return
            payload = {
                "version": CATALOG_VERSION,
                "sessions": self._entries,
            }
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix(self.path.suffix + ".tmp")
            try:
                temp.write_text(
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                    + "\n",
                    encoding="utf-8",
                )
                os.replace(temp, self.path)
            except OSError:
                log.warning(
                    "failed to persist session catalog %s", self.path, exc_info=True
                )
                temp.unlink(missing_ok=True)
                return
            self._dirty = False


__all__ = ["CATALOG_VERSION", "SessionCatalog"]
