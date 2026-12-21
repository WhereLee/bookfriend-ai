
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..meter.estimate import estimate_message, estimate_text
from ..session.payloads import compaction_prune_data, tool_result_data
from ..session.session import Session
from ..session.types import SurfaceOp
from ..standards import (
    COMPACTION_PRUNE_HEAD_RATIO,
    COMPACTION_PRUNE_TAIL_RATIO,
)
from ..textfit import fit_head_tail
from .pairing import surface_entries
from .types import PruneResult

MARKER = "\n\n[... tool result truncated"


def _marker(omitted_chars: int) -> str:
    return f"{MARKER}; {omitted_chars} chars omitted ...]\n\n"


@dataclass(frozen=True)
class PruneConfig:
    max_tokens: int
    head_ratio: float = COMPACTION_PRUNE_HEAD_RATIO
    tail_ratio: float = COMPACTION_PRUNE_TAIL_RATIO

    def __post_init__(self) -> None:
        if (
            isinstance(self.max_tokens, bool)
            or not isinstance(self.max_tokens, int)
            or self.max_tokens <= 0
        ):
            raise ValueError("max_tokens must be a positive integer")
        if (
            not 0 <= self.head_ratio < 1
            or not 0 <= self.tail_ratio < 1
            or self.head_ratio + self.tail_ratio >= 1
        ):
            raise ValueError(
                "head_ratio and tail_ratio must be in [0, 1) and sum below 1"
            )
        if self.max_tokens <= estimate_text(_marker(0)):
            raise ValueError("max_tokens must fit the prune marker")

    @classmethod
    def from_tokens(
        cls,
        max_tokens: int,
        *,
        head_ratio: float = COMPACTION_PRUNE_HEAD_RATIO,
        tail_ratio: float = COMPACTION_PRUNE_TAIL_RATIO,
    ) -> "PruneConfig":
        return cls(
            max_tokens=max_tokens,
            head_ratio=head_ratio,
            tail_ratio=tail_ratio,
        )


def prune_text(
    text: str,
    config: PruneConfig,
) -> tuple[str, int] | None:
    result = fit_head_tail(
        text,
        max_tokens=config.max_tokens,
        head_ratio=config.head_ratio,
        tail_ratio=config.tail_ratio,
        marker_for_omitted=_marker,
    )
    if result is None:
        return None
    return result


def prune_content(
    content: list[dict[str, Any]],
    config: PruneConfig,
) -> list[dict[str, Any]] | None:

    text_parts: list[str] = []
    for block in content:
        if block.get("type") == "text":
            text_parts.append(str(block.get("text") or ""))
    text = "".join(text_parts)
    pruned_text = prune_text(text, config)
    if pruned_text is None:
        return None
    replacement_text, _omitted = pruned_text
    pruned: list[dict[str, Any]] = []
    replaced = False
    for block in content:
        if block.get("type") == "text":
            if replaced:
                continue
            pruned.append({"type": "text", "text": replacement_text})
            replaced = True
        else:
            pruned.append(dict(block))
    return pruned


def prune_session(session: Session, config: PruneConfig) -> list[PruneResult]:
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
        text = "".join(
            str(block.get("text") or "")
            for block in content
            if block.get("type") == "text"
        )
        pruned_text = "".join(
            str(block.get("text") or "")
            for block in pruned
            if block.get("type") == "text"
        )
        omitted_chars = max(0, len(text) - len(pruned_text))
        original_tokens = estimate_message(message)
        session.append(
            "compaction/prune",
            compaction_prune_data(
                entry.seq,
                original_tokens,
                omitted_chars,
            ),
        )
        replacement = dict(message)
        replacement["content"] = pruned
        prior_original_tokens = current.data.get("originalTokens")
        prior_omitted_chars = current.data.get("omittedChars")
        payload = tool_result_data(
            int(current.data.get("turn", 0)),
            int(current.data.get("step", 0)),
            replacement,
            error=current.data.get("error"),
            meta=current.data.get("meta"),
            truncated=True,
            original_tokens=(
                prior_original_tokens
                if isinstance(prior_original_tokens, int)
                and not isinstance(prior_original_tokens, bool)
                else original_tokens
            ),
            omitted_chars=(
                prior_omitted_chars
                if isinstance(prior_omitted_chars, int)
                and not isinstance(prior_omitted_chars, bool)
                else omitted_chars
            ),
            spill_path=current.data.get("spillPath"),
            call_view=current.data.get("callView"),
            result_view=current.data.get("resultView"),
        )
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


__all__ = [
    "MARKER",
    "PruneConfig",
    "prune_content",
    "prune_session",
    "prune_text",
]
