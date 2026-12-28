"""记忆系统后台守护线程（Spec v2 §8.4）。

单后台线程按顺序执行：周期对账 `projector.reconcile_all()` → 向量补齐
（`fetch_pending_embeddings` + `embedder.encode` + `save_embeddings`）→ 阈值或手动
触发 `extractor.run_once(...)`。线程内异常只写 `_last_worker_error` / `_last_embed_error`
并记日志，不让线程静默死掉；`status_snapshot()` 暴露固定四个键供 HTTP 状态查询。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from . import constants
from .config import MemorySettings

log = logging.getLogger(__name__)

_EMBED_RETRY_COOLDOWN_S = 30.0
_WORKER_ERROR_WAIT_S = 1.0
_WORKER_THREAD_NAME = "bookfriend-memory-worker"


class MemoryWorker:
    """单后台守护线程 worker；构造不启动，`start()` 幂等。"""

    def __init__(
        self,
        projector: Any,
        extractor: Any,
        repo: Any,
        embedder: Any = None,
        settings: MemorySettings | None = None,
        clock_ms: Any = None,
    ) -> None:
        self._projector = projector
        self._extractor = extractor
        self._repo = repo
        self._embedder = embedder
        self._settings = (
            settings if settings is not None else getattr(extractor, "settings", None)
        )
        self._clock_ms = clock_ms
        self._thread: threading.Thread | None = None
        self._start_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._manual_event = threading.Event()
        self._vectorize_event = threading.Event()
        self._embed_retry_after_ms = 0
        self._last_worker_error: str | None = None
        self._last_embed_error: str | None = None

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    def start(self) -> None:
        with self._start_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._wake_event.clear()
            thread = threading.Thread(
                target=self._run,
                name=_WORKER_THREAD_NAME,
                daemon=True,
            )
            self._thread = thread
            thread.start()

    def close(self, timeout_s: float = 5.0) -> None:
        self._stop_event.set()
        self._wake_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout_s)
            if thread.is_alive():
                log.warning(
                    "memory worker did not stop within %.1fs", timeout_s
                )

    def request_manual_extract(self) -> None:
        self._manual_event.set()
        self._wake_event.set()

    def request_vectorize(self) -> None:
        self._vectorize_event.set()
        self._wake_event.set()

    def status_snapshot(self) -> dict[str, Any]:
        cooldown: dict | None = None
        try:
            store = getattr(self._extractor, "cooldown_store", None)
            if store is not None:
                value = store.get()
                if isinstance(value, dict):
                    cooldown = value
        except Exception:
            cooldown = None
        thread = self._thread
        return {
            "alive": bool(thread is not None and thread.is_alive()),
            "lastWorkerError": self._last_worker_error,
            "lastEmbeddingError": self._last_embed_error,
            "cooldown": cooldown,
        }

    # ------------------------------------------------------------------
    # 时间与阈值
    # ------------------------------------------------------------------

    def _now_ms(self) -> int:
        if self._clock_ms is not None:
            return int(self._clock_ms())
        return int(time.time() * 1000)

    def _turn_threshold(self) -> int:
        settings = self._settings
        if settings is None:
            return constants.MEMORY_DEFAULT_TURN_THRESHOLD
        return settings.turn_threshold

    # ------------------------------------------------------------------
    # 主循环
    # ------------------------------------------------------------------

    def _run(self) -> None:
        next_reconcile_at = 0.0
        next_embed_poll_at = 0.0
        while not self._stop_event.is_set():
            try:
                now = time.monotonic()
                if now >= next_reconcile_at:
                    next_reconcile_at = now + constants.MEMORY_INGEST_INTERVAL_S
                    self._projector.reconcile_all()
                if self._stop_event.is_set():
                    break

                if self._vectorize_event.is_set():
                    self._vectorize_event.clear()
                    next_embed_poll_at = (
                        time.monotonic() + constants.EMBEDDING_POLL_INTERVAL_S
                    )
                    self._vectorize_due(force=True)
                elif self._embedder is not None and now >= next_embed_poll_at:
                    next_embed_poll_at = (
                        time.monotonic() + constants.EMBEDDING_POLL_INTERVAL_S
                    )
                    self._vectorize_due(force=False)
                if self._stop_event.is_set():
                    break

                if self._manual_event.is_set():
                    self._run_manual_extract_loop()
                else:
                    self._run_threshold_extract_loop()
            except Exception as exc:
                self._last_worker_error = (
                    f"后台记忆线程步骤异常：{type(exc).__name__}"
                )
                log.warning(
                    "memory worker step failed: %s",
                    type(exc).__name__,
                    exc_info=True,
                )
                if self._stop_event.wait(_WORKER_ERROR_WAIT_S):
                    break
                continue

            now = time.monotonic()
            deadlines = [next_reconcile_at]
            if self._embedder is not None:
                deadlines.append(next_embed_poll_at)
            timeout = min(deadlines) - now
            if timeout < 0.0:
                timeout = 0.0
            self._wake_event.wait(timeout)
            self._wake_event.clear()

    # ------------------------------------------------------------------
    # 各步骤
    # ------------------------------------------------------------------

    def _vectorize_due(self, *, force: bool) -> None:
        if self._embedder is None:
            return
        if not force and self._now_ms() < self._embed_retry_after_ms:
            return
        while not self._stop_event.is_set():
            try:
                rows = self._repo.fetch_pending_embeddings(
                    limit=constants.EMBEDDING_BATCH_SIZE
                )
            except Exception as exc:
                self._last_embed_error = (
                    f"读取待向量对话失败：{type(exc).__name__}"
                )
                log.warning(
                    "memory worker embedding fetch failed: %s",
                    type(exc).__name__,
                )
                self._embed_retry_after_ms = self._now_ms() + int(
                    _EMBED_RETRY_COOLDOWN_S * 1000
                )
                return
            if not rows:
                return
            texts = [text for _row_id, text in rows]
            try:
                vectors = self._embedder.encode(texts)
                if len(vectors) != len(rows):
                    raise ValueError("embedding count mismatch")
                items = [
                    (row_id, list(vector))
                    for (row_id, _text), vector in zip(rows, vectors)
                ]
                saved = self._repo.save_embeddings(items=items)
            except Exception as exc:
                self._last_embed_error = f"向量补齐失败：{type(exc).__name__}"
                log.warning(
                    "memory worker embedding step failed: %s",
                    type(exc).__name__,
                )
                self._embed_retry_after_ms = self._now_ms() + int(
                    _EMBED_RETRY_COOLDOWN_S * 1000
                )
                return
            if not saved:
                return

    def _run_manual_extract_loop(self) -> None:
        while (
            not self._stop_event.is_set() and self._manual_event.is_set()
        ):
            self._manual_event.clear()
            while not self._stop_event.is_set():
                report = self._extractor.run_once(manual=True)
                if getattr(report, "status", None) != "ok":
                    break

    def _run_threshold_extract_loop(self) -> None:
        threshold = self._turn_threshold()
        while not self._stop_event.is_set():
            counts = self._repo.count_unprocessed_closed_turns()
            if not any(count >= threshold for count in counts.values()):
                return
            report = self._extractor.run_once(manual=False)
            if getattr(report, "status", None) != "ok":
                return


__all__ = ["MemoryWorker"]
