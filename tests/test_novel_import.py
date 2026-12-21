from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _cli(data_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    cmd = [sys.executable, "-m", "bookfriend.novel", *args, "--data-dir", str(data_dir)]
    return subprocess.run(
        cmd,
        cwd=data_dir.parent,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )


def _json(data_dir: Path, *args: str):
    proc = _cli(data_dir, *args, "--json")
    return proc, json.loads(proc.stdout)


def _source(tmp_path: Path, name: str, raw: bytes) -> Path:
    src = tmp_path / "sources"
    src.mkdir(exist_ok=True)
    path = src / name
    path.write_bytes(raw)
    return path


def _import_raw(tmp_path: Path, data_dir: Path, name: str, raw: bytes, *extra: str):
    return _json(data_dir, "import", str(_source(tmp_path, name, raw)), *extra)


def _import_text(tmp_path: Path, data_dir: Path, name: str, text: str, *extra: str):
    return _import_raw(tmp_path, data_dir, name, text.encode("utf-8"), *extra)


def _error(proc, data, code: str | None = None) -> dict:
    assert proc.returncode == 2, (proc.returncode, proc.stdout, proc.stderr)
    assert "Traceback" not in proc.stderr, proc.stderr
    error = data.get("error")
    assert isinstance(error, dict), data
    assert isinstance(error.get("code"), str) and error["code"], error
    assert isinstance(error.get("message"), str) and error["message"], error
    if code is not None:
        assert error["code"] == code, error
    return error


def _needs_format(proc, data) -> dict:
    error = _error(proc, data, "NEEDS_CHAPTER_FORMAT")
    prompt = error.get("prompt", "")
    assert "第一章" in prompt and "标题" in prompt, error
    return error


def _meta(data_dir: Path, book_id: str) -> dict:
    path = data_dir / "novel" / "library" / book_id / "book.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _read(data_dir: Path, book_id: str, seq: str, *extra: str):
    proc, data = _json(data_dir, "read", book_id, seq, *extra)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    return data


def _no_truncated(value) -> None:
    if isinstance(value, dict):
        assert "truncated" not in value, value
        for item in value.values():
            _no_truncated(item)
    elif isinstance(value, list):
        for item in value:
            _no_truncated(item)


def test_auto_encoding_utf8_gb18030_and_bom(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    text = "第一章 初遇\n山风渐起。\n第二章 重逢\n月色正好。\n"
    variants = [
        ("utf8.txt", text.encode("utf-8"), "utf8", "utf-8", 5),
        ("gb18030.txt", text.encode("gb18030"), "gb18030", "gb18030", 5),
        (
            "utf8-bom.txt",
            b"\xef\xbb\xbf" + text.encode("utf-8"),
            "utf8-bom",
            "utf-8",
            5,
        ),
        (
            "utf16le-bom.txt",
            b"\xff\xfe" + text.encode("utf-16-le"),
            "utf16le-bom",
            "utf-16",
            5,
        ),
        (
            "utf16be-bom.txt",
            b"\xfe\xff" + text.encode("utf-16-be"),
            "utf16be-bom",
            "utf-16",
            5,
        ),
    ]
    for name, raw, title, encoding_prefix, body_chars in variants:
        proc, data = _import_raw(tmp_path, data_dir, name, raw)
        assert proc.returncode == 0, (name, proc.stdout, proc.stderr)
        book = data["book"]
        assert book["title"] == title, name
        assert book["author"] == "" and book["chapterCount"] == 2
        meta = _meta(data_dir, book["id"])
        assert meta["schemaVersion"] == 1
        assert meta["encoding"].lower().startswith(encoding_prefix), (name, meta)
        assert meta["sourceName"] == name
        assert meta["sourceSha256"] == hashlib.sha256(raw).hexdigest()
        assert meta["chapters"][0]["title"] == "第一章 初遇"
        assert meta["chapters"][0]["charCount"] == body_chars
        assert _read(data_dir, book["id"], "1")["lines"][0]["text"] == "山风渐起。"
        assert _read(data_dir, book["id"], "2")["lines"][0]["text"] == "月色正好。"
    proc, listed = _json(data_dir, "books")
    assert proc.returncode == 0 and len(listed["books"]) == len(variants)


def test_explicit_encoding_and_bad_inputs(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    traditional = "第一章 初遇\n山風漸起。\n第二章 重逢\n月色正好。\n"
    raw_big5 = traditional.encode("big5")
    sha = hashlib.sha256(raw_big5).hexdigest()
    proc, data = _import_raw(tmp_path, data_dir, "big5-book.txt", raw_big5)
    _error(proc, data)
    proc, listed = _json(data_dir, "books")
    assert proc.returncode == 0 and listed["books"] == []

    proc, data = _import_raw(
        tmp_path, data_dir, "big5-book.txt", raw_big5, "--encoding", "big5"
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    book = data["book"]
    assert book["title"] == "big5-book"
    meta = _meta(data_dir, book["id"])
    assert meta["encoding"].lower() == "big5"
    assert meta["sourceSha256"] == sha
    assert meta["chapters"][0]["title"] == "第一章 初遇"
    assert _read(data_dir, book["id"], "1")["lines"][0]["text"] == "山風漸起。"
    assert _read(data_dir, book["id"], "2")["lines"][0]["text"] == "月色正好。"

    for name, raw in [
        ("bad-bytes.txt", b"\xff\xff\xff\xff"),
        ("empty.txt", b""),
        ("blank.txt", b" \t\r\n\n"),
    ]:
        proc, data = _import_raw(tmp_path, data_dir, name, raw)
        _error(proc, data)
    valid = "第一章 初遇\n正文\n第二章 重逢\n正文二\n".encode("utf-8")
    proc, data = _import_raw(
        tmp_path, data_dir, "bad-codec.txt", valid, "--encoding", "no-such-codec"
    )
    _error(proc, data)
    proc, listed = _json(data_dir, "books")
    assert proc.returncode == 0 and [item["id"] for item in listed["books"]] == [
        book["id"]
    ]
    library = data_dir / "novel" / "library"
    assert sorted(item.name for item in library.iterdir()) == [book["id"]]


def test_no_fallback_fragments_and_failed_samples_do_not_write(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    attempts = [
        (
            "huge-one-chapter.txt",
            "第一章 初遇\n" + "长" * 9500 + "\n",
            None,
        ),
        (
            "no-headings.txt",
            "\n".join("没有章节标题的叙述。" + "字" * 100 for _ in range(100)) + "\n",
            None,
        ),
        (
            "custom.txt",
            "【第一话】初遇\n初遇正文\n【第二话】重逢\n重逢正文\n",
            None,
        ),
    ]
    for name, text, sample in attempts:
        extra = ("--chapter-sample", sample) if sample else ()
        proc, data = _import_text(tmp_path, data_dir, name, text, *extra)
        _needs_format(proc, data)
        serialized = json.dumps(data, ensure_ascii=False)
        assert "片段" not in serialized and "fragment" not in serialized.lower()

    custom = "【第一话】初遇\n初遇正文\n【第二话】重逢\n重逢正文\n"
    for sample in ("初遇", "第1节 归来"):
        proc, data = _import_text(
            tmp_path, data_dir, "custom.txt", custom, "--chapter-sample", sample
        )
        _error(proc, data)
        serialized = json.dumps(data, ensure_ascii=False)
        assert "片段" not in serialized and "fragment" not in serialized.lower()

    proc, listed = _json(data_dir, "books")
    assert proc.returncode == 0 and listed["books"] == []
    library = data_dir / "novel" / "library"
    assert not library.exists() or not list(library.rglob("*"))
    rules = data_dir / "novel" / "rules.json"
    assert not rules.exists()
    proc, listed_rules = _json(data_dir, "rules", "list")
    assert proc.returncode == 0
    assert all(item["source"] == "builtin" for item in listed_rules["rules"])
    for path in data_dir.rglob("*"):
        if path.is_file():
            assert "片段" not in path.name and "fragment" not in path.name.lower()


def test_custom_format_learning_is_global_and_reused(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    first = (
        "【第一话】初遇\n初遇正文\n【第二话】重逢\n重逢正文\n【第三话】离别\n离别正文\n"
    )
    proc, data = _import_text(tmp_path, data_dir, "first.txt", first)
    _needs_format(proc, data)
    proc, listed = _json(data_dir, "books")
    assert proc.returncode == 0 and listed["books"] == []

    proc, data = _import_text(
        tmp_path,
        data_dir,
        "first.txt",
        first,
        "--chapter-sample",
        "【第一话】初遇",
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    learned = data["learnedRule"]
    assert isinstance(learned, dict), data
    assert learned["source"] == "user"
    assert learned["sample"] == "【第一话】初遇"
    assert isinstance(learned["id"], str) and learned["id"]
    assert isinstance(learned["pattern"], str) and learned["pattern"]
    assert re.search(learned["pattern"], "【第一话】初遇")
    book = data["book"]
    assert book["chapterCount"] == 3
    proc, chapters = _json(data_dir, "chapters", book["id"])
    assert proc.returncode == 0
    items = chapters["chapters"]
    assert [item["title"] for item in items] == [
        "【第一话】初遇",
        "【第二话】重逢",
        "【第三话】离别",
    ]
    assert all(item["kind"] == "chapter" for item in items)
    assert _read(data_dir, book["id"], "2")["lines"][0]["text"] == "重逢正文"
    meta = _meta(data_dir, book["id"])
    assert learned["id"] in meta["rulesUsed"]

    rules_file = data_dir / "novel" / "rules.json"
    stored = json.loads(rules_file.read_text(encoding="utf-8"))
    assert stored["schemaVersion"] == 1
    assert [item["id"] for item in stored["rules"]] == [learned["id"]]
    assert stored["rules"][0]["source"] == "user"
    assert stored["rules"][0]["sample"] == "【第一话】初遇"
    assert stored["rules"][0]["pattern"] == learned["pattern"]

    second = (
        "【第一话】启程\n启程正文\n【第二话】风雨\n风雨正文\n【第三话】归途\n归途正文\n"
    )
    proc, data2 = _import_text(tmp_path, data_dir, "second.txt", second)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert data2["learnedRule"] is None
    assert data2["book"]["id"] != book["id"]
    assert data2["book"]["chapterCount"] == 3
    proc, chapters2 = _json(data_dir, "chapters", data2["book"]["id"])
    assert proc.returncode == 0
    assert [item["title"] for item in chapters2["chapters"]] == [
        "【第一话】启程",
        "【第二话】风雨",
        "【第三话】归途",
    ]
    assert learned["id"] in _meta(data_dir, data2["book"]["id"])["rulesUsed"]
    assert len(json.loads(rules_file.read_text(encoding="utf-8"))["rules"]) == 1
    proc, all_rules = _json(data_dir, "rules", "list")
    assert proc.returncode == 0
    builtin = [item for item in all_rules["rules"] if item["source"] == "builtin"]
    user = [item for item in all_rules["rules"] if item["source"] == "user"]
    assert builtin and [item["id"] for item in user] == [learned["id"]]
    assert user[0]["kind"] == "chapter" and user[0]["sample"] == "【第一话】初遇"


def test_removing_user_rule_stops_global_recognition(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    text = "【第一话】初遇\n正文一\n【第二话】重逢\n正文二\n"
    proc, data = _import_text(
        tmp_path, data_dir, "first.txt", text, "--chapter-sample", "【第一话】初遇"
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    rule_id = data["learnedRule"]["id"]
    proc, removed = _json(data_dir, "rules", "remove", rule_id)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert removed["removed"]["id"] == rule_id
    assert removed["removed"]["source"] == "user"
    proc, rules = _json(data_dir, "rules", "list")
    assert proc.returncode == 0
    assert all(item["source"] == "builtin" for item in rules["rules"])
    rules_file = data_dir / "novel" / "rules.json"
    if rules_file.exists():
        stored = json.loads(rules_file.read_text(encoding="utf-8"))
        assert all(item["id"] != rule_id for item in stored["rules"])

    other = (
        "【第一话】启程\n启程正文\n【第二话】风雨\n风雨正文\n【第三话】归途\n归途正文\n"
    )
    proc, data2 = _import_text(tmp_path, data_dir, "other.txt", other)
    _needs_format(proc, data2)
    proc, listed = _json(data_dir, "books")
    assert proc.returncode == 0 and [item["id"] for item in listed["books"]] == [
        data["book"]["id"]
    ]
    assert not (data_dir / "novel" / "library" / "other").exists()


def test_corrupt_rules_json_is_reported_not_overwritten(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    novel = data_dir / "novel"
    novel.mkdir(parents=True, exist_ok=True)
    rules_file = novel / "rules.json"
    corrupt = b'{"schemaVersion": 1, "rules": [not-json'
    rules_file.write_bytes(corrupt)
    for args in (
        ("rules", "list"),
        ("rules", "remove", "user-abc12345"),
    ):
        proc, data = _json(data_dir, *args)
        _error(proc, data)
        assert rules_file.read_bytes() == corrupt
    proc, data = _import_text(
        tmp_path,
        data_dir,
        "normal.txt",
        "第一章 初遇\n正文\n第二章 重逢\n正文二\n",
    )
    _error(proc, data)
    assert rules_file.read_bytes() == corrupt
    library = data_dir / "novel" / "library"
    assert not library.exists() or not list(library.rglob("*"))

    invalid_shape = b'{"schemaVersion": 1, "rules": "bad"}'
    rules_file.write_bytes(invalid_shape)
    proc, data = _json(data_dir, "rules", "list")
    _error(proc, data)
    assert rules_file.read_bytes() == invalid_shape


def test_large_chapter_read_is_complete_without_truncation(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    line_count = 1050
    body = [
        f"第{index:04d}行 " + "长篇正文内容" * 10 + f"尾{index:04d}"
        for index in range(1, line_count + 1)
    ]
    total_chars = sum(len(line) for line in body)
    assert total_chars > 60000
    text = "第一章 长章\n" + "\n".join(body) + "\n第二章 短章\n短章正文\n"
    proc, data = _import_text(tmp_path, data_dir, "large.txt", text)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    book = data["book"]
    assert book["chapterCount"] == 2
    meta = _meta(data_dir, book["id"])
    assert meta["chapters"][0]["lineCount"] == line_count
    assert meta["chapters"][0]["charCount"] == total_chars
    assert meta["charCount"] == total_chars + len("短章正文")

    proc, full = _json(data_dir, "read", book["id"], "1")
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert full["startLine"] == 1 and full["endLine"] == line_count
    assert full["totalLines"] == line_count
    assert len(full["lines"]) == line_count
    assert [item["text"] for item in full["lines"]] == body
    assert full["lines"][0]["line"] == 1 and full["lines"][-1]["line"] == line_count
    _no_truncated(full)
    assert "truncated" not in proc.stdout.lower()

    proc, ranged = _json(
        data_dir,
        "read",
        book["id"],
        "1",
        "--start-line",
        "1041",
        "--end-line",
        "1050",
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert ranged["startLine"] == 1041 and ranged["endLine"] == 1050
    assert ranged["totalLines"] == line_count
    assert [item["line"] for item in ranged["lines"]] == list(range(1041, 1051))
    assert [item["text"] for item in ranged["lines"]] == body[1040:1050]
    _no_truncated(ranged)
    assert "truncated" not in proc.stdout.lower()
    assert _read(data_dir, book["id"], "2")["lines"][0]["text"] == "短章正文"


def test_line_numbers_blank_trimming_and_volume_metadata(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    raw_lines = [
        "",
        "   ",
        "  第一卷 风起  ",
        "",
        "  第一章 初遇  ",
        "",
        "第一段",
        "",
        "第二段",
        "",
        "",
        "第二章 重逢",
        "正文二",
        "",
        "第三章 终局",
        "正文三",
        "",
    ]
    proc, data = _import_text(
        tmp_path, data_dir, "layout.txt", "\n".join(raw_lines) + "\n"
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    book = data["book"]
    assert book["chapterCount"] == 3 and book["charCount"] == 12
    meta = _meta(data_dir, book["id"])
    items = meta["chapters"]
    assert [item["title"] for item in items] == [
        "第一章 初遇",
        "第二章 重逢",
        "第三章 终局",
    ]
    assert [item["volume"] for item in items] == ["第一卷 风起"] * 3
    assert [item["seq"] for item in items] == [1, 2, 3]
    assert [item["lineCount"] for item in items] == [3, 1, 1]
    assert [item["charCount"] for item in items] == [6, 3, 3]
    first = _read(data_dir, book["id"], "1")
    assert (
        first["startLine"] == 1 and first["endLine"] == 3 and first["totalLines"] == 3
    )
    assert first["lines"] == [
        {"line": 1, "text": "第一段"},
        {"line": 2, "text": ""},
        {"line": 3, "text": "第二段"},
    ]
    assert _read(data_dir, book["id"], "2")["lines"] == [{"line": 1, "text": "正文二"}]
    chapter_file = data_dir / "novel" / "library" / book["id"] / "chapters" / "0001.txt"
    assert chapter_file.read_text(encoding="utf-8").splitlines() == [
        "第一段",
        "",
        "第二段",
    ]
    assert all(
        "第一卷" not in item["text"] and "第一章" not in item["text"]
        for item in first["lines"]
    )


def test_reimport_same_book_overwrites_metadata_without_duplicates(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    raw = "第一章 初遇\n正文甲\n第二章 重逢\n正文乙\n".encode("utf-8")
    source = _source(tmp_path, "same.txt", raw)
    proc, first = _json(
        data_dir,
        "import",
        str(source),
        "--title",
        "Same Book",
        "--author",
        "作者甲",
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    book_id = first["book"]["id"]
    assert first["book"]["title"] == "Same Book"
    assert first["book"]["author"] == "作者甲"
    proc, second = _json(
        data_dir,
        "import",
        str(source),
        "--title",
        "Same Book",
        "--author",
        "作者乙",
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert second["book"]["id"] == book_id
    assert second["book"]["author"] == "作者乙"
    meta = _meta(data_dir, book_id)
    assert meta["author"] == "作者乙"
    assert meta["title"] == "Same Book"
    assert meta["chapterCount"] == 2
    proc, listed = _json(data_dir, "books")
    assert proc.returncode == 0 and [item["id"] for item in listed["books"]] == [
        book_id
    ]
    assert _read(data_dir, book_id, "1")["lines"][0]["text"] == "正文甲"
    novel_files = sorted(
        path.relative_to(data_dir / "novel").as_posix()
        for path in (data_dir / "novel").rglob("*")
        if path.is_file()
    )
    assert [name for name in novel_files if name != "rules.json"] == [
        f"library/{book_id}/book.json",
        f"library/{book_id}/chapters/0001.txt",
        f"library/{book_id}/chapters/0002.txt",
    ]
    if (data_dir / "novel" / "rules.json").exists():
        stored = json.loads(
            (data_dir / "novel" / "rules.json").read_text(encoding="utf-8")
        )
        assert stored.get("schemaVersion") == 1 and stored.get("rules") == []


def test_book_id_path_safety_and_source_metadata(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    outside = tmp_path / "outside"
    outside.mkdir()
    raw = "第一章 初遇\n正文甲\n第二章 重逢\n正文乙\n".encode("utf-8")
    sha = hashlib.sha256(raw).hexdigest()
    source = outside / "源文件 名.txt"
    source.write_bytes(raw)
    title = "../Evil/标题 ../../"
    author = "甲"
    proc, data = _json(
        data_dir,
        "import",
        str(source),
        "--title",
        title,
        "--author",
        author,
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    book = data["book"]
    book_id = book["id"]
    assert re.fullmatch(r"[a-z0-9][a-z0-9-]{2,63}", book_id), book_id
    assert "/" not in book_id and ".." not in book_id and "\\" not in book_id
    assert book_id.endswith(sha[:8]), (book_id, sha[:8])
    assert book["title"] == title and book["author"] == author
    meta = _meta(data_dir, book_id)
    assert meta["schemaVersion"] == 1
    assert meta["sourceName"] == "源文件 名.txt"
    assert meta["sourceSha256"] == sha
    assert meta["encoding"].lower() == "utf-8"
    assert isinstance(meta["rulesUsed"], list) and meta["rulesUsed"]
    raw_meta = (data_dir / "novel" / "library" / book_id / "book.json").read_text(
        encoding="utf-8"
    )
    assert str(tmp_path) not in raw_meta and str(outside) not in raw_meta
    assert [item.name for item in outside.iterdir()] == ["源文件 名.txt"]
    novel_files = sorted(
        path.relative_to(data_dir / "novel").as_posix()
        for path in (data_dir / "novel").rglob("*")
        if path.is_file()
    )
    assert [name for name in novel_files if name != "rules.json"] == [
        f"library/{book_id}/book.json",
        f"library/{book_id}/chapters/0001.txt",
        f"library/{book_id}/chapters/0002.txt",
    ]
    if (data_dir / "novel" / "rules.json").exists():
        stored = json.loads(
            (data_dir / "novel" / "rules.json").read_text(encoding="utf-8")
        )
        assert stored.get("schemaVersion") == 1 and stored.get("rules") == []
    assert _read(data_dir, book_id, "1")["lines"][0]["text"] == "正文甲"

    for args in (
        ("chapters", "../outside"),
        ("chapters", "../../etc"),
        ("read", "../outside", "1"),
        ("read", "..", "1"),
    ):
        proc, data = _json(data_dir, *args)
        _error(proc, data)
    proc, listed = _json(data_dir, "books")
    assert proc.returncode == 0 and [item["id"] for item in listed["books"]] == [
        book_id
    ]
    assert [item.name for item in outside.iterdir()] == ["源文件 名.txt"]
