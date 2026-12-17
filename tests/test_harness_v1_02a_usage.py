from __future__ import annotations

import pytest

from bookfriend.harness.llm.errors import LlmError
from bookfriend.harness.llm.types import TokenUsage
from bookfriend.harness.llm.usage import (
    normalize_chat_usage,
    normalize_responses_usage,
)


def test_responses_usage_subtracts_cached_tokens() -> None:
    usage = normalize_responses_usage(
        {
            "input_tokens": 100,
            "output_tokens": 20,
            "total_tokens": 120,
            "input_tokens_details": {"cached_tokens": 40},
            "output_tokens_details": {"reasoning_tokens": 5},
        }
    )
    assert usage == TokenUsage(
        input_tokens=60,
        output_tokens=20,
        total_tokens=120,
        cache_read_tokens=40,
        reasoning_tokens=5,
    )


def test_chat_usage_reads_alternate_cache_fields() -> None:
    usage = normalize_chat_usage(
        {
            "prompt_tokens": 50,
            "completion_tokens": 10,
            "total_tokens": 60,
            "prompt_cache_hit_tokens": 30,
            "completion_tokens_details": {"reasoning_tokens": 4},
        }
    )
    assert usage.input_tokens == 20
    assert usage.cache_read_tokens == 30
    assert usage.reasoning_tokens == 4


def test_missing_total_is_synthesized() -> None:
    usage = normalize_responses_usage(
        {
            "input_tokens": 10,
            "output_tokens": 5,
            "input_tokens_details": {"cached_tokens": 3},
        }
    )
    assert usage.total_tokens == 15


def test_chat_cache_creation_is_not_double_counted() -> None:
    usage = normalize_chat_usage(
        {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "cache_creation_input_tokens": 4,
        }
    )
    assert usage.input_tokens == 10
    assert usage.cache_write_tokens is None
    assert usage.total_tokens == 15


def test_inconsistent_total_is_omitted() -> None:
    usage = normalize_responses_usage(
        {
            "input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 1,
        }
    )
    assert usage.total_tokens is None


def test_cache_larger_than_prompt_is_rejected() -> None:
    with pytest.raises(LlmError):
        normalize_responses_usage(
            {
                "input_tokens": 1,
                "output_tokens": 1,
                "input_tokens_details": {"cached_tokens": 2},
            }
        )


def test_reasoning_larger_than_output_is_capped() -> None:
    usage = normalize_chat_usage(
        {
            "prompt_tokens": 1,
            "completion_tokens": 1,
            "completion_tokens_details": {"reasoning_tokens": 2},
        }
    )
    assert usage.input_tokens == 1
    assert usage.output_tokens == 1
    assert usage.reasoning_tokens == 1
    assert usage.total_tokens == 2


def test_usage_must_be_an_object() -> None:
    with pytest.raises(LlmError):
        normalize_chat_usage([])
