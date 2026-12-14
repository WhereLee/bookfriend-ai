from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from typing import Any, Iterable

from novel_harness.config import load_env

DEFAULT_CONTEXT_TOKENS = 650_000
DEFAULT_OUTPUT_RESERVE_TOKENS = 65_536
DEFAULT_COMPACT_AT_TOKENS = 520_000
DEFAULT_KEEP_RECENT_TOKENS = 120_000
DEFAULT_TOOL_RESULT_TOKENS = 120_000
DEFAULT_COMPACTION_SUMMARY_TOKENS = 2_000

MIN_CALIBRATION = 0.55
MAX_CALIBRATION = 1.6


def clamp_calibration(value: float) -> float:
    return min(MAX_CALIBRATION, max(MIN_CALIBRATION, float(value)))


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    text = raw.replace("_", "").replace(",", "").strip()
    multiplier = 1
    if text[-1:] in ("k", "K"):
        multiplier = 1_000
        text = text[:-1]
    elif text[-1:] in ("m", "M"):
        multiplier = 1_000_000
        text = text[:-1]
    try:
        return int(float(text) * multiplier)
    except ValueError as exc:
        raise ValueError(
            f"{name} 必须是整数或 K/M 简写（例如 650K / 650000）：{raw!r}"
        ) from exc


@dataclass(frozen=True)
class ContextBudget:

    context_tokens: int = DEFAULT_CONTEXT_TOKENS
    output_reserve_tokens: int = DEFAULT_OUTPUT_RESERVE_TOKENS
    compact_at_tokens: int = DEFAULT_COMPACT_AT_TOKENS
    keep_recent_tokens: int = DEFAULT_KEEP_RECENT_TOKENS
    tool_result_tokens: int = DEFAULT_TOOL_RESULT_TOKENS
    compaction_summary_tokens: int = DEFAULT_COMPACTION_SUMMARY_TOKENS

    def __post_init__(self) -> None:
        values = {
            "context_tokens": self.context_tokens,
            "output_reserve_tokens": self.output_reserve_tokens,
            "compact_at_tokens": self.compact_at_tokens,
            "keep_recent_tokens": self.keep_recent_tokens,
            "tool_result_tokens": self.tool_result_tokens,
            "compaction_summary_tokens": self.compaction_summary_tokens,
        }
        for name, value in values.items():
            if int(value) <= 0:
                raise ValueError(f"{name} 必须大于 0，当前是 {value}")
        if self.compact_at_tokens >= self.context_tokens:
            raise ValueError(
                "compact_at_tokens 必须小于 context_tokens："
                f"{self.compact_at_tokens} >= {self.context_tokens}"
            )
        if self.compact_at_tokens + self.output_reserve_tokens > self.context_tokens:
            raise ValueError(
                "compact_at_tokens + output_reserve_tokens 不能大于 context_tokens："
                f"{self.compact_at_tokens} + {self.output_reserve_tokens} > "
                f"{self.context_tokens}"
            )
        if self.keep_recent_tokens >= self.compact_at_tokens:
            raise ValueError(
                "keep_recent_tokens 必须小于 compact_at_tokens："
                f"{self.keep_recent_tokens} >= {self.compact_at_tokens}"
            )
        if self.tool_result_tokens > self.context_tokens:
            raise ValueError(
                "tool_result_tokens 不能大于 context_tokens："
                f"{self.tool_result_tokens} > {self.context_tokens}"
            )
        if self.compaction_summary_tokens >= self.compact_at_tokens:
            raise ValueError(
                "compaction_summary_tokens 必须小于 compact_at_tokens："
                f"{self.compaction_summary_tokens} >= {self.compact_at_tokens}"
            )

    @classmethod
    def from_env(cls) -> "ContextBudget":
        load_env()
        return cls(
            context_tokens=_env_int(
                "BOOKFRIEND_CONTEXT_TOKENS", DEFAULT_CONTEXT_TOKENS
            ),
            output_reserve_tokens=_env_int(
                "BOOKFRIEND_OUTPUT_RESERVE_TOKENS",
                DEFAULT_OUTPUT_RESERVE_TOKENS,
            ),
            compact_at_tokens=_env_int(
                "BOOKFRIEND_COMPACT_AT_TOKENS", DEFAULT_COMPACT_AT_TOKENS
            ),
            keep_recent_tokens=_env_int(
                "BOOKFRIEND_KEEP_RECENT_TOKENS", DEFAULT_KEEP_RECENT_TOKENS
            ),
            tool_result_tokens=_env_int(
                "BOOKFRIEND_TOOL_RESULT_TOKENS", DEFAULT_TOOL_RESULT_TOKENS
            ),
            compaction_summary_tokens=_env_int(
                "BOOKFRIEND_COMPACTION_SUMMARY_TOKENS",
                DEFAULT_COMPACTION_SUMMARY_TOKENS,
            ),
        )

    @property
    def compact_trigger_tokens(self) -> int:
        return min(
            self.compact_at_tokens,
            self.context_tokens - self.output_reserve_tokens,
        )

    def to_dict(self) -> dict[str, int]:
        return {
            "context_tokens": self.context_tokens,
            "output_reserve_tokens": self.output_reserve_tokens,
            "compact_at_tokens": self.compact_at_tokens,
            "compact_trigger_tokens": self.compact_trigger_tokens,
            "keep_recent_tokens": self.keep_recent_tokens,
            "tool_result_tokens": self.tool_result_tokens,
            "compaction_summary_tokens": self.compaction_summary_tokens,
        }


def _is_wide_char(code: int) -> bool:
    return (
        0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
        or 0x3040 <= code <= 0x30FF
        or 0xAC00 <= code <= 0xD7AF
        or 0x20000 <= code <= 0x2FFFF
    )


class TokenEstimator:

    def __init__(
        self,
        *,
        calibration: float = 1.0,
        safety_factor: float = 1.06,
        message_overhead: float = 4.0,
        tool_overhead: float = 8.0,
        alpha: float = 0.25,
    ):
        self.calibration = clamp_calibration(calibration)
        self.safety_factor = safety_factor
        self.message_overhead = message_overhead
        self.tool_overhead = tool_overhead
        self.alpha = alpha

    def raw_text(self, text: str) -> float:
        if not text:
            return 0.0
        total = 0.0
        for char in text:
            code = ord(char)
            if _is_wide_char(code):
                total += 1.0
            elif char.isascii():
                if char.isalnum():
                    total += 0.28
                elif char.isspace():
                    total += 0.25
                else:
                    total += 0.55
            else:
                total += 0.9
        return total

    def raw_message(self, message: dict[str, Any]) -> float:
        content = message.get("content")
        if isinstance(content, str):
            total = self.raw_text(content)
        elif content is None:
            total = 0.0
        else:
            total = self.raw_text(json.dumps(content, ensure_ascii=False))
        total += self.message_overhead
        tool_calls = message.get("tool_calls")
        if tool_calls:
            total += (
                self.raw_text(json.dumps(tool_calls, ensure_ascii=False)) + 4.0
            )
        name = message.get("name")
        if isinstance(name, str) and name:
            total += self.raw_text(name)
        return total

    def raw_messages(self, messages: Iterable[dict[str, Any]]) -> float:
        return sum(self.raw_message(message) for message in messages)

    def raw_tools(self, schemas: Iterable[dict[str, Any]] | None) -> float:
        if not schemas:
            return 0.0
        total = self.tool_overhead
        for schema in schemas:
            total += (
                self.raw_text(json.dumps(schema, ensure_ascii=False)) + 2.0
            )
        return total

    def raw_request(
        self,
        messages: Iterable[dict[str, Any]],
        *,
        tools: Iterable[dict[str, Any]] | None = None,
    ) -> float:
        return self.raw_messages(messages) + self.raw_tools(tools)

    def adjust(self, raw: float) -> int:
        if raw <= 0:
            return 0
        return int(math.ceil(raw * self.calibration * self.safety_factor))

    def estimate_text(self, text: str) -> int:
        return self.adjust(self.raw_text(text))

    def estimate_message(self, message: dict[str, Any]) -> int:
        return self.adjust(self.raw_message(message))

    def estimate_messages(self, messages: Iterable[dict[str, Any]]) -> int:
        return self.adjust(self.raw_messages(messages))

    def estimate_request(
        self,
        messages: Iterable[dict[str, Any]],
        *,
        tools: Iterable[dict[str, Any]] | None = None,
    ) -> int:
        return self.adjust(self.raw_request(messages, tools=tools))

    def observe(self, raw_estimate: float, actual_tokens: int) -> float:
        if raw_estimate <= 0 or actual_tokens <= 0:
            return self.calibration
        ratio = clamp_calibration(actual_tokens / raw_estimate)
        self.calibration = clamp_calibration(
            (1.0 - self.alpha) * self.calibration + self.alpha * ratio
        )
        return self.calibration

    def to_dict(self) -> dict[str, float]:
        return {
            "calibration": round(self.calibration, 4),
            "safety_factor": self.safety_factor,
        }
