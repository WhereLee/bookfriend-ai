from __future__ import annotations

import threading
from dataclasses import dataclass, field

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

    def add(self, response: LLMResponse) -> None:
        with self._lock:
            self.prompt_tokens += response.prompt_tokens
            self.completion_tokens += response.completion_tokens
            self.reasoning_tokens += response.reasoning_tokens
            self.cached_tokens += response.cached_tokens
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
    return {
        "prompt_tokens": snapshot.prompt_tokens,
        "completion_tokens": snapshot.completion_tokens,
        "reasoning_tokens": snapshot.reasoning_tokens,
        "cached_tokens": snapshot.cached_tokens,
        "llm_calls": snapshot.llm_calls,
        "tool_calls": snapshot.tool_calls,
        "web_calls": snapshot.web_calls,
    }
