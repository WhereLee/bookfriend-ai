from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from bookfriend.harness.llm import (
    GenerateOptions,
    LlmError,
    TextBlock,
    TokenUsage,
    UsageChunk,
    UserMessage,
)
from bookfriend.harness.llm.adapters import OpenAIChatAdapter, OpenAIResponsesAdapter
from bookfriend.harness.llm.adapters.messages_translate import (
    merge_messages_usage,
    normalize_messages_usage,
)
from bookfriend.harness.llm.compat import LLMResponse
from bookfriend.harness.llm.config import LlmProviderConfig
from bookfriend.harness.llm.usage import (
    _normalized,
    normalize_chat_usage,
    normalize_responses_usage,
)
from bookfriend.harness.session import validate_event_data
from bookfriend.harness.session.types import SessionValidationError
from bookfriend.quota import extract_turn_usage
from bookfriend.usage import Usage, snapshot_to_quota_usage

MIMO_TRUNCATED_CHAT_USAGE = {
    "prompt_tokens": 22,
    "completion_tokens": 8,
    "total_tokens": 30,
    "completion_tokens_details": {"reasoning_tokens": 9},
}


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self.status = 200
        self.headers = {"content-type": "text/event-stream"}
        self._body = body
        self.closed = False

    def iter_bytes(self):
        yield self._body

    def close(self) -> None:
        self.closed = True


class _FakeTransport:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.requests: list[object] = []

    def open(self, request: object, cancel: object):
        self.requests.append(request)
        return _FakeResponse(self.body)


def _provider_config() -> LlmProviderConfig:
    return LlmProviderConfig(
        provider="mimo",
        display_name="MiMo",
        base_url="https://example.test/v1",
        api_key="test-key",
        models=(),
    )


def _options() -> GenerateOptions:
    return GenerateOptions(
        provider="mimo",
        model="mimo-v2.6-flash",
        messages=(UserMessage((TextBlock("hi"),)),),
    )


def _sse(*events: dict) -> bytes:
    body = b"".join(
        b"data: " + json.dumps(event, ensure_ascii=False).encode() + b"\n\n"
        for event in events
    )
    return body + b"data: [DONE]\n\n"


def _llm_response(usage: TokenUsage, finish_reason: str = "length") -> LLMResponse:
    return LLMResponse(
        content="",
        tool_calls=[],
        annotations=[],
        prompt_tokens=usage.input_tokens,
        completion_tokens=usage.output_tokens,
        finish_reason=finish_reason,
        reasoning_tokens=usage.reasoning_tokens or 0,
        cached_tokens=usage.cache_read_tokens or 0,
    )


def _event(type_: str, seq: int, **data: object) -> SimpleNamespace:
    return SimpleNamespace(type=type_, seq=seq, data=data)


def test_mimo_truncated_chat_usage_caps_reasoning_at_completion() -> None:
    usage = normalize_chat_usage(MIMO_TRUNCATED_CHAT_USAGE)
    assert usage == TokenUsage(
        input_tokens=22,
        output_tokens=8,
        total_tokens=30,
        cache_read_tokens=0,
        reasoning_tokens=8,
    )
    assert usage.reasoning_tokens <= usage.output_tokens
    assert usage.to_record() == {
        "inputTokens": 22,
        "outputTokens": 8,
        "totalTokens": 30,
        "cacheReadTokens": 0,
        "reasoningTokens": 8,
    }


@pytest.mark.parametrize(
    ("raw", "expected_output", "expected_reasoning", "expected_total"),
    [
        pytest.param(MIMO_TRUNCATED_CHAT_USAGE, 8, 8, 30, id="mimo-truncated"),
        pytest.param(
            {
                "prompt_tokens": 22,
                "completion_tokens": 4,
                "total_tokens": 26,
                "completion_tokens_details": {"reasoning_tokens": 9},
            },
            4,
            4,
            26,
            id="truncated-at-four",
        ),
        pytest.param(
            {
                "prompt_tokens": 22,
                "completion_tokens": 16,
                "total_tokens": 38,
                "completion_tokens_details": {"reasoning_tokens": 21},
            },
            16,
            16,
            38,
            id="truncated-at-sixteen",
        ),
        pytest.param(
            {
                "prompt_tokens": 22,
                "completion_tokens": 8,
                "total_tokens": 30,
                "completion_tokens_details": {"reasoning_tokens": 8},
            },
            8,
            8,
            30,
            id="reasoning-equal-output",
        ),
        pytest.param(
            {
                "prompt_tokens": 22,
                "completion_tokens": 20,
                "total_tokens": 42,
                "completion_tokens_details": {"reasoning_tokens": 7},
            },
            20,
            7,
            42,
            id="reasoning-below-output",
        ),
        pytest.param(
            {
                "prompt_tokens": 22,
                "completion_tokens": 8,
                "total_tokens": 30,
            },
            8,
            None,
            30,
            id="reasoning-absent",
        ),
        pytest.param(
            {
                "prompt_tokens": 22,
                "completion_tokens": 8,
                "total_tokens": 30,
                "completion_tokens_details": {},
            },
            8,
            None,
            30,
            id="reasoning-details-empty",
        ),
        pytest.param(
            {
                "prompt_tokens": 22,
                "completion_tokens": 0,
                "total_tokens": 22,
                "completion_tokens_details": {"reasoning_tokens": 5},
            },
            0,
            0,
            22,
            id="zero-output",
        ),
    ],
)
def test_chat_usage_caps_reasoning_at_output_boundaries(
    raw: dict,
    expected_output: int,
    expected_reasoning: int | None,
    expected_total: int | None,
) -> None:
    usage = normalize_chat_usage(raw)
    assert usage.input_tokens == raw["prompt_tokens"]
    assert usage.output_tokens == expected_output
    assert usage.reasoning_tokens == expected_reasoning
    assert usage.total_tokens == expected_total
    if expected_reasoning is not None:
        assert usage.reasoning_tokens <= usage.output_tokens


def test_chat_top_level_reasoning_fallback_is_capped() -> None:
    usage = normalize_chat_usage(
        {
            "prompt_tokens": 22,
            "completion_tokens": 8,
            "total_tokens": 30,
            "reasoning_tokens": 9,
        }
    )
    assert usage.output_tokens == 8
    assert usage.reasoning_tokens == 8
    assert usage.total_tokens == 30


def test_chat_output_zero_with_positive_reasoning_synthesizes_total() -> None:
    usage = normalize_chat_usage(
        {
            "prompt_tokens": 10,
            "completion_tokens": 0,
            "completion_tokens_details": {"reasoning_tokens": 5},
        }
    )
    assert usage.output_tokens == 0
    assert usage.reasoning_tokens == 0
    assert usage.total_tokens == 10


# total < prompt + output means the provider total is unreliable; it is omitted
# instead of rejecting the response. This is not error swallowing: reasoning is
# still capped, and total >= known is kept exactly as reported below.
@pytest.mark.parametrize("total", [0, 10, 29])
def test_total_below_known_is_normalized_to_none(total: int) -> None:
    usage = normalize_chat_usage(
        {
            "prompt_tokens": 22,
            "completion_tokens": 8,
            "total_tokens": total,
            "completion_tokens_details": {"reasoning_tokens": 9},
        }
    )
    assert usage.total_tokens is None
    assert usage.input_tokens == 22
    assert usage.output_tokens == 8
    assert usage.reasoning_tokens == 8


@pytest.mark.parametrize("total", [30, 31, 40])
def test_total_covering_known_is_retained_as_reported(total: int) -> None:
    usage = normalize_chat_usage(
        {
            "prompt_tokens": 22,
            "completion_tokens": 8,
            "total_tokens": total,
            "completion_tokens_details": {"reasoning_tokens": 9},
        }
    )
    assert usage.total_tokens == total
    assert usage.output_tokens == 8
    assert usage.reasoning_tokens == 8


def test_missing_total_is_synthesized_without_adding_reasoning() -> None:
    usage = normalize_chat_usage(
        {
            "prompt_tokens": 22,
            "completion_tokens": 8,
            "completion_tokens_details": {"reasoning_tokens": 9},
        }
    )
    assert usage.input_tokens == 22
    assert usage.output_tokens == 8
    assert usage.reasoning_tokens == 8
    assert usage.total_tokens == 30


def test_chat_cached_prompt_tokens_and_truncated_reasoning_keep_total() -> None:
    usage = normalize_chat_usage(
        {
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "total_tokens": 120,
            "prompt_tokens_details": {"cached_tokens": 40},
            "completion_tokens_details": {"reasoning_tokens": 25},
        }
    )
    assert usage == TokenUsage(
        input_tokens=60,
        output_tokens=20,
        total_tokens=120,
        cache_read_tokens=40,
        reasoning_tokens=20,
    )
    assert usage.reasoning_tokens <= usage.output_tokens


def test_chat_alternate_cached_field_with_truncated_reasoning() -> None:
    usage = normalize_chat_usage(
        {
            "prompt_tokens": 50,
            "completion_tokens": 10,
            "total_tokens": 60,
            "prompt_cache_hit_tokens": 30,
            "completion_tokens_details": {"reasoning_tokens": 12},
        }
    )
    assert usage.input_tokens == 20
    assert usage.cache_read_tokens == 30
    assert usage.output_tokens == 10
    assert usage.reasoning_tokens == 10
    assert usage.total_tokens == 60


def test_chat_cache_creation_is_ignored_with_truncated_reasoning() -> None:
    usage = normalize_chat_usage(
        {
            "prompt_tokens": 10,
            "completion_tokens": 4,
            "total_tokens": 14,
            "cache_creation_input_tokens": 4,
            "completion_tokens_details": {"reasoning_tokens": 9},
        }
    )
    assert usage.input_tokens == 10
    assert usage.cache_write_tokens is None
    assert usage.output_tokens == 4
    assert usage.reasoning_tokens == 4
    assert usage.total_tokens == 14


# The public normalizers pass cache_write=None (chat ignores cache creation and
# Responses has no such field); the shared helper keeps cache_write in known and
# in synthesized totals, and Anthropic validation lives in merge_messages_usage.
def test_normalized_cache_write_participates_in_known_and_synthesized_total() -> None:
    usage = _normalized(
        prompt_total=10,
        cached=4,
        output=5,
        reasoning=9,
        total=None,
        cache_write=3,
    )
    assert usage == TokenUsage(
        input_tokens=6,
        output_tokens=5,
        total_tokens=18,
        cache_read_tokens=4,
        cache_write_tokens=3,
        reasoning_tokens=5,
    )
    assert usage.total_tokens == usage.input_tokens + 4 + 3 + 5


@pytest.mark.parametrize(
    ("total", "expected"),
    [(17, None), (18, 18), (20, 20)],
)
def test_normalized_cache_write_total_bounds(
    total: int, expected: int | None
) -> None:
    usage = _normalized(
        prompt_total=10,
        cached=4,
        output=5,
        reasoning=9,
        total=total,
        cache_write=3,
    )
    assert usage.total_tokens == expected
    assert usage.output_tokens == 5
    assert usage.reasoning_tokens == 5
    assert usage.cache_write_tokens == 3


def test_responses_truncated_usage_caps_reasoning_at_output() -> None:
    usage = normalize_responses_usage(
        {
            "input_tokens": 22,
            "output_tokens": 8,
            "total_tokens": 30,
            "input_tokens_details": {"cached_tokens": 7},
            "output_tokens_details": {"reasoning_tokens": 9},
        }
    )
    assert usage == TokenUsage(
        input_tokens=15,
        output_tokens=8,
        total_tokens=30,
        cache_read_tokens=7,
        reasoning_tokens=8,
    )
    assert usage.reasoning_tokens <= usage.output_tokens


@pytest.mark.parametrize(
    ("raw", "expected_output", "expected_reasoning", "expected_total"),
    [
        pytest.param(
            {
                "input_tokens": 22,
                "output_tokens": 8,
                "total_tokens": 30,
                "output_tokens_details": {"reasoning_tokens": 9},
            },
            8,
            8,
            30,
            id="truncated",
        ),
        pytest.param(
            {
                "input_tokens": 22,
                "output_tokens": 0,
                "total_tokens": 22,
                "output_tokens_details": {"reasoning_tokens": 5},
            },
            0,
            0,
            22,
            id="zero-output",
        ),
        pytest.param(
            {
                "input_tokens": 22,
                "output_tokens": 8,
                "total_tokens": 30,
            },
            8,
            None,
            30,
            id="reasoning-absent",
        ),
        pytest.param(
            {
                "input_tokens": 22,
                "output_tokens": 8,
                "total_tokens": 30,
                "output_tokens_details": {"reasoning_tokens": 3},
            },
            8,
            3,
            30,
            id="reasoning-below-output",
        ),
        pytest.param(
            {
                "input_tokens": 22,
                "output_tokens": 8,
                "total_tokens": 30,
                "output_tokens_details": {"reasoning_tokens": 8},
            },
            8,
            8,
            30,
            id="reasoning-equal-output",
        ),
        pytest.param(
            {
                "input_tokens": 22,
                "output_tokens": 8,
                "total_tokens": 29,
                "output_tokens_details": {"reasoning_tokens": 9},
            },
            8,
            8,
            None,
            id="total-below-known",
        ),
        pytest.param(
            {
                "input_tokens": 22,
                "output_tokens": 8,
                "total_tokens": 40,
                "output_tokens_details": {"reasoning_tokens": 9},
            },
            8,
            8,
            40,
            id="total-above-known",
        ),
        pytest.param(
            {
                "input_tokens": 22,
                "output_tokens": 8,
                "output_tokens_details": {"reasoning_tokens": 9},
            },
            8,
            8,
            30,
            id="total-missing",
        ),
    ],
)
def test_responses_truncated_usage_boundaries(
    raw: dict,
    expected_output: int,
    expected_reasoning: int | None,
    expected_total: int | None,
) -> None:
    usage = normalize_responses_usage(raw)
    assert usage.input_tokens == raw["input_tokens"]
    assert usage.output_tokens == expected_output
    assert usage.reasoning_tokens == expected_reasoning
    assert usage.total_tokens == expected_total
    if expected_reasoning is not None:
        assert usage.reasoning_tokens <= usage.output_tokens


def test_chat_missing_required_fields_default_to_zero() -> None:
    assert normalize_chat_usage({"prompt_tokens": 22}) == TokenUsage(
        input_tokens=22,
        output_tokens=0,
        total_tokens=22,
        cache_read_tokens=0,
    )
    assert normalize_chat_usage({"completion_tokens": 8}) == TokenUsage(
        input_tokens=0,
        output_tokens=8,
        total_tokens=8,
        cache_read_tokens=0,
    )
    assert normalize_chat_usage({}) == TokenUsage(
        input_tokens=0,
        output_tokens=0,
        total_tokens=0,
        cache_read_tokens=0,
    )


def test_responses_missing_required_fields_default_to_zero() -> None:
    assert normalize_responses_usage({"input_tokens": 22}) == TokenUsage(
        input_tokens=22,
        output_tokens=0,
        total_tokens=22,
        cache_read_tokens=0,
    )
    assert normalize_responses_usage({"output_tokens": 8}) == TokenUsage(
        input_tokens=0,
        output_tokens=8,
        total_tokens=8,
        cache_read_tokens=0,
    )
    assert normalize_responses_usage({}) == TokenUsage(
        input_tokens=0,
        output_tokens=0,
        total_tokens=0,
        cache_read_tokens=0,
    )


def test_chat_explicit_null_optional_fields_are_tolerated() -> None:
    usage = normalize_chat_usage(
        {
            "prompt_tokens": 22,
            "completion_tokens": 8,
            "total_tokens": None,
            "prompt_tokens_details": {"cached_tokens": None},
            "completion_tokens_details": {"reasoning_tokens": None},
        }
    )
    assert usage == TokenUsage(
        input_tokens=22,
        output_tokens=8,
        total_tokens=30,
        cache_read_tokens=0,
    )


def test_responses_explicit_null_optional_fields_are_tolerated() -> None:
    usage = normalize_responses_usage(
        {
            "input_tokens": 22,
            "output_tokens": 8,
            "total_tokens": None,
            "input_tokens_details": {"cached_tokens": None},
            "output_tokens_details": {"reasoning_tokens": None},
        }
    )
    assert usage == TokenUsage(
        input_tokens=22,
        output_tokens=8,
        total_tokens=30,
        cache_read_tokens=0,
    )


@pytest.mark.parametrize("normalizer", [normalize_chat_usage, normalize_responses_usage])
@pytest.mark.parametrize("raw", [None, [], "usage", 1, True])
def test_usage_must_be_an_object(normalizer, raw: object) -> None:
    with pytest.raises(LlmError) as info:
        normalizer(raw)
    assert info.value.failure.code == "MALFORMED_RESPONSE"


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(
            {"prompt_tokens": -1, "completion_tokens": 1},
            id="negative-prompt",
        ),
        pytest.param(
            {"prompt_tokens": 1, "completion_tokens": -1},
            id="negative-completion",
        ),
        pytest.param(
            {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": -1},
            id="negative-total",
        ),
        pytest.param(
            {
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "completion_tokens_details": {"reasoning_tokens": -1},
            },
            id="negative-reasoning",
        ),
        pytest.param(
            {
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "prompt_tokens_details": {"cached_tokens": -1},
            },
            id="negative-cached",
        ),
        pytest.param(
            {"prompt_tokens": 1.0, "completion_tokens": 1},
            id="float-prompt",
        ),
        pytest.param(
            {"prompt_tokens": 1, "completion_tokens": 1.0},
            id="float-completion",
        ),
        pytest.param(
            {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 1.0},
            id="float-total",
        ),
        pytest.param(
            {
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "completion_tokens_details": {"reasoning_tokens": 1.0},
            },
            id="float-reasoning",
        ),
        pytest.param(
            {
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "prompt_tokens_details": {"cached_tokens": 1.0},
            },
            id="float-cached",
        ),
        pytest.param(
            {"prompt_tokens": True, "completion_tokens": 1},
            id="bool-prompt",
        ),
        pytest.param(
            {"prompt_tokens": 1, "completion_tokens": False},
            id="bool-completion",
        ),
        pytest.param(
            {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": True},
            id="bool-total",
        ),
        pytest.param(
            {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": "2"},
            id="string-total",
        ),
        pytest.param(
            {
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "completion_tokens_details": {"reasoning_tokens": True},
            },
            id="bool-reasoning",
        ),
        pytest.param(
            {
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "prompt_tokens_details": {"cached_tokens": True},
            },
            id="bool-cached",
        ),
        pytest.param(
            {"prompt_tokens": None, "completion_tokens": 1},
            id="null-prompt",
        ),
        pytest.param(
            {"prompt_tokens": 1, "completion_tokens": None},
            id="null-completion",
        ),
        pytest.param(
            {
                "prompt_tokens": 5,
                "completion_tokens": 2,
                "prompt_tokens_details": {"cached_tokens": 6},
            },
            id="cache-exceeds-prompt",
        ),
        pytest.param(
            {
                "prompt_tokens": 5,
                "completion_tokens": 2,
                "prompt_tokens_details": {"cached_tokens": 6},
                "completion_tokens_details": {"reasoning_tokens": 9},
            },
            id="cache-exceeds-prompt-with-truncated-reasoning",
        ),
        pytest.param(
            {
                "prompt_tokens": 22,
                "completion_tokens": 8,
                "completion_tokens_details": {"reasoning_tokens": "9"},
            },
            id="string-reasoning",
        ),
    ],
)
def test_chat_usage_rejects_invalid_values(raw: dict) -> None:
    with pytest.raises(LlmError) as info:
        normalize_chat_usage(raw)
    assert info.value.failure.code == "MALFORMED_RESPONSE"


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(
            {"input_tokens": -1, "output_tokens": 1},
            id="negative-input",
        ),
        pytest.param(
            {"input_tokens": 1, "output_tokens": -1},
            id="negative-output",
        ),
        pytest.param(
            {"input_tokens": 1, "output_tokens": 1, "total_tokens": -1},
            id="negative-total",
        ),
        pytest.param(
            {
                "input_tokens": 1,
                "output_tokens": 1,
                "output_tokens_details": {"reasoning_tokens": -1},
            },
            id="negative-reasoning",
        ),
        pytest.param(
            {
                "input_tokens": 1,
                "output_tokens": 1,
                "input_tokens_details": {"cached_tokens": -1},
            },
            id="negative-cached",
        ),
        pytest.param(
            {"input_tokens": 1.0, "output_tokens": 1},
            id="float-input",
        ),
        pytest.param(
            {"input_tokens": 1, "output_tokens": 1.0},
            id="float-output",
        ),
        pytest.param(
            {"input_tokens": 1, "output_tokens": 1, "total_tokens": 1.0},
            id="float-total",
        ),
        pytest.param(
            {
                "input_tokens": 1,
                "output_tokens": 1,
                "output_tokens_details": {"reasoning_tokens": 1.0},
            },
            id="float-reasoning",
        ),
        pytest.param(
            {
                "input_tokens": 1,
                "output_tokens": 1,
                "input_tokens_details": {"cached_tokens": 1.0},
            },
            id="float-cached",
        ),
        pytest.param(
            {"input_tokens": True, "output_tokens": 1},
            id="bool-input",
        ),
        pytest.param(
            {"input_tokens": 1, "output_tokens": False},
            id="bool-output",
        ),
        pytest.param(
            {"input_tokens": 1, "output_tokens": 1, "total_tokens": True},
            id="bool-total",
        ),
        pytest.param(
            {"input_tokens": 1, "output_tokens": 1, "total_tokens": "2"},
            id="string-total",
        ),
        pytest.param(
            {
                "input_tokens": 1,
                "output_tokens": 1,
                "output_tokens_details": {"reasoning_tokens": True},
            },
            id="bool-reasoning",
        ),
        pytest.param(
            {
                "input_tokens": 1,
                "output_tokens": 1,
                "input_tokens_details": {"cached_tokens": True},
            },
            id="bool-cached",
        ),
        pytest.param(
            {"input_tokens": None, "output_tokens": 1},
            id="null-input",
        ),
        pytest.param(
            {"input_tokens": 1, "output_tokens": None},
            id="null-output",
        ),
        pytest.param(
            {
                "input_tokens": 5,
                "output_tokens": 2,
                "input_tokens_details": {"cached_tokens": 6},
            },
            id="cache-exceeds-prompt",
        ),
        pytest.param(
            {
                "input_tokens": 5,
                "output_tokens": 2,
                "input_tokens_details": {"cached_tokens": 6},
                "output_tokens_details": {"reasoning_tokens": 9},
            },
            id="cache-exceeds-prompt-with-truncated-reasoning",
        ),
        pytest.param(
            {
                "input_tokens": 22,
                "output_tokens": 8,
                "output_tokens_details": {"reasoning_tokens": "9"},
            },
            id="string-reasoning",
        ),
    ],
)
def test_responses_usage_rejects_invalid_values(raw: dict) -> None:
    with pytest.raises(LlmError) as info:
        normalize_responses_usage(raw)
    assert info.value.failure.code == "MALFORMED_RESPONSE"


def test_merge_messages_usage_accepts_thinking_equal_to_output() -> None:
    usage = merge_messages_usage(
        None,
        {
            "input_tokens": 5,
            "output_tokens": 2,
            "output_tokens_details": {"thinking_tokens": 2},
            "cache_read_input_tokens": 3,
            "cache_creation_input_tokens": 1,
        },
    )
    assert usage == TokenUsage(
        input_tokens=5,
        output_tokens=2,
        total_tokens=11,
        cache_read_tokens=3,
        cache_write_tokens=1,
        reasoning_tokens=2,
    )


def test_merge_messages_usage_keeps_strict_boundary_across_events() -> None:
    previous = TokenUsage(
        input_tokens=10,
        output_tokens=5,
        total_tokens=15,
        reasoning_tokens=4,
    )
    merged = merge_messages_usage(
        previous,
        {"output_tokens": 2, "output_tokens_details": {"thinking_tokens": 2}},
    )
    assert merged == TokenUsage(
        input_tokens=10,
        output_tokens=2,
        total_tokens=12,
        reasoning_tokens=2,
    )
    with pytest.raises(LlmError) as info:
        merge_messages_usage(
            previous,
            {"output_tokens": 3, "output_tokens_details": {"thinking_tokens": 5}},
        )
    assert info.value.failure.code == "MALFORMED_RESPONSE"
    with pytest.raises(LlmError) as info:
        merge_messages_usage(previous, {"output_tokens": 1})
    assert info.value.failure.code == "MALFORMED_RESPONSE"


def test_normalize_messages_usage_rejects_thinking_above_output() -> None:
    with pytest.raises(LlmError) as info:
        normalize_messages_usage(
            {
                "input_tokens": 5,
                "output_tokens": 1,
                "output_tokens_details": {"thinking_tokens": 2},
            }
        )
    assert info.value.failure.code == "MALFORMED_RESPONSE"


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(
            {"input_tokens": -1, "output_tokens": 1},
            id="negative-input",
        ),
        pytest.param(
            {"input_tokens": 1, "output_tokens": -1},
            id="negative-output",
        ),
        pytest.param(
            {
                "input_tokens": 1,
                "output_tokens": 1,
                "cache_read_input_tokens": -1,
            },
            id="negative-cache-read",
        ),
        pytest.param(
            {"input_tokens": 1.0, "output_tokens": 1},
            id="float-input",
        ),
        pytest.param(
            {"input_tokens": 1, "output_tokens": True},
            id="bool-output",
        ),
        pytest.param(
            {
                "input_tokens": 5,
                "output_tokens": 2,
                "cache_creation_input_tokens": -1,
            },
            id="negative-cache-write",
        ),
        pytest.param(
            {
                "input_tokens": 5,
                "output_tokens": 2,
                "cache_creation_input_tokens": 1.0,
            },
            id="float-cache-write",
        ),
        pytest.param(
            {
                "input_tokens": 5,
                "output_tokens": 2,
                "cache_creation_input_tokens": True,
            },
            id="bool-cache-write",
        ),
        pytest.param(
            {
                "input_tokens": 5,
                "output_tokens": 2,
                "output_tokens_details": "bad",
            },
            id="non-object-details",
        ),
        pytest.param(
            {
                "input_tokens": 5,
                "output_tokens": 2,
                "output_tokens_details": {"thinking_tokens": -1},
            },
            id="negative-thinking",
        ),
        pytest.param(
            {
                "input_tokens": 5,
                "output_tokens": 2,
                "output_tokens_details": {"thinking_tokens": 1.5},
            },
            id="float-thinking",
        ),
        pytest.param(
            {
                "input_tokens": 5,
                "output_tokens": 2,
                "output_tokens_details": {"thinking_tokens": True},
            },
            id="bool-thinking",
        ),
    ],
)
def test_merge_messages_usage_rejects_invalid_fields(raw: dict) -> None:
    with pytest.raises(LlmError) as info:
        merge_messages_usage(None, raw)
    assert info.value.failure.code == "MALFORMED_RESPONSE"


@pytest.mark.parametrize("raw", [None, [], "usage", 1, True])
def test_merge_messages_usage_requires_object(raw: object) -> None:
    with pytest.raises(LlmError) as info:
        merge_messages_usage(None, raw)
    assert info.value.failure.code == "MALFORMED_RESPONSE"


def test_event_usage_rejects_uncapped_reasoning_tokens() -> None:
    with pytest.raises(SessionValidationError):
        validate_event_data(
            "assistant/attempt",
            {
                "turn": 1,
                "step": 1,
                "attemptId": "attempt-1",
                "provider": "mimo",
                "model": "mimo-v2.6-flash",
                "usage": {
                    "inputTokens": 22,
                    "outputTokens": 8,
                    "totalTokens": 30,
                    "cacheReadTokens": 0,
                    "reasoningTokens": 9,
                },
                "stream": [],
            },
        )


def test_truncated_usage_billing_chain_stays_consistent() -> None:
    mimo_usage = normalize_chat_usage(MIMO_TRUNCATED_CHAT_USAGE)
    cached_usage = normalize_chat_usage(
        {
            "prompt_tokens": 100,
            "completion_tokens": 8,
            "total_tokens": 108,
            "prompt_tokens_details": {"cached_tokens": 40},
            "completion_tokens_details": {"reasoning_tokens": 9},
        }
    )
    assert cached_usage == TokenUsage(
        input_tokens=60,
        output_tokens=8,
        total_tokens=108,
        cache_read_tokens=40,
        reasoning_tokens=8,
    )

    usage = Usage()
    base = usage.snapshot()
    usage.add(_llm_response(mimo_usage))
    usage.add(_llm_response(cached_usage))
    snapshot = usage.delta(base)
    quota_usage = snapshot_to_quota_usage(snapshot)
    accumulated = usage.as_dict()
    assert accumulated == {
        "prompt_tokens": 122,
        "completion_tokens": 16,
        "reasoning_tokens": 16,
        "cached_tokens": 40,
        "cache_miss_tokens": 82,
        "llm_calls": 2,
        "tool_calls": 0,
        "web_calls": 0,
    }
    assert quota_usage == {
        "prompt_tokens": 82,
        "completion_tokens": 16,
        "reasoning_tokens": 16,
        "cached_tokens": 40,
        "cache_miss_tokens": 82,
        "llm_calls": 2,
        "tool_calls": 0,
        "web_calls": 0,
    }
    assert snapshot_to_quota_usage(usage.snapshot()) == quota_usage

    attempt_usage = mimo_usage.to_record()
    message_usage = cached_usage.to_record()
    assert attempt_usage == {
        "inputTokens": 22,
        "outputTokens": 8,
        "totalTokens": 30,
        "cacheReadTokens": 0,
        "reasoningTokens": 8,
    }
    assert message_usage == {
        "inputTokens": 60,
        "outputTokens": 8,
        "totalTokens": 108,
        "cacheReadTokens": 40,
        "reasoningTokens": 8,
    }
    attempt_data = {
        "turn": 1,
        "step": 1,
        "attemptId": "attempt-1",
        "provider": "mimo",
        "model": "mimo-v2.6-flash",
        "usage": attempt_usage,
        "stream": [],
    }
    message_data = {
        "turn": 1,
        "step": 1,
        "attemptId": "attempt-2",
        "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": "truncated"}],
            "source": {
                "kind": "model",
                "provider": "mimo",
                "model": "mimo-v2.6-flash",
            },
        },
        "usage": message_usage,
        "stream": [],
    }
    validate_event_data("assistant/attempt", attempt_data)
    validate_event_data("assistant/message", message_data)
    events = [
        _event("assistant/attempt", 1, **attempt_data),
        _event("assistant/message", 2, **message_data),
        _event("turn/end", 3, turn=1, reason={"kind": "max-tokens"}),
    ]
    turn_usage = extract_turn_usage(events, 1)
    assert turn_usage.as_dict() == quota_usage
    assert turn_usage.prompt_tokens == 82
    assert turn_usage.cache_miss_tokens == 82
    assert turn_usage.cached_tokens == 40
    assert turn_usage.completion_tokens == 16
    assert turn_usage.reasoning_tokens == 16
    assert turn_usage.llm_calls == 2
    # provider completion already includes reasoning; it is not added again
    assert turn_usage.completion_tokens == 8 + 8
    assert turn_usage.completion_tokens + turn_usage.reasoning_tokens == 32


def test_chat_adapter_emits_capped_truncated_mimo_usage() -> None:
    body = _sse(
        {
            "choices": [{"delta": {"content": "截断"}, "finish_reason": "length"}],
            "usage": MIMO_TRUNCATED_CHAT_USAGE,
        }
    )
    chunks = list(
        OpenAIChatAdapter(_provider_config(), _FakeTransport(body)).stream(_options())
    )
    assert isinstance(chunks[-2], UsageChunk)
    assert chunks[-2].usage == TokenUsage(
        input_tokens=22,
        output_tokens=8,
        total_tokens=30,
        cache_read_tokens=0,
        reasoning_tokens=8,
    )
    assert chunks[-1].reason.kind == "max-tokens"


def test_responses_adapter_emits_capped_truncated_usage() -> None:
    body = _sse(
        {
            "type": "response.incomplete",
            "response": {
                "status": "incomplete",
                "incomplete_details": {"reason": "max_output_tokens"},
                "usage": {
                    "input_tokens": 22,
                    "output_tokens": 8,
                    "total_tokens": 30,
                    "input_tokens_details": {"cached_tokens": 7},
                    "output_tokens_details": {"reasoning_tokens": 9},
                },
            },
        }
    )
    chunks = []
    with pytest.raises(LlmError) as info:
        for chunk in OpenAIResponsesAdapter(
            _provider_config(), _FakeTransport(body)
        ).stream(_options()):
            chunks.append(chunk)
    assert info.value.failure.code == "EMPTY_RESPONSE"
    assert isinstance(chunks[-1], UsageChunk)
    assert chunks[-1].usage == TokenUsage(
        input_tokens=15,
        output_tokens=8,
        total_tokens=30,
        cache_read_tokens=7,
        reasoning_tokens=8,
    )
