
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Sequence

from ..session.events import derive_event_message
from ..session.session import Session
from .estimate import estimate_message, estimate_messages, estimate_tools
from .surface_fold import SurfaceFold, SurfacePriceNode, fold_surface


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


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
        anchor: dict[str, Any] | None = None
        latest_header: dict | None = None
        for event in session.events:
            if event.type == "request/header":
                value = event.data.get("header")
                if isinstance(value, dict):
                    latest_header = value
                continue
            if event.type == "assistant/message":
                usage = event.data.get("usage")
                if isinstance(usage, dict):
                    anchor = {
                        "usage": usage,
                        "surface": fold.total,
                        "header": latest_header,
                    }
            shadow = event.type in {"compaction/summary", "compaction/prune"}
            if shadow:
                continue
            if event.surface_op is None:
                continue
            message = derive_event_message(event)
            price = 0 if message is None else estimate_message(message)
            if event.surface_op.op == "append":
                fold.surface[event.seq] = SurfacePriceNode(event.seq, price, price)
                fold.total += price
                continue
            shadowed_total = 0
            for seq in event.source_event_seqs:
                existing = fold.surface.pop(seq, None)
                if existing is not None:
                    shadowed_total += existing.heuristic
            fold.surface[event.seq] = SurfacePriceNode(event.seq, price, price)
            fold.total += price - shadowed_total

        fold = fold_surface(session.events)
        current_surface = fold.surface_tokens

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
