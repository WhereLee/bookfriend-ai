from __future__ import annotations

import codecs
import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

from .errors import NovelError
from .learning import (
    CHAPTER_FORMAT_MESSAGE,
    CHAPTER_FORMAT_PROMPT,
    learn_rule,
    utc_now_iso,
)
from .rules import (
    BUILTIN_RULES,
    Rule,
    Section,
    matching_rules,
    rule_from_mapping,
    slice_text,
)

SCHEMA_VERSION = 1
BOOK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,63}$")
_MAX_SLUG_CHARS = 55
_NOVEL_DIR_NAME = "novel"
_LIBRARY_DIR_NAME = "library"
_CHAPTERS_DIR_NAME = "chapters"
_RULES_FILE_NAME = "rules.json"
_BOOK_FILE_NAME = "book.json"
_UPLOAD_FALLBACK_NAME = "upload.txt"
_MAX_SOURCE_NAME_CHARS = 255


def novel_root(data_dir: str | Path = "data") -> Path:
    return Path(data_dir) / _NOVEL_DIR_NAME


def rules_path(data_dir: str | Path = "data") -> Path:
    return novel_root(data_dir) / _RULES_FILE_NAME


def library_root(data_dir: str | Path = "data") -> Path:
    return novel_root(data_dir) / _LIBRARY_DIR_NAME


def validate_book_id(book_id: object) -> str:
    if not isinstance(book_id, str) or not BOOK_ID_RE.fullmatch(book_id):
        raise NovelError("INVALID_BOOK_ID", f"非法的书籍 ID：{book_id!r}")
    return book_id


def compute_book_id(title: str, source_sha256: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    slug = slug[:_MAX_SLUG_CHARS].strip("-")
    if not slug:
        slug = "book"
    book_id = f"{slug}-{source_sha256[:8].lower()}"
    validate_book_id(book_id)
    return book_id


def sanitize_source_name(filename: object) -> str:
    raw = filename if isinstance(filename, str) else ""
    cleaned = raw.replace("\\", "/").replace("\x00", "")
    if (
        len(cleaned) >= 2
        and cleaned[0].isascii()
        and cleaned[0].isalpha()
        and cleaned[1] == ":"
    ):
        cleaned = cleaned[2:]
    name = cleaned.rsplit("/", 1)[-1].strip()
    if not name or name in {".", ".."}:
        return _UPLOAD_FALLBACK_NAME
    if len(name) > _MAX_SOURCE_NAME_CHARS:
        stem = name
        suffix = ""
        dot = name.rfind(".")
        if 0 < dot < len(name) - 1 and len(name) - dot <= 16:
            stem = name[:dot]
            suffix = name[dot:]
        name = stem[: _MAX_SOURCE_NAME_CHARS - len(suffix)].rstrip() + suffix
    if not name or name in {".", ".."} or not Path(name).stem:
        return _UPLOAD_FALLBACK_NAME
    return name


def _normalize_text(text: str) -> str:
    if text.startswith("\ufeff"):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _decode_named(raw: bytes, encoding: str) -> tuple[str, str]:
    try:
        info = codecs.lookup(encoding)
    except LookupError as exc:
        raise NovelError("ENCODING_ERROR", f"不支持的编码：{encoding}") from exc
    try:
        text = raw.decode(info.name, errors="strict")
    except (UnicodeError, LookupError) as exc:
        raise NovelError(
            "ENCODING_ERROR",
            f"无法按 {encoding} 严格解码文件；请确认 --encoding 是否正确（不会静默替换坏字符）。",
        ) from exc
    return _normalize_text(text), info.name


def decode_text(raw: bytes, encoding: str | None = None) -> tuple[str, str]:
    if encoding:
        return _decode_named(raw, encoding)
    if raw.startswith(codecs.BOM_UTF8):
        try:
            text = raw.decode("utf-8-sig", errors="strict")
        except UnicodeError as exc:
            raise NovelError(
                "ENCODING_ERROR",
                "文件带 UTF-8 BOM，但内容无法按 UTF-8 严格解码；请用 --encoding 显式指定编码。",
            ) from exc
        return _normalize_text(text), "utf-8-sig"
    if raw.startswith(codecs.BOM_UTF16_LE):
        try:
            text = raw.decode("utf-16-le", errors="strict")
        except UnicodeError as exc:
            raise NovelError(
                "ENCODING_ERROR",
                "文件带 UTF-16 LE BOM，但内容无法按 UTF-16 LE 严格解码；请用 --encoding 显式指定编码。",
            ) from exc
        return _normalize_text(text), "utf-16-le"
    if raw.startswith(codecs.BOM_UTF16_BE):
        try:
            text = raw.decode("utf-16-be", errors="strict")
        except UnicodeError as exc:
            raise NovelError(
                "ENCODING_ERROR",
                "文件带 UTF-16 BE BOM，但内容无法按 UTF-16 BE 严格解码；请用 --encoding 显式指定编码。",
            ) from exc
        return _normalize_text(text), "utf-16-be"
    try:
        text = raw.decode("utf-8", errors="strict")
        return _normalize_text(text), "utf-8"
    except UnicodeError:
        pass
    try:
        text = raw.decode("gb18030", errors="strict")
        return _normalize_text(text), "gb18030"
    except UnicodeError as exc:
        raise NovelError(
            "ENCODING_ERROR",
            "无法自动识别文件编码（UTF-8 与 GB18030 均解码失败）；请用 --encoding 显式指定编码。",
        ) from exc


decode_bytes = decode_text


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except BaseException:
        try:
            temp_path.unlink()
        except OSError:
            pass
        raise


def load_user_rules(data_dir: str | Path = "data") -> list[Rule]:
    path = rules_path(data_dir)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise NovelError("RULES_CORRUPT", f"无法读取规则库文件 {path}：{exc}") from exc
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NovelError(
            "RULES_CORRUPT", f"规则库文件损坏（无法解析 JSON）：{path}"
        ) from exc
    if not isinstance(payload, Mapping):
        raise NovelError("RULES_CORRUPT", f"规则库文件损坏（顶层必须是对象）：{path}")
    schema = payload.get("schemaVersion")
    if isinstance(schema, bool) or schema != SCHEMA_VERSION:
        raise NovelError(
            "RULES_CORRUPT",
            f"规则库文件损坏或版本不受支持（需要 schemaVersion={SCHEMA_VERSION}）：{path}",
        )
    raw_rules = payload.get("rules")
    if not isinstance(raw_rules, list):
        raise NovelError("RULES_CORRUPT", f"规则库文件损坏（rules 必须是数组）：{path}")
    rules: list[Rule] = []
    seen_ids: set[str] = set()
    for item in raw_rules:
        try:
            rule = rule_from_mapping(item)
        except ValueError as exc:
            raise NovelError("RULES_CORRUPT", f"规则库文件损坏：{exc}") from exc
        if rule.id in seen_ids:
            raise NovelError(
                "RULES_CORRUPT", f"规则库文件损坏（规则 id 重复：{rule.id}）"
            )
        seen_ids.add(rule.id)
        rules.append(rule)
    return rules


def save_user_rules(data_dir: str | Path, rules: Sequence[Rule]) -> None:
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "rules": [rule.to_dict() for rule in rules],
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        _write_text_atomic(rules_path(data_dir), text)
    except OSError as exc:
        raise NovelError("STORAGE_ERROR", f"无法写入规则库文件：{exc}") from exc


def list_rules(data_dir: str | Path = "data") -> list[dict[str, Any]]:
    user_rules = load_user_rules(data_dir)
    return [rule.to_dict() for rule in BUILTIN_RULES] + [
        rule.to_dict() for rule in user_rules
    ]


def remove_rule(rule_id: str, data_dir: str | Path = "data") -> dict[str, Any]:
    if not isinstance(rule_id, str) or not rule_id:
        raise NovelError("RULE_NOT_FOUND", f"找不到规则：{rule_id!r}")
    if any(rule.id == rule_id for rule in BUILTIN_RULES):
        raise NovelError("BUILTIN_RULE", f"内置规则不可移除：{rule_id}")
    rules = load_user_rules(data_dir)
    removed = next((rule for rule in rules if rule.id == rule_id), None)
    if removed is None:
        raise NovelError("RULE_NOT_FOUND", f"找不到用户规则：{rule_id}")
    kept = [rule for rule in rules if rule.id != rule_id]
    save_user_rules(data_dir, kept)
    return removed.to_dict()


def _book_dir(data_dir: str | Path, book_id: str) -> Path:
    validate_book_id(book_id)
    library = library_root(data_dir)
    target = library / book_id
    try:
        resolved_library = library.resolve()
        resolved_target = target.resolve()
    except (OSError, RuntimeError) as exc:
        raise NovelError("STORAGE_ERROR", f"无法解析书库路径：{exc}") from exc
    if resolved_target.parent != resolved_library:
        raise NovelError("INVALID_BOOK_ID", f"非法的书籍 ID：{book_id!r}")
    return target


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_book_payload(
    payload: object, expected_id: str
) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise NovelError("BOOK_CORRUPT", "书数据损坏（book.json 顶层必须是对象）。")
    schema = payload.get("schemaVersion")
    if isinstance(schema, bool) or schema != SCHEMA_VERSION:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（schemaVersion 不受支持）。")
    book_id = payload.get("id")
    if book_id != expected_id or not BOOK_ID_RE.fullmatch(str(book_id)):
        raise NovelError("BOOK_CORRUPT", "书数据损坏（id 与目录不一致）。")
    for key in ("title", "author", "sourceName", "sourceSha256", "encoding", "createdAt"):
        if not isinstance(payload.get(key), str):
            raise NovelError("BOOK_CORRUPT", f"书数据损坏（{key} 字段缺失或类型错误）。")
    source_name = payload["sourceName"]
    if (
        not source_name
        or "/" in source_name
        or "\\" in source_name
        or "\x00" in source_name
        or source_name in {".", ".."}
        or os.path.isabs(source_name)
    ):
        raise NovelError("BOOK_CORRUPT", "书数据损坏（sourceName 必须仅为源文件名）。")
    if not _is_int(payload.get("charCount")) or payload["charCount"] < 0:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（charCount 非法）。")
    if not _is_int(payload.get("chapterCount")) or payload["chapterCount"] < 0:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（chapterCount 非法）。")
    rules_used = payload.get("rulesUsed")
    if not isinstance(rules_used, list) or not all(
        isinstance(item, str) for item in rules_used
    ):
        raise NovelError("BOOK_CORRUPT", "书数据损坏（rulesUsed 非法）。")
    chapters = payload.get("chapters")
    if not isinstance(chapters, list):
        raise NovelError("BOOK_CORRUPT", "书数据损坏（chapters 必须是数组）。")
    if payload["chapterCount"] != len(chapters):
        raise NovelError("BOOK_CORRUPT", "书数据损坏（chapterCount 与章节数不一致）。")
    total_chars = 0
    for index, item in enumerate(chapters, start=1):
        if not isinstance(item, Mapping):
            raise NovelError("BOOK_CORRUPT", "书数据损坏（章节条目必须是对象）。")
        seq = item.get("seq")
        if not _is_int(seq) or seq != index:
            raise NovelError("BOOK_CORRUPT", "书数据损坏（章节 seq 非法）。")
        if not isinstance(item.get("title"), str):
            raise NovelError("BOOK_CORRUPT", "书数据损坏（章节 title 非法）。")
        if item.get("kind") not in ("chapter", "extra"):
            raise NovelError("BOOK_CORRUPT", "书数据损坏（章节 kind 非法）。")
        volume = item.get("volume")
        if volume is not None and not isinstance(volume, str):
            raise NovelError("BOOK_CORRUPT", "书数据损坏（章节 volume 非法）。")
        line_count = item.get("lineCount")
        char_count = item.get("charCount")
        if not _is_int(line_count) or line_count < 0:
            raise NovelError("BOOK_CORRUPT", "书数据损坏（章节 lineCount 非法）。")
        if not _is_int(char_count) or char_count < 0:
            raise NovelError("BOOK_CORRUPT", "书数据损坏（章节 charCount 非法）。")
        expected_file = f"{_CHAPTERS_DIR_NAME}/{seq:04d}.txt"
        if item.get("file") != expected_file:
            raise NovelError("BOOK_CORRUPT", "书数据损坏（章节文件路径非法）。")
        total_chars += char_count
    if total_chars != payload["charCount"]:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（书级 charCount 与章节之和不一致）。")
    return dict(payload)


def _read_book_payload(book_dir: Path, expected_id: str) -> dict[str, Any]:
    book_file = book_dir / _BOOK_FILE_NAME
    if not book_file.is_file():
        raise NovelError("BOOK_CORRUPT", "书数据损坏（缺少 book.json）。")
    try:
        payload = json.loads(book_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（book.json 无法解析）。") from exc
    return _validate_book_payload(payload, expected_id)


def load_book(book_id: str, data_dir: str | Path = "data") -> dict[str, Any]:
    book_dir = _book_dir(data_dir, book_id)
    if not book_dir.is_dir():
        raise NovelError("BOOK_NOT_FOUND", f"找不到书：{book_id}")
    return _read_book_payload(book_dir, book_id)


def book_meta(book_id: str, data_dir: str | Path = "data") -> dict[str, Any]:
    book = load_book(book_id, data_dir)
    return {key: value for key, value in book.items() if key != "chapters"}


def list_books(data_dir: str | Path = "data") -> list[dict[str, Any]]:
    library = library_root(data_dir)
    if not library.is_dir():
        return []
    summaries: list[dict[str, Any]] = []
    for entry in sorted(library.iterdir(), key=lambda item: item.name):
        if not entry.is_dir() or not BOOK_ID_RE.fullmatch(entry.name):
            continue
        book = load_book(entry.name, data_dir)
        summaries.append(
            {
                "id": book["id"],
                "title": book["title"],
                "author": book["author"],
                "chapterCount": book["chapterCount"],
                "charCount": book["charCount"],
                "createdAt": book["createdAt"],
            }
        )
    return summaries


def list_chapters(book_id: str, data_dir: str | Path = "data") -> list[dict[str, Any]]:
    book = load_book(book_id, data_dir)
    return [dict(item) for item in book["chapters"]]


def chapters_payload(book_id: str, data_dir: str | Path = "data") -> dict[str, Any]:
    book = load_book(book_id, data_dir)
    book_meta = {key: value for key, value in book.items() if key != "chapters"}
    return {"book": book_meta, "chapters": [dict(item) for item in book["chapters"]]}


def _chapter_file_path(book_dir: Path, chapter: Mapping[str, Any]) -> Path:
    relative = chapter["file"]
    if not isinstance(relative, str):
        raise NovelError("BOOK_CORRUPT", "书数据损坏（章节文件路径非法）。")
    chapters_dir = book_dir / _CHAPTERS_DIR_NAME
    path = book_dir / relative
    try:
        resolved_base = chapters_dir.resolve()
        resolved_path = path.resolve()
    except (OSError, RuntimeError) as exc:
        raise NovelError("STORAGE_ERROR", f"无法解析章节文件路径：{exc}") from exc
    if resolved_path.parent != resolved_base:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（章节文件路径不安全）。")
    return path


def _split_chapter_lines(text: str) -> list[str]:
    if text.endswith("\n"):
        text = text[:-1]
    if text == "":
        return []
    return text.split("\n")


def read(
    book_id: str,
    seq: int,
    start_line: int | None = None,
    end_line: int | None = None,
    data_dir: str | Path = "data",
) -> dict[str, Any]:
    book = load_book(book_id, data_dir)
    requested_seq: object = seq
    if isinstance(requested_seq, str) and requested_seq.strip().isdigit():
        requested_seq = int(requested_seq.strip())
    chapter = next(
        (item for item in book["chapters"] if item["seq"] == requested_seq),
        None,
    )
    if chapter is None:
        raise NovelError("CHAPTER_NOT_FOUND", f"找不到章节：{book_id} 第 {seq} 节")
    book_dir = _book_dir(data_dir, book_id)
    path = _chapter_file_path(book_dir, chapter)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（章节文件缺失）。") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（章节文件无法读取）。") from exc
    lines = _split_chapter_lines(text)
    total = len(lines)
    start = 1 if start_line is None else start_line
    end = total if end_line is None else end_line
    if not _is_int(start) or not _is_int(end):
        raise NovelError("INVALID_LINE_RANGE", "行号必须为整数。")
    if not (1 <= start <= end <= total):
        raise NovelError(
            "INVALID_LINE_RANGE",
            f"请求行范围非法：{start}..{end}（本章共 {total} 行，行号从 1 开始且为闭区间）。",
        )
    return {
        "bookId": book_id,
        "chapter": chapter["seq"],
        "title": chapter["title"],
        "kind": chapter["kind"],
        "startLine": start,
        "endLine": end,
        "totalLines": total,
        "lines": [
            {"line": number, "text": lines[number - 1]}
            for number in range(start, end + 1)
        ],
    }


def remove_book(book_id: str, data_dir: str | Path = "data") -> dict[str, Any]:
    book_dir = _book_dir(data_dir, book_id)
    book = load_book(book_id, data_dir)
    library = library_root(data_dir)
    try:
        resolved_library = library.resolve()
        resolved_dir = book_dir.resolve()
    except (OSError, RuntimeError) as exc:
        raise NovelError("STORAGE_ERROR", f"无法解析书库路径：{exc}") from exc
    if resolved_dir.parent != resolved_library:
        raise NovelError("INVALID_BOOK_ID", f"非法的书籍 ID：{book_id!r}")
    tombstone = library / f".rm-{book_id}-{secrets.token_hex(4)}"
    try:
        os.replace(book_dir, tombstone)
    except FileNotFoundError as exc:
        raise NovelError("BOOK_NOT_FOUND", f"找不到书：{book_id}") from exc
    except OSError as exc:
        raise NovelError("STORAGE_ERROR", "无法移除书。") from exc
    _remove_path(tombstone)
    return {"id": book["id"], "title": book["title"]}


def _build_book_payload(
    *,
    book_id: str,
    title: str,
    author: str,
    source_name: str,
    source_sha256: str,
    encoding: str,
    sections: Sequence[Section],
    rules_used: Sequence[str],
    created_at: str,
) -> dict[str, Any]:
    chapters: list[dict[str, Any]] = []
    total_chars = 0
    for index, section in enumerate(sections, start=1):
        char_count = section.char_count
        total_chars += char_count
        chapters.append(
            {
                "seq": index,
                "title": section.title,
                "kind": section.kind,
                "volume": section.volume,
                "lineCount": section.line_count,
                "charCount": char_count,
                "file": f"{_CHAPTERS_DIR_NAME}/{index:04d}.txt",
            }
        )
    return {
        "schemaVersion": SCHEMA_VERSION,
        "id": book_id,
        "title": title,
        "author": author,
        "sourceName": source_name,
        "sourceSha256": source_sha256,
        "encoding": encoding,
        "charCount": total_chars,
        "chapterCount": len(chapters),
        "createdAt": created_at,
        "rulesUsed": list(rules_used),
        "chapters": chapters,
    }


def _write_book_dir(
    directory: Path, book: Mapping[str, Any], sections: Sequence[Section]
) -> None:
    chapters_dir = directory / _CHAPTERS_DIR_NAME
    chapters_dir.mkdir(parents=True, exist_ok=True)
    for index, section in enumerate(sections, start=1):
        content = "\n".join(section.lines) + "\n"
        target = chapters_dir / f"{index:04d}.txt"
        with open(target, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
    book_file = directory / _BOOK_FILE_NAME
    text = json.dumps(book, ensure_ascii=False, indent=2) + "\n"
    with open(book_file, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())


def _verify_book_dir(
    directory: Path, book: Mapping[str, Any], sections: Sequence[Section]
) -> None:
    try:
        loaded = _read_book_payload(directory, book["id"])
    except NovelError as exc:
        raise NovelError("STORAGE_ERROR", f"写入校验失败：{exc.message}") from exc
    if len(loaded["chapters"]) != len(sections):
        raise NovelError("STORAGE_ERROR", "写入校验失败：章节数量不一致。")
    for index, (section, chapter_meta) in enumerate(
        zip(sections, loaded["chapters"]), start=1
    ):
        if (
            chapter_meta["seq"] != index
            or chapter_meta["title"] != section.title
            or chapter_meta["kind"] != section.kind
            or chapter_meta["volume"] != section.volume
        ):
            raise NovelError("STORAGE_ERROR", "写入校验失败：章节元数据不一致。")
        if (
            chapter_meta["lineCount"] != section.line_count
            or chapter_meta["charCount"] != section.char_count
        ):
            raise NovelError("STORAGE_ERROR", "写入校验失败：章节统计不一致。")
        path = _chapter_file_path(directory, chapter_meta)
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise NovelError("STORAGE_ERROR", "写入校验失败：无法读回章节文件。") from exc
        if _split_chapter_lines(content) != list(section.lines):
            raise NovelError("STORAGE_ERROR", "写入校验失败：章节正文与预期不一致。")


def _remove_path(path: Path) -> None:
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink()
    except OSError:
        pass


def _replace_book_dir(temp_dir: Path, target: Path, library: Path) -> None:
    backup: Path | None = None
    if target.exists() or target.is_symlink():
        backup = library / f".bak-{target.name}-{secrets.token_hex(4)}"
        os.replace(target, backup)
    try:
        os.replace(temp_dir, target)
    except OSError:
        if backup is not None:
            try:
                os.replace(backup, target)
            except OSError:
                pass
        raise
    if backup is not None:
        _remove_path(backup)


def save_book(
    book: Mapping[str, Any],
    sections: Sequence[Section],
    data_dir: str | Path = "data",
) -> None:
    book_id = validate_book_id(book["id"])
    library = library_root(data_dir)
    try:
        library.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise NovelError("STORAGE_ERROR", f"无法创建书库目录：{exc}") from exc
    target = library / book_id
    temp_dir: Path | None = None
    try:
        temp_dir = Path(
            tempfile.mkdtemp(prefix=f".tmp-{book_id}-", dir=str(library))
        )
        _write_book_dir(temp_dir, book, sections)
        _verify_book_dir(temp_dir, book, sections)
        if target.exists() or target.is_symlink():
            try:
                resolved_library = library.resolve()
                resolved_target = target.resolve()
            except (OSError, RuntimeError) as exc:
                raise NovelError("INVALID_BOOK_ID", f"非法的书籍 ID：{book_id!r}") from exc
            if resolved_target.parent != resolved_library:
                raise NovelError("INVALID_BOOK_ID", f"非法的书籍 ID：{book_id!r}")
        _replace_book_dir(temp_dir, target, library)
        temp_dir = None
    except NovelError:
        raise
    except OSError as exc:
        raise NovelError("STORAGE_ERROR", f"写入书库失败：{exc}") from exc
    finally:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)


def _restore_rules(
    data_dir: str | Path,
    previous_rules: Sequence[Rule],
    *,
    existed: bool,
) -> None:
    try:
        if existed:
            save_user_rules(data_dir, previous_rules)
        else:
            path = rules_path(data_dir)
            if path.exists():
                path.unlink()
    except (NovelError, OSError):
        pass


def import_bytes(
    raw: bytes,
    source_name: str,
    *,
    data_dir: str | Path = "data",
    title: str | None = None,
    author: str | None = None,
    encoding: str | None = None,
    samples: Sequence[str] | None = None,
) -> dict[str, Any]:
    clean_name = sanitize_source_name(source_name)
    text, used_encoding = decode_text(raw, encoding)
    if not text.strip():
        raise NovelError("EMPTY_FILE", "源文件为空或只有空白，无法导入。")

    source_sha = hashlib.sha256(raw).hexdigest()
    if title is None or not title.strip():
        resolved_title = Path(clean_name).stem
    else:
        resolved_title = title
    resolved_author = "" if author is None else author

    user_rules = load_user_rules(data_dir)
    previous_rules = list(user_rules)
    rules_file_existed = rules_path(data_dir).exists()
    result = slice_text(text, matching_rules(user_rules))
    learned_payload: dict[str, Any] | None = None
    persisted_rule: Rule | None = None

    if not result.ok:
        if not samples:
            raise NovelError(
                "NEEDS_CHAPTER_FORMAT",
                CHAPTER_FORMAT_MESSAGE,
                prompt=CHAPTER_FORMAT_PROMPT,
            )
        sample_list = [sample for sample in samples if isinstance(sample, str)]
        if not sample_list:
            raise NovelError(
                "SAMPLE_INVALID",
                "章节标题样例无效：未提供文本样例。请粘贴包含序号的“第一章”标题行原文（如：第一章 初遇）。",
            )
        learned = learn_rule(sample_list, text, user_rules)
        learned_payload = {
            "id": learned.rule.id,
            "pattern": learned.rule.pattern,
            "source": "user",
            "sample": learned.sample,
        }
        if learned.is_new:
            save_user_rules(data_dir, list(user_rules) + [learned.rule])
            persisted_rule = learned.rule
            final_user_rules = list(user_rules) + [learned.rule]
        else:
            final_user_rules = list(user_rules)
        result = slice_text(text, matching_rules(final_user_rules))
        if not result.ok:
            if persisted_rule is not None:
                _restore_rules(
                    data_dir, previous_rules, existed=rules_file_existed
                )
            raise NovelError(
                "CHAPTER_FORMAT_FAILED",
                "学习到用户规则后重新匹配全书仍未通过章节校验，未写入规则库或书库。",
            )

    book_id = compute_book_id(resolved_title, source_sha)
    created_at = utc_now_iso()
    book = _build_book_payload(
        book_id=book_id,
        title=resolved_title,
        author=resolved_author,
        source_name=clean_name,
        source_sha256=source_sha,
        encoding=used_encoding,
        sections=result.sections,
        rules_used=result.rules_used,
        created_at=created_at,
    )
    try:
        save_book(book, result.sections, data_dir)
    except Exception:
        if persisted_rule is not None:
            _restore_rules(data_dir, previous_rules, existed=rules_file_existed)
        raise

    summary = {
        "id": book["id"],
        "title": book["title"],
        "author": book["author"],
        "chapterCount": book["chapterCount"],
        "charCount": book["charCount"],
        "createdAt": book["createdAt"],
    }
    return {"book": summary, "learnedRule": learned_payload}


def import_book(
    path: str | Path,
    *,
    data_dir: str | Path = "data",
    title: str | None = None,
    author: str | None = None,
    encoding: str | None = None,
    samples: Sequence[str] | None = None,
) -> dict[str, Any]:
    source = Path(path)
    if not source.is_file():
        raise NovelError("FILE_NOT_FOUND", f"找不到要导入的文件：{source}")
    try:
        raw = source.read_bytes()
    except FileNotFoundError as exc:
        raise NovelError("FILE_NOT_FOUND", f"找不到要导入的文件：{source}") from exc
    except OSError as exc:
        raise NovelError("STORAGE_ERROR", f"无法读取源文件：{exc}") from exc
    return import_bytes(
        raw,
        source.name,
        data_dir=data_dir,
        title=title,
        author=author,
        encoding=encoding,
        samples=samples,
    )


__all__ = [
    "BOOK_ID_RE",
    "SCHEMA_VERSION",
    "chapters_payload",
    "compute_book_id",
    "decode_bytes",
    "decode_text",
    "import_book",
    "import_bytes",
    "library_root",
    "list_books",
    "list_chapters",
    "list_rules",
    "load_book",
    "load_user_rules",
    "novel_root",
    "read",
    "remove_book",
    "remove_rule",
    "rules_path",
    "sanitize_source_name",
    "save_book",
    "save_user_rules",
    "validate_book_id",
]
