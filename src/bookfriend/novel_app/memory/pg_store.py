from __future__ import annotations

import json
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator, Sequence

from ...harness.memory.types import (
    EvidenceRecord,
    MemoryEventRecord,
    MemoryFilter,
    MemoryItem,
    MemoryJob,
    MemoryLink,
    RevisionRecord,
)
from .migrate import _psycopg

_COLUMNS = (
    "id",
    "kind",
    "fact_type",
    "scope_kind",
    "book_id",
    "origin_session_id",
    "subject",
    "title",
    "content",
    "details",
    "status",
    "source_type",
    "epistemic_type",
    "importance",
    "confidence",
    "valence",
    "arousal",
    "support_score",
    "challenge_score",
    "evidence_count",
    "event_time",
    "created_at",
    "updated_at",
    "last_accessed_at",
    "access_count",
    "supersedes_id",
    "superseded_by",
    "archived_at",
    "purged_at",
    "content_hash",
    "search_text",
)
_COLUMN_SQL = ", ".join(_COLUMNS)
_COLUMN_SQL_M = ", ".join(f"m.{column}" for column in _COLUMNS)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def _ts(value: float | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromtimestamp(float(value), tz=timezone.utc)


def _epoch(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _vector_literal(values: Sequence[float]) -> str:
    return json.dumps([float(value) for value in values], separators=(",", ":"))


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _item_from_row(row: dict[str, Any]) -> MemoryItem:
    return MemoryItem(
        id=str(row["id"]),
        kind=str(row["kind"]),
        fact_type=row.get("fact_type"),
        scope_kind=str(row["scope_kind"]),
        book_id=row.get("book_id"),
        origin_session_id=row.get("origin_session_id"),
        subject=str(row["subject"]),
        title=str(row.get("title") or ""),
        content=str(row.get("content") or ""),
        details=_as_dict(row.get("details")),
        status=str(row["status"]),
        source_type=str(row["source_type"]),
        epistemic_type=str(row["epistemic_type"]),
        importance=float(row.get("importance") or 0.0),
        confidence=float(row.get("confidence") or 0.0),
        valence=None if row.get("valence") is None else float(row["valence"]),
        arousal=None if row.get("arousal") is None else float(row["arousal"]),
        support_score=float(row.get("support_score") or 0.0),
        challenge_score=float(row.get("challenge_score") or 0.0),
        evidence_count=int(row.get("evidence_count") or 0),
        event_time=_epoch(row.get("event_time")),
        created_at=_epoch(row.get("created_at")) or 0.0,
        updated_at=_epoch(row.get("updated_at")) or 0.0,
        last_accessed_at=_epoch(row.get("last_accessed_at")),
        access_count=int(row.get("access_count") or 0),
        supersedes_id=None if row.get("supersedes_id") is None else str(row["supersedes_id"]),
        superseded_by=None if row.get("superseded_by") is None else str(row["superseded_by"]),
        archived_at=_epoch(row.get("archived_at")),
        purged_at=_epoch(row.get("purged_at")),
        content_hash=str(row.get("content_hash") or ""),
        search_text=str(row.get("search_text") or ""),
    )


def _item_values(item: MemoryItem) -> tuple[Any, ...]:
    return (
        item.id,
        item.kind,
        item.fact_type,
        item.scope_kind,
        item.book_id,
        item.origin_session_id,
        item.subject,
        item.title,
        item.content,
        _json(item.details),
        item.status,
        item.source_type,
        item.epistemic_type,
        float(item.importance),
        float(item.confidence),
        item.valence,
        item.arousal,
        float(item.support_score),
        float(item.challenge_score),
        int(item.evidence_count),
        _ts(item.event_time),
        _ts(item.created_at),
        _ts(item.updated_at),
        _ts(item.last_accessed_at),
        int(item.access_count),
        item.supersedes_id,
        item.superseded_by,
        _ts(item.archived_at),
        _ts(item.purged_at),
        item.content_hash,
        item.search_text,
    )


def _evidence_from_row(row: dict[str, Any]) -> EvidenceRecord:
    return EvidenceRecord(
        id=str(row["id"]),
        memory_id=str(row["memory_id"]),
        stance=str(row["stance"]),
        source_type=str(row["source_type"]),
        session_id=row.get("session_id"),
        event_seq=row.get("event_seq"),
        speaker_role=row.get("speaker_role"),
        excerpt=row.get("excerpt"),
        excerpt_hash=row.get("excerpt_hash"),
        weight=float(row.get("weight") or 0.0),
        observed_at=_epoch(row.get("observed_at")) or 0.0,
        note=row.get("note"),
    )


def _insert_evidence(
    conn: Any,
    memory_id: str,
    evidence: Sequence[EvidenceRecord],
    now: float,
) -> None:
    for record in evidence:
        record.memory_id = memory_id
        if not record.id:
            record.id = uuid.uuid4().hex
        if not record.observed_at:
            record.observed_at = now
        conn.execute(
            """
            INSERT INTO memory_evidence
                (id, memory_id, stance, source_type, session_id, event_seq,
                 speaker_role, excerpt, excerpt_hash, weight, observed_at, note)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                record.id,
                record.memory_id,
                record.stance,
                record.source_type,
                record.session_id,
                record.event_seq,
                record.speaker_role,
                record.excerpt,
                record.excerpt_hash,
                float(record.weight),
                _ts(record.observed_at),
                record.note,
            ),
        )


def _insert_links(conn: Any, links: Sequence[MemoryLink], now: float) -> None:
    for link in links:
        conn.execute(
            """
            INSERT INTO memory_links (from_id, to_id, relation, weight, created_at)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (from_id, to_id, relation) DO NOTHING
            """,
            (
                link.from_id,
                link.to_id,
                link.relation,
                float(link.weight),
                _ts(link.created_at or now),
            ),
        )


def _job_from_row(row: dict[str, Any]) -> MemoryJob:
    return MemoryJob(
        id=str(row["id"]),
        job_type=str(row["job_type"]),
        payload=_as_dict(row.get("payload")),
        status=str(row["status"]),
        attempts=int(row.get("attempts") or 0),
        max_attempts=int(row.get("max_attempts") or 3),
        run_after=_epoch(row.get("run_after")),
        locked_until=_epoch(row.get("locked_until")),
        last_error=row.get("last_error"),
        idempotency_key=row.get("idempotency_key"),
        created_at=_epoch(row.get("created_at")) or 0.0,
        updated_at=_epoch(row.get("updated_at")) or 0.0,
    )


def _revision_from_row(row: dict[str, Any]) -> RevisionRecord:
    return RevisionRecord(
        id=str(row["id"]),
        memory_id=str(row["memory_id"]),
        revision=int(row["revision"]),
        before=_as_dict(row.get("before")),
        after=_as_dict(row.get("after")),
        actor=str(row.get("actor") or "user"),
        reason=row.get("reason"),
        created_at=_epoch(row.get("created_at")) or 0.0,
    )


class PostgresMemoryStore:
    def __init__(self, dsn: str, *, clock=time.time) -> None:
        self.dsn = dsn
        self._clock = clock
        self._tx_conn: Any = None

    def _now(self) -> float:
        return float(self._clock())

    def _connect(self, *, autocommit: bool = False):
        psycopg, dict_row = _psycopg()
        return psycopg.connect(self.dsn, row_factory=dict_row, autocommit=autocommit)

    @contextmanager
    def _use_conn(self) -> Iterator[Any]:
        if self._tx_conn is not None:
            yield self._tx_conn
            return
        with self._connect() as conn:
            yield conn

    @contextmanager
    def transaction(self) -> Iterator[None]:
        if self._tx_conn is not None:
            yield
            return
        with self._connect() as conn:
            self._tx_conn = conn
            try:
                yield
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                self._tx_conn = None

    def schema_status(self) -> dict[str, Any]:
        from .migrate import schema_status

        return schema_status(self.dsn)

    def _where(self, filter: MemoryFilter, alias: str = "m") -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        scope_parts: list[str] = []
        for scope in filter.scope_kinds or ("global",):
            if scope == "global":
                scope_parts.append(f"{alias}.scope_kind = 'global'")
            elif scope == "book":
                if filter.book_id:
                    scope_parts.append(f"({alias}.scope_kind = 'book' AND {alias}.book_id = %s)")
                    params.append(filter.book_id)
                else:
                    scope_parts.append(f"{alias}.scope_kind = 'book'")
            elif scope == "session":
                if filter.session_id:
                    scope_parts.append(
                        f"({alias}.scope_kind = 'session' AND {alias}.origin_session_id = %s)"
                    )
                    params.append(filter.session_id)
                else:
                    scope_parts.append(f"{alias}.scope_kind = 'session'")
        if scope_parts:
            clauses.append("(" + " OR ".join(scope_parts) + ")")
        if filter.kinds:
            clauses.append(f"{alias}.kind = ANY(%s)")
            params.append(list(filter.kinds))
        if filter.statuses:
            clauses.append(f"{alias}.status = ANY(%s)")
            params.append(list(filter.statuses))
        if filter.subject is not None:
            clauses.append(f"{alias}.subject = %s")
            params.append(filter.subject)
        if filter.origin_session_id is not None:
            clauses.append(f"{alias}.origin_session_id = %s")
            params.append(filter.origin_session_id)
        if filter.exclude_origin_session_id:
            clauses.append(f"({alias}.origin_session_id IS NULL OR {alias}.origin_session_id <> %s)")
            params.append(filter.exclude_origin_session_id)
        if filter.exclude_ids:
            placeholders = ", ".join(["%s"] * len(filter.exclude_ids))
            clauses.append(f"{alias}.id::text NOT IN ({placeholders})")
            params.extend(list(filter.exclude_ids))
        stamp = f"COALESCE({alias}.event_time, {alias}.created_at)"
        if filter.time_from is not None:
            clauses.append(f"{stamp} >= %s")
            params.append(_ts(filter.time_from))
        if filter.time_to is not None:
            clauses.append(f"{stamp} <= %s")
            params.append(_ts(filter.time_to))
        if filter.updated_before is not None:
            clauses.append(f"{alias}.updated_at < %s")
            params.append(_ts(filter.updated_before))
        where_sql = " AND ".join(clauses) if clauses else "TRUE"
        return where_sql, params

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
        now = self._now()
        if not item.id:
            item.id = uuid.uuid4().hex
        if not item.created_at:
            item.created_at = now
        if not item.updated_at:
            item.updated_at = item.created_at
        placeholders = ", ".join(["%s"] * len(_COLUMNS))
        with self._use_conn() as conn:
            conn.execute(
                f"INSERT INTO memory_items ({_COLUMN_SQL}) VALUES ({placeholders})",
                _item_values(item),
            )
            _insert_evidence(conn, item.id, evidence, now)
            _insert_links(conn, links, now)
            payload = dict(event_payload or {})
            payload.setdefault("kind", item.kind)
            payload.setdefault("status", item.status)
            payload["item"] = item.to_dict()
            conn.execute(
                """
                INSERT INTO memory_events (event_id, memory_id, event_type, payload, actor, created_at)
                VALUES (%s, %s, %s, %s::jsonb, %s, %s)
                """,
                (
                    uuid.uuid4().hex,
                    item.id,
                    event_type,
                    _json(payload),
                    actor,
                    _ts(now),
                ),
            )
        return item

    def get_item(self, memory_id: str) -> MemoryItem | None:
        with self._use_conn() as conn:
            row = conn.execute(
                f"SELECT {_COLUMN_SQL} FROM memory_items WHERE id = %s", (memory_id,)
            ).fetchone()
        return _item_from_row(row) if row is not None else None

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
        now = self._now()
        if not item.updated_at:
            item.updated_at = now
        assignments = ", ".join(f"{column} = %s" for column in _COLUMNS[1:])
        values = list(_item_values(item)[1:]) + [item.id]
        with self._use_conn() as conn:
            existing = conn.execute(
                f"SELECT {_COLUMN_SQL} FROM memory_items WHERE id = %s FOR UPDATE",
                (item.id,),
            ).fetchone()
            if existing is None:
                raise KeyError(item.id)
            conn.execute(
                f"UPDATE memory_items SET {assignments} WHERE id = %s",
                values,
            )
            _insert_evidence(conn, item.id, evidence, now)
            _insert_links(conn, links, now)
            previous = before or _item_from_row(existing)
            needs_revision = (
                revision_reason is not None
                or actor == "user"
                or event_type in {"item.merged", "item.superseded"}
            )
            if needs_revision:
                row = conn.execute(
                    "SELECT COALESCE(MAX(revision), 0) AS revision FROM memory_revisions WHERE memory_id = %s",
                    (item.id,),
                ).fetchone()
                revision = int(row["revision"]) + 1 if row else 1
                conn.execute(
                    """
                    INSERT INTO memory_revisions (id, memory_id, revision, before, after, actor, reason, created_at)
                    VALUES (%s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s)
                    """,
                    (
                        uuid.uuid4().hex,
                        item.id,
                        revision,
                        _json(previous.to_dict()),
                        _json(item.to_dict()),
                        actor,
                        revision_reason,
                        _ts(now),
                    ),
                )
            payload = dict(event_payload or {})
            payload.setdefault("status", item.status)
            payload["item"] = item.to_dict()
            conn.execute(
                """
                INSERT INTO memory_events (event_id, memory_id, event_type, payload, actor, created_at)
                VALUES (%s, %s, %s, %s::jsonb, %s, %s)
                """,
                (uuid.uuid4().hex, item.id, event_type, _json(payload), actor, _ts(now)),
            )
        return item

    def list_items(
        self, filter: MemoryFilter, *, limit: int | None = None
    ) -> list[MemoryItem]:
        where_sql, params = self._where(filter)
        sql = f"SELECT {_COLUMN_SQL} FROM memory_items m WHERE {where_sql} ORDER BY m.updated_at DESC, m.id ASC"
        if limit is not None:
            sql += " LIMIT %s"
            params.append(max(0, int(limit)))
        with self._use_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_item_from_row(row) for row in rows]

    def find_duplicate(self, item: MemoryItem) -> MemoryItem | None:
        with self._use_conn() as conn:
            row = conn.execute(
                f"""
                SELECT {_COLUMN_SQL} FROM memory_items
                WHERE kind = %s AND scope_kind = %s
                  AND book_id IS NOT DISTINCT FROM %s
                  AND subject = %s AND fact_type IS NOT DISTINCT FROM %s
                  AND content_hash = %s
                  AND status NOT IN ('archived', 'superseded', 'purged')
                LIMIT 1
                """,
                (
                    item.kind,
                    item.scope_kind,
                    item.book_id,
                    item.subject,
                    item.fact_type,
                    item.content_hash,
                ),
            ).fetchone()
        return _item_from_row(row) if row is not None else None

    def list_evidence(self, memory_id: str) -> list[EvidenceRecord]:
        with self._use_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM memory_evidence WHERE memory_id = %s ORDER BY observed_at ASC, id ASC",
                (memory_id,),
            ).fetchall()
        return [_evidence_from_row(row) for row in rows]

    def append_evidence(self, evidence: EvidenceRecord) -> EvidenceRecord:
        if not evidence.id:
            evidence.id = uuid.uuid4().hex
        if not evidence.observed_at:
            evidence.observed_at = self._now()
        with self._use_conn() as conn:
            exists = conn.execute(
                "SELECT 1 FROM memory_items WHERE id = %s", (evidence.memory_id,)
            ).fetchone()
            if exists is None:
                raise KeyError(evidence.memory_id)
            conn.execute(
                """
                INSERT INTO memory_evidence
                    (id, memory_id, stance, source_type, session_id, event_seq,
                     speaker_role, excerpt, excerpt_hash, weight, observed_at, note)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    evidence.id,
                    evidence.memory_id,
                    evidence.stance,
                    evidence.source_type,
                    evidence.session_id,
                    evidence.event_seq,
                    evidence.speaker_role,
                    evidence.excerpt,
                    evidence.excerpt_hash,
                    float(evidence.weight),
                    _ts(evidence.observed_at),
                    evidence.note,
                ),
            )
        return evidence

    def list_links(self, memory_id: str) -> list[MemoryLink]:
        with self._use_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM memory_links WHERE from_id = %s OR to_id = %s ORDER BY created_at ASC",
                (memory_id, memory_id),
            ).fetchall()
        return [
            MemoryLink(
                from_id=str(row["from_id"]),
                to_id=str(row["to_id"]),
                relation=str(row["relation"]),
                weight=float(row.get("weight") or 1.0),
                created_at=_epoch(row.get("created_at")) or 0.0,
            )
            for row in rows
        ]

    def add_link(self, link: MemoryLink) -> MemoryLink:
        with self._use_conn() as conn:
            conn.execute(
                """
                INSERT INTO memory_links (from_id, to_id, relation, weight, created_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (from_id, to_id, relation) DO NOTHING
                """,
                (
                    link.from_id,
                    link.to_id,
                    link.relation,
                    float(link.weight),
                    _ts(link.created_at or self._now()),
                ),
            )
        return link

    def list_events(
        self, memory_id: str | None = None, *, limit: int = 100
    ) -> list[MemoryEventRecord]:
        with self._use_conn() as conn:
            if memory_id is None:
                rows = conn.execute(
                    "SELECT * FROM memory_events ORDER BY seq DESC LIMIT %s",
                    (max(0, int(limit)),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM memory_events WHERE memory_id = %s ORDER BY seq DESC LIMIT %s",
                    (memory_id, max(0, int(limit))),
                ).fetchall()
        records = [
            MemoryEventRecord(
                seq=int(row["seq"]),
                event_id=str(row["event_id"]),
                memory_id=None if row.get("memory_id") is None else str(row["memory_id"]),
                event_type=str(row["event_type"]),
                payload=_as_dict(row.get("payload")),
                actor=str(row.get("actor") or "pipeline"),
                created_at=_epoch(row.get("created_at")) or 0.0,
                idempotency_key=row.get("idempotency_key"),
            )
            for row in rows
        ]
        records.reverse()
        return records

    def list_revisions(self, memory_id: str) -> list[RevisionRecord]:
        with self._use_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM memory_revisions WHERE memory_id = %s ORDER BY revision ASC",
                (memory_id,),
            ).fetchall()
        return [_revision_from_row(row) for row in rows]

    def enqueue_job(
        self,
        job_type: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str | None = None,
        run_after: float | None = None,
        max_attempts: int = 3,
    ) -> tuple[MemoryJob, bool]:
        now = self._now()
        with self._use_conn() as conn:
            if idempotency_key:
                existing = conn.execute(
                    "SELECT * FROM memory_jobs WHERE idempotency_key = %s",
                    (idempotency_key,),
                ).fetchone()
                if existing is not None:
                    return _job_from_row(existing), False
            job_id = uuid.uuid4().hex
            row = conn.execute(
                """
                INSERT INTO memory_jobs
                    (id, job_type, payload, status, attempts, max_attempts, run_after,
                     idempotency_key, created_at, updated_at)
                VALUES (%s, %s, %s::jsonb, 'queued', 0, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                (
                    job_id,
                    job_type,
                    _json(payload),
                    max(1, int(max_attempts)),
                    _ts(now if run_after is None else run_after),
                    idempotency_key,
                    _ts(now),
                    _ts(now),
                ),
            ).fetchone()
        return _job_from_row(row), True

    def claim_job(self, worker_id: str, *, lease_seconds: float) -> MemoryJob | None:
        now = self._now()
        with self._use_conn() as conn:
            row = conn.execute(
                """
                WITH candidate AS (
                    SELECT id FROM memory_jobs
                    WHERE attempts < max_attempts
                      AND (
                        (status IN ('queued', 'failed') AND (run_after IS NULL OR run_after <= %s))
                        OR (status = 'running' AND locked_until IS NOT NULL AND locked_until < %s)
                      )
                    ORDER BY COALESCE(run_after, created_at), created_at, id
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                )
                UPDATE memory_jobs j
                SET status = 'running', attempts = attempts + 1,
                    locked_until = %s, locked_by = %s, updated_at = %s
                FROM candidate WHERE j.id = candidate.id
                RETURNING j.*
                """,
                (_ts(now), _ts(now), _ts(now + lease_seconds), worker_id, _ts(now)),
            ).fetchone()
        return _job_from_row(row) if row is not None else None

    def complete_job(self, job_id: str) -> None:
        with self._use_conn() as conn:
            conn.execute(
                "UPDATE memory_jobs SET status = 'done', locked_until = NULL, updated_at = %s WHERE id = %s",
                (_ts(self._now()), job_id),
            )

    def fail_job(
        self, job_id: str, error: str, *, retry_after: float | None = None
    ) -> None:
        now = self._now()
        with self._use_conn() as conn:
            row = conn.execute(
                "SELECT attempts, max_attempts FROM memory_jobs WHERE id = %s FOR UPDATE",
                (job_id,),
            ).fetchone()
            if row is None:
                return
            attempts = int(row.get("attempts") or 0)
            max_attempts = int(row.get("max_attempts") or 1)
            if attempts >= max_attempts:
                conn.execute(
                    "UPDATE memory_jobs SET status = 'dead', last_error = %s, locked_until = NULL, updated_at = %s WHERE id = %s",
                    (error[:1000], _ts(now), job_id),
                )
            else:
                delay = retry_after if retry_after is not None else min(300.0, 5.0 * (2 ** max(0, attempts - 1)))
                conn.execute(
                    "UPDATE memory_jobs SET status = 'failed', last_error = %s, run_after = %s, locked_until = NULL, updated_at = %s WHERE id = %s",
                    (error[:1000], _ts(now + max(0.0, float(delay))), _ts(now), job_id),
                )

    def retry_job(self, job_id: str) -> MemoryJob | None:
        now = self._now()
        with self._use_conn() as conn:
            row = conn.execute(
                """
                UPDATE memory_jobs
                SET status = 'queued', attempts = 0, last_error = NULL,
                    locked_until = NULL, locked_by = NULL, run_after = %s, updated_at = %s
                WHERE id = %s AND status IN ('failed', 'dead')
                RETURNING *
                """,
                (_ts(now), _ts(now), job_id),
            ).fetchone()
        return _job_from_row(row) if row is not None else None

    def list_jobs(
        self, *, status: str | None = None, limit: int = 100
    ) -> list[MemoryJob]:
        with self._use_conn() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM memory_jobs WHERE status = %s ORDER BY created_at DESC LIMIT %s",
                    (status, max(0, int(limit))),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM memory_jobs ORDER BY created_at DESC LIMIT %s",
                    (max(0, int(limit)),),
                ).fetchall()
        return [_job_from_row(row) for row in rows]

    def search_lexical(
        self,
        query: str,
        filter: MemoryFilter,
        *,
        limit: int,
    ) -> list[tuple[MemoryItem, float]]:
        normalized = " ".join((query or "").split()).lower()
        if not normalized:
            return []
        where_sql, where_params = self._where(filter)
        like = f"%{_like_escape(normalized)}%"
        sql = f"""
            SELECT {_COLUMN_SQL},
                   GREATEST(similarity(m.search_text, %s),
                            CASE WHEN m.search_text ILIKE %s ESCAPE '\\' THEN 1.0 ELSE 0.0 END) AS lex_score
            FROM memory_items m
            WHERE {where_sql}
              AND (m.search_text ILIKE %s ESCAPE '\\' OR similarity(m.search_text, %s) >= 0.10)
            ORDER BY lex_score DESC, m.updated_at DESC, m.id ASC
            LIMIT %s
        """
        params = [normalized, like, *where_params, like, normalized, max(0, int(limit))]
        with self._use_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [(_item_from_row(row), float(row["lex_score"])) for row in rows]

    def search_vector(
        self,
        query_embedding: Sequence[float],
        filter: MemoryFilter,
        *,
        limit: int,
        model_key: str,
    ) -> list[tuple[MemoryItem, float]]:
        where_sql, where_params = self._where(filter, alias="m")
        vector = _vector_literal(query_embedding)
        sql = f"""
            SELECT {_COLUMN_SQL_M}, 1 - (e.embedding <=> %s::vector) AS sim
            FROM memory_items m
            JOIN memory_embeddings e ON e.memory_id = m.id
            WHERE e.model_key = %s AND {where_sql}
            ORDER BY e.embedding <=> %s::vector
            LIMIT %s
        """
        params = [vector, model_key, *where_params, vector, max(0, int(limit))]
        with self._use_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [(_item_from_row(row), float(row["sim"])) for row in rows]

    def upsert_embedding(
        self,
        memory_id: str,
        model_key: str,
        dimension: int,
        embedding: Sequence[float],
        content_hash: str,
    ) -> None:
        if len(embedding) != dimension:
            raise ValueError(f"embedding dimension mismatch: {len(embedding)} != {dimension}")
        with self._use_conn() as conn:
            conn.execute(
                """
                INSERT INTO memory_embeddings (memory_id, model_key, dimension, embedding, content_hash, created_at)
                VALUES (%s, %s, %s, %s::vector, %s, now())
                ON CONFLICT (memory_id, model_key) DO UPDATE SET
                    dimension = EXCLUDED.dimension,
                    embedding = EXCLUDED.embedding,
                    content_hash = EXCLUDED.content_hash,
                    created_at = now()
                """,
                (memory_id, model_key, int(dimension), _vector_literal(embedding), content_hash),
            )

    def get_embedding(self, memory_id: str, model_key: str) -> list[float] | None:
        with self._use_conn() as conn:
            row = conn.execute(
                "SELECT embedding::text AS embedding FROM memory_embeddings WHERE memory_id = %s AND model_key = %s",
                (memory_id, model_key),
            ).fetchone()
        if row is None:
            return None
        raw = row.get("embedding")
        if isinstance(raw, str):
            try:
                value = json.loads(raw)
                return [float(item) for item in value] if isinstance(value, list) else None
            except json.JSONDecodeError:
                return None
        return [float(item) for item in raw] if isinstance(raw, (list, tuple)) else None

    def delete_embedding(self, memory_id: str) -> None:
        with self._use_conn() as conn:
            conn.execute("DELETE FROM memory_embeddings WHERE memory_id = %s", (memory_id,))

    def memory_ids_for_session(self, session_id: str) -> list[str]:
        with self._use_conn() as conn:
            rows = conn.execute(
                """
                SELECT id::text AS id FROM memory_items WHERE origin_session_id = %s
                UNION
                SELECT memory_id::text AS id FROM memory_evidence WHERE session_id = %s
                ORDER BY id
                """,
                (session_id, session_id),
            ).fetchall()
        return [str(row["id"]) for row in rows]

    def delete_evidence_for_session(self, session_id: str) -> None:
        with self._use_conn() as conn:
            conn.execute("DELETE FROM memory_evidence WHERE session_id = %s", (session_id,))

    def clear_evidence_excerpts(self, memory_id: str) -> None:
        with self._use_conn() as conn:
            conn.execute(
                "UPDATE memory_evidence SET excerpt = NULL, excerpt_hash = NULL WHERE memory_id = %s",
                (memory_id,),
            )

    def mark_accessed(self, memory_ids: Sequence[str], now: float) -> None:
        if not memory_ids:
            return
        with self._use_conn() as conn:
            conn.execute(
                "UPDATE memory_items SET access_count = access_count + 1, last_accessed_at = %s WHERE id::text = ANY(%s)",
                (_ts(now), list(memory_ids)),
            )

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
        with self._use_conn() as conn:
            conn.execute(
                """
                INSERT INTO memory_recall_log
                    (session_id, trigger, query_hash, scope_summary, returned_ids,
                     latency_ms, vector_used, rerank_used, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    session_id,
                    trigger,
                    query_hash,
                    scope_summary,
                    list(returned_ids),
                    int(latency_ms),
                    bool(vector_used),
                    bool(rerank_used),
                    _ts(now),
                ),
            )

    def status_counts(self) -> dict[str, Any]:
        with self._use_conn() as conn:
            kind_rows = conn.execute(
                "SELECT kind, count(*) AS count FROM memory_items GROUP BY kind ORDER BY kind"
            ).fetchall()
            status_rows = conn.execute(
                "SELECT status, count(*) AS count FROM memory_items GROUP BY status ORDER BY status"
            ).fetchall()
            evidence = conn.execute("SELECT count(*) AS count FROM memory_evidence").fetchone()
            embeddings = conn.execute("SELECT count(*) AS count FROM memory_embeddings").fetchone()
            revisions = conn.execute("SELECT count(*) AS count FROM memory_revisions").fetchone()
            job_rows = conn.execute(
                "SELECT status, count(*) AS count FROM memory_jobs GROUP BY status ORDER BY status"
            ).fetchall()
        return {
            "items": sum(int(row["count"]) for row in kind_rows),
            "byKind": {str(row["kind"]): int(row["count"]) for row in kind_rows},
            "byStatus": {str(row["status"]): int(row["count"]) for row in status_rows},
            "jobs": {str(row["status"]): int(row["count"]) for row in job_rows},
            "evidence": int(evidence["count"]) if evidence else 0,
            "embeddings": int(embeddings["count"]) if embeddings else 0,
            "revisions": int(revisions["count"]) if revisions else 0,
        }

    def close(self) -> None:
        pass


__all__ = ["PostgresMemoryStore"]
