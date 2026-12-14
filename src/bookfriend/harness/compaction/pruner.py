
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..meter.estimate import estimate_message
from ..session.session import Session
from ..session.types import SurfaceOp
from .pairing import surface_entries
from .types import PruneResult

MARKER = "\n\n[... tool result truncated ...]\n\n"


@dataclass(frozen=True)
class PruneConfig:
    threshold: int = 8192
    head: int = 4096
    tail: int = 1024

    def __post_init__(self) -> None:
        if self.head <= 0 or self.tail < 0 or self.threshold <= 0:
            raise ValueError("prune budgets must be positive")
        if self.head + len(MARKER) + self.tail > self.threshold:
            raise ValueError("head + marker + tail must fit the threshold")


def prune_content(
    content: list[dict[str, Any]],
    config: PruneConfig,
) -> list[dict[str, Any]] | None:

    text_parts: list[str] = []
    for block in content:
        if block.get("type") == "text":
            text_parts.append(str(block.get("text") or ""))
    total = sum(len(part) for part in text_parts)
    if total <= config.threshold:
        return None
    text = "".join(text_parts)
    head = text[: config.head]
    tail = text[-config.tail :] if config.tail else ""
    pruned: list[dict[str, Any]] = []
    replaced = False
    for block in content:
        if block.get("type") == "text":
            if replaced:
                continue
            pruned.append({"type": "text", "text": head + MARKER + tail})
            replaced = True
        else:
            pruned.append(dict(block))
    return pruned


def prune_session(session: Session, config: PruneConfig = PruneConfig()) -> list[PruneResult]:
    results: list[PruneResult] = []
    for entry in surface_entries(session):
        if entry.event.type != "tool/result":
            continue
        message = entry.message
        if not isinstance(message, dict):
            continue
        current = entry.event
        content = message.get("content")
        if not isinstance(content, list):
            continue
        pruned = prune_content(content, config)
        if pruned is None:
            continue
        original_tokens = estimate_message(message)
        session.append(
            "compaction/prune",
            {
                "shadowedRange": {"start": entry.seq, "end": entry.seq},
                "shadowedSeqs": [entry.seq],
                "shadowedTokenCount": original_tokens,
            },
        )
        replacement = dict(message)
        replacement["content"] = pruned
        payload = {
            "turn": int(current.data.get("turn", 0)),
            "step": int(current.data.get("step", 0)),
            "message": replacement,
            **(
                {"error": current.data["error"]}
                if current.data.get("error") is not None
                else {}
            ),
        }
        event = session.append(
            "tool/result",
            payload,
            surface_op=SurfaceOp("replace", entry.seq, entry.seq),
            source_event_seqs=(entry.seq,),
        )
        results.append(
            PruneResult(
                seq=event.seq,
                shadowed_seq=entry.seq,
                shadowed_tokens=original_tokens,
                replaced=replacement,
            )
        )
    return results


__all__ = ["MARKER", "PruneConfig", "prune_content", "prune_session"]
