
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Sequence

from .types import JobOutputSource

_RETRY_BASE_S = 0.05
_RETRY_MAX_S = 1.0
_RETRY_MAX_EXPONENT = 10


@dataclass
class _SourceState:
    source: JobOutputSource
    cursor: int = 0
    failures: int = 0
    retry_at: float = 0.0


class Pump:

    def __init__(
        self,
        sources: Sequence[JobOutputSource],
        *,
        poll_ms: float | None = None,
        is_closed: Callable[[], bool],
        append: Callable[[str, "str | None", bool], None],
        spill: Callable[[int, "str | None"], None],
        logger: logging.Logger | None = None,
    ) -> None:
        del poll_ms
        for source in sources:
            if not callable(getattr(source, "wait", None)):
                raise ValueError("JobOutputSource.wait is required")
        self._states = [_SourceState(source=source) for source in sources]
        self._is_closed = is_closed
        self._append = append
        self._spill = spill
        self._logger = logger or logging.getLogger(__name__)
        self._stop = threading.Event()
        self._notify = threading.Event()
        self._waiters = [
            threading.Thread(
                target=self._watch,
                args=(source,),
                name=f"harness-jobs-watch-{index}",
                daemon=True,
            )
            for index, source in enumerate(sources)
        ]
        self._thread = threading.Thread(
            target=self._run, name="harness-jobs-pump", daemon=True
        )

    def start(self) -> None:
        for watcher in self._waiters:
            watcher.start()
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._notify.set()

    def join(self) -> None:
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join()

    def _watch(self, source: JobOutputSource) -> None:
        wait = source.wait
        if wait is None:
            return
        while not self._stop.is_set():
            try:
                wait(None)
            except Exception:
                break
            if self._stop.is_set():
                return
            self._notify.set()

    def _drain(self) -> None:
        now = time.monotonic()
        for index, state in enumerate(self._states):
            if state.retry_at > now:
                continue
            try:
                read = state.source.read(state.cursor)
            except Exception as error:
                state.failures += 1
                delay = min(
                    _RETRY_MAX_S,
                    _RETRY_BASE_S
                    * (2 ** min(state.failures - 1, _RETRY_MAX_EXPONENT)),
                )
                state.retry_at = now + delay
                self._logger.warning(
                    "jobs: output source read failed (attempt %d); retrying "
                    "in %.3fs: %s",
                    state.failures,
                    delay,
                    error,
                )
                continue
            state.failures = 0
            state.retry_at = 0.0
            state.cursor = read.next_offset
            self._spill(index, read.spill_path)
            if read.text == "":
                continue
            self._append(read.text, state.source.channel, read.lossy)

    def _run(self) -> None:
        while not self._stop.is_set() and not self._is_closed():
            self._drain()
            now = time.monotonic()
            pending_retry = [state.retry_at for state in self._states if state.retry_at > now]
            if pending_retry:
                timeout: float | None = max(0.0, min(pending_retry) - now)
            elif any(state.failures and state.retry_at == 0.0 for state in self._states):
                timeout = 0.0
            else:
                timeout = None
            self._notify.wait(timeout)
            self._notify.clear()
        self._drain()


__all__ = ["Pump"]
