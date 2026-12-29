from __future__ import annotations

import logging
import os
import re
import shutil
import threading
import uuid
from pathlib import Path

from ..standards import SESSION_ID_MAX_CHARS

log = logging.getLogger(__name__)

_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")
_SESSION_ID_RE = re.compile(
    rf"^[A-Za-z0-9][A-Za-z0-9_-]{{0,{SESSION_ID_MAX_CHARS - 1}}}$"
)
_UNOWNED_DIR = "_unowned"


def _component(value: object, fallback: str) -> str:
    raw = str(value or "")
    cleaned = _SAFE.sub("_", raw).strip("._")
    return cleaned[:80] or fallback


def _is_valid_session_id(value: object) -> bool:
    return isinstance(value, str) and bool(_SESSION_ID_RE.fullmatch(value))


class ArtifactStore:
    def __init__(
        self,
        root: Path | str,
        *,
        max_total_bytes: int | None = None,
    ) -> None:
        if max_total_bytes is not None and (
            isinstance(max_total_bytes, bool)
            or not isinstance(max_total_bytes, int)
            or max_total_bytes <= 0
        ):
            raise ValueError("max_total_bytes must be a positive integer or None")
        self.root = Path(root)
        self.max_total_bytes = max_total_bytes
        self._lock = threading.Lock()
        self._entries: dict[Path, tuple[int, float]] = {}
        self._scan()

    def _scan(self) -> None:
        entries: dict[Path, tuple[int, float]] = {}
        if self.root.is_dir():
            for path in self.root.rglob("*"):
                try:
                    if path.is_file() and not path.is_symlink():
                        stat = path.stat()
                        entries[path] = (stat.st_size, stat.st_mtime)
                except OSError:
                    continue
        self._entries = entries

    def _owner_dir(self, session_id: str | None) -> Path | None:
        if session_id is None:
            return self.root / _UNOWNED_DIR
        if _is_valid_session_id(session_id):
            return self.root / session_id
        return None

    def _prune_locked(self, keep: Path | None = None) -> int:
        limit = self.max_total_bytes
        if limit is None:
            return 0
        total = sum(size for size, _mtime in self._entries.values())
        if total <= limit:
            return 0
        ordered = sorted(
            self._entries.items(),
            key=lambda item: (item[1][1], str(item[0])),
        )
        removed = 0
        for path, (size, _mtime) in ordered:
            if total <= limit:
                break
            if keep is not None and path == keep:
                continue
            try:
                path.unlink()
            except OSError:
                continue
            self._entries.pop(path, None)
            total -= size
            removed += 1
        return removed

    def write(
        self,
        session_id: str | None,
        *,
        call_id: str,
        tool_name: str,
        text: str,
    ) -> tuple[str | None, str | None]:
        owner = self._owner_dir(session_id)
        if owner is None:
            return None, "spill write failed: invalid session id"
        try:
            with self._lock:
                owner.mkdir(parents=True, exist_ok=True)
                name = (
                    f"{_component(tool_name, 'output')}-"
                    f"{_component(call_id, 'call')}-"
                    f"{uuid.uuid4().hex[:8]}.txt"
                )
                path = owner / name
                temp = owner / f".{name}.{uuid.uuid4().hex[:8]}.tmp"
                try:
                    temp.write_text(text, encoding="utf-8")
                    os.replace(temp, path)
                except OSError:
                    try:
                        temp.unlink(missing_ok=True)
                    except OSError as exc:
                        log.warning(
                            "artifact temp file unlink failed: %s",
                            type(exc).__name__,
                            exc_info=True,
                        )
                    raise
                stat = path.stat()
                self._entries[path] = (stat.st_size, stat.st_mtime)
                self._prune_locked(keep=path)
                return str(path), None
        except OSError as exc:
            return None, f"spill write failed: {exc}"

    def delete_session(self, session_id: str) -> int:
        if not _is_valid_session_id(session_id):
            return 0
        with self._lock:
            owner = self.root / session_id
            if not owner.is_dir():
                return 0
            shutil.rmtree(owner)
            removed = 0
            for path in [p for p in self._entries if owner in p.parents or p == owner]:
                self._entries.pop(path, None)
                removed += 1
            return removed

    def cleanup_orphans(self, known_sessions: set[str]) -> int:
        with self._lock:
            if not self.root.is_dir():
                return 0
            known = {
                session_id
                for session_id in known_sessions
                if _is_valid_session_id(session_id)
            }
            removed = 0
            for child in list(self.root.iterdir()):
                try:
                    if not child.is_dir() or child.is_symlink():
                        continue
                except OSError:
                    continue
                if child.name in known:
                    continue
                try:
                    shutil.rmtree(child)
                except OSError:
                    continue
                for path in [
                    p for p in self._entries if child in p.parents or p == child
                ]:
                    self._entries.pop(path, None)
                removed += 1
            self._prune_locked()
            return removed

    def prune(self) -> int:
        with self._lock:
            return self._prune_locked()

    @property
    def total_bytes(self) -> int:
        with self._lock:
            return sum(size for size, _mtime in self._entries.values())


__all__ = ["ArtifactStore"]
