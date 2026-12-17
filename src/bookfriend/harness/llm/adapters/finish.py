
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

from ..errors import (
    CONTENT_REFUSED,
    INVALID_RESPONSE,
    MALFORMED_RESPONSE,
    SERVER,
    LlmError,
)
from ..types import FinishReason, MaxTokens, Stop, ToolCalls

PROVIDER_ERROR_FINISHES = frozenset(
    {
        "error",
        "failed",
        "abort",
        "aborted",
        "repetition",
        "insufficient_system_resource",
    }
)


@dataclass(frozen=True)
class FinishPolicy:
    protocol: str
    stop: frozenset[str]
    tool_calls: frozenset[str]
    max_tokens: frozenset[str]
    failures: Mapping[str, str] = field(default_factory=dict)
    unknown_code: str = INVALID_RESPONSE
    refusal_message: str = "{protocol} content was filtered"
    error_message: str = "{protocol} reported an error finish {raw!r}"
    unknown_message: str = "{protocol} returned unsupported finish reason {raw!r}"

    def failure(self, raw: str) -> LlmError | None:
        code = self.failures.get(raw)
        if code is None:
            return None
        if code == CONTENT_REFUSED:
            message = self.refusal_message.format(protocol=self.protocol)
        else:
            message = self.error_message.format(protocol=self.protocol, raw=raw)
        return LlmError.create(message, code)

    def resolve(self, raw: str) -> FinishReason:
        if raw in self.stop:
            return Stop()
        if raw in self.tool_calls:
            return ToolCalls()
        if raw in self.max_tokens:
            return MaxTokens()
        failure = self.failure(raw)
        if failure is not None:
            raise failure
        raise LlmError.create(
            self.unknown_message.format(protocol=self.protocol, raw=raw),
            self.unknown_code,
        )


def _failures(*refusals: str) -> Mapping[str, str]:
    failures = {reason: SERVER for reason in PROVIDER_ERROR_FINISHES}
    failures.update({reason: CONTENT_REFUSED for reason in refusals})
    return failures


CHAT_FINISH_POLICY = FinishPolicy(
    protocol="Chat completions",
    stop=frozenset({"stop"}),
    tool_calls=frozenset({"tool_calls"}),
    max_tokens=frozenset({"length"}),
    failures=_failures("content_filter", "refusal"),
    refusal_message="Chat completions content was filtered",
    error_message="Chat completions reported an error finish {raw!r}",
    unknown_message="Chat completions returned unsupported finish reason {raw!r}",
)

MESSAGES_FINISH_POLICY = FinishPolicy(
    protocol="Messages",
    stop=frozenset({"end_turn", "stop_sequence", "repetition_truncation"}),
    tool_calls=frozenset({"tool_use"}),
    max_tokens=frozenset({"max_tokens"}),
    failures=_failures("refusal", "content_filter"),
    unknown_code=MALFORMED_RESPONSE,
    refusal_message="Messages response was refused or filtered",
    error_message="Messages reported an error finish {raw!r}",
    unknown_message="Messages returned unsupported stop reason {raw!r}",
)

RESPONSES_INCOMPLETE_FINISH_POLICY = FinishPolicy(
    protocol="Responses",
    stop=frozenset(),
    tool_calls=frozenset(),
    max_tokens=frozenset({"max_output_tokens"}),
    failures=_failures("content_filter", "refusal"),
    refusal_message="Responses content was filtered",
    error_message="Responses reported an error finish {raw!r}",
    unknown_message="Responses returned unsupported incomplete reason {raw!r}",
)

__all__ = [
    "CHAT_FINISH_POLICY",
    "FinishPolicy",
    "MESSAGES_FINISH_POLICY",
    "PROVIDER_ERROR_FINISHES",
    "RESPONSES_INCOMPLETE_FINISH_POLICY",
]
