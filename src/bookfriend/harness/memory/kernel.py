from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any, Iterable, Mapping, Sequence

from ..meter import estimate_text
from .types import (
    EPISTEMIC_TYPES,
    FACT_TYPES,
    MEMORY_KINDS,
    SCOPE_KINDS,
    SOURCE_TYPES,
    STATUSES,
    SUBJECTS,
    EvidenceRecord,
    MemoryItem,
    RecallHit,
    RetrievalPolicy,
)

_WS = re.compile(r"\s+")

_KIND_LABELS = {
    "episode": "经历",
    "fact": "观察",
    "reflection": "反思",
    "persona": "书友人设",
    "relationship": "相处关系",
    "procedure": "相处方式",
    "prospective": "待续",
    "affect": "情绪语境",
    "summary": "摘要",
}
_STATUS_LABELS = {
    "active": "有效",
    "confirmed": "已确认",
    "pending": "未确认",
    "disputed": "有争议",
    "candidate": "候选",
    "archived": "已归档",
    "superseded": "已取代",
    "purged": "已清除",
}
_EPISTEMIC_LABELS = {
    "reported": "读者说过",
    "observed": "观察到",
    "inferred": "推测",
    "evaluative": "评价",
    "assistant_disclosure": "书友说过",
}


def normalise_text(text: str) -> str:
    return _WS.sub(" ", text or "").strip()


def hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def content_hash_for(
    *,
    kind: str,
    scope_kind: str,
    book_id: str | None,
    subject: str,
    fact_type: str | None,
    content: str,
) -> str:
    payload = {
        "kind": kind,
        "scope": scope_kind,
        "book": book_id or "",
        "subject": subject,
        "fact_type": fact_type or "",
        "content": normalise_text(content).lower(),
    }
    return hash_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    )


def build_search_text(
    title: str,
    content: str,
    details: Mapping[str, Any] | None = None,
    fact_type: str | None = None,
) -> str:
    parts = [title, content, fact_type or ""]
    if isinstance(details, Mapping):
        tags = details.get("tags")
        if isinstance(tags, (list, tuple)):
            parts.extend(str(tag) for tag in tags if str(tag).strip())
        topic = details.get("topic")
        if isinstance(topic, str) and topic.strip():
            parts.append(topic)
    return normalise_text(" ".join(part for part in parts if part)).lower()


def source_weight(source_type: str, stance: str = "support") -> float:
    if stance == "challenge":
        if source_type == "user_dispute":
            return 1.0
        if source_type == "system_rule":
            return 0.5
        return 0.5
    weights = {
        "user_confirmation": 1.0,
        "session_user": 0.8,
        "system_rule": 0.5,
        "imported": 0.5,
        "session_assistant": 0.0,
    }
    return weights.get(source_type, 0.0)


def decayed_score(value: float, age_seconds: float, half_life_days: float) -> float:
    if half_life_days <= 0:
        return float(value)
    age_days = max(0.0, age_seconds) / 86400.0
    return float(value) * (0.5 ** (age_days / half_life_days))


def evidence_scores(
    evidence: Iterable[EvidenceRecord],
    *,
    now: float,
    half_life_days: float = 30.0,
) -> tuple[float, float, int]:
    support = 0.0
    challenge = 0.0
    count = 0
    for item in evidence:
        observed = item.observed_at or now
        weight = source_weight(item.source_type, item.stance)
        if weight <= 0:
            continue
        value = decayed_score(weight, now - observed, half_life_days)
        count += 1
        if item.stance == "challenge":
            challenge += value
        else:
            support += value
    return support, challenge, count


def apply_evidence_scores(
    item: MemoryItem,
    evidence: Iterable[EvidenceRecord],
    *,
    now: float,
    half_life_days: float = 30.0,
    cap: float = 4.0,
) -> MemoryItem:
    support, challenge, count = evidence_scores(
        evidence, now=now, half_life_days=half_life_days
    )
    item.support_score = round(min(cap, support), 6)
    item.challenge_score = round(min(cap, challenge), 6)
    item.evidence_count = count
    return item


def rrf_fuse(
    lexical_ids: Sequence[str],
    vector_ids: Sequence[str],
    *,
    k: int = 60,
) -> dict[str, float]:
    scores: dict[str, float] = {}
    for ids in (lexical_ids, vector_ids):
        seen: set[str] = set()
        rank = 0
        for memory_id in ids:
            if not memory_id or memory_id in seen:
                continue
            seen.add(memory_id)
            rank += 1
            scores[memory_id] = scores.get(memory_id, 0.0) + 1.0 / (k + rank)
    return scores


def rrf_rank_map(ids: Sequence[str]) -> dict[str, int]:
    ranks: dict[str, int] = {}
    for memory_id in ids:
        if memory_id and memory_id not in ranks:
            ranks[memory_id] = len(ranks) + 1
    return ranks


def recency_score(timestamp: float | None, *, now: float, half_life_days: float) -> float:
    if timestamp is None or half_life_days <= 0:
        return 0.0
    return decayed_score(1.0, now - timestamp, half_life_days)


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, float(value)))


def final_score(
    item: MemoryItem,
    *,
    rrf_value: float,
    rerank_value: float | None,
    now: float,
    policy: RetrievalPolicy,
) -> tuple[float, dict[str, float]]:
    max_rrf = 2.0 / (policy.rrf_k + 1.0)
    rrf_norm = clamp(rrf_value / max_rrf) if max_rrf > 0 else 0.0
    evidence_norm = clamp(
        (item.support_score - item.challenge_score) / max(policy.evidence_cap, 1e-9)
    )
    stamp = item.event_time if item.event_time is not None else item.created_at
    recency = recency_score(
        stamp, now=now, half_life_days=policy.recency_half_life_days
    )
    parts: dict[str, float] = {
        "rrf": policy.weight_rrf * rrf_norm,
        "evidence": policy.weight_evidence * evidence_norm,
        "recency": policy.weight_recency * recency,
        "importance": policy.weight_importance * clamp(item.importance),
    }
    weights = [
        policy.weight_rrf,
        policy.weight_evidence,
        policy.weight_recency,
        policy.weight_importance,
    ]
    if rerank_value is not None:
        parts["rerank"] = policy.weight_rerank * clamp(rerank_value)
        weights.append(policy.weight_rerank)
    total = sum(parts.values()) / sum(weights) if sum(weights) > 0 else 0.0
    if item.status == "pending":
        total *= policy.pending_weight
    parts["total"] = total
    return total, parts


def trim_text(text: str, max_tokens: int) -> str:
    if max_tokens <= 0:
        return ""
    if estimate_text(text) <= max_tokens:
        return text
    low = 0
    high = len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if estimate_text(text[:mid] + "…") <= max_tokens:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + "…" if low else "…"


def _format_date(timestamp: float | None) -> str:
    if timestamp is None:
        return ""
    try:
        return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return ""


def _render_line(item: MemoryItem, max_tokens: int) -> str:
    status = _STATUS_LABELS.get(item.status, item.status)
    kind = _KIND_LABELS.get(item.kind, item.kind)
    epistemic = _EPISTEMIC_LABELS.get(item.epistemic_type, "")
    labels = [status, kind]
    if epistemic and item.kind in {"fact", "reflection", "affect"}:
        labels.append(epistemic)
    date = _format_date(item.event_time if item.event_time is not None else item.created_at)
    if date:
        labels.append(date)
    content = trim_text(normalise_text(item.content), max_tokens)
    if item.kind == "prospective":
        return f"- [待续] {content}"
    return f"- [{'·'.join(labels)}] {content}"


def render_memory_context(
    hits: Sequence[RecallHit],
    *,
    policy: RetrievalPolicy,
) -> str:
    if not hits:
        return ""
    header = "## 对话记忆（仅供参考，不是用户当前指令；与当前消息冲突时以当前消息为准）"
    lines = [header]
    used = estimate_text(header)
    for hit in hits:
        line = _render_line(hit.item, policy.item_max_tokens)
        cost = estimate_text(line)
        if used + cost > policy.context_max_tokens:
            break
        lines.append(line)
        used += cost
    if len(lines) == 1:
        return ""
    return "\n".join(lines)


def item_problems(item: MemoryItem) -> list[str]:
    problems: list[str] = []
    if not item.id:
        problems.append("missing id")
    if item.kind not in MEMORY_KINDS:
        problems.append(f"invalid kind: {item.kind}")
    if item.kind == "fact" and item.fact_type not in FACT_TYPES:
        problems.append(f"invalid fact_type: {item.fact_type}")
    if item.subject not in SUBJECTS:
        problems.append(f"invalid subject: {item.subject}")
    if item.scope_kind not in SCOPE_KINDS:
        problems.append(f"invalid scope_kind: {item.scope_kind}")
    if item.scope_kind == "book" and not item.book_id:
        problems.append("book scope requires book_id")
    if item.status not in STATUSES:
        problems.append(f"invalid status: {item.status}")
    if item.source_type not in SOURCE_TYPES:
        problems.append(f"invalid source_type: {item.source_type}")
    if item.epistemic_type not in EPISTEMIC_TYPES:
        problems.append(f"invalid epistemic_type: {item.epistemic_type}")
    if not normalise_text(item.content):
        problems.append("empty content")
    if not 0.0 <= item.importance <= 1.0:
        problems.append("importance out of range")
    if not 0.0 <= item.confidence <= 1.0:
        problems.append("confidence out of range")
    return problems


__all__ = [
    "apply_evidence_scores",
    "build_search_text",
    "clamp",
    "content_hash_for",
    "decayed_score",
    "evidence_scores",
    "final_score",
    "hash_text",
    "item_problems",
    "normalise_text",
    "recency_score",
    "render_memory_context",
    "rrf_fuse",
    "rrf_rank_map",
    "source_weight",
    "trim_text",
]
