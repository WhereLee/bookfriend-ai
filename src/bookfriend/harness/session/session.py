
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Iterable, Protocol, Sequence

from ..callbacks import run_callback
from .events import derive_event_message, json_value, validate_event
from .surface import SessionSurface
from .types import (
    SURFACE_EVENT_TYPES,
    EventInput,
    SessionClosedError,
    SessionEvent,
    SessionHeader,
    SessionReadOnlyError,
    SessionValidationError,
    SurfaceOp,
)

log = logging.getLogger(__name__)


class SessionSink(Protocol):

    def append(self, events: Sequence[SessionEvent]) -> None: ...

    def flush(self) -> None: ...

    def close(self) -> None: ...


def now_ms() -> int:
    return int(time.time() * 1000)


def _missing_source_seqs(sources: Iterable[int], available: int) -> list[int]:
    return sorted({seq for seq in sources if seq < 0 or seq >= available})


def _needs_surface_probe(event: SessionEvent) -> bool:
    return event.surface_op is not None and event.surface_op.op != "append"


class Session:

    def __init__(
        self,
        header: SessionHeader,
        events: Iterable[SessionEvent] = (),
        *,
        inherited_event_count: int = 0,
        sink: SessionSink | None = None,
        read_only: bool = False,
        persisted_event_count: int | None = None,
    ):
        if inherited_event_count < 0:
            raise SessionValidationError("inherited_event_count must be non-negative")
        self.header = header
        self.inherited_event_count = inherited_event_count
        self._lock = threading.RLock()
        self._events: list[SessionEvent] = []
        self._surface = SessionSurface()
        self._sink = sink
        self._read_only = read_only
        self._closed = False
        self._close_error: BaseException | None = None
        self._listeners: list[Callable[[list[SessionEvent]], None]] = []
        for event in events:
            if event.seq != len(self._events):
                raise SessionValidationError(
                    f"session events must be contiguous: expected {len(self._events)}, got {event.seq}"
                )
            validate_event(event)
            missing = _missing_source_seqs(
                event.source_event_seqs, event.seq
            )
            if missing:
                raise SessionValidationError(
                    "source_event_seqs reference unknown events: "
                    + ", ".join(str(seq) for seq in sorted(missing))
                )
            self._events.append(event)
            self._surface.apply(event)
        if inherited_event_count > len(self._events):
            raise SessionValidationError(
                "inherited_event_count exceeds the loaded event count"
            )
        self._persisted_event_count = (
            len(self._events)
            if persisted_event_count is None
            else int(persisted_event_count)
        )
        if not 0 <= self._persisted_event_count <= len(self._events):
            raise SessionValidationError("persisted_event_count is out of range")

    @property
    def id(self) -> str:
        return self.header.id

    @property
    def lock(self) -> threading.RLock:

        return self._lock

    @property
    def seq(self) -> int:
        return len(self._events)

    @property
    def events(self) -> tuple[SessionEvent, ...]:
        return tuple(self._events)

    def snapshot(self) -> tuple[int, tuple[SessionEvent, ...]]:

        with self._lock:
            return len(self._events), tuple(self._events)

    def snapshot_at(
        self, count: int
    ) -> tuple[int, tuple[SessionEvent, ...], list[dict[str, Any]]]:
        with self._lock:
            total = len(self._events)
            selected = max(0, min(int(count), total))
            events = tuple(self._events[:selected])
            if selected == total:
                messages = self._surface.derive_messages(
                    {event.seq: event for event in events}
                )
            else:
                surface = SessionSurface()
                surface.apply_all(events)
                messages = surface.derive_messages(
                    {event.seq: event for event in events}
                )
            return selected, events, messages

    @property
    def persisted_event_count(self) -> int:

        return self._persisted_event_count

    @property
    def persisted_events(self) -> tuple[SessionEvent, ...]:
        return tuple(self._events[: self._persisted_event_count])

    @property
    def surface_nodes(self) -> tuple[int, ...]:
        return self._surface.nodes

    @property
    def surface_generation(self) -> int:

        with self._lock:
            return self._surface.generation

    @property
    def read_only(self) -> bool:
        return self._read_only

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def close_error(self) -> BaseException | None:
        return self._close_error

    def _assert_open(self) -> None:
        if self._closed:
            raise SessionClosedError(f"session {self.id!r} is closed")

    def _assert_writable(self) -> None:
        self._assert_open()
        if self._read_only:
            raise SessionReadOnlyError(f"session {self.id!r} is read-only")

    def event_at(self, seq: int) -> SessionEvent | None:
        if 0 <= seq < len(self._events):
            return self._events[seq]
        return None

    def read_events(
        self,
        offset: int = 0,
        length: int | None = None,
    ) -> list[SessionEvent]:
        if offset < 0:
            raise SessionValidationError("offset must be non-negative")
        if length is not None and length < 0:
            raise SessionValidationError("length must be non-negative")
        end = len(self._events) if length is None else offset + length
        return self._events[offset:end]

    def _event_map(self) -> dict[int, SessionEvent]:
        return {event.seq: event for event in self._events}

    def derive_messages(self) -> list[dict[str, Any]]:

        with self._lock:
            self._assert_open()
            return self._surface.derive_messages(self._event_map())

    def derive_event_message(self, event: SessionEvent) -> dict[str, Any] | None:
        return derive_event_message(event)

    def append(
        self,
        event_type: str,
        data: dict[str, Any],
        *,
        surface_op: SurfaceOp | None = None,
        source_event_seqs: Iterable[int] = (),
        ignorable: bool = False,
        time: int | None = None,
    ) -> SessionEvent:

        sources = tuple(int(seq) for seq in source_event_seqs)
        if event_type in SURFACE_EVENT_TYPES:
            if surface_op is None:
                surface_op = SurfaceOp("append")
        elif surface_op is not None or sources:
            raise SessionValidationError(
                f"non-surface event {event_type!r} must not carry surface metadata"
            )
        committed = self.append_events(
            [
                EventInput(
                    type=event_type,
                    data=data,
                    surface_op=surface_op,
                    source_event_seqs=sources,
                    ignorable=ignorable,
                    time=time,
                )
            ]
        )
        return committed[0]

    def append_events(self, inputs: Sequence[EventInput]) -> list[SessionEvent]:

        with self._lock:
            self._assert_writable()
            if not inputs:
                return []
            stamp = now_ms()
            candidates: list[SessionEvent] = []
            base = len(self._events)
            for index, item in enumerate(inputs):
                data = json_value(item.data)
                event = SessionEvent(
                    seq=base + index,
                    time=stamp if item.time is None else int(item.time),
                    type=item.type,
                    data=data,
                    surface_op=item.surface_op,
                    source_event_seqs=tuple(int(seq) for seq in item.source_event_seqs),
                    ignorable=item.ignorable,
                )
                validate_event(event)
                missing = _missing_source_seqs(
                    event.source_event_seqs, event.seq
                )
                if missing:
                    raise SessionValidationError(
                        "source_event_seqs reference unknown events: "
                        + ", ".join(str(seq) for seq in sorted(missing))
                    )
                candidates.append(event)

            if any(_needs_surface_probe(event) for event in candidates):
                probe = SessionSurface(list(self._surface.nodes))
                for event in candidates:
                    probe.apply(event)

            if self._sink is not None:
                self._sink.append(candidates)
            self._events.extend(candidates)
            for event in candidates:
                self._surface.apply(event)
            self._persisted_event_count = len(self._events)
        self._notify(candidates)
        return candidates

    def append_committed(self, events: Sequence[SessionEvent]) -> None:

        with self._lock:
            self._assert_writable()
            if not events:
                return
            base = len(self._events)
            for index, event in enumerate(events):
                if event.seq != base + index:
                    raise SessionValidationError(
                        f"committed batch is not contiguous at {event.seq}"
                    )
                validate_event(event)
                missing = _missing_source_seqs(
                    event.source_event_seqs, event.seq
                )
                if missing:
                    raise SessionValidationError(
                        "source_event_seqs reference unknown events: "
                        + ", ".join(str(seq) for seq in sorted(missing))
                    )
            if any(_needs_surface_probe(event) for event in events):
                probe = SessionSurface(list(self._surface.nodes))
                for event in events:
                    probe.apply(event)
            if self._sink is not None:
                self._sink.append(events)
            self._events.extend(events)
            for event in events:
                self._surface.apply(event)
            self._persisted_event_count = len(self._events)
        self._notify(list(events))

    def add_listener(
        self, listener: Callable[[list[SessionEvent]], None]
    ) -> Callable[[], None]:

        with self._lock:
            self._listeners.append(listener)

        def remove() -> None:
            with self._lock:
                try:
                    self._listeners.remove(listener)
                except ValueError:
                    return

        return remove

    def _notify(self, events: list[SessionEvent]) -> None:
        with self._lock:
            listeners = tuple(self._listeners)
        for listener in listeners:
            run_callback(
                listener,
                list(events),
                label=f"session {self.id} listener",
                logger=log,
            )

    def compact(
        self,
        *,
        message: dict[str, Any],
        start_seq: int,
        end_seq: int,
        event_type: str = "user/message",
    ) -> SessionEvent:

        if start_seq < 0 or end_seq < 0:
            raise SessionValidationError("invalid compaction range")
        with self._lock:
            surface = self._surface.nodes
            try:
                start_position = surface.index(start_seq)
                end_position = surface.index(end_seq)
            except ValueError:
                raise SessionValidationError(
                    "compaction range endpoints must be current surface nodes"
                ) from None
            if start_position > end_position:
                raise SessionValidationError(
                    "compaction range start must precede end on the surface"
                )
            source = list(surface[start_position : end_position + 1])
            if not source:
                raise SessionValidationError(
                    "compaction range contains no surface events"
                )
            return self.append(
                event_type,
                message,
                surface_op=SurfaceOp("replace", start_seq, end_seq),
                source_event_seqs=source,
            )

    def flush(self) -> None:
        with self._lock:
            self._assert_open()
            if self._sink is not None:
                self._sink.flush()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            error: BaseException | None = None
            if self._sink is not None:
                try:
                    self._sink.flush()
                except Exception as flush_error:
                    error = flush_error
                try:
                    self._sink.close()
                except Exception as close_error:
                    if error is None:
                        error = close_error
                    else:
                        log.warning(
                            "session %s close failed after flush error",
                            self.id,
                            exc_info=True,
                        )
            self._closed = True
            self._close_error = error
            if error is not None:
                log.warning(
                    "session %s close failed; session is closed",
                    self.id,
                    exc_info=(type(error), error, error.__traceback__),
                )
                raise error

    def __repr__(self) -> str:
        return f"Session(id={self.id!r}, seq={self.seq})"


__all__ = ["Session", "SessionSink", "now_ms"]
