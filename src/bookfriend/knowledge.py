from __future__ import annotations

import json
import os
import tempfile
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

WIKI_STATUSES = {"candidate", "active", "disputed", "archived"}
PRIOR_STATUSES = {"candidate", "active", "superseded", "archived"}
PROBE_STATUSES = {"active", "retired"}
PROBE_KINDS = {"real", "failure", "genre_trap", "holdout"}
CONFIDENCE_LEVELS = {"high", "medium", "low"}

MAX_SOURCES = 12
MAX_QUOTE_CHARS = 500
MAX_PRIOR_CHARS = 800
MAX_EVIDENCE_IDS = 100
MAX_REASON_CHARS = 300
MAX_PAGE_CHARS = 120
MAX_CLAIM_CHARS = 800
MAX_QUESTION_CHARS = 2_000

_PATH_LOCKS: dict[str, threading.RLock] = {}
_PATH_RECORDS: dict[str, list[dict[str, Any]]] = {}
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


def _path_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def _state(
    path: Path,
) -> tuple[
    threading.RLock,
    list[dict[str, Any]],
    set[str],
    dict[str, tuple[int, int] | None],
]:
    key = _path_key(path)
    with _REGISTRY_LOCK:
        lock = _PATH_LOCKS.setdefault(key, threading.RLock())
        records = _PATH_RECORDS.setdefault(key, [])
        return lock, records, _PATH_LOADED, _PATH_STAMPS


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_str(value: Any) -> str:
    return str(value or "").strip()


def _as_str_list(value: Any, limit: int) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = _as_str(item)
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
        if len(out) >= limit:
            break
    return out


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


class _JsonlLog:

    def __init__(self, path: Path):
        self.path = Path(path)
        self.key = _path_key(self.path)
        self.lock, self._cache, self._loaded, self._stamps = _state(self.path)

    def _stamp_unlocked(self) -> tuple[int, int] | None:
        try:
            stat = self.path.stat()
        except OSError:
            return None
        return (stat.st_size, stat.st_mtime_ns)

    def _read_unlocked(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out: list[dict[str, Any]] = []
        for line in lines:
            if not line.strip():
                continue
            try:
                data = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if isinstance(data, dict):
                out.append(data)
        return out

    def _load_unlocked(self) -> list[dict[str, Any]]:
        stamp = self._stamp_unlocked()
        if self.key not in self._loaded or self._stamps.get(self.key) != stamp:
            self._cache[:] = self._read_unlocked()
            self._loaded.add(self.key)
            self._stamps[self.key] = stamp
        return self._cache

    def _ensure_trailing_newline(self) -> None:
        if not self.path.is_file() or self.path.stat().st_size <= 0:
            return
        with self.path.open("rb") as fh:
            fh.seek(-1, os.SEEK_END)
            last = fh.read(1)
        if last != b"\n":
            with self.path.open("ab") as fh:
                fh.write(b"\n")

    def append(self, record: dict[str, Any]) -> None:
        with self.lock:
            self.append_locked(record)

    def append_locked(self, record: dict[str, Any]) -> None:
        self._load_unlocked()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_trailing_newline()
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with self.path.open("a", encoding="utf-8", newline="") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
        self._cache.append(record)
        self._stamps[self.key] = self._stamp_unlocked()

    def records(self) -> list[dict[str, Any]]:
        with self.lock:
            return list(self._load_unlocked())

    def records_locked(self) -> list[dict[str, Any]]:
        return list(self._load_unlocked())


def _normalize_sources(sources: Any) -> list[dict[str, Any]]:
    if not isinstance(sources, (list, tuple)):
        return []
    out: list[dict[str, Any]] = []
    seen: set[tuple[int, int, int]] = set()
    for item in sources:
        if not isinstance(item, dict):
            continue
        chapter = _as_int(item.get("chapter"))
        start = _as_int(item.get("start", item.get("line")))
        end = _as_int(item.get("end", start))
        if chapter <= 0 or start <= 0:
            continue
        if end < start:
            end = start
        key = (chapter, start, end)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "chapter": chapter,
                "start": start,
                "end": end,
                "quote": _clip(
                    item.get("quote", item.get("text", "")),
                    MAX_QUOTE_CHARS,
                ),
                "session_id": _as_str(item.get("session_id")),
                "turn": _as_int(item.get("turn")),
            }
        )
        if len(out) >= MAX_SOURCES:
            break
    return out


@dataclass
class WikiEntry:
    id: str
    book_id: str
    page: str
    claim: str
    sources: list[dict[str, Any]] = field(default_factory=list)
    status: str = "candidate"
    confidence: str = "medium"
    created_by: str = "librarian"
    version: int = 1
    supersedes: str | None = None
    status_reason: str = ""
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)

    def __post_init__(self) -> None:
        self.id = _as_str(self.id) or f"wiki_{uuid.uuid4().hex[:12]}"
        self.book_id = _as_str(self.book_id)
        self.page = _clip(self.page, MAX_PAGE_CHARS)
        self.claim = _clip(self.claim, MAX_CLAIM_CHARS)
        self.sources = _normalize_sources(self.sources)
        self.status = _as_str(self.status) or "candidate"
        self.confidence = _as_str(self.confidence) or "medium"
        self.created_by = _as_str(self.created_by) or "librarian"
        self.version = max(1, _as_int(self.version, 1))
        self.supersedes = _as_str(self.supersedes) or None
        self.status_reason = _clip(self.status_reason, MAX_REASON_CHARS)
        if not self.book_id:
            raise ValueError("WikiEntry.book_id 不能为空")
        if not self.page:
            raise ValueError("WikiEntry.page 不能为空")
        if not self.claim:
            raise ValueError("WikiEntry.claim 不能为空")
        if not self.sources:
            raise ValueError("WikiEntry.sources 不能为空")
        if self.status not in WIKI_STATUSES:
            raise ValueError(f"未知 Wiki 状态：{self.status}")
        if self.confidence not in CONFIDENCE_LEVELS:
            raise ValueError(f"未知置信度：{self.confidence}")
        if not self.created_at:
            self.created_at = _now()
        if not self.updated_at:
            self.updated_at = self.created_at

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WikiEntry":
        return cls(
            id=str(data.get("id", "")),
            book_id=str(data.get("book_id", "")),
            page=str(data.get("page", "")),
            claim=str(data.get("claim", "")),
            sources=data.get("sources") if isinstance(data.get("sources"), list) else [],
            status=str(data.get("status", "candidate")),
            confidence=str(data.get("confidence", "medium")),
            created_by=str(data.get("created_by", "librarian")),
            version=_as_int(data.get("version"), 1),
            supersedes=str(data.get("supersedes") or ""),
            status_reason=str(data.get("status_reason", "")),
            created_at=str(data.get("created_at", "")),
            updated_at=str(data.get("updated_at", "")),
        )


class WikiStore:
    def __init__(self, path: Path):
        self.log = _JsonlLog(path)

    def _current_unlocked(self) -> dict[str, WikiEntry]:
        latest: dict[str, WikiEntry] = {}
        for data in self.log.records_locked():
            try:
                entry = WikiEntry.from_dict(data)
            except (TypeError, ValueError):
                continue
            current = latest.get(entry.id)
            if current is None or entry.version >= current.version:
                latest[entry.id] = entry
        return latest

    def current(self, entry_id: str) -> WikiEntry | None:
        with self.log.lock:
            return self._current_unlocked().get(entry_id)

    def create(self, entry: WikiEntry) -> WikiEntry:
        with self.log.lock:
            if entry.id in self._current_unlocked():
                raise ValueError(f"Wiki 条目已存在：{entry.id}")
            entry.status = "candidate"
            entry.version = 1
            entry.updated_at = _now()
            self.log.append_locked(entry.to_dict())
            return entry

    def upsert_candidate(self, entry: WikiEntry) -> WikiEntry:
        with self.log.lock:
            current = self._current_unlocked().get(entry.id)
            if current is None:
                return self.create(entry)
            if current.status not in ("candidate", "disputed"):
                raise ValueError(
                    "只能更新 candidate/disputed 条目；"
                    f"当前状态是 {current.status}"
                )
            entry.status = "candidate"
            entry.version = current.version + 1
            entry.created_at = current.created_at
            entry.updated_at = _now()
            entry.status_reason = ""
            self.log.append_locked(entry.to_dict())
            return entry

    def _transition(
        self,
        entry_id: str,
        status: str,
        *,
        reason: str = "",
        allowed_from: set[str] | None = None,
    ) -> WikiEntry:
        with self.log.lock:
            current = self._current_unlocked().get(entry_id)
            if current is None:
                raise KeyError(entry_id)
            if current.status == status:
                return current
            if allowed_from is not None and current.status not in allowed_from:
                raise ValueError(f"不能从 {current.status} 转到 {status}")
            updated = WikiEntry.from_dict(current.to_dict())
            updated.status = status
            updated.status_reason = reason
            updated.version = current.version + 1
            updated.updated_at = _now()
            self.log.append_locked(updated.to_dict())
            return updated

    def promote(self, entry_id: str) -> WikiEntry:
        return self._transition(
            entry_id,
            "active",
            allowed_from={"candidate", "disputed"},
        )

    def quarantine(self, entry_id: str, reason: str) -> WikiEntry:
        return self._transition(
            entry_id,
            "disputed",
            reason=reason,
            allowed_from={"candidate", "active"},
        )

    def archive(self, entry_id: str, reason: str = "") -> WikiEntry:
        return self._transition(
            entry_id,
            "archived",
            reason=reason,
            allowed_from={"candidate", "active", "disputed"},
        )

    def entries(
        self,
        *,
        status: str | None = None,
        page: str | None = None,
    ) -> list[WikiEntry]:
        with self.log.lock:
            items = list(self._current_unlocked().values())
        if status is not None:
            items = [item for item in items if item.status == status]
        if page is not None:
            items = [item for item in items if item.page == page]
        items.sort(key=lambda item: (item.updated_at, item.id), reverse=True)
        return items

    def search(
        self,
        query: str,
        *,
        status: str = "active",
        page: str | None = None,
        limit: int = 20,
    ) -> list[WikiEntry]:
        text = " ".join(str(query or "").split()).lower()
        if not text or limit <= 0:
            return []
        tokens = text.split(" ") if " " in text else [text]
        scored: list[tuple[int, str, WikiEntry]] = []
        for entry in self.entries(status=status, page=page):
            page_text = entry.page.lower()
            claim_text = entry.claim.lower()
            quotes = [str(source.get("quote", "")).lower() for source in entry.sources]
            combined = "\n".join([page_text, claim_text, *quotes])
            if not all(token in combined for token in tokens):
                continue
            score = 0
            for token in tokens:
                if token in page_text:
                    score += 5
                if token in claim_text:
                    score += 3
                score += sum(1 for quote in quotes if token in quote)
            scored.append((score, entry.updated_at, entry))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [entry for _, _, entry in scored[:limit]]

    def digest(
        self,
        entry_ids: list[str] | None = None,
        *,
        limit: int = 8,
        max_chars: int = 800,
    ) -> str:
        if limit <= 0 or max_chars <= 0:
            return ""
        with self.log.lock:
            current = self._current_unlocked()
        if entry_ids is not None:
            items = []
            seen_ids: set[str] = set()
            for entry_id in entry_ids:
                if entry_id in seen_ids:
                    continue
                seen_ids.add(entry_id)
                entry = current.get(entry_id)
                if entry is not None and entry.status == "active":
                    items.append(entry)
        else:
            items = [
                entry for entry in current.values() if entry.status == "active"
            ]
        items.sort(key=lambda item: (item.updated_at, item.id), reverse=True)
        lines: list[str] = []
        used = 0
        for entry in items:
            line = f"- {entry.page}：{entry.claim}"
            if entry.sources:
                source = entry.sources[0]
                line += f"（第 {source['chapter']} 章 第 {source['start']} 行）"
            extra = len(line) + (1 if lines else 0)
            if lines and used + extra > max_chars:
                break
            lines.append(line)
            used += extra
            if len(lines) >= limit:
                break
        return "\n".join(lines)

    def counts(self) -> dict[str, int]:
        counts = {status: 0 for status in WIKI_STATUSES}
        for entry in self.entries():
            counts[entry.status] = counts.get(entry.status, 0) + 1
        return counts


@dataclass
class PriorVersion:
    id: str
    book_id: str
    content: str
    status: str = "candidate"
    confidence: str = "medium"
    parent_id: str | None = None
    evidence_ids: list[str] = field(default_factory=list)
    fitness: dict[str, float] = field(default_factory=dict)
    status_reason: str = ""
    version: int = 1
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)

    def __post_init__(self) -> None:
        self.id = _as_str(self.id) or f"prior_{uuid.uuid4().hex[:12]}"
        self.book_id = _as_str(self.book_id)
        content = " ".join(str(self.content or "").split())
        if len(content) > MAX_PRIOR_CHARS:
            raise ValueError(
                f"PriorVersion.content 超过 {MAX_PRIOR_CHARS} 字上限"
            )
        self.content = content
        self.status = _as_str(self.status) or "candidate"
        self.confidence = _as_str(self.confidence) or "medium"
        self.parent_id = _as_str(self.parent_id) or None
        self.evidence_ids = _as_str_list(self.evidence_ids, MAX_EVIDENCE_IDS)
        self.version = max(1, _as_int(self.version, 1))
        self.status_reason = _clip(self.status_reason, MAX_REASON_CHARS)
        fitness: dict[str, float] = {}
        raw_fitness = self.fitness if isinstance(self.fitness, dict) else {}
        for key, value in raw_fitness.items():
            try:
                fitness[str(key)] = float(value)
            except (TypeError, ValueError):
                continue
        self.fitness = fitness
        if not self.book_id:
            raise ValueError("PriorVersion.book_id 不能为空")
        if not self.content:
            raise ValueError("PriorVersion.content 不能为空")
        if self.status not in PRIOR_STATUSES:
            raise ValueError(f"未知 Prior 状态：{self.status}")
        if self.confidence not in CONFIDENCE_LEVELS:
            raise ValueError(f"未知先验置信度：{self.confidence}")
        if not self.created_at:
            self.created_at = _now()
        if not self.updated_at:
            self.updated_at = self.created_at

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PriorVersion":
        return cls(
            id=str(data.get("id", "")),
            book_id=str(data.get("book_id", "")),
            content=str(data.get("content", "")),
            status=str(data.get("status", "candidate")),
            confidence=str(data.get("confidence", "medium")),
            parent_id=str(data.get("parent_id") or ""),
            evidence_ids=data.get("evidence_ids")
            if isinstance(data.get("evidence_ids"), list)
            else [],
            fitness=data.get("fitness")
            if isinstance(data.get("fitness"), dict)
            else {},
            status_reason=str(data.get("status_reason", "")),
            version=_as_int(data.get("version"), 1),
            created_at=str(data.get("created_at", "")),
            updated_at=str(data.get("updated_at", "")),
        )


class PriorStore:
    def __init__(self, path: Path, pointer_path: Path):
        self.log = _JsonlLog(path)
        self.pointer_path = Path(pointer_path)

    def _fold_unlocked(self) -> dict[str, PriorVersion]:
        latest: dict[str, PriorVersion] = {}
        for data in self.log.records_locked():
            try:
                prior = PriorVersion.from_dict(data)
            except (TypeError, ValueError):
                continue
            current = latest.get(prior.id)
            if current is None or prior.version >= current.version:
                latest[prior.id] = prior
        return latest

    def current(self, prior_id: str) -> PriorVersion | None:
        with self.log.lock:
            return self._fold_unlocked().get(prior_id)

    def _read_pointer(self) -> dict[str, Any] | None:
        if not self.pointer_path.is_file():
            return None
        try:
            data = json.loads(self.pointer_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def active(self, book_id: str) -> PriorVersion | None:
        with self.log.lock:
            pointer = self._read_pointer()
            if pointer and pointer.get("book_id") == book_id:
                prior_id = _as_str(pointer.get("prior_id"))
                if prior_id:
                    current = self._fold_unlocked().get(prior_id)
                    if current and current.status == "active":
                        return current
            candidates = [
                item
                for item in self._fold_unlocked().values()
                if item.book_id == book_id and item.status == "active"
            ]
            if not candidates:
                return None
            return max(
                candidates,
                key=lambda item: (item.updated_at, item.version),
            )

    def create(self, prior: PriorVersion) -> PriorVersion:
        with self.log.lock:
            if prior.id in self._fold_unlocked():
                raise ValueError(f"Prior 版本已存在：{prior.id}")
            prior.status = "candidate"
            prior.version = 1
            prior.updated_at = _now()
            self.log.append_locked(prior.to_dict())
            return prior

    def upsert_candidate(self, prior: PriorVersion) -> PriorVersion:
        with self.log.lock:
            current = self._fold_unlocked().get(prior.id)
            if current is None:
                return self.create(prior)
            if current.status != "candidate":
                raise ValueError(
                    "只能更新 candidate 先验；"
                    f"当前状态是 {current.status}"
                )
            prior.status = "candidate"
            prior.version = current.version + 1
            prior.created_at = current.created_at
            prior.updated_at = _now()
            prior.status_reason = ""
            self.log.append_locked(prior.to_dict())
            return prior

    def _append_status(
        self,
        prior: PriorVersion,
        status: str,
        reason: str = "",
    ) -> PriorVersion:
        updated = PriorVersion.from_dict(prior.to_dict())
        updated.status = status
        updated.status_reason = reason
        updated.version = prior.version + 1
        updated.updated_at = _now()
        self.log.append_locked(updated.to_dict())
        return updated

    def promote(self, prior_id: str) -> PriorVersion:
        with self.log.lock:
            current = self._fold_unlocked().get(prior_id)
            if current is None:
                raise KeyError(prior_id)
            if current.status == "active":
                return current
            if current.status not in ("candidate",):
                raise ValueError(f"不能从 {current.status} 晋升")
            others = [
                item
                for item in self._fold_unlocked().values()
                if item.book_id == current.book_id
                and item.status == "active"
                and item.id != current.id
            ]
            for other in others:
                self._append_status(other, "superseded")
            updated = self._append_status(current, "active")
            write_json_atomic(
                self.pointer_path,
                {
                    "book_id": current.book_id,
                    "prior_id": updated.id,
                    "updated_at": _now(),
                },
            )
            return updated

    def archive(self, prior_id: str, reason: str = "") -> PriorVersion:
        with self.log.lock:
            current = self._fold_unlocked().get(prior_id)
            if current is None:
                raise KeyError(prior_id)
            if current.status == "archived":
                return current
            updated = self._append_status(current, "archived", reason=reason)
            pointer = self._read_pointer()
            if pointer and pointer.get("prior_id") == prior_id:
                write_json_atomic(
                    self.pointer_path,
                    {
                        "book_id": current.book_id,
                        "prior_id": None,
                        "updated_at": _now(),
                    },
                )
            return updated

    def candidates(self, book_id: str) -> list[PriorVersion]:
        with self.log.lock:
            items = [
                item
                for item in self._fold_unlocked().values()
                if item.book_id == book_id and item.status == "candidate"
            ]
        items.sort(key=lambda item: (item.updated_at, item.id), reverse=True)
        return items

    def entries(
        self,
        book_id: str | None = None,
        *,
        status: str | None = None,
    ) -> list[PriorVersion]:
        with self.log.lock:
            items = list(self._fold_unlocked().values())
        if book_id is not None:
            items = [item for item in items if item.book_id == book_id]
        if status is not None:
            items = [item for item in items if item.status == status]
        items.sort(key=lambda item: (item.updated_at, item.id), reverse=True)
        return items

    def counts(self) -> dict[str, int]:
        counts = {status: 0 for status in PRIOR_STATUSES}
        for prior in self.entries():
            counts[prior.status] = counts.get(prior.status, 0) + 1
        return counts


@dataclass
class ProbeCase:
    id: str
    book_id: str
    question: str
    kind: str = "real"
    expect: dict[str, Any] = field(default_factory=dict)
    holdout: bool = False
    status: str = "active"
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)

    def __post_init__(self) -> None:
        self.id = _as_str(self.id) or f"probe_{uuid.uuid4().hex[:12]}"
        self.book_id = _as_str(self.book_id)
        self.question = _clip(self.question, MAX_QUESTION_CHARS)
        self.kind = _as_str(self.kind) or "real"
        raw_expect = self.expect if isinstance(self.expect, dict) else {}
        expect: dict[str, Any] = {}
        includes = _as_str_list(raw_expect.get("must_include"), 20)
        excludes = _as_str_list(raw_expect.get("must_exclude"), 20)
        min_citations = max(
            0,
            _as_int(raw_expect.get("min_citations"), 0),
        )
        judge = _clip(raw_expect.get("judge"), 2_000)
        if includes:
            expect["must_include"] = includes
        if excludes:
            expect["must_exclude"] = excludes
        if min_citations:
            expect["min_citations"] = min_citations
        if judge:
            expect["judge"] = judge
        self.expect = expect
        self.status = _as_str(self.status) or "active"
        if self.kind == "holdout":
            self.holdout = True
        if not self.book_id:
            raise ValueError("ProbeCase.book_id 不能为空")
        if not self.question:
            raise ValueError("ProbeCase.question 不能为空")
        if self.kind not in PROBE_KINDS:
            raise ValueError(f"未知 probe 类型：{self.kind}")
        if self.status not in PROBE_STATUSES:
            raise ValueError(f"未知 probe 状态：{self.status}")
        if not self.created_at:
            self.created_at = _now()
        if not self.updated_at:
            self.updated_at = self.created_at

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProbeCase":
        expect = data.get("expect")
        return cls(
            id=str(data.get("id", "")),
            book_id=str(data.get("book_id", "")),
            question=str(data.get("question", "")),
            kind=str(data.get("kind", "real")),
            expect=expect if isinstance(expect, dict) else {},
            holdout=bool(data.get("holdout", False)),
            status=str(data.get("status", "active")),
            created_at=str(data.get("created_at", "")),
            updated_at=str(data.get("updated_at", "")),
        )


class ProbeStore:
    def __init__(self, path: Path):
        self.log = _JsonlLog(path)

    def _fold_unlocked(self) -> dict[str, ProbeCase]:
        latest: dict[str, ProbeCase] = {}
        for data in self.log.records_locked():
            try:
                probe = ProbeCase.from_dict(data)
            except (TypeError, ValueError):
                continue
            current = latest.get(probe.id)
            if current is None or probe.updated_at >= current.updated_at:
                latest[probe.id] = probe
        return latest

    def current(self, probe_id: str) -> ProbeCase | None:
        with self.log.lock:
            return self._fold_unlocked().get(probe_id)

    def create(self, probe: ProbeCase) -> ProbeCase:
        with self.log.lock:
            if probe.id in self._fold_unlocked():
                raise ValueError(f"Probe 已存在：{probe.id}")
            probe.status = "active"
            probe.updated_at = _now()
            self.log.append_locked(probe.to_dict())
            return probe

    def _transition(self, probe_id: str, status: str) -> ProbeCase:
        with self.log.lock:
            current = self._fold_unlocked().get(probe_id)
            if current is None:
                raise KeyError(probe_id)
            if current.status == status:
                return current
            updated = ProbeCase.from_dict(current.to_dict())
            updated.status = status
            updated.updated_at = _now()
            self.log.append_locked(updated.to_dict())
            return updated

    def retire(self, probe_id: str) -> ProbeCase:
        return self._transition(probe_id, "retired")

    def restore(self, probe_id: str) -> ProbeCase:
        return self._transition(probe_id, "active")

    def entries(
        self,
        book_id: str | None = None,
        *,
        status: str | None = None,
    ) -> list[ProbeCase]:
        with self.log.lock:
            items = list(self._fold_unlocked().values())
        if book_id is not None:
            items = [item for item in items if item.book_id == book_id]
        if status is not None:
            items = [item for item in items if item.status == status]
        items.sort(key=lambda item: (item.updated_at, item.id), reverse=True)
        return items

    def cases(
        self,
        book_id: str,
        *,
        include_holdout: bool = False,
        status: str = "active",
    ) -> list[ProbeCase]:
        with self.log.lock:
            items = [
                item
                for item in self._fold_unlocked().values()
                if item.book_id == book_id and item.status == status
            ]
        if not include_holdout:
            items = [
                item
                for item in items
                if not item.holdout and item.kind != "holdout"
            ]
        items.sort(key=lambda item: (item.updated_at, item.id), reverse=True)
        return items

    def counts(self) -> dict[str, int]:
        counts = {status: 0 for status in PROBE_STATUSES}
        for probe in self._fold_unlocked().values():
            counts[probe.status] = counts.get(probe.status, 0) + 1
        return counts


class KnowledgeStore:

    def __init__(self, root: Path):
        self.root = Path(root)
        self.wiki = WikiStore(self.root / "wiki.jsonl")
        self.priors = PriorStore(
            self.root / "priors.jsonl",
            self.root / "active_prior.json",
        )
        self.probes = ProbeStore(self.root / "probes.jsonl")
