
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..standards import (
    COMPACTION_EXTRA_RETRIES,
    COMPACTION_HEADROOM_TOKENS,
    COMPACTION_MAX_OVERFLOW_RETRIES,
    COMPACTION_PRUNE_BUDGET_SHARE,
    COMPACTION_RETAIN_RATIO,
    COMPACTION_THRESHOLD_RATIO,
    EVIDENCE_BUDGET_SHARE,
    EVIDENCE_MIN_BUDGET_TOKENS,
)


class CompactionError(Exception):

    def __init__(self, message: str, *, code: str = "compaction") -> None:
        super().__init__(message)
        self.code = code


class ManualCompactionError(CompactionError):

    CODES = frozenset(
        {"busy", "cancelled", "changed", "summary", "commit", "persistence"}
    )


class TargetPressureConfigError(ValueError):
    pass


@dataclass(frozen=True)
class CompactSpec:
    context_window: int
    reserved_completion: int = 0
    headroom: int = COMPACTION_HEADROOM_TOKENS
    threshold_ratio: float = COMPACTION_THRESHOLD_RATIO
    retain_ratio: float = COMPACTION_RETAIN_RATIO
    retain_tokens: int | None = None
    compaction_retries: int = COMPACTION_EXTRA_RETRIES
    max_overflow_retries: int = COMPACTION_MAX_OVERFLOW_RETRIES
    summarizer_provider: str | None = None
    summarizer_model: str | None = None
    summary_max_tokens: int | None = None
    prune_budget_tokens: int | None = None
    pin_first_user_brief: bool = False

    def __post_init__(self) -> None:
        if self.context_window <= 0:
            raise ValueError("context_window must be positive")
        if self.reserved_completion < 0 or self.headroom < 0:
            raise ValueError("reserved_completion/headroom must be non-negative")
        for name in ("compaction_retries", "max_overflow_retries"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if not 0 < self.threshold_ratio < 1:
            raise ValueError("threshold_ratio must be in (0, 1)")
        if not 0 <= self.retain_ratio < 1:
            raise ValueError("retain_ratio must be in [0, 1)")
        if self.summary_max_tokens is not None:
            if (
                isinstance(self.summary_max_tokens, bool)
                or not isinstance(self.summary_max_tokens, int)
                or self.summary_max_tokens <= 0
            ):
                raise ValueError("summary_max_tokens must be positive or None")
            if (
                self.reserved_completion > 0
                and self.summary_max_tokens > self.reserved_completion
            ):
                raise ValueError(
                    "summary_max_tokens must not exceed reserved_completion"
                )
        if self.prune_budget_tokens is not None:
            if (
                isinstance(self.prune_budget_tokens, bool)
                or not isinstance(self.prune_budget_tokens, int)
                or self.prune_budget_tokens <= 0
            ):
                raise ValueError("prune_budget_tokens must be positive or None")
        if not isinstance(self.pin_first_user_brief, bool):
            raise TypeError("pin_first_user_brief must be a boolean")
        budget = self.message_budget
        if budget <= 0:
            raise ValueError("context window leaves no message budget")
        if not self.retain < self.threshold:
            raise TargetPressureConfigError(
                "retain tokens must be below the pressure threshold"
            )

    @property
    def message_budget(self) -> int:
        return self.context_window - self.reserved_completion - self.headroom

    @property
    def pressure_budget(self) -> int:
        return self.message_budget

    @property
    def threshold(self) -> int:
        return min(
            int(self.context_window * self.threshold_ratio),
            self.pressure_budget,
        )

    @property
    def retain(self) -> int:
        if self.retain_tokens is not None:
            return self.retain_tokens
        return int(
            max(0, self.context_window - self.reserved_completion)
            * self.retain_ratio
        )

    @property
    def prune_tokens(self) -> int:
        if self.prune_budget_tokens is not None:
            return self.prune_budget_tokens
        cap = (
            self.reserved_completion
            if self.reserved_completion > 0
            else self.message_budget
        )
        share = max(1, int(self.message_budget * COMPACTION_PRUNE_BUDGET_SHARE))
        return max(1, min(cap, share))

    @property
    def evidence_tokens(self) -> int:
        base = (
            self.summary_max_tokens
            if self.summary_max_tokens is not None
            else self.reserved_completion
        )
        return max(
            EVIDENCE_MIN_BUDGET_TOKENS,
            int(max(1, base) * EVIDENCE_BUDGET_SHARE),
        )


@dataclass(frozen=True)
class CompactionResult:
    compaction_id: str
    start_seq: int
    summary_seq: int
    end_seq: int
    summary: tuple[dict[str, Any], ...]
    shadowed_range: tuple[int, int]
    shadowed_seqs: tuple[int, ...]
    shadowed_token_count: int


@dataclass(frozen=True)
class SummaryOutput:
    blocks: tuple[dict[str, Any], ...]
    provider: str
    model: str
    max_tokens: int | None = None
    usage: dict[str, Any] | None = None
    usage_estimated: bool = False
    raw_output: tuple[dict[str, Any], ...] | None = None
    llm_stream_call: bool = False


@dataclass(frozen=True)
class SummaryInput:
    messages: tuple[dict[str, Any], ...]
    tools: tuple[Any, ...] = ()
    provider: str | None = None
    model: str | None = None
    max_tokens: int | None = None
    deadline: float | None = None


@dataclass(frozen=True)
class PruneResult:
    seq: int
    shadowed_seq: int
    shadowed_tokens: int
    replaced: dict[str, Any] = field(default_factory=dict)


__all__ = [
    "CompactSpec",
    "CompactionError",
    "CompactionResult",
    "ManualCompactionError",
    "PruneResult",
    "SummaryInput",
    "SummaryOutput",
    "TargetPressureConfigError",
]
