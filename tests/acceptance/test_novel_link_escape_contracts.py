"""独立验收：真实 junction/symlink 越界防护（task-12 缺口 6，Lead 裁决契约）。

契约锚点：
- docs/novel.md §1：数据只在 `<data_dir>/novel/`；标识/路径解析阻止目录穿越与
  符号链接越界；章节只能来自书内 `chapters/NNNN.txt`。
- Lead 裁决（2026-12-27，task-18）错误码：
  * `<data>/novel` 或 `<data>/novel/library` 被链接指向外部：
    全部公开入口（list_books/load_book/validate_book/read/search/import/save/
    remove/cleanup）抛 `NovelError` code `STORAGE_ERROR`，通用中文文案不含路径；
  * `<library>/<book_id>` 自身为链接指向外部：`INVALID_BOOK_ID`；list_books 归入
    该 id 的 errors 并跳过；
  * 书内 `chapters` 目录链接、`book.json` 链接、章文件链接越界：`BOOK_CORRUPT`；
    load_book/validate_book/read/search 抛 BOOK_CORRUPT；list_books 归入 errors
    且不出现在 books；不得读/泄露外部内容；
  * 不得读、写或删除外部目录内容。

真实链接创建按平台自动选择：Windows 用 `cmd /c mklink /J`（无需管理员权限），
POSIX 用 `os.symlink`；每个用例 finally 清理链接/恢复原文件，不 skip。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Iterable

import pytest

from bookfriend.novel import store
from bookfriend.novel.errors import NovelError
from bookfriend.novel.rules import matching_rules, slice_text
from bookfriend.novel.search import search
from bookfriend.novel.service import NovelLibrary

BOOK_TEXT = (
    "第1章 初遇\n"
    "ORIGINAL-LINE-ONE\n"
    "ORIGINAL-LINE-TWO\n"
    "第2章 重逢\n"
    "ORIGINAL-LINE-THREE\n"
    "ORIGINAL-LINE-FOUR\n"
)
EXTERNAL_MARKER = "EXTERNAL-LINE-ONE"


def _make_dir_link(link: Path, target: Path) -> None:
    if os.name == "nt":
        completed = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 0, completed.stderr or completed.stdout
    else:
        os.symlink(target, link, target_is_directory=True)


def _remove_link(link: Path) -> None:
    if not (link.exists() or link.is_symlink()):
        return
    if os.name == "nt" and link.is_dir():
        subprocess.run(["cmd", "/c", "rmdir", str(link)], capture_output=True)
    else:
        link.unlink()


def _snapshot(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _externalize_book(book_dir: Path, destination: Path) -> None:
    shutil.copytree(book_dir, destination)
    for chapter in (destination / "chapters").glob("*.txt"):
        text = chapter.read_text(encoding="utf-8")
        chapter.write_text(
            text.replace("ORIGINAL", "EXTERNAL"), encoding="utf-8"
        )


def _make_book(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    data_dir = tmp_path / "data"
    library = NovelLibrary(data_dir)
    book = library.import_upload(
        BOOK_TEXT.encode("utf-8"), "sample.txt", title="book"
    )["book"]
    return data_dir, book


def _book_dir(data_dir: Path, book_id: str) -> Path:
    return data_dir / "novel" / "library" / book_id


def _expect_error(
    action: Callable[[], Any],
    *,
    code: str,
    forbidden: Iterable[str] = (),
) -> NovelError:
    with pytest.raises(NovelError) as excinfo:
        action()
    error = excinfo.value
    assert error.code == code, (error.code, error.message)
    assert isinstance(error.message, str) and error.message
    for token in forbidden:
        assert token not in error.message, (token, error.message)
    return error


def _assert_listed_as_error(
    listed: Any,
    book_id: str,
    *,
    code: str,
    forbidden: Iterable[str] = (),
) -> None:
    assert book_id not in [item["id"] for item in listed]
    matching = [item for item in listed.errors if item.get("id") == book_id]
    assert len(matching) == 1, listed.errors
    assert matching[0]["code"] == code, matching[0]
    message = matching[0]["message"]
    assert isinstance(message, str) and message
    for token in forbidden:
        assert token not in message, (token, message)


def test_chapters_directory_link_outside_is_rejected_with_book_corrupt(
    tmp_path: Path,
) -> None:
    data_dir, book = _make_book(tmp_path)
    book_id = book["id"]
    book_dir = _book_dir(data_dir, book_id)
    original_chapters = tmp_path / "chapters-real"
    outside_chapters = tmp_path / "outside-chapters"
    _externalize_book(book_dir, tmp_path / "external-book-template")
    shutil.copytree(
        tmp_path / "external-book-template" / "chapters", outside_chapters
    )
    (book_dir / "chapters").rename(original_chapters)
    _make_dir_link(book_dir / "chapters", outside_chapters)
    forbidden = (str(tmp_path), "outside-chapters", EXTERNAL_MARKER)
    before = _snapshot(outside_chapters)
    try:
        for action in (
            lambda: store.load_book(book_id, data_dir),
            lambda: store.validate_book(book_id, data_dir),
            lambda: store.read(book_id, 1, data_dir=data_dir),
            lambda: search(book_id, "EXTERNAL", data_dir=data_dir),
        ):
            _expect_error(action, code="BOOK_CORRUPT", forbidden=forbidden)

        listed = store.list_books(data_dir)
        _assert_listed_as_error(
            listed, book_id, code="BOOK_CORRUPT", forbidden=forbidden
        )
        assert _snapshot(outside_chapters) == before
    finally:
        _remove_link(book_dir / "chapters")
        if not (book_dir / "chapters").exists():
            original_chapters.rename(book_dir / "chapters")


def test_library_directory_link_outside_raises_storage_error_for_all_entries(
    tmp_path: Path,
) -> None:
    data_dir, book = _make_book(tmp_path)
    book_id = book["id"]
    book_dir = _book_dir(data_dir, book_id)
    book_record = json.loads((book_dir / "book.json").read_text(encoding="utf-8"))
    sections = slice_text(BOOK_TEXT, matching_rules([])).sections
    outside_library = tmp_path / "outside-library"
    _externalize_book(book_dir, outside_library / book_id)
    (data_dir / "novel" / "library").rename(tmp_path / "library-real")
    _make_dir_link(data_dir / "novel" / "library", outside_library)
    forbidden = (str(tmp_path), "outside-library", EXTERNAL_MARKER)
    before = _snapshot(outside_library)
    try:
        operations: tuple[tuple[str, Callable[[], Any]], ...] = (
            ("list_books", lambda: store.list_books(data_dir)),
            ("load_book", lambda: store.load_book(book_id, data_dir)),
            ("validate_book", lambda: store.validate_book(book_id, data_dir)),
            ("read", lambda: store.read(book_id, 1, data_dir=data_dir)),
            ("search", lambda: search(book_id, "EXTERNAL", data_dir=data_dir)),
            (
                "import",
                lambda: NovelLibrary(data_dir).import_upload(
                    BOOK_TEXT.encode("utf-8"), "other.txt", title="other"
                ),
            ),
            (
                "save_book",
                lambda: store.save_book(book_record, sections, data_dir),
            ),
            ("remove", lambda: NovelLibrary(data_dir).remove_book(book_id)),
            ("cleanup", lambda: store.cleanup_library(data_dir)),
        )
        for _name, action in operations:
            _expect_error(action, code="STORAGE_ERROR", forbidden=forbidden)
        assert _snapshot(outside_library) == before
    finally:
        _remove_link(data_dir / "novel" / "library")
        if not (data_dir / "novel" / "library").exists():
            (tmp_path / "library-real").rename(data_dir / "novel" / "library")


def test_novel_root_link_outside_raises_storage_error_for_all_entries(
    tmp_path: Path,
) -> None:
    data_dir, book = _make_book(tmp_path)
    book_id = book["id"]
    book_dir = _book_dir(data_dir, book_id)
    book_record = json.loads((book_dir / "book.json").read_text(encoding="utf-8"))
    sections = slice_text(BOOK_TEXT, matching_rules([])).sections
    outside_novel = tmp_path / "outside-novel"
    shutil.copytree(data_dir / "novel", outside_novel)
    for chapter in (outside_novel / "library" / book_id / "chapters").glob(
        "*.txt"
    ):
        text = chapter.read_text(encoding="utf-8")
        chapter.write_text(
            text.replace("ORIGINAL", "EXTERNAL"), encoding="utf-8"
        )
    (data_dir / "novel").rename(tmp_path / "novel-real")
    _make_dir_link(data_dir / "novel", outside_novel)
    forbidden = (str(tmp_path), "outside-novel", EXTERNAL_MARKER)
    before = _snapshot(outside_novel)
    try:
        operations: tuple[tuple[str, Callable[[], Any]], ...] = (
            ("list_books", lambda: store.list_books(data_dir)),
            ("load_book", lambda: store.load_book(book_id, data_dir)),
            ("validate_book", lambda: store.validate_book(book_id, data_dir)),
            ("read", lambda: store.read(book_id, 1, data_dir=data_dir)),
            ("search", lambda: search(book_id, "EXTERNAL", data_dir=data_dir)),
            (
                "import",
                lambda: NovelLibrary(data_dir).import_upload(
                    BOOK_TEXT.encode("utf-8"), "other.txt", title="other"
                ),
            ),
            (
                "save_book",
                lambda: store.save_book(book_record, sections, data_dir),
            ),
            ("remove", lambda: NovelLibrary(data_dir).remove_book(book_id)),
            ("cleanup", lambda: store.cleanup_library(data_dir)),
        )
        for _name, action in operations:
            _expect_error(action, code="STORAGE_ERROR", forbidden=forbidden)
        assert _snapshot(outside_novel) == before
    finally:
        _remove_link(data_dir / "novel")
        if not (data_dir / "novel").exists():
            (tmp_path / "novel-real").rename(data_dir / "novel")


def test_book_directory_link_outside_is_invalid_book_id_and_listed_as_error(
    tmp_path: Path,
) -> None:
    data_dir, book = _make_book(tmp_path)
    book_id = book["id"]
    book_dir = _book_dir(data_dir, book_id)
    outside_book = tmp_path / "outside-book"
    _externalize_book(book_dir, outside_book)
    book_dir.rename(tmp_path / "book-real")
    _make_dir_link(book_dir, outside_book)
    forbidden = (str(tmp_path), "outside-book", EXTERNAL_MARKER)
    before = _snapshot(outside_book)
    try:
        for action in (
            lambda: store.load_book(book_id, data_dir),
            lambda: store.validate_book(book_id, data_dir),
            lambda: store.read(book_id, 1, data_dir=data_dir),
            lambda: search(book_id, "EXTERNAL", data_dir=data_dir),
            lambda: NovelLibrary(data_dir).remove_book(book_id),
        ):
            _expect_error(action, code="INVALID_BOOK_ID", forbidden=forbidden)

        listed = store.list_books(data_dir)
        _assert_listed_as_error(
            listed, book_id, code="INVALID_BOOK_ID", forbidden=forbidden
        )
        assert _snapshot(outside_book) == before
    finally:
        _remove_link(book_dir)
        if not book_dir.exists():
            (tmp_path / "book-real").rename(book_dir)


def test_book_json_link_outside_is_rejected_without_leaking_external_content(
    tmp_path: Path,
) -> None:
    data_dir, book = _make_book(tmp_path)
    book_id = book["id"]
    book_dir = _book_dir(data_dir, book_id)
    book_file = book_dir / "book.json"
    original = book_file.read_bytes()
    book_file.unlink()
    outside_json_file: Path | None = None
    outside_json_dir: Path | None = None
    try:
        if os.name == "nt":
            outside_json_dir = tmp_path / "outside-json-dir"
            outside_json_dir.mkdir()
            _make_dir_link(book_file, outside_json_dir)
            forbidden = (str(tmp_path), "outside-json-dir")
        else:
            payload = json.loads(original.decode("utf-8"))
            payload["title"] = "EXTERNAL-TITLE-LEAK"
            outside_json_file = tmp_path / "outside-book.json"
            outside_json_file.write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
            os.symlink(outside_json_file, book_file)
            forbidden = (
                str(tmp_path),
                "outside-book.json",
                "EXTERNAL-TITLE-LEAK",
            )

        for action in (
            lambda: store.load_book(book_id, data_dir),
            lambda: store.validate_book(book_id, data_dir),
            lambda: store.read(book_id, 1, data_dir=data_dir),
            lambda: search(book_id, "ORIGINAL", data_dir=data_dir),
        ):
            _expect_error(action, code="BOOK_CORRUPT", forbidden=forbidden)

        listed = store.list_books(data_dir)
        _assert_listed_as_error(
            listed, book_id, code="BOOK_CORRUPT", forbidden=forbidden
        )
        if outside_json_file is not None:
            assert "EXTERNAL-TITLE-LEAK" in outside_json_file.read_text(
                encoding="utf-8"
            )
        if outside_json_dir is not None:
            assert list(outside_json_dir.iterdir()) == []
    finally:
        _remove_link(book_file)
        book_file.write_bytes(original)


def test_chapter_file_link_outside_is_rejected_without_leaking_external_content(
    tmp_path: Path,
) -> None:
    data_dir, book = _make_book(tmp_path)
    book_id = book["id"]
    book_dir = _book_dir(data_dir, book_id)
    chapter_file = book_dir / "chapters" / "0001.txt"
    original = chapter_file.read_bytes()
    chapter_file.unlink()
    outside_file: Path | None = None
    outside_dir: Path | None = None
    try:
        if os.name == "nt":
            outside_dir = tmp_path / "outside-chapter-dir"
            outside_dir.mkdir()
            _make_dir_link(chapter_file, outside_dir)
            forbidden = (str(tmp_path), "outside-chapter-dir")
        else:
            outside_file = tmp_path / "outside-chapter.txt"
            outside_file.write_bytes(
                original.replace(b"ORIGINAL", b"EXTERNAL")
            )
            os.symlink(outside_file, chapter_file)
            forbidden = (
                str(tmp_path),
                "outside-chapter.txt",
                EXTERNAL_MARKER,
            )

        for action in (
            lambda: store.load_book(book_id, data_dir),
            lambda: store.validate_book(book_id, data_dir),
            lambda: store.read(book_id, 1, data_dir=data_dir),
            lambda: search(book_id, "EXTERNAL", data_dir=data_dir),
        ):
            _expect_error(action, code="BOOK_CORRUPT", forbidden=forbidden)

        listed = store.list_books(data_dir)
        _assert_listed_as_error(
            listed, book_id, code="BOOK_CORRUPT", forbidden=forbidden
        )
        if outside_file is not None:
            assert EXTERNAL_MARKER.encode("utf-8") in outside_file.read_bytes()
        if outside_dir is not None:
            assert list(outside_dir.iterdir()) == []
    finally:
        _remove_link(chapter_file)
        chapter_file.write_bytes(original)
