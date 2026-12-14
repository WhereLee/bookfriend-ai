from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from novel_harness.book import Book

from .atomic import write_json_atomic

_SLUG_RE = re.compile(r"[^0-9A-Za-z\u4e00-\u9fff]+")


def slugify(text: str, *, fallback: str = "book") -> str:
    slug = _SLUG_RE.sub("-", text.strip()).strip("-").lower()
    return slug[:48] or fallback


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class BookRecord:
    id: str
    title: str
    author: str = ""
    status: str = "ready"
    error: str = ""
    source_file: str = ""
    encoding: str = "utf-8"
    chapter_count: int = 0
    char_count: int = 0
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    profile_version: int = 0
    reader_version: int = 0
    corpus_fingerprint: str = ""

    @property
    def root(self) -> Path:
        return self._root

    def bind(self, root: Path) -> "BookRecord":
        self._root = root
        return self

    @property
    def raw_root(self) -> Path:
        return self.root / "raw"

    @property
    def memory_root(self) -> Path:
        return self.root / "memory"

    @property
    def knowledge_root(self) -> Path:
        return self.root / "knowledge"

    @property
    def profile_path(self) -> Path:
        return self.root / "profile.json"

    @property
    def sessions_dir(self) -> Path:
        return self.root / "sessions"

    @property
    def book_json_path(self) -> Path:
        return self.root / "book.json"

    def book(self, library_root: Path) -> Book:
        return Book(library_root, self.id, title=self.title)

    def save(self) -> None:
        self.updated_at = _now()
        self.root.mkdir(parents=True, exist_ok=True)
        write_json_atomic(self.book_json_path, self.to_dict())

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("_root", None)
        return data

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any],
        root: Path,
    ) -> "BookRecord":
        allowed = {
            "id",
            "title",
            "author",
            "status",
            "error",
            "source_file",
            "encoding",
            "chapter_count",
            "char_count",
            "created_at",
            "updated_at",
            "profile_version",
            "reader_version",
            "corpus_fingerprint",
        }
        record = cls(
            **{key: value for key, value in data.items() if key in allowed}
        )
        return record.bind(root)


def corpus_fingerprint(raw: Path, sections: list[dict[str, Any]]) -> str:

    digest = hashlib.sha256()
    for section in sections:
        digest.update(str(section.get("seq", "")).encode("utf-8"))
        digest.update(b"\x1f")
        digest.update(str(section.get("file", "")).encode("utf-8"))
        digest.update(b"\x1f")
        path = raw / str(section.get("file", ""))
        try:
            digest.update(path.read_bytes())
        except OSError:
            digest.update(b"<missing>")
        digest.update(b"\x1e")
    return digest.hexdigest()[:32]


class Library:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def new_id(self, title: str) -> str:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        slug = slugify(title)
        book_id = f"{slug}-{stamp}"
        suffix = 2
        while (self.root / book_id).exists():
            book_id = f"{slug}-{stamp}-{suffix}"
            suffix += 1
        return book_id

    def create_record(
        self,
        *,
        title: str,
        author: str = "",
        source_file: str = "",
        encoding: str = "utf-8",
    ) -> BookRecord:
        book_id = self.new_id(title)
        root = self.root / book_id
        root.mkdir(parents=True, exist_ok=False)
        record = BookRecord(
            id=book_id,
            title=title.strip() or "未命名",
            author=author.strip(),
            source_file=source_file,
            encoding=encoding,
            status="processing",
        ).bind(root)
        record.save()
        return record

    def get(self, book_id: str) -> BookRecord | None:
        root = self.root / book_id
        path = root / "book.json"
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        record = BookRecord.from_dict(data, root)
        if not record.corpus_fingerprint:
            manifest_path = root / "raw" / "manifest.json"
            try:
                manifest = json.loads(
                    manifest_path.read_text(encoding="utf-8")
                )
                sections = manifest.get("sections")
            except (OSError, json.JSONDecodeError):
                sections = None
            if isinstance(sections, list) and sections:
                record.corpus_fingerprint = corpus_fingerprint(
                    root / "raw", sections
                )
        return record

    def list(self) -> list[BookRecord]:
        records: list[BookRecord] = []
        for path in self.root.glob("*/book.json"):
            record = self.get(path.parent.name)
            if record is not None:
                records.append(record)
        records.sort(key=lambda item: item.updated_at, reverse=True)
        return records

    def delete(self, book_id: str) -> bool:
        root = self.root / book_id
        if not root.is_dir():
            return False
        import shutil

        shutil.rmtree(root)
        return True
