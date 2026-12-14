from __future__ import annotations

import json
import re
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .atomic import write_json_atomic
from .library import BookRecord, Library, corpus_fingerprint

_CN_HEADING = re.compile(
    r"^\s*(第[0-9零一二三四五六七八九十百千万两]+[章回节卷部篇][^\n]{0,60})\s*$"
)
_EN_HEADING = re.compile(
    r"^\s*((?:Chapter|CHAPTER|Part|PART)\s+[0-9IVXLCDM]+[^\n]{0,80})\s*$"
)
_MD_HEADING = re.compile(r"^\s*#{1,3}\s+([^\n]{1,80})\s*$")

_UNSAFE_FILE = re.compile(r'[\\/:*?"<>|\s]+')


@dataclass
class ChapterDraft:
    title: str
    lines: list[str]


def detect_encoding(data: bytes) -> str:
    if data.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if data.startswith(b"\xff\xfe"):
        return "utf-16"
    if data.startswith(b"\xfe\xff"):
        return "utf-16"
    for encoding in ("utf-8", "gb18030", "utf-16"):
        try:
            data.decode(encoding)
            return encoding
        except UnicodeDecodeError:
            continue
    return "utf-8"


def decode_text(data: bytes) -> tuple[str, str]:
    encoding = detect_encoding(data)
    text = data.decode(encoding, errors="replace")
    if encoding == "utf-8-sig":
        text = text.lstrip("\ufeff")
    return text.replace("\r\n", "\n").replace("\r", "\n"), encoding


def _heading(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or len(stripped) > 100:
        return None
    if stripped.endswith(("。", "！", "？", "”", "’")):
        return None
    for pattern in (_CN_HEADING, _EN_HEADING, _MD_HEADING):
        match = pattern.match(line)
        if match:
            return match.group(1).strip().lstrip("#").strip()
    return None


def split_chapters(text: str) -> list[ChapterDraft]:
    lines = text.splitlines()
    headings = [
        (index, _heading(line))
        for index, line in enumerate(lines)
        if _heading(line)
    ]
    headings = [(index, title) for index, title in headings if title]
    if len(headings) >= 2:
        chapters: list[ChapterDraft] = []
        preface = lines[: headings[0][0]]
        if any(line.strip() for line in preface):
            chapters.append(ChapterDraft(title="序", lines=preface))
        for position, (index, title) in enumerate(headings):
            end = (
                headings[position + 1][0]
                if position + 1 < len(headings)
                else len(lines)
            )
            body = lines[index + 1 : end]
            if any(line.strip() for line in body):
                chapters.append(
                    ChapterDraft(title=title, lines=body)
                )
        if chapters:
            return chapters

    chunks: list[ChapterDraft] = []
    current: list[str] = []
    chars = 0
    for line in lines:
        current.append(line)
        chars += len(line) + 1
        if chars >= 9000:
            chunks.append(
                ChapterDraft(
                    title=f"片段 {len(chunks) + 1}",
                    lines=current,
                )
            )
            current = []
            chars = 0
    if current and any(line.strip() for line in current):
        chunks.append(
            ChapterDraft(
                title=f"片段 {len(chunks) + 1}",
                lines=current,
            )
        )
    if not chunks:
        raise ValueError("文本为空，或没有可用内容")
    return chunks


def _safe_filename(title: str, seq: int) -> str:
    cleaned = _UNSAFE_FILE.sub("_", title).strip("_")[:40]
    return f"{seq:03d}_{cleaned or 'chapter'}.txt"


def write_book(
    library: Library,
    *,
    title: str,
    author: str,
    text: str,
    source_file: str,
    encoding: str,
) -> BookRecord:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    chapters = split_chapters(normalized)
    record = library.create_record(
        title=title,
        author=author,
        source_file=source_file,
        encoding=encoding,
    )
    try:
        return _write_book_files(
            library,
            record,
            chapters=chapters,
            source_file=source_file,
            encoding=encoding,
        )
    except Exception:
        try:
            library.delete(record.id)
        except OSError:
            pass
        raise


def _write_book_files(
    library: Library,
    record: BookRecord,
    *,
    chapters: list[ChapterDraft],
    source_file: str,
    encoding: str,
) -> BookRecord:
    raw = record.raw_root
    raw.mkdir(parents=True, exist_ok=True)
    memory = record.memory_root
    memory.mkdir(parents=True, exist_ok=True)

    sections = []
    chapter_map = []
    total_chars = 0
    for seq, chapter in enumerate(chapters, 1):
        body = "\n".join(chapter.lines).strip("\n")
        if not body:
            continue
        body += "\n"
        filename = _safe_filename(chapter.title, seq)
        (raw / filename).write_text(body, encoding="utf-8")
        sections.append(
            {
                "seq": seq,
                "kind": "chapter",
                "title": chapter.title,
                "file": filename,
                "chars": len(body),
            }
        )
        summary = " ".join(body.split())[:160]
        chapter_map.append(
            {
                "seq": seq,
                "title": chapter.title,
                "summary": summary,
            }
        )
        total_chars += len(body)

    if not sections:
        raise ValueError("切章后没有正文")

    manifest = {
        "book": record.title,
        "author": record.author,
        "source": source_file,
        "encoding": encoding,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "sections": sections,
    }
    (raw / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (memory / "chapter_map.json").write_text(
        json.dumps(chapter_map, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (memory / "characters.json").write_text("[]\n", encoding="utf-8")
    (memory / "scenes.json").write_text("[]\n", encoding="utf-8")

    record.status = "ready"
    record.chapter_count = len(sections)
    record.char_count = total_chars
    record.corpus_fingerprint = corpus_fingerprint(raw, sections)
    record.save()
    return record


def _write_raw_bundle(
    raw: Path,
    chapters: list[ChapterDraft],
    *,
    source_file: str,
    encoding: str,
) -> tuple[list[dict], list[dict], int]:
    raw.mkdir(parents=True, exist_ok=True)
    sections: list[dict] = []
    chapter_map: list[dict] = []
    total_chars = 0
    for seq, chapter in enumerate(chapters, 1):
        body = "\n".join(chapter.lines).strip("\n")
        if not body:
            continue
        body += "\n"
        filename = _safe_filename(chapter.title, seq)
        (raw / filename).write_text(body, encoding="utf-8")
        sections.append(
            {
                "seq": seq,
                "kind": "chapter",
                "title": chapter.title,
                "file": filename,
                "chars": len(body),
            }
        )
        chapter_map.append(
            {
                "seq": seq,
                "title": chapter.title,
                "summary": " ".join(body.split())[:160],
            }
        )
        total_chars += len(body)
    if not sections:
        raise ValueError("切章后没有正文")
    manifest = {
        "book": "",
        "author": "",
        "source": source_file,
        "encoding": encoding,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "sections": sections,
    }
    (raw / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return sections, chapter_map, total_chars


def replace_book_text(
    record: BookRecord,
    *,
    data: bytes,
    title: str | None = None,
    author: str | None = None,
    source_file: str = "",
) -> BookRecord:

    text, encoding = decode_text(data)
    chapters = split_chapters(text)
    root = record.root
    token = uuid.uuid4().hex[:8]
    temp_raw = root / f".raw-next-{token}"
    temp_memory = root / f".memory-next-{token}"
    old_raw = root / f".raw-old-{token}"
    old_memory = root / f".memory-old-{token}"
    old_profile = root / f".profile-old-{token}.json"
    old_book_map = root / f".book-map-old-{token}.db"
    old_book = record.to_dict()
    previous_fingerprint = record.corpus_fingerprint
    raw_swapped = False
    memory_swapped = False
    profile_moved = False
    map_moved = False
    success = False

    try:
        sections, chapter_map, total_chars = _write_raw_bundle(
            temp_raw,
            chapters,
            source_file=source_file,
            encoding=encoding,
        )
        manifest_path = temp_raw / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["book"] = (title or record.title).strip()
        manifest["author"] = (
            author if author is not None else record.author
        ).strip()
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        fingerprint = corpus_fingerprint(temp_raw, sections)
        content_changed = fingerprint != previous_fingerprint

        preserve_memory = bool(
            not content_changed and record.memory_root.exists()
        )
        if not preserve_memory:
            temp_memory.mkdir(parents=True, exist_ok=True)
            write_json_atomic(temp_memory / "chapter_map.json", chapter_map)
            write_json_atomic(temp_memory / "characters.json", [])
            write_json_atomic(temp_memory / "scenes.json", [])

        if record.raw_root.exists():
            record.raw_root.rename(old_raw)
        temp_raw.rename(record.raw_root)
        raw_swapped = True

        if not preserve_memory:
            if record.memory_root.exists():
                record.memory_root.rename(old_memory)
            temp_memory.rename(record.memory_root)
            memory_swapped = True

        book_map_path = root / "book_map.db"
        if content_changed:
            if record.profile_path.exists():
                record.profile_path.rename(old_profile)
                profile_moved = True
            if book_map_path.exists():
                book_map_path.rename(old_book_map)
                map_moved = True

        if title is not None and title.strip():
            record.title = title.strip()
        if author is not None:
            record.author = author.strip()
        record.status = "ready"
        record.chapter_count = len(sections)
        record.char_count = total_chars
        record.corpus_fingerprint = fingerprint
        if content_changed:
            record.profile_version = 0
        record.save()
        success = True
        return record
    except Exception:
        for key, value in old_book.items():
            if hasattr(record, key):
                setattr(record, key, value)
        try:
            write_json_atomic(record.book_json_path, old_book)
        except OSError:
            pass
        if profile_moved and old_profile.exists():
            try:
                record.profile_path.unlink(missing_ok=True)
                old_profile.rename(record.profile_path)
            except OSError:
                pass
        if map_moved and old_book_map.exists():
            try:
                book_map_path.unlink(missing_ok=True)
                old_book_map.rename(book_map_path)
            except OSError:
                pass
        if memory_swapped:
            try:
                shutil.rmtree(record.memory_root, ignore_errors=True)
                if old_memory.exists():
                    old_memory.rename(record.memory_root)
            except OSError:
                pass
        elif old_memory.exists():
            try:
                old_memory.rename(record.memory_root)
            except OSError:
                pass
        if raw_swapped:
            try:
                shutil.rmtree(record.raw_root, ignore_errors=True)
                if old_raw.exists():
                    old_raw.rename(record.raw_root)
            except OSError:
                pass
        elif old_raw.exists():
            try:
                old_raw.rename(record.raw_root)
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(temp_raw, ignore_errors=True)
        shutil.rmtree(temp_memory, ignore_errors=True)
        if success:
            try:
                shutil.rmtree(old_raw, ignore_errors=True)
                shutil.rmtree(old_memory, ignore_errors=True)
                old_profile.unlink(missing_ok=True)
                old_book_map.unlink(missing_ok=True)
            except OSError:
                pass


def ingest_bytes(
    library: Library,
    *,
    data: bytes,
    title: str,
    author: str = "",
    source_file: str = "",
) -> BookRecord:
    text, encoding = decode_text(data)
    return write_book(
        library,
        title=title,
        author=author,
        text=text,
        source_file=source_file,
        encoding=encoding,
    )


def ingest_file(
    library: Library,
    path: Path,
    *,
    title: str = "",
    author: str = "",
) -> BookRecord:
    data = path.read_bytes()
    return ingest_bytes(
        library,
        data=data,
        title=title or path.stem,
        author=author,
        source_file=path.name,
    )
