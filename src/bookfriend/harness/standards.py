from __future__ import annotations

import math
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class TokenPolicy:
    ascii_chars_per_token: float = 4.0
    wide_chars_per_token: float = 1.0
    block_overhead_tokens: int = 4

    def __post_init__(self) -> None:
        if (
            not math.isfinite(self.ascii_chars_per_token)
            or self.ascii_chars_per_token <= 0
        ):
            raise ValueError("ascii_chars_per_token must be positive")
        if (
            not math.isfinite(self.wide_chars_per_token)
            or self.wide_chars_per_token <= 0
        ):
            raise ValueError("wide_chars_per_token must be positive")
        if self.block_overhead_tokens < 0:
            raise ValueError("block_overhead_tokens must be non-negative")

    def tokens(self, text: str) -> int:
        if not text:
            return 0
        wide = 0
        narrow = 0
        for char in text:
            if _is_wide(char):
                wide += 1
            else:
                narrow += 1
        return math.ceil(
            wide / self.wide_chars_per_token
            + narrow / self.ascii_chars_per_token
        )

    def chars_budget(self, tokens: int, *, wide: bool = False) -> int:
        if tokens <= 0:
            return 0
        rate = self.wide_chars_per_token if wide else self.ascii_chars_per_token
        return max(1, int(tokens * rate))


def _is_wide(char: str) -> bool:
    if ord(char) >= 0x1F000:
        return True
    return unicodedata.east_asian_width(char) in {"W", "F"}


DEFAULT_TOKEN_POLICY = TokenPolicy()


@dataclass(frozen=True)
class ToolRuntimePolicy:
    max_parallel: int = 10
    batch_cancel_grace_s: float = 1.0
    batch_poll_s: float = 0.02
    body_drain_grace_s: float = 0.5
    body_poll_s: float = 0.05

    def __post_init__(self) -> None:
        for name in (
            "batch_cancel_grace_s",
            "batch_poll_s",
            "body_drain_grace_s",
            "body_poll_s",
        ):
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be positive")
        if (
            isinstance(self.max_parallel, bool)
            or not isinstance(self.max_parallel, int)
            or self.max_parallel <= 0
        ):
            raise ValueError("max_parallel must be a positive integer")


DEFAULT_TOOL_POLICY = ToolRuntimePolicy()

STREAM_PROGRESS_MIN_MS = 50.0
STREAM_PROGRESS_DEFAULT_MS = 250.0
TOOL_PROGRESS_DETAIL_MAX_CHARS = 80
TITLE_MAX_CHARS = 80

LLM_REQUEST_TIMEOUT_S = 120.0
LLM_STREAM_IDLE_TIMEOUT_S = 360.0
LLM_DEFAULT_MAX_OUTPUT_TOKENS = 65536
LLM_MAX_RESPONSE_BODY_BYTES = 1024 * 1024
LLM_MAX_FRAME_BYTES = 1024 * 1024
LLM_ERROR_DETAIL_MAX_CHARS = 1000
LLM_DEFAULT_MAX_RETRIES = 5
LLM_RETRY_INITIAL_DELAY_MS = 500
LLM_RETRY_MAX_DELAY_MS = 10_000
LLM_RETRY_JITTER_RATIO = 0.1
LLM_RETRY_MAX_EXPONENT = 1024
LLM_TIMEOUT_RETRIES = 1
LLM_TRANSPORT_READ_BYTES = 8192
LLM_CIRCUIT_FAILURE_THRESHOLD = 3
LLM_CIRCUIT_COOLDOWN_S = 30.0
SESSION_ID_MAX_CHARS = 128
SESSION_INDEX_VERSION = 2
SESSION_INDEX_TAIL_BYTES = 4096
SESSION_REPAIR_TAIL_BYTES = 65536
DIAGNOSTIC_MAX_BYTES = 4096


COMPACTION_THRESHOLD_RATIO = 0.8
COMPACTION_RETAIN_RATIO = 0.16
COMPACTION_HEADROOM_TOKENS = 0
COMPACTION_EXTRA_RETRIES = 1
COMPACTION_MAX_OVERFLOW_RETRIES = 1
COMPACTION_PRUNE_BUDGET_SHARE = 0.125
COMPACTION_PRUNE_HEAD_RATIO = 0.5
COMPACTION_PRUNE_TAIL_RATIO = 0.125
EVIDENCE_BUDGET_SHARE = 0.25
EVIDENCE_MIN_BUDGET_TOKENS = 128
EVIDENCE_FALLBACK_BUDGET_TOKENS = 600
EVIDENCE_SHRINK_FACTORS = (1.0, 0.5, 0.25, 0.125)
EVIDENCE_ARGUMENT_SHARE = 0.10
EVIDENCE_RESULT_SHARE = 0.125


__all__ = [
    "COMPACTION_EXTRA_RETRIES",
    "COMPACTION_HEADROOM_TOKENS",
    "COMPACTION_MAX_OVERFLOW_RETRIES",
    "COMPACTION_PRUNE_BUDGET_SHARE",
    "COMPACTION_PRUNE_HEAD_RATIO",
    "COMPACTION_PRUNE_TAIL_RATIO",
    "COMPACTION_RETAIN_RATIO",
    "COMPACTION_THRESHOLD_RATIO",
    "DEFAULT_TOKEN_POLICY",
    "DEFAULT_TOOL_POLICY",
    "DIAGNOSTIC_MAX_BYTES",
    "EVIDENCE_ARGUMENT_SHARE",
    "EVIDENCE_BUDGET_SHARE",
    "EVIDENCE_FALLBACK_BUDGET_TOKENS",
    "EVIDENCE_MIN_BUDGET_TOKENS",
    "EVIDENCE_RESULT_SHARE",
    "EVIDENCE_SHRINK_FACTORS",
    "LLM_CIRCUIT_COOLDOWN_S",
    "LLM_CIRCUIT_FAILURE_THRESHOLD",
    "LLM_DEFAULT_MAX_OUTPUT_TOKENS",
    "LLM_DEFAULT_MAX_RETRIES",
    "LLM_ERROR_DETAIL_MAX_CHARS",
    "LLM_MAX_FRAME_BYTES",
    "LLM_MAX_RESPONSE_BODY_BYTES",
    "LLM_REQUEST_TIMEOUT_S",
    "LLM_RETRY_INITIAL_DELAY_MS",
    "LLM_RETRY_JITTER_RATIO",
    "LLM_RETRY_MAX_DELAY_MS",
    "LLM_RETRY_MAX_EXPONENT",
    "LLM_STREAM_IDLE_TIMEOUT_S",
    "LLM_TIMEOUT_RETRIES",
    "LLM_TRANSPORT_READ_BYTES",
    "SESSION_ID_MAX_CHARS",
    "SESSION_INDEX_TAIL_BYTES",
    "SESSION_INDEX_VERSION",
    "SESSION_REPAIR_TAIL_BYTES",
    "STREAM_PROGRESS_DEFAULT_MS",
    "STREAM_PROGRESS_MIN_MS",
    "TITLE_MAX_CHARS",
    "TOOL_PROGRESS_DETAIL_MAX_CHARS",
    "TokenPolicy",
    "ToolRuntimePolicy",
]
