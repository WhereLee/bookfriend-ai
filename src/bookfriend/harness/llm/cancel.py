
from __future__ import annotations

import logging
import threading
import time
from enum import Enum
from typing import Callable

from ..callbacks import run_callback
from .errors import ABORTED, LlmError

log = logging.getLogger(__name__)

Callback = Callable[[], None]


class CancelReason(str, Enum):
    USER = "user"
    DEADLINE = "deadline"
    IDLE_TIMEOUT = "idle_timeout"
    DISPOSED = "disposed"


class CancelToken:

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._event = threading.Event()
        self._reason: CancelReason | None = None
        self._callbacks: list[Callback] = []

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    @property
    def reason(self) -> CancelReason | None:
        with self._lock:
            return self._reason

    def cancel(self, reason: CancelReason = CancelReason.USER) -> None:
        with self._lock:
            if self._event.is_set():
                return
            self._reason = reason
            self._event.set()
            callbacks = tuple(self._callbacks)
            self._callbacks.clear()
        for callback in callbacks:
            run_callback(
                callback,
                label="cancel token callback",
                logger=log,
            )

    def add_callback(self, callback: Callback) -> Callback:

        with self._lock:
            if self._event.is_set():
                run_now = True
            else:
                run_now = False
                self._callbacks.append(callback)
        if run_now:
            run_callback(
                callback,
                label="cancel token callback",
                logger=log,
            )
        return lambda: self._remove_callback(callback)

    def _remove_callback(self, callback: Callback) -> None:
        with self._lock:
            try:
                self._callbacks.remove(callback)
            except ValueError:
                pass

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise LlmError.create("LLM call was cancelled", ABORTED)

    def wait(self, timeout_s: float | None) -> bool:

        return self._event.wait(timeout_s)

    @classmethod
    def combine(cls, *tokens: "CancelToken") -> "CancelToken":
        combined = cls()
        removers: list[Callback] = []

        def cancel_combined() -> None:
            for token in tokens:
                reason = token.reason
                if reason is not None:
                    combined.cancel(reason)
                    break
            else:
                combined.cancel(CancelReason.USER)
            for remove in tuple(removers):
                remove()

        for token in tokens:
            if token.cancelled:
                reason = token.reason or CancelReason.USER
                combined.cancel(reason)
                return combined
            removers.append(token.add_callback(cancel_combined))
        return combined

    @classmethod
    def deadline(
        cls,
        seconds: float,
        reason: CancelReason = CancelReason.DEADLINE,
    ) -> "CancelToken":
        if seconds <= 0:
            token = cls()
            token.cancel(reason)
            return token
        token = cls()
        timer = threading.Timer(seconds, token.cancel, args=(reason,))
        timer.daemon = True
        token._timer = timer
        timer.start()
        return token

    def dispose(self) -> None:
        timer = getattr(self, "_timer", None)
        if timer is not None:
            timer.cancel()
        self.cancel(CancelReason.DISPOSED)


class IdleWatchdog:

    def __init__(self, timeout_s: float, parent: CancelToken | None = None) -> None:
        if timeout_s <= 0:
            raise ValueError("idle timeout must be positive")
        self.timeout_s = timeout_s
        self.token = CancelToken()
        self._activity = threading.Event()
        self._stop = threading.Event()
        self._timed_out = False
        self._thread = threading.Thread(
            target=self._run,
            name="llm-idle-watchdog",
            daemon=True,
        )
        self._parent_remover: Callback | None = None
        if parent is not None:
            self._parent_remover = parent.add_callback(self.close)
        self._thread.start()

    @property
    def timed_out(self) -> bool:
        return self._timed_out

    def pulse(self) -> None:
        self._activity.set()

    def close(self) -> None:
        self._stop.set()
        self._activity.set()
        if self._parent_remover is not None:
            self._parent_remover()
            self._parent_remover = None
        self.token.cancel(CancelReason.DISPOSED)
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.0)

    def _run(self) -> None:
        last_activity = time.monotonic()
        while not self._stop.is_set():
            if self._activity.wait(self.timeout_s):
                self._activity.clear()
                last_activity = time.monotonic()
                continue
            if self._stop.is_set():
                return
            if self._activity.is_set():
                self._activity.clear()
                last_activity = time.monotonic()
                continue
            if time.monotonic() - last_activity < self.timeout_s:
                continue
            self._timed_out = True
            self.token.cancel(CancelReason.IDLE_TIMEOUT)
            return


__all__ = ["CancelReason", "CancelToken", "IdleWatchdog"]
