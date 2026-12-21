from __future__ import annotations

import ast
import hashlib
import json
import re
import sys
from pathlib import Path

from bookfriend.novel.errors import NovelError
from bookfriend.novel.service import NovelLibrary

REPO = Path(__file__).resolve().parents[1]
BOOK_ID = re.compile(r"^[a-z0-9][a-z0-9-]{2,63}$")
UTF8_BOOK = "第一章 初遇\n正文甲\n第二章 重逢\n正文乙\n"


def _error(fn) -> NovelError:
    try:
        fn()
    except NovelError as exc:
        return exc
    raise AssertionError("expected NovelError")


def _meta(data_dir: Path, book_id: str) -> dict:
    return json.loads(
        (data_dir / "novel" / "library" / book_id / "book.json").read_text(
            encoding="utf-8"
        )
    )


def _read_texts(lib: NovelLibrary, book_id: str, seq: int) -> list[str]:
    return [item["text"] for item in lib.read(book_id, seq)["lines"]]


def test_import_upload_encodings_and_filename_sanitization(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    raw = UTF8_BOOK.encode("utf-8")
    result = lib.import_upload(raw, r"C:\evil\..\路径\中文 书名.txt")
    book = result["book"]
    assert result["learnedRule"] is None
    assert book["title"] == "中文 书名" and book["author"] == ""
    assert book["chapterCount"] == 2
    assert BOOK_ID.fullmatch(book["id"])
    meta = _meta(data_dir, book["id"])
    assert meta["sourceName"] == "中文 书名.txt"
    assert meta["sourceSha256"] == hashlib.sha256(raw).hexdigest()
    assert meta["encoding"].lower() == "utf-8"
    assert _read_texts(lib, book["id"], 1) == ["正文甲"]

    gb_raw = "第一章 初遇\n山风渐起。\n第二章 重逢\n月色正好。\n".encode("gb18030")
    result = lib.import_upload(gb_raw, "gb.txt")
    gb_meta = _meta(data_dir, result["book"]["id"])
    assert gb_meta["encoding"].lower() == "gb18030"
    assert gb_meta["sourceName"] == "gb.txt"
    assert _read_texts(lib, result["book"]["id"], 2) == ["月色正好。"]

    result = lib.import_upload(raw, "a\x00b.txt")
    assert _meta(data_dir, result["book"]["id"])["sourceName"] == "ab.txt"
    result = lib.import_upload(raw, r"..\..\evil\\")
    assert _meta(data_dir, result["book"]["id"])["sourceName"] == "upload.txt"
    assert result["book"]["title"] == "upload"
    result = lib.import_upload(raw, "x" * 300 + ".txt")
    long_meta = _meta(data_dir, result["book"]["id"])
    assert 1 <= len(long_meta["sourceName"]) <= 255
    assert len(lib.list_books()) == 5


def test_import_upload_title_author_explicit_encoding_and_bad_inputs(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    raw = "第一章 初遇\n甲乙\n第二章 重逢\n丙丁\n".encode("utf-8")
    result = lib.import_upload(raw, "plain.txt", title="自定义书名", author="作者甲")
    book = result["book"]
    assert book["title"] == "自定义书名" and book["author"] == "作者甲"
    meta = _meta(data_dir, book["id"])
    assert meta["sourceName"] == "plain.txt"
    assert meta["author"] == "作者甲"

    big5_raw = "第一章 初遇\n山風漸起。\n第二章 重逢\n月色正好。\n".encode("big5")
    result = lib.import_upload(big5_raw, "big5-book.txt", encoding="big5")
    meta = _meta(data_dir, result["book"]["id"])
    assert meta["encoding"].lower() == "big5"
    assert _read_texts(lib, result["book"]["id"], 1) == ["山風漸起。"]

    for raw_bytes, code in (
        (b"\xff\xff\xff\xff", "ENCODING_ERROR"),
        (b"", "EMPTY_FILE"),
        (b" \t\r\n\n", "EMPTY_FILE"),
    ):
        assert (
            _error(lambda payload=raw_bytes: lib.import_upload(payload, "bad.txt")).code
            == code
        )
    assert (
        _error(
            lambda: lib.import_upload(
                UTF8_BOOK.encode(), "bad.txt", encoding="no-such-codec"
            )
        ).code
        == "ENCODING_ERROR"
    )
    assert len(lib.list_books()) == 2
    assert not (data_dir / "novel" / "rules.json").exists()


def test_import_upload_custom_sample_global_rules_and_second_book(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    custom = "【第一话】初遇\n初遇正文\n【第二话】重逢\n重逢正文\n【第三话】离别\n离别正文\n".encode(
        "utf-8"
    )
    missing = _error(lambda: lib.import_upload(custom, "first.txt"))
    assert missing.code == "NEEDS_CHAPTER_FORMAT"
    assert "第一章" in (missing.prompt or "") and "标题" in (missing.prompt or "")
    assert lib.list_books() == []
    assert all(item["source"] == "builtin" for item in lib.list_rules())

    result = lib.import_upload(custom, "first.txt", samples=["【第一话】初遇"])
    learned = result["learnedRule"]
    assert learned is not None
    assert learned["source"] == "user" and learned["sample"] == "【第一话】初遇"
    assert learned["id"] and learned["pattern"]
    book = result["book"]
    assert book["chapterCount"] == 3
    assert _read_texts(lib, book["id"], 2) == ["重逢正文"]
    meta = _meta(data_dir, book["id"])
    assert learned["id"] in meta["rulesUsed"]
    stored = json.loads((data_dir / "novel" / "rules.json").read_text(encoding="utf-8"))
    assert stored["schemaVersion"] == 1
    assert [item["id"] for item in stored["rules"]] == [learned["id"]]
    assert stored["rules"][0]["sample"] == "【第一话】初遇"
    rules = lib.list_rules()
    user = [item for item in rules if item["source"] == "user"]
    assert [item["id"] for item in user] == [learned["id"]]
    assert any(item["source"] == "builtin" for item in rules)

    second = "【第一话】启程\n启程正文\n【第二话】风雨\n风雨正文\n【第三话】归途\n归途正文\n".encode(
        "utf-8"
    )
    result2 = lib.import_upload(second, "second.txt")
    assert result2["learnedRule"] is None
    assert result2["book"]["chapterCount"] == 3
    assert result2["book"]["id"] != book["id"]
    assert learned["id"] in _meta(data_dir, result2["book"]["id"])["rulesUsed"]
    assert len(lib.list_books()) == 2


def test_import_upload_failed_samples_leave_no_side_effects(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    custom = "【第一话】初遇\n初遇正文\n【第二话】重逢\n重逢正文\n".encode("utf-8")
    invalid = _error(lambda: lib.import_upload(custom, "custom.txt", samples=["初遇"]))
    assert invalid.code == "SAMPLE_INVALID"
    failed = _error(
        lambda: lib.import_upload(custom, "custom.txt", samples=["第1节 归来"])
    )
    assert failed.code == "CHAPTER_FORMAT_FAILED"
    assert lib.list_books() == []
    assert not (data_dir / "novel" / "rules.json").exists()
    assert all(item["source"] == "builtin" for item in lib.list_rules())
    library = data_dir / "novel" / "library"
    assert not library.exists() or not list(library.rglob("*"))


def test_list_chapters_read_and_error_codes(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    raw = "第一章 初遇\n甲\n乙\n丙\n第二章 重逢\n丁\n戊\n".encode("utf-8")
    book = lib.import_upload(raw, "layout.txt", title="测试书", author="作者")["book"]
    books = lib.list_books()
    assert [item["id"] for item in books] == [book["id"]]
    assert books[0]["title"] == "测试书" and books[0]["author"] == "作者"
    assert books[0]["chapterCount"] == 2 and books[0]["charCount"] == 5

    payload = lib.chapters_payload(book["id"])
    assert "chapters" not in payload["book"]
    assert payload["book"]["schemaVersion"] == 1
    assert [item["title"] for item in payload["chapters"]] == [
        "第一章 初遇",
        "第二章 重逢",
    ]
    assert [item["seq"] for item in payload["chapters"]] == [1, 2]

    full = lib.read(book["id"], 1)
    assert (full["startLine"], full["endLine"], full["totalLines"]) == (1, 3, 3)
    assert [item["text"] for item in full["lines"]] == ["甲", "乙", "丙"]
    assert "truncated" not in full
    ranged = lib.read(book["id"], 1, 2, 3)
    assert (ranged["startLine"], ranged["endLine"]) == (2, 3)
    assert [item["line"] for item in ranged["lines"]] == [2, 3]
    assert [item["text"] for item in ranged["lines"]] == ["乙", "丙"]
    tail = lib.read(book["id"], 1, start_line=2)
    assert (tail["startLine"], tail["endLine"], tail["totalLines"]) == (2, 3, 3)
    head = lib.read(book["id"], 1, end_line=2)
    assert (head["startLine"], head["endLine"], head["totalLines"]) == (1, 2, 3)

    assert _error(lambda: lib.read("missing-book", 1)).code == "BOOK_NOT_FOUND"
    assert _error(lambda: lib.read("../outside", 1)).code == "INVALID_BOOK_ID"
    assert _error(lambda: lib.read(book["id"], 9)).code == "CHAPTER_NOT_FOUND"
    for start, end in ((0, 1), (3, 2), (1, 4), (4, None)):
        assert (
            _error(lambda s=start, e=end: lib.read(book["id"], 1, s, e)).code
            == "INVALID_LINE_RANGE"
        )
    assert _error(lambda: lib.chapters_payload("missing-book")).code == "BOOK_NOT_FOUND"
    assert _error(lambda: lib.chapters_payload("../outside")).code == "INVALID_BOOK_ID"


def test_remove_book_and_rule_are_isolated(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    book_a = lib.import_upload(UTF8_BOOK.encode(), "a.txt", title="Book A")["book"]
    custom = "【第一话】初遇\n初遇正文\n【第二话】重逢\n重逢正文\n".encode("utf-8")
    book_b = lib.import_upload(custom, "b.txt", samples=["【第一话】初遇"])["book"]
    rule_id = next(item["id"] for item in lib.list_rules() if item["source"] == "user")
    builtin_id = next(
        item["id"] for item in lib.list_rules() if item["source"] == "builtin"
    )

    removed = lib.remove_book(book_a["id"])
    assert removed == {"id": book_a["id"], "title": "Book A"}
    assert [item["id"] for item in lib.list_books()] == [book_b["id"]]
    assert _error(lambda: lib.read(book_a["id"], 1)).code == "BOOK_NOT_FOUND"
    assert _error(lambda: lib.chapters_payload(book_a["id"])).code == "BOOK_NOT_FOUND"
    assert any(item["id"] == rule_id for item in lib.list_rules())
    assert _error(lambda: lib.remove_book("missing-book")).code == "BOOK_NOT_FOUND"
    assert _error(lambda: lib.remove_book("Bad Name")).code == "INVALID_BOOK_ID"
    assert _error(lambda: lib.remove_book("../outside")).code == "INVALID_BOOK_ID"

    removed_rule = lib.remove_rule(rule_id)
    assert removed_rule["id"] == rule_id and removed_rule["source"] == "user"
    assert all(item["source"] == "builtin" for item in lib.list_rules())
    assert _error(lambda: lib.remove_rule(builtin_id)).code == "BUILTIN_RULE"
    assert _error(lambda: lib.remove_rule(rule_id)).code == "RULE_NOT_FOUND"
    assert _error(lambda: lib.remove_rule("no-such-rule")).code == "RULE_NOT_FOUND"
    assert [item["id"] for item in lib.list_books()] == [book_b["id"]]
    third = "【第一话】启程\n启程正文\n【第二话】风雨\n风雨正文\n".encode("utf-8")
    assert (
        _error(lambda: lib.import_upload(third, "third.txt")).code
        == "NEEDS_CHAPTER_FORMAT"
    )


def test_remove_book_path_safety_and_hidden_temp_entries(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    lib = NovelLibrary(data_dir)
    book = lib.import_upload(UTF8_BOOK.encode(), "safe.txt", title="Safe")["book"]
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "marker.txt"
    marker.write_text("keep", encoding="utf-8")
    library = data_dir / "novel" / "library"
    for name in (".tmp-abc", ".bak-def", ".rm-ghi", "Bad Name"):
        (library / name).mkdir(parents=True, exist_ok=True)
        (library / name / "book.json").write_text("{}", encoding="utf-8")

    assert [item["id"] for item in lib.list_books()] == [book["id"]]
    for bad_id in ("../outside", "..", "Bad Name", ".tmp-abc", "/abs"):
        assert _error(lambda bad=bad_id: lib.remove_book(bad)).code == "INVALID_BOOK_ID"
    assert marker.read_text(encoding="utf-8") == "keep"
    assert all(
        (library / name).exists() for name in (".tmp-abc", ".bak-def", ".rm-ghi")
    )
    assert lib.remove_book(book["id"])["id"] == book["id"]
    assert lib.list_books() == []
    assert marker.exists() and (library / ".rm-ghi").exists()


def test_novel_architecture_boundaries() -> None:
    stdlib = set(sys.stdlib_module_names)

    def imports(path: Path) -> list[tuple[int, str, str]]:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        parts = path.relative_to(REPO / "src").with_suffix("").parts
        found: list[tuple[int, str, str]] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    found.append((node.lineno, "import", alias.name))
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    base = list(parts[: -node.level])
                    if node.module:
                        targets = [".".join([*base, *node.module.split(".")])]
                    else:
                        targets = [
                            ".".join([*base, alias.name]) for alias in node.names
                        ]
                    for target in targets:
                        found.append((node.lineno, "relative", target))
                else:
                    found.append((node.lineno, "from", node.module or ""))
                    for alias in node.names:
                        found.append(
                            (node.lineno, "from-name", f"{node.module}.{alias.name}")
                        )
        return found

    novel_dir = REPO / "src" / "bookfriend" / "novel"
    novel_files = sorted(novel_dir.rglob("*.py"))
    assert len(novel_files) >= 8
    violations: list[str] = []
    for path in novel_files:
        for lineno, kind, name in imports(path):
            top = name.split(".")[0]
            if top == "bookfriend":
                if name != "bookfriend.novel" and not name.startswith(
                    "bookfriend.novel."
                ):
                    violations.append(f"{path.name}:{lineno}:{kind}:{name}")
            elif top not in stdlib:
                violations.append(f"{path.name}:{lineno}:{kind}:{name}")
    assert not violations, f"novel must stay stdlib/novel-only: {violations[:12]}"
    assert (novel_dir / "service.py").is_file()

    harness_dir = REPO / "src" / "bookfriend" / "harness"
    harness_violations: list[str] = []
    for path in sorted(harness_dir.rglob("*.py")):
        for lineno, kind, name in imports(path):
            if name == "bookfriend.novel" or name.startswith("bookfriend.novel."):
                harness_violations.append(f"{path.name}:{lineno}:{name}")
    assert not harness_violations, (
        f"harness must not import novel: {harness_violations[:12]}"
    )

    adapter = REPO / "src" / "bookfriend" / "novel_app" / "http.py"
    assert adapter.is_file()
    adapter_imports = imports(adapter)
    names = {
        name
        for _, kind, name in adapter_imports
        if kind in {"import", "relative", "from", "from-name"}
    }
    assert "bookfriend.novel.service" in names or any(
        name.startswith("bookfriend.novel.service.") for name in names
    ), names
    assert not any(
        name == "bookfriend.novel.store" or name.startswith("bookfriend.novel.store.")
        for name in names
    ), names

    local_violations: list[str] = []
    for path in sorted((REPO / "src" / "bookfriend" / "local").rglob("*.py")):
        for lineno, kind, name in imports(path):
            resolved = name
            if (
                resolved == "bookfriend.novel"
                or resolved.startswith("bookfriend.novel.")
                or resolved == "bookfriend.novel_app"
                or resolved.startswith("bookfriend.novel_app.")
                or resolved.startswith("bookfriend.local.novel_")
            ):
                local_violations.append(f"{path.name}:{lineno}:{resolved}")
    assert not local_violations, (
        f"local must not import novel/novel_app: {local_violations[:12]}"
    )
