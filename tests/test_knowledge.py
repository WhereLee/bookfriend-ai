from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from bookfriend.knowledge import (
    KnowledgeStore,
    PriorStore,
    PriorVersion,
    ProbeCase,
    ProbeStore,
    WikiEntry,
    WikiStore,
)


def make_wiki(
    entry_id: str = "wiki-1",
    *,
    page: str = "一灯",
    claim: str = "使用一阳指",
    chapter: int = 34,
    start: int = 115,
    quote: str = "他当日以一阳指和我的降龙十八掌打成平手",
) -> WikiEntry:
    return WikiEntry(
        id=entry_id,
        book_id="book-1",
        page=page,
        claim=claim,
        sources=[
            {
                "chapter": chapter,
                "start": start,
                "end": start + 3,
                "quote": quote,
            }
        ],
    )


def make_prior(
    prior_id: str,
    content: str = "这是一本以江湖规矩和师承关系为骨架的武侠小说。",
) -> PriorVersion:
    return PriorVersion(
        id=prior_id,
        book_id="book-1",
        content=content,
    )


def make_probe(
    probe_id: str,
    *,
    kind: str = "real",
    holdout: bool = False,
) -> ProbeCase:
    return ProbeCase(
        id=probe_id,
        book_id="book-1",
        question=f"问题 {probe_id}",
        kind=kind,
        holdout=holdout,
    )


def test_wiki_create_promote_and_search(tmp_path: Path) -> None:
    store = WikiStore(tmp_path / "wiki.jsonl")
    entry = store.create(make_wiki())

    assert entry.status == "candidate"
    assert store.search("一阳指") == []

    promoted = store.promote(entry.id)

    assert promoted.status == "active"
    assert promoted.version == 2
    assert [item.id for item in store.search("一阳指")] == [entry.id]
    assert [item.id for item in store.search("一灯")] == [entry.id]
    assert store.search("黄药师") == []
    assert store.counts()["active"] == 1


def test_wiki_update_candidate_and_protect_active(tmp_path: Path) -> None:
    store = WikiStore(tmp_path / "wiki.jsonl")
    entry = store.create(make_wiki())
    updated = make_wiki(claim="使用一阳指和先天功")
    saved = store.upsert_candidate(updated)

    assert saved.version == 2
    assert store.current(entry.id).claim == "使用一阳指和先天功"

    store.promote(entry.id)
    with pytest.raises(ValueError):
        store.upsert_candidate(make_wiki(claim="不能直接改 active"))


def test_wiki_status_transitions_and_digest(tmp_path: Path) -> None:
    store = WikiStore(tmp_path / "wiki.jsonl")
    first = store.create(make_wiki())
    second = store.create(
        make_wiki(
            "wiki-2",
            page="华山论剑",
            claim="五人在华山绝顶比了七天七夜",
            chapter=17,
            start=331,
            quote="五人口中谈论，手上比武",
        )
    )
    store.promote(first.id)
    store.promote(second.id)
    disputed = store.quarantine(second.id, "测试隔离")
    assert disputed.status == "disputed"
    assert disputed.status_reason == "测试隔离"
    store.promote(second.id)
    store.archive(first.id, "测试归档")
    with pytest.raises(ValueError):
        store.quarantine(first.id, "已归档不能再隔离")

    assert store.current(first.id).status == "archived"
    assert store.current(second.id).status == "active"
    digest = store.digest(max_chars=200)
    assert "华山论剑" in digest
    assert "一灯" not in digest


def test_wiki_persists_and_skips_corrupt_lines(tmp_path: Path) -> None:
    path = tmp_path / "wiki.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    valid = make_wiki().to_dict()
    path.write_text(
        "{\"broken\":\n" + json.dumps(valid, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    store = WikiStore(path)
    assert store.current("wiki-1") is not None
    assert store.current("wiki-1").page == "一灯"


def test_wiki_concurrent_creates(tmp_path: Path) -> None:
    path = tmp_path / "wiki.jsonl"

    def create(index: int) -> None:
        WikiStore(path).create(
            make_wiki(
                f"wiki-{index}",
                page=f"页{index}",
                claim=f"事实{index}",
                chapter=index + 1,
            )
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(create, range(20)))

    assert len(WikiStore(path).entries()) == 20


def test_prior_create_promote_and_supersede(tmp_path: Path) -> None:
    store = PriorStore(
        tmp_path / "priors.jsonl",
        tmp_path / "active_prior.json",
    )
    first = store.create(make_prior("p1"))
    second = store.create(make_prior("p2"))

    assert store.active("book-1") is None
    assert [item.id for item in store.candidates("book-1")] == ["p2", "p1"]

    store.promote(first.id)
    assert store.active("book-1").id == "p1"
    store.promote(second.id)

    assert store.active("book-1").id == "p2"
    assert store.current("p1").status == "superseded"
    assert store.current("p2").status == "active"
    pointer = json.loads(
        (tmp_path / "active_prior.json").read_text(encoding="utf-8")
    )
    assert pointer["prior_id"] == "p2"


def test_prior_candidate_can_be_revised_but_not_active(tmp_path: Path) -> None:
    store = PriorStore(
        tmp_path / "priors.jsonl",
        tmp_path / "active_prior.json",
    )
    first = store.create(make_prior("p1"))
    revised = store.upsert_candidate(
        make_prior("p1", content="这是修订后的阅读先验。")
    )

    assert revised.version == first.version + 1
    assert store.current("p1").content == "这是修订后的阅读先验。"

    store.promote("p1")
    with pytest.raises(ValueError):
        store.upsert_candidate(
            make_prior("p1", content="不能直接改 active 先验。")
        )


def test_prior_content_limit_and_archive(tmp_path: Path) -> None:
    store = PriorStore(
        tmp_path / "priors.jsonl",
        tmp_path / "active_prior.json",
    )
    with pytest.raises(ValueError):
        make_prior("too-long", content="字" * 801)

    prior = store.create(make_prior("p1"))
    store.promote(prior.id)
    archived = store.archive(prior.id, "测试归档")

    assert archived.status == "archived"
    assert archived.status_reason == "测试归档"
    assert store.active("book-1") is None
    pointer = json.loads(
        (tmp_path / "active_prior.json").read_text(encoding="utf-8")
    )
    assert pointer["prior_id"] is None


def test_prior_pointer_falls_back_to_active_record(tmp_path: Path) -> None:
    pointer_path = tmp_path / "active_prior.json"
    store = PriorStore(tmp_path / "priors.jsonl", pointer_path)
    prior = store.create(make_prior("p1"))
    store.promote(prior.id)
    pointer_path.unlink()

    assert store.active("book-1").id == "p1"


def test_probe_holdout_filter_and_retire(tmp_path: Path) -> None:
    store = ProbeStore(tmp_path / "probes.jsonl")
    store.create(make_probe("real-1", kind="real"))
    store.create(make_probe("failure-1", kind="failure"))
    store.create(make_probe("holdout-1", kind="holdout"))
    store.create(make_probe("trap-1", kind="genre_trap"))

    visible = store.cases("book-1")
    all_cases = store.cases("book-1", include_holdout=True)

    assert {item.id for item in visible} == {
        "real-1",
        "failure-1",
        "trap-1",
    }
    assert {item.id for item in all_cases} == {
        "real-1",
        "failure-1",
        "holdout-1",
        "trap-1",
    }
    assert store.current("holdout-1").holdout is True

    store.retire("real-1")
    assert "real-1" not in {item.id for item in store.cases("book-1")}
    store.restore("real-1")
    assert "real-1" in {item.id for item in store.cases("book-1")}


def test_knowledge_store_facade(tmp_path: Path) -> None:
    knowledge = KnowledgeStore(tmp_path)

    assert isinstance(knowledge.wiki, WikiStore)
    assert isinstance(knowledge.priors, PriorStore)
    assert isinstance(knowledge.probes, ProbeStore)
    assert knowledge.root == tmp_path
