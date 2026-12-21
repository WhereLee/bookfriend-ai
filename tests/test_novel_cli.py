from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _cli(
    data_dir: Path, *args: str, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    cmd = [sys.executable, "-m", "bookfriend.novel", *args, "--data-dir", str(data_dir)]
    return subprocess.run(
        cmd,
        cwd=data_dir.parent,
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )


def _json(data_dir: Path, *args: str, stdin: str | None = None):
    proc = _cli(data_dir, *args, "--json", stdin=stdin)
    return proc, json.loads(proc.stdout)


def _raw_json(data_dir: Path, *args: str):
    env = os.environ.copy()
    for key in ("PYTHONUTF8", "PYTHONIOENCODING"):
        env.pop(key, None)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    cmd = [sys.executable, "-m", "bookfriend.novel", *args, "--data-dir", str(data_dir)]
    proc = subprocess.run(
        cmd, cwd=data_dir.parent, env=env, capture_output=True, timeout=60
    )
    return proc, json.loads(proc.stdout.decode("utf-8"))


def _source(tmp_path: Path, name: str, text: str) -> Path:
    src = tmp_path / "sources"
    src.mkdir(exist_ok=True)
    path = src / name
    path.write_bytes(text.encode("utf-8"))
    return path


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


def _no_truncated(value) -> None:
    if isinstance(value, dict):
        assert "truncated" not in value, value
        for item in value.values():
            _no_truncated(item)
    elif isinstance(value, list):
        for item in value:
            _no_truncated(item)


def _import(tmp_path: Path, data_dir: Path, name: str, text: str, *extra: str):
    source = _source(tmp_path, name, text)
    return _json(data_dir, "import", str(source), *extra)


def _builtin_rules(data_dir: Path) -> list[dict]:
    proc, data = _json(data_dir, "rules", "list")
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    return [item for item in data["rules"] if item["source"] == "builtin"]


def test_cli_json_contract_import_books_chapters_read_rules(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    proc, listed = _json(data_dir, "books")
    assert proc.returncode == 0 and listed["books"] == []

    text = "第一章 初遇\n第一行\n第二行\n第二章 重逢\n第三行\n"
    proc, data = _import(
        tmp_path,
        data_dir,
        "contract.txt",
        text,
        "--title",
        "Contract Book",
        "--author",
        "作者甲",
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    book = data["book"]
    book_id = book["id"]
    book_id_pattern = r"^[a-z0-9][a-z0-9-]{2,63}$"
    assert re.fullmatch(book_id_pattern, book_id)
    assert data["learnedRule"] is None
    assert book["title"] == "Contract Book" and book["author"] == "作者甲"
    assert book["chapterCount"] == 2 and book["charCount"] == 9
    assert isinstance(book["createdAt"], str) and book["createdAt"]
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert book_id.endswith(sha[:8])
    _no_truncated(data)
    assert "truncated" not in proc.stdout.lower()

    proc, listed = _json(data_dir, "books")
    assert proc.returncode == 0
    assert len(listed["books"]) == 1
    summary = listed["books"][0]
    assert summary["id"] == book_id
    assert summary["title"] == "Contract Book"
    assert summary["author"] == "作者甲"
    assert summary["chapterCount"] == 2 and summary["charCount"] == 9
    assert summary["createdAt"] == book["createdAt"]

    proc, chapters = _json(data_dir, "chapters", book_id)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert chapters["book"]["id"] == book_id
    assert chapters["book"]["schemaVersion"] == 1
    assert chapters["book"]["title"] == "Contract Book"
    assert chapters["book"]["sourceName"] == "contract.txt"
    items = chapters["chapters"]
    assert [item["seq"] for item in items] == [1, 2]
    assert [item["title"] for item in items] == ["第一章 初遇", "第二章 重逢"]
    assert [item["kind"] for item in items] == ["chapter", "chapter"]
    assert [item["volume"] for item in items] == [None, None]
    assert [item["lineCount"] for item in items] == [2, 1]
    assert [item["charCount"] for item in items] == [6, 3]
    assert [item["file"] for item in items] == [
        "chapters/0001.txt",
        "chapters/0002.txt",
    ]
    _no_truncated(chapters)

    proc, full = _json(data_dir, "read", book_id, "1")
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert full["bookId"] == book_id and full["chapter"] == 1
    assert full["title"] == "第一章 初遇" and full["kind"] == "chapter"
    assert (full["startLine"], full["endLine"], full["totalLines"]) == (1, 2, 2)
    assert full["lines"] == [
        {"line": 1, "text": "第一行"},
        {"line": 2, "text": "第二行"},
    ]
    _no_truncated(full)
    assert "truncated" not in proc.stdout.lower()

    proc, ranged = _json(
        data_dir, "read", book_id, "1", "--start-line", "2", "--end-line", "2"
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert (ranged["startLine"], ranged["endLine"], ranged["totalLines"]) == (2, 2, 2)
    assert ranged["lines"] == [{"line": 2, "text": "第二行"}]
    _no_truncated(ranged)

    proc, rules = _json(data_dir, "rules", "list")
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    builtin = [item for item in rules["rules"] if item["source"] == "builtin"]
    user = [item for item in rules["rules"] if item["source"] == "user"]
    assert builtin and not user
    for item in builtin:
        for key in ("id", "name", "kind", "pattern", "flags", "source"):
            assert key in item, item
        assert item["kind"] in {"chapter", "extra", "volume"}
        assert isinstance(item["pattern"], str) and item["pattern"]
    assert {item["kind"] for item in builtin} == {"chapter", "extra", "volume"}
    assert {item["id"] for item in builtin} >= {
        "builtin:zh-chapter",
        "builtin:zh-extra",
        "builtin:zh-volume",
    }
    _no_truncated(rules)
    raw_dir = tmp_path / "raw-data"
    raw_source = _source(tmp_path, "中文标题.txt", text)
    raw_import, raw = _raw_json(raw_dir, "import", str(raw_source), "--json")
    assert raw_import.returncode == 0, raw_import.stderr
    assert raw["book"]["title"] == "中文标题"
    raw_read, read_data = _raw_json(raw_dir, "read", raw["book"]["id"], "1", "--json")
    assert raw_read.returncode == 0, raw_read.stderr
    assert (read_data["title"], read_data["lines"]) == (
        "第一章 初遇",
        [{"line": 1, "text": "第一行"}, {"line": 2, "text": "第二行"}],
    )


def test_cli_json_needs_format_does_not_interact(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    text = "【第一话】初遇\n正文一\n【第二话】重逢\n正文二\n"
    source = _source(tmp_path, "custom.txt", text)
    proc, data = _json(data_dir, "import", str(source), stdin="【第一话】初遇\n")
    error = _needs_format(proc, data)
    assert "第一章" in error["prompt"] and "标题" in error["prompt"]
    assert "第一章" not in proc.stderr and "标题" not in proc.stderr
    assert not (data_dir / "novel" / "rules.json").exists()
    proc, listed = _json(data_dir, "books")
    assert proc.returncode == 0 and listed["books"] == []
    proc, rules = _json(data_dir, "rules", "list")
    assert proc.returncode == 0
    assert all(item["source"] == "builtin" for item in rules["rules"])


def test_cli_interactive_prompt_retry_and_success(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    text = (
        "【第一话】初遇\n初遇正文\n【第二话】重逢\n重逢正文\n【第三话】离别\n离别正文\n"
    )
    source = _source(tmp_path, "interactive.txt", text)
    proc = _cli(data_dir, "import", str(source), stdin="初遇\n【第一话】初遇\n")
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    combined = proc.stdout + proc.stderr
    assert "第一章" in combined and "标题" in combined
    assert "Traceback" not in proc.stderr
    proc, rules = _json(data_dir, "rules", "list")
    assert proc.returncode == 0
    user = [item for item in rules["rules"] if item["source"] == "user"]
    assert len(user) == 1
    assert user[0]["sample"] == "【第一话】初遇"
    assert user[0]["kind"] == "chapter"
    assert user[0]["id"] in combined or user[0]["pattern"] in combined
    proc, listed = _json(data_dir, "books")
    assert proc.returncode == 0 and len(listed["books"]) == 1
    book_id = listed["books"][0]["id"]
    proc, chapters = _json(data_dir, "chapters", book_id)
    assert proc.returncode == 0
    assert [item["title"] for item in chapters["chapters"]] == [
        "【第一话】初遇",
        "【第二话】重逢",
        "【第三话】离别",
    ]
    proc, read = _json(data_dir, "read", book_id, "2")
    assert proc.returncode == 0 and read["lines"][0]["text"] == "重逢正文"


def test_cli_interactive_empty_and_eof_cancel(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    source = _source(
        tmp_path,
        "cancel.txt",
        "【第一话】初遇\n正文一\n【第二话】重逢\n正文二\n",
    )
    for stdin in ("\n", ""):
        proc = _cli(data_dir, "import", str(source), stdin=stdin)
        assert proc.returncode == 2, (stdin, proc.stdout, proc.stderr)
        combined = proc.stdout + proc.stderr
        assert "第一章" in combined and "标题" in combined
        assert "Traceback" not in proc.stderr
        proc, listed = _json(data_dir, "books")
        assert proc.returncode == 0 and listed["books"] == []
        proc, rules = _json(data_dir, "rules", "list")
        assert proc.returncode == 0
        assert all(item["source"] == "builtin" for item in rules["rules"])
    assert not (data_dir / "novel" / "rules.json").exists()
    library = data_dir / "novel" / "library"
    assert not library.exists() or not list(library.rglob("*"))


def test_cli_rules_list_remove_and_errors(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    source = _source(
        tmp_path,
        "learn.txt",
        "【第一话】初遇\n正文一\n【第二话】重逢\n正文二\n",
    )
    proc, data = _json(
        data_dir, "import", str(source), "--chapter-sample", "【第一话】初遇"
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    rule_id = data["learnedRule"]["id"]
    proc, rules = _json(data_dir, "rules", "list")
    assert proc.returncode == 0
    builtin = [item for item in rules["rules"] if item["source"] == "builtin"]
    user = [item for item in rules["rules"] if item["source"] == "user"]
    assert builtin and [item["id"] for item in user] == [rule_id]
    assert user[0]["pattern"] == data["learnedRule"]["pattern"]
    assert user[0]["sample"] == "【第一话】初遇"
    builtin_ids = {item["id"] for item in builtin}
    assert builtin_ids

    builtin_id = builtin[0]["id"]
    proc, data = _json(data_dir, "rules", "remove", builtin_id)
    _error(proc, data, "BUILTIN_RULE")
    assert any(item["id"] == builtin_id for item in _builtin_rules(data_dir))

    for missing in ("user-deadbeef", "no-such-rule"):
        proc, data = _json(data_dir, "rules", "remove", missing)
        _error(proc, data, "RULE_NOT_FOUND")

    proc, removed = _json(data_dir, "rules", "remove", rule_id)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert removed["removed"]["id"] == rule_id
    assert removed["removed"]["source"] == "user"
    proc, rules_after = _json(data_dir, "rules", "list")
    assert proc.returncode == 0
    assert all(item["source"] == "builtin" for item in rules_after["rules"])
    assert {item["id"] for item in rules_after["rules"]} == builtin_ids
    proc, data = _json(data_dir, "rules", "remove", rule_id)
    _error(proc, data, "RULE_NOT_FOUND")
    stored = data_dir / "novel" / "rules.json"
    if stored.exists():
        rules_file = json.loads(stored.read_text(encoding="utf-8"))
        assert all(item["id"] != rule_id for item in rules_file["rules"])
    proc, listed = _json(data_dir, "books")
    assert proc.returncode == 0 and len(listed["books"]) == 1


def test_cli_unknown_book_chapter_and_bounds_errors(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    text = "第一章 初遇\n甲\n乙\n丙\n第二章 重逢\n丁\n戊\n"
    proc, data = _import(tmp_path, data_dir, "bounds.txt", text)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    book_id = data["book"]["id"]

    for args, code in (
        (("chapters", "missing-book"), "BOOK_NOT_FOUND"),
        (("read", "missing-book", "1"), "BOOK_NOT_FOUND"),
        (("read", book_id, "3"), "CHAPTER_NOT_FOUND"),
    ):
        proc, error_data = _json(data_dir, *args)
        _error(proc, error_data, code)

    for extra in (
        ("--start-line", "0"),
        ("--start-line", "4"),
        ("--end-line", "4"),
        ("--end-line", "0"),
        ("--start-line", "3", "--end-line", "2"),
    ):
        proc, error_data = _json(data_dir, "read", book_id, "1", *extra)
        _error(proc, error_data, "INVALID_LINE_RANGE")

    proc, ranged = _json(
        data_dir, "read", book_id, "1", "--start-line", "2", "--end-line", "3"
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert (ranged["startLine"], ranged["endLine"], ranged["totalLines"]) == (2, 3, 3)
    assert ranged["lines"] == [
        {"line": 2, "text": "乙"},
        {"line": 3, "text": "丙"},
    ]
    _no_truncated(ranged)
    assert "truncated" not in proc.stdout.lower()
    proc, tail = _json(data_dir, "read", book_id, "1", "--start-line", "2")
    assert proc.returncode == 0
    assert (tail["startLine"], tail["endLine"], tail["totalLines"]) == (2, 3, 3)
    assert [item["text"] for item in tail["lines"]] == ["乙", "丙"]
    proc, head = _json(data_dir, "read", book_id, "1", "--end-line", "2")
    assert proc.returncode == 0
    assert (head["startLine"], head["endLine"], head["totalLines"]) == (1, 2, 3)
    assert [item["text"] for item in head["lines"]] == ["甲", "乙"]
    proc, full = _json(data_dir, "read", book_id, "2")
    assert proc.returncode == 0
    assert (full["startLine"], full["endLine"], full["totalLines"]) == (1, 2, 2)
    assert [item["text"] for item in full["lines"]] == ["丁", "戊"]


def test_cli_data_dir_isolation(tmp_path: Path) -> None:
    first = tmp_path / "data-one"
    second = tmp_path / "data-two"
    builtin_text = "第一章 初遇\n正文一\n第二章 重逢\n正文二\n"
    proc, first_book = _import(tmp_path, first, "one.txt", builtin_text)
    assert proc.returncode == 0
    custom_text = "【第一话】初遇\n正文一\n【第二话】重逢\n正文二\n"
    source = _source(tmp_path, "custom.txt", custom_text)
    proc, learned = _json(
        first, "import", str(source), "--chapter-sample", "【第一话】初遇"
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    learned_id = learned["learnedRule"]["id"]

    proc, listed = _json(second, "books")
    assert proc.returncode == 0 and listed["books"] == []
    proc, rules = _json(second, "rules", "list")
    assert proc.returncode == 0
    assert all(item["source"] == "builtin" for item in rules["rules"])
    proc, data = _json(second, "import", str(source))
    _needs_format(proc, data)
    proc, listed = _json(second, "books")
    assert proc.returncode == 0 and listed["books"] == []
    assert not (second / "novel" / "rules.json").exists()

    proc, listed = _json(first, "books")
    assert proc.returncode == 0 and len(listed["books"]) == 2
    proc, rules = _json(first, "rules", "list")
    assert proc.returncode == 0
    assert any(
        item["id"] == learned_id and item["source"] == "user" for item in rules["rules"]
    )
    proc, read = _json(first, "read", first_book["book"]["id"], "1")
    assert proc.returncode == 0 and read["lines"][0]["text"] == "正文一"
