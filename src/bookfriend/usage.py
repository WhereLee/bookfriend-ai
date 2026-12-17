from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

from .harness.llm.compat import LLMResponse


@dataclass(frozen=True, slots=True)
class UsageSnapshot:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    cached_tokens: int = 0
    llm_calls: int = 0
    tool_calls: int = 0
    web_calls: int = 0


@dataclass
class Usage:
    """Accumulates total prompt tokens (cached + uncached) and cached reads.

    ``LLMResponse.prompt_tokens`` is uncached input (harness ``TokenUsage``
    semantics), while web search responses already report total prompt tokens.
    """

    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    cached_tokens: int = 0
    llm_calls: int = 0
    tool_calls: int = 0
    web_calls: int = 0
    _lock: threading.Lock = field(
        default_factory=threading.Lock,
        init=False,
        repr=False,
        compare=False,
    )

    def add(self, response: Any) -> None:
        cached = int(response.cached_tokens or 0)
        prompt = int(response.prompt_tokens or 0)
        if isinstance(response, LLMResponse):
            prompt += cached
        with self._lock:
            self.prompt_tokens += prompt
            self.completion_tokens += response.completion_tokens
            self.reasoning_tokens += response.reasoning_tokens
            self.cached_tokens += cached
            self.llm_calls += 1

    def as_dict(self) -> dict[str, int]:
        with self._lock:
            return {
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
                "reasoning_tokens": self.reasoning_tokens,
                "cached_tokens": self.cached_tokens,
                "cache_miss_tokens": max(
                    0, self.prompt_tokens - self.cached_tokens
                ),
                "llm_calls": self.llm_calls,
                "tool_calls": self.tool_calls,
                "web_calls": self.web_calls,
            }

    def snapshot(self) -> UsageSnapshot:
        with self._lock:
            return UsageSnapshot(
                prompt_tokens=self.prompt_tokens,
                completion_tokens=self.completion_tokens,
                reasoning_tokens=self.reasoning_tokens,
                cached_tokens=self.cached_tokens,
                llm_calls=self.llm_calls,
                tool_calls=self.tool_calls,
                web_calls=self.web_calls,
            )

    def delta(self, base: UsageSnapshot) -> UsageSnapshot:
        current = self.snapshot()
        return UsageSnapshot(
            prompt_tokens=max(0, current.prompt_tokens - base.prompt_tokens),
            completion_tokens=max(
                0, current.completion_tokens - base.completion_tokens
            ),
            reasoning_tokens=max(
                0, current.reasoning_tokens - base.reasoning_tokens
            ),
            cached_tokens=max(0, current.cached_tokens - base.cached_tokens),
            llm_calls=max(0, current.llm_calls - base.llm_calls),
            tool_calls=max(0, current.tool_calls - base.tool_calls),
            web_calls=max(0, current.web_calls - base.web_calls),
        )


def snapshot_to_quota_usage(snapshot: UsageSnapshot) -> dict[str, int]:
    """Convert an accumulator snapshot to quota usage semantics.

    Quota ``prompt_tokens``/``cache_miss_tokens`` are uncached input tokens so
    Java bills ``prompt * input + cached * cached`` without double charging.
    """

    uncached = max(0, snapshot.prompt_tokens - snapshot.cached_tokens)
    return {
        "prompt_tokens": uncached,
        "completion_tokens": snapshot.completion_tokens,
        "reasoning_tokens": snapshot.reasoning_tokens,
        "cached_tokens": snapshot.cached_tokens,
        "cache_miss_tokens": uncached,
        "llm_calls": snapshot.llm_calls,
        "tool_calls": snapshot.tool_calls,
        "web_calls": snapshot.web_calls,
    }
