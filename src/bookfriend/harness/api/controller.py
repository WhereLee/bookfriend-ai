
from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from ..callbacks import run_callback
from ..projection.registry import ProjectionRegistry, default_registry
from ..session.session import Session
from .contract import (
    patch_entries,
    projection_entries,
    snapshot_contract,
    view_schema,
)

log = logging.getLogger(__name__)

Authorizer = Callable[[str, str, str], bool]


class ServiceError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class HarnessSessionService:

    def __init__(
        self,
        registry: ProjectionRegistry | None = None,
        authorizer: Authorizer | None = None,
    ) -> None:
        self.registry = registry or default_registry()
        self.authorizer = authorizer
        self._sessions: dict[str, Session] = {}
        self._generation = 0
        self._lock = threading.RLock()
        self._listeners: list[Callable[[str], None]] = []
        self._session_listeners: dict[str, Callable[[], None]] = {}
        self._cache_lock = threading.Lock()
        self._fold_cache: dict[str, tuple[int, dict[str, Any]]] = {}
        self._cache_epochs: dict[str, int] = {}

    def register(self, session: Session) -> None:
        with self._cache_lock:
            self._fold_cache.pop(session.id, None)
            self._cache_epochs[session.id] = (
                self._cache_epochs.get(session.id, 0) + 1
            )
        with self._lock:
            previous = self._session_listeners.pop(session.id, None)
            self._sessions[session.id] = session
        if previous is not None:
            previous()
        unsubscribe = session.add_listener(
            lambda _events, session_id=session.id: self._notify(session_id)
        )
        with self._lock:
            self._session_listeners[session.id] = unsubscribe
        self._notify(session.id)

    def unregister(self, session_id: str) -> None:
        with self._cache_lock:
            self._fold_cache.pop(session_id, None)
            self._cache_epochs[session_id] = (
                self._cache_epochs.get(session_id, 0) + 1
            )
        with self._lock:
            self._sessions.pop(session_id, None)
            unsubscribe = self._session_listeners.pop(session_id, None)
        if unsubscribe is not None:
            unsubscribe()
        self._notify(session_id)

    def subscribe(self, listener: Callable[[str], None]) -> Callable[[], None]:

        with self._lock:
            self._listeners.append(listener)

        def remove() -> None:
            with self._lock:
                try:
                    self._listeners.remove(listener)
                except ValueError:
                    return

        return remove

    def _notify(self, session_id: str) -> None:
        with self._lock:
            listeners = tuple(self._listeners)
        for listener in listeners:
            run_callback(
                listener,
                session_id,
                label=f"session service listener ({session_id})",
                logger=log,
            )

    def session(self, session_id: str) -> Session:
        with self._lock:
            session = self._sessions.get(session_id)
        if session is None:
            raise ServiceError("NOT_FOUND", f"unknown session: {session_id}")
        return session

    def authorize(self, principal: str, session_id: str, action: str) -> bool:
        if self.authorizer is None:
            return principal == "owner"
        return bool(
            self.authorizer(principal, f"session:{session_id}", action)
        )

    def next_generation(self) -> int:
        with self._lock:
            self._generation += 1
            return self._generation

    def _views(self, session: Session) -> tuple[int, dict[str, Any]]:
        with session.lock:
            seq = session.seq
            views = self.registry.snapshot(session)
        return seq, views

    def snapshot(self, session_id: str) -> dict[str, Any]:
        session = self.session(session_id)
        seq, views = self._views(session)
        return snapshot_contract(
            session_id=session.id,
            seq=seq,
            header=session.header.to_record(),
            registry=self.registry,
            views=views,
        )

    def patches(
        self,
        session_id: str,
        previous: dict[str, dict[str, Any]],
        keys: tuple[str, ...] | None = None,
    ) -> tuple[int, list[dict[str, Any]]]:
        session = self.session(session_id)
        seq, views = self._views(session)
        return seq, patch_entries(
            self.registry, views, previous, keys=keys
        )

    def patches_since(
        self,
        session_id: str,
        after_seq: int,
        previous: dict[str, dict[str, Any]],
        keys: tuple[str, ...] | None = None,
    ) -> list[tuple[int, list[dict[str, Any]]]]:

        if after_seq < 0:
            raise ServiceError(
                "PROTOCOL_ERROR", "after_seq must be non-negative"
            )
        with self._cache_lock:
            cached = self._fold_cache.get(session_id)
            epoch = self._cache_epochs.get(session_id, 0)
        session = self.session(session_id)
        with session.lock:
            events = tuple(session.events)
        total = len(events)
        if after_seq > total:
            raise ServiceError(
                "STALE_CURSOR",
                f"after_seq {after_seq} is ahead of session seq {total}",
            )
        projections = self.registry.projections
        current_keys = {projection.key for projection in projections}
        with self._cache_lock:
            if self._cache_epochs.get(session_id, 0) != epoch:
                cached = None
        states: dict[str, Any]
        start = 0
        if (
            cached is not None
            and cached[0] <= min(after_seq, total)
            and set(cached[1]) == current_keys
        ):
            start, cached_states = cached
            states = dict(cached_states)
        else:
            states = {
                projection.key: projection.init(
                    session.header, session.inherited_event_count
                )
                for projection in projections
            }
        for cut in range(start + 1, after_seq + 1):
            event = events[cut - 1]
            for projection in projections:
                states[projection.key] = projection.apply(
                    states[projection.key], event
                )
        subscribed = [
            projection
            for projection in projections
            if keys is None or projection.key in keys
        ]
        emitted = dict(previous)
        frames: list[tuple[int, list[dict[str, Any]]]] = []
        for cut in range(after_seq + 1, total + 1):
            event = events[cut - 1]
            for projection in projections:
                states[projection.key] = projection.apply(
                    states[projection.key], event
                )
            patches: list[dict[str, Any]] = []
            for projection in subscribed:
                key = projection.key
                value = projection.view(states[key])
                old = emitted.get(key)
                if old is not None and old.get("value") == value:
                    continue
                entry = {
                    "key": key,
                    "stateVersion": projection.state_version,
                    "viewSchema": view_schema(key, projection.state_version),
                    "value": value,
                }
                patches.append(entry)
                emitted[key] = entry
            frames.append((cut, patches))
        with self._cache_lock:
            if self._cache_epochs.get(session_id, 0) == epoch:
                existing = self._fold_cache.get(session_id)
                if existing is None or existing[0] <= total:
                    self._fold_cache[session_id] = (total, dict(states))
        return frames

    def read_page(
        self,
        session_id: str,
        after_seq: int,
        keys: tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        if after_seq < 0:
            raise ServiceError("PROTOCOL_ERROR", "after_seq must be non-negative")
        session = self.session(session_id)
        seq, views = self._views(session)
        if after_seq > seq:
            raise ServiceError(
                "STALE_CURSOR",
                f"after_seq {after_seq} is ahead of session seq {seq}",
            )
        entries = projection_entries(self.registry, views)
        if keys is not None:
            entries = {
                key: entry for key, entry in entries.items() if key in keys
            }
        return {
            "type": "item",
            "seq": seq,
            "patches": list(entries.values()),
            "repair": True,
        }

    def session_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._sessions)

    def session_list(self, principal: str = "owner") -> dict[str, Any]:
        with self._lock:
            sessions = list(self._sessions.values())
        return {
            "sessions": [
                {"id": session.id, "seq": session.seq}
                for session in sessions
                if self.authorize(principal, session.id, "read")
            ],
        }


__all__ = ["Authorizer", "HarnessSessionService", "ServiceError"]
