from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .atomic import write_json_atomic

DEFAULT_READER_ID = "local"

log = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split()).strip()


def _note_matches(item: str, note: str) -> bool:
    return item == note or (
        len(note) >= 4 and (note in item or item in note)
    )


def _remove_note(items: list[str], note: str) -> list[str] | None:
    for index, item in enumerate(items):
        if _note_matches(item, note):
            return [*items[:index], *items[index + 1 :]]
    return None


def reader_path(book_root: Path, reader_id: str = DEFAULT_READER_ID) -> Path:
    safe = re.sub(r"[^0-9A-Za-z_-]+", "-", reader_id or "").strip("-")
    return book_root / "readers" / f"{safe or DEFAULT_READER_ID}.json"


@dataclass
class ReaderProfile:

    reader_id: str = DEFAULT_READER_ID
    book_id: str = ""
    preferences: list[str] = field(default_factory=list)
    boundaries: list[str] = field(default_factory=list)
    angles: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    reading_progress: str = ""
    open_questions: list[str] = field(default_factory=list)
    version: int = 1
    updated_at: str = ""

    def __post_init__(self) -> None:
        self.reader_id = _clean(self.reader_id) or DEFAULT_READER_ID
        self.book_id = _clean(self.book_id)
        self.preferences = self._list(self.preferences)
        self.boundaries = self._list(self.boundaries)
        self.angles = self._list(self.angles)
        self.notes = self._list(self.notes)
        self.reading_progress = _clean(self.reading_progress)
        self.open_questions = self._list(self.open_questions)
        try:
            self.version = max(1, int(self.version or 1))
        except (TypeError, ValueError):
            self.version = 1
        if not self.updated_at:
            self.updated_at = _now()

    @staticmethod
    def _list(values: Any) -> list[str]:
        if not isinstance(values, list):
            return []
        out: list[str] = []
        for value in values:
            text = _clean(value)
            if text and text not in out:
                out.append(text)
        return out

    def summary(self, *, max_chars: int = 2_000) -> str:
        lines: list[str] = []
        if self.preferences:
            lines.append("偏好：" + "；".join(self.preferences))
        if self.boundaries:
            lines.append("边界：" + "；".join(self.boundaries))
        if self.angles:
            lines.append("想多聊：" + "；".join(self.angles))
        if self.reading_progress:
            lines.append("阅读进度：" + self.reading_progress)
        if self.open_questions:
            lines.append("还惦记的问题：" + "；".join(self.open_questions))
        if self.notes:
            lines.append("备注：" + "；".join(self.notes))
        text = "\n".join(lines)
        if len(text) <= max_chars:
            return text
        return text[: max(0, max_chars - 1)] + "…"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ReaderProfile":
        allowed = {
            "reader_id",
            "book_id",
            "preferences",
            "boundaries",
            "angles",
            "notes",
            "reading_progress",
            "open_questions",
            "version",
            "updated_at",
        }
        return cls(**{key: value for key, value in data.items() if key in allowed})


def _preserve_corrupt_reader(path: Path) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
    backup = path.with_name(f"{path.name}.corrupt-{stamp}")
    try:
        os.replace(path, backup)
    except OSError:
        log.warning(
            "reader: corrupt profile %s cannot be moved aside; it will be "
            "overwritten by the rebuilt profile",
            path,
            exc_info=True,
        )
        return
    log.warning(
        "reader: corrupt profile %s preserved as %s before rebuilding",
        path,
        backup,
    )


def load_reader(
    book_root: Path,
    book_id: str,
    *,
    reader_id: str = DEFAULT_READER_ID,
    legacy_profile_path: Path | None = None,
) -> ReaderProfile:
    path = reader_path(book_root, reader_id)
    corrupt = False
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = None
            corrupt = True
        if isinstance(data, dict):
            try:
                return ReaderProfile.from_dict(data)
            except (TypeError, ValueError):
                corrupt = True
        elif data is not None:
            corrupt = True
        else:
            corrupt = True

    reader = ReaderProfile(reader_id=reader_id, book_id=book_id)
    if legacy_profile_path is not None and legacy_profile_path.is_file():
        try:
            legacy = json.loads(
                legacy_profile_path.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            legacy = None
        if isinstance(legacy, dict):
            overlay = _clean(legacy.get("overlay", ""))
            if overlay:
                reader.preferences = [
                    part.strip()
                    for part in re.split(r"[；;]\s*", overlay)
                    if part.strip()
                ]
            reader.boundaries = ReaderProfile._list(
                legacy.get("boundaries", [])
            )
            reader.angles = ReaderProfile._list(legacy.get("angles", []))
    if corrupt:
        _preserve_corrupt_reader(path)
    save_reader(book_root, reader)
    return reader


def save_reader(book_root: Path, reader: ReaderProfile) -> None:
    path = reader_path(book_root, reader.reader_id)
    reader.updated_at = _now()
    write_json_atomic(path, reader.to_dict())


def apply_reader_note(
    reader: ReaderProfile,
    kind: str,
    note: str,
    action: str = "add",
) -> ReaderProfile | None:
    clean = _clean(note)
    if not clean:
        return None
    target: list[str]
    if kind == "boundary":
        target = reader.boundaries
    elif kind == "angle":
        target = reader.angles
    else:
        target = reader.preferences
    if action == "remove":
        remaining = _remove_note(target, clean)
        if remaining is None:
            return None
        if kind == "boundary":
            reader.boundaries = remaining
        elif kind == "angle":
            reader.angles = remaining
        else:
            reader.preferences = remaining
    else:
        if clean in target:
            return None
        target.append(clean)
    reader.version += 1
    reader.updated_at = _now()
    return reader
