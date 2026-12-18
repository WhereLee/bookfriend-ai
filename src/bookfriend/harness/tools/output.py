from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from ..meter.estimate import estimate_text
from ..standards import COMPACTION_PRUNE_HEAD_RATIO, COMPACTION_PRUNE_TAIL_RATIO
from ..textfit import fit_head_tail


@dataclass(frozen=True)
class ToolOutputPolicy:
    max_tokens: int | None = None
    spill_dir: Path | None = None
    head_ratio: float = COMPACTION_PRUNE_HEAD_RATIO
    tail_ratio: float = COMPACTION_PRUNE_TAIL_RATIO

    def __post_init__(self) -> None:
        if self.max_tokens is not None and (
            isinstance(self.max_tokens, bool)
            or not isinstance(self.max_tokens, int)
            or self.max_tokens <= 0
        ):
            raise ValueError("max_tokens must be a positive integer or None")
        if (
            not 0 <= self.head_ratio < 1
            or not 0 <= self.tail_ratio < 1
            or self.head_ratio + self.tail_ratio >= 1
        ):
            raise ValueError(
                "head_ratio and tail_ratio must be in [0, 1) and sum below 1"
            )
        if self.spill_dir is not None:
            object.__setattr__(self, "spill_dir", Path(self.spill_dir))


@dataclass(frozen=True)
class TruncatedOutput:
    text: str
    original_tokens: int
    omitted_chars: int
    spill_path: str | None = None
    spill_error: str | None = None


def _safe_name(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", value)
    return cleaned[:80] or "output"


def _write_spill(
    text: str,
    policy: ToolOutputPolicy,
    *,
    call_id: str,
    tool_name: str,
) -> tuple[str | None, str | None]:
    if policy.spill_dir is None:
        return None, None
    try:
        policy.spill_dir.mkdir(parents=True, exist_ok=True)
        name = (
            f"{_safe_name(tool_name)}-{_safe_name(call_id)}-"
            f"{uuid.uuid4().hex[:8]}.txt"
        )
        path = policy.spill_dir / name
        path.write_text(text, encoding="utf-8")
        return str(path), None
    except OSError as exc:
        return None, f"spill write failed: {exc}"


def bound_tool_output(
    text: str,
    policy: ToolOutputPolicy,
    *,
    call_id: str,
    tool_name: str,
) -> TruncatedOutput | None:
    original_tokens = estimate_text(text)
    if policy.max_tokens is None or original_tokens <= policy.max_tokens:
        return None
    spill_path, spill_error = _write_spill(
        text,
        policy,
        call_id=call_id,
        tool_name=tool_name,
    )

    def full_marker(omitted: int) -> str:
        if spill_path:
            location = f"; full output: {spill_path}"
        elif spill_error:
            location = f"; full output unavailable ({spill_error})"
        else:
            location = "; full output not persisted"
        return (
            f"\n\n[... tool output truncated; {omitted} chars omitted"
            f"{location} ...]\n\n"
        )

    def path_marker(omitted: int) -> str:
        location = f"; full output: {spill_path}" if spill_path else ""
        return f"\n\n[... {omitted} chars omitted{location} ...]\n\n"

    def compact_marker(omitted: int) -> str:
        return f"\n\n[... tool output truncated; {omitted} chars omitted ...]\n\n"

    fitted = None
    for marker in (full_marker, path_marker, compact_marker):
        fitted = fit_head_tail(
            text,
            max_tokens=policy.max_tokens,
            head_ratio=policy.head_ratio,
            tail_ratio=policy.tail_ratio,
            marker_for_omitted=marker,
        )
        if fitted is not None:
            break
    if fitted is not None:
        bounded, omitted = fitted
    else:
        omitted = len(text)
        bounded = compact_marker(omitted)
        if estimate_text(bounded) > policy.max_tokens:
            bounded = ""
    return TruncatedOutput(
        text=bounded,
        original_tokens=original_tokens,
        omitted_chars=omitted,
        spill_path=spill_path,
        spill_error=spill_error,
    )


__all__ = ["ToolOutputPolicy", "TruncatedOutput", "bound_tool_output"]
