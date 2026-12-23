from __future__ import annotations

import concurrent.futures
import json
import threading
from pathlib import Path
from typing import Any

from bookfriend.novel import store
from bookfriend.novel.cli import main as cli_main
from bookfriend.novel.errors import NovelError
from bookfriend.novel.rules import Rule
from bookfriend.novel.service import NovelLibrary
from bookfriend.novel_app.domain import (
    _render_chapters,
    _render_read_chapter,
    _render_search,
)

UTF8_BOOK = "第一章 初遇\n甲\n乙\n第二章 重逢\n丙\n"
CUSTOM_A = "【第一话】初遇\n初遇正文\n【第二话】重逢\n重逢正文\n"
CUSTOM_B = "〖第一话〗启程\n启程正文\n〖第二话〗风雨\n风雨正文\n"


def _error(fn) -> NovelError:
    try:
        fn()
    except NovelError as exc:
        return exc
    raise AssertionError("expected NovelError")


def _valid_payload(book_id: str) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "id": book_id,
        "title": "坏书",
        "author": "",
        "sourceName": "bad.txt",
        "sourceSha256": "0" * 64,
        "encoding": "utf-8",
        "charCount": 1,
        "chapterCount": 1,
        "createdAt": "2026-01-01T00:00:00Z",
        "rulesUsed": [],
        "chapters": [
            {
                "seq": 1,
                "title": "第一章",
                "kind": "chapter",
                "volume": None,
                "lineCount": 1,
                "charCount": 1,
                "file": "chapters/0001.txt",
            }
        ],
    }


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def test_list_books_skips_corrupt_and_reports_diagnostics(
    tmp_path: Path, capsys
) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    book = lib.import_upload(UTF8_BOOK.encode("utf-8"), "good.txt", title="好书")["book"]
    library = data_dir / "novel" / "library"
    bad_json = library / "bad-json-book"
    bad_json.mkdir(parents=True)
    (bad_json / "book.json").write_text("{not-json", encoding="utf-8")

    unknown = library / "unknown-schema"
    unknown.mkdir(parents=True)
    (unknown / "book.json").write_text(json.dumps({"schemaVersion": 999, "id": "unknown-schema"}), encoding="utf-8")

    missing_chapters = library / "missing-chapters"
    missing_chapters.mkdir(parents=True)
    _write_json(missing_chapters / "book.json", _valid_payload("missing-chapters"))

    chapters_file = library / "chapters-is-file"
    chapters_file.mkdir(parents=True)
    _write_json(chapters_file / "book.json", _valid_payload("chapters-is-file"))
    (chapters_file / "chapters").write_text("not a directory", encoding="utf-8")

    books = store.list_books(data_dir)
    assert isinstance(books, store.BookList)
    assert [item["id"] for item in books] == [book["id"]]
    assert {item["id"] for item in books.errors} == {
        "bad-json-book",
        "unknown-schema",
        "missing-chapters",
        "chapters-is-file",
    }
    assert all(item["code"] == "BOOK_CORRUPT" for item in books.errors)
    rendered = json.dumps(
        {"books": list(books), "errors": books.errors}, ensure_ascii=False
    )
    assert str(tmp_path) not in rendered
    assert str(data_dir.resolve()) not in rendered

    report = store.list_books_report(data_dir)
    assert [item["id"] for item in report["books"]] == [book["id"]]
    assert {item["id"] for item in report["errors"]} == {
        "bad-json-book",
        "unknown-schema",
        "missing-chapters",
        "chapters-is-file",
    }
    assert [item["id"] for item in lib.list_books()] == [book["id"]]

    assert cli_main(["books", "--data-dir", str(data_dir), "--json"]) == 0
    output = capsys.readouterr().out
    assert [item["id"] for item in json.loads(output)["books"]] == [book["id"]]
    assert str(tmp_path) not in output

    _error(lambda: lib.read("bad-json-book", 1))
    assert lib.chapters_payload(book["id"])["book"]["id"] == book["id"]


def test_remove_corrupt_book_directory_without_load_book(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    library = data_dir / "novel" / "library"
    bad_json = library / "bad-json-book"
    bad_json.mkdir(parents=True)
    (bad_json / "book.json").write_text("{", encoding="utf-8")

    missing = library / "missing-chapters"
    missing.mkdir(parents=True)
    _write_json(missing / "book.json", _valid_payload("missing-chapters"))

    removed = lib.remove_book("bad-json-book")
    assert removed == {"id": "bad-json-book", "title": "bad-json-book"}
    assert not bad_json.exists()

    removed_missing = lib.remove_book("missing-chapters")
    assert removed_missing["id"] == "missing-chapters"
    assert not missing.exists()

    assert _error(lambda: lib.remove_book("missing-book")).code == "BOOK_NOT_FOUND"
    assert _error(lambda: lib.remove_book("Bad Name")).code == "INVALID_BOOK_ID"
    assert _error(lambda: lib.remove_book("../outside")).code == "INVALID_BOOK_ID"
    assert lib.list_books() == []


def test_concurrent_imports_of_different_custom_formats_keep_both_rules(
    tmp_path: Path, monkeypatch
) -> None:
    data_dir = tmp_path / "data"
    stable = NovelLibrary(data_dir).import_upload(
        UTF8_BOOK.encode("utf-8"), "stable.txt", title="稳定书"
    )["book"]
    bar = threading.Barrier(2)
    entered = threading.Event()
    release = threading.Event()

    def gated_verify(*args, _real=store._verify_book_dir):
        _real(*args)
        entered.set()
        release.wait(10)

    monkeypatch.setattr(store, "_verify_book_dir", gated_verify)

    def do_import(text: str, name: str, sample: str) -> dict[str, Any]:
        bar.wait(timeout=5)
        return NovelLibrary(data_dir).import_upload(
            text.encode("utf-8"), name, samples=[sample]
        )

    def read_rules() -> None:
        for _ in range(50):
            store.list_rules(data_dir)

    def direct_reads() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        book_id = stable["id"]
        meta = store.load_book(book_id, data_dir)
        assert store.book_meta(book_id, data_dir)["title"] == "稳定书"
        assert store.list_chapters(book_id, data_dir)[0]["seq"] == 1
        assert store.chapters_payload(book_id, data_dir)["book"]["id"] == book_id
        page = store.chapters_page(book_id, data_dir, offset=0, limit=1)
        assert page["hasMore"] is True
        content = store.read(book_id, 1, data_dir=data_dir)
        found = NovelLibrary(data_dir).search(book_id, "甲")
        return meta, content, found

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        first = pool.submit(do_import, CUSTOM_A, "a.txt", "【第一话】初遇")
        second = pool.submit(do_import, CUSTOM_B, "b.txt", "〖第一话〗启程")
        assert entered.wait(15)
        listing = pool.submit(store.list_books, data_dir)
        reading = pool.submit(read_rules)
        direct = pool.submit(direct_reads)
        blocked = []
        for future in (listing, reading, direct):
            try:
                future.result(timeout=0.5)
            except concurrent.futures.TimeoutError:
                blocked.append(future)
        release.set()
        result_a, result_b = first.result(timeout=30), second.result(timeout=30)
        listed, _ = listing.result(timeout=30), reading.result(timeout=30)
        meta, content, found = direct.result(timeout=30)
        assert len(blocked) == 3

    rule_a = result_a["learnedRule"]["id"]
    rule_b = result_b["learnedRule"]["id"]
    ids = {item["id"] for item in listed}
    assert ids and not listed.errors
    assert stable["id"] in ids
    assert ids <= {stable["id"], result_a["book"]["id"], result_b["book"]["id"]}
    assert meta["title"] == "稳定书"
    assert [item["text"] for item in content["lines"]] == ["甲", "乙"]
    assert found["totalMatches"] == 1 and found["matches"][0]["text"] == "甲"
    user_rules = {rule["id"] for rule in store.list_rules(data_dir) if rule["source"] == "user"}
    assert rule_a != rule_b and user_rules == {rule_a, rule_b}
    assert len(store.list_books(data_dir)) == 3
    for result, expected_rule in ((result_a, rule_a), (result_b, rule_b)):
        meta = store.load_book(result["book"]["id"], data_dir)
        assert expected_rule in meta["rulesUsed"]
        assert all(
            rule_id.startswith("builtin:") or rule_id in user_rules
            for rule_id in meta["rulesUsed"]
        )
    read_entered, read_release = threading.Event(), threading.Event()
    real_read = store._read_book_payload
    def gated_read(book_dir, expected_id):
        if expected_id == stable["id"] and not read_entered.is_set():
            read_entered.set()
            read_release.wait(5)
        return real_read(book_dir, expected_id)
    monkeypatch.setattr(store, "_read_book_payload", gated_read)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        first_read = pool.submit(store.load_book, stable["id"], data_dir)
        assert read_entered.wait(2)
        second_read = pool.submit(store.load_book, stable["id"], data_dir)
        assert second_read.result(timeout=2)["id"] == stable["id"]
        write_blocked = pool.submit(store.save_user_rules, data_dir, [])
        try:
            write_blocked.result(timeout=0.3)
            raise AssertionError("write lock overlapped read")
        except concurrent.futures.TimeoutError:
            pass
        read_release.set()
        assert first_read.result(timeout=5)["id"] == stable["id"]
        write_blocked.result(timeout=5)


def test_concurrent_remove_rule_and_import_does_not_revive_or_lose(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    first = lib.import_upload(
        CUSTOM_A.encode("utf-8"), "first.txt", samples=["【第一话】初遇"]
    )
    rule_a = first["learnedRule"]["id"]
    bar = threading.Barrier(2)

    def remove_existing() -> dict[str, Any]:
        bar.wait(timeout=5)
        return NovelLibrary(data_dir).remove_rule(rule_a)

    def import_new() -> dict[str, Any]:
        bar.wait(timeout=5)
        return NovelLibrary(data_dir).import_upload(
            CUSTOM_B.encode("utf-8"), "second.txt", samples=["〖第一话〗启程"]
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        removing = pool.submit(remove_existing)
        importing = pool.submit(import_new)
        removed = removing.result(timeout=30)
        imported = importing.result(timeout=30)

    assert removed["id"] == rule_a
    rule_b = imported["learnedRule"]["id"]
    user_ids = {
        rule["id"] for rule in store.list_rules(data_dir) if rule["source"] == "user"
    }
    assert user_ids == {rule_b}
    assert rule_a not in store.load_book(first["book"]["id"], data_dir)["rulesUsed"]
    meta = store.load_book(imported["book"]["id"], data_dir)
    assert rule_b in meta["rulesUsed"]
    assert rule_a not in meta["rulesUsed"]
    assert all(
        rule_id.startswith("builtin:") or rule_id in user_ids
        for rule_id in meta["rulesUsed"]
    )


def test_failed_import_rolls_back_rules_conditionally_and_reports_failures(
    tmp_path: Path, monkeypatch
) -> None:
    data_dir = tmp_path / "first"
    lib = NovelLibrary(data_dir)
    real_save = store.save_book

    def fail_save(book, sections, target_dir="data", **kwargs):
        raise NovelError("STORAGE_ERROR", "模拟写入失败")

    monkeypatch.setattr(store, "save_book", fail_save)
    error = _error(lambda: lib.import_upload(CUSTOM_A.encode("utf-8"), "a.txt", samples=["【第一话】初遇"]))
    assert error.code == "STORAGE_ERROR"
    assert not store.rules_path(data_dir).exists()
    assert all(rule["source"] == "builtin" for rule in lib.list_rules())
    assert lib.list_books() == []

    conditional_dir = tmp_path / "conditional"
    conditional_lib = NovelLibrary(conditional_dir)

    def concurrent_then_fail(book, sections, target_dir="data", **kwargs):
        current = store.load_user_rules(conditional_dir)
        extra = Rule(
            id="user-extra001",
            name="并发新增规则",
            kind="chapter",
            pattern=r"^EXTRA$",
            source="user",
            created_at="2026-01-01T00:00:00Z",
        )
        store.save_user_rules(conditional_dir, current + [extra])
        raise NovelError("STORAGE_ERROR", "模拟写入失败")

    monkeypatch.setattr(store, "save_book", concurrent_then_fail)
    error = _error(lambda: conditional_lib.import_upload(CUSTOM_B.encode("utf-8"), "b.txt", samples=["〖第一话〗启程"]))
    assert error.code == "STORAGE_ERROR"
    ids = {rule.id for rule in store.load_user_rules(conditional_dir)}
    assert "user-extra001" in ids
    assert len(ids) == 2

    failure_dir = tmp_path / "restore-failure"
    failure_lib = NovelLibrary(failure_dir)
    monkeypatch.setattr(store, "save_book", real_save)
    failure_lib.import_upload(
        CUSTOM_A.encode("utf-8"), "a.txt", samples=["【第一话】初遇"]
    )

    def fail_save_again(book, sections, target_dir="data", **kwargs):
        raise NovelError("STORAGE_ERROR", "模拟写入失败")

    monkeypatch.setattr(store, "save_book", fail_save_again)
    original_write = store._write_text_atomic
    calls = {"count": 0}

    def failing_write(path: Path, text: str) -> None:
        calls["count"] += 1
        if calls["count"] >= 2:
            raise OSError("disk full")
        original_write(path, text)

    monkeypatch.setattr(store, "_write_text_atomic", failing_write)
    error = _error(lambda: failure_lib.import_upload(CUSTOM_B.encode("utf-8"), "b.txt", samples=["〖第一话〗启程"]))
    assert error.code == "STORAGE_ERROR"
    assert "回滚失败" in error.message

    def fail_lock(_key: str, *args, **kwargs) -> None:
        raise OSError("lock failure")

    monkeypatch.setattr(store, "_acquire_process_lock", fail_lock)
    assert _error(lambda: store.list_rules(tmp_path / "lock-fail")).code == "STORAGE_ERROR"


def test_user_rule_ids_cannot_shadow_builtin_and_duplicates_are_rejected(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    novel = data_dir / "novel"
    novel.mkdir(parents=True)
    reserved = {"id": "builtin:zh-chapter", "name": "伪造内置规则", "kind": "chapter", "pattern": r"^第1章 .*$", "flags": "", "source": "user"}
    rules_file = novel / "rules.json"
    rules_file.write_text(json.dumps({"schemaVersion": 1, "rules": [reserved]}, ensure_ascii=False), encoding="utf-8")
    original = rules_file.read_bytes()
    assert _error(lambda: store.list_rules(data_dir)).code == "RULES_CORRUPT"
    error = _error(lambda: NovelLibrary(data_dir).import_upload("第一章 初遇\n甲\n第二章 重逢\n乙\n".encode("utf-8"), "book.txt"))
    assert error.code == "RULES_CORRUPT"
    assert rules_file.read_bytes() == original

    duplicate_rules = [
        Rule(id="user-dupe0001", name="重复一", kind="chapter", pattern=r"^A$", source="user"),
        Rule(id="user-dupe0001", name="重复二", kind="chapter", pattern=r"^B$", source="user"),
    ]
    assert _error(lambda: store.save_user_rules(data_dir, duplicate_rules)).code == "RULES_CORRUPT"
    builtin_shadow = Rule(id="builtin:zh-chapter", name="伪造", kind="chapter", pattern=r"^A$", source="user")
    assert _error(lambda: store.save_user_rules(data_dir, [builtin_shadow])).code == "RULES_CORRUPT"


def test_corrupt_or_truncated_chapter_raises_book_corrupt_for_read_and_search(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    book = lib.import_upload(UTF8_BOOK.encode("utf-8"), "corrupt.txt", title="损坏")["book"]
    book_id = book["id"]
    chapter_file = data_dir / "novel" / "library" / book_id / "chapters" / "0001.txt"
    original = chapter_file.read_text(encoding="utf-8")

    chapter_file.write_text("", encoding="utf-8")
    assert _error(lambda: lib.read(book_id, 1)).code == "BOOK_CORRUPT"
    assert _error(lambda: lib.search(book_id, "甲")).code == "BOOK_CORRUPT"
    assert _error(lambda: store.validate_book(book_id, data_dir)).code == "BOOK_CORRUPT"

    chapter_file.write_text("甲\n", encoding="utf-8")
    assert _error(lambda: lib.read(book_id, 1)).code == "BOOK_CORRUPT"
    assert _error(lambda: lib.search(book_id, "甲")).code == "BOOK_CORRUPT"

    chapter_file.write_text("甲\n丁丁\n", encoding="utf-8")
    assert _error(lambda: lib.read(book_id, 1)).code == "BOOK_CORRUPT"
    assert _error(lambda: lib.search(book_id, "甲")).code == "BOOK_CORRUPT"

    chapter_file.unlink()
    assert _error(lambda: lib.read(book_id, 1)).code == "BOOK_CORRUPT"
    assert _error(lambda: lib.search(book_id, "甲")).code == "BOOK_CORRUPT"

    chapter_file.write_text(original, encoding="utf-8")
    assert lib.read(book_id, 1)["lines"][0]["text"] == "甲"
    assert lib.search(book_id, "甲")["totalMatches"] == 1


def test_chapters_page_reports_clean_empty_page(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    book = lib.import_upload(UTF8_BOOK.encode("utf-8"), "pages.txt", title="分页")["book"]
    book_id = book["id"]
    first = store.chapters_page(book_id, data_dir, offset=0, limit=1)
    assert first["offset"] == 0 and first["limit"] == 1
    assert first["hasMore"] is True
    assert [item["seq"] for item in first["chapters"]] == [1]
    empty = store.chapters_page(book_id, data_dir, offset=5, limit=1)
    assert empty["offset"] == 5 and empty["limit"] == 1
    assert empty["hasMore"] is False
    assert empty["chapters"] == []
    assert set(empty) >= {
        "bookId", "title", "author", "chapterCount", "charCount",
        "offset", "limit", "hasMore", "chapters",
    }
    for bad_offset in (True, 1.0, -1):
        assert _error(lambda value=bad_offset: store.chapters_page(book_id, data_dir, offset=value)).code == "INVALID_ARGUMENTS"
    for bad_limit in (True, 1.0, 0):
        assert _error(lambda value=bad_limit: store.chapters_page(book_id, data_dir, limit=value)).code == "INVALID_ARGUMENTS"


def test_parameter_contract_rejects_bools_and_non_integer_values(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    book_id = lib.import_upload(UTF8_BOOK.encode("utf-8"), "params.txt")["book"]["id"]

    for bad_seq in (True, 1.0, "1", "１"):
        assert _error(lambda value=bad_seq: lib.read(book_id, value)).code == "INVALID_ARGUMENTS"
    for missing_seq in (0, -1, 99):
        assert _error(lambda value=missing_seq: lib.read(book_id, value)).code == "CHAPTER_NOT_FOUND"
    for bad_line in (True, 1.0, "1"):
        assert _error(lambda value=bad_line: lib.read(book_id, 1, start_line=value)).code == "INVALID_LINE_RANGE"
        assert _error(lambda value=bad_line: lib.read(book_id, 1, end_line=value)).code == "INVALID_LINE_RANGE"
    for kwargs in ({"offset": True}, {"offset": 1.0}, {"offset": -1}, {"limit": True}, {"limit": 1.0}, {"limit": 0}, {"case_sensitive": 1}):
        assert _error(lambda params=kwargs: lib.search(book_id, "甲", **params)).code == "INVALID_ARGUMENTS"


def test_search_render_labels_match_chapter_and_line_separately(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    raw = "第一章 初遇\n甲\n乙\n第二章 重逢\n丙\n".encode("utf-8")
    book = lib.import_upload(raw, "render.txt", title="渲染")["book"]
    payload = lib.search(book["id"], "丙", offset=0, limit=5)
    rendered = "\n".join(block.text for block in _render_search({}, payload))
    assert "共 1 行匹配（显示匹配 #1..#1" in rendered
    assert "第二章 重逢 · 行 1（章序号 2，匹配 #1）：丙" in rendered
    assert "read_chapter" in rendered

    page = lib.search(book["id"], "丙", offset=0, limit=1)
    page["offset"] = 99
    page["matches"] = []
    out_of_range = "\n".join(block.text for block in _render_search({}, page))
    assert "offset=99 已到达或超出末尾" in out_of_range
    assert "0..0" in out_of_range

    chapter_blocks = _render_chapters(
        {},
        {
            "title": "渲染",
            "author": "",
            "chapterCount": 2,
            "charCount": 4,
            "offset": 0,
            "chapters": [
                {
                    "seq": 2,
                    "title": "第二章 重逢",
                    "kind": "chapter",
                    "volume": None,
                    "lineCount": 1,
                    "charCount": 1,
                }
            ],
            "hasMore": False,
        },
    )
    assert "章序号 2 · 第二章 重逢" in chapter_blocks[0].text
    read_blocks = _render_read_chapter(
        {},
        {
            "chapter": 2,
            "title": "第二章 重逢",
            "kind": "chapter",
            "startLine": 1,
            "endLine": 1,
            "totalLines": 1,
            "lines": [{"line": 1, "text": "乙"}],
        },
    )
    assert read_blocks[0].text.startswith("第二章 重逢（章序号 2；行 1–1 / 共 1 行")
    assert "1\t乙" in read_blocks[0].text


def test_chapter_file_path_keeps_traversal_guard_behind_canonical_fast_path(
    tmp_path: Path,
) -> None:
    book_dir = tmp_path / "book"
    (book_dir / "chapters").mkdir(parents=True)
    safe = store._chapter_file_path(book_dir, {"file": "chapters/0001.txt"})
    assert safe == book_dir / "chapters" / "0001.txt"
    for unsafe in (
        "chapters/../book.json",
        "../outside.txt",
        "chapters/nested/0001.txt",
        "/chapters/0001.txt",
    ):
        error = _error(lambda value=unsafe: store._chapter_file_path(book_dir, {"file": value}))
        assert error.code == "BOOK_CORRUPT"


def test_title_author_metadata_is_single_line_and_bounded(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    raw = UTF8_BOOK.encode("utf-8")
    result = lib.import_upload(
        raw,
        "meta.txt",
        title="  标题\n第二行\r\t第三行\x00\x1b  ",
        author="作者\n姓名" + "长" * 300,
    )
    book = result["book"]
    meta = store.load_book(book["id"], data_dir)
    assert set(book) == {"id", "title", "author", "chapterCount", "charCount", "createdAt"}
    assert book["title"] == meta["title"] == "标题 第二行 第三行"
    assert book["author"] == meta["author"]
    for value in (book["title"], book["author"], meta["title"], meta["author"]):
        assert all(char not in value for char in "\r\n\t\x00\x1b")
    assert len(book["title"]) <= store.MAX_TITLE_CHARS
    assert len(book["author"]) <= store.MAX_AUTHOR_CHARS
    assert book["author"].startswith("作者 姓名")

    fallback = lib.import_upload(
        raw, "fallback-name.txt", title="\n\t\x00", author="\x07"
    )["book"]
    assert fallback["title"] == "fallback-name"
    assert fallback["author"] == ""


def test_atomic_overwrite_restore_failure_is_reported_and_recoverable(
    tmp_path: Path, monkeypatch
) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    raw = "第一章 初遇\n原始正文\n第二章 重逢\n原始正文二\n".encode("utf-8")
    book = lib.import_upload(raw, "same.txt", title="同一本", author="原作者")["book"]
    library = data_dir / "novel" / "library"
    real_replace = store.os.replace

    def failing_replace(source, target):
        if Path(source).name.startswith((".tmp-", ".bak-")):
            raise OSError("replace blocked")
        return real_replace(source, target)

    monkeypatch.setattr(store.os, "replace", failing_replace)
    error = _error(lambda: lib.import_upload(raw, "same.txt", title="同一本", author="新作者"))
    assert error.code == "STORAGE_ERROR"
    assert "恢复" in error.message or "备份" in error.message
    assert list(library.glob(".bak-*"))
    assert not (library / book["id"]).exists()

    monkeypatch.setattr(store.os, "replace", real_replace)
    books = lib.list_books()
    assert [item["id"] for item in books] == [book["id"]]
    assert books[0]["author"] == "原作者"
    assert not list(library.glob(".bak-*"))
    assert not list(library.glob(".tmp-*"))


def test_atomic_overwrite_restores_original_when_target_replace_fails(
    tmp_path: Path, monkeypatch
) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    raw = "第一章 初遇\n原始正文\n第二章 重逢\n原始正文二\n".encode("utf-8")
    book = lib.import_upload(raw, "same.txt", title="同一本", author="原作者")["book"]
    library = data_dir / "novel" / "library"
    real_replace = store.os.replace

    def failing_temp_replace(source, target):
        if Path(source).name.startswith(".tmp-"):
            raise OSError("replace blocked")
        return real_replace(source, target)

    monkeypatch.setattr(store.os, "replace", failing_temp_replace)
    error = _error(lambda: lib.import_upload(raw, "same.txt", title="同一本", author="新作者"))
    assert error.code == "STORAGE_ERROR"
    assert store.load_book(book["id"], data_dir)["author"] == "原作者"
    assert not list(library.glob(".bak-*"))
    assert not list(library.glob(".tmp-*"))


def test_delete_failure_returns_error_and_cleanup_retries_tombstone(
    tmp_path: Path, monkeypatch
) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    book = lib.import_upload(UTF8_BOOK.encode("utf-8"), "delete.txt", title="待删除")[
        "book"
    ]
    library = data_dir / "novel" / "library"
    real_rmtree = store.shutil.rmtree

    def failing_rmtree(path, *args, **kwargs):
        raise OSError("directory busy")

    monkeypatch.setattr(store.shutil, "rmtree", failing_rmtree)
    error = _error(lambda: lib.remove_book(book["id"]))
    assert error.code == "STORAGE_ERROR"
    assert list(library.glob(".rm-*"))
    assert not (library / book["id"]).exists()

    monkeypatch.setattr(store.shutil, "rmtree", real_rmtree)
    assert lib.list_books() == []
    assert not list(library.glob(".rm-*"))


def test_cleanup_library_removes_stale_temp_and_restores_backup(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    book = lib.import_upload(UTF8_BOOK.encode("utf-8"), "clean.txt", title="可恢复")["book"]
    library = data_dir / "novel" / "library"
    stale_tmp = library / ".tmp-cleanupbook-abcd1234"
    stale_tmp.mkdir(parents=True)
    (stale_tmp / "junk").write_text("x", encoding="utf-8")
    backup = library / f".bak-{book['id']}-deadbeef"
    stale_rules = data_dir / "novel" / ".rules.json.deadbeef.tmp"
    stale_rules.write_text("{", encoding="utf-8")
    real_replace = store.os.replace
    real_replace(library / book["id"], backup)

    books = lib.list_books()
    assert [item["id"] for item in books] == [book["id"]]
    assert not stale_tmp.exists()
    assert not stale_rules.exists()
    assert not backup.exists()
    assert store.load_book(book["id"], data_dir)["title"] == "可恢复"
