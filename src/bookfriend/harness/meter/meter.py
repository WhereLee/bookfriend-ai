
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Sequence

from ..session.events import derive_event_message
from ..session.session import Session
from ..session.types import SessionEvent
from .estimate import estimate_message, estimate_messages, estimate_tools
from .surface_fold import SurfaceFold, SurfacePriceNode


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _apply_surface_event(
    fold: SurfaceFold,
    pending: dict[frozenset[int], int],
    event: SessionEvent,
) -> None:
    if event.type in {"compaction/summary", "compaction/prune"}:
        seqs = event.data.get("shadowedSeqs")
        tokens = event.data.get("shadowedTokenCount")
        if isinstance(seqs, list) and isinstance(tokens, int):
            pending[frozenset(int(seq) for seq in seqs)] = int(tokens)
        return
    if event.surface_op is None:
        return
    message = derive_event_message(event)
    price = 0 if message is None else estimate_message(message)
    node = SurfacePriceNode(event.seq, price, price)
    if event.surface_op.op == "append":
        fold.surface[event.seq] = node
        fold.total += price
        return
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


@dataclass(frozen=True)
class TokenMeasurement:
    baseline: int
    surface_delta: int
    total: int
    surface_tokens: int
    nodes: tuple[SurfacePriceNode, ...] = field(default_factory=tuple)


class TokenMeter:

    def __init__(self, tools: Sequence[Any] = ()) -> None:
        self._tool_tokens = estimate_tools(tools)

    def measure(
        self,
        session: Session,
        *,
        header: dict | None = None,
        tools: Sequence[Any] | None = None,
    ) -> TokenMeasurement:
        tool_tokens = (
            estimate_tools(tools) if tools is not None else self._tool_tokens
        )
        fold = SurfaceFold()
        pending: dict[frozenset[int], int] = {}
        anchor: dict[str, Any] | None = None
        latest_header: dict | None = None
        for event in session.events:
            if event.type == "request/header":
                value = event.data.get("header")
                if isinstance(value, dict):
                    latest_header = value
            _apply_surface_event(fold, pending, event)
            if event.type == "assistant/message":
                usage = event.data.get("usage")
                if isinstance(usage, dict):
                    anchor = {
                        "usage": usage,
                        "surface": fold.total,
                        "header": latest_header,
                    }
        fold.pending_shadows = pending
        current_surface = fold.total

        usable = anchor is not None and (
            header is None
            or (
                anchor["header"] is not None
                and _canonical(anchor["header"]) == _canonical(header)
            )
        )
        if usable and anchor is not None:
            usage = anchor["usage"]
            usage_total = usage.get("totalTokens")
            if not isinstance(usage_total, int):
                usage_total = int(usage.get("inputTokens", 0)) + int(
                    usage.get("outputTokens", 0)
                )
            anchor_surface = int(anchor["surface"])
            if usage_total >= tool_tokens + anchor_surface:
                baseline = usage_total
            else:
                baseline = anchor_surface + tool_tokens
            surface_delta = current_surface - anchor_surface
            total = max(0, baseline + surface_delta)
        else:
            baseline = current_surface + tool_tokens
            surface_delta = 0
            total = baseline

        return TokenMeasurement(
            baseline=baseline,
            surface_delta=surface_delta,
            total=total,
            surface_tokens=current_surface,
            nodes=fold.nodes(),
        )

    def estimate_messages(self, messages: Sequence[dict]) -> int:
        return estimate_messages(messages)


__all__ = ["TokenMeasurement", "TokenMeter"]
