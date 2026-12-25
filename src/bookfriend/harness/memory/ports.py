from __future__ import annotations

from contextlib import AbstractContextManager
from typing import Any, Protocol, Sequence

from .types import (
    EvidenceRecord,
    MemoryEventRecord,
    MemoryFilter,
    MemoryItem,
    MemoryJob,
    MemoryLink,
    RevisionRecord,
)


class Clock(Protocol):
    def __call__(self) -> float: ...


class Embedder(Protocol):
    def embed(self, texts: Sequence[str], *, timeout: float | None = None) -> list[list[float]]: ...


class Reranker(Protocol):
    def rerank(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None = None,
        timeout: float | None = None,
    ) -> list[tuple[int, float]]: ...


class ChatClient(Protocol):
    def complete(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int,
        timeout: float,
        purpose: str,
    ) -> str: ...


class MemoryStore(Protocol):
    def transaction(self) -> AbstractContextManager[Any]: ...

    def schema_status(self) -> dict[str, Any]: ...

    def create_item(
        self,
        item: MemoryItem,
        *,
        evidence: Sequence[EvidenceRecord] = (),
        links: Sequence[MemoryLink] = (),
        event_type: str = "item.created",
        actor: str = "pipeline",
        event_payload: dict[str, Any] | None = None,
    ) -> MemoryItem: ...

    def get_item(self, memory_id: str) -> MemoryItem | None: ...

    def save_item(
        self,
        item: MemoryItem,
        *,
        before: MemoryItem | None = None,
        event_type: str = "item.updated",
        actor: str = "pipeline",
        event_payload: dict[str, Any] | None = None,
        revision_reason: str | None = None,
        evidence: Sequence[EvidenceRecord] = (),
        links: Sequence[MemoryLink] = (),
    ) -> MemoryItem: ...

    def list_items(self, filter: MemoryFilter, *, limit: int | None = None) -> list[MemoryItem]: ...

    def find_duplicate(self, item: MemoryItem) -> MemoryItem | None: ...

    def list_evidence(self, memory_id: str) -> list[EvidenceRecord]: ...

    def append_evidence(self, evidence: EvidenceRecord) -> EvidenceRecord: ...

    def list_links(self, memory_id: str) -> list[MemoryLink]: ...

    def add_link(self, link: MemoryLink) -> MemoryLink: ...

    def list_events(self, memory_id: str | None = None, *, limit: int = 100) -> list[MemoryEventRecord]: ...

    def list_revisions(self, memory_id: str) -> list[RevisionRecord]: ...

    def enqueue_job(
        self,
        job_type: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str | None = None,
        run_after: float | None = None,
        max_attempts: int = 3,
    ) -> tuple[MemoryJob, bool]: ...

    def claim_job(self, worker_id: str, *, lease_seconds: float) -> MemoryJob | None: ...

    def complete_job(self, job_id: str) -> None: ...

    def fail_job(self, job_id: str, error: str, *, retry_after: float | None = None) -> None: ...

    def list_jobs(self, *, status: str | None = None, limit: int = 100) -> list[MemoryJob]: ...

    def retry_job(self, job_id: str) -> MemoryJob | None: ...

    def search_lexical(
        self,
        query: str,
        filter: MemoryFilter,
        *,
        limit: int,
    ) -> list[tuple[MemoryItem, float]]: ...

    def search_vector(
        self,
        query_embedding: Sequence[float],
        filter: MemoryFilter,
        *,
        limit: int,
        model_key: str,
    ) -> list[tuple[MemoryItem, float]]: ...

    def upsert_embedding(
        self,
        memory_id: str,
        model_key: str,
        dimension: int,
        embedding: Sequence[float],
        content_hash: str,
    ) -> None: ...

    def get_embedding(self, memory_id: str, model_key: str) -> list[float] | None: ...

    def delete_embedding(self, memory_id: str) -> None: ...

    def memory_ids_for_session(self, session_id: str) -> list[str]: ...

    def delete_evidence_for_session(self, session_id: str) -> None: ...

    def clear_evidence_excerpts(self, memory_id: str) -> None: ...

    def mark_accessed(self, memory_ids: Sequence[str], now: float) -> None: ...

    def record_recall(
        self,
        *,
        session_id: str | None,
        trigger: str,
        query_hash: str,
        scope_summary: str,
        returned_ids: Sequence[str],
        latency_ms: int,
        vector_used: bool,
        rerank_used: bool,
        now: float,
    ) -> None: ...

    def status_counts(self) -> dict[str, Any]: ...

    def close(self) -> None: ...


__all__ = ["ChatClient", "Clock", "Embedder", "MemoryStore", "Reranker"]
