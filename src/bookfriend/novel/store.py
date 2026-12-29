from __future__ import annotations

import logging
import codecs
import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
import threading
import unicodedata
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

try:
    import fcntl
except ImportError:
    fcntl = None

try:
    import msvcrt
except ImportError:
    msvcrt = None

if msvcrt is not None:
    import ctypes
    from ctypes import wintypes

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _LOCKFILE_EXCLUSIVE_LOCK = 2
    _KERNEL32.LockFileEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_OVERLAPPED),
    ]
    _KERNEL32.LockFileEx.restype = wintypes.BOOL
    _KERNEL32.UnlockFileEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_OVERLAPPED),
    ]
    _KERNEL32.UnlockFileEx.restype = wintypes.BOOL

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

log = logging.getLogger(__name__)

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
MAX_TITLE_CHARS = 200
MAX_AUTHOR_CHARS = 120
_ARTIFACT_RE = re.compile(
    r"^\.(tmp|bak|rm)-([a-z0-9][a-z0-9-]{2,63})-([A-Za-z0-9_]+)$"
)
_STORAGE_UNSAFE_MESSAGE = "书数据存储路径不安全或无法访问。"
_RULES_UNSAFE_MESSAGE = "规则库文件路径不安全或无法访问。"
_FILE_ATTRIBUTE_REPARSE_POINT = getattr(
    stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400
)
_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, "_DataDirLock"] = {}


def novel_root(data_dir: str | Path = "data") -> Path:
    return Path(data_dir) / _NOVEL_DIR_NAME


def rules_path(data_dir: str | Path = "data") -> Path:
    return novel_root(data_dir) / _RULES_FILE_NAME


def library_root(data_dir: str | Path = "data") -> Path:
    return novel_root(data_dir) / _LIBRARY_DIR_NAME


def _is_link(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    return bool(attributes & _FILE_ATTRIBUTE_REPARSE_POINT)


def _resolved_path(path: Path, message: str) -> Path:
    try:
        return path.resolve()
    except (OSError, RuntimeError) as exc:
        raise NovelError("STORAGE_ERROR", message) from exc


def _check_root_layout(data_dir: str | Path) -> tuple[Path, Path, Path, Path]:
    root = _resolved_path(Path(data_dir), _STORAGE_UNSAFE_MESSAGE)
    novel = root / _NOVEL_DIR_NAME
    library = novel / _LIBRARY_DIR_NAME
    rules = novel / _RULES_FILE_NAME
    if _resolved_path(novel, _STORAGE_UNSAFE_MESSAGE) != novel:
        raise NovelError("STORAGE_ERROR", _STORAGE_UNSAFE_MESSAGE)
    if _resolved_path(library, _STORAGE_UNSAFE_MESSAGE) != library:
        raise NovelError("STORAGE_ERROR", _STORAGE_UNSAFE_MESSAGE)
    return root, novel, library, rules


def _book_target(library: Path, book_id: str) -> Path:
    target = library / book_id
    try:
        resolved_target = target.resolve()
    except (OSError, RuntimeError) as exc:
        raise NovelError("STORAGE_ERROR", "无法解析书库路径。") from exc
    if resolved_target.parent != library:
        raise NovelError("INVALID_BOOK_ID", f"非法的书籍 ID：{book_id!r}")
    return target


def _rules_file(data_dir: str | Path) -> tuple[Path, Path]:
    _, novel, _, rules = _check_root_layout(data_dir)
    try:
        resolved_rules = rules.resolve()
    except (OSError, RuntimeError) as exc:
        raise NovelError("STORAGE_ERROR", _RULES_UNSAFE_MESSAGE) from exc
    if resolved_rules.parent != novel:
        raise NovelError("STORAGE_ERROR", _RULES_UNSAFE_MESSAGE)
    return rules, resolved_rules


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


def sanitize_metadata_text(value: object, max_chars: int = MAX_TITLE_CHARS) -> str:
    if not isinstance(value, str):
        return ""
    chars: list[str] = []
    for char in value:
        if (
            char in {"\r", "\n", "\t"}
            or unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
        ):
            chars.append(" ")
        else:
            chars.append(char)
    cleaned = re.sub(r"\s+", " ", "".join(chars)).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rstrip()
    return cleaned


def sanitize_source_name(filename: object) -> str:
    raw = filename if isinstance(filename, str) else ""
    cleaned = raw.replace("\\", "/")
    cleaned = "".join(
        char
        for char in cleaned
        if unicodedata.category(char) not in {"Cc", "Cf", "Cs", "Zl", "Zp"}
    )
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
        except OSError as exc:
            log.warning(
                "novel temp file unlink failed: %s", type(exc).__name__, exc_info=True
            )
        raise


def _lock_key(data_dir: str | Path) -> str:
    try:
        normalized = str(Path(data_dir).resolve())
    except OSError:
        normalized = os.path.abspath(os.fspath(data_dir))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:32]


class _ProcessLock:
    __slots__ = ("handle", "overlapped")

    def __init__(self, handle: Any, overlapped: Any = None) -> None:
        self.handle = handle
        self.overlapped = overlapped


def _acquire_process_lock(key: str, *, shared: bool = False) -> _ProcessLock:
    lock_dir = Path(tempfile.gettempdir()) / "bookfriend-novel-locks"
    try:
        lock_dir.mkdir(parents=True, exist_ok=True)
        handle = open(lock_dir / f"{key}.lock", "a+b")
    except OSError as exc:
        raise NovelError("STORAGE_ERROR", "无法创建数据目录锁文件。") from exc
    overlapped: Any = None
    try:
        if msvcrt is not None:
            if handle.seek(0, os.SEEK_END) == 0:
                handle.write(b"\0")
                handle.flush()
            overlapped = _OVERLAPPED()
            flags = 0 if shared else _LOCKFILE_EXCLUSIVE_LOCK
            ok = _KERNEL32.LockFileEx(
                msvcrt.get_osfhandle(handle.fileno()),
                flags,
                0,
                1,
                0,
                ctypes.byref(overlapped),
            )
            if not ok:
                error = ctypes.get_last_error()
                raise OSError(error, "LockFileEx failed")
        elif fcntl is not None:
            fcntl.flock(
                handle.fileno(),
                fcntl.LOCK_SH if shared else fcntl.LOCK_EX,
            )
    except BaseException:
        try:
            handle.close()
        except OSError as exc:
            log.warning(
                "novel lock handle close failed: %s", type(exc).__name__, exc_info=True
            )
        raise
    return _ProcessLock(handle, overlapped)


def _release_process_lock(lock: _ProcessLock) -> None:
    try:
        if msvcrt is not None:
            try:
                _KERNEL32.UnlockFileEx(
                    msvcrt.get_osfhandle(lock.handle.fileno()),
                    0,
                    1,
                    0,
                    ctypes.byref(lock.overlapped),
                )
            except OSError as exc:
                log.warning(
                    "novel lock unlock failed: %s", type(exc).__name__, exc_info=True
                )
        elif fcntl is not None:
            try:
                fcntl.flock(lock.handle.fileno(), fcntl.LOCK_UN)
            except OSError as exc:
                log.warning(
                    "novel lock unlock failed: %s", type(exc).__name__, exc_info=True
                )
    finally:
        try:
            lock.handle.close()
        except OSError as exc:
            log.warning(
                "novel lock handle close failed: %s", type(exc).__name__, exc_info=True
            )


class _DataDirLock:
    def __init__(self, key: str) -> None:
        self.key = key
        self.condition = threading.Condition(threading.Lock())
        self.readers = 0
        self.reader_threads: dict[int, int] = {}
        self.writer: int | None = None
        self.write_depth = 0
        self.waiting_writers = 0
        self.process_lock: _ProcessLock | None = None

    def _acquire_process(self, shared: bool) -> None:
        try:
            self.process_lock = _acquire_process_lock(
                self.key, shared=shared
            )
        except OSError as exc:
            raise NovelError("STORAGE_ERROR", "无法获取数据目录锁。") from exc

    def _release_process(self) -> None:
        lock = self.process_lock
        self.process_lock = None
        if lock is not None:
            _release_process_lock(lock)

    def acquire_read(self) -> None:
        tid = threading.get_ident()
        with self.condition:
            if self.writer == tid:
                self.reader_threads[tid] = (
                    self.reader_threads.get(tid, 0) + 1
                )
                return
            while self.writer is not None or self.waiting_writers > 0:
                self.condition.wait()
            if self.process_lock is None:
                try:
                    self._acquire_process(True)
                except BaseException:
                    self.condition.notify_all()
                    raise
            self.readers += 1
            self.reader_threads[tid] = self.reader_threads.get(tid, 0) + 1

    def release_read(self) -> None:
        tid = threading.get_ident()
        with self.condition:
            depth = self.reader_threads.get(tid, 0)
            if depth <= 0:
                raise RuntimeError("data dir read lock not held")
            if depth == 1:
                del self.reader_threads[tid]
            else:
                self.reader_threads[tid] = depth - 1
            if self.writer == tid:
                return
            self.readers -= 1
            if self.readers == 0 and self.writer is None:
                self._release_process()
                self.condition.notify_all()

    def acquire_write(self) -> None:
        tid = threading.get_ident()
        with self.condition:
            if self.writer == tid:
                self.write_depth += 1
                return
            if self.reader_threads.get(tid, 0) > 0:
                raise RuntimeError(
                    "cannot upgrade data dir read lock to write lock"
                )
            self.waiting_writers += 1
            acquired = False
            try:
                while self.writer is not None or self.readers > 0:
                    self.condition.wait()
                self._acquire_process(False)
                self.writer = tid
                self.write_depth = 1
                acquired = True
            finally:
                self.waiting_writers -= 1
                if not acquired:
                    self.condition.notify_all()

    def release_write(self) -> None:
        tid = threading.get_ident()
        with self.condition:
            if self.writer != tid or self.write_depth <= 0:
                raise RuntimeError("data dir write lock not held")
            self.write_depth -= 1
            if self.write_depth == 0:
                self.writer = None
                self._release_process()
                self.condition.notify_all()


@contextlib.contextmanager
def _data_dir_lock(
    data_dir: str | Path, *, shared: bool = False
) -> Iterator[None]:
    key = _lock_key(data_dir)
    with _LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = _DataDirLock(key)
            _THREAD_LOCKS[key] = lock
    if shared:
        lock.acquire_read()
    else:
        lock.acquire_write()
    try:
        yield
    finally:
        if shared:
            lock.release_read()
        else:
            lock.release_write()


def _read_rules_bytes(data_dir: str | Path) -> bytes | None:
    _, resolved_rules = _rules_file(data_dir)
    try:
        return resolved_rules.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise NovelError("RULES_CORRUPT", "无法读取规则库文件。") from exc


def _builtin_rule_ids() -> set[str]:
    return {rule.id for rule in BUILTIN_RULES}


def _validate_user_rule_ids(rules: Sequence[Rule]) -> None:
    reserved = _builtin_rule_ids()
    seen_ids: set[str] = set()
    for rule in rules:
        if not isinstance(rule, Rule):
            raise NovelError("RULES_CORRUPT", "规则库文件损坏（规则条目无效）。")
        if not isinstance(rule.id, str) or not rule.id:
            raise NovelError("RULES_CORRUPT", "规则库文件损坏（规则 id 非法）。")
        if rule.id.startswith("builtin:") or rule.id in reserved:
            raise NovelError(
                "RULES_CORRUPT",
                f"规则库文件损坏（规则 id 占用内置保留值：{rule.id}）。",
            )
        if rule.source != "user":
            raise NovelError("RULES_CORRUPT", "规则库文件损坏（用户规则 source 非法）。")
        if rule.id in seen_ids:
            raise NovelError(
                "RULES_CORRUPT", f"规则库文件损坏（规则 id 重复：{rule.id}）。"
            )
        seen_ids.add(rule.id)


def load_user_rules(data_dir: str | Path = "data") -> list[Rule]:
    with _data_dir_lock(data_dir, shared=True):
        raw = _read_rules_bytes(data_dir)
        if raw is None:
            return []
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise NovelError(
                "RULES_CORRUPT", "规则库文件损坏（无法解析 JSON）。"
            ) from exc
        if not isinstance(payload, Mapping):
            raise NovelError("RULES_CORRUPT", "规则库文件损坏（顶层必须是对象）。")
        schema = payload.get("schemaVersion")
        if isinstance(schema, bool) or schema != SCHEMA_VERSION:
            raise NovelError(
                "RULES_CORRUPT",
                f"规则库文件损坏或版本不受支持（需要 schemaVersion={SCHEMA_VERSION}）。",
            )
        raw_rules = payload.get("rules")
        if not isinstance(raw_rules, list):
            raise NovelError("RULES_CORRUPT", "规则库文件损坏（rules 必须是数组）。")
        rules: list[Rule] = []
        for item in raw_rules:
            try:
                rule = rule_from_mapping(item)
            except ValueError as exc:
                raise NovelError("RULES_CORRUPT", f"规则库文件损坏：{exc}") from exc
            rules.append(rule)
        _validate_user_rule_ids(rules)
        return rules


def _serialize_user_rules(rules: Sequence[Rule]) -> str:
    _validate_user_rule_ids(rules)
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "rules": [rule.to_dict() for rule in rules],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _write_user_rules_locked(data_dir: str | Path, rules: Sequence[Rule]) -> bytes:
    text = _serialize_user_rules(rules)
    rules_file, _ = _rules_file(data_dir)
    try:
        _write_text_atomic(rules_file, text)
    except OSError as exc:
        raise NovelError("STORAGE_ERROR", "无法写入规则库文件。") from exc
    return text.encode("utf-8")


def save_user_rules(data_dir: str | Path, rules: Sequence[Rule]) -> None:
    rule_list = list(rules)
    with _data_dir_lock(data_dir):
        _write_user_rules_locked(data_dir, rule_list)


def list_rules(data_dir: str | Path = "data") -> list[dict[str, Any]]:
    user_rules = load_user_rules(data_dir)
    return [rule.to_dict() for rule in BUILTIN_RULES] + [
        rule.to_dict() for rule in user_rules
    ]


def _plan_rule_usage_updates(
    data_dir: str | Path, rule_id: str
) -> list[tuple[Path, str]]:
    _, _, library, _ = _check_root_layout(data_dir)
    if not library.is_dir():
        return []
    try:
        entries = sorted(library.iterdir(), key=lambda item: item.name)
    except OSError as exc:
        raise NovelError("STORAGE_ERROR", "无法读取书库目录。") from exc
    updates: list[tuple[Path, str]] = []
    for entry in entries:
        if entry.name.startswith("."):
            continue
        if BOOK_ID_RE.fullmatch(entry.name) is None:
            continue
        book_dir = _book_target(library, entry.name)
        if not book_dir.is_dir():
            continue
        payload = _read_book_payload(book_dir, entry.name)
        used = payload["rulesUsed"]
        if rule_id not in used:
            continue
        payload["rulesUsed"] = [item for item in used if item != rule_id]
        updates.append(
            (
                book_dir / _BOOK_FILE_NAME,
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            )
        )
    return updates


def _apply_rule_usage_updates(updates: Sequence[tuple[Path, str]]) -> None:
    for path, text in updates:
        try:
            _write_text_atomic(path, text)
        except OSError as exc:
            raise NovelError("STORAGE_ERROR", "无法更新书籍规则记录。") from exc


def remove_rule(rule_id: str, data_dir: str | Path = "data") -> dict[str, Any]:
    if not isinstance(rule_id, str) or not rule_id:
        raise NovelError("RULE_NOT_FOUND", f"找不到规则：{rule_id!r}")
    if rule_id.startswith("builtin:") or any(
        rule.id == rule_id for rule in BUILTIN_RULES
    ):
        raise NovelError("BUILTIN_RULE", f"内置规则不可移除：{rule_id}")
    with _data_dir_lock(data_dir):
        rules = load_user_rules(data_dir)
        removed = next((rule for rule in rules if rule.id == rule_id), None)
        if removed is None:
            raise NovelError("RULE_NOT_FOUND", f"找不到用户规则：{rule_id}")
        kept = [rule for rule in rules if rule.id != rule_id]
        updates = _plan_rule_usage_updates(data_dir, rule_id)
        _apply_rule_usage_updates(updates)
        _write_user_rules_locked(data_dir, kept)
        return removed.to_dict()


def _book_dir(data_dir: str | Path, book_id: str) -> Path:
    validate_book_id(book_id)
    _, _, library, _ = _check_root_layout(data_dir)
    return _book_target(library, book_id)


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
    try:
        resolved_book = book_dir.resolve()
        resolved_parent = book_dir.parent.resolve()
    except (OSError, RuntimeError) as exc:
        raise NovelError(
            "BOOK_CORRUPT", "书数据损坏（书籍目录路径不安全）。"
        ) from exc
    if resolved_book.parent != resolved_parent:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（书籍目录路径不安全）。")
    book_file = book_dir / _BOOK_FILE_NAME
    try:
        resolved_book_file = book_file.resolve()
    except (OSError, RuntimeError) as exc:
        raise NovelError(
            "BOOK_CORRUPT", "书数据损坏（book.json 路径不安全）。"
        ) from exc
    if resolved_book_file.parent != resolved_book:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（book.json 路径不安全）。")
    if not resolved_book_file.is_file():
        raise NovelError("BOOK_CORRUPT", "书数据损坏（缺少 book.json）。")
    try:
        payload = json.loads(resolved_book_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（book.json 无法解析）。") from exc
    validated = _validate_book_payload(payload, expected_id)
    chapters_dir = resolved_book / _CHAPTERS_DIR_NAME
    try:
        resolved_chapters = chapters_dir.resolve()
    except (OSError, RuntimeError) as exc:
        raise NovelError(
            "BOOK_CORRUPT", "书数据损坏（章节目录路径不安全）。"
        ) from exc
    if resolved_chapters.parent != resolved_book:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（章节目录路径不安全）。")
    if not resolved_chapters.is_dir():
        raise NovelError("BOOK_CORRUPT", "书数据损坏（缺少章节目录）。")
    try:
        existing_files: set[str] = set()
        with os.scandir(resolved_chapters) as iterator:
            for entry in iterator:
                if _is_link(Path(entry.path)):
                    try:
                        _chapter_file_path(
                            book_dir,
                            {"file": f"{_CHAPTERS_DIR_NAME}/{entry.name}"},
                        )
                    except NovelError:
                        continue
                if entry.is_file():
                    existing_files.add(entry.name)
    except OSError as exc:
        raise NovelError(
            "BOOK_CORRUPT", "书数据损坏（无法读取章节目录）。"
        ) from exc
    for chapter in validated["chapters"]:
        file_name = chapter["file"].rsplit("/", 1)[-1]
        if file_name not in existing_files:
            raise NovelError("BOOK_CORRUPT", "书数据损坏（章节文件缺失）。")
    return validated


def load_book(book_id: str, data_dir: str | Path = "data") -> dict[str, Any]:
    with _data_dir_lock(data_dir, shared=True):
        book_dir = _book_dir(data_dir, book_id)
        if not book_dir.is_dir():
            raise NovelError("BOOK_NOT_FOUND", f"找不到书：{book_id}")
        return _read_book_payload(book_dir, book_id)


def validate_book(book_id: str, data_dir: str | Path = "data") -> dict[str, Any]:
    with _data_dir_lock(data_dir, shared=True):
        book = load_book(book_id, data_dir)
        book_dir = _book_dir(data_dir, book_id)
        for chapter in book["chapters"]:
            _chapter_lines(book_dir, chapter)
        return book


def book_meta(book_id: str, data_dir: str | Path = "data") -> dict[str, Any]:
    book = load_book(book_id, data_dir)
    return {key: value for key, value in book.items() if key != "chapters"}


class BookList(list):
    def __init__(
        self,
        items: Sequence[dict[str, Any]] = (),
        errors: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        super().__init__(items)
        self.errors: list[dict[str, Any]] = [dict(error) for error in errors]


def _artifact_parts(name: str) -> tuple[str, str] | None:
    match = _ARTIFACT_RE.fullmatch(name)
    if match is None:
        return None
    return match.group(1), match.group(2)


def _guard_message(message: str, data_dir: str | Path) -> str:
    candidates = {str(data_dir)}
    try:
        candidates.add(str(Path(data_dir).resolve()))
    except OSError as exc:
        log.debug("novel data dir resolve failed: %s", type(exc).__name__)
    if any(candidate and candidate in message for candidate in candidates):
        return "书数据损坏或无法读取。"
    return message


def cleanup_library(data_dir: str | Path = "data") -> list[dict[str, Any]]:
    with _data_dir_lock(data_dir):
        _, novel, library, _ = _check_root_layout(data_dir)
        errors: list[dict[str, Any]] = []
        try:
            stale_rules = sorted(novel.glob(f".{_RULES_FILE_NAME}.*.tmp"))
        except OSError:
            stale_rules = []
        for stale in stale_rules:
            if _is_link(stale):
                errors.append(
                    {
                        "id": "",
                        "code": "STORAGE_ERROR",
                        "message": "规则库临时文件路径不安全。",
                    }
                )
                continue
            try:
                _remove_path(stale)
            except OSError:
                errors.append(
                    {
                        "id": "",
                        "code": "STORAGE_ERROR",
                        "message": "无法清理规则库临时文件。",
                    }
                )
        if not library.is_dir():
            return errors
        try:
            entries = sorted(library.iterdir(), key=lambda item: item.name)
        except OSError:
            errors.append(
                {
                    "id": "",
                    "code": "STORAGE_ERROR",
                    "message": "无法读取书库目录。",
                }
            )
            return errors
        for entry in entries:
            parts = _artifact_parts(entry.name)
            if parts is None:
                continue
            kind, book_id = parts
            if _is_link(entry):
                errors.append(
                    {
                        "id": book_id,
                        "code": "STORAGE_ERROR",
                        "message": "书库残留路径不安全。",
                    }
                )
                continue
            try:
                if kind == "bak":
                    target = library / book_id
                    if _is_link(target) or target.exists():
                        _remove_path(entry)
                    else:
                        os.replace(entry, target)
                else:
                    _remove_path(entry)
            except OSError:
                errors.append(
                    {
                        "id": book_id,
                        "code": "STORAGE_ERROR",
                        "message": "无法清理书库残留数据。",
                    }
                )
        return errors


def _needs_cleanup(data_dir: str | Path) -> bool:
    try:
        _, novel, library, _ = _check_root_layout(data_dir)
    except NovelError:
        return False
    try:
        if any(novel.glob(f".{_RULES_FILE_NAME}.*.tmp")):
            return True
        if not library.is_dir():
            return False
        return any(
            _artifact_parts(entry.name) is not None
            for entry in library.iterdir()
        )
    except OSError:
        return False


def list_books(data_dir: str | Path = "data") -> BookList:
    errors: list[dict[str, Any]] = []
    if _needs_cleanup(data_dir):
        errors.extend(cleanup_library(data_dir))
    with _data_dir_lock(data_dir, shared=True):
        _, _, library, _ = _check_root_layout(data_dir)
        if not library.is_dir():
            return BookList([], errors)
        summaries: list[dict[str, Any]] = []
        try:
            entries = sorted(library.iterdir(), key=lambda item: item.name)
        except OSError:
            errors.append(
                {"id": "", "code": "STORAGE_ERROR", "message": "无法读取书库目录。"}
            )
            return BookList(summaries, errors)
        for entry in entries:
            if not BOOK_ID_RE.fullmatch(entry.name):
                continue
            try:
                book_dir = _book_target(library, entry.name)
            except NovelError as exc:
                errors.append(
                    {
                        "id": entry.name,
                        "code": exc.code,
                        "message": _guard_message(exc.message, data_dir),
                    }
                )
                continue
            if not book_dir.is_dir():
                continue
            try:
                book = _read_book_payload(book_dir, entry.name)
            except NovelError as exc:
                errors.append(
                    {
                        "id": entry.name,
                        "code": exc.code,
                        "message": _guard_message(exc.message, data_dir),
                    }
                )
                continue
            except OSError:
                errors.append(
                    {
                        "id": entry.name,
                        "code": "STORAGE_ERROR",
                        "message": "无法读取书数据。",
                    }
                )
                continue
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
        return BookList(summaries, errors)


def list_books_report(data_dir: str | Path = "data") -> dict[str, Any]:
    books = list_books(data_dir)
    return {
        "books": [dict(item) for item in books],
        "errors": [dict(item) for item in books.errors],
    }


list_books_with_errors = list_books_report


def list_chapters(book_id: str, data_dir: str | Path = "data") -> list[dict[str, Any]]:
    book = load_book(book_id, data_dir)
    return [dict(item) for item in book["chapters"]]


def chapters_payload(book_id: str, data_dir: str | Path = "data") -> dict[str, Any]:
    book = load_book(book_id, data_dir)
    book_meta = {key: value for key, value in book.items() if key != "chapters"}
    return {"book": book_meta, "chapters": [dict(item) for item in book["chapters"]]}


def chapters_page(
    book_id: str,
    data_dir: str | Path = "data",
    *,
    offset: int = 0,
    limit: int = 200,
) -> dict[str, Any]:
    if not _is_int(offset) or offset < 0:
        raise NovelError("INVALID_ARGUMENTS", "offset 必须为非负整数。")
    if not _is_int(limit) or limit < 1:
        raise NovelError("INVALID_ARGUMENTS", "limit 必须为正整数。")
    payload = chapters_payload(book_id, data_dir)
    book = payload["book"]
    all_chapters = payload["chapters"]
    total = len(all_chapters)
    selected = (
        [dict(item) for item in all_chapters[offset : offset + limit]]
        if offset < total
        else []
    )
    return {
        "bookId": book["id"],
        "title": book["title"],
        "author": book["author"],
        "chapterCount": book["chapterCount"],
        "charCount": book["charCount"],
        "offset": offset,
        "limit": limit,
        "hasMore": offset + len(selected) < total,
        "chapters": selected,
    }


def _chapter_file_path(book_dir: Path, chapter: Mapping[str, Any]) -> Path:
    relative = chapter["file"]
    if not isinstance(relative, str):
        raise NovelError("BOOK_CORRUPT", "书数据损坏（章节文件路径非法）。")
    if _is_link(book_dir):
        raise NovelError("BOOK_CORRUPT", "书数据损坏（书籍目录路径不安全）。")
    chapters_dir = book_dir / _CHAPTERS_DIR_NAME
    parts = relative.split("/")
    if (
        len(parts) == 2
        and parts[0] == _CHAPTERS_DIR_NAME
        and parts[1] not in {"", ".", ".."}
        and "\\" not in parts[1]
        and ":" not in parts[1]
    ):
        fast_path = chapters_dir / parts[1]
        if not _is_link(chapters_dir) and not _is_link(fast_path):
            return fast_path
    path = book_dir / relative
    try:
        resolved_book = book_dir.resolve()
        resolved_base = chapters_dir.resolve()
        resolved_path = path.resolve()
    except (OSError, RuntimeError) as exc:
        raise NovelError(
            "BOOK_CORRUPT", "书数据损坏（章节文件路径不安全）。"
        ) from exc
    if (
        resolved_base.parent != resolved_book
        or resolved_path.parent != resolved_base
    ):
        raise NovelError("BOOK_CORRUPT", "书数据损坏（章节文件路径不安全）。")
    return path


def _split_chapter_lines(text: str) -> list[str]:
    if text.endswith("\n"):
        text = text[:-1]
    if text == "":
        return []
    return text.split("\n")


def _chapter_lines(book_dir: Path, chapter: Mapping[str, Any]) -> list[str]:
    path = _chapter_file_path(book_dir, chapter)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（章节文件缺失）。") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（章节文件无法读取）。") from exc
    lines = _split_chapter_lines(text)
    if not lines:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（章节文件为空）。")
    expected_lines = chapter.get("lineCount")
    expected_chars = chapter.get("charCount")
    if len(lines) != expected_lines or sum(len(line) for line in lines) != expected_chars:
        raise NovelError("BOOK_CORRUPT", "书数据损坏（章节文件与元数据不一致）。")
    return lines


def read(
    book_id: str,
    seq: int,
    start_line: int | None = None,
    end_line: int | None = None,
    data_dir: str | Path = "data",
) -> dict[str, Any]:
    with _data_dir_lock(data_dir, shared=True):
        book = load_book(book_id, data_dir)
        if not _is_int(seq):
            raise NovelError("INVALID_ARGUMENTS", "seq 必须为整数。")
        chapter = next(
            (item for item in book["chapters"] if item["seq"] == seq),
            None,
        )
        if chapter is None:
            raise NovelError(
                "CHAPTER_NOT_FOUND", f"找不到章节：{book_id} 第 {seq} 节"
            )
        book_dir = _book_dir(data_dir, book_id)
        lines = _chapter_lines(book_dir, chapter)
        total = len(lines)
        if start_line is not None and not _is_int(start_line):
            raise NovelError("INVALID_LINE_RANGE", "行号必须为整数。")
        if end_line is not None and not _is_int(end_line):
            raise NovelError("INVALID_LINE_RANGE", "行号必须为整数。")
        start = 1 if start_line is None else start_line
        end = total if end_line is None else end_line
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


def _title_for_removal(book_dir: Path, fallback: str) -> str:
    try:
        resolved_book = book_dir.resolve()
        resolved_book_file = (book_dir / _BOOK_FILE_NAME).resolve()
    except (OSError, RuntimeError):
        return fallback
    if resolved_book_file.parent != resolved_book:
        return fallback
    try:
        payload = json.loads(resolved_book_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return fallback
    if isinstance(payload, Mapping) and isinstance(payload.get("title"), str):
        cleaned = sanitize_metadata_text(payload["title"], MAX_TITLE_CHARS)
        if cleaned:
            return cleaned
    return fallback


def _clean_metadata_for_update(value: object, *, name: str, max_chars: int) -> str:
    if not isinstance(value, str):
        raise NovelError("INVALID_ARGUMENTS", f"{name} 必须是字符串。")
    chars: list[str] = []
    for char in value:
        if (
            char in {"\r", "\n", "\t"}
            or unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
        ):
            chars.append(" ")
        else:
            chars.append(char)
    cleaned = re.sub(r"\s+", " ", "".join(chars)).strip()
    if len(cleaned) > max_chars:
        raise NovelError("INVALID_ARGUMENTS", f"{name} 不能超过 {max_chars} 个字符。")
    return cleaned


def update_book_meta(
    book_id: str,
    *,
    title: str | None = None,
    author: str | None = None,
    data_dir: str | Path = "data",
) -> dict[str, Any]:
    if title is None and author is None:
        raise NovelError("INVALID_ARGUMENTS", "至少需要提供 title 或 author 之一。")
    cleaned_title: str | None = None
    if title is not None:
        cleaned_title = _clean_metadata_for_update(
            title, name="title", max_chars=MAX_TITLE_CHARS
        )
        if not cleaned_title:
            raise NovelError("INVALID_ARGUMENTS", "title 不能为空。")
    cleaned_author: str | None = None
    if author is not None:
        cleaned_author = _clean_metadata_for_update(
            author, name="author", max_chars=MAX_AUTHOR_CHARS
        )
    with _data_dir_lock(data_dir):
        book_dir = _book_dir(data_dir, book_id)
        if not book_dir.is_dir():
            raise NovelError("BOOK_NOT_FOUND", f"找不到书：{book_id}")
        payload = _read_book_payload(book_dir, book_id)
        updated = dict(payload)
        if cleaned_title is not None:
            updated["title"] = cleaned_title
        if cleaned_author is not None:
            updated["author"] = cleaned_author
        book_file = book_dir / _BOOK_FILE_NAME
        try:
            resolved_book = book_dir.resolve()
            resolved_file = book_file.resolve()
        except (OSError, RuntimeError) as exc:
            raise NovelError("BOOK_CORRUPT", "书数据损坏（book.json 路径不安全）。") from exc
        if resolved_file.parent != resolved_book:
            raise NovelError("BOOK_CORRUPT", "书数据损坏（book.json 路径不安全）。")
        text = json.dumps(updated, ensure_ascii=False, indent=2) + "\n"
        try:
            _write_text_atomic(book_file, text)
        except OSError as exc:
            raise NovelError("STORAGE_ERROR", "保存书籍信息失败。") from exc
        verified = _read_book_payload(book_dir, book_id)
        return {key: value for key, value in verified.items() if key != "chapters"}


def remove_book(book_id: str, data_dir: str | Path = "data") -> dict[str, Any]:
    with _data_dir_lock(data_dir):
        book_dir = _book_dir(data_dir, book_id)
        _, _, library, _ = _check_root_layout(data_dir)
        cleanup_library(data_dir)
        if not book_dir.exists() or not book_dir.is_dir():
            raise NovelError("BOOK_NOT_FOUND", f"找不到书：{book_id}")
        title = _title_for_removal(book_dir, book_id)
        tombstone = library / f".rm-{book_id}-{secrets.token_hex(4)}"
        try:
            os.replace(book_dir, tombstone)
        except FileNotFoundError as exc:
            raise NovelError("BOOK_NOT_FOUND", f"找不到书：{book_id}") from exc
        except OSError as exc:
            raise NovelError("STORAGE_ERROR", "无法移除书。") from exc
        try:
            _remove_path(tombstone)
        except OSError as exc:
            raise NovelError(
                "STORAGE_ERROR",
                "无法完成删除：书数据已移入待清理暂存区，将在下次清理时重试。",
            ) from exc
        return {"id": book_id, "title": title}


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


def _unlink_link(path: Path) -> None:
    try:
        path.unlink()
    except OSError as unlink_exc:
        try:
            path.rmdir()
        except OSError:
            raise unlink_exc


def _tree_contains_link(path: Path) -> bool:
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as iterator:
                for entry in iterator:
                    if _is_link(Path(entry.path)):
                        return True
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
        except OSError:
            return True
    return False


def _remove_tree_safely(path: Path) -> None:
    with os.scandir(path) as iterator:
        entries = list(iterator)
    for entry in entries:
        entry_path = Path(entry.path)
        if _is_link(entry_path):
            _unlink_link(entry_path)
        elif entry.is_dir(follow_symlinks=False):
            _remove_tree_safely(entry_path)
        else:
            entry_path.unlink()
    path.rmdir()


def _remove_path(path: Path) -> None:
    try:
        if _is_link(path):
            _unlink_link(path)
        elif path.is_dir():
            if _tree_contains_link(path):
                _remove_tree_safely(path)
            else:
                shutil.rmtree(path)
        else:
            path.unlink()
    except FileNotFoundError:
        pass


def _replace_book_dir(temp_dir: Path, target: Path, library: Path) -> None:
    backup: Path | None = None
    if _is_link(target) or target.exists():
        backup = library / f".bak-{target.name}-{secrets.token_hex(4)}"
        try:
            os.replace(target, backup)
        except OSError as exc:
            raise NovelError("STORAGE_ERROR", "写入书库失败：无法备份原书数据。") from exc
    try:
        os.replace(temp_dir, target)
    except OSError as exc:
        if backup is not None:
            try:
                os.replace(backup, target)
            except OSError as restore_exc:
                raise NovelError(
                    "STORAGE_ERROR",
                    "写入书库失败，且无法恢复原书备份；请稍后重试或恢复备份。",
                ) from restore_exc
        raise NovelError("STORAGE_ERROR", "写入书库失败。") from exc
    if backup is not None:
        try:
            _remove_path(backup)
        except OSError as exc:
            log.warning(
                "novel backup cleanup failed: %s", type(exc).__name__, exc_info=True
            )


def save_book(
    book: Mapping[str, Any],
    sections: Sequence[Section],
    data_dir: str | Path = "data",
) -> None:
    with _data_dir_lock(data_dir):
        book_id = validate_book_id(book["id"])
        _, _, library, _ = _check_root_layout(data_dir)
        try:
            library.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise NovelError("STORAGE_ERROR", "无法创建书库目录。") from exc
        _, _, library, _ = _check_root_layout(data_dir)
        cleanup_library(data_dir)
        target = _book_target(library, book_id)
        temp_dir: Path | None = None
        try:
            temp_dir = Path(
                tempfile.mkdtemp(prefix=f".tmp-{book_id}-", dir=str(library))
            )
            _write_book_dir(temp_dir, book, sections)
            _verify_book_dir(temp_dir, book, sections)
            _replace_book_dir(temp_dir, target, library)
            temp_dir = None
        except NovelError:
            raise
        except OSError as exc:
            raise NovelError("STORAGE_ERROR", "写入书库失败。") from exc
        finally:
            if temp_dir is not None:
                try:
                    _remove_path(temp_dir)
                except OSError as exc:
                    log.warning(
                        "novel temp dir cleanup failed: %s",
                        type(exc).__name__,
                        exc_info=True,
                    )


def _restore_rules(
    data_dir: str | Path,
    previous_bytes: bytes | None,
    *,
    expected_bytes: bytes,
) -> bool:
    path, resolved_rules = _rules_file(data_dir)
    try:
        current = resolved_rules.read_bytes()
    except FileNotFoundError:
        current = None
    except OSError as exc:
        raise NovelError("STORAGE_ERROR", "无法读取规则库文件以回滚。") from exc
    if current != expected_bytes:
        return False
    try:
        if previous_bytes is None:
            path.unlink(missing_ok=True)
        else:
            _write_text_atomic(path, previous_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise NovelError("STORAGE_ERROR", "规则库文件回滚失败。") from exc
    return True


def _rollback_failure(original: BaseException) -> NovelError:
    if isinstance(original, NovelError):
        return NovelError(
            original.code,
            f"{original.message}（规则库回滚失败，请检查规则库文件。）",
            prompt=original.prompt,
        )
    return NovelError(
        "STORAGE_ERROR", "写入失败，且规则库回滚失败，请检查规则库文件。"
    )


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
    fallback_title = sanitize_metadata_text(
        Path(clean_name).stem, MAX_TITLE_CHARS
    ) or "未命名"
    if title is None:
        resolved_title = fallback_title
    else:
        resolved_title = sanitize_metadata_text(title, MAX_TITLE_CHARS)
        if not resolved_title:
            resolved_title = fallback_title
    resolved_author = (
        "" if author is None else sanitize_metadata_text(author, MAX_AUTHOR_CHARS)
    )

    with _data_dir_lock(data_dir):
        previous_rules = load_user_rules(data_dir)
        previous_rules_bytes = _read_rules_bytes(data_dir)
        result = slice_text(text, matching_rules(previous_rules))
        learned_payload: dict[str, Any] | None = None
        persisted_rule: Rule | None = None
        expected_rules_bytes: bytes | None = None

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
            learned = learn_rule(sample_list, text, previous_rules)
            learned_payload = {
                "id": learned.rule.id,
                "pattern": learned.rule.pattern,
                "source": "user",
                "sample": learned.sample,
            }
            if learned.is_new:
                final_rules = list(previous_rules) + [learned.rule]
                expected_rules_bytes = _write_user_rules_locked(data_dir, final_rules)
                persisted_rule = learned.rule
            else:
                final_rules = list(previous_rules)
            result = slice_text(text, matching_rules(final_rules))
            if not result.ok:
                failure = NovelError(
                    "CHAPTER_FORMAT_FAILED",
                    "学习到用户规则后重新匹配全书仍未通过章节校验，未写入规则库或书库。",
                )
                if (
                    persisted_rule is not None
                    and expected_rules_bytes is not None
                ):
                    try:
                        _restore_rules(
                            data_dir,
                            previous_rules_bytes,
                            expected_bytes=expected_rules_bytes,
                        )
                    except NovelError as rollback_exc:
                        raise _rollback_failure(failure) from rollback_exc
                raise failure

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
        except Exception as original:
            if persisted_rule is not None and expected_rules_bytes is not None:
                try:
                    _restore_rules(
                        data_dir,
                        previous_rules_bytes,
                        expected_bytes=expected_rules_bytes,
                    )
                except NovelError as rollback_exc:
                    raise _rollback_failure(original) from rollback_exc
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
    "MAX_AUTHOR_CHARS",
    "MAX_TITLE_CHARS",
    "SCHEMA_VERSION",
    "BookList",
    "chapters_page",
    "chapters_payload",
    "cleanup_library",
    "compute_book_id",
    "decode_bytes",
    "decode_text",
    "import_book",
    "import_bytes",
    "library_root",
    "list_books",
    "list_books_report",
    "list_books_with_errors",
    "list_chapters",
    "list_rules",
    "load_book",
    "load_user_rules",
    "novel_root",
    "read",
    "remove_book",
    "remove_rule",
    "rules_path",
    "sanitize_metadata_text",
    "sanitize_source_name",
    "save_book",
    "save_user_rules",
    "validate_book",
    "validate_book_id",
]
