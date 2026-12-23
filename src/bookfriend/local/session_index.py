from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from ..harness.standards import (
    SESSION_INDEX_TAIL_BYTES,
    SESSION_INDEX_VERSION,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class SessionIndexEntry:
    title: str
    needs_resume: bool
    event_count: int
    updated_at: int


def file_signature(path: Path) -> tuple[int, int, str] | None:
    try:
        stat = path.stat()
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            start = max(0, stat.st_size - SESSION_INDEX_TAIL_BYTES)
            handle.seek(start)
            digest.update(handle.read(SESSION_INDEX_TAIL_BYTES))
        return stat.st_mtime_ns, stat.st_size, digest.hexdigest()
    except OSError:
        return None


class SessionIndexStore:
    def __init__(self, directory: Path | str) -> None:
        self.directory = Path(directory)
        self._directory = self.directory

    def path(self, session_id: str) -> Path:
        return self.directory / f"{session_id}.json"

    def read(
        self,
        session_id: str,
        signature: tuple[int, int, str],
    ) -> SessionIndexEntry | None:
        try:
            payload = json.loads(
                self.path(session_id).read_text(encoding="utf-8")
            )
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict):
            return None
        if payload.get("version") != SESSION_INDEX_VERSION:
            return None
        if payload.get("signature") != [
            signature[0],
            signature[1],
            signature[2],
        ]:
            return None
        title = payload.get("title")
        needs_resume = payload.get("needsResume")
        event_count = payload.get("eventCount")
        updated_at = payload.get("updatedAt")
        if (
            not isinstance(title, str)
            or not isinstance(needs_resume, bool)
            or not isinstance(event_count, int)
            or isinstance(event_count, bool)
            or event_count < 0
            or not isinstance(updated_at, int)
            or isinstance(updated_at, bool)
        ):
            return None
        return SessionIndexEntry(
            title=title,
            needs_resume=needs_resume,
            event_count=event_count,
            updated_at=updated_at,
        )

    def write(
        self,
        session_id: str,
        signature: tuple[int, int, str],
        entry: SessionIndexEntry,
    ) -> None:
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": SESSION_INDEX_VERSION,
                "signature": [
                    signature[0],
                    signature[1],
                    signature[2],
                ],
                "title": entry.title,
                "needsResume": entry.needs_resume,
                "eventCount": entry.event_count,
                "updatedAt": entry.updated_at,
            }
            temp = self.directory / (
                f".{session_id}.{uuid.uuid4().hex[:8]}.tmp"
            )
            temp.write_text(
                json.dumps(payload, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(temp, self.path(session_id))
        except OSError:
            log.warning(
                "failed to persist session summary index for %s",
                session_id,
                exc_info=True,
            )

    def remove(self, session_id: str) -> None:
        try:
            self.path(session_id).unlink(missing_ok=True)
        except OSError:
            log.warning(
                "failed to remove session summary index %s",
                session_id,
                exc_info=True,
            )


__all__ = ["SessionIndexEntry", "SessionIndexStore", "file_signature"]
