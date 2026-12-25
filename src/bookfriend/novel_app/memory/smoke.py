from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid

from ...harness.memory import (
    EvidenceRecord,
    MemoryFilter,
    MemoryItem,
    RecallQuery,
    content_hash_for,
)
from ...harness.memory.service import MemoryService
from ...harness.memory.types import RetrievalPolicy
from .config import MemoryConfig
from .migrate import apply_migrations, schema_status
from .pg_store import PostgresMemoryStore


def _cleanup(dsn: str, book_id: str, session_id: str) -> None:
    from .migrate import _psycopg

    psycopg, _dict_row = _psycopg()
    with psycopg.connect(dsn) as conn:
        conn.execute(
            """
            DELETE FROM memory_links WHERE from_id IN (
                SELECT id FROM memory_items WHERE book_id = %s OR origin_session_id = %s
            ) OR to_id IN (
                SELECT id FROM memory_items WHERE book_id = %s OR origin_session_id = %s
            )
            """,
            (book_id, session_id, book_id, session_id),
        )
        conn.execute(
            """
            DELETE FROM memory_embeddings WHERE memory_id IN (
                SELECT id FROM memory_items WHERE book_id = %s OR origin_session_id = %s
            )
            """,
            (book_id, session_id),
        )
        conn.execute(
            """
            DELETE FROM memory_evidence WHERE memory_id IN (
                SELECT id FROM memory_items WHERE book_id = %s OR origin_session_id = %s
            )
            """,
            (book_id, session_id),
        )
        conn.execute(
            """
            DELETE FROM memory_events WHERE memory_id IN (
                SELECT id FROM memory_items WHERE book_id = %s OR origin_session_id = %s
            )
            """,
            (book_id, session_id),
        )
        conn.execute(
            """
            DELETE FROM memory_revisions WHERE memory_id IN (
                SELECT id FROM memory_items WHERE book_id = %s OR origin_session_id = %s
            )
            """,
            (book_id, session_id),
        )
        conn.execute(
            "DELETE FROM memory_items WHERE book_id = %s OR origin_session_id = %s",
            (book_id, session_id),
        )
        conn.execute(
            "DELETE FROM memory_jobs WHERE payload->>'session_id' = %s OR payload->>'book_id' = %s",
            (session_id, book_id),
        )


def run_smoke(dsn: str) -> dict[str, object]:
    applied = apply_migrations(dsn)
    store = PostgresMemoryStore(dsn)
    now = time.time()
    run_id = uuid.uuid4().hex[:10]
    book_id = f"smoke-book-{run_id}"
    session_id = f"smoke-session-{run_id}"
    memory_id = str(uuid.uuid4())
    content = f"读者认为华筝很可惜 smoke {run_id}"
    item = MemoryItem(
        id=memory_id,
        kind="fact",
        fact_type="opinion",
        scope_kind="book",
        book_id=book_id,
        origin_session_id=session_id,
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
            book_id=book_id,
            subject="reader",
            fact_type="opinion",
            content=content,
        ),
        search_text=content.lower(),
    )
    result: dict[str, object] = {"applied": applied, "ok": False}
    try:
        store.create_item(
            item,
            evidence=[
                EvidenceRecord(
                    memory_id=memory_id,
                    source_type="session_user",
                    session_id=session_id,
                    event_seq=1,
                    speaker_role="user",
                    observed_at=now,
                    weight=0.8,
                )
            ],
        )
        service = MemoryService(
            store,
            policy=RetrievalPolicy(),
            clock=lambda: now,
            embedding_dim=768,
        )
        replayed = service.replay_item(memory_id)
        lexical = service.recall(
            RecallQuery(
                query="华筝",
                scope_kinds=("global", "book"),
                book_id=book_id,
                session_id=session_id,
                limit=5,
            )
        )
        store.upsert_embedding(memory_id, "bge-base-zh-v1.5", 768, [0.01] * 768, item.content_hash)
        vector = store.search_vector(
            [0.01] * 768,
            MemoryFilter(scope_kinds=("book",), book_id=book_id, kinds=("fact",)),
            limit=5,
            model_key="bge-base-zh-v1.5",
        )
        job, created = store.enqueue_job(
            "embed_item",
            {"memory_id": memory_id, "session_id": session_id, "book_id": book_id},
            idempotency_key=f"smoke-job-{run_id}",
            max_attempts=1,
        )
        claimed = store.claim_job("smoke-worker", lease_seconds=30)
        if claimed is not None:
            store.complete_job(claimed.id)
        result.update(
            {
                "ok": bool(
                    replayed is not None
                    and replayed.id == memory_id
                    and any(hit.item.id == memory_id for hit in lexical.hits)
                    and any(entry.id == memory_id for entry, _score in vector)
                    and created
                    and claimed is not None
                ),
                "memoryId": memory_id,
                "lexicalHits": len(lexical.hits),
                "vectorHits": len(vector),
                "replayedStatus": replayed.status if replayed else None,
                "jobCreated": created,
                "jobClaimed": claimed.id if claimed is not None else None,
                "replayMatch": replayed is not None and replayed.id == memory_id,
                "lexMatch": any(hit.item.id == memory_id for hit in lexical.hits),
                "vecMatch": any(entry.id == memory_id for entry, _score in vector),
                "schema": schema_status(dsn),
            }
        )
        return result
    finally:
        _cleanup(dsn, book_id, session_id)
        store.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a disposable PostgreSQL memory smoke check.")
    parser.add_argument("--dsn", default=os.environ.get("HARNESS_MEMORY_PG_DSN", ""))
    args = parser.parse_args(argv)
    dsn = str(args.dsn or "").strip()
    if not dsn:
        config = MemoryConfig.from_env()
        dsn = config.pg_dsn
    if not dsn:
        print("memory DSN is not configured", file=sys.stderr)
        return 2
    result = run_smoke(dsn)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
