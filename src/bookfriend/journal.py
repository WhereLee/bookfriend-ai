from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

log = logging.getLogger(__name__)

MAX_QUESTION_CHARS = 2_000
MAX_ANSWER_CHARS = 500
MAX_ERROR_CHARS = 300
MAX_CITATIONS = 12
MAX_CITATION_TITLE_CHARS = 120
MAX_CITATION_TEXT_CHARS = 160
MAX_TOOL_NAMES = 20

_PATH_LOCKS: dict[str, threading.Lock] = {}
_PATH_SEEN: dict[str, set[str]] = {}
_PATH_ENTRIES: dict[str, list["JournalEntry"]] = {}
_PATH_LOADED: set[str] = set()
_PATH_STAMPS: dict[str, tuple[int, int] | None] = {}
_REGISTRY_LOCK = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clip(text: Any, limit: int) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)] + "…"


def anchor_line(citation: dict[str, Any]) -> str:
    label = citation.get("text") or citation.get("title") or ""
    label = _clip(label, 48)
    prefix = f"- 第 {citation['chapter']} 章 第 {citation['line']} 行"
    return f"{prefix}：{label}" if label else prefix


def journal_digest(
    entries: Iterable["JournalEntry"],
    *,
    limit: int = 8,
) -> list[str]:
    if limit <= 0:
        return []
    anchors: list[str] = []
    seen: set[tuple[int, int]] = set()
    for entry in reversed(list(entries)):
        if entry.status in ("cancelled", "error"):
            continue
        for citation in entry.citations:
            key = (citation["chapter"], citation["line"])
            if key in seen:
                continue
            seen.add(key)
            anchors.append(anchor_line(citation))
            if len(anchors) >= limit:
                return anchors
    return anchors


def _path_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def _states(
    path: Path,
) -> tuple[
    threading.Lock,
    set[str],
    list["JournalEntry"],
    set[str],
    dict[str, tuple[int, int] | None],
]:
    key = _path_key(path)
    with _REGISTRY_LOCK:
        lock = _PATH_LOCKS.setdefault(key, threading.Lock())
        seen = _PATH_SEEN.setdefault(key, set())
        entries = _PATH_ENTRIES.setdefault(key, [])
        return lock, seen, entries, _PATH_LOADED, _PATH_STAMPS


def _normalize_citations(
    citations: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    if not isinstance(citations, (list, tuple)):
        return []
    by_key: dict[tuple[int, int], dict[str, Any]] = {}
    for item in citations:
        if not isinstance(item, dict):
            continue
        try:
            chapter = int(item.get("chapter", 0) or 0)
            line = int(item.get("line", 0) or 0)
        except (TypeError, ValueError):
            continue
        if chapter <= 0 or line <= 0:
            continue
        key = (chapter, line)
        normalized = {
            "chapter": chapter,
            "line": line,
            "title": _clip(item.get("title", ""), MAX_CITATION_TITLE_CHARS),
            "text": _clip(item.get("text", ""), MAX_CITATION_TEXT_CHARS),
            "kind": str(item.get("kind") or "observed"),
            "quote_hash": str(item.get("quote_hash") or ""),
        }
        current = by_key.get(key)
        if current is None or (
            normalized["kind"] == "quoted"
            and current.get("kind") != "quoted"
        ):
            by_key[key] = normalized
    ordered = sorted(
        by_key.values(),
        key=lambda item: (
            0 if item["kind"] == "quoted" else 1,
            0 if item["kind"] == "read" else 1,
            item["chapter"],
            item["line"],
        ),
    )
    return ordered[:MAX_CITATIONS]


def _normalize_tools(tool_names: list[str] | None) -> list[str]:
    if isinstance(tool_names, str):
        tool_names = [tool_names]
    if not isinstance(tool_names, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for name in tool_names:
        value = str(name or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        out.append(value)
        if len(out) >= MAX_TOOL_NAMES:
            break
    return out


@dataclass
class JournalEntry:
    id: str
    book_id: str
    session_id: str
    turn: int
    status: str
    question: str
    answer_excerpt: str = ""
    error: str = ""
    tool_names: list[str] = field(default_factory=list)
    citations: list[dict[str, Any]] = field(default_factory=list)
    created_at: str = field(default_factory=_now)
    corpus_fingerprint: str = ""
    answer_chars: int = 0
    answer_truncated: bool = False

    def __post_init__(self) -> None:
        self.id = self.id.strip() or f"{self.session_id}:{self.turn}"
        self.book_id = str(self.book_id).strip()
        self.session_id = str(self.session_id).strip()
        self.status = str(self.status or "ok").strip()
        self.question = _clip(self.question, MAX_QUESTION_CHARS)
        raw_answer = str(self.answer_excerpt or "")
        if not self.answer_chars:
            self.answer_chars = len(raw_answer)
        self.answer_truncated = bool(
            self.answer_truncated or len(raw_answer) > MAX_ANSWER_CHARS
        )
        self.answer_excerpt = _clip(raw_answer, MAX_ANSWER_CHARS)
        self.error = _clip(self.error, MAX_ERROR_CHARS)
        self.tool_names = _normalize_tools(self.tool_names)
        self.citations = _normalize_citations(self.citations)
        if not self.created_at:
            self.created_at = _now()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JournalEntry":
        raw_tools = data.get("tool_names")
        raw_citations = data.get("citations")
        return cls(
            id=str(data.get("id", "")),
            book_id=str(data.get("book_id", "")),
            session_id=str(data.get("session_id", "")),
            turn=int(data.get("turn", 0) or 0),
            status=str(data.get("status", "ok")),
            question=str(data.get("question", "")),
            answer_excerpt=str(data.get("answer_excerpt", "")),
            error=str(data.get("error", "")),
            tool_names=raw_tools if isinstance(raw_tools, list) else [],
            citations=raw_citations if isinstance(raw_citations, list) else [],
            created_at=str(data.get("created_at", "")),
            corpus_fingerprint=str(data.get("corpus_fingerprint", "")),
            answer_chars=int(data.get("answer_chars", 0) or 0),
            answer_truncated=bool(data.get("answer_truncated", False)),
        )


class JournalStore:

    def __init__(self, path: Path):
        self.path = Path(path)
        (
            self._lock,
            self._seen,
            self._entries,
            self._loaded,
            self._stamps,
        ) = _states(self.path)
        self._key = _path_key(self.path)

    def _stamp_unlocked(self) -> tuple[int, int] | None:
        try:
            stat = self.path.stat()
        except OSError:
            return None
        return (stat.st_size, stat.st_mtime_ns)

    def _read_unlocked(self) -> list[JournalEntry]:
        if not self.path.is_file():
            return []
        out: list[JournalEntry] = []
        try:
            lines = self.path.read_text(
                encoding="utf-8",
                errors="replace",
            ).splitlines()
        except OSError as error:
            log.warning("journal: cannot read %s: %s", self.path, error)
            return []
        skipped = 0
        for line in lines:
            if not line.strip():
                continue
            try:
                data = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                skipped += 1
                continue
            if not isinstance(data, dict):
                skipped += 1
                continue
            try:
                out.append(JournalEntry.from_dict(data))
            except (TypeError, ValueError):
                skipped += 1
                continue
        if skipped:
            log.warning(
                "journal: skipped %d unreadable line(s) in %s",
                skipped,
                self.path,
            )
        return out

    def _cached_unlocked(self) -> list[JournalEntry]:
        stamp = self._stamp_unlocked()
        if self._key not in self._loaded or self._stamps.get(self._key) != stamp:
            entries = self._read_unlocked()
            self._entries[:] = entries
            self._seen.clear()
            self._seen.update(item.id for item in entries)
            self._loaded.add(self._key)
            self._stamps[self._key] = stamp
        return self._entries

    def _ensure_trailing_newline(self) -> None:
        if not self.path.is_file() or self.path.stat().st_size <= 0:
            return
        with self.path.open("rb") as fh:
            fh.seek(-1, os.SEEK_END)
            last = fh.read(1)
        if last != b"\n":
            with self.path.open("ab") as fh:
                fh.write(b"\n")

    def _append_locked(self, entries: list[JournalEntry]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_trailing_newline()
        with self.path.open("a", encoding="utf-8", newline="") as fh:
            for entry in entries:
                fh.write(
                    json.dumps(entry.to_dict(), ensure_ascii=False) + "\n"
                )
            fh.flush()
            os.fsync(fh.fileno())
        self._seen.update(entry.id for entry in entries)
        self._entries.extend(entries)
        self._stamps[self._key] = self._stamp_unlocked()

    def append(self, entry: JournalEntry) -> bool:
        with self._lock:
            self._cached_unlocked()
            if entry.id in self._seen:
                return False
            self._append_locked([entry])
            return True

    def append_many(self, entries: Iterable[JournalEntry]) -> int:
        with self._lock:
            self._cached_unlocked()
            batch: list[JournalEntry] = []
            staged: set[str] = set()
            for entry in entries:
                if entry.id in self._seen or entry.id in staged:
                    continue
                staged.add(entry.id)
                batch.append(entry)
            if not batch:
                return 0
            self._append_locked(batch)
            return len(batch)

    def entries(self, session_id: str | None = None) -> list[JournalEntry]:
        with self._lock:
            items = list(self._cached_unlocked())
        if session_id is None:
            return items
        return [item for item in items if item.session_id == session_id]

    def since(self, cursor_id: str | None) -> list[JournalEntry]:
        entries = self.entries()
        if not cursor_id:
            return entries
        for index, entry in enumerate(entries):
            if entry.id == cursor_id:
                return entries[index + 1 :]
        return entries

    def _remove_locked(self, entry_ids: set[str]) -> int:
        entries = self._entries
        kept = [entry for entry in entries if entry.id not in entry_ids]
        removed = len(entries) - len(kept)
        if removed == 0:
            return 0
        if not kept:
            self.path.unlink(missing_ok=True)
            self._entries[:] = []
            self._seen.clear()
            self._stamps[self._key] = self._stamp_unlocked()
            return removed
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            dir=str(self.path.parent),
            prefix=f".{self.path.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                for entry in kept:
                    fh.write(
                        json.dumps(entry.to_dict(), ensure_ascii=False)
                        + "\n"
                    )
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(temp_name, self.path)
        except Exception:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
        self._entries[:] = kept
        self._seen.clear()
        self._seen.update(entry.id for entry in kept)
        self._stamps[self._key] = self._stamp_unlocked()
        return removed

    def remove_entries(self, entry_ids: Iterable[str]) -> int:
        wanted = {str(entry_id) for entry_id in entry_ids}
        if not wanted:
            return 0
        with self._lock:
            self._cached_unlocked()
            return self._remove_locked(wanted)

    def delete_session(self, session_id: str) -> int:
        with self._lock:
            entries = self._cached_unlocked()
            ids = {
                entry.id
                for entry in entries
                if entry.session_id == session_id
            }
            if not ids:
                return 0
            return self._remove_locked(ids)

    def digest(
        self,
        session_id: str,
        *,
        limit: int = 8,
        corpus_fingerprint: str | None = None,
        fallback_fingerprint: str = "",
    ) -> list[str]:
        if limit <= 0:
            return []
        filtered: list[JournalEntry] = []
        for entry in self.entries(session_id=session_id):
            if entry.status in ("cancelled", "error"):
                continue
            if corpus_fingerprint:
                entry_fingerprint = (
                    entry.corpus_fingerprint or fallback_fingerprint or ""
                )
                if (
                    not entry_fingerprint
                    or entry_fingerprint != corpus_fingerprint
                ):
                    continue
            filtered.append(entry)
        return journal_digest(filtered, limit=limit)

    def anchors_by_question(
        self,
        session_id: str,
        *,
        max_per_entry: int = 3,
        corpus_fingerprint: str | None = None,
        fallback_fingerprint: str = "",
    ) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for entry in self.entries(session_id=session_id):
            if entry.status in ("cancelled", "error"):
                continue
            if corpus_fingerprint:
                entry_fingerprint = (
                    entry.corpus_fingerprint or fallback_fingerprint or ""
                )
                if (
                    not entry_fingerprint
                    or entry_fingerprint != corpus_fingerprint
                ):
                    continue
            question = entry.question.strip()
            if not question:
                continue
            lines = out.setdefault(question, [])
            for citation in entry.citations[: max(0, max_per_entry)]:
                line = anchor_line(citation)
                if line not in lines:
                    lines.append(line)
        return {question: lines for question, lines in out.items() if lines}
