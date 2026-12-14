
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Mapping

from .events import derive_event_message, is_append_surface_event
from .types import SessionEvent, SessionValidationError


@dataclass
class SessionSurface:

    _nodes: list[int] = field(default_factory=list)
    _generation: int = 0

    @property
    def nodes(self) -> tuple[int, ...]:
        return tuple(self._nodes)

    @property
    def generation(self) -> int:

        return self._generation

    def apply(self, event: SessionEvent) -> None:
        if event.surface_op is None:
            return
        if event.surface_op.op == "append":
            self._nodes.append(event.seq)
            return
        start = event.surface_op.start_seq
        end = event.surface_op.end_seq
        if start is None or end is None:
            raise SessionValidationError("replace requires a surface range")
        try:
            start_position = self._nodes.index(start)
            end_position = self._nodes.index(end)
        except ValueError:
            raise SessionValidationError(
                "replace range endpoints must exist on the current surface"
            ) from None
        if start_position > end_position:
            raise SessionValidationError(
                "replace range start must precede end on the surface"
            )
        shadowed = self._nodes[start_position : end_position + 1]
        missing_sources = set(shadowed) - set(event.source_event_seqs)
        if missing_sources:
            raise SessionValidationError(
                "replace source_event_seqs must include every shadowed node: "
                + ", ".join(str(seq) for seq in sorted(missing_sources))
            )
        if any(seq >= event.seq for seq in event.source_event_seqs):
            raise SessionValidationError(
                "replace source_event_seqs must refer to earlier events"
            )
        self._nodes = (
            self._nodes[:start_position]
            + [event.seq]
            + self._nodes[end_position + 1 :]
        )
        self._generation += 1

    def apply_all(self, events: Iterable[SessionEvent]) -> None:
        for event in events:
            self.apply(event)

    def append_origin_nodes(self, events: Mapping[int, SessionEvent]) -> tuple[int, ...]:
        return tuple(
            seq
            for seq in self._nodes
            if seq in events and is_append_surface_event(events[seq])
        )

    def derive_messages(
        self,
        events: Mapping[int, SessionEvent],
    ) -> list[dict]:
        messages: list[dict] = []
        for seq in self._nodes:
            event = events.get(seq)
            if event is None:
                raise SessionValidationError(
                    f"surface references missing event seq {seq}"
                )
            message = derive_event_message(event)
            if message is not None:
                messages.append(message)
        return messages


__all__ = ["SessionSurface"]
