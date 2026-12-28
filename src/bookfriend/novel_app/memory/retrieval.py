"""第三层 RAG 混合检索：中文分词、BM25 索引、RRF 融合与重排（Spec v2 §9.2 / §9.3）。"""

from __future__ import annotations

import math
import re
import threading
from dataclasses import dataclass, replace
from typing import Any

import jieba
from rank_bm25 import BM25Okapi

from . import constants
from .repo import (
    ConversationHit,
    DialogueMessage,
    MemoryInvalidInputError,
    MemoryRepo,
)

_CJK_START = "\u4e00"
_CJK_END = "\u9fff"
_PUNCT_ONLY_RE = re.compile(r"[\W_]+")


def _is_cjk_char(ch: str) -> bool:
    return _CJK_START <= ch <= _CJK_END


def tokenize_zh(text: str) -> list[str]:
    """中文小写分词：保留 len>=2 词与单个中文/字母数字，剔除纯标点；空结果返回 [""]。"""
    raw_tokens = jieba.lcut(text.lower())
    tokens: list[str] = []
    pending_singles: list[str] = []

    def flush_pending() -> None:
        if len(pending_singles) >= 2:
            # jieba 会把未登录词（如人名）拆成相邻单字，合并后保留原词形
            tokens.append("".join(pending_singles))
        elif pending_singles:
            tokens.append(pending_singles[0])
        pending_singles.clear()

    for raw in raw_tokens:
        if len(raw) == 1 and _is_cjk_char(raw):
            pending_singles.append(raw)
            continue
        flush_pending()
        if not raw or _PUNCT_ONLY_RE.fullmatch(raw):
            continue
        if len(raw) >= 2 or raw.isalnum():
            tokens.append(raw)
    flush_pending()
    return tokens or [""]


def _book_matches(row_book_id: str | None, book_id_filter: str | None) -> bool:
    if book_id_filter is None:
        return row_book_id is None
    return row_book_id == book_id_filter


class _PositiveIdfBM25(BM25Okapi):
    """BM25Okapi 的恒正 idf 变体。

    rank_bm25 默认 idf 在 ``df >= N / 2``（含单文档语料、查询词覆盖全部文档）时 <= 0，
    会让真实命中的文档在 ``score > RAG_BM25_MIN_SCORE`` 过滤下被误删；改用标准恒正
    形式 ``log(1 + (N - df + 0.5) / (df + 0.5))``，词频/文档长度归一化与排序单调性不变。
    """

    def _calc_idf(self, nd: dict[str, int]) -> None:
        self.idf = {}
        for word, df in nd.items():
            self.idf[word] = math.log(
                1.0 + (self.corpus_size - df + 0.5) / (df + 0.5)
            )
        self.average_idf = (
            sum(self.idf.values()) / len(self.idf) if self.idf else 0.0
        )


class Bm25Index:
    """由仓储语料派生的内存 BM25 索引，按 corpus_version 校验并在变化后懒重建。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._version: int = -1
        self._ids: list[int] = []
        self._book_ids: list[str | None] = []
        self._bm25: BM25Okapi | None = None

    def search(
        self,
        query: str,
        *,
        book_id_filter: str | None,
        restrict_to_book: bool,
        limit: int,
        repo: MemoryRepo,
    ) -> list[tuple[int, float]]:
        current_version = repo.get_corpus_version()
        with self._lock:
            if self._bm25 is None or self._version != current_version:
                rows = sorted(repo.fetch_bm25_corpus(), key=lambda row: row[0])
                if not rows:
                    self._bm25 = None
                    self._ids = []
                    self._book_ids = []
                    self._version = current_version
                    return []
                self._bm25 = _PositiveIdfBM25([tokenize_zh(row[2]) for row in rows])
                self._ids = [row[0] for row in rows]
                self._book_ids = [row[1] for row in rows]
                self._version = current_version
                version_after = repo.get_corpus_version()
                if version_after != current_version:
                    # 构建期间语料变化：强制下次查询必定重建
                    self._version = version_after - 1
            if self._bm25 is None or limit <= 0:
                return []
            scores = self._bm25.get_scores(tokenize_zh(query))
            candidates: list[tuple[int, float]] = []
            for index, raw_score in enumerate(scores):
                score = float(raw_score)
                if score <= constants.RAG_BM25_MIN_SCORE:
                    continue
                if restrict_to_book and not _book_matches(
                    self._book_ids[index], book_id_filter
                ):
                    continue
                candidates.append((self._ids[index], score))
            candidates.sort(key=lambda item: (-item[1], item[0]))
            return candidates[:limit]


@dataclass(frozen=True)
class SearchOutcome:
    hits: list[dict[str, Any]]
    vector_hits: int
    bm25_hits: int


class HybridSearchEngine:
    """向量 + BM25 双路召回、RRF 名次融合、重排精排（Spec §9.3）。"""

    def __init__(
        self,
        repo: MemoryRepo,
        embedder: Any,
        reranker: Any,
        bm25_index: Bm25Index | None = None,
    ) -> None:
        self.repo = repo
        self.embedder = embedder
        self.reranker = reranker
        self.bm25_index = bm25_index if bm25_index is not None else Bm25Index()

    def search(
        self,
        *,
        query: str,
        current_book_id: str | None,
        scope: str = "book",
        limit: int = constants.RAG_FINAL_LIMIT_DEFAULT,
    ) -> SearchOutcome:
        if not isinstance(query, str) or not query.strip():
            raise MemoryInvalidInputError("query 必须是非空字符串")
        if not isinstance(scope, str) or scope not in ("book", "all"):
            raise MemoryInvalidInputError("scope 只能是 book 或 all")
        if type(limit) is not int or not (1 <= limit <= constants.RAG_FINAL_LIMIT_MAX):
            raise MemoryInvalidInputError(
                f"limit 必须是 1 到 {constants.RAG_FINAL_LIMIT_MAX} 之间的整数"
            )
        cleaned_query = query.strip()
        restrict_to_book = scope == "book"
        book_id_filter = current_book_id if restrict_to_book else None

        q_vec = self.embedder.encode([cleaned_query])[0]
        vec_hits = self.repo.search_vector_conversations(
            query_vector=q_vec,
            book_id_filter=book_id_filter,
            restrict_to_book=restrict_to_book,
            limit=constants.RAG_VECTOR_TOP_K,
        )
        bm_hits = self.bm25_index.search(
            cleaned_query,
            book_id_filter=book_id_filter,
            restrict_to_book=restrict_to_book,
            limit=constants.RAG_BM25_TOP_K,
            repo=self.repo,
        )
        vector_hit_count = len(vec_hits)
        bm25_hit_count = len(bm_hits)
        if vector_hit_count == 0 and bm25_hit_count == 0:
            return SearchOutcome(hits=[], vector_hits=0, bm25_hits=0)

        candidates = self._rrf_candidates(vec_hits, bm_hits)
        if not candidates:
            return SearchOutcome(
                hits=[], vector_hits=vector_hit_count, bm25_hits=bm25_hit_count
            )
        scores = self.reranker.score(
            cleaned_query, [hit.message.content for hit in candidates]
        )
        if len(scores) != len(candidates):
            raise RuntimeError("rerank score count mismatch")
        reranked = [
            replace(hit, rerank_score=float(score))
            for hit, score in zip(candidates, scores)
        ]
        reranked.sort(
            key=lambda hit: (
                -float(hit.rerank_score if hit.rerank_score is not None else 0.0),
                -hit.message.created_at_ms,
                hit.message.id,
            )
        )
        hits = [self._to_hit_dict(hit) for hit in reranked[:limit]]
        return SearchOutcome(
            hits=hits, vector_hits=vector_hit_count, bm25_hits=bm25_hit_count
        )

    def _rrf_candidates(
        self,
        vec_hits: list[tuple[DialogueMessage, float]],
        bm_hits: list[tuple[int, float]],
    ) -> list[ConversationHit]:
        rrf_k = constants.RAG_RRF_K
        merged: dict[int, ConversationHit] = {}
        for rank, (message, similarity) in enumerate(vec_hits, start=1):
            increment = 1.0 / (rrf_k + rank)
            existing = merged.get(message.id)
            if existing is None:
                merged[message.id] = ConversationHit(
                    message=message,
                    similarity=float(similarity),
                    rrf_score=increment,
                )
            else:
                merged[message.id] = replace(
                    existing,
                    similarity=float(similarity),
                    rrf_score=existing.rrf_score + increment,
                )
        pending: dict[int, tuple[float, float]] = {}
        for rank, (message_id, score) in enumerate(bm_hits, start=1):
            increment = 1.0 / (rrf_k + rank)
            existing = merged.get(message_id)
            if existing is not None:
                merged[message_id] = replace(
                    existing,
                    bm25_score=float(score),
                    rrf_score=existing.rrf_score + increment,
                )
                continue
            previous_score, previous_rrf = pending.get(message_id, (float(score), 0.0))
            pending[message_id] = (previous_score, previous_rrf + increment)

        ranked: list[tuple[float, int]] = [
            (hit.rrf_score, message_id) for message_id, hit in merged.items()
        ]
        ranked.extend(
            (rrf_score, message_id)
            for message_id, (_score, rrf_score) in pending.items()
        )
        ranked.sort(key=lambda item: (-item[0], item[1]))
        fetch_limit = constants.RAG_RERANK_TOP_N * 2
        fetch_ids = [message_id for _rrf, message_id in ranked[:fetch_limit]]
        if not fetch_ids:
            return []
        messages = self.repo.get_conversations_by_ids(fetch_ids)
        candidates: list[ConversationHit] = []
        for message in messages[: constants.RAG_RERANK_TOP_N]:
            existing = merged.get(message.id)
            if existing is not None:
                candidates.append(existing)
                continue
            pending_entry = pending.get(message.id)
            if pending_entry is None:
                continue
            bm25_score, rrf_score = pending_entry
            candidates.append(
                ConversationHit(
                    message=message,
                    bm25_score=bm25_score,
                    rrf_score=rrf_score,
                )
            )
        return candidates

    @staticmethod
    def _to_hit_dict(hit: ConversationHit) -> dict[str, Any]:
        message = hit.message
        content = message.content
        max_chars = constants.RAG_ITEM_MAX_CHARS
        if len(content) > max_chars:
            text_value = content[:max_chars]
            is_truncated = True
        else:
            text_value = content
            is_truncated = False
        rerank_score = float(hit.rerank_score if hit.rerank_score is not None else 0.0)
        similarity = (
            round(float(hit.similarity), 4) if hit.similarity is not None else None
        )
        return {
            "messageId": message.id,
            "role": message.role,
            "speaker": "读者" if message.role == "user" else "书友",
            "bookId": message.book_id,
            "sessionId": message.session_id,
            "createdAtMs": message.created_at_ms,
            "rerankScore": round(rerank_score, 4),
            "similarity": similarity,
            "text": text_value,
            "truncated": is_truncated,
        }


__all__ = [
    "Bm25Index",
    "HybridSearchEngine",
    "SearchOutcome",
    "tokenize_zh",
]
