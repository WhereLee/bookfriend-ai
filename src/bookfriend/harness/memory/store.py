from __future__ import annotations

import copy
import math
import re
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Sequence

from .kernel import normalise_text
from .types import (
    EvidenceRecord,
    MemoryEventRecord,
    MemoryFilter,
    MemoryItem,
    MemoryJob,
    MemoryLink,
    RevisionRecord,
)

_CJK = r"\u3400-\u4dbf\u4e00-\u9fff"
_TOKEN_RE = re.compile(rf"[A-Za-z0-9_]+|[{_CJK}]")


def _tokens(text: str) -> set[str]:
    raw = _TOKEN_RE.findall((text or "").lower())
    tokens: set[str] = set()
    for token in raw:
        if len(token) == 1 and re.match(rf"[{_CJK}]", token):
            continue
        tokens.add(token)
    cjk_runs = re.findall(rf"[{_CJK}]+", (text or "").lower())
    for run in cjk_runs:
        if len(run) == 1:
            tokens.add(run)
        for index in range(len(run) - 1):
            tokens.add(run[index : index + 2])
    return tokens


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(float(a) * float(b) for a, b in zip(left, right))
    norm_left = math.sqrt(sum(float(a) * float(a) for a in left))
    norm_right = math.sqrt(sum(float(b) * float(b) for b in right))
    if norm_left <= 0 or norm_right <= 0:
        return 0.0
    return dot / (norm_left * norm_right)


def _matches(item: MemoryItem, filter: MemoryFilter) -> bool:
    if item.kind == "__never__":
        return False
    if filter.scope_kinds:
        allowed = False
        for scope in filter.scope_kinds:
            if scope == "global" and item.scope_kind == "global":
                allowed = True
            elif scope == "book" and item.scope_kind == "book":
                if filter.book_id is None or item.book_id == filter.book_id:
                    allowed = True
            elif scope == "session" and item.scope_kind == "session":
                if filter.session_id is None or item.origin_session_id == filter.session_id:
                    allowed = True
        if not allowed:
            return False
    if filter.kinds and item.kind not in filter.kinds:
        return False
    if filter.statuses and item.status not in filter.statuses:
        return False
    if filter.subject is not None and item.subject != filter.subject:
        return False
    if filter.exclude_ids and item.id in set(filter.exclude_ids):
        return False
    if filter.exclude_origin_session_id and item.origin_session_id == filter.exclude_origin_session_id:
        return False
    if filter.origin_session_id is not None and item.origin_session_id != filter.origin_session_id:
        return False
    stamp = item.event_time if item.event_time is not None else item.created_at
    if filter.time_from is not None and (stamp is None or stamp < filter.time_from):
        return False
    if filter.time_to is not None and (stamp is None or stamp > filter.time_to):
        return False
    if filter.updated_before is not None:
        updated = item.updated_at or item.created_at
        if updated is None or updated >= filter.updated_before:
            return False
    return True


class InMemoryMemoryStore:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.time,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        self._clock = clock
        self._id = id_factory or (lambda: str(uuid.uuid4()))
        self._lock = threading.RLock()
        self._items: dict[str, MemoryItem] = {}
        self._evidence: dict[str, list[EvidenceRecord]] = {}
        self._links: list[MemoryLink] = []
        self._events: list[MemoryEventRecord] = []
        self._revisions: list[RevisionRecord] = []
        self._jobs: dict[str, MemoryJob] = {}
        self._job_keys: dict[str, str] = {}
        self._embeddings: dict[tuple[str, str], tuple[list[float], str]] = {}
        self._recall_logs: list[dict[str, Any]] = []
        self._tx_depth = 0

    def _now(self) -> float:
        return float(self._clock())

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            if self._tx_depth > 0:
                self._tx_depth += 1
                try:
                    yield
                finally:
                    self._tx_depth -= 1
                return
            snapshot = (
                copy.deepcopy(self._items),
                copy.deepcopy(self._evidence),
                copy.deepcopy(self._links),
                copy.deepcopy(self._events),
                copy.deepcopy(self._revisions),
                copy.deepcopy(self._jobs),
                copy.deepcopy(self._job_keys),
                copy.deepcopy(self._embeddings),
                copy.deepcopy(self._recall_logs),
            )
            self._tx_depth = 1
            try:
                yield
            except BaseException:
                (
                    self._items,
                    self._evidence,
                    self._links,
                    self._events,
                    self._revisions,
                    self._jobs,
                    self._job_keys,
                    self._embeddings,
                    self._recall_logs,
                ) = snapshot
                raise
            finally:
                self._tx_depth = 0

    def schema_status(self) -> dict[str, Any]:
        return {"ok": True, "meta": {"schema_version": "memory", "driver": "in-memory"}}

    def _event(
        self,
        *,
        event_type: str,
        payload: dict[str, Any],
        memory_id: str | None,
        actor: str,
        idempotency_key: str | None = None,
    ) -> MemoryEventRecord:
        record = MemoryEventRecord(
            event_id=self._id(),
            event_type=event_type,
            payload=dict(payload),
            actor=actor,
            memory_id=memory_id,
            created_at=self._now(),
            idempotency_key=idempotency_key,
            seq=len(self._events) + 1,
        )
        self._events.append(record)
        return record

    def create_item(
        self,
        item: MemoryItem,
        *,
        evidence: Sequence[EvidenceRecord] = (),
        links: Sequence[MemoryLink] = (),
        event_type: str = "item.created",
        actor: str = "pipeline",
        event_payload: dict[str, Any] | None = None,
    ) -> MemoryItem:
        with self._lock:
            now = self._now()
            stored = copy.deepcopy(item)
            if not stored.id:
                stored.id = self._id()
            if not stored.created_at:
                stored.created_at = now
            if not stored.updated_at:
                stored.updated_at = stored.created_at
            if stored.id in self._items:
                raise ValueError(f"memory item already exists: {stored.id}")
            self._items[stored.id] = stored
            evidence_list: list[EvidenceRecord] = []
            for record in evidence:
                stored_record = copy.deepcopy(record)
                stored_record.memory_id = stored.id
                if not stored_record.id:
                    stored_record.id = self._id()
                if not stored_record.observed_at:
                    stored_record.observed_at = now
                stored_record.weight = float(stored_record.weight or 1.0)
                self._evidence.setdefault(stored.id, []).append(stored_record)
                evidence_list.append(stored_record)
            link_list: list[MemoryLink] = []
            for link in links:
                stored_link = copy.deepcopy(link)
                if not stored_link.created_at:
                    stored_link.created_at = now
                self._links.append(stored_link)
                link_list.append(stored_link)
            payload = dict(event_payload or {})
            payload.setdefault("kind", stored.kind)
            payload.setdefault("status", stored.status)
            payload["item"] = stored.to_dict()
            self._event(
                event_type=event_type,
                payload=payload,
                memory_id=stored.id,
                actor=actor,
            )
            return copy.deepcopy(stored)

    def get_item(self, memory_id: str) -> MemoryItem | None:
        with self._lock:
            item = self._items.get(memory_id)
            return copy.deepcopy(item) if item is not None else None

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
    ) -> MemoryItem:
        with self._lock:
            current = self._items.get(item.id)
            if current is None:
                raise KeyError(item.id)
            previous = before if before is not None else current
            stored = copy.deepcopy(item)
            stored.updated_at = stored.updated_at or self._now()
            self._items[stored.id] = stored
            now = self._now()
            for record in evidence:
                stored_record = copy.deepcopy(record)
                stored_record.memory_id = stored.id
                if not stored_record.id:
                    stored_record.id = self._id()
                if not stored_record.observed_at:
                    stored_record.observed_at = now
                stored_record.weight = float(stored_record.weight or 1.0)
                self._evidence.setdefault(stored.id, []).append(stored_record)
            for link in links:
                stored_link = copy.deepcopy(link)
                if not stored_link.created_at:
                    stored_link.created_at = now
                self._links.append(stored_link)
            if revision_reason is not None or actor == "user" or event_type in {
                "item.merged",
                "item.superseded",
            }:
                revision = RevisionRecord(
                    memory_id=stored.id,
                    revision=sum(1 for r in self._revisions if r.memory_id == stored.id) + 1,
                    before=previous.to_dict(),
                    after=stored.to_dict(),
                    actor=actor,
                    reason=revision_reason,
                    created_at=self._now(),
                    id=self._id(),
                )
                self._revisions.append(revision)
            payload = dict(event_payload or {})
            payload.setdefault("status", stored.status)
            payload["item"] = stored.to_dict()
            self._event(
                event_type=event_type,
                payload=payload,
                memory_id=stored.id,
                actor=actor,
            )
            return copy.deepcopy(stored)

    def list_items(
        self, filter: MemoryFilter, *, limit: int | None = None
    ) -> list[MemoryItem]:
        with self._lock:
            matched = [
                copy.deepcopy(item)
                for item in self._items.values()
                if _matches(item, filter)
            ]
        matched.sort(key=lambda item: item.id)
        matched.sort(
            key=lambda item: item.updated_at or item.created_at,
            reverse=True,
        )
        if limit is not None:
            matched = matched[: max(0, int(limit))]
        return matched

    def find_duplicate(self, item: MemoryItem) -> MemoryItem | None:
        with self._lock:
            for candidate in self._items.values():
                if candidate.status in {"archived", "superseded", "purged"}:
                    continue
                if (
                    candidate.kind == item.kind
                    and candidate.scope_kind == item.scope_kind
                    and candidate.book_id == item.book_id
                    and candidate.subject == item.subject
                    and candidate.fact_type == item.fact_type
                    and candidate.content_hash == item.content_hash
                ):
                    return copy.deepcopy(candidate)
        return None

    def list_evidence(self, memory_id: str) -> list[EvidenceRecord]:
        with self._lock:
            return [copy.deepcopy(item) for item in self._evidence.get(memory_id, ())]

    def append_evidence(self, evidence: EvidenceRecord) -> EvidenceRecord:
        with self._lock:
            stored = copy.deepcopy(evidence)
            if not stored.id:
                stored.id = self._id()
            if not stored.observed_at:
                stored.observed_at = self._now()
            if not stored.memory_id or stored.memory_id not in self._items:
                raise KeyError(stored.memory_id)
            self._evidence.setdefault(stored.memory_id, []).append(stored)
            return copy.deepcopy(stored)

    def list_links(self, memory_id: str) -> list[MemoryLink]:
        with self._lock:
            return [
                copy.deepcopy(link)
                for link in self._links
                if link.from_id == memory_id or link.to_id == memory_id
            ]

    def add_link(self, link: MemoryLink) -> MemoryLink:
        with self._lock:
            stored = copy.deepcopy(link)
            if not stored.created_at:
                stored.created_at = self._now()
            self._links.append(stored)
            return copy.deepcopy(stored)

    def list_events(
        self, memory_id: str | None = None, *, limit: int = 100
    ) -> list[MemoryEventRecord]:
        with self._lock:
            events = [
                copy.deepcopy(event)
                for event in self._events
                if memory_id is None or event.memory_id == memory_id
            ]
        return events[-max(0, int(limit)) :]

    def list_revisions(self, memory_id: str) -> list[RevisionRecord]:
        with self._lock:
            return [
                copy.deepcopy(revision)
                for revision in self._revisions
                if revision.memory_id == memory_id
            ]

    def enqueue_job(
        self,
        job_type: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str | None = None,
        run_after: float | None = None,
        max_attempts: int = 3,
    ) -> tuple[MemoryJob, bool]:
        with self._lock:
            if idempotency_key:
                existing_id = self._job_keys.get(idempotency_key)
                if existing_id and existing_id in self._jobs:
                    return copy.deepcopy(self._jobs[existing_id]), False
            now = self._now()
            job = MemoryJob(
                id=self._id(),
                job_type=job_type,
                payload=copy.deepcopy(payload),
                status="queued",
                attempts=0,
                max_attempts=max(1, int(max_attempts)),
                run_after=now if run_after is None else float(run_after),
                idempotency_key=idempotency_key,
                created_at=now,
                updated_at=now,
            )
            self._jobs[job.id] = job
            if idempotency_key:
                self._job_keys[idempotency_key] = job.id
            return copy.deepcopy(job), True

    def claim_job(self, worker_id: str, *, lease_seconds: float) -> MemoryJob | None:
        with self._lock:
            now = self._now()
            candidates = [
                job
                for job in self._jobs.values()
                if job.attempts < job.max_attempts
                and (
                    (job.status in {"queued", "failed"} and (job.run_after or 0) <= now)
                    or (
                        job.status == "running"
                        and job.locked_until is not None
                        and job.locked_until < now
                    )
                )
            ]
            if not candidates:
                return None
            job = sorted(candidates, key=lambda item: (item.run_after or 0, item.created_at, item.id))[0]
            job.status = "running"
            job.attempts += 1
            job.locked_until = now + lease_seconds
            job.updated_at = now
            return copy.deepcopy(job)

    def complete_job(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.status = "done"
            job.locked_until = None
            job.updated_at = self._now()

    def fail_job(
        self, job_id: str, error: str, *, retry_after: float | None = None
    ) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            now = self._now()
            job.last_error = error[:1000]
            job.locked_until = None
            job.updated_at = now
            if job.attempts >= job.max_attempts:
                job.status = "dead"
            else:
                job.status = "failed"
                delay = retry_after if retry_after is not None else min(300.0, 5.0 * (2 ** max(0, job.attempts - 1)))
                job.run_after = now + max(0.0, float(delay))

    def retry_job(self, job_id: str) -> MemoryJob | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status not in {"failed", "dead"}:
                return None
            job.status = "queued"
            job.attempts = 0
            job.last_error = None
            job.locked_until = None
            job.run_after = self._now()
            job.updated_at = self._now()
            return copy.deepcopy(job)

    def list_jobs(
        self, *, status: str | None = None, limit: int = 100
    ) -> list[MemoryJob]:
        with self._lock:
            jobs = [
                copy.deepcopy(job)
                for job in self._jobs.values()
                if status is None or job.status == status
            ]
        return jobs[-max(0, int(limit)) :]

    def search_lexical(
        self,
        query: str,
        filter: MemoryFilter,
        *,
        limit: int,
    ) -> list[tuple[MemoryItem, float]]:
        normalized = normalise_text(query).lower()
        if not normalized:
            return []
        query_tokens = _tokens(normalized)
        scored: list[tuple[MemoryItem, float]] = []
        with self._lock:
            for item in self._items.values():
                if not _matches(item, filter):
                    continue
                text = (item.search_text or "").lower()
                if normalized in text:
                    score = 1.0
                elif query_tokens:
                    overlap = len(query_tokens & _tokens(text)) / len(query_tokens)
                    score = 0.65 * overlap
                else:
                    score = 0.0
                if score > 0:
                    scored.append((copy.deepcopy(item), round(score, 6)))
        scored.sort(key=lambda pair: (pair[1], pair[0].updated_at or pair[0].created_at), reverse=True)
        return scored[: max(0, int(limit))]

    def search_vector(
        self,
        query_embedding: Sequence[float],
        filter: MemoryFilter,
        *,
        limit: int,
        model_key: str,
    ) -> list[tuple[MemoryItem, float]]:
        scored: list[tuple[MemoryItem, float]] = []
        with self._lock:
            for (memory_id, key), (vector, _content_hash) in self._embeddings.items():
                if key != model_key:
                    continue
                item = self._items.get(memory_id)
                if item is None or not _matches(item, filter):
                    continue
                score = _cosine(query_embedding, vector)
                if score > 0:
                    scored.append((copy.deepcopy(item), round(score, 6)))
        scored.sort(key=lambda pair: (pair[1], pair[0].updated_at or pair[0].created_at), reverse=True)
        return scored[: max(0, int(limit))]

    def upsert_embedding(
        self,
        memory_id: str,
        model_key: str,
        dimension: int,
        embedding: Sequence[float],
        content_hash: str,
    ) -> None:
        with self._lock:
            if memory_id not in self._items:
                raise KeyError(memory_id)
            if len(embedding) != dimension:
                raise ValueError(f"embedding dimension mismatch: {len(embedding)} != {dimension}")
            self._embeddings[(memory_id, model_key)] = (
                [float(value) for value in embedding],
                content_hash,
            )

    def get_embedding(self, memory_id: str, model_key: str) -> list[float] | None:
        with self._lock:
            value = self._embeddings.get((memory_id, model_key))
            return list(value[0]) if value is not None else None

    def delete_embedding(self, memory_id: str) -> None:
        with self._lock:
            for key in [key for key in self._embeddings if key[0] == memory_id]:
                self._embeddings.pop(key, None)

    def memory_ids_for_session(self, session_id: str) -> list[str]:
        with self._lock:
            ids = {
                item.id for item in self._items.values() if item.origin_session_id == session_id
            }
            for memory_id, rows in self._evidence.items():
                if any(row.session_id == session_id for row in rows):
                    ids.add(memory_id)
            return sorted(ids)

    def delete_evidence_for_session(self, session_id: str) -> None:
        with self._lock:
            for memory_id, rows in list(self._evidence.items()):
                kept = [row for row in rows if row.session_id != session_id]
                if kept:
                    self._evidence[memory_id] = kept
                else:
                    self._evidence.pop(memory_id, None)

    def clear_evidence_excerpts(self, memory_id: str) -> None:
        with self._lock:
            for row in self._evidence.get(memory_id, ()):
                row.excerpt = None
                row.excerpt_hash = None

    def mark_accessed(self, memory_ids: Sequence[str], now: float) -> None:
        with self._lock:
            for memory_id in memory_ids:
                item = self._items.get(memory_id)
                if item is None:
                    continue
                item.access_count += 1
                item.last_accessed_at = now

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
    ) -> None:
        with self._lock:
            self._recall_logs.append(
                {
                    "session_id": session_id,
                    "trigger": trigger,
                    "query_hash": query_hash,
                    "scope_summary": scope_summary,
                    "returned_ids": list(returned_ids),
                    "latency_ms": latency_ms,
                    "vector_used": vector_used,
                    "rerank_used": rerank_used,
                    "created_at": now,
                }
            )

    def status_counts(self) -> dict[str, Any]:
        with self._lock:
            by_kind: dict[str, int] = {}
            by_status: dict[str, int] = {}
            for item in self._items.values():
                by_kind[item.kind] = by_kind.get(item.kind, 0) + 1
                by_status[item.status] = by_status.get(item.status, 0) + 1
            jobs: dict[str, int] = {}
            for job in self._jobs.values():
                jobs[job.status] = jobs.get(job.status, 0) + 1
            return {
                "items": len(self._items),
                "byKind": by_kind,
                "byStatus": by_status,
                "jobs": jobs,
                "evidence": sum(len(rows) for rows in self._evidence.values()),
                "embeddings": len(self._embeddings),
                "revisions": len(self._revisions),
            }

    def close(self) -> None:
        pass


__all__ = ["InMemoryMemoryStore"]
