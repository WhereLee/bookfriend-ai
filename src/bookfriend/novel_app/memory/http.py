from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Body, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ...harness.memory.types import (
    MEMORY_KINDS,
    STATUSES,
    EvidenceRecord,
    MemoryFilter,
    MemoryItem,
    MemoryLink,
    RevisionRecord,
)
from .config import MemoryConfig
from .errors import MemoryError, MemoryNotConfiguredError, MemoryNotFoundError, MemoryUnavailableError
from .runtime import MemoryRuntime

API_PREFIX = "/api/memory"


class FeedbackRequest(BaseModel):
    decision: Literal["confirm", "dispute"]
    note: str | None = None


class CreateMemoryRequest(BaseModel):
    kind: str
    scopeKind: str = "global"
    content: str
    bookId: str | None = None
    subject: str | None = None
    title: str = ""
    details: dict[str, Any] = Field(default_factory=dict)
    importance: float = 0.7
    confidence: float = 0.8


def _iso(timestamp: float | None) -> str | None:
    if timestamp is None:
        return None
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()


def _parse_before(value: str | None) -> float | None:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise MemoryError(
            "before must be an ISO datetime",
            code="MEMORY_INVALID_REQUEST",
            status_code=400,
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _item_payload(item: MemoryItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "kind": item.kind,
        "factType": item.fact_type,
        "scopeKind": item.scope_kind,
        "bookId": item.book_id,
        "originSessionId": item.origin_session_id,
        "subject": item.subject,
        "title": item.title,
        "content": item.content,
        "details": item.details,
        "status": item.status,
        "sourceType": item.source_type,
        "epistemicType": item.epistemic_type,
        "importance": item.importance,
        "confidence": item.confidence,
        "valence": item.valence,
        "arousal": item.arousal,
        "supportScore": item.support_score,
        "challengeScore": item.challenge_score,
        "evidenceCount": item.evidence_count,
        "eventTime": _iso(item.event_time),
        "createdAt": _iso(item.created_at),
        "updatedAt": _iso(item.updated_at),
        "lastAccessedAt": _iso(item.last_accessed_at),
        "accessCount": item.access_count,
        "supersedesId": item.supersedes_id,
        "supersededBy": item.superseded_by,
        "archivedAt": _iso(item.archived_at),
        "purgedAt": _iso(item.purged_at),
    }


def _evidence_payload(record: EvidenceRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "memoryId": record.memory_id,
        "stance": record.stance,
        "sourceType": record.source_type,
        "sessionId": record.session_id,
        "eventSeq": record.event_seq,
        "speakerRole": record.speaker_role,
        "excerpt": record.excerpt,
        "weight": record.weight,
        "observedAt": _iso(record.observed_at),
        "note": record.note,
    }


def _link_payload(link: MemoryLink) -> dict[str, Any]:
    return {
        "fromId": link.from_id,
        "toId": link.to_id,
        "relation": link.relation,
        "weight": link.weight,
        "createdAt": _iso(link.created_at),
    }


def _revision_payload(revision: RevisionRecord) -> dict[str, Any]:
    return {
        "id": revision.id,
        "memoryId": revision.memory_id,
        "revision": revision.revision,
        "before": revision.before,
        "after": revision.after,
        "actor": revision.actor,
        "reason": revision.reason,
        "createdAt": _iso(revision.created_at),
    }


def memory_error_response(error: MemoryError) -> JSONResponse:
    return JSONResponse(
        status_code=error.status_code,
        content={
            "detail": str(error),
            "error": {
                "code": error.code,
                "message": str(error),
                "retryable": bool(error.retryable),
            },
        },
    )


def _split(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(part.strip() for part in value.split(",") if part.strip())


def create_memory_router(
    runtime: MemoryRuntime | None,
    config: MemoryConfig | None = None,
) -> APIRouter:
    router = APIRouter()

    def require_runtime() -> MemoryRuntime:
        if runtime is None:
            raise MemoryNotConfiguredError("memory is not enabled")
        return runtime

    def service():
        return require_runtime().service

    @router.get(f"{API_PREFIX}/status")
    def memory_status() -> Any:
        if runtime is None:
            resolved = config or MemoryConfig()
            return {
                **resolved.public_summary(),
                "ready": False,
                "attached": False,
                "workerRunning": False,
                "error": (
                    resolved.validation_error()
                    if resolved.enabled
                    else "memory disabled"
                ),
            }
        return runtime.status()

    @router.get(f"{API_PREFIX}/items")
    def list_memory_items(
        scopeKind: str | None = Query(default=None),
        bookId: str | None = Query(default=None),
        kind: str | None = Query(default=None),
        status: str | None = Query(default=None),
        q: str | None = Query(default=None),
        before: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> Any:
        try:
            svc = service()
            kinds = _split(kind)
            statuses = _split(status)
            if any(item not in MEMORY_KINDS for item in kinds):
                raise MemoryError("invalid kind", code="MEMORY_INVALID_REQUEST", status_code=400)
            if any(item not in STATUSES for item in statuses):
                raise MemoryError("invalid status", code="MEMORY_INVALID_REQUEST", status_code=400)
            scopes = _split(scopeKind) or ("global", "book", "session")
            if any(item not in {"global", "book", "session"} for item in scopes):
                raise MemoryError("invalid scopeKind", code="MEMORY_INVALID_REQUEST", status_code=400)
            filter = MemoryFilter(
                scope_kinds=scopes,
                book_id=bookId.strip() if isinstance(bookId, str) and bookId.strip() else None,
                kinds=kinds,
                statuses=statuses or STATUSES,
                updated_before=_parse_before(before),
            )
            if isinstance(q, str) and q.strip():
                rows = svc.store.search_lexical(q.strip(), filter, limit=limit)
                items = [item for item, _score in rows]
            else:
                items = svc.store.list_items(filter, limit=limit)
            next_before = None
            if len(items) == limit and items:
                stamp = items[-1].updated_at or items[-1].created_at
                if stamp is not None:
                    next_before = _iso(max(0.0, float(stamp) - 1e-6))
            return {
                "items": [_item_payload(item) for item in items],
                "nextBefore": next_before,
            }
        except MemoryError as exc:
            return memory_error_response(exc)
        except Exception:  # noqa: BLE001 - runtime failure returns unified envelope
            return memory_error_response(MemoryUnavailableError("memory store unavailable"))

    @router.post(f"{API_PREFIX}/items")
    def create_memory_item(body: CreateMemoryRequest) -> Any:
        try:
            item = service().create_manual_item(
                kind=body.kind,
                scope_kind=body.scopeKind,
                content=body.content,
                book_id=body.bookId,
                subject=body.subject,
                title=body.title,
                details=body.details,
                importance=body.importance,
                confidence=body.confidence,
                actor="user",
            )
            return {"item": _item_payload(item)}
        except (ValueError, TypeError) as exc:
            return memory_error_response(
                MemoryError(str(exc), code="MEMORY_INVALID_REQUEST", status_code=400)
            )
        except MemoryError as exc:
            return memory_error_response(exc)
        except Exception:  # noqa: BLE001
            return memory_error_response(MemoryUnavailableError("memory store unavailable"))

    @router.get(f"{API_PREFIX}/items/{{memory_id}}/revisions")
    def list_memory_revisions(memory_id: str) -> Any:
        try:
            svc = service()
            if svc.get_item(memory_id) is None:
                raise MemoryNotFoundError("memory item not found")
            return {
                "revisions": [
                    _revision_payload(row) for row in svc.list_revisions(memory_id)
                ]
            }
        except MemoryError as exc:
            return memory_error_response(exc)
        except Exception:  # noqa: BLE001
            return memory_error_response(MemoryUnavailableError("memory store unavailable"))

    @router.get(f"{API_PREFIX}/items/{{memory_id}}")
    def get_memory_item(memory_id: str) -> Any:
        try:
            svc = service()
            item = svc.get_item(memory_id)
            if item is None:
                raise MemoryNotFoundError("memory item not found")
            return {
                "item": _item_payload(item),
                "evidence": [_evidence_payload(row) for row in svc.list_evidence(memory_id)],
                "revisions": [_revision_payload(row) for row in svc.list_revisions(memory_id)],
                "links": [
                    _link_payload(link)
                    for link in svc.store.list_links(memory_id)
                ],
            }
        except MemoryError as exc:
            return memory_error_response(exc)
        except Exception:  # noqa: BLE001
            return memory_error_response(MemoryUnavailableError("memory store unavailable"))

    @router.patch(f"{API_PREFIX}/items/{{memory_id}}")
    def patch_memory_item(memory_id: str, changes: dict[str, Any] = Body(...)) -> Any:
        try:
            updated = service().patch_item(memory_id, changes, actor="user", reason="manual edit")
            return {"item": _item_payload(updated)}
        except KeyError:
            return memory_error_response(MemoryNotFoundError("memory item not found"))
        except (ValueError, TypeError) as exc:
            return memory_error_response(
                MemoryError(str(exc), code="MEMORY_INVALID_REQUEST", status_code=400)
            )
        except MemoryError as exc:
            return memory_error_response(exc)
        except Exception:  # noqa: BLE001
            return memory_error_response(MemoryUnavailableError("memory store unavailable"))

    @router.post(f"{API_PREFIX}/items/{{memory_id}}/feedback")
    def feedback_memory_item(memory_id: str, body: FeedbackRequest) -> Any:
        try:
            updated = service().feedback(memory_id, body.decision, note=body.note, actor="user")
            return {"item": _item_payload(updated)}
        except KeyError:
            return memory_error_response(MemoryNotFoundError("memory item not found"))
        except MemoryError as exc:
            return memory_error_response(exc)
        except Exception:  # noqa: BLE001
            return memory_error_response(MemoryUnavailableError("memory store unavailable"))

    @router.post(f"{API_PREFIX}/items/{{memory_id}}/archive")
    def archive_memory_item(memory_id: str) -> Any:
        try:
            return {"item": _item_payload(service().archive_item(memory_id, actor="user"))}
        except KeyError:
            return memory_error_response(MemoryNotFoundError("memory item not found"))
        except MemoryError as exc:
            return memory_error_response(exc)
        except Exception:  # noqa: BLE001
            return memory_error_response(MemoryUnavailableError("memory store unavailable"))

    @router.post(f"{API_PREFIX}/items/{{memory_id}}/restore")
    def restore_memory_item(memory_id: str) -> Any:
        try:
            return {"item": _item_payload(service().restore_item(memory_id, actor="user"))}
        except KeyError:
            return memory_error_response(MemoryNotFoundError("memory item not found"))
        except MemoryError as exc:
            return memory_error_response(exc)
        except Exception:  # noqa: BLE001
            return memory_error_response(MemoryUnavailableError("memory store unavailable"))

    @router.post(f"{API_PREFIX}/items/{{memory_id}}/pin")
    def pin_memory_item(memory_id: str) -> Any:
        try:
            return {
                "item": _item_payload(service().set_pinned(memory_id, True, actor="user"))
            }
        except KeyError:
            return memory_error_response(MemoryNotFoundError("memory item not found"))
        except MemoryError as exc:
            return memory_error_response(exc)
        except Exception:  # noqa: BLE001
            return memory_error_response(MemoryUnavailableError("memory store unavailable"))

    @router.post(f"{API_PREFIX}/items/{{memory_id}}/unpin")
    def unpin_memory_item(memory_id: str) -> Any:
        try:
            return {
                "item": _item_payload(service().set_pinned(memory_id, False, actor="user"))
            }
        except KeyError:
            return memory_error_response(MemoryNotFoundError("memory item not found"))
        except MemoryError as exc:
            return memory_error_response(exc)
        except Exception:  # noqa: BLE001
            return memory_error_response(MemoryUnavailableError("memory store unavailable"))

    @router.post(f"{API_PREFIX}/items/{{memory_id}}/purge")
    def purge_memory_item(memory_id: str) -> Any:
        try:
            return {"item": _item_payload(service().purge_item(memory_id, actor="user"))}
        except KeyError:
            return memory_error_response(MemoryNotFoundError("memory item not found"))
        except MemoryError as exc:
            return memory_error_response(exc)
        except Exception:  # noqa: BLE001
            return memory_error_response(MemoryUnavailableError("memory store unavailable"))

    @router.get(f"{API_PREFIX}/jobs")
    def list_memory_jobs(
        status: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> Any:
        try:
            svc = service()
            jobs = svc.store.list_jobs(status=status, limit=limit)
            return {
                "jobs": [
                    {
                        "id": job.id,
                        "jobType": job.job_type,
                        "status": job.status,
                        "attempts": job.attempts,
                        "maxAttempts": job.max_attempts,
                        "lastError": job.last_error,
                        "createdAt": _iso(job.created_at),
                        "updatedAt": _iso(job.updated_at),
                    }
                    for job in jobs
                ]
            }
        except MemoryError as exc:
            return memory_error_response(exc)
        except Exception:  # noqa: BLE001
            return memory_error_response(MemoryUnavailableError("memory store unavailable"))

    @router.post(f"{API_PREFIX}/jobs/{{job_id}}/retry")
    def retry_memory_job(job_id: str) -> Any:
        try:
            job = service().store.retry_job(job_id)
            if job is None:
                return memory_error_response(MemoryNotFoundError("memory job not found or not retryable"))
            return {
                "job": {
                    "id": job.id,
                    "jobType": job.job_type,
                    "status": job.status,
                    "attempts": job.attempts,
                    "maxAttempts": job.max_attempts,
                    "lastError": job.last_error,
                    "createdAt": _iso(job.created_at),
                    "updatedAt": _iso(job.updated_at),
                }
            }
        except MemoryError as exc:
            return memory_error_response(exc)
        except Exception:  # noqa: BLE001
            return memory_error_response(MemoryUnavailableError("memory store unavailable"))

    return router


__all__ = ["API_PREFIX", "create_memory_router", "memory_error_response"]
