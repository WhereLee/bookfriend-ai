
from __future__ import annotations

from typing import Literal, Protocol, Sequence

from .session import Session
from .types import SessionEvent, SessionHeader, SessionStat

SessionAccess = Literal["read", "write"]


class SessionLease(Protocol):

    @property
    def session_id(self) -> str: ...

    def release(self) -> None: ...


class SessionHandle(Protocol):

    @property
    def session(self) -> Session: ...

    @property
    def access(self) -> SessionAccess: ...

    @property
    def id(self) -> str: ...

    @property
    def header(self) -> SessionHeader: ...

    @property
    def inherited_event_count(self) -> int: ...

    def read(
        self,
        offset: int = 0,
        length: int | None = None,
    ) -> list[SessionEvent]: ...

    def append(self, events: Sequence[SessionEvent]) -> None: ...

    def flush(self) -> None: ...

    def close(self) -> None: ...


class SessionPersistence(Protocol):

    def create(
        self,
        header: SessionHeader,
        *,
        inherited_event_count: int = 0,
    ) -> SessionHandle: ...

    def open(
        self,
        session_id: str,
        *,
        access: SessionAccess = "read",
    ) -> SessionHandle: ...

    def stat(self, session_id: str) -> SessionStat | None: ...

    def list(self) -> list[SessionStat]: ...


__all__ = [
    "SessionAccess",
    "SessionHandle",
    "SessionLease",
    "SessionPersistence",
]
