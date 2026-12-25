from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import time
from dataclasses import dataclass
from typing import Any, Sequence

from ...harness.memory.kernel import (
    build_search_text,
    content_hash_for,
    rrf_fuse,
)
from ...harness.memory.store import InMemoryMemoryStore
from ...harness.memory.types import (
    EvidenceRecord,
    MemoryFilter,
    MemoryItem,
    RetrievalPolicy,
)

_CJK = r"\u3400-\u4dbf\u4e00-\u9fff"
_TOKEN_RE = re.compile(rf"[A-Za-z0-9_]+|[{_CJK}]")

EVAL_MODEL_KEY = "memory-eval"
EVAL_NOW = 1_800_000_000.0


@dataclass(frozen=True)
class EvalCase:
    query: str
    expected_ids: tuple[str, ...]
    scope_kinds: tuple[str, ...] = ("global", "book")
    book_id: str | None = "book-eval"
    kinds: tuple[str, ...] = ()


def _tokens(text: str) -> set[str]:
    lowered = (text or "").lower()
    tokens = set(_TOKEN_RE.findall(lowered))
    for run in re.findall(rf"[{_CJK}]+", lowered):
        if len(run) == 1:
            tokens.add(run)
        for index in range(len(run) - 1):
            tokens.add(run[index : index + 2])
    return tokens


class HashingEmbedder:
    def __init__(self, dim: int = 64) -> None:
        self.dim = max(8, int(dim))

    def _vector(self, text: str) -> list[float]:
        values = [0.0] * self.dim
        tokens = _tokens(text)
        if not tokens:
            return values
        for token in tokens:
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            raw = int.from_bytes(digest, "big")
            index = raw % self.dim
            values[index] += 1.0 if (raw >> 8) & 1 else -1.0
        norm = math.sqrt(sum(value * value for value in values)) or 1.0
        return [value / norm for value in values]

    def embed(self, texts: Sequence[str], *, timeout: float | None = None) -> list[list[float]]:
        return [self._vector(str(text)) for text in texts]

    def rerank(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None = None,
        timeout: float | None = None,
    ) -> list[tuple[int, float]]:
        query_tokens = _tokens(query)
        scored: list[tuple[int, float]] = []
        for index, document in enumerate(documents):
            document_tokens = _tokens(str(document))
            overlap = len(query_tokens & document_tokens) / max(1, len(query_tokens))
            scored.append((index, round(overlap, 6)))
        scored.sort(key=lambda pair: pair[1], reverse=True)
        if top_n is not None:
            scored = scored[: max(0, int(top_n))]
        return scored

    def health(self) -> dict[str, Any]:
        return {"ok": True, "model": "offline-hash", "dim": self.dim}


def synthetic_dataset() -> tuple[list[MemoryItem], list[EvalCase]]:
    entries = [
        {
            "id": "eval-opinion",
            "kind": "fact",
            "fact_type": "opinion",
            "scope_kind": "book",
            "book_id": "book-eval",
            "subject": "reader",
            "content": "读者认为华筝很可惜",
        },
        {
            "id": "eval-preference",
            "kind": "fact",
            "fact_type": "preference",
            "scope_kind": "book",
            "book_id": "book-eval",
            "subject": "reader",
            "content": "读者聊人物时喜欢先谈感受再核实原文",
        },
        {
            "id": "eval-prospective",
            "kind": "prospective",
            "scope_kind": "book",
            "book_id": "book-eval",
            "subject": "reader",
            "content": "下次继续聊郭靖对黄蓉与华筝的选择",
        },
        {
            "id": "eval-procedure",
            "kind": "procedure",
            "scope_kind": "global",
            "book_id": None,
            "subject": "reader",
            "content": "和读者聊书时先接住感受，再按需查原文",
        },
        {
            "id": "eval-affect",
            "kind": "affect",
            "scope_kind": "book",
            "book_id": "book-eval",
            "subject": "reader",
            "content": "读者谈到华筝时语气惋惜",
        },
        {
            "id": "eval-other-book",
            "kind": "fact",
            "fact_type": "opinion",
            "scope_kind": "book",
            "book_id": "book-other",
            "subject": "reader",
            "content": "另一本书里聊到白玉堂的结局",
        },
    ]
    items: list[MemoryItem] = []
    for entry in entries:
        content = str(entry["content"])
        fact_type = entry.get("fact_type")
        items.append(
            MemoryItem(
                id=str(entry["id"]),
                kind=str(entry["kind"]),
                fact_type=str(fact_type) if fact_type else None,
                scope_kind=str(entry["scope_kind"]),
                book_id=str(entry["book_id"]) if entry.get("book_id") else None,
                subject=str(entry["subject"]),
                content=content,
                status="confirmed",
                source_type="session_user",
                epistemic_type="reported",
                importance=0.7,
                confidence=0.7,
                support_score=0.8,
                evidence_count=1,
                created_at=EVAL_NOW,
                updated_at=EVAL_NOW,
                event_time=EVAL_NOW,
                content_hash=content_hash_for(
                    kind=str(entry["kind"]),
                    scope_kind=str(entry["scope_kind"]),
                    book_id=str(entry["book_id"]) if entry.get("book_id") else None,
                    subject=str(entry["subject"]),
                    fact_type=str(fact_type) if fact_type else None,
                    content=content,
                ),
                search_text=build_search_text("", content, None, str(fact_type) if fact_type else None),
            )
        )
    cases = [
        EvalCase("华筝很可惜", ("eval-opinion",)),
        EvalCase("聊人物先谈感受", ("eval-preference",)),
        EvalCase("下次继续聊郭靖的选择", ("eval-prospective",)),
        EvalCase("接住感受再查原文", ("eval-procedure",)),
        EvalCase("华筝 语气惋惜", ("eval-affect",)),
        EvalCase(
            "白玉堂的结局",
            (),
            scope_kinds=("book",),
            book_id="book-eval",
        ),
    ]
    return items, cases


def _build_store(items: Sequence[MemoryItem], embedder: Any) -> InMemoryMemoryStore:
    store = InMemoryMemoryStore(clock=lambda: EVAL_NOW)
    for item in items:
        store.create_item(
            item,
            evidence=[
                EvidenceRecord(
                    memory_id=item.id,
                    source_type=item.source_type,
                    stance="support",
                    observed_at=EVAL_NOW,
                    weight=0.8,
                )
            ],
        )
        vectors = embedder.embed([f"{item.title}\n{item.content}"])
        if vectors:
            store.upsert_embedding(
                item.id,
                EVAL_MODEL_KEY,
                len(vectors[0]),
                vectors[0],
                item.content_hash,
            )
    return store


def _filter_for(case: EvalCase) -> MemoryFilter:
    return MemoryFilter(
        scope_kinds=case.scope_kinds,
        book_id=case.book_id,
        kinds=case.kinds,
        statuses=("active", "confirmed"),
    )


def _hybrid_ranking(
    query: str,
    filter: MemoryFilter,
    store: InMemoryMemoryStore,
    embedder: Any,
    policy: RetrievalPolicy,
    vector_min_score: float,
) -> tuple[list[str], dict[str, int], dict[str, MemoryItem]]:
    lexical = store.search_lexical(query, filter, limit=policy.lexical_limit)
    vectors = embedder.embed([query])
    vector_hits = (
        store.search_vector(
            vectors[0],
            filter,
            limit=policy.vector_limit,
            model_key=EVAL_MODEL_KEY,
        )
        if vectors
        else []
    )
    if vector_min_score > 0:
        vector_hits = [
            (item, score)
            for item, score in vector_hits
            if score >= vector_min_score
        ]
    lexical_ids = [item.id for item, _score in lexical]
    vector_ids = [item.id for item, _score in vector_hits]
    fused = rrf_fuse(lexical_ids, vector_ids, k=policy.rrf_k)
    order = sorted(fused.items(), key=lambda pair: (pair[1], pair[0]), reverse=True)
    by_id = {item.id: item for item, _score in lexical}
    by_id.update({item.id: item for item, _score in vector_hits})
    return [memory_id for memory_id, _score in order], fused, by_id


def _retrieve(
    mode: str,
    case: EvalCase,
    store: InMemoryMemoryStore,
    embedder: Any,
    policy: RetrievalPolicy,
    limit: int,
    vector_min_score: float,
) -> list[str]:
    filter = _filter_for(case)
    if mode == "lexical":
        return [
            item.id
            for item, _score in store.search_lexical(
                case.query, filter, limit=limit
            )
        ][:limit]
    if mode == "vector":
        vectors = embedder.embed([case.query])
        if not vectors:
            return []
        hits = store.search_vector(
            vectors[0],
            filter,
            limit=limit,
            model_key=EVAL_MODEL_KEY,
        )
        if vector_min_score > 0:
            hits = [
                (item, score)
                for item, score in hits
                if score >= vector_min_score
            ]
        return [item.id for item, _score in hits][:limit]
    order, fused, by_id = _hybrid_ranking(
        case.query, filter, store, embedder, policy, vector_min_score
    )
    if mode == "hybrid":
        return order[:limit]
    rerank_ids = order[: policy.rerank_limit]
    if not rerank_ids:
        return []
    documents = [
        f"{by_id[memory_id].title}\n{by_id[memory_id].content}"
        for memory_id in rerank_ids
        if memory_id in by_id
    ]
    scored = embedder.rerank(case.query, documents, top_n=len(documents))
    rerank_scores: dict[str, float] = {}
    for entry in scored or ():
        if not isinstance(entry, (tuple, list)) or len(entry) < 2:
            continue
        index, value = entry[0], entry[1]
        if isinstance(index, int) and 0 <= index < len(rerank_ids):
            rerank_scores[rerank_ids[index]] = float(value)
    ranked = sorted(
        [memory_id for memory_id in rerank_ids if memory_id in rerank_scores],
        key=lambda memory_id: (
            rerank_scores.get(memory_id, 0.0),
            fused.get(memory_id, 0.0),
        ),
        reverse=True,
    )
    return ranked[:limit] if ranked else order[:limit]


def evaluate(
    *,
    items: Sequence[MemoryItem] | None = None,
    cases: Sequence[EvalCase] | None = None,
    embedder: Any | None = None,
    policy: RetrievalPolicy | None = None,
    limit: int = 5,
    vector_min_score: float | None = None,
) -> dict[str, Any]:
    default_items, default_cases = synthetic_dataset()
    eval_items = list(items if items is not None else default_items)
    eval_cases = list(cases if cases is not None else default_cases)
    resolved_embedder = embedder or HashingEmbedder()
    resolved_policy = policy or RetrievalPolicy()
    if vector_min_score is None:
        vector_min_score = (
            0.6 if isinstance(resolved_embedder, HashingEmbedder) else resolved_policy.vector_min_score
        )
    store = _build_store(eval_items, resolved_embedder)
    report: dict[str, Any] = {
        "cases": len(eval_cases),
        "limit": limit,
        "vectorMinScore": vector_min_score,
        "modes": {},
    }
    for mode in ("lexical", "vector", "hybrid", "hybrid_rerank"):
        started = time.perf_counter()
        hit_total = 0.0
        recall_total = 0.0
        reciprocal_total = 0.0
        wrong_scope = 0
        allowed_items = {
            item.id: item
            for item in eval_items
            if any(
                scope == "global" and item.scope_kind == "global"
                or scope == "book"
                and item.scope_kind == "book"
                and item.book_id == "book-eval"
                for scope in ("global", "book")
            )
        }
        for case in eval_cases:
            retrieved = _retrieve(
                mode,
                case,
                store,
                resolved_embedder,
                resolved_policy,
                limit,
                vector_min_score,
            )
            expected = set(case.expected_ids)
            found = expected & set(retrieved)
            if expected:
                hit_total += 1.0 if found else 0.0
                recall_total += len(found) / len(expected)
                rank = next(
                    (index + 1 for index, memory_id in enumerate(retrieved) if memory_id in expected),
                    0,
                )
                reciprocal_total += 1.0 / rank if rank else 0.0
            else:
                hit_total += 1.0 if not retrieved else 0.0
                recall_total += 1.0 if not retrieved else 0.0
            allowed_ids = set(allowed_items)
            if case.book_id == "book-eval":
                allowed_ids = {
                    memory_id
                    for memory_id in allowed_ids
                    if allowed_items[memory_id].book_id in {None, "book-eval"}
                }
            wrong_scope += sum(1 for memory_id in retrieved if memory_id not in allowed_ids)
        count = max(1, len(eval_cases))
        report["modes"][mode] = {
            "hitAtK": round(hit_total / count, 4),
            "recallAtK": round(recall_total / count, 4),
            "mrr": round(reciprocal_total / count, 4),
            "wrongScopeHits": wrong_scope,
            "latencyMs": round((time.perf_counter() - started) * 1000, 2),
        }
    return report


def _build_embedder(args: argparse.Namespace) -> Any:
    if args.provider == "offline":
        return HashingEmbedder(args.dim)
    from .embedding import LocalEmbeddingClient

    return LocalEmbeddingClient(
        args.embedding_base_url,
        api_key=args.embedding_api_key,
        embedding_model=args.embedding_model,
        embedding_dim=args.dim,
        rerank_model=args.rerank_model,
        timeout_s=args.timeout_s,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate memory retrieval on synthetic cases.")
    parser.add_argument("--provider", choices=("offline", "local"), default="offline")
    parser.add_argument("--dim", type=int, default=64)
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--embedding-base-url", default="http://127.0.0.1:9001")
    parser.add_argument("--embedding-api-key", default="")
    parser.add_argument("--embedding-model", default="bge-base-zh-v1.5")
    parser.add_argument("--rerank-model", default="bge-reranker-base")
    parser.add_argument("--timeout-s", type=float, default=3.0)
    parser.add_argument("--vector-min-score", type=float, default=None)
    args = parser.parse_args(argv)
    if args.provider == "local" and args.dim == 64:
        args.dim = 768
    report = evaluate(
        embedder=_build_embedder(args),
        limit=args.limit,
        vector_min_score=args.vector_min_score,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


__all__ = ["EvalCase", "HashingEmbedder", "evaluate", "main", "synthetic_dataset"]


if __name__ == "__main__":
    raise SystemExit(main())
