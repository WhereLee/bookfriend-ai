from __future__ import annotations

import threading
from dataclasses import dataclass, field

from .harness.llm.compat import LLMResponse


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
