from __future__ import annotations

import json
from pathlib import Path

from bookfriend.knowledge import (
    KnowledgeStore,
    PriorVersion,
    ProbeCase,
    WikiEntry,
)
from bookfriend.knowledge_db import KnowledgeDB
from bookfriend.library import BookRecord, Library, slugify
from bookfriend.memory import BookMemory




def test_slugify_keeps_chinese_and_truncates() -> None:
    assert slugify("射雕英雄传") == "射雕英雄传"
    assert slugify("  A B/C  ") == "a-b-c"
    assert len(slugify("长" * 100)) == 48
    assert slugify("!!!") == "book"
    assert slugify("", fallback="未命名") == "未命名"


def test_new_id_disambiguates_within_the_same_second(tmp_path: Path) -> None:
    library = Library(tmp_path / "library")

    first = library.new_id("测试书")
    (tmp_path / "library" / first).mkdir(parents=True)

    second = library.new_id("测试书")

    assert second != first
    assert second.startswith(first)


def test_create_record_starts_in_processing_and_saves(tmp_path: Path) -> None:
    library = Library(tmp_path / "library")

    record = library.create_record(title="测试书", author="某人")

    assert record.status == "processing"
    assert record.book_json_path.is_file()
    assert library.get(record.id) is not None


def test_get_returns_none_for_missing_or_broken_book(tmp_path: Path) -> None:
    library = Library(tmp_path / "library")
    assert library.get("不存在") is None

    root = tmp_path / "library" / "broken"
    root.mkdir(parents=True)
    (root / "book.json").write_text("{ 不是 JSON", encoding="utf-8")

    assert library.get("broken") is None


def test_list_sorts_by_updated_at_descending(tmp_path: Path) -> None:
    library = Library(tmp_path / "library")
    older = library.create_record(title="旧书")
    newer = library.create_record(title="新书")
    older.updated_at = "2026-01-01T00:00:00+00:00"
    older.save()
    newer.updated_at = "2026-12-01T00:00:00+00:00"
    newer.save()

    assert [record.id for record in library.list()] == [newer.id, older.id]


def test_to_dict_does_not_leak_the_bound_root(tmp_path: Path) -> None:
    library = Library(tmp_path / "library")
    record = library.create_record(title="测试书")

    data = record.to_dict()

    assert "_root" not in data
    assert "root" not in data
    assert data["id"] == record.id


def test_delete_removes_the_book_directory(tmp_path: Path) -> None:
    library = Library(tmp_path / "library")
    record = library.create_record(title="测试书")

    assert library.delete(record.id) is True
    assert library.get(record.id) is None
    assert library.delete(record.id) is False


def test_from_dict_ignores_unknown_fields(tmp_path: Path) -> None:
    record = BookRecord.from_dict(
        {"id": "b1", "title": "书", "unknown": "x"},
        tmp_path / "b1",
    )

    assert record.id == "b1"
    assert record.title == "书"
    assert record.corpus_fingerprint == ""




def _memory(tmp_path: Path) -> BookMemory:
    root = tmp_path / "memory"
    root.mkdir(parents=True)
    (root / "chapter_map.json").write_text(
        json.dumps(
            [
                {"seq": 1, "title": "风雪惊变", "summary": "郭靖出生"},
                {"seq": 2, "title": "江南七怪", "summary": "七怪找到郭靖"},
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (root / "characters.json").write_text(
        json.dumps(
            [
                {
                    "name": "郭靖",
                    "aliases": ["靖哥哥"],
                    "first_chapter": 1,
                    "key_chapters": [1, 2],
                    "description": "主角",
                },
                {
                    "name": "黄蓉",
                    "aliases": [],
                    "first_chapter": 2,
                    "key_chapters": [2],
                    "description": "女主",
                },
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (root / "scenes.json").write_text(
        json.dumps(
            [
                {
                    "title": "铁枪庙",
                    "chapters": [34],
                    "summary": "杨康死于铁枪庙",
                    "keywords": ["铁枪庙", "杨康"],
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return BookMemory(root)


def test_memory_query_returns_each_kind(tmp_path: Path) -> None:
    memory = _memory(tmp_path)

    chapters = memory.query("chapters", "")
    characters = memory.query("characters", "")
    scenes = memory.query("scenes", "")
    everything = memory.query("all", "")

    assert [item["seq"] for item in chapters["results"]] == [1, 2]
    assert {item["name"] for item in characters["results"]} == {"郭靖", "黄蓉"}
    assert scenes["results"][0]["title"] == "铁枪庙"
    assert everything["counts"] == {
        "chapters": 2,
        "characters": 2,
        "scenes": 1,
    }
    assert "characters" in everything


def test_memory_query_scores_and_orders_matches(tmp_path: Path) -> None:
    memory = _memory(tmp_path)

    result = memory.query("characters", "郭靖")

    assert result["results"][0]["name"] == "郭靖"
    assert result["results"][0]["first_chapter"] == 1


def test_memory_query_matches_aliases_and_keywords(tmp_path: Path) -> None:
    memory = _memory(tmp_path)

    by_alias = memory.query("characters", "靖哥哥")
    by_keyword = memory.query("scenes", "铁枪庙")

    assert by_alias["results"][0]["name"] == "郭靖"
    assert by_keyword["results"][0]["title"] == "铁枪庙"


def test_memory_query_caps_limit_at_forty(tmp_path: Path) -> None:
    root = tmp_path / "memory"
    root.mkdir(parents=True)
    (root / "chapter_map.json").write_text(
        json.dumps(
            [{"seq": index, "title": f"第{index}章", "summary": "x"} for index in range(60)],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    memory = BookMemory(root)

    assert len(memory.query("chapters", "", limit=1000)["results"]) == 40
    assert len(memory.query("chapters", "", limit=2)["results"]) == 2


def test_memory_query_falls_back_to_all_for_unknown_kind(tmp_path: Path) -> None:
    memory = _memory(tmp_path)

    result = memory.query("不存在的 kind", "")

    assert result["kind"] == "all"


def test_memory_without_cards_returns_empty_results(tmp_path: Path) -> None:
    memory = BookMemory(tmp_path / "缺失")

    assert memory.query("characters", "")["results"] == []
    assert memory.query("all", "")["counts"] == {
        "chapters": 0,
        "characters": 0,
        "scenes": 0,
    }




def _seeded_db(tmp_path: Path) -> KnowledgeDB:
    knowledge = KnowledgeStore(tmp_path / "book-1" / "knowledge")
    knowledge.wiki.create(
        WikiEntry(
            id="w1",
            book_id="book-1",
            page="一灯",
            claim="使用一阳指",
            sources=[{"chapter": 34, "start": 1, "end": 2, "quote": "一阳指"}],
        )
    )
    knowledge.wiki.promote("w1")
    knowledge.wiki.create(
        WikiEntry(
            id="w2",
            book_id="book-1",
            page="黄药师",
            claim="会弹指神通",
            sources=[{"chapter": 13, "start": 1, "end": 2, "quote": "弹指神通"}],
        )
    )
    knowledge.wiki.create(
        WikiEntry(
            id="w3",
            book_id="book-2",
            page="一灯",
            claim="另一本书的一灯",
            sources=[{"chapter": 1, "start": 1, "end": 1, "quote": "x"}],
        )
    )
    knowledge.priors.create(
        PriorVersion(id="p1", book_id="book-1", content="先验一")
    )
    knowledge.probes.create(
        ProbeCase(
            id="pr1",
            book_id="book-1",
            question="一灯用什么？",
            expect={"must_include": ["一阳指"]},
        )
    )
    knowledge.probes.create(
        ProbeCase(
            id="pr2",
            book_id="book-1",
            question="留出题",
            kind="holdout",
            holdout=True,
            expect={"must_include": ["x"]},
        )
    )
    return KnowledgeDB(knowledge.root)


def test_list_wiki_filters_by_status_page_and_book(tmp_path: Path) -> None:
    db = _seeded_db(tmp_path)

    active = db.list_wiki("book-1", status="active")
    candidates = db.list_wiki("book-1", status="candidate")
    by_page = db.list_wiki("book-1", page="黄药师")

    assert [item["id"] for item in active] == ["w1"]
    assert [item["id"] for item in candidates] == ["w2"]
    assert [item["id"] for item in by_page] == ["w2"]
    assert "w3" not in {item["id"] for item in db.list_wiki("book-1")}


def test_list_wiki_clamps_limit(tmp_path: Path) -> None:
    db = _seeded_db(tmp_path)

    assert len(db.list_wiki("book-1", limit=0)) >= 1
    assert len(db.list_wiki("book-1", limit=10_000)) <= 500


def test_search_wiki_falls_back_for_short_and_empty_queries(
    tmp_path: Path,
) -> None:
    db = _seeded_db(tmp_path)

    assert [item["id"] for item in db.search_wiki("book-1", "一灯")] == ["w1"]
    assert {item["id"] for item in db.search_wiki("book-1", "   ")} == {"w1"}
    assert {
        item["id"] for item in db.search_wiki("book-1", "   ", status="")
    } == {"w1", "w2"}
    assert db.search_wiki("book-1", "弹指神通", status="active") == []
    assert [
        item["id"] for item in db.search_wiki("book-1", "弹指神通", status="candidate")
    ] == ["w2"]


def test_list_priors_and_probes_restore_json_fields(tmp_path: Path) -> None:
    db = _seeded_db(tmp_path)

    priors = db.list_priors("book-1")
    probes = {item["id"]: item for item in db.list_probes("book-1")}

    assert priors[0]["evidence_ids"] == []
    assert probes["pr1"]["expect"]["must_include"] == ["一阳指"]
    assert probes["pr1"]["holdout"] is False
    assert probes["pr2"]["holdout"] is True


def test_sync_returns_false_when_nothing_changed(tmp_path: Path) -> None:
    db = _seeded_db(tmp_path)

    assert db.sync() is True
    assert db.sync() is False


def test_overview_counts_are_scoped_to_the_book(tmp_path: Path) -> None:
    db = _seeded_db(tmp_path)

    overview = db.overview("book-1")

    assert overview["wiki"] == {"active": 1, "candidate": 1}
    assert overview["probes"]["active"] == 2
    assert overview["journal"] == 0


def test_get_computes_fingerprint_without_writing_book_json(
    tmp_path: Path,
) -> None:
    library = Library(tmp_path / "library")
    record = library.create_record(title="测试书")
    raw = record.root / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "001_第一章.txt").write_text(
        "第一章 开端\n正文。\n", encoding="utf-8"
    )
    (raw / "manifest.json").write_text(
        json.dumps(
            {"sections": [{"seq": 1, "file": "001_第一章.txt"}]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    before = record.book_json_path.read_text(encoding="utf-8")

    loaded = library.get(record.id)

    assert loaded is not None
    assert loaded.corpus_fingerprint
    assert record.book_json_path.read_text(encoding="utf-8") == before
