
from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections import deque
from typing import Any, Callable, Mapping

log = logging.getLogger(__name__)

TRANSIENT_FRAME_TYPES = frozenset({"live"})
DEFAULT_MAX_DURABLE = 256
DEFAULT_MAX_LIVE = 64
_COUNTER_NAMES = (
    "durable_enqueued",
    "durable_sent",
    "durable_dropped",
    "durable_overflows",
    "live_enqueued",
    "live_sent",
    "live_coalesced",
    "live_dropped",
    "live_dropped_overflow",
    "live_dropped_stale",
    "live_dropped_on_overflow",
    "ignored_after_close",
    "ignored_after_overflow",
)

_METRICS_LOCK = threading.Lock()
_METRICS: dict[str, int] = {
    "active_outboxes": 0,
    **{name: 0 for name in _COUNTER_NAMES},
}


class OutboxOverflow(RuntimeError):

    pass


def _observe(**deltas: int) -> None:
    with _METRICS_LOCK:
        for name, delta in deltas.items():
            _METRICS[name] = _METRICS.get(name, 0) + delta


def outbox_metrics() -> dict[str, int]:
    with _METRICS_LOCK:
        return dict(_METRICS)


def _env_limit(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        log.warning("invalid %s=%r; using default %d", name, raw, default)
        return default


def _live_key(frame: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        frame.get("streamId"),
        frame.get("generation"),
        frame.get("sessionId"),
        frame.get("turn"),
        frame.get("step"),
        frame.get("kind"),
    )


def _purges_live(frame: Mapping[str, Any]) -> bool:
    kind = frame.get("type")
    return kind in {"open", "end"} or (
        kind == "error" and bool(frame.get("streamId"))
    )


class Outbox:

    def __init__(
        self,
        *,
        max_durable: int = DEFAULT_MAX_DURABLE,
        max_live: int = DEFAULT_MAX_LIVE,
        on_overflow: Callable[[], None] | None = None,
    ) -> None:
        self._max_durable = max(1, int(max_durable))
        self._max_live = max(1, int(max_live))
        self._on_overflow = on_overflow
        self._durable: deque[dict[str, Any]] = deque()
        self._live: deque[dict[str, Any]] = deque()
        self._live_tail_blocked = True
        self._event = asyncio.Event()
        self._closed = False
        self._overflowed = False
        self._counters = {name: 0 for name in _COUNTER_NAMES}
        _observe(active_outboxes=1)

    @classmethod
    def from_env(
        cls, *, on_overflow: Callable[[], None] | None = None
    ) -> "Outbox":
        return cls(
            max_durable=_env_limit(
                "BOOKFRIEND_MUX_OUTBOX_MAX", DEFAULT_MAX_DURABLE
            ),
            max_live=_env_limit(
                "BOOKFRIEND_MUX_LIVE_OUTBOX_MAX", DEFAULT_MAX_LIVE
            ),
            on_overflow=on_overflow,
        )

    def _bump(self, name: str, amount: int = 1) -> None:
        if amount <= 0:
            return
        self._counters[name] += amount
        _observe(**{name: amount})

    def enqueue(self, frame: Mapping[str, Any]) -> None:
        if self._closed:
            self._bump("ignored_after_close")
            return
        if self._overflowed:
            self._bump("ignored_after_overflow")
            return
        if frame.get("type") in TRANSIENT_FRAME_TYPES:
            self._enqueue_live(frame)
        else:
            self._enqueue_durable(frame)

    async def get(self) -> dict[str, Any] | None:
        while True:
            if self._overflowed:
                raise OutboxOverflow("mux outbox overflowed")
            if self._durable:
                frame = self._durable.popleft()
                self._bump("durable_sent")
                return frame
            if self._live:
                frame = self._live.popleft()
                self._bump("live_sent")
                return frame
            if self._closed:
                return None
            self._event.clear()
            await self._event.wait()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        _observe(active_outboxes=-1)
        self._event.set()

    def snapshot(self) -> dict[str, Any]:
        return {
            "max_durable": self._max_durable,
            "max_live": self._max_live,
            "pending_durable": len(self._durable),
            "pending_live": len(self._live),
            "overflowed": self._overflowed,
            "closed": self._closed,
            **dict(self._counters),
        }

    def _enqueue_live(self, frame: Mapping[str, Any]) -> None:
        self._bump("live_enqueued")
        delta = frame.get("delta")
        tail = (
            self._live[-1]
            if self._live and not self._live_tail_blocked
            else None
        )
        if (
            tail is not None
            and isinstance(delta, str)
            and _live_key(tail) == _live_key(frame)
        ):
            tail["delta"] = str(tail.get("delta") or "") + delta
            self._bump("live_coalesced")
            self._event.set()
            return
        pending = dict(frame)
        self._live.append(pending)
        self._live_tail_blocked = False
        while len(self._live) > self._max_live:
            self._live.popleft()
            self._bump("live_dropped")
            self._bump("live_dropped_overflow")
        self._event.set()

    def _enqueue_durable(self, frame: Mapping[str, Any]) -> None:
        self._bump("durable_enqueued")
        if len(self._durable) >= self._max_durable:
            self._trigger_overflow()
            return
        self._durable.append(dict(frame))
        self._live_tail_blocked = True
        if _purges_live(frame):
            self._discard_live_for(frame.get("streamId"))
        self._event.set()

    def _discard_live_for(self, stream_id: Any) -> None:
        if not isinstance(stream_id, str) or not stream_id:
            return
        kept: deque[dict[str, Any]] = deque()
        dropped = 0
        for frame in self._live:
            if frame.get("streamId") == stream_id:
                dropped += 1
            else:
                kept.append(frame)
        if not dropped:
            return
        self._live = kept
        self._live_tail_blocked = True
        self._bump("live_dropped", dropped)
        self._bump("live_dropped_stale", dropped)

    def _trigger_overflow(self) -> None:
        dropped_durable = len(self._durable) + 1
        dropped_live = len(self._live)
        self._durable.clear()
        self._live.clear()
        self._live_tail_blocked = True
        self._overflowed = True
        self._bump("durable_dropped", dropped_durable)
        self._bump("durable_overflows")
        if dropped_live:
            self._bump("live_dropped", dropped_live)
            self._bump("live_dropped_on_overflow", dropped_live)
        self._event.set()
        if self._on_overflow is not None:
            try:
                self._on_overflow()
            except Exception:
                log.warning("mux outbox overflow hook failed", exc_info=True)


__all__ = [
    "DEFAULT_MAX_DURABLE",
    "DEFAULT_MAX_LIVE",
    "TRANSIENT_FRAME_TYPES",
    "Outbox",
    "OutboxOverflow",
    "outbox_metrics",
]
