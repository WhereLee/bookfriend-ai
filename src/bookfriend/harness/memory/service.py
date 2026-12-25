from __future__ import annotations

import logging
import threading
import time
import uuid
from typing import Any, Callable, Mapping, Sequence

from .kernel import (
    apply_evidence_scores,
    build_search_text,
    content_hash_for,
    final_score,
    hash_text,
    normalise_text,
    render_memory_context,
    rrf_fuse,
)
from .ports import Embedder, MemoryStore, Reranker
from .replay import replay_item_from_events
from .types import (
    EvidenceRecord,
    MemoryFilter,
    MemoryItem,
    RecallHit,
    RecallQuery,
    RecallResult,
    RetrievalPolicy,
)

log = logging.getLogger(__name__)


class MemoryService:
    def __init__(
        self,
        store: MemoryStore,
        *,
        embedder: Embedder | None = None,
        reranker: Reranker | None = None,
        policy: RetrievalPolicy | None = None,
        clock: Callable[[], float] = time.time,
        embedding_model: str = "bge-base-zh-v1.5",
        embedding_dim: int = 768,
        auto_recall: bool = True,
        embed_timeout_s: float = 3.0,
        rerank_timeout_s: float = 2.0,
        context_cache_ttl_s: float | None = None,
    ) -> None:
        self.store = store
        self.embedder = embedder
        self.reranker = reranker
        self.policy = policy or RetrievalPolicy()
        self.clock = clock
        self.embedding_model = embedding_model
        self.embedding_dim = embedding_dim
        self.auto_recall = auto_recall
        self.embed_timeout_s = embed_timeout_s
        self.rerank_timeout_s = rerank_timeout_s
        if context_cache_ttl_s is None:
            self.context_cache_ttl_s = float(self.policy.context_cache_ttl_s)
        else:
            self.context_cache_ttl_s = max(0.0, float(context_cache_ttl_s))
        self._cache_lock = threading.RLock()
        self._context_cache: dict[tuple[Any, ...], tuple[float, str]] = {}
        self._cache_max = 64
        self._passive_turns: dict[str, int] = {}
        self._passive_markers: dict[str, str] = {}
        self._passive_seen: dict[str, dict[str, int]] = {}

    def _now(self) -> float:
        return float(self.clock())

    def _scope(
        self, *, book_id: str | None, session_id: str | None
    ) -> tuple[tuple[str, ...], str | None, str | None]:
        scopes = ["global"]
        if book_id:
            scopes.append("book")
        if session_id:
            scopes.append("session")
        return tuple(scopes), book_id or None, session_id or None

    def _statuses(self, *, include_pending: bool, include_disputed: bool) -> tuple[str, ...]:
        statuses = ["active", "confirmed"]
        if include_pending:
            statuses.append("pending")
        if include_disputed:
            statuses.append("disputed")
        return tuple(statuses)

    def _filter_for_query(self, query: RecallQuery) -> MemoryFilter:
        return MemoryFilter(
            scope_kinds=query.scope_kinds,
            book_id=query.book_id,
            session_id=query.session_id,
            kinds=query.kinds,
            statuses=self._statuses(
                include_pending=query.include_pending,
                include_disputed=query.include_disputed,
            ),
            time_from=query.time_from,
            time_to=query.time_to,
            exclude_ids=tuple(query.exclude_ids),
            exclude_origin_session_id=query.exclude_origin_session_id,
        )

    def _query_embedding(self, text: str) -> tuple[list[float] | None, str | None]:
        if self.embedder is None or not text.strip():
            return None, None
        try:
            vectors = self.embedder.embed([text], timeout=self.embed_timeout_s)
        except Exception:
            return None, "embedding_unavailable"
        if not vectors or not vectors[0]:
            return None, "embedding_unavailable"
        if len(vectors[0]) != self.embedding_dim:
            return None, "embedding_dimension_mismatch"
        return [float(value) for value in vectors[0]], None

    def _rerank(
        self, query: str, items: Sequence[MemoryItem]
    ) -> tuple[dict[str, float] | None, str | None]:
        if self.reranker is None or not items or not query.strip():
            return None, None
        documents = [f"{item.title}\n{item.content}".strip() for item in items]
        try:
            ranked = self.reranker.rerank(
                query,
                documents,
                top_n=len(items),
                timeout=self.rerank_timeout_s,
            )
        except Exception:
            return None, "rerank_unavailable"
        scores: dict[str, float] = {}
        for entry in ranked or ():
            if not isinstance(entry, (tuple, list)) or len(entry) < 2:
                continue
            index, value = entry[0], entry[1]
            if not isinstance(index, int) or not 0 <= index < len(items):
                continue
            try:
                scores[items[index].id] = float(value)
            except (TypeError, ValueError):
                continue
        if not scores:
            return None, "rerank_unavailable"
        return scores, None

    def recall(self, query: RecallQuery) -> RecallResult:
        started = time.monotonic()
        now = self._now()
        raw_limit = query.limit if query.limit is not None else self.policy.explicit_limit
        limit = max(0, int(raw_limit))
        if limit == 0:
            return RecallResult(
                hits=[],
                degraded=[],
                used_vector=False,
                used_rerank=False,
                latency_ms=int((time.monotonic() - started) * 1000),
            )
        filter = self._filter_for_query(query)
        degraded: list[str] = []
        lexical_hits: list[tuple[MemoryItem, float]] = []
        vector_hits: list[tuple[MemoryItem, float]] = []
        used_vector = False
        if query.query.strip():
            lexical_hits = self.store.search_lexical(
                query.query, filter, limit=self.policy.lexical_limit
            )
            embedding, embed_error = self._query_embedding(query.query)
            if embed_error:
                degraded.append(embed_error)
            if embedding is not None:
                try:
                    vector_hits = self.store.search_vector(
                        embedding,
                        filter,
                        limit=self.policy.vector_limit,
                        model_key=self.embedding_model,
                    )
                    if self.policy.vector_min_score > 0:
                        vector_hits = [
                            (item, score)
                            for item, score in vector_hits
                            if score >= self.policy.vector_min_score
                        ]
                    used_vector = True
                except Exception:
                    degraded.append("vector_search_unavailable")
        else:
            items = self.store.list_items(filter, limit=self.policy.lexical_limit)
            hits = [
                RecallHit(item=item, score=float(item.importance), components={})
                for item in items
            ]
            self._after_recall(query, hits, degraded, started, False, False, now)
            return RecallResult(
                hits=hits[:limit],
                degraded=degraded,
                used_vector=False,
                used_rerank=False,
                latency_ms=int((time.monotonic() - started) * 1000),
            )

        lexical_items = {item.id: item for item, _score in lexical_hits}
        vector_items = {item.id: item for item, _score in vector_hits}
        fused = rrf_fuse(
            [item.id for item, _score in lexical_hits],
            [item.id for item, _score in vector_hits],
            k=self.policy.rrf_k,
        )
        if not fused:
            self._after_recall(query, [], degraded, started, used_vector, False, now)
            return RecallResult(
                hits=[],
                degraded=degraded,
                used_vector=used_vector,
                used_rerank=False,
                latency_ms=int((time.monotonic() - started) * 1000),
            )
        items_by_id = {**lexical_items, **vector_items}
        ordered = sorted(fused.items(), key=lambda pair: (pair[1], pair[0]), reverse=True)
        top_ids = [memory_id for memory_id, _score in ordered[: max(1, int(self.policy.rerank_limit))]]
        rerank_items = [items_by_id[memory_id] for memory_id in top_ids if memory_id in items_by_id]
        rerank_scores, rerank_error = self._rerank(query.query, rerank_items)
        if rerank_error:
            degraded.append(rerank_error)
        used_rerank = rerank_scores is not None
        if rerank_scores is not None:
            candidate_ids = [
                memory_id
                for memory_id in top_ids
                if memory_id in items_by_id and memory_id in rerank_scores
            ]
        else:
            candidate_ids = [memory_id for memory_id, _score in ordered]
        scored: list[RecallHit] = []
        for memory_id in candidate_ids:
            item = items_by_id.get(memory_id)
            if item is None:
                continue
            rrf_score = fused.get(memory_id, 0.0)
            rerank_value = rerank_scores.get(memory_id) if rerank_scores is not None else None
            total, parts = final_score(
                item,
                rrf_value=rrf_score,
                rerank_value=rerank_value,
                now=now,
                policy=self.policy,
            )
            scored.append(RecallHit(item=item, score=round(total, 6), components=parts))
        scored.sort(key=lambda hit: (hit.score, hit.item.updated_at, hit.item.id), reverse=True)
        hits = scored[:limit]
        self._after_recall(
            query, hits, degraded, started, used_vector, used_rerank, now
        )
        return RecallResult(
            hits=hits,
            degraded=degraded,
            used_vector=used_vector,
            used_rerank=used_rerank,
            latency_ms=int((time.monotonic() - started) * 1000),
        )

    def _after_recall(
        self,
        query: RecallQuery,
        hits: Sequence[RecallHit],
        degraded: Sequence[str],
        started: float,
        used_vector: bool,
        used_rerank: bool,
        now: float,
    ) -> None:
        ids = [hit.item.id for hit in hits]
        try:
            if ids:
                self.store.mark_accessed(ids, now)
            self.store.record_recall(
                session_id=query.session_id,
                trigger=query.trigger,
                query_hash=hash_text(normalise_text(query.query)),
                scope_summary=",".join(query.scope_kinds),
                returned_ids=ids,
                latency_ms=int((time.monotonic() - started) * 1000),
                vector_used=used_vector,
                rerank_used=used_rerank,
                now=now,
            )
        except Exception:
            pass

    def stable_items(
        self, *, book_id: str | None, session_id: str | None
    ) -> list[MemoryItem]:
        scopes, resolved_book, resolved_session = self._scope(
            book_id=book_id, session_id=session_id
        )
        core = self.store.list_items(
            MemoryFilter(
                scope_kinds=scopes,
                book_id=resolved_book,
                session_id=resolved_session,
                kinds=("persona", "relationship", "procedure", "prospective"),
                statuses=("active", "confirmed"),
            ),
            limit=16,
        )
        priority = {"prospective": 4, "procedure": 3, "relationship": 2, "persona": 1}
        core.sort(
            key=lambda item: (
                priority.get(item.kind, 0),
                item.importance,
                item.updated_at or item.created_at,
            ),
            reverse=True,
        )
        extras: list[MemoryItem] = []
        if self.policy.stable_extra_limit > 0:
            confirmed = self.store.list_items(
                MemoryFilter(
                    scope_kinds=scopes,
                    book_id=resolved_book,
                    session_id=resolved_session,
                    kinds=("fact", "reflection"),
                    statuses=("confirmed",),
                ),
                limit=16,
            )
            summaries = self.store.list_items(
                MemoryFilter(
                    scope_kinds=scopes,
                    book_id=resolved_book,
                    session_id=resolved_session,
                    kinds=("summary",),
                    statuses=("active", "confirmed"),
                ),
                limit=16,
            )
            candidates = [*confirmed, *summaries]
            candidates.sort(
                key=lambda item: (
                    float(item.importance),
                    float(item.event_time if item.event_time is not None else item.created_at),
                    float(item.updated_at or 0.0),
                ),
                reverse=True,
            )
            seen = {item.id for item in core}
            for item in candidates:
                if item.id in seen:
                    continue
                seen.add(item.id)
                extras.append(item)
                if len(extras) >= self.policy.stable_extra_limit:
                    break
        return [*core, *extras]

    def _turn_number(self, session_id: str | None, marker: str) -> int:
        if not session_id or not marker.strip():
            return 0
        with self._cache_lock:
            previous = self._passive_markers.get(session_id)
            if previous != marker:
                self._passive_markers[session_id] = marker
                self._passive_turns[session_id] = (
                    self._passive_turns.get(session_id, 0) + 1
                )
            return self._passive_turns.get(session_id, 1)

    def _mark_passive_seen(
        self, session_id: str | None, turn: int, memory_ids: Sequence[str]
    ) -> None:
        if not session_id or turn <= 0 or not memory_ids:
            return
        with self._cache_lock:
            seen = self._passive_seen.setdefault(session_id, {})
            for memory_id in memory_ids:
                seen[memory_id] = turn
            if len(seen) > 512:
                cutoff = turn - max(1, int(self.policy.passive_cooldown_turns))
                for memory_id, last_turn in list(seen.items()):
                    if last_turn <= cutoff:
                        seen.pop(memory_id, None)

    def context_for_turn(
        self,
        *,
        session_id: str | None,
        book_id: str | None,
        query_text: str,
        cache_key: str | None = None,
    ) -> str:
        key = (session_id, book_id, query_text.strip(), cache_key or "")
        now = self._now()
        ttl = self.context_cache_ttl_s
        with self._cache_lock:
            cached = self._context_cache.get(key)
            if cached is not None and ttl > 0 and now - cached[0] <= ttl:
                return cached[1]
        scopes, resolved_book, resolved_session = self._scope(
            book_id=book_id, session_id=session_id
        )
        stable = self.stable_items(book_id=resolved_book, session_id=resolved_session)
        stable_hits = [
            RecallHit(item=item, score=float(item.importance), components={})
            for item in stable
        ]
        stable_ids = {item.id for item in stable}
        extra_hits: list[RecallHit] = []
        turn = self._turn_number(resolved_session, cache_key or query_text.strip())
        if (
            self.auto_recall
            and self.policy.passive_limit > 0
            and query_text.strip()
        ):
            cooldown = max(0, int(self.policy.passive_cooldown_turns))
            seen = (
                self._passive_seen.get(resolved_session, {})
                if resolved_session
                else {}
            )
            request_limit = self.policy.passive_limit + (
                len(seen) if cooldown else 0
            )
            result = self.recall(
                RecallQuery(
                    query=query_text,
                    scope_kinds=scopes,
                    book_id=resolved_book,
                    session_id=resolved_session,
                    include_pending=False,
                    limit=request_limit,
                    trigger="auto",
                    exclude_origin_session_id=resolved_session,
                    exclude_ids=tuple(stable_ids),
                )
            )
            allowed: list[RecallHit] = []
            for hit in result.hits:
                if hit.item.id in stable_ids:
                    continue
                last_turn = seen.get(hit.item.id) if seen else None
                if (
                    cooldown > 0
                    and last_turn is not None
                    and 0 < turn - last_turn < cooldown
                ):
                    continue
                allowed.append(hit)
                if len(allowed) >= self.policy.passive_limit:
                    break
            self._mark_passive_seen(
                resolved_session, turn, [hit.item.id for hit in allowed]
            )
            extra_hits = allowed
        rendered = render_memory_context(
            [*stable_hits, *extra_hits], policy=self.policy
        )
        if ttl > 0:
            with self._cache_lock:
                if len(self._context_cache) >= self._cache_max:
                    self._context_cache.pop(next(iter(self._context_cache)), None)
                self._context_cache[key] = (now, rendered)
        return rendered

    def clear_cache(self) -> None:
        with self._cache_lock:
            self._context_cache.clear()

    def feedback(
        self,
        memory_id: str,
        decision: str,
        *,
        note: str | None = None,
        actor: str = "user",
    ) -> MemoryItem:
        if decision not in {"confirm", "dispute"}:
            raise ValueError("decision must be confirm or dispute")
        item = self.store.get_item(memory_id)
        if item is None:
            raise KeyError(memory_id)
        now = self._now()
        evidence = EvidenceRecord(
            memory_id=memory_id,
            stance="support" if decision == "confirm" else "challenge",
            source_type="user_confirmation" if decision == "confirm" else "user_dispute",
            speaker_role="user",
            weight=1.0,
            observed_at=now,
            note=note,
        )
        before = MemoryItem(**item.to_dict())
        with self.store.transaction():
            rows = [*self.store.list_evidence(memory_id), evidence]
            apply_evidence_scores(
                item,
                rows,
                now=now,
                half_life_days=self.policy.evidence_half_life_days,
                cap=self.policy.evidence_cap,
            )
            item.status = "confirmed" if decision == "confirm" else "disputed"
            item.updated_at = now
            saved = self.store.save_item(
                item,
                before=before,
                event_type=f"item.{'confirmed' if decision == 'confirm' else 'disputed'}",
                actor=actor,
                event_payload={"decision": decision, "note": note or ""},
                revision_reason=f"user {decision}",
                evidence=[evidence],
            )
            if decision == "confirm" and saved.kind == "reflection":
                try:
                    self.store.enqueue_job(
                        "promote_reflection",
                        {"memory_id": saved.id},
                        idempotency_key=f"promote:{saved.id}:{int(saved.updated_at * 1000)}",
                        max_attempts=3,
                    )
                except Exception:
                    log.warning("enqueueing reflection promotion failed", exc_info=True)
        self.clear_cache()
        return saved

    def create_manual_item(
        self,
        *,
        kind: str,
        scope_kind: str,
        content: str,
        book_id: str | None = None,
        subject: str | None = None,
        title: str = "",
        details: Mapping[str, Any] | None = None,
        importance: float = 0.7,
        confidence: float = 0.8,
        actor: str = "user",
    ) -> MemoryItem:
        from .types import (
            EPISTEMIC_TYPES,
            FACT_TYPES,
            MEMORY_KINDS,
            SCOPE_KINDS,
            SUBJECTS,
        )

        if kind not in MEMORY_KINDS:
            raise ValueError(f"invalid kind: {kind}")
        if scope_kind not in SCOPE_KINDS:
            raise ValueError(f"invalid scope_kind: {scope_kind}")
        if scope_kind == "book" and not (isinstance(book_id, str) and book_id.strip()):
            raise ValueError("book scope requires book_id")
        if scope_kind != "book":
            book_id = None
        clean_content = normalise_text(content)
        if not clean_content:
            raise ValueError("content must not be empty")
        default_subjects = {
            "episode": "conversation",
            "summary": "conversation",
            "persona": "companion",
            "relationship": "relationship",
            "procedure": "reader",
            "prospective": "reader",
            "fact": "reader",
            "reflection": "reader",
            "affect": "reader",
        }
        resolved_subject = subject or default_subjects.get(kind, "reader")
        if resolved_subject not in SUBJECTS:
            raise ValueError(f"invalid subject: {resolved_subject}")
        now = self._now()
        details_dict = dict(details or {})
        if kind in {"persona", "relationship", "procedure"}:
            details_dict.setdefault("protected", True)
        status = {
            "persona": "confirmed",
            "relationship": "confirmed",
            "procedure": "confirmed",
            "prospective": "active",
            "affect": "active",
            "episode": "active",
            "summary": "active",
            "reflection": "pending",
            "fact": "confirmed",
        }.get(kind, "active")
        event_time = details_dict.get("event_time")
        event_time = float(event_time) if isinstance(event_time, (int, float)) and not isinstance(event_time, bool) else now
        fact_type = details_dict.get("fact_type") if kind == "fact" else None
        if kind == "fact" and fact_type not in FACT_TYPES:
            fact_type = "context"
        epistemic = "evaluative" if kind in {"persona", "relationship", "procedure"} else "observed"
        if epistemic not in EPISTEMIC_TYPES:
            epistemic = "observed"
        item = MemoryItem(
            id=str(uuid.uuid4()),
            kind=kind,
            fact_type=fact_type,
            scope_kind=scope_kind,
            book_id=book_id.strip() if isinstance(book_id, str) else None,
            origin_session_id=None,
            subject=resolved_subject,
            title=normalise_text(title),
            content=clean_content,
            details=details_dict,
            status=status,
            source_type="system_rule",
            epistemic_type=epistemic,
            importance=float(importance),
            confidence=float(confidence),
            event_time=event_time,
            created_at=now,
            updated_at=now,
            content_hash=content_hash_for(
                kind=kind,
                scope_kind=scope_kind,
                book_id=book_id.strip() if isinstance(book_id, str) and book_id.strip() else None,
                subject=resolved_subject,
                fact_type=fact_type,
                content=clean_content,
            ),
            search_text=build_search_text(title, clean_content, details_dict, fact_type),
        )
        evidence = EvidenceRecord(
            memory_id="",
            stance="support",
            source_type="system_rule",
            weight=0.8,
            observed_at=now,
            note="manual seed",
        )
        apply_evidence_scores(item, [evidence], now=now, half_life_days=0.0, cap=9999.0)
        item.support_score = 0.8
        item.evidence_count = 1
        saved = self.store.create_item(
            item,
            evidence=[evidence],
            event_type="item.created",
            actor=actor,
            event_payload={"manual": True},
        )
        try:
            self.store.enqueue_job(
                "embed_item",
                {"memory_id": saved.id, "content_hash": saved.content_hash},
                idempotency_key=f"embed:{saved.id}:{saved.content_hash}",
                max_attempts=3,
            )
        except Exception:
            log.warning("enqueueing manual memory embedding failed", exc_info=True)
        self.clear_cache()
        return saved

    def patch_item(
        self,
        memory_id: str,
        changes: Mapping[str, Any],
        *,
        actor: str = "user",
        reason: str | None = None,
    ) -> MemoryItem:
        item = self.store.get_item(memory_id)
        if item is None:
            raise KeyError(memory_id)
        before = MemoryItem(**item.to_dict())
        allowed = {
            "content",
            "title",
            "importance",
            "confidence",
            "details",
            "valence",
            "arousal",
            "fact_type",
        }
        unknown = sorted(set(changes) - allowed)
        if unknown:
            raise ValueError(f"unsupported memory fields: {', '.join(unknown)}")
        for field_name, value in changes.items():
            setattr(item, field_name, value)
        if "content" in changes or "title" in changes or "details" in changes or "fact_type" in changes:
            item.content = normalise_text(item.content)
            item.title = normalise_text(item.title)
            item.content_hash = content_hash_for(
                kind=item.kind,
                scope_kind=item.scope_kind,
                book_id=item.book_id,
                subject=item.subject,
                fact_type=item.fact_type,
                content=item.content,
            )
            item.search_text = build_search_text(
                item.title, item.content, item.details, item.fact_type
            )
        item.updated_at = self._now()
        saved = self.store.save_item(
            item,
            before=before,
            event_type="item.updated",
            actor=actor,
            event_payload={"fields": sorted(changes)},
            revision_reason=reason or "manual edit",
        )
        self.clear_cache()
        return saved

    def archive_item(self, memory_id: str, *, actor: str = "user") -> MemoryItem:
        item = self.store.get_item(memory_id)
        if item is None:
            raise KeyError(memory_id)
        before = MemoryItem(**item.to_dict())
        now = self._now()
        item.status = "archived"
        item.archived_at = now
        item.updated_at = now
        saved = self.store.save_item(
            item,
            before=before,
            event_type="item.archived",
            actor=actor,
            revision_reason="archive",
        )
        self.clear_cache()
        return saved

    def restore_item(self, memory_id: str, *, actor: str = "user") -> MemoryItem:
        item = self.store.get_item(memory_id)
        if item is None:
            raise KeyError(memory_id)
        before = MemoryItem(**item.to_dict())
        now = self._now()
        item.status = "active"
        item.archived_at = None
        item.updated_at = now
        saved = self.store.save_item(
            item,
            before=before,
            event_type="item.restored",
            actor=actor,
            revision_reason="restore",
        )
        self.clear_cache()
        return saved

    def set_pinned(
        self, memory_id: str, pinned: bool, *, actor: str = "user"
    ) -> MemoryItem:
        item = self.store.get_item(memory_id)
        if item is None:
            raise KeyError(memory_id)
        before = MemoryItem(**item.to_dict())
        details = dict(item.details or {})
        if pinned:
            details["pinned"] = True
        else:
            details.pop("pinned", None)
        item.details = details
        item.updated_at = self._now()
        saved = self.store.save_item(
            item,
            before=before,
            event_type="item.pinned" if pinned else "item.unpinned",
            actor=actor,
            revision_reason="pin" if pinned else "unpin",
        )
        self.clear_cache()
        return saved

    def purge_item(self, memory_id: str, *, actor: str = "user") -> MemoryItem:
        item = self.store.get_item(memory_id)
        if item is None:
            raise KeyError(memory_id)
        before = MemoryItem(**item.to_dict())
        now = self._now()
        with self.store.transaction():
            item.status = "purged"
            item.title = ""
            item.content = "[已删除]"
            item.details = {}
            item.search_text = ""
            item.content_hash = content_hash_for(
                kind=item.kind,
                scope_kind=item.scope_kind,
                book_id=item.book_id,
                subject=item.subject,
                fact_type=item.fact_type,
                content=item.content,
            )
            item.purged_at = now
            item.archived_at = now
            item.updated_at = now
            saved = self.store.save_item(
                item,
                before=before,
                event_type="item.purged",
                actor=actor,
                event_payload={"purged": True},
                revision_reason="user purge",
            )
            self.store.clear_evidence_excerpts(memory_id)
            self.store.delete_embedding(memory_id)
        self.clear_cache()
        return saved

    def get_item(self, memory_id: str) -> MemoryItem | None:
        return self.store.get_item(memory_id)

    def replay_item(self, memory_id: str) -> MemoryItem | None:
        events = self.store.list_events(memory_id, limit=1000)
        return replay_item_from_events(events)

    def list_items(
        self,
        filter: MemoryFilter | None = None,
        *,
        limit: int | None = None,
    ) -> list[MemoryItem]:
        return self.store.list_items(filter or MemoryFilter(), limit=limit)

    def list_evidence(self, memory_id: str) -> list[EvidenceRecord]:
        return self.store.list_evidence(memory_id)

    def list_revisions(self, memory_id: str) -> list[Any]:
        return self.store.list_revisions(memory_id)

    def status(self) -> dict[str, Any]:
        return {
            "embeddingModel": self.embedding_model,
            "embeddingDimension": self.embedding_dim,
            "autoRecall": self.auto_recall,
            **self.store.status_counts(),
        }


__all__ = ["MemoryService"]
