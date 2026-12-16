
from __future__ import annotations

import logging
from typing import Any, Protocol

from ..session.session import Session
from ..session.types import SessionEvent, SessionHeader

log = logging.getLogger(__name__)


class ProjectionDefinition(Protocol):
    key: str
    state_version: int

    def init(self, header: SessionHeader, inherited_event_count: int) -> Any: ...

    def apply(self, state: Any, event: SessionEvent) -> Any: ...

    def view(self, state: Any) -> Any: ...


class ProjectionRegistry:

    def __init__(self, projections: list[ProjectionDefinition] | None = None):
        self._projections = list(projections or [])

    @property
    def projections(self) -> tuple[ProjectionDefinition, ...]:
        return tuple(self._projections)

    def register(self, projection: ProjectionDefinition) -> None:
        if any(item.key == projection.key for item in self._projections):
            raise ValueError(f"projection already registered: {projection.key}")
        self._projections.append(projection)

    def snapshot(self, session: Session) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for projection in self._projections:
            values[projection.key] = self._snapshot_one(projection, session)
        return values

    def snapshot_with_states(
        self, session: Session
    ) -> tuple[dict[str, Any], dict[str, Any], bool]:
        events = tuple(session.events)
        states: dict[str, Any] = {}
        views: dict[str, Any] = {}
        ok = True
        for projection in self._projections:
            try:
                state = projection.init(
                    session.header,
                    session.inherited_event_count,
                )
                for event in events:
                    try:
                        state = projection.apply(state, event)
                    except Exception:
                        log.warning(
                            "projection %r failed to apply event seq %s; "
                            "view falls back to the last good state",
                            projection.key,
                            event.seq,
                            exc_info=True,
                        )
                        ok = False
                        break
                states[projection.key] = state
                try:
                    views[projection.key] = projection.view(state)
                except Exception:
                    log.warning(
                        "projection %r failed to produce a view; emitting null",
                        projection.key,
                        exc_info=True,
                    )
                    views[projection.key] = None
                    ok = False
            except Exception:
                log.warning(
                    "projection %r failed to initialize; emitting null",
                    projection.key,
                    exc_info=True,
                )
                states[projection.key] = None
                views[projection.key] = None
                ok = False
        return states, views, ok

    def _snapshot_one(
        self,
        projection: ProjectionDefinition,
        session: Session,
    ) -> Any:

        try:
            state = projection.init(
                session.header,
                session.inherited_event_count,
            )
            for event in session.events:
                try:
                    state = projection.apply(state, event)
                except Exception:
                    log.warning(
                        "projection %r failed to apply event seq %s; "
                        "view falls back to the last good state",
                        projection.key,
                        event.seq,
                        exc_info=True,
                    )
                    break
            return projection.view(state)
        except Exception:
            log.warning(
                "projection %r failed to produce a view; emitting null",
                projection.key,
                exc_info=True,
            )
            return None

    def session_view(self, session: Session) -> dict[str, Any]:
        return {
            "session": session.header.to_record(),
            "seq": session.seq,
            "projections": self.snapshot(session),
        }


def default_registry() -> ProjectionRegistry:
    from .definitions import (
        ActiveTurnProjection,
        LatestTurnProjection,
        PendingAskProjection,
        SessionListProjection,
        TranscriptProjection,
    )

    return ProjectionRegistry(
        [
            TranscriptProjection(),
            SessionListProjection(),
            ActiveTurnProjection(),
            LatestTurnProjection(),
            PendingAskProjection(),
        ]
    )


__all__ = [
    "ProjectionDefinition",
    "ProjectionRegistry",
    "default_registry",
]
