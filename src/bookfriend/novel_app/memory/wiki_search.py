"""第二层 wiki 混合检索：向量 + BM25 + RRF 融合 + 重排（V3 §5.2）。

只检索 `user` + 当前书 `book` 页（起草由仓储 scope 过滤保证，绝不返回他书页）；
`dormant` 页可被检索（`include_dormant=True`），命中后的唤醒/访问强化由
`MemoryServiceFacade` 负责。任何参数非法在调用外部依赖前抛 `MemoryInvalidInputError`。
"""

from __future__ import annotations

import math
import re
import threading
from dataclasses import dataclass
from typing import Any

from rank_bm25 import BM25Okapi

from . import constants
from .repo import MemoryInvalidInputError, MemoryRepo, WikiPage
from .retrieval import tokenize_zh

_WHITESPACE_RE = re.compile(r"\s+")


def _normalize_whitespace(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()


class _PositiveIdfBM25(BM25Okapi):
    """BM25Okapi 的恒正 idf 变体（与 retrieval.Bm25Index 口径一致）。

    rank_bm25 默认 idf 在 ``df >= N / 2``（单文档语料/查询词覆盖全部文档）时 <= 0，
    会把真实命中过滤掉；改用 ``log(1 + (N - df + 0.5) / (df + 0.5))`` 保持恒正。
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


@dataclass(frozen=True)
class WikiSearchOutcome:
    hits: list[dict[str, Any]]
    vector_hits: int
    bm25_hits: int


def _page_document(page: WikiPage) -> str:
    return f"{page.title}\n{page.summary}\n{page.body_markdown}"


class _WikiBm25Cache:
    """按已过滤页列表的 (page_id, version) 有序签名缓存 BM25 索引。"""

    def __init__(self, pages: list[WikiPage]) -> None:
        self.signature = tuple((page.id, page.version) for page in pages)
        self.page_ids = [page.id for page in pages]
        self.bm25: BM25Okapi | None = None
        if pages:
            corpus = [
                tokenize_zh(
                    f"{page.title} {page.summary} {page.body_markdown}"
                )
                for page in pages
            ]
            self.bm25 = _PositiveIdfBM25(corpus)


class WikiSearchEngine:
    """wiki 混合检索引擎（向量 HNSW + BM25 → RRF → rerank）。"""

    def __init__(self, repo: MemoryRepo, embedder: Any, reranker: Any) -> None:
        self.repo = repo
        self.embedder = embedder
        self.reranker = reranker
        self._lock = threading.Lock()
        self._bm25_cache: _WikiBm25Cache | None = None

    def search(
        self,
        *,
        query: str,
        current_book_id: str | None,
        scope: str = "context",
        limit: int = constants.WIKI_RAG_FINAL_LIMIT_DEFAULT,
    ) -> WikiSearchOutcome:
        if not isinstance(query, str) or not query.strip():
            raise MemoryInvalidInputError("query 必须是非空字符串")
        if not isinstance(scope, str) or scope not in ("context", "user"):
            raise MemoryInvalidInputError("scope 只能是 context 或 user")
        if type(limit) is not int or not (
            1 <= limit <= constants.WIKI_RAG_FINAL_LIMIT_MAX
        ):
            raise MemoryInvalidInputError(
                f"limit 必须是 1 到 {constants.WIKI_RAG_FINAL_LIMIT_MAX} 之间的整数"
            )
        cleaned_query = query.strip()

        query_vector = self.embedder.encode([cleaned_query])[0]
        vec_hits = self.repo.search_vector_wiki_pages(
            query_vector=query_vector,
            current_book_id=current_book_id,
            scope=scope,
            include_dormant=True,
            limit=constants.WIKI_RAG_VECTOR_TOP_K,
        )
        pages = list(
            self.repo.list_wiki_pages_for_scope(
                current_book_id=current_book_id,
                scope=scope,
                include_dormant=True,
            )
        )
        bm_hits = self._bm25_search(cleaned_query, pages)
        vector_hit_count = len(vec_hits)
        bm25_hit_count = len(bm_hits)
        if vector_hit_count == 0 and bm25_hit_count == 0:
            return WikiSearchOutcome(hits=[], vector_hits=0, bm25_hits=0)

        pages_by_id = {page.id: page for page in pages}
        candidates = self._rrf_candidates(vec_hits, bm_hits, pages_by_id)
        if not candidates:
            return WikiSearchOutcome(
                hits=[],
                vector_hits=vector_hit_count,
                bm25_hits=bm25_hit_count,
            )
        documents = [_page_document(entry["page"]) for entry in candidates]
        rerank_scores = self.reranker.score(cleaned_query, documents)
        if len(rerank_scores) != len(candidates):
            raise RuntimeError("rerank score count mismatch")
        ranked = [
            (float(score), entry)
            for score, entry in zip(rerank_scores, candidates)
        ]
        ranked.sort(
            key=lambda item: (
                -item[0],
                -item[1]["page"].updated_at_ms,
                item[1]["page"].id,
            )
        )
        hits = [
            self._to_hit_dict(entry, rerank_score)
            for rerank_score, entry in ranked[:limit]
        ]
        return WikiSearchOutcome(
            hits=hits,
            vector_hits=vector_hit_count,
            bm25_hits=bm25_hit_count,
        )

    def _bm25_search(
        self, query: str, pages: list[WikiPage]
    ) -> list[tuple[str, float]]:
        if not pages:
            with self._lock:
                self._bm25_cache = None
            return []
        signature = tuple((page.id, page.version) for page in pages)
        with self._lock:
            cache = self._bm25_cache
            if cache is None or cache.signature != signature:
                cache = _WikiBm25Cache(pages)
                self._bm25_cache = cache
            bm25 = cache.bm25
            page_ids = list(cache.page_ids)
        if bm25 is None:
            return []
        scores = bm25.get_scores(tokenize_zh(query))
        scored: list[tuple[str, float]] = []
        for page_id, raw_score in zip(page_ids, scores):
            score = float(raw_score)
            if score <= 0.0:
                continue
            scored.append((page_id, score))
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored[: constants.WIKI_RAG_BM25_TOP_K]

    @staticmethod
    def _rrf_candidates(
        vec_hits: list[tuple[WikiPage, float]],
        bm_hits: list[tuple[str, float]],
        pages_by_id: dict[str, WikiPage],
    ) -> list[dict[str, Any]]:
        rrf_k = constants.WIKI_RAG_RRF_K
        merged: dict[str, dict[str, Any]] = {}
        for rank, (page, similarity) in enumerate(vec_hits, start=1):
            if page.id not in pages_by_id:
                continue
            entry = merged.setdefault(
                page.id,
                {"page": pages_by_id[page.id], "rrf": 0.0, "similarity": None},
            )
            entry["rrf"] += 1.0 / (rrf_k + rank)
            entry["similarity"] = float(similarity)
        for rank, (page_id, _score) in enumerate(bm_hits, start=1):
            if page_id not in pages_by_id:
                continue
            entry = merged.setdefault(
                page_id,
                {"page": pages_by_id[page_id], "rrf": 0.0, "similarity": None},
            )
            entry["rrf"] += 1.0 / (rrf_k + rank)
        ordered = sorted(
            merged.values(),
            key=lambda entry: (-entry["rrf"], entry["page"].id),
        )
        return ordered[: constants.WIKI_RAG_RERANK_TOP_N]

    @staticmethod
    def _to_hit_dict(entry: dict[str, Any], rerank_score: float) -> dict[str, Any]:
        page: WikiPage = entry["page"]
        snippet_text = _normalize_whitespace(page.body_markdown)
        max_chars = constants.WIKI_RAG_SNIPPET_MAX_CHARS
        if len(snippet_text) > max_chars:
            snippet = snippet_text[:max_chars] + "…"
        else:
            snippet = snippet_text
        similarity = entry["similarity"]
        return {
            "pageId": page.id,
            "scope": page.scope,
            "bookId": page.book_id,
            "title": page.title,
            "summary": page.summary,
            "snippet": snippet,
            "updatedAtMs": page.updated_at_ms,
            "importance": page.importance,
            "rerankScore": round(float(rerank_score), 4),
            "similarity": (
                None if similarity is None else round(float(similarity), 4)
            ),
        }


__all__ = [
    "WikiSearchEngine",
    "WikiSearchOutcome",
]
