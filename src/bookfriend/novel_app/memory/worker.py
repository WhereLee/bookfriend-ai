"""记忆系统后台守护线程（事件驱动摄入版）。

单后台线程：
- 启动先执行一次 `reconcile_all()` catch-up（补进程未运行期间的会话变更）；
- 之后由 runtime 会话事件监听器调用 `notify_session()` 入队（仅 `turn/end`），
  线程被唤醒后逐会话 `project_session()` 增量投影（无周期全量轮询）；
- 投影后按 `turn_threshold`（或手动 `request_manual_extract`）触发 `extractor.run_once`；
- 周期复习 `review_engine.run_once()` 按 `MEMORY_REVIEW_INTERVAL_S` 到期触发；
- 线程内异常只写 `_last_worker_error` 并记日志，不让线程静默死掉；
  `status_snapshot()` 暴露固定键（含 cooldownError）供 HTTP 状态查询。
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from typing import Any

from . import constants
from .config import MemorySettings
from .extractor import ExtractRunReport
from .repo import MemoryRepo

log = logging.getLogger(__name__)

_WORKER_THREAD_NAME = "bookfriend-memory-worker"


def _report_job_fields(report: ExtractRunReport) -> dict[str, Any]:
    return {
        "applied_operations": int(report.applied_operations or 0),
        "profile_updates_applied": int(report.profile_updates_applied or 0),
        "memory_points_applied": int(report.memory_points_applied or 0),
        "prompt_updated": bool(report.prompt_updated),
        "prompt_decision_reason": str(report.prompt_decision_reason or ""),
    }


class MemoryWorker:
    """单后台守护线程 worker；构造不启动，`start()` 幂等。"""

    def __init__(
        self,
        projector: Any,
        extractor: Any,
        repo: MemoryRepo,
        settings: MemorySettings,
        clock_ms: Any = None,
        review_engine: Any = None,
    ) -> None:
        self._projector = projector
        self._extractor = extractor
        self._repo = repo
        self._settings = settings
        self._clock_ms = clock_ms
        self._review_engine = review_engine
        self._next_review_ms: int | None = None
        self._thread: threading.Thread | None = None
        self._start_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._manual_event = threading.Event()
        self._pending_lock = threading.Lock()
        self._pending_order: list[str] = []
        self._pending_set: set[str] = set()
        self._manual_lock = threading.Lock()
        self._manual_scopes: list[str | None] = []
        self._compaction_lock = threading.Lock()
        self._pending_compactions: list[tuple[str, int | None]] = []
        self._pending_compaction_keys: set[tuple[str, int | None]] = set()
        self._compaction_job_lock = threading.Lock()
        self._compaction_jobs: list[tuple[int, str | None]] = []
        self._startup_catchup_pending = False
        self._last_worker_error: str | None = None

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    def start(self) -> None:
        with self._start_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._wake_event.clear()
            self._next_review_ms = self._now_ms()
            self._startup_catchup_pending = True
            thread = threading.Thread(
                target=self._run,
                name=_WORKER_THREAD_NAME,
                daemon=True,
            )
            self._thread = thread
            thread.start()

    def close(self, timeout_s: float = constants.WORKER_CLOSE_TIMEOUT_S) -> None:
        self._stop_event.set()
        self._wake_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout_s)
            if thread.is_alive():
                log.warning(
                    "memory worker did not stop within %.1fs", timeout_s
                )

    def request_manual_extract(self, book_id: str | None = None) -> None:
        scope = book_id if isinstance(book_id, str) and book_id.strip() else None
        with self._manual_lock:
            if scope not in self._manual_scopes:
                self._manual_scopes.append(scope)
        self._manual_event.set()
        self._wake_event.set()

    def notify_compaction(self, session_id: str, compaction_seq: int | None = None) -> None:
        if not isinstance(session_id, str) or not session_id.strip():
            return
        key = (session_id.strip(), compaction_seq)
        with self._compaction_lock:
            if key in self._pending_compaction_keys:
                return
            self._pending_compaction_keys.add(key)
            self._pending_compactions.append(key)
        self._wake_event.set()

    def cleanup_deleted_session(self, session_id: str) -> bool:
        try:
            self._repo.cleanup_deleted_session(session_id, now_ms=self._now_ms())
        except Exception as exc:
            self._last_worker_error = (
                f"删除会话后的记忆清理失败：{type(exc).__name__}"
            )
            log.warning(
                "memory session cleanup failed: %s", type(exc).__name__, exc_info=True
            )
            return False
        with self._pending_lock:
            self._pending_set.discard(session_id)
            self._pending_order = [item for item in self._pending_order if item != session_id]
        with self._compaction_lock:
            self._pending_compactions = [
                item for item in self._pending_compactions if item[0] != session_id
            ]
            self._pending_compaction_keys = set(self._pending_compactions)
        return True

    def cleanup_deleted_book(self, book_id: str) -> bool:
        try:
            self._repo.cleanup_deleted_book(book_id, now_ms=self._now_ms())
        except Exception as exc:
            self._last_worker_error = f"删除书籍后的记忆清理失败：{type(exc).__name__}"
            log.warning(
                "memory book cleanup failed: %s", type(exc).__name__, exc_info=True
            )
            return False
        return True

    def notify_session(self, session_id: str) -> None:
        if not isinstance(session_id, str):
            return
        key = session_id.strip()
        if not key:
            return
        with self._pending_lock:
            if key in self._pending_set:
                return
            self._pending_set.add(key)
            self._pending_order.append(key)
        self._wake_event.set()

    def status_snapshot(self) -> dict[str, Any]:
        cooldown: dict | None = None
        cooldown_error: str | None = None
        store = (
            self._extractor.cooldown_store if self._extractor is not None else None
        )
        if store is not None:
            try:
                value = store.get()
            except Exception as exc:
                detail = str(exc).strip()
                cooldown_error = (
                    f"记忆冷却状态读取失败：{detail}"
                    if detail
                    else f"记忆冷却状态读取失败：{type(exc).__name__}"
                )
                log.warning(
                    "memory worker cooldown read failed: %s",
                    type(exc).__name__,
                )
            else:
                if isinstance(value, dict):
                    cooldown = value
                elif value is not None:
                    cooldown_error = "记忆冷却状态格式非法"
        thread = self._thread
        return {
            "alive": bool(thread is not None and thread.is_alive()),
            "lastWorkerError": self._last_worker_error,
            "cooldown": cooldown,
            "cooldownError": cooldown_error,
        }

    # ------------------------------------------------------------------
    # 时间与阈值
    # ------------------------------------------------------------------

    def _now_ms(self) -> int:
        if self._clock_ms is not None:
            return int(self._clock_ms())
        return int(time.time() * 1000)

    def _turn_threshold(self) -> int:
        return self._settings.turn_threshold

    # ------------------------------------------------------------------
    # 主循环
    # ------------------------------------------------------------------

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                if self._startup_catchup_pending:
                    self._startup_catchup_pending = False
                    self._projector.reconcile_all()
                self._drain_pending_sessions()
                if self._stop_event.is_set():
                    break
                self._prepare_compaction_jobs()
                self._process_compaction_jobs()
                if self._stop_event.is_set():
                    break
                self._review_if_due()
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
                if self._stop_event.wait(constants.WORKER_ERROR_WAIT_S):
                    break
                continue
            self._wait_for_next_wake()

    def _wait_for_next_wake(self) -> None:
        timeout: float | None = None
        if self._review_engine is not None and self._next_review_ms is not None:
            timeout = max(0.0, (self._next_review_ms - self._now_ms()) / 1000.0)
        self._wake_event.wait(timeout)
        self._wake_event.clear()

    def _drain_pending_sessions(self) -> None:
        with self._pending_lock:
            if not self._pending_order:
                return
            session_ids = list(self._pending_order)
            self._pending_order.clear()
            self._pending_set.clear()
        for session_id in session_ids:
            try:
                self._projector.project_session(session_id)
            except Exception as exc:
                self._last_worker_error = (
                    f"后台记忆对账失败：{type(exc).__name__}"
                )
                log.warning(
                    "memory worker project failed: session=%s error=%s",
                    session_id,
                    type(exc).__name__,
                )

    # ------------------------------------------------------------------
    # 各步骤
    # ------------------------------------------------------------------

    def _review_if_due(self) -> None:
        engine = self._review_engine
        if engine is None:
            return
        next_review_ms = self._next_review_ms
        if next_review_ms is not None and self._now_ms() < next_review_ms:
            return
        try:
            engine.run_once()
        except Exception as exc:
            self._last_worker_error = (
                f"记忆复习任务执行异常：{type(exc).__name__}"
            )
            log.warning(
                "memory worker review failed: %s",
                type(exc).__name__,
                exc_info=True,
            )
        finally:
            self._next_review_ms = self._now_ms() + int(
                constants.MEMORY_REVIEW_INTERVAL_S * 1000
            )

    def _prepare_compaction_jobs(self) -> None:
        with self._compaction_lock:
            if not self._pending_compactions:
                return
            pending = list(self._pending_compactions)
        processed: set[tuple[str, int | None]] = set()
        for session_id, compaction_seq in pending:
            try:
                self._projector.project_session(session_id)
                state = self._repo.get_ingest_cursor_state(session_id)
                book_id = state.book_id
            except Exception as exc:
                self._last_worker_error = (
                    f"压缩事件后的会话投影失败：{type(exc).__name__}"
                )
                log.warning(
                    "memory compaction project failed: session=%s error=%s",
                    session_id,
                    type(exc).__name__,
                )
                processed.add((session_id, compaction_seq))
                continue
            counts = self._repo.count_unprocessed_closed_turns()
            if book_id not in counts or counts.get(book_id, 0) <= 0:
                continue
            dedupe_key = f"compaction:{session_id}:{compaction_seq}"
            try:
                job, created = self._repo.create_extract_job(
                    dedupe_key=dedupe_key,
                    book_id=book_id,
                    session_id=session_id,
                    trigger="compaction",
                    compaction_seq=compaction_seq,
                    now_ms=self._now_ms(),
                )
            except Exception as exc:
                self._last_worker_error = (
                    f"创建压缩抽取任务失败：{type(exc).__name__}"
                )
                log.warning(
                    "memory compaction job create failed: %s",
                    type(exc).__name__,
                    exc_info=True,
                )
                processed.add((session_id, compaction_seq))
                continue
            processed.add((session_id, compaction_seq))
            if created:
                with self._compaction_job_lock:
                    self._compaction_jobs.append((job.id, book_id))
        if processed:
            with self._compaction_lock:
                self._pending_compactions = [
                    item
                    for item in self._pending_compactions
                    if item not in processed
                ]
                self._pending_compaction_keys = set(self._pending_compactions)

    def _process_compaction_jobs(self) -> None:
        while not self._stop_event.is_set():
            with self._compaction_job_lock:
                if not self._compaction_jobs:
                    return
                job_id, book_id = self._compaction_jobs.pop(0)
            self._repo.update_extract_job(
                job_id,
                status="running",
                attempts=1,
                now_ms=self._now_ms(),
            )
            report_fields: dict[str, Any] = {}
            try:
                report = self._extractor.run_once(
                    manual=True, book_id=book_id, trigger="compaction"
                )
                status = report.status
                if status in ("ok", "no_work"):
                    final_status = "applied"
                    error_text = None
                else:
                    final_status = "failed"
                    error_text = report.error or status
                report_fields = _report_job_fields(report)
            except Exception as exc:
                final_status = "failed"
                error_text = f"{type(exc).__name__}: {exc}"[
                    : constants.B_ERROR_SUMMARY_MAX_CHARS
                ]
                self._last_worker_error = (
                    f"压缩抽取任务执行失败：{type(exc).__name__}"
                )
                log.warning(
                    "memory compaction extract failed: %s",
                    type(exc).__name__,
                    exc_info=True,
                )
            try:
                self._repo.update_extract_job(
                    job_id,
                    status=final_status,
                    last_error=error_text,
                    now_ms=self._now_ms(),
                    **report_fields,
                )
            except Exception as exc:
                self._last_worker_error = f"更新抽取任务状态失败：{type(exc).__name__}"
                log.warning(
                    "memory extract job update failed: %s",
                    type(exc).__name__,
                    exc_info=True,
                )

    def _create_run_job(self, *, book_id: str | None, trigger: str) -> int:
        job, _created = self._repo.create_extract_job(
            dedupe_key=f"{trigger}:{uuid.uuid4().hex}",
            book_id=book_id,
            session_id=None,
            trigger=trigger,
            compaction_seq=None,
            now_ms=self._now_ms(),
        )
        return job.id

    def _finish_run_job(
        self, job_id: int, *, report: ExtractRunReport, ok: bool
    ) -> None:
        fields = _report_job_fields(report) if ok else {}
        try:
            self._repo.update_extract_job(
                job_id,
                status="applied" if ok else "failed",
                attempts=1,
                last_error=report.error,
                now_ms=self._now_ms(),
                **fields,
            )
        except Exception as exc:
            self._last_worker_error = f"更新抽取任务状态失败：{type(exc).__name__}"
            log.warning(
                "failed to update extract job row: %s",
                type(exc).__name__,
                exc_info=True,
            )

    def _run_manual_extract_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._manual_lock:
                if not self._manual_scopes:
                    self._manual_event.clear()
                    return
                scope = self._manual_scopes.pop(0)
            while not self._stop_event.is_set():
                job_id = self._create_run_job(book_id=scope, trigger="manual")
                report = self._extractor.run_once(
                    manual=True, book_id=scope, trigger="manual"
                )
                status = report.status
                self._finish_run_job(job_id, report=report, ok=status == "ok")
                if status != "ok":
                    break
            with self._manual_lock:
                if not self._manual_scopes:
                    self._manual_event.clear()
                    return

    def _run_threshold_extract_loop(self) -> None:
        threshold = self._turn_threshold()
        while not self._stop_event.is_set():
            counts = self._repo.count_unprocessed_closed_turns()
            if not any(count >= threshold for count in counts.values()):
                return
            job_id = self._create_run_job(book_id=None, trigger="threshold")
            report = self._extractor.run_once(manual=False, trigger="threshold")
            status = report.status
            self._finish_run_job(job_id, report=report, ok=status == "ok")
            if status != "ok":
                return


__all__ = ["MemoryWorker"]
