from __future__ import annotations

from bookfriend.usage import Usage
from bookfriend.harness.llm.compat import LLMResponse


def test_usage_accumulates_cached_tokens_and_miss() -> None:
    usage = Usage()
    usage.add(
        LLMResponse(
            content="",
            tool_calls=[],
            annotations=[],
            prompt_tokens=1000,
            completion_tokens=10,
            finish_reason="stop",
            cached_tokens=768,
        )
    )
    usage.add(
        LLMResponse(
            content="",
            tool_calls=[],
            annotations=[],
            prompt_tokens=500,
            completion_tokens=5,
            finish_reason="stop",
            cached_tokens=0,
        )
    )

    data = usage.as_dict()
    assert data["prompt_tokens"] == 1500
    assert data["cached_tokens"] == 768
    assert data["cache_miss_tokens"] == 732


def test_usage_add_is_thread_safe() -> None:
    from concurrent.futures import ThreadPoolExecutor

    usage = Usage()
    response = LLMResponse(
        content="",
        tool_calls=[],
        annotations=[],
        prompt_tokens=2,
        completion_tokens=3,
        finish_reason="stop",
        reasoning_tokens=1,
        cached_tokens=1,
    )

    def worker() -> None:
        for _ in range(2_000):
            usage.add(response)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _index: worker(), range(8)))

    snapshot = usage.as_dict()
    assert snapshot["llm_calls"] == 16_000
    assert snapshot["prompt_tokens"] == 32_000
    assert snapshot["completion_tokens"] == 48_000
    assert snapshot["reasoning_tokens"] == 16_000
    assert snapshot["cached_tokens"] == 16_000


def test_usage_snapshot_and_delta_isolate_one_turn() -> None:
    usage = Usage()
    base = usage.snapshot()
    assert base.prompt_tokens == 0
    assert base.web_calls == 0

    response = LLMResponse(
        content="",
        tool_calls=[],
        annotations=[],
        prompt_tokens=10,
        completion_tokens=3,
        finish_reason="stop",
        reasoning_tokens=1,
        cached_tokens=4,
    )
    usage.add(response)
    usage.web_calls += 1
    delta = usage.delta(base)
    assert delta.prompt_tokens == 10
    assert delta.completion_tokens == 3
    assert delta.reasoning_tokens == 1
    assert delta.cached_tokens == 4
    assert delta.llm_calls == 1
    assert delta.web_calls == 1

    next_base = usage.snapshot()
    usage.add(response)
    second = usage.delta(next_base)
    assert second.prompt_tokens == 10
    assert second.llm_calls == 1
    assert second.web_calls == 0
    assert usage.delta(usage.snapshot()).prompt_tokens == 0
