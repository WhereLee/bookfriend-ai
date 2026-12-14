from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from bookfriend.journal import JournalEntry, JournalStore


def make_entry(
    turn: int,
    *,
    session_id: str = "session-1",
    citations: list[dict] | None = None,
) -> JournalEntry:
    return JournalEntry(
        id=f"{session_id}:{turn}",
        book_id="book-1",
        session_id=session_id,
        turn=turn,
        status="ok",
        question=f"问题 {turn}",
        answer_excerpt="回答" * 300,
        tool_names=["search_text", "read_chapter", "search_text"],
        citations=(
            citations
            if citations is not None
            else [
                {
                    "chapter": turn,
                    "line": turn * 10,
                    "title": f"第{turn}章",
                    "text": f"第{turn}章的一段原文",
                }
            ]
        ),
    )


def test_append_and_read(tmp_path: Path) -> None:
    store = JournalStore(tmp_path / "knowledge" / "journal.jsonl")
    first = make_entry(1)
    second = make_entry(2, session_id="session-2")

    assert store.append(first) is True
    assert store.append(second) is True

    entries = store.entries()
    assert [entry.id for entry in entries] == ["session-1:1", "session-2:2"]
    assert entries[0].tool_names == ["search_text", "read_chapter"]
    assert len(entries[0].answer_excerpt) <= 500
    assert entries[0].created_at
    assert store.entries(session_id="session-1") == [entries[0]]


def test_quoted_citation_survives_the_twelve_citation_cap(
    tmp_path: Path,
) -> None:
    citations = [
        {
            "chapter": index,
            "line": 1,
            "title": f"第{index}章",
            "text": "搜索命中",
            "kind": "search",
        }
        for index in range(1, 13)
    ]
    citations.append(
        {
            "chapter": 99,
            "line": 1,
            "title": "第99章",
            "text": "回答真正引用的原文",
            "kind": "quoted",
        }
    )
    store = JournalStore(tmp_path / "journal.jsonl")
    store.append(make_entry(1, citations=citations))

    stored = store.entries()[0].citations

    assert len(stored) == 12
    assert stored[0]["chapter"] == 99
    assert stored[0]["kind"] == "quoted"


def test_duplicate_id_is_idempotent(tmp_path: Path) -> None:
    store = JournalStore(tmp_path / "journal.jsonl")
    entry = make_entry(1)

    assert store.append(entry) is True
    assert store.append(entry) is False
    assert len(store.entries()) == 1


def test_digest_deduplicates_and_limits(tmp_path: Path) -> None:
    store = JournalStore(tmp_path / "journal.jsonl")
    store.append(
        make_entry(
            1,
            citations=[
                {"chapter": 34, "line": 115, "text": "一阳指"},
                {"chapter": 34, "line": 115, "text": "重复"},
            ],
        )
    )
    store.append(
        make_entry(
            2,
            citations=[
                {"chapter": 17, "line": 331, "text": "华山论剑"},
                {"chapter": 34, "line": 115, "text": "一阳指"},
            ],
        )
    )
    store.append(make_entry(3, citations=[]))

    digest = store.digest("session-1", limit=5)

    assert len(digest) == 2
    assert digest[0].startswith("- 第 17 章 第 331 行")
    assert digest[1].startswith("- 第 34 章 第 115 行")
    assert store.digest("other-session") == []


def test_anchors_by_question_groups_citations(tmp_path: Path) -> None:
    store = JournalStore(tmp_path / "journal.jsonl")
    store.append(
        make_entry(
            1,
            citations=[
                {"chapter": 34, "line": 115, "text": "一阳指"},
                {"chapter": 34, "line": 118, "text": "先天功"},
            ],
        )
    )
    store.append(make_entry(2, citations=[]))

    anchors = store.anchors_by_question("session-1")

    assert list(anchors) == ["问题 1"]
    assert len(anchors["问题 1"]) == 2
    assert anchors["问题 1"][0].startswith("- 第 34 章 第 115 行")


def test_since_returns_entries_after_cursor(tmp_path: Path) -> None:
    store = JournalStore(tmp_path / "journal.jsonl")
    for turn in range(1, 5):
        store.append(make_entry(turn))

    assert [entry.turn for entry in store.since(None)] == [1, 2, 3, 4]
    assert [entry.turn for entry in store.since("session-1:2")] == [3, 4]
    assert [entry.turn for entry in store.since("missing")] == [1, 2, 3, 4]


def test_delete_session_removes_only_its_entries(tmp_path: Path) -> None:
    store = JournalStore(tmp_path / "journal.jsonl")
    store.append(make_entry(1, session_id="session-1"))
    store.append(make_entry(2, session_id="session-1"))
    store.append(make_entry(3, session_id="session-2"))

    removed = store.delete_session("session-1")

    assert removed == 2
    assert [entry.session_id for entry in store.entries()] == ["session-2"]
    assert store.append(make_entry(4, session_id="session-1")) is True
    assert len(store.entries(session_id="session-1")) == 1


def test_corrupt_and_partial_lines_are_skipped(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    valid = make_entry(1).to_dict()
    path.write_text(
        json.dumps(valid, ensure_ascii=False) + "\n{\"broken\":",
        encoding="utf-8",
    )

    store = JournalStore(path)
    assert store.append(make_entry(2)) is True

    entries = store.entries()
    assert [entry.turn for entry in entries] == [1, 2]
    assert path.read_text(encoding="utf-8").endswith("\n")


def test_concurrent_appends_are_not_interleaved(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"

    def write(turn: int) -> bool:
        store = JournalStore(path)
        return store.append(make_entry(turn))

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(write, range(1, 25)))

    assert all(results)
    entries = JournalStore(path).entries()
    assert len(entries) == 24
    assert {entry.turn for entry in entries} == set(range(1, 25))
    assert all(entry.question for entry in entries)


def test_skipped_corrupt_lines_are_logged(tmp_path: Path, caplog) -> None:
    path = tmp_path / "journal.jsonl"
    valid = make_entry(1).to_dict()
    path.write_text(
        json.dumps(valid, ensure_ascii=False) + "\n{\"broken\":\n[1, 2]\n",
        encoding="utf-8",
    )
    store = JournalStore(path)
    with caplog.at_level(logging.WARNING):
        entries = store.entries()
    assert [entry.turn for entry in entries] == [1]
    messages = [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING
    ]
    assert any("skipped 2 unreadable line(s)" in message for message in messages)
