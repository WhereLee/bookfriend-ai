from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from bookfriend.harness.memory import (
    InMemoryMemoryStore,
    MemoryFilter,
    MemoryService,
    RecallQuery,
    RetrievalPolicy,
    EvidenceRecord,
    MemoryItem,
    apply_evidence_scores,
    content_hash_for,
    final_score,
    render_memory_context,
    rrf_fuse,
)
from bookfriend.harness.memory.types import RecallHit
from bookfriend.harness.session import Session, SessionHeader
from bookfriend.harness.session.events import text_message
from bookfriend.harness.session.payloads import assistant_message_data, turn_end_data
from bookfriend.local.server import create_app
from bookfriend.novel_app.memory.config import MemoryConfig
from bookfriend.novel_app.memory.domain import MEMORY_TOOL_NAME
from bookfriend.novel_app.memory.feature import build_memory_feature
from bookfriend.novel_app.memory.parsing import extract_json_object
from bookfriend.novel_app.memory.pipeline import MemoryPipeline
from bookfriend.novel_app.memory.runtime import MemoryRuntime
from support.local import local_settings, make_runtime
from support.scripted import text_script


class FakeChat:
    def __init__(self, responder):
        self.responder = responder
        self.calls: list[tuple[str, str]] = []

    def complete(self, system, user, *, max_tokens, timeout, purpose):
        self.calls.append((purpose, user))
        return self.responder(purpose, user)


class FakeEmbedder:
    def __init__(self, dim: int = 4):
        self.dim = dim
        self.calls: list[list[str]] = []

    def embed(self, texts, *, timeout=None):
        self.calls.append(list(texts))
        return [[0.1 + 0.01 * i for i in range(self.dim)] for _ in texts]

    def rerank(self, query, documents, *, top_n=None, timeout=None):
        return [(index, max(0.0, 0.95 - index * 0.05)) for index in range(len(documents))]


def _session_with_turn(
    session_id: str = "sess-1",
    *,
    book_id: str | None = "book-1",
    turn: int = 1,
    user_text: str = "我觉得华筝很可惜",
    assistant_text: str = "我懂你的感受",
) -> tuple[Session, int]:
    metadata = {"bookId": book_id} if book_id else {}
    session = Session(SessionHeader(id=session_id, created_at=0, metadata=metadata))
    session.append("turn/start", {"turn": turn})
    user_event = session.append("user/message", text_message("user", user_text))
    session.append(
        "assistant/message",
        assistant_message_data(
            turn,
            1,
            f"att-{turn}",
            text_message("assistant", assistant_text),
            stream=[],
        ),
    )
    session.append("turn/end", turn_end_data(turn, {"kind": "completed"}))
    return session, user_event.seq


def _extraction_payload(user_seq: int, *, facts: list[dict[str, Any]] | None = None) -> str:
    facts = facts if facts is not None else [
        {
            "fact_type": "opinion",
            "subject": "reader",
            "epistemic_type": "reported",
            "content": "读者认为华筝很可惜",
            "importance": 0.7,
            "confidence": 0.8,
            "evidence": [{"event_seq": user_seq, "quote": "我觉得华筝很可惜"}],
        }
    ]
    return json.dumps(
        {
            "episode": {
                "title": "聊华筝",
                "summary": "读者聊郭靖感情线",
                "valence": 0.2,
                "arousal": 0.3,
                "evidence": [{"event_seq": user_seq, "quote": "我觉得华筝很可惜"}],
            },
            "facts": facts,
            "prospective": [
                {
                    "content": "下次继续聊郭靖的选择",
                    "trigger": "next_session",
                    "evidence": [{"event_seq": user_seq, "quote": "我觉得华筝很可惜"}],
                }
            ],
        },
        ensure_ascii=False,
    )


def test_kernel_evidence_rrf_and_rendering() -> None:
    now = 1_000_000.0
    item = MemoryItem(
        id="m1",
        kind="fact",
        fact_type="preference",
        scope_kind="book",
        book_id="b1",
        subject="reader",
        content="读者喜欢先聊感受",
        status="active",
        source_type="session_user",
        epistemic_type="reported",
        importance=0.8,
        confidence=0.7,
    )
    evidence = [
        EvidenceRecord(memory_id="m1", stance="support", source_type="session_user", observed_at=now, weight=0.8),
        EvidenceRecord(memory_id="m1", stance="challenge", source_type="user_dispute", observed_at=now, weight=1.0),
    ]
    apply_evidence_scores(item, evidence, now=now, half_life_days=30, cap=4.0)
    assert item.support_score == 0.8
    assert item.challenge_score == 1.0
    assert item.evidence_count == 2
    fused = rrf_fuse(["a", "b"], ["b", "c"], k=60)
    assert fused["b"] > fused["a"] > fused["c"]
    score, components = final_score(
        item,
        rrf_value=fused["b"],
        rerank_value=0.8,
        now=now,
        policy=RetrievalPolicy(),
    )
    assert 0.0 < score <= 1.0 and "rerank" in components
    rendered = render_memory_context(
        [RecallHit(item=item, score=score)], policy=RetrievalPolicy()
    )
    assert "对话记忆" in rendered
    assert "读者喜欢先聊感受" in rendered


def test_memory_service_feedback_patch_archive_and_scope() -> None:
    now = 1000.0
    store = InMemoryMemoryStore(clock=lambda: now)
    service = MemoryService(store, policy=RetrievalPolicy(), clock=lambda: now)
    item = MemoryItem(
        id="m1",
        kind="fact",
        fact_type="opinion",
        scope_kind="book",
        book_id="book-1",
        origin_session_id="sess-1",
        subject="reader",
        content="读者认为华筝很可惜",
        status="active",
        source_type="session_user",
        epistemic_type="reported",
        importance=0.6,
        confidence=0.7,
        created_at=now,
        updated_at=now,
        content_hash=content_hash_for(
            kind="fact", scope_kind="book", book_id="book-1", subject="reader", fact_type="opinion", content="读者认为华筝很可惜"
        ),
        search_text="读者认为华筝很可惜",
    )
    store.create_item(item, evidence=[EvidenceRecord(memory_id="m1", source_type="session_user", weight=0.8, observed_at=now)])
    confirmed = service.feedback("m1", "confirm", note="确实")
    assert confirmed.status == "confirmed"
    assert len(service.list_evidence("m1")) == 2
    disputed = service.feedback("m1", "dispute")
    assert disputed.status == "disputed"
    patched = service.patch_item("m1", {"content": "读者认为华筝不只是输给黄蓉"})
    assert "不只是输给黄蓉" in patched.content
    assert service.list_revisions("m1")
    assert service.archive_item("m1").status == "archived"
    assert service.restore_item("m1").status == "active"
    other_book = service.recall(
        RecallQuery(query="华筝", scope_kinds=("global", "book"), book_id="book-2")
    )
    assert other_book.hits == []
    same_book = service.recall(
        RecallQuery(
            query="华筝",
            scope_kinds=("global", "book", "session"),
            book_id="book-1",
            session_id="sess-1",
            include_disputed=True,
        )
    )
    assert any(hit.item.id == "m1" for hit in same_book.hits)


def test_pipeline_extracts_embeds_reflects_and_validates_sources() -> None:
    session, user_seq = _session_with_turn()
    extraction = _extraction_payload(user_seq, facts=[
        {
            "fact_type": "opinion",
            "subject": "reader",
            "epistemic_type": "reported",
            "content": "读者认为华筝很可惜",
            "importance": 0.7,
            "confidence": 0.8,
            "evidence": [{"event_seq": user_seq, "quote": "我觉得华筝很可惜"}],
        },
        {
            "fact_type": "preference",
            "subject": "reader",
            "epistemic_type": "reported",
            "content": "读者聊感情线时先谈感受",
            "importance": 0.6,
            "confidence": 0.7,
            "evidence": [{"event_seq": user_seq, "quote": "我觉得华筝很可惜"}],
        },
    ])
    call_count = {"n": 0}

    def responder(purpose: str, user: str) -> str:
        call_count["n"] += 1
        if purpose.startswith("memory_extract"):
            return extraction
        if purpose == "memory_reflect":
            payload = json.loads(user)
            ids = [fact["id"] for fact in payload["facts"][:2]]
            return json.dumps(
                {
                    "reflections": [
                        {
                            "content": "读者聊人物感情时更看重共情，而不是结论",
                            "based_on": ids,
                            "importance": 0.7,
                            "confidence": 0.6,
                        }
                    ]
                },
                ensure_ascii=False,
            )
        return "{}"

    config = MemoryConfig(enabled=True, pg_dsn="test", embedding_dim=4, reflection_min_facts=2)
    store = InMemoryMemoryStore()
    embedder = FakeEmbedder(4)
    chat = FakeChat(responder)
    pipeline = MemoryPipeline(config, store, chat, embedder=embedder)
    pipeline.set_session_source(lambda _sid: (dict(session.header.metadata), list(session.events)))
    assert pipeline.scan_session("sess-1") == 1
    assert pipeline.process_jobs(limit=30) >= 4
    items = store.list_items(MemoryFilter(scope_kinds=("global", "book", "session"), statuses=("active", "confirmed", "pending")))
    kinds = {item.kind for item in items}
    assert {"episode", "fact", "prospective", "reflection"} <= kinds
    reflection = next(item for item in items if item.kind == "reflection")
    assert reflection.status == "pending"
    links = store.list_links(reflection.id)
    assert any(link.relation == "derived_from" for link in links)
    for item in items:
        assert store.get_embedding(item.id, "bge-base-zh-v1.5") is not None
    assert all(item.evidence_count >= 1 for item in items)
    jobs = store.list_jobs()
    assert all(job.status == "done" for job in jobs if job.job_type in {"extract_turn", "reflect_batch", "embed_item"})
    assert call_count["n"] >= 2


def test_pipeline_rejects_invalid_evidence_and_book_facts_are_not_extracted() -> None:
    session, user_seq = _session_with_turn()
    payload = json.dumps(
        {
            "episode": None,
            "facts": [
                {
                    "fact_type": "opinion",
                    "subject": "reader",
                    "epistemic_type": "reported",
                    "content": "读者认为华筝很可惜",
                    "evidence": [{"event_seq": user_seq, "quote": "并不存在的话"}],
                },
                {
                    "fact_type": "preference",
                    "subject": "book",
                    "epistemic_type": "reported",
                    "content": "郭靖与华筝有婚约",
                    "evidence": [{"event_seq": user_seq, "quote": "我觉得华筝很可惜"}],
                },
                {
                    "fact_type": "opinion",
                    "subject": "reader",
                    "epistemic_type": "reported",
                    "content": "郭靖与华筝有婚约",
                    "evidence": [{"event_seq": user_seq, "quote": "我觉得华筝很可惜"}],
                },
            ],
            "prospective": [],
        },
        ensure_ascii=False,
    )
    config = MemoryConfig(enabled=True, pg_dsn="test", embedding_dim=4)
    store = InMemoryMemoryStore()
    pipeline = MemoryPipeline(
        config,
        store,
        FakeChat(lambda _purpose, _user: payload),
        embedder=FakeEmbedder(4),
    )
    pipeline.set_session_source(lambda _sid: (dict(session.header.metadata), list(session.events)))
    pipeline.scan_session("sess-1")
    pipeline.process_jobs(limit=10)
    items = store.list_items(MemoryFilter(scope_kinds=("global", "book", "session"), statuses=("candidate", "pending", "active", "confirmed")))
    assert items == []


def test_pipeline_dedupes_exact_fact_and_keeps_evidence() -> None:
    session, user_seq = _session_with_turn()
    payload = _extraction_payload(user_seq)
    config = MemoryConfig(enabled=True, pg_dsn="test", embedding_dim=4)
    store = InMemoryMemoryStore()
    chat = FakeChat(lambda _purpose, _user: payload)
    pipeline = MemoryPipeline(config, store, chat, embedder=FakeEmbedder(4))
    pipeline.set_session_source(lambda _sid: (dict(session.header.metadata), list(session.events)))
    pipeline.scan_session("sess-1")
    pipeline.process_jobs(limit=20)
    facts = store.list_items(MemoryFilter(scope_kinds=("book",), book_id="book-1", kinds=("fact",), statuses=("active",)))
    assert len(facts) == 1
    assert facts[0].evidence_count == 1
    # Repeating the same source evidence is idempotent and must not inflate counts.
    store.enqueue_job("extract_turn", {"session_id": "sess-1", "book_id": "book-1", "turn": 1, "start_seq": 0, "end_seq": 3}, idempotency_key="manual-repeat")
    pipeline.process_jobs(limit=30)
    facts = store.list_items(MemoryFilter(scope_kinds=("book",), book_id="book-1", kinds=("fact",), statuses=("active",)))
    assert len(facts) == 1
    assert facts[0].evidence_count == 1


def test_memory_domain_tool_and_http_api() -> None:
    now = time.time()
    store = InMemoryMemoryStore()
    config = MemoryConfig(enabled=True, pg_dsn="test", embedding_dim=4)
    memory_runtime = MemoryRuntime(
        config,
        store=store,
        embedder=FakeEmbedder(4),
        chat_client=FakeChat(lambda _p, _u: "{}"),
    )
    item = MemoryItem(
        id="m1",
        kind="fact",
        fact_type="opinion",
        scope_kind="book",
        book_id="book-1",
        origin_session_id="sess-1",
        subject="reader",
        content="读者认为华筝很可惜",
        status="active",
        source_type="session_user",
        epistemic_type="reported",
        importance=0.7,
        confidence=0.8,
        created_at=now,
        updated_at=now,
        event_time=now,
        content_hash=content_hash_for(kind="fact", scope_kind="book", book_id="book-1", subject="reader", fact_type="opinion", content="读者认为华筝很可惜"),
        search_text="读者 认为 华筝 很 可惜",
    )
    store.create_item(item)
    feature = build_memory_feature(local_settings(Path(tempfile.mkdtemp())), config=config, runtime=memory_runtime)
    domain = feature.domains[0]
    tool = next(tool for tool in domain.tools if tool.name == MEMORY_TOOL_NAME)
    session = Session(SessionHeader(id="sess-1", created_at=0, metadata={"bookId": "book-1"}))
    context = SimpleNamespace(agent=SimpleNamespace(session=session))
    result = tool.execute({"query": "华筝"}, context)
    assert result["items"] and "华筝" in result["items"][0]["content"]
    assert tool.read_only and tool.idempotent

    with tempfile.TemporaryDirectory(prefix="bookfriend-memory-api-") as tmp:
        runtime, _adapter = make_runtime(Path(tmp), domains=feature.domains)
        app = create_app(runtime, features=(feature,))
        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            status = client.get("/api/memory/status")
            assert status.status_code == 200
            assert status.json()["configured"] is True
            listed = client.get("/api/memory/items", params={"scopeKind": "book", "bookId": "book-1", "status": "active"})
            assert listed.status_code == 200
            assert listed.json()["items"][0]["id"] == "m1"
            feedback = client.post("/api/memory/items/m1/feedback", json={"decision": "confirm"})
            assert feedback.status_code == 200
            assert feedback.json()["item"]["status"] == "confirmed"
            missing = client.get("/api/memory/items/nope")
            assert missing.status_code == 404
            assert missing.json()["error"]["code"] == "MEMORY_ITEM_NOT_FOUND"


def test_memory_feature_listener_and_prompt_context() -> None:
    class DynamicChat:
        def complete(self, system, user, *, max_tokens, timeout, purpose):
            if purpose.startswith("memory_extract"):
                payload = json.loads(user)
                entry = next(item for item in payload["transcript"] if item["role"] == "user")
                return json.dumps(
                    {
                        "episode": None,
                        "facts": [
                            {
                                "fact_type": "opinion",
                                "subject": "reader",
                                "epistemic_type": "reported",
                                "content": "读者觉得华筝很可惜",
                                "importance": 0.7,
                                "confidence": 0.8,
                                "evidence": [{"event_seq": entry["event_seq"], "quote": "我觉得华筝很可惜"}],
                            }
                        ],
                        "prospective": [],
                    },
                    ensure_ascii=False,
                )
            return "{}"

    with tempfile.TemporaryDirectory(prefix="bookfriend-memory-listener-") as tmp:
        settings = local_settings(Path(tmp))
        config = MemoryConfig(enabled=True, pg_dsn="test", embedding_dim=4, reflection_min_facts=8)
        store = InMemoryMemoryStore()
        memory_runtime = MemoryRuntime(
            config,
            store=store,
            embedder=FakeEmbedder(4),
            chat_client=DynamicChat(),
        )
        feature = build_memory_feature(settings, config=config, runtime=memory_runtime)
        runtime, _adapter = make_runtime(
            Path(tmp), [text_script("好的")], domains=feature.domains
        )
        app = create_app(runtime, features=(feature,))
        with TestClient(app, base_url="http://127.0.0.1:8000"):
            session_id = runtime.create_session(metadata={"bookId": "book-1"})["id"]
            runtime.submit(session_id, "我觉得华筝很可惜")
            deadline = time.time() + 5.0
            items = []
            while time.time() < deadline:
                view = runtime.get_session(session_id)
                items = store.list_items(
                    MemoryFilter(
                        scope_kinds=("global", "book", "session"),
                        statuses=("active", "confirmed", "pending"),
                    )
                )
                if view["status"] == "idle" and items:
                    break
                time.sleep(0.05)
        assert items and items[0].kind == "fact"
        context_session = Session(
            SessionHeader(id="next-session", created_at=0, metadata={"bookId": "book-1"})
        )
        context_session.append("turn/start", {"turn": 1})
        context_session.append("user/message", text_message("user", "华筝后来怎么样"))
        domain = feature.domains[0]
        context = SimpleNamespace(
            session=context_session,
            turn=1,
            step=1,
            tools=(),
            variables={},
        )
        rendered = domain.prompt_contexts[0].text(context)
        assert "读者觉得华筝很可惜" in rendered


def test_pipeline_extracts_affect_and_summarizes_episodes() -> None:
    session, user_seq = _session_with_turn()
    extraction = json.dumps(
        {
            "episode": {
                "title": "聊华筝",
                "summary": "读者聊郭靖与华筝的感情线",
                "evidence": [{"event_seq": user_seq, "quote": "我觉得华筝很可惜"}],
            },
            "facts": [],
            "prospective": [],
            "affect": {
                "summary": "读者谈华筝时语气惋惜",
                "valence": -0.3,
                "arousal": 0.4,
                "evidence": [{"event_seq": user_seq, "quote": "我觉得华筝很可惜"}],
            },
        },
        ensure_ascii=False,
    )

    def responder(purpose: str, user: str) -> str:
        if purpose.startswith("memory_extract"):
            return extraction
        if purpose == "memory_summary":
            return json.dumps(
                {"summary": "读者聊了郭靖与华筝的感情线，语气惋惜", "importance": 0.5, "confidence": 0.6},
                ensure_ascii=False,
            )
        return "{}"

    config = MemoryConfig(
        enabled=True,
        pg_dsn="test",
        embedding_dim=4,
        reflection_min_facts=8,
        summary_min_episodes=1,
    )
    store = InMemoryMemoryStore()
    pipeline = MemoryPipeline(config, store, FakeChat(responder), embedder=FakeEmbedder(4))
    pipeline.set_session_source(lambda _sid: (dict(session.header.metadata), list(session.events)))
    pipeline.scan_session("sess-1")
    pipeline.process_jobs(limit=20)
    items = store.list_items(
        MemoryFilter(scope_kinds=("book",), book_id="book-1", statuses=("active", "confirmed", "pending"))
    )
    by_kind = {item.kind: item for item in items}
    assert "affect" in by_kind and by_kind["affect"].valence == -0.3
    assert "summary" in by_kind
    summary = by_kind["summary"]
    assert summary.details["covers_episode_ids"] == [by_kind["episode"].id]
    assert any(link.relation == "part_of" for link in store.list_links(summary.id))
    assert store.get_embedding(summary.id, config.embedding_model) is not None
    assert all(job.status == "done" for job in store.list_jobs())


def test_pipeline_promotes_confirmed_reflection_and_backfills_embedding() -> None:
    now = time.time()
    store = InMemoryMemoryStore(clock=lambda: now)
    config = MemoryConfig(enabled=True, pg_dsn="test", embedding_dim=4)
    chat = FakeChat(lambda _purpose, _user: '{"decision":"new"}')
    pipeline = MemoryPipeline(config, store, chat, embedder=FakeEmbedder(4))
    reflection = MemoryItem(
        id="r1",
        kind="reflection",
        scope_kind="book",
        book_id="book-1",
        origin_session_id="sess-1",
        subject="reader",
        content="读者聊人物感情时更看重共情",
        status="confirmed",
        source_type="session_user",
        epistemic_type="inferred",
        importance=0.7,
        confidence=0.7,
        support_score=1.6,
        evidence_count=2,
        created_at=now,
        updated_at=now,
        event_time=now,
        content_hash="reflection-hash",
        search_text="读者聊人物感情时更看重共情",
    )
    store.create_item(
        reflection,
        evidence=[
            EvidenceRecord(
                memory_id="r1",
                source_type="session_user",
                stance="support",
                session_id="sess-1",
                event_seq=1,
                speaker_role="user",
                observed_at=now,
                weight=0.8,
            ),
            EvidenceRecord(
                memory_id="r1",
                source_type="session_user",
                stance="support",
                session_id="sess-2",
                event_seq=2,
                speaker_role="user",
                observed_at=now,
                weight=0.8,
            ),
        ],
    )
    store.enqueue_job("promote_reflection", {"memory_id": "r1"}, idempotency_key="promote-r1")
    store.enqueue_job("backfill_embeddings", {}, idempotency_key="backfill-test")
    pipeline.process_jobs(limit=10)
    items = store.list_items(
        MemoryFilter(scope_kinds=("book",), book_id="book-1", statuses=("active", "confirmed"))
    )
    promoted = next(item for item in items if item.kind == "procedure")
    assert promoted.status == "confirmed"
    assert promoted.details["source_reflection_id"] == "r1"
    assert store.get_item("r1").details["promoted_to"] == promoted.id
    assert any(link.relation == "derived_from" for link in store.list_links(promoted.id))
    assert store.get_embedding(promoted.id, config.embedding_model) is not None


def test_pipeline_decay_archives_old_low_evidence_but_not_stable() -> None:
    now = 10_000_000.0
    store = InMemoryMemoryStore(clock=lambda: now)
    config = MemoryConfig(
        enabled=True,
        pg_dsn="test",
        embedding_dim=4,
        decay_archive_min_age_days=1.0,
        decay_archive_net_threshold=0.7,
    )
    pipeline = MemoryPipeline(config, store, FakeChat(lambda _p, _u: "{}"), embedder=FakeEmbedder(4))
    old = now - 10 * 86400.0
    fact = MemoryItem(
        id="old-fact",
        kind="fact",
        fact_type="opinion",
        scope_kind="book",
        book_id="book-1",
        subject="reader",
        content="读者很久以前说过一句看法",
        status="active",
        source_type="session_user",
        epistemic_type="reported",
        importance=0.5,
        confidence=0.5,
        created_at=old,
        updated_at=old,
        content_hash="old-fact-hash",
        search_text="读者很久以前说过一句看法",
    )
    persona = MemoryItem(
        id="persona-1",
        kind="persona",
        scope_kind="global",
        subject="companion",
        content="书友说话直接而温和",
        status="confirmed",
        source_type="system_rule",
        epistemic_type="evaluative",
        importance=0.8,
        confidence=0.8,
        created_at=old,
        updated_at=old,
        content_hash="persona-hash",
        search_text="书友说话直接而温和",
    )
    store.create_item(
        fact,
        evidence=[EvidenceRecord(memory_id="old-fact", source_type="session_user", observed_at=old, weight=0.8)],
    )
    store.create_item(persona)
    store.enqueue_job("decay_scan", {}, idempotency_key="decay-test")
    pipeline.process_jobs(limit=5)
    assert store.get_item("old-fact").status == "archived"
    assert store.get_item("persona-1").status == "confirmed"


def test_pipeline_session_cleanup_purges_only_session_evidence() -> None:
    now = time.time()
    store = InMemoryMemoryStore(clock=lambda: now)
    config = MemoryConfig(enabled=True, pg_dsn="test", embedding_dim=4)
    pipeline = MemoryPipeline(config, store, FakeChat(lambda _p, _u: "{}"), embedder=FakeEmbedder(4))
    only = MemoryItem(
        id="only-session",
        kind="fact",
        fact_type="opinion",
        scope_kind="book",
        book_id="book-1",
        origin_session_id="sess-1",
        subject="reader",
        content="只属于会话一的记忆",
        status="active",
        source_type="session_user",
        epistemic_type="reported",
        created_at=now,
        updated_at=now,
        content_hash="only-session-hash",
        search_text="只属于会话一的记忆",
    )
    shared = MemoryItem(
        id="shared-session",
        kind="fact",
        fact_type="opinion",
        scope_kind="book",
        book_id="book-1",
        origin_session_id="sess-1",
        subject="reader",
        content="跨会话共享的记忆",
        status="active",
        source_type="session_user",
        epistemic_type="reported",
        created_at=now,
        updated_at=now,
        content_hash="shared-session-hash",
        search_text="跨会话共享的记忆",
    )
    store.create_item(
        only,
        evidence=[EvidenceRecord(memory_id="only-session", source_type="session_user", session_id="sess-1", observed_at=now, weight=0.8)],
    )
    store.upsert_embedding("only-session", config.embedding_model, 4, [0.1, 0.2, 0.3, 0.4], "only-session-hash")
    store.create_item(
        shared,
        evidence=[
            EvidenceRecord(memory_id="shared-session", source_type="session_user", session_id="sess-1", observed_at=now, weight=0.8),
            EvidenceRecord(memory_id="shared-session", source_type="session_user", session_id="sess-2", observed_at=now, weight=0.8),
        ],
    )
    store.enqueue_job("session_cleanup", {"session_id": "sess-1"}, idempotency_key="cleanup-sess-1")
    pipeline.process_jobs(limit=5)
    purged = store.get_item("only-session")
    assert purged.status == "purged" and purged.content == "[已删除]"
    assert store.get_embedding("only-session", config.embedding_model) is None
    kept = store.get_item("shared-session")
    assert kept.status == "active"
    assert kept.evidence_count == 1
    assert [row.session_id for row in store.list_evidence("shared-session")] == ["sess-2"]


def test_manual_stable_memory_seed_is_protected() -> None:
    store = InMemoryMemoryStore()
    config = MemoryConfig(enabled=True, pg_dsn="test", embedding_dim=4)
    runtime = MemoryRuntime(config, store=store, embedder=FakeEmbedder(4), chat_client=FakeChat(lambda _p, _u: "{}"))
    item = runtime.service.create_manual_item(
        kind="persona",
        scope_kind="global",
        content="书友说话直接、温和，不端着",
        title="书友人设",
    )
    assert item.status == "confirmed"
    assert item.details.get("protected") is True
    assert item.evidence_count == 1
    assert item.source_type == "system_rule"
    assert any(job.job_type == "embed_item" for job in store.list_jobs())


def test_reflection_promotion_merge_supersede_contradict_ignore_and_protected() -> None:
    now = time.time()

    def run_case(action: str, *, protected: bool = False):
        store = InMemoryMemoryStore(clock=lambda: now)
        config = MemoryConfig(enabled=True, pg_dsn="test", embedding_dim=4)
        def responder(_purpose, _user):
            return json.dumps(
                {"decision": action, "target_id": "existing-procedure", "merged_content": "合并后的规则"},
                ensure_ascii=False,
            )

        pipeline = MemoryPipeline(config, store, FakeChat(responder), embedder=FakeEmbedder(4))
        existing = MemoryItem(
            id="existing-procedure",
            kind="procedure",
            scope_kind="book",
            book_id="book-1",
            subject="reader",
            content="原来的相处规则",
            status="confirmed",
            source_type="system_rule",
            epistemic_type="evaluative",
            importance=0.7,
            confidence=0.7,
            created_at=now,
            updated_at=now,
            content_hash="existing-procedure-hash",
            search_text="原来的相处规则",
            details={"protected": protected},
        )
        store.create_item(existing)
        reflection = MemoryItem(
            id="refl-1",
            kind="reflection",
            scope_kind="book",
            book_id="book-1",
            origin_session_id="sess-1",
            subject="reader",
            content="读者聊人物时喜欢先谈感受",
            status="confirmed",
            source_type="session_user",
            epistemic_type="inferred",
            importance=0.7,
            confidence=0.7,
            support_score=1.6,
            evidence_count=2,
            created_at=now,
            updated_at=now,
            event_time=now,
            content_hash="refl-1-hash",
            search_text="读者聊人物时喜欢先谈感受",
        )
        store.create_item(
            reflection,
            evidence=[
                EvidenceRecord(memory_id="refl-1", source_type="session_user", stance="support", session_id="sess-1", event_seq=1, observed_at=now, weight=0.8),
                EvidenceRecord(memory_id="refl-1", source_type="session_user", stance="support", session_id="sess-2", event_seq=2, observed_at=now, weight=0.8),
            ],
        )
        store.enqueue_job("promote_reflection", {"memory_id": "refl-1"}, idempotency_key="promote-refl-1")
        pipeline.process_jobs(limit=10)
        return store

    merged = run_case("merge")
    existing = merged.get_item("existing-procedure")
    assert existing.status == "confirmed"
    assert existing.content == "合并后的规则"
    assert merged.get_item("refl-1").details["promoted_to"] == "existing-procedure"
    assert any(link.relation == "derived_from" for link in merged.list_links("existing-procedure"))

    superseded = run_case("supersede")
    assert superseded.get_item("existing-procedure").status == "superseded"
    procedures = superseded.list_items(
        MemoryFilter(scope_kinds=("book",), book_id="book-1", kinds=("procedure",), statuses=("confirmed",))
    )
    assert len(procedures) == 1
    assert procedures[0].supersedes_id == "existing-procedure"
    assert superseded.get_item("refl-1").details["promoted_to"] == procedures[0].id

    contradicted = run_case("contradict")
    assert contradicted.get_item("existing-procedure").status == "confirmed"
    procedures = contradicted.list_items(
        MemoryFilter(scope_kinds=("book",), book_id="book-1", kinds=("procedure",), statuses=("confirmed",))
    )
    new_items = [item for item in procedures if item.id != "existing-procedure"]
    assert len(new_items) == 1
    assert any(link.relation == "contradicts" for link in contradicted.list_links(new_items[0].id))

    ignored = run_case("ignore")
    assert ignored.get_item("refl-1").details["promoted_to"] == "ignored"
    assert ignored.list_items(
        MemoryFilter(scope_kinds=("book",), book_id="book-1", kinds=("procedure",), statuses=("confirmed",))
    ) == [ignored.get_item("existing-procedure")]

    protected = run_case("merge", protected=True)
    original = protected.get_item("existing-procedure")
    assert original.status == "confirmed" and original.content == "原来的相处规则"
    procedures = protected.list_items(
        MemoryFilter(scope_kinds=("book",), book_id="book-1", kinds=("procedure",), statuses=("confirmed",))
    )
    assert len(procedures) == 2


def test_event_replay_stale_lease_and_dead_embed_retry() -> None:
    now = {"value": 1000.0}

    def clock() -> float:
        return now["value"]

    store = InMemoryMemoryStore(clock=clock)
    config = MemoryConfig(enabled=True, pg_dsn="test", embedding_dim=4)
    service = MemoryService(store, policy=RetrievalPolicy(), clock=clock, embedding_dim=4)
    item = MemoryItem(
        id="replay-1",
        kind="fact",
        fact_type="opinion",
        scope_kind="book",
        book_id="book-1",
        subject="reader",
        content="初始内容",
        status="active",
        source_type="session_user",
        epistemic_type="reported",
        created_at=now["value"],
        updated_at=now["value"],
        content_hash="replay-hash-1",
        search_text="初始内容",
    )
    store.create_item(item)
    service.patch_item("replay-1", {"content": "修改后的内容"})
    replayed = service.replay_item("replay-1")
    assert replayed is not None
    assert replayed.content == "修改后的内容"
    service.archive_item("replay-1")
    replayed = service.replay_item("replay-1")
    assert replayed is not None and replayed.status == "archived"

    job, created = store.enqueue_job("embed_item", {"x": 1}, idempotency_key="lease-job")
    assert created
    first = store.claim_job("worker-a", lease_seconds=10)
    assert first is not None and first.id == job.id and first.attempts == 1
    assert store.claim_job("worker-b", lease_seconds=10) is None
    now["value"] += 20
    second = store.claim_job("worker-b", lease_seconds=10)
    assert second is not None and second.id == job.id and second.attempts == 2
    store.complete_job(job.id)

    item2 = MemoryItem(
        id="embed-retry-1",
        kind="fact",
        fact_type="opinion",
        scope_kind="book",
        book_id="book-1",
        subject="reader",
        content="需要重新嵌入的记忆",
        status="active",
        source_type="session_user",
        epistemic_type="reported",
        created_at=now["value"],
        updated_at=now["value"],
        content_hash="embed-retry-hash",
        search_text="需要重新嵌入的记忆",
    )
    store.create_item(item2)
    dead_job, created = store.enqueue_job(
        "embed_item",
        {"memory_id": item2.id, "content_hash": item2.content_hash},
        idempotency_key=f"embed:{item2.id}:{item2.content_hash}",
        max_attempts=1,
    )
    assert created
    claimed = store.claim_job("worker-a", lease_seconds=10)
    assert claimed is not None and claimed.id == dead_job.id
    store.fail_job(dead_job.id, "embedding down")
    assert store.list_jobs(status="dead")
    pipeline = MemoryPipeline(config, store, FakeChat(lambda _p, _u: "{}"), embedder=FakeEmbedder(4), clock=clock)
    store.enqueue_job("backfill_embeddings", {}, idempotency_key="backfill-dead-test")
    pipeline.process_jobs(limit=10)
    assert store.get_embedding(item2.id, config.embedding_model) is not None
    assert store.list_jobs(status="dead") == []


def test_parsing_extracts_json_from_fenced_and_clean_text() -> None:
    assert extract_json_object('{"a": 1}') == {"a": 1}
    assert extract_json_object('前缀\n```json\n{"a": [1, 2]}\n```\n后缀') == {"a": [1, 2]}
    assert extract_json_object("not json") is None


def _item(
    memory_id: str,
    content: str,
    *,
    kind: str = "fact",
    status: str = "active",
    scope_kind: str = "book",
    book_id: str | None = "book-1",
    subject: str = "reader",
    fact_type: str | None = "opinion",
    importance: float = 0.6,
    updated_at: float = 1000.0,
) -> MemoryItem:
    return MemoryItem(
        id=memory_id,
        kind=kind,
        fact_type=fact_type if kind == "fact" else None,
        scope_kind=scope_kind,
        book_id=book_id,
        subject=subject,
        content=content,
        status=status,
        source_type="session_user",
        epistemic_type="reported",
        importance=importance,
        confidence=0.7,
        created_at=updated_at,
        updated_at=updated_at,
        event_time=updated_at,
        content_hash=content_hash_for(
            kind=kind,
            scope_kind=scope_kind,
            book_id=book_id,
            subject=subject,
            fact_type=fact_type if kind == "fact" else None,
            content=content,
        ),
        search_text=content.lower(),
    )


def test_context_cooldown_cache_ttl_stable_extras_and_zero_passive() -> None:
    clock = {"now": 1000.0}
    store = InMemoryMemoryStore(clock=lambda: clock["now"])
    persona = _item(
        "persona-1",
        "书友说话直接而温和",
        kind="persona",
        status="confirmed",
        scope_kind="global",
        book_id=None,
        subject="companion",
        importance=0.9,
    )
    active = _item("active-1", "读者上次说华筝很可惜", updated_at=1000.0)
    confirmed = _item(
        "confirmed-1",
        "读者确认过华筝让人惋惜",
        status="confirmed",
        importance=0.95,
        updated_at=1000.0,
    )
    store.create_item(persona)
    store.create_item(active)
    store.create_item(confirmed)
    policy = RetrievalPolicy(
        passive_limit=1,
        passive_cooldown_turns=2,
        stable_extra_limit=1,
        context_cache_ttl_s=10.0,
    )
    service = MemoryService(store, policy=policy, clock=lambda: clock["now"])
    first = service.context_for_turn(
        session_id="sess-1", book_id="book-1", query_text="华筝", cache_key="1"
    )
    assert "读者上次说华筝很可惜" in first
    assert "读者确认过华筝让人惋惜" in first
    assert "书友说话直接而温和" in first
    clock["now"] += 1
    second = service.context_for_turn(
        session_id="sess-1", book_id="book-1", query_text="华筝", cache_key="2"
    )
    assert "读者上次说华筝很可惜" not in second
    assert "读者确认过华筝让人惋惜" in second
    clock["now"] += 1
    third = service.context_for_turn(
        session_id="sess-1", book_id="book-1", query_text="华筝", cache_key="3"
    )
    assert "读者上次说华筝很可惜" in third

    limited = MemoryService(
        store,
        policy=RetrievalPolicy(passive_limit=0, stable_extra_limit=0),
        clock=lambda: clock["now"],
    )
    limited_context = limited.context_for_turn(
        session_id="sess-2", book_id="book-1", query_text="华筝", cache_key="1"
    )
    assert "书友说话直接而温和" in limited_context
    assert "读者上次说华筝很可惜" not in limited_context
    assert limited.recall(
        RecallQuery(query="华筝", scope_kinds=("global", "book"), book_id="book-1", limit=0)
    ).hits == []

    # Updated stable content is visible after the context cache TTL expires.
    service.clear_cache()
    cached = service.context_for_turn(
        session_id="sess-3", book_id="book-1", query_text="华筝", cache_key="1"
    )
    assert "读者确认过华筝让人惋惜" in cached
    changed = store.get_item("confirmed-1")
    changed.content = "更新后的确认记忆"
    store.save_item(changed)
    same = service.context_for_turn(
        session_id="sess-3", book_id="book-1", query_text="华筝", cache_key="1"
    )
    assert "读者确认过华筝让人惋惜" in same
    clock["now"] += 11
    refreshed = service.context_for_turn(
        session_id="sess-3", book_id="book-1", query_text="华筝", cache_key="1"
    )
    assert "更新后的确认记忆" in refreshed


def test_memory_management_api_pin_purge_revisions_pagination_and_status() -> None:
    now = time.time()
    store = InMemoryMemoryStore(clock=lambda: now)
    config = MemoryConfig(enabled=True, pg_dsn="test", embedding_dim=4)
    memory_runtime = MemoryRuntime(
        config,
        store=store,
        embedder=FakeEmbedder(4),
        chat_client=FakeChat(lambda _p, _u: "{}"),
        clock=lambda: now,
    )
    store.create_item(
        _item("m1", "读者认为华筝很可惜", updated_at=now),
        evidence=[EvidenceRecord(memory_id="m1", source_type="session_user", session_id="s1", observed_at=now, weight=0.8)],
    )
    store.upsert_embedding("m1", "bge-base-zh-v1.5", 4, [0.1, 0.2, 0.3, 0.4], store.get_item("m1").content_hash)
    store.create_item(_item("m2", "读者喜欢先聊感受", updated_at=now - 100.0))
    feature = build_memory_feature(
        local_settings(Path(tempfile.mkdtemp())),
        config=config,
        runtime=memory_runtime,
    )
    with tempfile.TemporaryDirectory(prefix="bookfriend-memory-api2-") as tmp:
        runtime, _adapter = make_runtime(Path(tmp), domains=feature.domains)
        app = create_app(runtime, features=(feature,))
        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            status = client.get("/api/memory/status")
            assert status.status_code == 200
            body = status.json()
            assert body["schema"]["ok"] is True
            assert "vector" in body and "rerank" in body
            assert body["recentErrors"] == []

            page = client.get("/api/memory/items", params={"limit": 1})
            assert page.status_code == 200
            assert [item["id"] for item in page.json()["items"]] == ["m1"]
            next_before = page.json()["nextBefore"]
            assert next_before
            second = client.get("/api/memory/items", params={"limit": 1, "before": next_before})
            assert second.status_code == 200
            assert [item["id"] for item in second.json()["items"]] == ["m2"]

            pinned = client.post("/api/memory/items/m1/pin")
            assert pinned.status_code == 200
            assert pinned.json()["item"]["details"]["pinned"] is True
            unpinned = client.post("/api/memory/items/m1/unpin")
            assert unpinned.status_code == 200
            assert "pinned" not in unpinned.json()["item"]["details"]

            patched = client.patch("/api/memory/items/m1", json={"content": "读者修改后的记忆"})
            assert patched.status_code == 200
            revisions = client.get("/api/memory/items/m1/revisions")
            assert revisions.status_code == 200
            assert len(revisions.json()["revisions"]) >= 1
            assert (
                revisions.json()["revisions"][-1]["after"]["content"]
                == "读者修改后的记忆"
            )

            purged = client.post("/api/memory/items/m1/purge")
            assert purged.status_code == 200
            assert purged.json()["item"]["status"] == "purged"
            assert purged.json()["item"]["content"] == "[已删除]"
            assert store.get_embedding("m1", "bge-base-zh-v1.5") is None
            assert all(
                row.excerpt is None for row in store.list_evidence("m1")
            )


def test_reflection_absorption_and_promotion_gate() -> None:
    now = 5000.0
    store = InMemoryMemoryStore(clock=lambda: now)
    config = MemoryConfig(
        enabled=True, pg_dsn="test", embedding_dim=4, reflection_min_facts=2
    )

    def responder(purpose: str, user: str) -> str:
        if purpose == "memory_reflect":
            payload = json.loads(user)
            ids = [fact["id"] for fact in payload["facts"][:2]]
            return json.dumps(
                {
                    "reflections": [
                        {
                            "content": "读者聊人物时关注处境",
                            "based_on": ids,
                            "importance": 0.7,
                            "confidence": 0.7,
                        }
                    ]
                },
                ensure_ascii=False,
            )
        return json.dumps({"decision": "new"})

    pipeline = MemoryPipeline(
        config,
        store,
        FakeChat(responder),
        embedder=FakeEmbedder(4),
        clock=lambda: now,
    )
    for index, content in enumerate(("读者觉得华筝很可惜", "读者聊人物会想到处境"), start=1):
        item = _item(f"f{index}", content, updated_at=now)
        store.create_item(
            item,
            evidence=[
                EvidenceRecord(
                    memory_id=item.id,
                    source_type="session_user",
                    session_id="sess-shared",
                    event_seq=index,
                    observed_at=now,
                    weight=0.8,
                )
            ],
        )
    store.enqueue_job(
        "reflect_batch",
        {"scope_kind": "book", "book_id": "book-1", "scope_key": "book:book-1"},
        idempotency_key="reflect-absorb",
    )
    pipeline.process_jobs(limit=10)
    reflections = store.list_items(
        MemoryFilter(
            scope_kinds=("book",),
            book_id="book-1",
            kinds=("reflection",),
            statuses=("pending", "active", "confirmed"),
        )
    )
    assert len(reflections) == 1
    reflection = reflections[0]
    for fact_id in ("f1", "f2"):
        fact = store.get_item(fact_id)
        assert fact is not None and fact.details.get("reflected_in") == reflection.id

    third = _item("f3", "读者继续聊华筝", updated_at=now)
    store.create_item(
        third,
        evidence=[
            EvidenceRecord(
                memory_id="f3",
                source_type="session_user",
                session_id="sess-3",
                event_seq=1,
                observed_at=now,
                weight=0.8,
            )
        ],
    )
    assert [fact.id for fact in pipeline._unabsorbed_facts(scope_kind="book", book_id="book-1", limit=10)] == ["f3"]

    # Confirming a single-session reflection is not enough to promote it.
    reflection.status = "confirmed"
    reflection.support_score = 0.8
    reflection.challenge_score = 0.0
    reflection.evidence_count = 1
    store.save_item(reflection)
    store.enqueue_job("promote_reflection", {"memory_id": reflection.id}, idempotency_key="promote-single")
    pipeline.process_jobs(limit=10)
    assert store.list_items(
        MemoryFilter(scope_kinds=("book",), book_id="book-1", kinds=("procedure",))
    ) == []
    assert store.get_item(reflection.id).details.get("promoted_to") is None

    # Independent support from two sessions + no unresolved challenge allows promotion.
    updated = store.get_item(reflection.id)
    updated.support_score = 1.6
    updated.challenge_score = 0.0
    updated.evidence_count = 2
    store.save_item(updated)
    store.create_item(
        _item("extra-evidence", "占位", updated_at=now),
    )  # keep scope populated
    store.append_evidence(
        EvidenceRecord(
            memory_id=reflection.id,
            source_type="session_user",
            session_id="sess-2",
            event_seq=2,
            observed_at=now,
            weight=0.8,
        )
    )
    store.enqueue_job("promote_reflection", {"memory_id": reflection.id}, idempotency_key="promote-two")
    pipeline.process_jobs(limit=10)
    procedures = store.list_items(
        MemoryFilter(scope_kinds=("book",), book_id="book-1", kinds=("procedure",))
    )
    assert len(procedures) == 1
    assert store.get_item(reflection.id).details["promoted_to"] == procedures[0].id


def test_merge_decision_job_and_transaction_rollback() -> None:
    now = 6000.0
    store = InMemoryMemoryStore(clock=lambda: now)
    config = MemoryConfig(enabled=True, pg_dsn="test", embedding_dim=4)
    existing = _item("existing", "读者聊人物时喜欢先谈感受", updated_at=now)
    store.create_item(
        existing,
        evidence=[
            EvidenceRecord(
                memory_id="existing",
                source_type="session_user",
                session_id="sess-1",
                event_seq=1,
                observed_at=now,
                weight=0.8,
            )
        ],
    )

    def responder(_purpose: str, _user: str) -> str:
        return json.dumps(
            {
                "decision": "merge",
                "target_id": "existing",
                "merged_content": "合并后的感受偏好",
            },
            ensure_ascii=False,
        )

    pipeline = MemoryPipeline(
        config,
        store,
        FakeChat(responder),
        embedder=FakeEmbedder(4),
        clock=lambda: now,
    )
    candidate = _item("candidate", "读者聊人物时更喜欢先谈感受", updated_at=now)
    evidence = [
        EvidenceRecord(
            memory_id="",
            source_type="session_user",
            session_id="sess-2",
            event_seq=2,
            observed_at=now,
            weight=0.8,
        )
    ]
    assert pipeline._persist_candidate(candidate, evidence) is None
    jobs = store.list_jobs()
    assert any(job.job_type == "merge_decision" for job in jobs)
    pipeline.process_jobs(limit=10)
    merged = store.get_item("existing")
    assert merged is not None
    assert merged.content == "合并后的感受偏好"
    assert merged.evidence_count == 2
    assert all(job.status == "done" for job in store.list_jobs())

    with pytest.raises(RuntimeError):
        with store.transaction():
            store.create_item(_item("rolled-back", "不应保留", updated_at=now))
            raise RuntimeError("boom")
    assert store.get_item("rolled-back") is None

