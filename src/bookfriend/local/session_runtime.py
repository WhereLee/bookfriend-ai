from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ..harness.session.types import SessionNotFoundError


@dataclass
class SessionSlot:
    handle: Any
    loop: Any
    agent: Any
    meter: Any
    unsubscribe: Callable[[], None]
    status: str = "idle"
    view_seq: int = -1
    view_messages: list[dict[str, Any]] | None = None
    context_key: tuple[Any, ...] | None = None
    context_tokens: int | None = None
    context_tool_key: tuple[tuple[str, int], ...] | None = None
    context_tool_meter: Any = None
    live_text: str = ""
    view_presentations: list[dict[str, Any]] | None = None
    view_usage: dict[str, Any] | None = None
    view_draft: dict[str, Any] | None = None
    published_event_count: int = 0
    route_plan: Any = None
    projection: Any = None
    catalog_entries: list[dict[str, Any]] = field(default_factory=list)
    catalog_ids: set[str] = field(default_factory=set)
    lifecycle: str = "ready"
    active_leases: int = 0
    last_used: float = field(default_factory=time.monotonic)
    retry_state: dict[str, Any] | None = None


class _LoadAttempt:
    __slots__ = ("event", "error")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.error: BaseException | None = None


class SessionLease:
    def __init__(self, registry: "SessionRegistry", slot: SessionSlot) -> None:
        self._registry = registry
        self._slot = slot
        self._released = False

    @property
    def slot(self) -> SessionSlot:
        return self._slot

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._registry._release(self._slot)

    def __enter__(self) -> SessionSlot:
        return self._slot

    def __exit__(self, *_: Any) -> None:
        self.release()


class SessionRegistry:
    def __init__(self, host: Any) -> None:
        self._host = host
        self._lock = host._lock
        self._condition = threading.Condition(self._lock)
        self.slots: dict[str, SessionSlot] = {}
        self.deleting: set[str] = set()
        self.closing: dict[str, SessionSlot] = {}
        self._loading: dict[str, _LoadAttempt] = {}

    def lease(self, session_id: str) -> SessionLease:
        return SessionLease(self, self._acquire(session_id))

    def _acquire(self, session_id: str) -> SessionSlot:
        while True:
            attempt: _LoadAttempt | None = None
            with self._condition:
                if self._host._closed:
                    raise RuntimeError("runtime is closed")
                if session_id in self.deleting:
                    raise SessionNotFoundError(session_id)
                if session_id in self.closing:
                    self._condition.wait()
                    continue
                slot = self.slots.get(session_id)
                if slot is not None and slot.lifecycle == "ready":
                    slot.active_leases += 1
                    slot.last_used = time.monotonic()
                    return slot
                pending = self._loading.get(session_id)
                if pending is None:
                    pending = _LoadAttempt()
                    self._loading[session_id] = pending
                    attempt = pending
                else:
                    while not pending.event.is_set():
                        self._condition.wait()
                    if pending.error is not None:
                        raise pending.error
                    continue
            if attempt is not None:
                return self._load_owned(session_id, attempt)

    def _load_owned(self, session_id: str, attempt: _LoadAttempt) -> SessionSlot:
        slot: SessionSlot | None = None
        error: BaseException | None = None
        try:
            slot = self._host._load_session_slot(session_id)
        except BaseException as exc:
            error = exc
        abort_error: BaseException | None = None
        with self._condition:
            self._loading.pop(session_id, None)
            if error is None and slot is not None:
                if self._host._closed or session_id in self.deleting:
                    abort_error = (
                        SessionNotFoundError(session_id)
                        if session_id in self.deleting
                        else RuntimeError("runtime is closed")
                    )
                else:
                    slot.lifecycle = "ready"
                    slot.active_leases += 1
                    slot.last_used = time.monotonic()
                    self.slots[session_id] = slot
                    attempt.error = None
                    attempt.event.set()
                    self._condition.notify_all()
                    return slot
            attempt.error = error or abort_error
            attempt.event.set()
            self._condition.notify_all()
        if slot is not None:
            self._host._discard_slot(slot)
        if error is not None:
            raise error
        assert abort_error is not None
        raise abort_error

    def _release(self, slot: SessionSlot) -> None:
        with self._condition:
            if slot.active_leases > 0:
                slot.active_leases -= 1
            slot.last_used = time.monotonic()
            self._condition.notify_all()

    def wait_for_load(self, session_id: str) -> None:
        while True:
            with self._condition:
                pending = self._loading.get(session_id)
                if pending is None:
                    return
                while not pending.event.is_set():
                    self._condition.wait()

    def wait_not_closing(self, session_id: str) -> None:
        with self._condition:
            while session_id in self.closing:
                self._condition.wait()

    def notify_all(self) -> None:
        with self._condition:
            self._condition.notify_all()

    def wait_for_leases(self, slot: SessionSlot) -> None:
        with self._condition:
            while slot.active_leases > 0:
                self._condition.wait()

    def register(self, session_id: str, slot: SessionSlot) -> None:
        with self._condition:
            if self._host._closed:
                raise RuntimeError("runtime is closed")
            if session_id in self.deleting:
                raise SessionNotFoundError(session_id)
            slot.lifecycle = "ready"
            slot.active_leases = 0
            slot.last_used = time.monotonic()
            self.slots[session_id] = slot
            self._condition.notify_all()

    def detach(self, session_id: str) -> SessionSlot | None:
        with self._condition:
            slot = self.slots.pop(session_id, None)
            if slot is not None:
                slot.lifecycle = "closing"
            self._condition.notify_all()
            return slot

    def begin_closing(self, session_id: str, slot: SessionSlot) -> None:
        with self._condition:
            slot.lifecycle = "closing"
            self.closing[session_id] = slot
            self._condition.notify_all()

    def end_closing(self, session_id: str) -> None:
        with self._condition:
            self.closing.pop(session_id, None)
            self._condition.notify_all()

    def loaded(self, session_id: str) -> SessionSlot | None:
        with self._lock:
            slot = self.slots.get(session_id)
            return slot if slot is not None and slot.lifecycle == "ready" else None

    def resolve_loaded(self, session_id: str) -> SessionSlot | None:
        while True:
            with self._condition:
                if session_id in self.closing:
                    self._condition.wait()
                    continue
                slot = self.slots.get(session_id)
                if slot is not None and slot.lifecycle == "ready":
                    slot.active_leases += 1
                    slot.last_used = time.monotonic()
                    return slot
                return None


__all__ = ["SessionLease", "SessionRegistry", "SessionSlot"]
