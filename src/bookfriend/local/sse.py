from __future__ import annotations

import logging
import queue
import threading
from typing import Any, Callable

log = logging.getLogger(__name__)


class SubscriptionBuffer:
    def __init__(self, maxsize: int) -> None:
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=maxsize)
        self._lock = threading.Lock()
        self._wake: Callable[[], None] | None = None
        self.overflow = False

    def set_wake(self, wake: Callable[[], None] | None) -> None:
        with self._lock:
            self._wake = wake

    def notify(self) -> None:
        with self._lock:
            wake = self._wake
        if wake is not None:
            try:
                wake()
            except Exception as exc:
                log.warning(
                    "sse wake callback failed: %s", type(exc).__name__, exc_info=True
                )

    def put_nowait(self, item: dict[str, Any]) -> None:
        self._queue.put_nowait(item)
        self.notify()

    def get_nowait(self) -> dict[str, Any]:
        return self._queue.get_nowait()

    def empty(self) -> bool:
        return self._queue.empty()

    def qsize(self) -> int:
        return self._queue.qsize()


__all__ = ["SubscriptionBuffer"]
