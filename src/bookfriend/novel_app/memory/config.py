from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

from ...harness.memory.types import RetrievalPolicy


def _text(env: Mapping[str, str], key: str, default: str = "") -> str:
    value = env.get(key)
    if value is None:
        return default
    return str(value).strip()


def _bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = _text(env, key)
    if not raw:
        return default
    lowered = raw.lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    return default


def _int(env: Mapping[str, str], key: str, default: int, *, minimum: int = 0) -> int:
    raw = _text(env, key)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def _float(env: Mapping[str, str], key: str, default: float, *, minimum: float = 0.0) -> float:
    raw = _text(env, key)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


@dataclass(frozen=True)
class MemoryConfig:
    enabled: bool = False
    pg_dsn: str = ""
    embedding_base_url: str = "http://127.0.0.1:9001"
    embedding_api_key: str = ""
    embedding_model: str = "bge-base-zh-v1.5"
    embedding_dim: int = 768
    rerank_model: str = "bge-reranker-base"
    embedding_timeout_s: float = 3.0
    embedding_background_timeout_s: float = 15.0
    rerank_timeout_s: float = 2.0
    chat_provider: str = ""
    chat_model: str = ""
    auto_recall: bool = True
    passive_max_items: int = 2
    passive_cooldown_turns: int = 8
    explicit_max_items: int = 8
    stable_extra_limit: int = 4
    context_max_tokens: int = 1200
    item_max_tokens: int = 240
    context_cache_ttl_s: float = 300.0
    lexical_limit: int = 40
    vector_limit: int = 40
    vector_min_score: float = 0.75
    rerank_limit: int = 24
    rrf_k: int = 60
    worker_poll_s: float = 1.0
    worker_lease_s: float = 120.0
    job_max_attempts: int = 3
    max_content_chars: int = 4000
    max_prompt_tokens: int = 6000
    extraction_max_tokens: int = 1536
    reflection_max_tokens: int = 1024
    merge_max_tokens: int = 512
    llm_timeout_s: float = 45.0
    reflection_min_facts: int = 8
    summary_min_episodes: int = 5
    summary_max_tokens: int = 512
    affect_ttl_days: float = 7.0
    reflection_confirm_min_net: float = 1.0
    reflection_confirm_min_independent_sessions: int = 2
    promotion_min_net: float = 1.0
    promotion_min_evidence: int = 2
    promotion_min_independent_sessions: int = 2
    decay_archive_net_threshold: float = 0.15
    decay_archive_min_age_days: float = 45.0
    maintenance_interval_hours: float = 24.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "MemoryConfig":
        source = os.environ if env is None else env
        return cls(
            enabled=_bool(source, "HARNESS_MEMORY_ENABLED", False),
            pg_dsn=_text(source, "HARNESS_MEMORY_PG_DSN"),
            embedding_base_url=_text(
                source, "HARNESS_MEMORY_EMBEDDING_BASE_URL", "http://127.0.0.1:9001"
            ).rstrip("/"),
            embedding_api_key=_text(source, "HARNESS_MEMORY_EMBEDDING_API_KEY"),
            embedding_model=_text(
                source, "HARNESS_MEMORY_EMBEDDING_MODEL", "bge-base-zh-v1.5"
            ),
            embedding_dim=_int(source, "HARNESS_MEMORY_EMBEDDING_DIM", 768, minimum=1),
            rerank_model=_text(
                source, "HARNESS_MEMORY_RERANK_MODEL", "bge-reranker-base"
            ),
            embedding_timeout_s=_float(
                source, "HARNESS_MEMORY_EMBEDDING_TIMEOUT_S", 3.0, minimum=0.1
            ),
            embedding_background_timeout_s=_float(
                source, "HARNESS_MEMORY_EMBEDDING_BACKGROUND_TIMEOUT_S", 15.0, minimum=0.1
            ),
            rerank_timeout_s=_float(
                source, "HARNESS_MEMORY_RERANK_TIMEOUT_S", 2.0, minimum=0.1
            ),
            chat_provider=_text(source, "HARNESS_MEMORY_CHAT_PROVIDER"),
            chat_model=_text(source, "HARNESS_MEMORY_CHAT_MODEL"),
            auto_recall=_bool(source, "HARNESS_MEMORY_AUTO_RECALL", True),
            passive_max_items=_int(
                source, "HARNESS_MEMORY_PASSIVE_MAX_ITEMS", 2, minimum=0
            ),
            explicit_max_items=_int(
                source, "HARNESS_MEMORY_EXPLICIT_MAX_ITEMS", 8, minimum=1
            ),
            stable_extra_limit=_int(
                source, "HARNESS_MEMORY_STABLE_EXTRA_LIMIT", 4, minimum=0
            ),
            context_max_tokens=_int(
                source, "HARNESS_MEMORY_CONTEXT_MAX_TOKENS", 1200, minimum=100
            ),
            item_max_tokens=_int(
                source, "HARNESS_MEMORY_ITEM_MAX_TOKENS", 240, minimum=20
            ),
            context_cache_ttl_s=_float(
                source, "HARNESS_MEMORY_CONTEXT_CACHE_TTL_S", 300.0, minimum=0.0
            ),
            lexical_limit=_int(source, "HARNESS_MEMORY_LEXICAL_LIMIT", 40, minimum=1),
            vector_limit=_int(source, "HARNESS_MEMORY_VECTOR_LIMIT", 40, minimum=1),
            vector_min_score=_float(
                source, "HARNESS_MEMORY_VECTOR_MIN_SCORE", 0.75, minimum=0.0
            ),
            rerank_limit=_int(source, "HARNESS_MEMORY_RERANK_LIMIT", 24, minimum=0),
            rrf_k=_int(source, "HARNESS_MEMORY_RRF_K", 60, minimum=1),
            passive_cooldown_turns=_int(
                source, "HARNESS_MEMORY_PASSIVE_COOLDOWN_TURNS", 8, minimum=0
            ),
            worker_poll_s=_float(source, "HARNESS_MEMORY_WORKER_POLL_S", 1.0, minimum=0.1),
            worker_lease_s=_float(source, "HARNESS_MEMORY_WORKER_LEASE_S", 120.0, minimum=1.0),
            job_max_attempts=_int(source, "HARNESS_MEMORY_JOB_MAX_ATTEMPTS", 3, minimum=1),
            max_content_chars=_int(source, "HARNESS_MEMORY_MAX_CONTENT_CHARS", 4000, minimum=100),
            max_prompt_tokens=_int(source, "HARNESS_MEMORY_MAX_PROMPT_TOKENS", 6000, minimum=500),
            extraction_max_tokens=_int(
                source, "HARNESS_MEMORY_EXTRACTION_MAX_TOKENS", 1536, minimum=128
            ),
            reflection_max_tokens=_int(
                source, "HARNESS_MEMORY_REFLECTION_MAX_TOKENS", 1024, minimum=128
            ),
            merge_max_tokens=_int(
                source, "HARNESS_MEMORY_MERGE_MAX_TOKENS", 512, minimum=64
            ),
            llm_timeout_s=_float(source, "HARNESS_MEMORY_LLM_TIMEOUT_S", 45.0, minimum=1.0),
            reflection_min_facts=_int(
                source, "HARNESS_MEMORY_REFLECTION_MIN_FACTS", 8, minimum=1
            ),
            summary_min_episodes=_int(
                source, "HARNESS_MEMORY_SUMMARY_MIN_EPISODES", 5, minimum=1
            ),
            summary_max_tokens=_int(
                source, "HARNESS_MEMORY_SUMMARY_MAX_TOKENS", 512, minimum=64
            ),
            affect_ttl_days=_float(
                source, "HARNESS_MEMORY_AFFECT_TTL_DAYS", 7.0, minimum=0.0
            ),
            reflection_confirm_min_net=_float(
                source, "HARNESS_MEMORY_REFLECTION_CONFIRM_MIN_NET", 1.0, minimum=0.0
            ),
            reflection_confirm_min_independent_sessions=_int(
                source,
                "HARNESS_MEMORY_REFLECTION_CONFIRM_MIN_INDEPENDENT_SESSIONS",
                2,
                minimum=1,
            ),
            promotion_min_net=_float(source, "HARNESS_MEMORY_PROMOTION_MIN_NET", 1.0, minimum=0.0),
            promotion_min_evidence=_int(
                source, "HARNESS_MEMORY_PROMOTION_MIN_EVIDENCE", 2, minimum=1
            ),
            promotion_min_independent_sessions=_int(
                source,
                "HARNESS_MEMORY_PROMOTION_MIN_INDEPENDENT_SESSIONS",
                2,
                minimum=1,
            ),
            decay_archive_net_threshold=_float(
                source, "HARNESS_MEMORY_DECAY_ARCHIVE_NET", 0.15, minimum=0.0
            ),
            decay_archive_min_age_days=_float(
                source, "HARNESS_MEMORY_DECAY_ARCHIVE_MIN_AGE_DAYS", 45.0, minimum=0.0
            ),
            maintenance_interval_hours=_float(
                source, "HARNESS_MEMORY_MAINTENANCE_INTERVAL_HOURS", 24.0, minimum=0.1
            ),
        )

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.pg_dsn.strip())

    def validation_error(self) -> str | None:
        if not self.enabled:
            return None
        if not self.pg_dsn.strip():
            return "HARNESS_MEMORY_ENABLED is true but HARNESS_MEMORY_PG_DSN is empty"
        if not self.embedding_base_url.strip():
            return "HARNESS_MEMORY_EMBEDDING_BASE_URL is empty"
        if self.embedding_dim < 1:
            return "HARNESS_MEMORY_EMBEDDING_DIM must be positive"
        return None

    def retrieval_policy(self) -> RetrievalPolicy:
        return RetrievalPolicy(
            rrf_k=self.rrf_k,
            lexical_limit=self.lexical_limit,
            vector_limit=self.vector_limit,
            vector_min_score=self.vector_min_score,
            rerank_limit=self.rerank_limit,
            explicit_limit=self.explicit_max_items,
            passive_limit=self.passive_max_items,
            passive_cooldown_turns=self.passive_cooldown_turns,
            stable_extra_limit=self.stable_extra_limit,
            context_max_tokens=self.context_max_tokens,
            item_max_tokens=self.item_max_tokens,
            context_cache_ttl_s=self.context_cache_ttl_s,
        )

    def public_summary(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "configured": self.configured,
            "embeddingModel": self.embedding_model,
            "embeddingDim": self.embedding_dim,
            "rerankModel": self.rerank_model,
            "embeddingBaseUrl": self.embedding_base_url,
            "autoRecall": self.auto_recall,
            "workerPollSeconds": self.worker_poll_s,
        }


__all__ = ["MemoryConfig"]
