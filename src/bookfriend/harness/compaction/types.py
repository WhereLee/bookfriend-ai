
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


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
    headroom: int = 0
    threshold_ratio: float = 0.8
    retain_ratio: float = 0.16
    retain_tokens: int | None = None
    compaction_retries: int = 1
    max_overflow_retries: int = 1
    summarizer_provider: str | None = None
    summarizer_model: str | None = None
    summary_max_tokens: int | None = 2048

    def __post_init__(self) -> None:
        if self.context_window <= 0:
            raise ValueError("context_window must be positive")
        if self.reserved_completion < 0 or self.headroom < 0:
            raise ValueError("reserved_completion/headroom must be non-negative")
        if not 0 < self.threshold_ratio < 1:
            raise ValueError("threshold_ratio must be in (0, 1)")
        if not 0 <= self.retain_ratio < 1:
            raise ValueError("retain_ratio must be in [0, 1)")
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
        return int(self.threshold * self.retain_ratio)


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
