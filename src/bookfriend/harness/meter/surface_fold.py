
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from ..session.events import derive_event_message
from ..session.types import SessionEvent
from .estimate import estimate_message


@dataclass
class SurfacePriceNode:
    seq: int
    heuristic: int
    route: int
    shadowed: bool = False


@dataclass
class SurfaceFold:
    surface: dict[int, SurfacePriceNode] = field(default_factory=dict)
    total: int = 0
    pending_shadows: dict[frozenset[int], int] = field(default_factory=dict)

    @property
    def surface_tokens(self) -> int:
        return self.total

    def node_tokens(self, seq: int) -> int | None:
        node = self.surface.get(seq)
        return None if node is None else node.heuristic

    def nodes(self) -> tuple[SurfacePriceNode, ...]:
        return tuple(self.surface.values())


def _shadow_price(event: SessionEvent) -> tuple[frozenset[int], int] | None:
    if event.type not in {"compaction/summary", "compaction/prune"}:
        return None
    seqs = event.data.get("shadowedSeqs")
    tokens = event.data.get("shadowedTokenCount")
    if not isinstance(seqs, list) or not isinstance(tokens, int):
        return None
    return frozenset(int(seq) for seq in seqs), int(tokens)


def fold_surface(events: Iterable[SessionEvent]) -> SurfaceFold:
    fold = SurfaceFold()
    pending: dict[frozenset[int], int] = {}

    for event in events:
        shadow = _shadow_price(event)
        if shadow is not None:
            pending[shadow[0]] = shadow[1]
            continue
        if event.surface_op is None:
            continue
        message = derive_event_message(event)
        price = 0 if message is None else estimate_message(message)
        node = SurfacePriceNode(event.seq, price, price)
        if event.surface_op.op == "append":
            fold.surface[event.seq] = node
            fold.total += price
            continue
        sources = frozenset(event.source_event_seqs)
        start = event.surface_op.start_seq
        end = event.surface_op.end_seq
        if start is None or end is None:
            raise ValueError("replace surface op requires a range")
        items = list(fold.surface.items())
        positions = {seq: index for index, (seq, _node) in enumerate(items)}
        if start not in positions or end not in positions:
            raise ValueError("replace endpoints are not on the folded surface")
        start_position = positions[start]
        end_position = positions[end]
        if start_position > end_position:
            raise ValueError("replace range start must precede end")
        shadowed_total = 0
        spliced: dict[int, SurfacePriceNode] = {}
        for index, (seq, existing) in enumerate(items):
            if start_position <= index <= end_position:
                shadowed_total += existing.heuristic
                if index == start_position:
                    spliced[event.seq] = node
                continue
            spliced[seq] = existing
        supplied = pending.pop(sources, None)
        if supplied is None:
            for key in list(pending):
                if key.issubset(sources):
                    supplied = pending.pop(key)
                    break
        if supplied is not None:
            shadowed_total = max(shadowed_total, supplied)
        fold.surface = spliced
        fold.total += price - shadowed_total

    fold.pending_shadows = pending
    return fold


__all__ = ["SurfaceFold", "SurfacePriceNode", "fold_surface"]
