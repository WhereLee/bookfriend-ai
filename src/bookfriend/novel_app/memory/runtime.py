from __future__ import annotations

import logging
import time
from typing import Any, Callable

from ...harness.memory.ports import ChatClient, Embedder, MemoryStore, Reranker
from ...harness.memory.service import MemoryService
from .config import MemoryConfig
from .errors import MemoryNotConfiguredError
from .llm_client import RuntimeChatClient
from .pipeline import MemoryPipeline

log = logging.getLogger(__name__)


class MemoryRuntime:
    def __init__(
        self,
        config: MemoryConfig,
        *,
        store: MemoryStore | None = None,
        embedder: Embedder | None = None,
        reranker: Reranker | None = None,
        chat_client: ChatClient | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self.clock = clock
        self._store = store
        self._embedder = embedder
        self._reranker = reranker
        self._chat_client = chat_client
        self.service = MemoryService(
            store or self._build_store(config),
            embedder=embedder,
            reranker=reranker or embedder,
            policy=config.retrieval_policy(),
            clock=clock,
            embedding_model=config.embedding_model,
            embedding_dim=config.embedding_dim,
            auto_recall=config.auto_recall,
            embed_timeout_s=config.embedding_timeout_s,
            rerank_timeout_s=config.rerank_timeout_s,
        )
        self.pipeline: MemoryPipeline | None = None
        self._app_runtime: Any = None
        self._unsubscribe: Callable[[], None] | None = None
        self._unsubscribe_deleted: Callable[[], None] | None = None
        self._attached = False
        self.status_error: str | None = config.validation_error()
        self._health_cache: tuple[float, dict[str, Any]] | None = None

    @staticmethod
    def _build_store(config: MemoryConfig) -> MemoryStore:
        from .pg_store import PostgresMemoryStore

        return PostgresMemoryStore(config.pg_dsn, clock=time.time)

    def _build_embedder(self) -> Embedder | None:
        if not self.config.embedding_base_url:
            return None
        from .embedding import LocalEmbeddingClient

        return LocalEmbeddingClient(
            self.config.embedding_base_url,
            api_key=self.config.embedding_api_key,
            embedding_model=self.config.embedding_model,
            embedding_dim=self.config.embedding_dim,
            rerank_model=self.config.rerank_model,
            timeout_s=self.config.embedding_timeout_s,
        )

    def attach(self, runtime: Any) -> None:
        if self._attached:
            return
        if self.status_error:
            raise MemoryNotConfiguredError(self.status_error)
        self._app_runtime = runtime
        if self._embedder is None:
            self._embedder = self._build_embedder()
            self.service.embedder = self._embedder
            if self._reranker is None:
                self._reranker = self._embedder
                self.service.reranker = self._reranker
        if self.pipeline is None:
            chat = self._chat_client or RuntimeChatClient(
                runtime,
                provider=self.config.chat_provider,
                model=self.config.chat_model,
            )
            self.pipeline = MemoryPipeline(
                self.config,
                self.service.store,
                chat,
                embedder=self._embedder,
                clock=self.clock,
            )

            def reader(session_id: str):
                handle = runtime.persistence.open(session_id, access="read")
                try:
                    return dict(handle.header.metadata or {}), handle.read()
                finally:
                    handle.close()

            self.pipeline.set_session_source(
                reader, lambda: runtime.persistence.list_ids()
            )
        add_listener = getattr(runtime, "add_session_event_listener", None)
        if callable(add_listener):
            self._unsubscribe = add_listener(self._on_events)
        add_deleted = getattr(runtime, "add_session_deleted_listener", None)
        if callable(add_deleted):
            self._unsubscribe_deleted = add_deleted(self._on_session_deleted)
        self.pipeline.start()
        self._attached = True

    def _on_events(self, session_id: str, events: Any) -> None:
        if self.pipeline is not None:
            self.pipeline.notify_events(session_id, events)

    def _on_session_deleted(self, session_id: str) -> None:
        if self.pipeline is not None:
            self.pipeline.notify_deleted_session(session_id)

    def close(self) -> None:
        for name in ("_unsubscribe", "_unsubscribe_deleted"):
            unsubscribe = getattr(self, name)
            if unsubscribe is not None:
                try:
                    unsubscribe()
                except Exception:
                    log.warning("memory listener unsubscribe failed", exc_info=True)
                setattr(self, name, None)
        if self.pipeline is not None:
            self.pipeline.close()
        else:
            try:
                self.service.store.close()
            except Exception:
                log.warning("memory store close failed", exc_info=True)
        self._attached = False

    def _embedding_health(self) -> dict[str, Any]:
        embedder = self.service.embedder or self._embedder
        model = self.config.embedding_model
        rerank_model = self.config.rerank_model
        if embedder is None:
            return {
                "vector": {"status": "disabled", "available": False, "model": model},
                "rerank": {
                    "status": "disabled",
                    "available": False,
                    "model": rerank_model,
                },
            }
        now = float(self.clock())
        if self._health_cache is not None and now - self._health_cache[0] < 30.0:
            return self._health_cache[1]
        probe = getattr(embedder, "health", None)
        if not callable(probe):
            result = {
                "vector": {
                    "status": "configured",
                    "available": None,
                    "model": model,
                },
                "rerank": {
                    "status": "configured",
                    "available": None,
                    "model": rerank_model,
                },
            }
        else:
            try:
                body = probe()
                available = bool(body.get("ok", True))
                result = {
                    "vector": {
                        "status": "ok" if available else "unavailable",
                        "available": available,
                        "model": model,
                    },
                    "rerank": {
                        "status": "ok" if available else "unavailable",
                        "available": available,
                        "model": rerank_model,
                    },
                }
            except Exception as exc:  # noqa: BLE001 - health probe reports degradation
                message = str(exc)[:160]
                result = {
                    "vector": {
                        "status": "unavailable",
                        "available": False,
                        "model": model,
                        "error": message,
                    },
                    "rerank": {
                        "status": "unavailable",
                        "available": False,
                        "model": rerank_model,
                        "error": message,
                    },
                }
        self._health_cache = (now, result)
        return result

    def status(self) -> dict[str, Any]:
        base: dict[str, Any] = {
            **self.config.public_summary(),
            "attached": self._attached,
            "workerRunning": bool(
                self.pipeline is not None
                and self.pipeline._worker is not None
                and self.pipeline._worker.is_alive()
            ),
        }
        if self.status_error:
            base["ready"] = False
            base["error"] = self.status_error
            return base
        try:
            schema_fn = getattr(self.service.store, "schema_status", None)
            base["schema"] = (
                schema_fn()
                if callable(schema_fn)
                else {"ok": True, "meta": {}}
            )
        except Exception as exc:  # noqa: BLE001
            base["schema"] = {"ok": False, "error": str(exc)[:200]}
        health = self._embedding_health()
        base["vector"] = health["vector"]
        base["rerank"] = health["rerank"]
        try:
            stats = self.service.status()
            base.update(stats)
            dead = self.service.store.list_jobs(status="dead", limit=5)
            base["recentErrors"] = [
                {
                    "jobId": job.id,
                    "jobType": job.job_type,
                    "lastError": (job.last_error or "")[:300],
                    "updatedAt": job.updated_at,
                }
                for job in dead
            ]
            base["ready"] = bool(self._attached and base["schema"].get("ok", True))
        except Exception as exc:  # noqa: BLE001 - status reports degraded state
            base["ready"] = False
            base["error"] = f"memory store unavailable: {exc}"
            base["recentErrors"] = []
        return base


__all__ = ["MemoryRuntime"]
