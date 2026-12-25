from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

MEMORY_KINDS = (
    "episode",
    "fact",
    "reflection",
    "persona",
    "relationship",
    "procedure",
    "prospective",
    "affect",
    "summary",
)
FACT_TYPES = (
    "preference",
    "habit",
    "opinion",
    "reading_state",
    "event",
    "relationship_observation",
    "context",
)
SUBJECTS = ("reader", "companion", "relationship", "conversation")
SCOPE_KINDS = ("global", "book", "session")
STATUSES = (
    "candidate",
    "pending",
    "active",
    "confirmed",
    "disputed",
    "superseded",
    "archived",
    "purged",
)
SOURCE_TYPES = (
    "session_user",
    "session_assistant",
    "user_confirmation",
    "user_dispute",
    "system_rule",
    "imported",
)
EPISTEMIC_TYPES = (
    "reported",
    "observed",
    "inferred",
    "evaluative",
    "assistant_disclosure",
)
STANCES = ("support", "challenge")
LINK_RELATIONS = (
    "derived_from",
    "supersedes",
    "contradicts",
    "related_to",
    "part_of",
)
JOB_TYPES = (
    "extract_turn",
    "reflect_batch",
    "summarize_episodes",
    "merge_decision",
    "promote_reflection",
    "embed_item",
    "decay_scan",
    "session_cleanup",
    "backfill_embeddings",
)
JOB_STATUSES = ("queued", "running", "done", "failed", "dead")


@dataclass
class MemoryItem:
    id: str
    kind: str
    scope_kind: str
    subject: str
    content: str
    status: str = "candidate"
    fact_type: str | None = None
    book_id: str | None = None
    origin_session_id: str | None = None
    title: str = ""
    details: dict[str, Any] = field(default_factory=dict)
    source_type: str = "session_user"
    epistemic_type: str = "reported"
    importance: float = 0.5
    confidence: float = 0.5
    valence: float | None = None
    arousal: float | None = None
    support_score: float = 0.0
    challenge_score: float = 0.0
    evidence_count: int = 0
    event_time: float | None = None
    created_at: float = 0.0
    updated_at: float = 0.0
    last_accessed_at: float | None = None
    access_count: int = 0
    supersedes_id: str | None = None
    superseded_by: str | None = None
    archived_at: float | None = None
    purged_at: float | None = None
    content_hash: str = ""
    search_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            field_name: getattr(self, field_name)
            for field_name in self.__dataclass_fields__
        }


@dataclass
class EvidenceRecord:
    memory_id: str
    stance: str = "support"
    source_type: str = "session_user"
    session_id: str | None = None
    event_seq: int | None = None
    speaker_role: str | None = None
    excerpt: str | None = None
    excerpt_hash: str | None = None
    weight: float = 0.5
    observed_at: float = 0.0
    note: str | None = None
    id: str = ""


@dataclass
class MemoryLink:
    from_id: str
    to_id: str
    relation: str
    weight: float = 1.0
    created_at: float = 0.0


@dataclass
class MemoryEventRecord:
    event_id: str
    event_type: str
    payload: dict[str, Any]
    actor: str = "pipeline"
    memory_id: str | None = None
    created_at: float = 0.0
    idempotency_key: str | None = None
    seq: int | None = None


@dataclass
class MemoryJob:
    id: str
    job_type: str
    payload: dict[str, Any]
    status: str = "queued"
    attempts: int = 0
    max_attempts: int = 3
    run_after: float | None = None
    locked_until: float | None = None
    last_error: str | None = None
    idempotency_key: str | None = None
    created_at: float = 0.0
    updated_at: float = 0.0


@dataclass
class RevisionRecord:
    memory_id: str
    revision: int
    before: dict[str, Any]
    after: dict[str, Any]
    actor: str = "user"
    reason: str | None = None
    created_at: float = 0.0
    id: str = ""


@dataclass(frozen=True)
class MemoryFilter:
    scope_kinds: tuple[str, ...] = ("global",)
    book_id: str | None = None
    session_id: str | None = None
    kinds: tuple[str, ...] = ()
    statuses: tuple[str, ...] = ("active", "confirmed")
    time_from: float | None = None
    time_to: float | None = None
    updated_before: float | None = None
    exclude_ids: tuple[str, ...] = ()
    exclude_origin_session_id: str | None = None
    origin_session_id: str | None = None
    subject: str | None = None


@dataclass(frozen=True)
class RecallQuery:
    query: str
    scope_kinds: tuple[str, ...] = ("global",)
    book_id: str | None = None
    session_id: str | None = None
    kinds: tuple[str, ...] = ()
    include_pending: bool = False
    include_disputed: bool = False
    time_from: float | None = None
    time_to: float | None = None
    limit: int = 8
    trigger: str = "tool"
    exclude_origin_session_id: str | None = None
    exclude_ids: tuple[str, ...] = ()


@dataclass
class RecallHit:
    item: MemoryItem
    score: float
    components: dict[str, float] = field(default_factory=dict)


@dataclass
class RecallResult:
    hits: list[RecallHit]
    degraded: list[str] = field(default_factory=list)
    used_vector: bool = False
    used_rerank: bool = False
    latency_ms: int = 0


@dataclass(frozen=True)
class RetrievalPolicy:
    rrf_k: int = 60
    lexical_limit: int = 40
    vector_limit: int = 40
    vector_min_score: float = 0.75
    rerank_limit: int = 24
    explicit_limit: int = 8
    passive_limit: int = 2
    passive_cooldown_turns: int = 8
    stable_extra_limit: int = 4
    context_max_tokens: int = 1200
    item_max_tokens: int = 240
    context_cache_ttl_s: float = 300.0
    evidence_half_life_days: float = 30.0
    evidence_cap: float = 4.0
    recency_half_life_days: float = 30.0
    pending_weight: float = 0.7
    weight_rerank: float = 0.55
    weight_rrf: float = 0.20
    weight_evidence: float = 0.10
    weight_recency: float = 0.10
    weight_importance: float = 0.05


__all__ = [
    "EPISTEMIC_TYPES",
    "FACT_TYPES",
    "JOB_STATUSES",
    "JOB_TYPES",
    "LINK_RELATIONS",
    "MEMORY_KINDS",
    "SCOPE_KINDS",
    "SOURCE_TYPES",
    "STANCES",
    "STATUSES",
    "SUBJECTS",
    "EvidenceRecord",
    "MemoryEventRecord",
    "MemoryFilter",
    "MemoryItem",
    "MemoryJob",
    "MemoryLink",
    "RecallHit",
    "RecallQuery",
    "RecallResult",
    "RetrievalPolicy",
    "RevisionRecord",
]
