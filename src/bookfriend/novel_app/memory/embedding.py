from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Sequence

from .errors import MemoryUnavailableError


class LocalEmbeddingClient:
    def __init__(
        self,
        base_url: str,
        *,
        api_key: str = "",
        embedding_model: str = "bge-base-zh-v1.5",
        embedding_dim: int = 768,
        rerank_model: str = "bge-reranker-base",
        timeout_s: float = 3.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.embedding_model = embedding_model
        self.embedding_dim = embedding_dim
        self.rerank_model = rerank_model
        self.timeout_s = timeout_s
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _url(self, path: str) -> str:
        if self.base_url.endswith("/v1") and path.startswith("/v1/"):
            return self.base_url + path[3:]
        return self.base_url + path

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _post(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        request = urllib.request.Request(
            self._url(path),
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )
        try:
            with self._opener.open(
                request, timeout=self.timeout_s if timeout is None else timeout
            ) as response:
                body = response.read().decode("utf-8")
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            raise MemoryUnavailableError(f"local embedding service error: {exc}") from exc
        try:
            value = json.loads(body)
        except json.JSONDecodeError as exc:
            raise MemoryUnavailableError("local embedding service returned invalid json") from exc
        if not isinstance(value, dict):
            raise MemoryUnavailableError("local embedding service returned unexpected body")
        return value

    def embed(
        self,
        texts: Sequence[str],
        *,
        timeout: float | None = None,
    ) -> list[list[float]]:
        values = [str(text) for text in texts]
        if not values:
            return []
        result: list[list[float]] = []
        for start in range(0, len(values), 64):
            batch = values[start : start + 64]
            payload = {
                "model": self.embedding_model,
                "input": batch,
                "truncate_prompt_tokens": 512,
            }
            body = self._post("/v1/embeddings", payload, timeout=timeout)
            data = body.get("data")
            if not isinstance(data, list):
                raise MemoryUnavailableError("embedding response missing data")
            rows: list[tuple[int, list[float]]] = []
            for entry in data:
                if not isinstance(entry, dict):
                    continue
                index = entry.get("index")
                vector = entry.get("embedding")
                if not isinstance(index, int) or not isinstance(vector, list):
                    continue
                rows.append((index, [float(item) for item in vector]))
            rows.sort(key=lambda item: item[0])
            if len(rows) != len(batch):
                raise MemoryUnavailableError("embedding response count mismatch")
            for _index, vector in rows:
                if len(vector) != self.embedding_dim:
                    raise MemoryUnavailableError(
                        f"embedding dimension mismatch: {len(vector)} != {self.embedding_dim}"
                    )
                result.append(vector)
        return result

    def rerank(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None = None,
        timeout: float | None = None,
    ) -> list[tuple[int, float]]:
        docs = [str(doc) for doc in documents]
        if not docs:
            return []
        if len(docs) > 64:
            docs = docs[:64]
        payload: dict[str, Any] = {
            "model": self.rerank_model,
            "query": query,
            "documents": docs,
        }
        if top_n is not None:
            payload["top_n"] = int(top_n)
        body = self._post("/v1/rerank", payload, timeout=timeout)
        raw_results = body.get("results")
        if not isinstance(raw_results, list):
            raise MemoryUnavailableError("rerank response missing results")
        scores: list[tuple[int, float]] = []
        for entry in raw_results:
            if not isinstance(entry, dict):
                continue
            index = entry.get("index")
            score = entry.get("relevance_score", entry.get("score"))
            if not isinstance(index, int) or score is None:
                continue
            try:
                scores.append((index, float(score)))
            except (TypeError, ValueError):
                continue
        scores.sort(key=lambda pair: pair[1], reverse=True)
        return scores

    def health(self) -> dict[str, Any]:
        request = urllib.request.Request(
            self.base_url.replace("/v1", "", 1) + "/health",
            headers={"Accept": "application/json"},
            method="GET",
        )
        try:
            with self._opener.open(request, timeout=self.timeout_s) as response:
                body = response.read().decode("utf-8")
            value = json.loads(body)
            return value if isinstance(value, dict) else {"ok": True}
        except Exception as exc:  # noqa: BLE001 - health probe reports any failure
            raise MemoryUnavailableError(f"local embedding health error: {exc}") from exc


__all__ = ["LocalEmbeddingClient"]
