from __future__ import annotations

import json
import os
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


def _write_source(tmp_path: Path, name: str, text: str) -> Path:
    src = tmp_path / "sources"
    src.mkdir(exist_ok=True)
    path = src / name
    path.write_bytes(text.encode("utf-8"))
    return path


def _import_text(tmp_path: Path, data_dir: Path, name: str, text: str):
    return _json(data_dir, "import", str(_write_source(tmp_path, name, text)))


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


def _read_body(data_dir: Path, book_id: str, seq: int) -> list[str]:
    proc, data = _json(data_dir, "read", book_id, str(seq))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    return [item["text"] for item in data["lines"]]


def _meta(data_dir: Path, book_id: str) -> dict:
    path = data_dir / "novel" / "library" / book_id / "book.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _single_import(tmp_path: Path, data_dir: Path, name: str, text: str) -> dict:
    proc, data = _import_text(tmp_path, data_dir, name, text)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    return data


def test_chinese_chapter_variants_and_original_title(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    headings = [
        "第一章 初遇",
        "第1章 再会",
        "第 1 章：重逢",
        "第001章 旧梦",
        "第１章 全角",
        "第一百二十三章 终局",
        "第壹章 大写",
        "第一回 青衫磊落险峰行",
        "第3节 归来",
        "第1话 开始",
        "第2集 别离",
        "第1幕 启幕",
        "第一章初遇",
    ]
    lines: list[str] = []
    for index, heading in enumerate(headings):
        lines.extend([heading, f"正文{index}"])
    data = _single_import(tmp_path, data_dir, "chinese.txt", "\n".join(lines) + "\n")
    assert data["book"]["chapterCount"] == len(headings)
    proc, chapters = _json(data_dir, "chapters", data["book"]["id"])
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    items = chapters["chapters"]
    assert [item["title"] for item in items] == headings
    assert [item["kind"] for item in items] == ["chapter"] * len(headings)
    assert [item["volume"] for item in items] == [None] * len(headings)
    assert [item["seq"] for item in items] == list(range(1, len(headings) + 1))
    assert _read_body(data_dir, data["book"]["id"], 1) == ["正文0"]
    assert _read_body(data_dir, data["book"]["id"], len(headings)) == [
        f"正文{len(headings) - 1}"
    ]


def test_chinese_guards_do_not_split_narrative(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    long_line = "第一章 " + "长" * 120
    lines = [
        "第一章 初遇",
        "第一节课上，老师走了进来。",
        "第一章 初遇。这句话以章节开头却以句号收尾。",
        long_line,
        "第一节课上",
        "第二章 谁来了？",
        "他说：“第一章 并没有标题。”",
        "第二章 谁来了！",
        "感叹号标题的正文。",
        "第三章 终局",
        "终章正文。",
    ]
    data = _single_import(tmp_path, data_dir, "guards.txt", "\n".join(lines) + "\n")
    assert data["book"]["chapterCount"] == 4
    proc, chapters = _json(data_dir, "chapters", data["book"]["id"])
    assert proc.returncode == 0
    items = chapters["chapters"]
    assert [item["title"] for item in items] == [
        "第一章 初遇",
        "第二章 谁来了？",
        "第二章 谁来了！",
        "第三章 终局",
    ]
    assert all(item["kind"] == "chapter" for item in items)
    book_id = data["book"]["id"]
    assert _read_body(data_dir, book_id, 1) == [
        "第一节课上，老师走了进来。",
        "第一章 初遇。这句话以章节开头却以句号收尾。",
        long_line,
        "第一节课上",
    ]
    assert _read_body(data_dir, book_id, 2) == ["他说：“第一章 并没有标题。”"]
    assert _read_body(data_dir, book_id, 3) == ["感叹号标题的正文。"]
    assert _read_body(data_dir, book_id, 4) == ["终章正文。"]


def test_special_extra_entries_and_narrative_guards(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    extras = [
        "序",
        "序章",
        "序言",
        "前言",
        "楔子",
        "引子",
        "尾声",
        "终章",
        "后记",
        "番外",
        "番外篇",
        "附录",
        "间章",
        "外传",
        "特别篇",
        "番外一 婚后",
        "特别篇：雪夜",
    ]
    lines: list[str] = []
    for index, extra in enumerate(extras):
        lines.extend([extra, f"篇目正文{index}"])
    lines.extend(["第一章 初遇", "初遇正文", "他说：“序章里写过这件事。”"])
    data = _single_import(tmp_path, data_dir, "extras.txt", "\n".join(lines) + "\n")
    assert data["book"]["chapterCount"] == len(extras) + 1
    proc, chapters = _json(data_dir, "chapters", data["book"]["id"])
    assert proc.returncode == 0
    items = chapters["chapters"]
    assert [item["title"] for item in items] == extras + ["第一章 初遇"]
    assert [item["kind"] for item in items] == ["extra"] * len(extras) + ["chapter"]
    book_id = data["book"]["id"]
    assert _read_body(data_dir, book_id, 1) == ["篇目正文0"]
    assert _read_body(data_dir, book_id, len(extras)) == [f"篇目正文{len(extras) - 1}"]
    assert _read_body(data_dir, book_id, len(extras) + 1) == [
        "初遇正文",
        "他说：“序章里写过这件事。”",
    ]


def test_volume_markers_are_not_sections_and_bind_following_chapters(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    lines = [
        "第一卷 风起",
        "第一章 初遇",
        "卷一正文",
        "第二章 重逢",
        "卷二正文",
        "第二部 江湖",
        "第三章 终局",
        "卷三正文",
        "第三篇 余音",
        "第四章 尾声",
        "卷四正文",
    ]
    data = _single_import(tmp_path, data_dir, "volumes.txt", "\n".join(lines) + "\n")
    assert data["book"]["chapterCount"] == 4
    proc, chapters = _json(data_dir, "chapters", data["book"]["id"])
    assert proc.returncode == 0
    items = chapters["chapters"]
    assert [item["title"] for item in items] == [
        "第一章 初遇",
        "第二章 重逢",
        "第三章 终局",
        "第四章 尾声",
    ]
    assert [item["volume"] for item in items] == [
        "第一卷 风起",
        "第一卷 风起",
        "第二部 江湖",
        "第三篇 余音",
    ]
    assert all(item["kind"] == "chapter" for item in items)
    book_id = data["book"]["id"]
    for seq, body in enumerate(
        ["卷一正文", "卷二正文", "卷三正文", "卷四正文"], start=1
    ):
        assert _read_body(data_dir, book_id, seq) == [body]

    english_dir = tmp_path / "english-data"
    english = [
        "Volume 2",
        "Chapter 1: Start",
        "A",
        "Ch. 2: Next",
        "B",
        "Part II",
        "Chapter 3: End",
        "C",
    ]
    result = _single_import(
        tmp_path, english_dir, "english-volumes.txt", "\n".join(english) + "\n"
    )
    proc, chapters = _json(english_dir, "chapters", result["book"]["id"])
    assert proc.returncode == 0
    items = chapters["chapters"]
    assert [item["title"] for item in items] == [
        "Chapter 1: Start",
        "Ch. 2: Next",
        "Chapter 3: End",
    ]
    assert [item["volume"] for item in items] == ["Volume 2", "Volume 2", "Part II"]
    for seq, body in enumerate(["A", "B", "C"], start=1):
        assert _read_body(english_dir, result["book"]["id"], seq) == [body]

    volume_only = tmp_path / "volume-only"
    proc, result = _import_text(
        tmp_path,
        volume_only,
        "volume-only.txt",
        "第一卷 风起\n内容甲\n第二卷 云涌\n内容乙\n",
    )
    _needs_format(proc, result)
    proc, listed = _json(volume_only, "books")
    assert proc.returncode == 0 and listed["books"] == []
    assert not list((volume_only / "novel" / "library").glob("*"))


def test_english_and_markdown_builtin_rules(tmp_path: Path) -> None:
    english_dir = tmp_path / "english-data"
    headings = [
        "Chapter 1: The Beginning",
        "CHAPTER IV",
        "Episode 3 - Home",
        "Chapter One",
        "Ch. 2: Next",
    ]
    lines: list[str] = []
    for index, heading in enumerate(headings):
        lines.extend([heading, f"body-{index}"])
    data = _single_import(tmp_path, english_dir, "english.txt", "\n".join(lines) + "\n")
    proc, chapters = _json(english_dir, "chapters", data["book"]["id"])
    assert proc.returncode == 0
    assert [item["title"] for item in chapters["chapters"]] == headings
    assert all(item["kind"] == "chapter" for item in chapters["chapters"])
    for seq in range(1, len(headings) + 1):
        assert _read_body(english_dir, data["book"]["id"], seq) == [f"body-{seq - 1}"]

    markdown_dir = tmp_path / "markdown-data"
    markdown = [
        "# 初遇",
        "#### 四级不算",
        "#没有空格",
        "# 以句号结尾。",
        "正文甲",
        "## 重逢",
        "正文乙",
        "### 终局",
        "正文丙",
    ]
    data = _single_import(
        tmp_path, markdown_dir, "markdown.txt", "\n".join(markdown) + "\n"
    )
    proc, chapters = _json(markdown_dir, "chapters", data["book"]["id"])
    assert proc.returncode == 0
    items = chapters["chapters"]
    assert [item["title"] for item in items] == ["# 初遇", "## 重逢", "### 终局"]
    assert all(item["kind"] == "chapter" for item in items)
    book_id = data["book"]["id"]
    assert _read_body(markdown_dir, book_id, 1) == [
        "#### 四级不算",
        "#没有空格",
        "# 以句号结尾。",
        "正文甲",
    ]
    assert _read_body(markdown_dir, book_id, 2) == ["正文乙"]
    assert _read_body(markdown_dir, book_id, 3) == ["正文丙"]


def test_user_rule_priority_over_builtin_and_newer_over_older(tmp_path: Path) -> None:
    def seed(data_dir: Path, rules: list[dict]) -> None:
        novel = data_dir / "novel"
        novel.mkdir(parents=True, exist_ok=True)
        (novel / "rules.json").write_text(
            json.dumps({"schemaVersion": 1, "rules": rules}, ensure_ascii=False),
            encoding="utf-8",
        )

    def rule(rule_id: str, kind: str, created: str) -> dict:
        return {
            "id": rule_id,
            "name": "seeded priority rule",
            "kind": kind,
            "pattern": r"^第1章 .*$",
            "flags": "",
            "source": "user",
            "sample": "第1章 序",
            "createdAt": created,
        }

    text = "第1章 序\n序正文\n第2章 重逢\n正文二\n第3章 终局\n正文三\n"
    data_dir = tmp_path / "user-over-builtin"
    seed(data_dir, [rule("user-old00001", "extra", "2026-01-01T00:00:00Z")])
    data = _single_import(tmp_path, data_dir, "priority-a.txt", text)
    proc, chapters = _json(data_dir, "chapters", data["book"]["id"])
    assert proc.returncode == 0
    assert [item["kind"] for item in chapters["chapters"]] == [
        "extra",
        "chapter",
        "chapter",
    ]
    assert _read_body(data_dir, data["book"]["id"], 1) == ["序正文"]
    meta = json.loads(
        (data_dir / "novel" / "library" / data["book"]["id"] / "book.json").read_text(
            encoding="utf-8"
        )
    )
    assert "user-old00001" in meta["rulesUsed"]

    newer_dir = tmp_path / "newer-over-older"
    seed(
        newer_dir,
        [
            rule("user-old00001", "extra", "2026-01-01T00:00:00Z"),
            rule("user-new00002", "chapter", "2026-12-20T00:00:00Z"),
        ],
    )
    data = _single_import(tmp_path, newer_dir, "priority-b.txt", text)
    proc, chapters = _json(newer_dir, "chapters", data["book"]["id"])
    assert proc.returncode == 0
    assert [item["kind"] for item in chapters["chapters"]] == [
        "chapter",
        "chapter",
        "chapter",
    ]
    meta = json.loads(
        (newer_dir / "novel" / "library" / data["book"]["id"] / "book.json").read_text(
            encoding="utf-8"
        )
    )
    assert "user-new00002" in meta["rulesUsed"]
    assert "user-old00001" not in meta["rulesUsed"]


def test_success_requires_two_sections_and_a_chapter(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    invalid = {
        "single.txt": "第一章 初遇\n正文\n",
        "only-extra.txt": "序章\n序正文\n尾声\n尾正文\n",
        "empty-headings.txt": "第一章 空一\n第二章 空二\n第三章 终局\n正文\n",
    }
    for name, text in invalid.items():
        proc, data = _import_text(tmp_path, data_dir, name, text)
        _needs_format(proc, data)
        proc, books = _json(data_dir, "books")
        assert proc.returncode == 0 and books["books"] == []
        library = data_dir / "novel" / "library"
        assert not library.exists() or not list(library.glob("*"))

    good = "第一章 空\n第二章 重逢\n正文二\n第三章 终局\n正文三\n"
    data = _single_import(tmp_path, data_dir, "good.txt", good)
    assert data["book"]["chapterCount"] == 2
    proc, chapters = _json(data_dir, "chapters", data["book"]["id"])
    assert proc.returncode == 0
    items = chapters["chapters"]
    assert [item["title"] for item in items] == ["第二章 重逢", "第三章 终局"]
    assert [item["seq"] for item in items] == [1, 2]
    book_id = data["book"]["id"]
    assert _read_body(data_dir, book_id, 1) == ["正文二"]
    assert _read_body(data_dir, book_id, 2) == ["正文三"]


def test_preamble_becomes_preface_and_volume_text_flows_to_next_section(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "preamble-data"
    preamble = (
        "书名：风起长林\n释名：一部江湖旧事。\n\n目录\n\n"
        "第一章 初遇\n正文一\n第二章 重逢\n正文二\n"
    )
    data = _single_import(tmp_path, data_dir, "preface.txt", preamble)
    book = data["book"]
    assert book["chapterCount"] == 3
    meta = _meta(data_dir, book["id"])
    assert [
        (item["title"], item["kind"], item["volume"], item["seq"], item["lineCount"])
        for item in meta["chapters"]
    ] == [
        ("序", "extra", None, 1, 4),
        ("第一章 初遇", "chapter", None, 2, 1),
        ("第二章 重逢", "chapter", None, 3, 1),
    ]
    assert set(meta["rulesUsed"]) == {"builtin:zh-chapter"}
    assert _read_body(data_dir, book["id"], 1) == [
        "书名：风起长林",
        "释名：一部江湖旧事。",
        "",
        "目录",
    ]
    assert _read_body(data_dir, book["id"], 2) == ["正文一"]
    assert _read_body(data_dir, book["id"], 3) == ["正文二"]

    volume_dir = tmp_path / "volume-flow-data"
    volume_text = (
        "第一卷 风起\n卷首文字\n第一章 初遇\n章一正文\n"
        "第二卷 云涌\n卷间文字\n第二章 重逢\n章二正文\n"
        "第三卷 余音\n卷尾无章节文字\n"
    )
    data = _single_import(tmp_path, volume_dir, "volume-flow.txt", volume_text)
    assert data["book"]["chapterCount"] == 2
    meta = _meta(volume_dir, data["book"]["id"])
    assert [
        (item["title"], item["volume"], item["kind"]) for item in meta["chapters"]
    ] == [
        ("第一章 初遇", "第一卷 风起", "chapter"),
        ("第二章 重逢", "第二卷 云涌", "chapter"),
    ]
    assert _read_body(volume_dir, data["book"]["id"], 1) == ["卷首文字", "章一正文"]
    assert _read_body(volume_dir, data["book"]["id"], 2) == ["卷间文字", "章二正文"]
