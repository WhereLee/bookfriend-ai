from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timezone
from typing import Any

_TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "memory_meta": ("key", "value", "updated_at"),
    "memory_items": (
        "id", "kind", "fact_type", "scope_kind", "book_id", "origin_session_id",
        "subject", "title", "content", "details", "status", "source_type",
        "epistemic_type", "importance", "confidence", "valence", "arousal",
        "support_score", "challenge_score", "evidence_count", "event_time",
        "created_at", "updated_at", "last_accessed_at", "access_count",
        "supersedes_id", "superseded_by", "archived_at", "purged_at",
        "content_hash", "search_text",
    ),
    "memory_evidence": (
        "id", "memory_id", "stance", "source_type", "session_id", "event_seq",
        "speaker_role", "excerpt", "excerpt_hash", "weight", "observed_at", "note",
    ),
    "memory_links": ("from_id", "to_id", "relation", "weight", "created_at"),
    "memory_events": (
        "seq", "event_id", "memory_id", "event_type", "payload", "actor",
        "created_at", "idempotency_key",
    ),
    "memory_embeddings": (
        "memory_id", "model_key", "dimension", "embedding", "content_hash", "created_at",
    ),
    "memory_jobs": (
        "id", "job_type", "payload", "status", "attempts", "max_attempts",
        "run_after", "locked_until", "locked_by", "last_error",
        "idempotency_key", "created_at", "updated_at",
    ),
    "memory_revisions": (
        "id", "memory_id", "revision", "before", "after", "actor", "reason", "created_at",
    ),
    "memory_recall_log": (
        "id", "session_id", "trigger", "query_hash", "scope_summary",
        "returned_ids", "latency_ms", "vector_used", "rerank_used", "created_at",
    ),
}
_TABLE_ORDER = (
    "memory_meta",
    "memory_items",
    "memory_evidence",
    "memory_links",
    "memory_events",
    "memory_embeddings",
    "memory_jobs",
    "memory_revisions",
    "memory_recall_log",
)
_TRUNCATE_ORDER = tuple(reversed(_TABLE_ORDER))


def _psycopg():
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("psycopg is required for memory backup") from exc
    return psycopg, dict_row


def _jsonable(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        if isinstance(value, datetime) and value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if hasattr(value, "tolist"):
        return _jsonable(value.tolist())
    if hasattr(value, "__float__") and not isinstance(value, (int, float, bool)):
        try:
            return float(value)
        except (TypeError, ValueError):
            pass
    return value


def export_memory_snapshot(dsn: str) -> dict[str, Any]:
    psycopg, dict_row = _psycopg()
    tables: dict[str, list[dict[str, Any]]] = {}
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        for name in _TABLE_ORDER:
            columns = list(_TABLE_COLUMNS[name])
            if name == "memory_embeddings":
                select = (
                    "SELECT memory_id, model_key, dimension, embedding::text AS embedding, "
                    "content_hash, created_at FROM memory_embeddings ORDER BY memory_id, model_key"
                )
            else:
                select = "SELECT " + ", ".join(columns) + f" FROM {name}"
                if name == "memory_items":
                    select += " ORDER BY created_at, id"
                elif name == "memory_events":
                    select += " ORDER BY seq"
                elif name == "memory_jobs":
                    select += " ORDER BY created_at, id"
                elif name == "memory_meta":
                    select += " ORDER BY key"
            rows = conn.execute(select).fetchall()
            tables[name] = [_jsonable(dict(row)) for row in rows]
    return {
        "schemaVersion": 1,
        "exportedAt": datetime.now(timezone.utc).isoformat(),
        "tables": tables,
    }


def _insert_row(conn: Any, table: str, row: dict[str, Any]) -> None:
    columns = list(_TABLE_COLUMNS[table])
    values = [row.get(column) for column in columns]
    json_columns = {"details", "payload", "before", "after"}
    if table == "memory_meta":
        json_columns.add("value")
    placeholders: list[str] = []
    for index, column in enumerate(columns):
        if column in json_columns:
            placeholders.append("%s::jsonb")
            values[index] = json.dumps(
                values[index] if values[index] is not None else {},
                ensure_ascii=False,
            )
        elif column == "embedding":
            placeholders.append("%s::vector")
        else:
            placeholders.append("%s")
    conn.execute(
        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join(placeholders)})",
        values,
    )


def restore_memory_snapshot(dsn: str, snapshot: dict[str, Any], *, replace: bool = True) -> dict[str, int]:
    if not isinstance(snapshot, dict) or snapshot.get("schemaVersion") != 1:
        raise ValueError("unsupported memory snapshot schema")
    tables = snapshot.get("tables")
    if not isinstance(tables, dict):
        raise ValueError("memory snapshot missing tables")
    psycopg, _dict_row = _psycopg()
    counts: dict[str, int] = {}
    with psycopg.connect(dsn) as conn:
        conn.execute("BEGIN")
        if replace:
            conn.execute("TRUNCATE " + ", ".join(_TRUNCATE_ORDER) + " CASCADE")
        for name in _TABLE_ORDER:
            rows = tables.get(name, [])
            if not isinstance(rows, list):
                raise ValueError(f"invalid table rows for {name}")
            count = 0
            if name == "memory_items":
                deferred: list[dict[str, Any]] = []
                for raw in rows:
                    if not isinstance(raw, dict):
                        continue
                    row = dict(raw)
                    supersedes = row.pop("supersedes_id", None)
                    superseded_by = row.pop("superseded_by", None)
                    deferred.append(
                        {
                            "id": row.get("id"),
                            "supersedes_id": supersedes,
                            "superseded_by": superseded_by,
                        }
                    )
                    _insert_row(conn, name, row)
                    count += 1
                for entry in deferred:
                    if entry["supersedes_id"] or entry["superseded_by"]:
                        conn.execute(
                            "UPDATE memory_items SET supersedes_id = %s, superseded_by = %s WHERE id = %s",
                            (entry["supersedes_id"], entry["superseded_by"], entry["id"]),
                        )
            else:
                for raw in rows:
                    if not isinstance(raw, dict):
                        continue
                    _insert_row(conn, name, raw)
                    count += 1
            counts[name] = count
        conn.execute(
            "SELECT setval(pg_get_serial_sequence('memory_events', 'seq'), COALESCE((SELECT MAX(seq) FROM memory_events), 0) + 1, false)"
        )
        conn.execute(
            "SELECT setval(pg_get_serial_sequence('memory_recall_log', 'id'), COALESCE((SELECT MAX(id) FROM memory_recall_log), 0) + 1, false)"
        )
        conn.commit()
    return counts


__all__ = ["export_memory_snapshot", "restore_memory_snapshot"]
