from __future__ import annotations

from typing import Any

import pytest

from bookfriend.context import (
    ContextBudget,
    TokenEstimator,
    clamp_calibration,
)


def test_context_budget_defaults() -> None:
    budget = ContextBudget()

    assert budget.context_tokens == 650_000
    assert budget.output_reserve_tokens == 65_536
    assert budget.compact_at_tokens == 520_000
    assert budget.keep_recent_tokens == 120_000
    assert budget.tool_result_tokens == 120_000
    assert budget.compaction_summary_tokens == 2_000


def test_context_budget_reads_env_with_k_suffix(monkeypatch: Any) -> None:
    monkeypatch.setenv("BOOKFRIEND_CONTEXT_TOKENS", "700K")
    monkeypatch.setenv("BOOKFRIEND_OUTPUT_RESERVE_TOKENS", "65536")
    monkeypatch.setenv("BOOKFRIEND_COMPACT_AT_TOKENS", "560000")
    monkeypatch.setenv("BOOKFRIEND_KEEP_RECENT_TOKENS", "120000")
    monkeypatch.setenv("BOOKFRIEND_TOOL_RESULT_TOKENS", "100K")
    monkeypatch.setenv("BOOKFRIEND_COMPACTION_SUMMARY_TOKENS", "12K")

    budget = ContextBudget.from_env()

    assert budget.context_tokens == 700_000
    assert budget.compact_at_tokens == 560_000
    assert budget.tool_result_tokens == 100_000
    assert budget.compaction_summary_tokens == 12_000


def test_context_budget_rejects_invalid_order() -> None:
    with pytest.raises(ValueError):
        ContextBudget(context_tokens=650_000, compact_at_tokens=650_000)
    with pytest.raises(ValueError):
        ContextBudget(compact_at_tokens=100_000, keep_recent_tokens=100_000)
    with pytest.raises(ValueError):
        ContextBudget(context_tokens=10_000, tool_result_tokens=20_000)


def test_token_estimator_is_conservative_for_chinese() -> None:
    estimator = TokenEstimator()
    text = "郭靖" * 500

    estimate = estimator.estimate_text(text)

    assert 1_000 <= estimate <= 1_200


def test_token_estimator_counts_tools_separately() -> None:
    estimator = TokenEstimator()
    messages = [{"role": "user", "content": "黄蓉是谁？"}]
    tools = [
        {
            "type": "function",
            "function": {
                "name": "search_text",
                "description": "在原文中检索",
                "parameters": {
                    "type": "object",
                    "properties": {"pattern": {"type": "string"}},
                },
            },
        }
    ]

    without_tools = estimator.estimate_request(messages)
    with_tools = estimator.estimate_request(messages, tools=tools)

    assert with_tools > without_tools


def test_token_estimator_calibrates_toward_actual_usage() -> None:
    estimator = TokenEstimator(calibration=1.0)
    raw = estimator.raw_text("中" * 1_000)
    before = estimator.adjust(raw)

    estimator.observe(raw, 700)
    after = estimator.adjust(raw)

    assert before > after
    assert estimator.calibration < 1.0
    assert clamp_calibration(estimator.calibration) == estimator.calibration


def _result(
    question: str,
    answer: str,
    *,
    history: list[dict[str, Any]] | None = None,
    trace: list[dict[str, Any]] | None = None,
):
    from bookfriend.harness.knowledge.probe import ProbeAnswer

    return ProbeAnswer(
        question=question,
        answer=answer,
        status="ok",
        elapsed_ms=1,
        usage={},
        history=history or [],
        trace=trace or [],
    )
