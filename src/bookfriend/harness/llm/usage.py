
from __future__ import annotations

from typing import Any, Mapping

from .errors import MALFORMED_RESPONSE, LlmError
from .types import TokenUsage


def _detail(raw: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = raw.get(key)
    return value if isinstance(value, Mapping) else {}


def _count(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise LlmError.create(f"invalid token usage field {name}", MALFORMED_RESPONSE)
    return value


def _optional_count(value: Any, name: str) -> int | None:
    if value is None:
        return None
    return _count(value, name)


def _normalized(
    *,
    prompt_total: int,
    cached: int,
    output: int,
    reasoning: int | None,
    total: int | None,
    cache_write: int | None = None,
) -> TokenUsage:
    if cached > prompt_total:
        raise LlmError.create(
            "token usage cache count exceeds prompt count",
            MALFORMED_RESPONSE,
        )
    input_uncached = prompt_total - cached
    if reasoning is not None and reasoning > output:
        raise LlmError.create(
            "token usage reasoning count exceeds output count",
            MALFORMED_RESPONSE,
        )
    known = input_uncached + cached + (cache_write or 0) + output
    if total is None:
        total = prompt_total + (cache_write or 0) + output
    elif total < known:
        total = None
    return TokenUsage(
        input_tokens=input_uncached,
        output_tokens=output,
        total_tokens=total,
        cache_read_tokens=cached,
        cache_write_tokens=cache_write,
        reasoning_tokens=reasoning,
    )


def normalize_responses_usage(raw: Any) -> TokenUsage:
    if not isinstance(raw, Mapping):
        raise LlmError.create("usage must be an object", MALFORMED_RESPONSE)
    prompt_total = _count(raw.get("input_tokens", 0), "input_tokens")
    output = _count(raw.get("output_tokens", 0), "output_tokens")
    details = _detail(raw, "input_tokens_details")
    cached = _optional_count(details.get("cached_tokens"), "cached_tokens") or 0
    output_details = _detail(raw, "output_tokens_details")
    reasoning = _optional_count(
        output_details.get("reasoning_tokens"), "reasoning_tokens"
    )
    total = _optional_count(raw.get("total_tokens"), "total_tokens")
    return _normalized(
        prompt_total=prompt_total,
        cached=cached,
        output=output,
        reasoning=reasoning,
        total=total,
    )


def normalize_chat_usage(raw: Any) -> TokenUsage:
    if not isinstance(raw, Mapping):
        raise LlmError.create("usage must be an object", MALFORMED_RESPONSE)
    prompt_total = _count(raw.get("prompt_tokens", 0), "prompt_tokens")
    output = _count(raw.get("completion_tokens", 0), "completion_tokens")
    cached = 0
    for key in ("prompt_tokens_details", "input_tokens_details"):
        details = _detail(raw, key)
        value = _optional_count(details.get("cached_tokens"), "cached_tokens")
        if value:
            cached = value
            break
    if cached == 0:
        for key in (
            "prompt_cache_hit_tokens",
            "cached_tokens",
            "cache_read_input_tokens",
        ):
            value = _optional_count(raw.get(key), key)
            if value:
                cached = value
                break
    details = _detail(raw, "completion_tokens_details")
    reasoning = _optional_count(details.get("reasoning_tokens"), "reasoning_tokens")
    if reasoning is None:
        reasoning = _optional_count(raw.get("reasoning_tokens"), "reasoning_tokens")
    total = _optional_count(raw.get("total_tokens"), "total_tokens")
    return _normalized(
        prompt_total=prompt_total,
        cached=cached,
        output=output,
        reasoning=reasoning,
        total=total,
    )


__all__ = ["normalize_chat_usage", "normalize_responses_usage"]
