from __future__ import annotations

from pathlib import Path

from bookfriend.journal import JournalEntry, JournalStore
from bookfriend.knowledge import (
    KnowledgeStore,
    PriorVersion,
    ProbeCase,
    WikiEntry,
)
from bookfriend.knowledge_db import KnowledgeDB


def make_knowledge(tmp_path: Path) -> KnowledgeStore:
    root = tmp_path / "book-1" / "knowledge"
    return KnowledgeStore(root)


def test_knowledge_db_rebuild_and_query(tmp_path: Path) -> None:
    knowledge = make_knowledge(tmp_path)
    knowledge.wiki.create(
        WikiEntry(
            id="wiki-1",
            book_id="book-1",
            page="一灯",
            claim="使用一阳指",
            sources=[{"chapter": 34, "start": 115, "end": 118, "quote": "一阳指"}],
        )
    )
    knowledge.wiki.promote("wiki-1")
    knowledge.wiki.create(
        WikiEntry(
            id="wiki-2",
            book_id="book-1",
            page="黄药师",
            claim="会弹指神通",
            sources=[{"chapter": 13, "start": 1, "end": 2, "quote": "弹指神通"}],
        )
    )
    knowledge.priors.create(
        PriorVersion(
            id="prior-1",
            book_id="book-1",
            content="这是一本武侠小说。",
        )
    )
    knowledge.priors.promote("prior-1")
    knowledge.probes.create(
        ProbeCase(
            id="probe-1",
            book_id="book-1",
            question="一灯用什么？",
            expect={"must_include": ["一阳指"]},
        )
    )
    JournalStore(knowledge.root / "journal.jsonl").append(
        JournalEntry(
            id="session-1:1",
            book_id="book-1",
            session_id="session-1",
            turn=1,
            status="ok",
            question="一灯用什么？",
            citations=[{"chapter": 34, "line": 115}],
        )
    )

    db = KnowledgeDB(knowledge.root)
    assert db.sync() is True
    assert db.sync() is False

    overview = db.overview("book-1")
    assert overview["wiki"]["active"] == 1
    assert overview["wiki"]["candidate"] == 1
    assert overview["priors"]["active"] == 1
    assert overview["probes"]["active"] == 1
    assert overview["journal"] == 1
    assert overview["active_prior"]["id"] == "prior-1"

    results = db.search_wiki("book-1", "一阳指")
    assert [item["id"] for item in results] == ["wiki-1"]
    assert results[0]["sources"][0]["chapter"] == 34
    assert db.search_wiki("book-1", "弹指神通") == []

    priors = db.list_priors("book-1")
    assert priors[0]["id"] == "prior-1"
    probes = db.list_probes("book-1")
    assert probes[0]["expect"]["must_include"] == ["一阳指"]


def test_knowledge_db_picks_up_jsonl_changes(tmp_path: Path) -> None:
    knowledge = make_knowledge(tmp_path)
    db = KnowledgeDB(knowledge.root)
    db.sync()
    assert db.overview("book-1")["wiki"] == {}

    knowledge.wiki.create(
        WikiEntry(
            id="wiki-1",
            book_id="book-1",
            page="洪七公",
            claim="会降龙十八掌",
            sources=[{"chapter": 12, "start": 1, "end": 2, "quote": "降龙十八掌"}],
        )
    )
    knowledge.wiki.promote("wiki-1")

    assert db.sync() is True
    assert db.search_wiki("book-1", "降龙十八掌")[0]["page"] == "洪七公"
