from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bookfriend.book_map import BookMap, build_book_map, write_book_map
from bookfriend.usage import Usage
from novel_harness.book import Book
from bookfriend.harness.llm.compat import LLMResponse


def make_book(tmp_path: Path) -> Book:
    raw = tmp_path / "book-1" / "raw"
    raw.mkdir(parents=True)
    (raw / "001_第一章.txt").write_text(
        "第一章 开端\n张三走进房间。\n",
        encoding="utf-8",
    )
    (raw / "002_第二章.txt").write_text(
        "第二章 转折\n李四离开房间。\n",
        encoding="utf-8",
    )
    manifest = {
        "sections": [
            {
                "seq": 1,
                "kind": "chapter",
                "title": "第一章 开端",
                "file": "001_第一章.txt",
                "chars": 10,
            },
            {
                "seq": 2,
                "kind": "chapter",
                "title": "第二章 转折",
                "file": "002_第二章.txt",
                "chars": 10,
            },
        ]
    }
    (raw / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False),
        encoding="utf-8",
    )
    return Book(tmp_path, "book-1", title="测试书")


def make_book_with_chapters(tmp_path: Path, count: int) -> Book:
    raw = tmp_path / "book-1" / "raw"
    raw.mkdir(parents=True)
    sections = []
    for seq in range(1, count + 1):
        name = f"{seq:03d}_第{seq}章.txt"
        (raw / name).write_text(
            f"第{seq}章\n第{seq}章内容。\n",
            encoding="utf-8",
        )
        sections.append(
            {
                "seq": seq,
                "kind": "chapter",
                "title": f"第{seq}章",
                "file": name,
                "chars": 10,
            }
        )
    (raw / "manifest.json").write_text(
        json.dumps({"sections": sections}, ensure_ascii=False),
        encoding="utf-8",
    )
    return Book(tmp_path, "book-1", title="测试书")


def write_memory(book: Book, **payload: Any) -> None:
    memory = book.root / "memory"
    memory.mkdir(parents=True, exist_ok=True)
    for name, key in (
        ("chapter_map.json", "chapters"),
        ("characters.json", "characters"),
        ("scenes.json", "scenes"),
    ):
        (memory / name).write_text(
            json.dumps(payload.get(key, []), ensure_ascii=False),
            encoding="utf-8",
        )


def test_book_map_queries_structured_memory(tmp_path: Path) -> None:
    book = make_book(tmp_path)
    write_memory(
        book,
        chapters=[
            {"seq": 1, "title": "第一章", "summary": "张三出场"},
            {"seq": 2, "title": "第二章", "summary": "李四离开"},
        ],
        characters=[
            {
                "name": "张三",
                "aliases": ["小张"],
                "first_chapter": 1,
                "key_chapters": [1],
                "description": "走进房间的人",
            }
        ],
        scenes=[
            {
                "title": "房间",
                "chapters": [1, 2],
                "summary": "张三和李四在房间",
                "keywords": ["房间"],
            }
        ],
    )
    book_map = BookMap(book.root, book.root / "memory")

    chapters = book_map.query("chapters", "张三")
    characters = book_map.query("characters", "小张")
    scenes = book_map.query("scenes", "李四")

    assert chapters["results"][0]["seq"] == 1
    assert characters["results"][0]["name"] == "张三"
    assert scenes["results"][0]["title"] == "房间"


def test_book_map_sync_picks_up_memory_changes(tmp_path: Path) -> None:
    book = make_book(tmp_path)
    write_memory(book, chapters=[{"seq": 1, "title": "旧", "summary": "旧"}])
    book_map = BookMap(book.root)
    assert book_map.query("chapters")["results"][0]["title"] == "旧"

    write_memory(book, chapters=[{"seq": 1, "title": "新", "summary": "新"}])
    assert book_map.query("chapters")["results"][0]["title"] == "新"


class FakeClient:
    def __init__(self, content: str):
        self.content = content
        self.calls: list[list[dict[str, Any]]] = []

    def chat(self, messages: list[dict[str, Any]], **kwargs: Any) -> LLMResponse:
        self.calls.append(messages)
        return LLMResponse(
            content=self.content,
            tool_calls=[],
            annotations=[],
            prompt_tokens=10,
            completion_tokens=10,
            finish_reason="stop",
        )


class SequenceClient:
    def __init__(self, contents: list[str]):
        self.contents = contents
        self.calls: list[list[dict[str, Any]]] = []

    def chat(self, messages: list[dict[str, Any]], **kwargs: Any) -> LLMResponse:
        self.calls.append(messages)
        content = (
            self.contents.pop(0)
            if self.contents
            else '{"chapters": [], "characters": [], "scenes": []}'
        )
        return LLMResponse(
            content=content,
            tool_calls=[],
            annotations=[],
            prompt_tokens=10,
            completion_tokens=10,
            finish_reason="stop",
        )


def test_build_book_map_completes_missing_chapter_summaries(
    tmp_path: Path,
) -> None:
    book = make_book(tmp_path)
    first = {
        "chapters": [
            {"seq": 1, "title": "第一章 开端", "summary": "张三出场"}
        ],
        "characters": [],
        "scenes": [],
    }
    second = {
        "chapters": [
            {"seq": 2, "title": "第二章 转折", "summary": "李四离开"}
        ]
    }
    client = SequenceClient(
        [
            json.dumps(first, ensure_ascii=False),
            json.dumps(second, ensure_ascii=False),
        ]
    )
    usage = Usage()

    result = build_book_map(
        client,
        book,
        title="测试书",
        usage=usage,
        complete_chapters=True,
    )

    by_seq = {item["seq"]: item for item in result["chapters"]}
    assert by_seq[2]["summary"] == "李四离开"
    assert result["summary_batches"] == 1
    assert result["summary_error"] == ""
    assert usage.llm_calls == 2


def test_book_map_keeps_every_chapter_for_large_books(
    tmp_path: Path,
) -> None:
    root = tmp_path / "book-1"
    raw = root / "raw"
    raw.mkdir(parents=True)
    sections = []
    for seq in range(1, 251):
        name = f"{seq:03d}_第{seq}章.txt"
        (raw / name).write_text(f"第{seq}章\n内容 {seq}\n", encoding="utf-8")
        sections.append(
            {
                "seq": seq,
                "kind": "chapter",
                "title": f"第{seq}章",
                "file": name,
                "chars": 10,
            }
        )
    (raw / "manifest.json").write_text(
        json.dumps({"sections": sections}, ensure_ascii=False),
        encoding="utf-8",
    )
    book = Book(tmp_path, "book-1", title="大书")
    client = FakeClient(
        json.dumps(
            {"chapters": [], "characters": [], "scenes": []},
            ensure_ascii=False,
        )
    )

    result = build_book_map(client, book, title="大书")
    write_book_map(book.root, result)

    written = json.loads(
        (book.root / "memory" / "chapter_map.json").read_text(
            encoding="utf-8"
        )
    )
    assert len(result["chapters"]) == 250
    assert len(written) == 250


def test_build_book_map_prefers_chapter_title_over_numeric_seq(
    tmp_path: Path,
) -> None:
    book = make_book(tmp_path)
    payload = {
        "chapters": [
            {
                "seq": 1,
                "title": "第二章 转折",
                "summary": "李四离开房间",
            }
        ],
        "characters": [],
        "scenes": [],
    }
    client = FakeClient(json.dumps(payload, ensure_ascii=False))

    result = build_book_map(client, book, title="测试书")

    assert result["chapters"][1]["seq"] == 2
    assert result["chapters"][1]["summary"] == "李四离开房间"


def test_build_book_map_validates_chapters_and_writes_files(
    tmp_path: Path,
) -> None:
    book = make_book(tmp_path)
    payload = {
        "chapters": [{"seq": 1, "summary": "张三出场"}],
        "characters": [
            {
                "name": "张三",
                "aliases": ["小张"],
                "first_chapter": 1,
                "key_chapters": [1, 99],
                "description": "走进房间",
            }
        ],
        "scenes": [
            {
                "title": "房间",
                "chapters": [1, 99],
                "summary": "张三在房间",
                "keywords": ["房间"],
            }
        ],
    }
    client = FakeClient(json.dumps(payload, ensure_ascii=False))
    usage = Usage()

    result = build_book_map(
        client,
        book,
        title="测试书",
        usage=usage,
    )
    write_book_map(book.root, result)

    assert result["chapters"][0]["seq"] == 1
    assert result["characters"][0]["key_chapters"] == [1]
    assert result["scenes"][0]["chapters"] == [1]
    assert usage.llm_calls == 1
    assert (book.root / "memory" / "characters.json").is_file()

    book_map = BookMap(book.root)
    assert book_map.query("characters", "张三")["results"][0]["name"] == "张三"


def test_like_queries_treat_percent_and_underscore_literally(
    tmp_path: Path,
) -> None:
    book = make_book(tmp_path)
    write_memory(
        book,
        chapters=[
            {"seq": 1, "title": "100% 纯爱", "summary": "进度"},
            {"seq": 2, "title": "第一章", "summary": "普通章节"},
        ],
        characters=[
            {"name": "A_B", "aliases": [], "first_chapter": 1, "description": "x"},
            {"name": "张三", "aliases": [], "first_chapter": 2, "description": "y"},
        ],
        scenes=[
            {"title": "50% 场景", "chapters": [1], "summary": "s"},
            {"title": "房间", "chapters": [2], "summary": "t"},
        ],
    )
    book_map = BookMap(book.root, book.root / "memory")

    chapters = book_map.query("chapters", "%")["results"]
    assert [item["title"] for item in chapters] == ["100% 纯爱"]
    assert book_map.query("chapters", "_")["results"] == []

    characters = book_map.query("characters", "_")["results"]
    assert [item["name"] for item in characters] == ["A_B"]
    assert book_map.query("characters", "%")["results"] == []

    scenes = book_map.query("scenes", "%")["results"]
    assert [item["title"] for item in scenes] == ["50% 场景"]
    assert book_map.query("scenes", "_")["results"] == []


def test_complete_chapters_failure_is_logged_and_partial_map_survives(
    tmp_path: Path, caplog
) -> None:
    import logging

    book = make_book(tmp_path)

    class RaisingSecondClient(FakeClient):
        def __init__(self, content: str):
            super().__init__(content)
            self.count = 0

        def chat(self, messages, **kwargs):
            self.count += 1
            if self.count > 1:
                raise RuntimeError("summary pass down")
            return super().chat(messages, **kwargs)

    first = json.dumps(
        {
            "chapters": [
                {"seq": 1, "title": "第一章 开端", "summary": "张三出场"}
            ],
            "characters": [],
            "scenes": [],
        },
        ensure_ascii=False,
    )
    client = RaisingSecondClient(first)
    with caplog.at_level(logging.WARNING):
        result = build_book_map(
            client,
            book,
            title="测试书",
            complete_chapters=True,
        )
    assert result["summary_batches"] == 0
    assert len(result["chapters"]) == 2
    assert result["chapters"][0]["summary"] == "张三出场"
    assert "summary pass down" in result["summary_error"]
    assert any(
        "completing missing chapter summaries failed" in record.getMessage()
        for record in caplog.records
    )


def test_failed_summary_batch_keeps_completed_batches_and_reports_error(
    tmp_path: Path, caplog
) -> None:
    import logging

    book = make_book_with_chapters(tmp_path, 8)

    class SecondBatchFailsClient:
        def __init__(self, main_content: str):
            self.main_content = main_content
            self.count = 0

        def chat(self, messages, **kwargs):
            self.count += 1
            if self.count == 1:
                content = self.main_content
            elif self.count == 2:
                content = json.dumps(
                    {
                        "chapters": [
                            {"seq": 1, "summary": "补全一"}
                        ]
                    },
                    ensure_ascii=False,
                )
            else:
                raise RuntimeError("second summary batch down")
            return LLMResponse(
                content=content,
                tool_calls=[],
                annotations=[],
                prompt_tokens=10,
                completion_tokens=10,
                finish_reason="stop",
            )

    main = json.dumps(
        {"chapters": [], "characters": [], "scenes": []},
        ensure_ascii=False,
    )
    client = SecondBatchFailsClient(main)
    with caplog.at_level(logging.WARNING):
        result = build_book_map(
            client,
            book,
            title="测试书",
            complete_chapters=True,
        )
    assert client.count == 3
    assert result["summary_batches"] == 1
    assert "second summary batch down" in result["summary_error"]
    by_seq = {item["seq"]: item for item in result["chapters"]}
    assert by_seq[1]["summary"] == "补全一"
    assert any(
        "completing missing chapter summaries failed" in record.getMessage()
        for record in caplog.records
    )


def test_complete_chapters_success_reports_empty_summary_error(
    tmp_path: Path,
) -> None:
    book = make_book(tmp_path)
    client = FakeClient(
        json.dumps(
            {"chapters": [], "characters": [], "scenes": []},
            ensure_ascii=False,
        )
    )
    result = build_book_map(
        client,
        book,
        title="测试书",
        complete_chapters=False,
    )
    assert result["summary_error"] == ""
    assert result["summary_batches"] == 0
