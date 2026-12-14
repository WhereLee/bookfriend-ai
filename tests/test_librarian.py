from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bookfriend.journal import JournalEntry, JournalStore
from bookfriend.librarian import LibrarianRunner
from bookfriend.library import BookRecord
from novel_harness.book import Book
from bookfriend.harness.llm.compat import LLMResponse


def make_record(tmp_path: Path) -> BookRecord:
    root = tmp_path / "book-1"
    raw = root / "raw"
    raw.mkdir(parents=True)
    text = (
        "第一章 开端\n"
        "一灯大师用一阳指替黄蓉疗伤。\n"
        "第二章 其他\n"
        "郭靖离开了桃花岛。\n"
    )
    (raw / "001_第一章.txt").write_text(text, encoding="utf-8")
    manifest = {
        "sections": [
            {
                "seq": 1,
                "kind": "chapter",
                "title": "第一章",
                "file": "001_第一章.txt",
                "chars": len(text),
            }
        ]
    }
    (raw / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False),
        encoding="utf-8",
    )
    return BookRecord(
        id="book-1",
        title="测试书",
        status="ready",
    ).bind(root)


def make_journal(record: BookRecord, turn: int = 1) -> JournalStore:
    store = JournalStore(record.knowledge_root / "journal.jsonl")
    store.append(
        JournalEntry(
            id=f"session-1:{turn}",
            book_id=record.id,
            session_id="session-1",
            turn=turn,
            status="ok",
            question=f"一灯用什么功夫？第 {turn} 问",
            answer_excerpt="一阳指。",
            tool_names=["read_chapter"],
            citations=[
                {
                    "chapter": 1,
                    "line": 2,
                    "title": "第一章",
                    "text": "一灯大师用一阳指替黄蓉疗伤。",
                }
            ],
        )
    )
    return store


def valid_payload() -> str:
    return json.dumps(
        {
            "wiki": [
                {
                    "page": "一灯",
                    "claim": "用一阳指替黄蓉疗伤",
                    "confidence": "high",
                    "source_ids": ["S1"],
                }
            ],
            "priors": [
                {
                    "content": (
                        "这是一本以江湖规矩和师承关系为骨架的武侠小说，"
                        "不是历史考据。读武功归属时注意代称，先读前后文。"
                    ),
                    "confidence": "medium",
                    "evidence_source_ids": ["S1"],
                }
            ],
            "notes": "测试整理",
        },
        ensure_ascii=False,
    )


def valid_verification() -> str:
    return json.dumps(
        {
            "results": [
                {
                    "index": 0,
                    "supported": True,
                    "reason": "",
                    "corrected_claim": "",
                }
            ]
        },
        ensure_ascii=False,
    )


class FakeClient:
    def __init__(self, contents: list[str]):
        self.contents = list(contents)
        self.calls: list[dict[str, Any]] = []

    def chat(
        self,
        messages: list[dict[str, Any]],
        **kwargs: Any,
    ) -> LLMResponse:
        self.calls.append({"messages": messages, **kwargs})
        content = self.contents.pop(0)
        return LLMResponse(
            content=content,
            tool_calls=[],
            annotations=[],
            prompt_tokens=100,
            completion_tokens=50,
            finish_reason="stop",
        )


def make_runner(
    tmp_path: Path,
    client: FakeClient,
    *,
    max_entries: int = 12,
) -> tuple[LibrarianRunner, BookRecord]:
    record = make_record(tmp_path)
    book = Book(tmp_path, "book-1", title="测试书")
    runner = LibrarianRunner(
        book,
        record,
        client,
        max_entries=max_entries,
    )
    return runner, record


def test_build_sources_marks_entries_starved_by_budget(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    second = record.raw_root / "002_第二章.txt"
    second.write_text("第二章 其他\n郭靖离开了桃花岛。\n", encoding="utf-8")
    manifest_path = record.raw_root / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["sections"].append(
        {
            "seq": 2,
            "kind": "chapter",
            "title": "第二章",
            "file": second.name,
            "chars": 20,
        }
    )
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False),
        encoding="utf-8",
    )
    runner = LibrarianRunner(
        record.book(tmp_path),
        record,
        None,
    )
    runner.max_source_chars = 10
    entries = [
        JournalEntry(
            id=f"session-1:{turn}",
            book_id=record.id,
            session_id="session-1",
            turn=turn,
            status="ok",
            question="问题",
            citations=[
                {
                    "chapter": chapter,
                    "line": 1,
                    "title": "第一章",
                    "text": "一灯大师用一阳指替黄蓉疗伤。",
                }
            ],
        )
        for turn, chapter in ((1, 1), (2, 2))
    ]

    sources, entry_sources, starved = runner._build_sources(entries)

    assert sources
    assert entry_sources[entries[0].id]
    assert entries[1].id in starved


def test_librarian_reads_truncated_answer_from_session(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    full_answer = "结论在最后。" + "铺垫。" * 600 + "这是完整回答的结尾。"
    record.sessions_dir.mkdir(parents=True, exist_ok=True)
    (record.sessions_dir / "session-1.jsonl").write_text(
        json.dumps(
            {
                "type": "turn",
                "question": "一灯用什么功夫？",
                "answer": full_answer,
                "status": "ok",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    store = JournalStore(record.knowledge_root / "journal.jsonl")
    store.append(
        JournalEntry(
            id="session-1:1",
            book_id=record.id,
            session_id="session-1",
            turn=1,
            status="ok",
            question="一灯用什么功夫？",
            answer_excerpt=full_answer,
            citations=[
                {
                    "chapter": 1,
                    "line": 2,
                    "title": "第一章",
                    "text": "一灯大师用一阳指替黄蓉疗伤。",
                }
            ],
        )
    )
    entry = store.entries()[0]
    assert entry.answer_truncated is True

    runner = LibrarianRunner(
        record.book(tmp_path),
        record,
        None,
    )
    messages = runner._build_messages(
        [entry],
        [],
        {},
    )

    assert "完整回答的结尾" in messages[1]["content"]


def test_librarian_creates_candidates_and_advances_cursor(
    tmp_path: Path,
) -> None:
    runner, record = make_runner(
        tmp_path,
        FakeClient([valid_payload(), valid_verification()]),
    )
    make_journal(record)

    result = runner.run()

    assert result.status == "ok"
    assert result.processed_entries == 1
    assert result.wiki_created == 1
    assert result.priors_created == 1
    assert result.usage["prompt_tokens"] == 200
    assert result.usage["llm_calls"] == 2
    wiki = runner.knowledge.wiki.entries()
    prior = runner.knowledge.priors.entries()
    assert wiki[0].status == "candidate"
    assert prior[0].status == "candidate"
    assert runner.knowledge.wiki.entries(status="active") == []
    state = json.loads(
        (record.knowledge_root / "librarian.json").read_text(encoding="utf-8")
    )
    assert state["last_journal_id"] == "session-1:1"


def test_librarian_is_noop_without_new_journal(tmp_path: Path) -> None:
    runner, record = make_runner(
        tmp_path,
        FakeClient([valid_payload(), valid_verification()]),
    )
    make_journal(record)

    assert runner.run().status == "ok"
    second = runner.run()

    assert second.status == "noop"
    assert len(runner.client.calls) == 2


def test_librarian_retries_invalid_json(tmp_path: Path) -> None:
    client = FakeClient(
        ["这不是 JSON", valid_payload(), valid_verification()]
    )
    runner, record = make_runner(tmp_path, client)
    make_journal(record)

    result = runner.run()

    assert result.status == "ok"
    assert result.wiki_created == 1
    assert len(client.calls) == 3


def test_librarian_skips_unknown_sources(tmp_path: Path) -> None:
    payload = json.dumps(
        {
            "wiki": [
                {
                    "page": "一灯",
                    "claim": "使用一阳指",
                    "confidence": "high",
                    "source_ids": ["S99"],
                }
            ],
            "priors": [
                {
                    "content": "这是一本以江湖规矩为骨架的武侠小说。",
                    "confidence": "medium",
                    "evidence_source_ids": ["S99"],
                }
            ],
            "notes": "",
        },
        ensure_ascii=False,
    )
    runner, record = make_runner(tmp_path, FakeClient([payload]))
    make_journal(record)

    result = runner.run()

    assert result.status == "ok"
    assert result.wiki_created == 0
    assert result.priors_created == 0
    assert result.wiki_skipped == 1
    assert result.priors_skipped == 1
    assert result.warnings
    assert runner.knowledge.wiki.entries() == []
    assert runner.knowledge.priors.entries() == []


def test_librarian_dry_run_does_not_call_or_write(tmp_path: Path) -> None:
    client = FakeClient([])
    runner, record = make_runner(tmp_path, client)
    make_journal(record)

    result = runner.run(dry_run=True)

    assert result.status == "dry_run"
    assert result.prompt
    assert "[原文片段]" in result.prompt
    assert client.calls == []
    assert runner.knowledge.wiki.entries() == []
    assert not (record.knowledge_root / "librarian.json").is_file()


def test_librarian_rejects_overlong_prior(tmp_path: Path) -> None:
    payload = json.dumps(
        {
            "wiki": [],
            "priors": [
                {
                    "content": "字" * 801,
                    "confidence": "medium",
                    "evidence_source_ids": ["S1"],
                }
            ],
            "notes": "",
        },
        ensure_ascii=False,
    )
    runner, record = make_runner(tmp_path, FakeClient([payload]))
    make_journal(record)

    result = runner.run()

    assert result.status == "ok"
    assert result.priors_created == 0
    assert result.priors_skipped == 1
    assert result.warnings


def test_librarian_verifier_drops_unsupported_claim(tmp_path: Path) -> None:
    payload = json.loads(valid_payload())
    payload["wiki"][0]["claim"] = "王重阳用一阳指"
    verification = json.dumps(
        {
            "results": [
                {
                    "index": 0,
                    "supported": False,
                    "reason": "原文只支持一灯使用一阳指",
                    "corrected_claim": "",
                }
            ]
        },
        ensure_ascii=False,
    )
    runner, record = make_runner(
        tmp_path,
        FakeClient([json.dumps(payload, ensure_ascii=False), verification]),
    )
    make_journal(record)

    result = runner.run()

    assert result.status == "ok"
    assert result.wiki_created == 0
    assert result.wiki_skipped == 1
    assert result.warnings
    assert runner.knowledge.wiki.entries() == []


def test_librarian_verifier_can_correct_claim(tmp_path: Path) -> None:
    payload = json.loads(valid_payload())
    payload["wiki"][0]["claim"] = "段皇爷得王重阳传授先天功与一阳指"
    verification = json.dumps(
        {
            "results": [
                {
                    "index": 0,
                    "supported": True,
                    "reason": "",
                    "corrected_claim": "段皇爷得王重阳传授先天功",
                }
            ]
        },
        ensure_ascii=False,
    )
    runner, record = make_runner(
        tmp_path,
        FakeClient([json.dumps(payload, ensure_ascii=False), verification]),
    )
    make_journal(record)

    result = runner.run()

    assert result.status == "ok"
    assert result.wiki_created == 1
    assert runner.knowledge.wiki.entries()[0].claim == "段皇爷得王重阳传授先天功"


def test_librarian_does_not_advance_past_a_starved_entry(
    tmp_path: Path,
) -> None:
    client = FakeClient([valid_payload(), valid_verification()])
    runner, record = make_runner(tmp_path, client, max_entries=2)
    second = record.raw_root / "002_第二章.txt"
    second.write_text("第二章 其他\n郭靖离开了桃花岛。\n", encoding="utf-8")
    manifest_path = record.raw_root / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["sections"].append(
        {
            "seq": 2,
            "kind": "chapter",
            "title": "第二章",
            "file": second.name,
            "chars": 20,
        }
    )
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False),
        encoding="utf-8",
    )
    runner.book = Book(tmp_path, "book-1", title="测试书")
    runner.max_source_chars = 10
    journal = JournalStore(record.knowledge_root / "journal.jsonl")
    for turn, chapter in ((1, 1), (2, 2)):
        journal.append(
            JournalEntry(
                id=f"session-1:{turn}",
                book_id=record.id,
                session_id="session-1",
                turn=turn,
                status="ok",
                question=f"问题 {turn}",
                citations=[
                    {
                        "chapter": chapter,
                        "line": 1,
                        "title": "章节",
                        "text": "一灯大师用一阳指替黄蓉疗伤。",
                    }
                ],
            )
        )

    result = runner.run(max_entries=2)

    state = json.loads(
        (record.knowledge_root / "librarian.json").read_text(
            encoding="utf-8"
        )
    )
    assert result.status == "ok"
    assert state["last_journal_id"] == "session-1:1"
    assert any("来源预算不足" in warning for warning in result.warnings)


def test_librarian_processes_batches_and_keeps_remaining(tmp_path: Path) -> None:
    client = FakeClient(
        [
            valid_payload(),
            valid_verification(),
            valid_payload(),
            valid_verification(),
        ]
    )
    runner, record = make_runner(tmp_path, client, max_entries=2)
    journal = JournalStore(record.knowledge_root / "journal.jsonl")
    for turn in range(1, 5):
        journal.append(
            JournalEntry(
                id=f"session-1:{turn}",
                book_id=record.id,
                session_id="session-1",
                turn=turn,
                status="ok",
                question=f"问题 {turn}",
                citations=[
                    {
                        "chapter": 1,
                        "line": 2,
                        "title": "第一章",
                        "text": "一灯大师用一阳指替黄蓉疗伤。",
                    }
                ],
            )
        )

    first = runner.run(max_entries=2)
    second = runner.run(max_entries=2)

    assert first.processed_entries == 2
    assert first.remaining_entries == 2
    assert second.processed_entries == 2
    assert second.remaining_entries == 0


def test_parse_json_survives_trailing_prose_with_braces() -> None:
    from bookfriend.librarian import _parse_json

    payload = {
        "wiki": [{"page": "一灯", "claim": "x", "source_ids": ["S1"]}],
        "priors": [],
    }
    text = (
        "整理结果如下：\n"
        + json.dumps(payload, ensure_ascii=False)
        + "\n注意：示例里的 {占位符} 不要照抄}"
    )
    assert _parse_json(text) == payload


def test_parse_json_rejects_non_object_structures() -> None:
    import pytest
    from bookfriend.librarian import _parse_json

    with pytest.raises(ValueError):
        _parse_json('[{"page": "一灯"}]')
    with pytest.raises(ValueError):
        _parse_json("没有任何 JSON 对象")


def test_parse_json_rejects_truncated_nested_json() -> None:
    import pytest
    from bookfriend.librarian import _parse_json

    with pytest.raises(ValueError):
        _parse_json('{"wiki": [{"page": "x", "claim": "y"}')
    with pytest.raises(ValueError):
        _parse_json('[{"page": "x", "claim": "y"}')


def test_parse_json_extracts_complete_json_with_prose_prefix_and_suffix() -> None:
    from bookfriend.librarian import _parse_json

    payload = {"wiki": [{"page": "x", "claim": "y"}], "priors": []}
    text = (
        "整理结果如下：\n"
        + json.dumps(payload, ensure_ascii=False)
        + "\n以上是结果，示例里的 {占位符} 不要照抄。"
    )
    assert _parse_json(text) == payload


def test_parse_json_handles_nested_objects_with_strings() -> None:
    from bookfriend.librarian import _parse_json

    payload = {
        "wiki": [
            {
                "page": "x",
                "claim": "带 } 和 {\" 引号的字符串",
                "meta": {"tags": ["a", "b"], "nested": {"ok": True}},
            }
        ],
        "priors": [],
    }
    text = "前缀说明\n" + json.dumps(payload, ensure_ascii=False) + "\n后缀说明"
    assert _parse_json(text) == payload


def test_parse_json_rejects_top_level_array_with_prose() -> None:
    import pytest
    from bookfriend.librarian import _parse_json

    with pytest.raises(ValueError):
        _parse_json('前缀 [{"page": "x"}] 后缀')


def test_missing_corpus_fingerprint_is_explicit_and_run_still_continues(
    tmp_path: Path, caplog
) -> None:
    import logging

    runner, record = make_runner(
        tmp_path,
        FakeClient([valid_payload(), valid_verification()]),
    )
    record.corpus_fingerprint = "fp-current"
    make_journal(record)

    with caplog.at_level(logging.WARNING):
        result = runner.run()

    assert result.status == "ok"
    assert result.wiki_created == 1
    assert result.unverified_entries == 1
    assert any("没有语料指纹" in warning for warning in result.warnings)
    assert any(
        "degraded mode" in record_.getMessage() for record_ in caplog.records
    )
