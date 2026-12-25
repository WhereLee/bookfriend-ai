from __future__ import annotations

import os
import time
import uuid
from contextlib import contextmanager
from typing import Iterator

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg import conninfo  # noqa: E402

from bookfriend.harness.memory.kernel import build_search_text, content_hash_for  # noqa: E402
from bookfriend.harness.memory.service import MemoryService  # noqa: E402
from bookfriend.harness.memory.types import (  # noqa: E402
    EvidenceRecord,
    MemoryFilter,
    MemoryItem,
    RetrievalPolicy,
)
from bookfriend.novel_app.memory.backup import (  # noqa: E402
    export_memory_snapshot,
    restore_memory_snapshot,
)
from bookfriend.novel_app.memory.migrate import apply_migrations, schema_status  # noqa: E402
from bookfriend.novel_app.memory.pg_store import PostgresMemoryStore  # noqa: E402

TEST_DSN_ENV = "HARNESS_MEMORY_TEST_PG_DSN"


def _base_dsn() -> str:
    value = os.environ.get(TEST_DSN_ENV, "").strip()
    if not value:
        pytest.skip(f"{TEST_DSN_ENV} is not configured; skipping PostgreSQL integration tests")
    return value


@contextmanager
def _isolated_schema() -> Iterator[str]:
    base = _base_dsn()
    schema = f"memory_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(base) as conn:
        conn.execute(f'CREATE SCHEMA "{schema}"')
        conn.commit()
    test_dsn = conninfo.make_conninfo(
        base, options=f"-c search_path={schema},public"
    )
    try:
        yield test_dsn
    finally:
        with psycopg.connect(base) as conn:
            conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            conn.commit()


def _item(memory_id: str, content: str, *, now: float) -> MemoryItem:
    return MemoryItem(
        id=memory_id,
        kind="fact",
        fact_type="opinion",
        scope_kind="book",
        book_id="book-1",
        origin_session_id="sess-1",
        subject="reader",
        content=content,
        status="active",
        source_type="session_user",
        epistemic_type="reported",
        importance=0.7,
        confidence=0.8,
        created_at=now,
        updated_at=now,
        event_time=now,
        content_hash=content_hash_for(
            kind="fact",
            scope_kind="book",
            book_id="book-1",
            subject="reader",
            fact_type="opinion",
            content=content,
        ),
        search_text=build_search_text("", content, None, "opinion"),
    )


def test_postgres_store_migrations_crud_queries_and_transactions() -> None:
    now = time.time()
    identifier = str(uuid.uuid4())
    with _isolated_schema() as dsn:
        assert apply_migrations(dsn) == ["001_init"]
        assert apply_migrations(dsn) == []
        assert schema_status(dsn)["ok"] is True

        store = PostgresMemoryStore(dsn, clock=lambda: now)
        item = _item(identifier, "读者认为华筝很可惜", now=now)
        evidence = EvidenceRecord(
            memory_id=identifier,
            source_type="session_user",
            session_id="sess-1",
            event_seq=1,
            speaker_role="user",
            excerpt="我觉得华筝很可惜",
            observed_at=now,
            weight=0.8,
        )
        store.create_item(item, evidence=[evidence])
        loaded = store.get_item(identifier)
        assert loaded is not None and loaded.content == "读者认为华筝很可惜"
        assert store.list_evidence(identifier)[0].excerpt == "我觉得华筝很可惜"

        lexical = store.search_lexical(
            "华筝",
            MemoryFilter(
                scope_kinds=("book",),
                book_id="book-1",
                kinds=("fact",),
                statuses=("active", "confirmed"),
            ),
            limit=5,
        )
        assert [candidate.id for candidate, _score in lexical] == [identifier]

        vector = [0.01] * 768
        store.upsert_embedding(
            identifier, "bge-base-zh-v1.5", 768, vector, item.content_hash
        )
        vector_hits = store.search_vector(
            vector,
            MemoryFilter(
                scope_kinds=("book",),
                book_id="book-1",
                kinds=("fact",),
                statuses=("active", "confirmed"),
            ),
            limit=5,
            model_key="bge-base-zh-v1.5",
        )
        assert [candidate.id for candidate, _score in vector_hits] == [identifier]

        before = store.get_item(identifier)
        assert before is not None
        loaded.content = "读者修改后的记忆"
        loaded.content_hash = content_hash_for(
            kind="fact",
            scope_kind="book",
            book_id="book-1",
            subject="reader",
            fact_type="opinion",
            content=loaded.content,
        )
        store.save_item(
            loaded,
            before=before,
            event_type="item.updated",
            actor="user",
            revision_reason="manual edit",
        )
        assert store.list_revisions(identifier)[-1].after["content"] == "读者修改后的记忆"
        assert store.list_events(identifier, limit=10)[-1].payload["item"]["content"] == "读者修改后的记忆"

        service = MemoryService(store, policy=RetrievalPolicy(), clock=lambda: now)
        confirmed = service.feedback(identifier, "confirm", note="确实")
        assert confirmed.status == "confirmed"
        assert store.get_item(identifier).status == "confirmed"
        assert len(store.list_evidence(identifier)) == 2
        latest_revision = store.list_revisions(identifier)[-1]
        assert latest_revision.before["content"] == "读者修改后的记忆"
        assert latest_revision.after["status"] == "confirmed"

        rolled_back = _item(str(uuid.uuid4()), "事务回滚", now=now)
        with pytest.raises(RuntimeError):
            with store.transaction():
                store.create_item(rolled_back)
                raise RuntimeError("rollback")
        assert store.get_item(rolled_back.id) is None

        with store.transaction():
            store.create_item(_item(str(uuid.uuid4()), "事务提交", now=now))
        assert any(
            candidate.content == "事务提交"
            for candidate in store.list_items(
                MemoryFilter(
                    scope_kinds=("book",),
                    book_id="book-1",
                    statuses=("active", "confirmed"),
                )
            )
        )
        store.close()


def test_postgres_jobs_cleanup_and_backup_roundtrip() -> None:
    now = 1000.0
    identifier = str(uuid.uuid4())
    with _isolated_schema() as dsn:
        apply_migrations(dsn)
        store = PostgresMemoryStore(dsn, clock=lambda: now)
        item = _item(identifier, "可备份的记忆", now=now)
        store.create_item(
            item,
            evidence=[
                EvidenceRecord(
                    memory_id=identifier,
                    source_type="session_user",
                    session_id="sess-1",
                    event_seq=1,
                    excerpt="敏感摘录",
                    observed_at=now,
                    weight=0.8,
                )
            ],
        )
        store.clear_evidence_excerpts(identifier)
        assert store.list_evidence(identifier)[0].excerpt is None

        job, created = store.enqueue_job(
            "embed_item",
            {"memory_id": identifier},
            idempotency_key="pg-test-job",
            max_attempts=2,
        )
        assert created
        first = store.claim_job("worker-a", lease_seconds=5.0)
        assert first is not None and first.id == job.id and first.attempts == 1
        assert store.claim_job("worker-b", lease_seconds=5.0) is None
        store.fail_job(job.id, "first failure", retry_after=0.0)
        second = store.claim_job("worker-b", lease_seconds=5.0)
        assert second is not None and second.id == job.id and second.attempts == 2
        store.fail_job(job.id, "second failure")
        dead = store.list_jobs(status="dead")
        assert [entry.id for entry in dead] == [job.id]
        retried = store.retry_job(job.id)
        assert retried is not None and retried.status == "queued" and retried.attempts == 0

        snapshot = export_memory_snapshot(dsn)
        assert any(row["id"] == identifier for row in snapshot["tables"]["memory_items"])
        counts = restore_memory_snapshot(dsn, snapshot, replace=True)
        assert counts["memory_items"] == 1
        restored = store.get_item(identifier)
        assert restored is not None and restored.content == "可备份的记忆"
        assert store.list_evidence(identifier)
        store.close()
