from __future__ import annotations

import pytest

from bookfriend.harness.compaction import CompactSpec, PruneConfig
from bookfriend.harness.compaction import evidence_budgets
from bookfriend.harness.llm.fallback import DEFAULT_FALLBACK_CODES
from bookfriend.harness.llm.circuit import CircuitConfig
from bookfriend.harness.meter import estimate_text
from bookfriend.harness.standards import (
    COMPACTION_HEADROOM_TOKENS,
    COMPACTION_RETAIN_RATIO,
    COMPACTION_THRESHOLD_RATIO,
    DEFAULT_TOOL_POLICY,
    TokenPolicy,
)


def test_ascii_token_estimate_is_unchanged() -> None:
    assert estimate_text("") == 0
    assert estimate_text("abcd") == 1
    assert estimate_text("a" * 400) == 100


def test_wide_character_estimate_is_conservative() -> None:
    assert estimate_text("中文") == 2
    assert estimate_text("你好世界") == 4
    assert estimate_text("a" * 8 + "中文") == 4
    policy = TokenPolicy(ascii_chars_per_token=2.0, wide_chars_per_token=0.5)
    assert policy.tokens("中文") == 4


def test_token_policy_rejects_invalid_rates() -> None:
    with pytest.raises(ValueError):
        TokenPolicy(ascii_chars_per_token=0)
    with pytest.raises(ValueError):
        TokenPolicy(wide_chars_per_token=float("nan"))


def test_compact_spec_uses_derived_standards() -> None:
    spec = CompactSpec(context_window=100_000, reserved_completion=8_000)
    assert spec.headroom == COMPACTION_HEADROOM_TOKENS == 0
    assert spec.threshold_ratio == COMPACTION_THRESHOLD_RATIO
    assert spec.retain_ratio == COMPACTION_RETAIN_RATIO
    assert spec.summary_max_tokens is None
    assert spec.message_budget == 92_000
    assert spec.threshold == 80_000
    assert spec.retain == int(92_000 * COMPACTION_RETAIN_RATIO)
    assert spec.prune_tokens == min(8_000, int(92_000 / 8))


def test_compact_spec_validates_summary_and_retries() -> None:
    with pytest.raises(ValueError):
        CompactSpec(
            context_window=10_000,
            reserved_completion=1_000,
            summary_max_tokens=2_000,
        )
    with pytest.raises(ValueError):
        CompactSpec(context_window=10_000, compaction_retries=-1)
    with pytest.raises(ValueError):
        CompactSpec(context_window=10_000, max_overflow_retries=-1)
    with pytest.raises(ValueError):
        CompactSpec(context_window=10_000, retain_tokens=9_000)
    spec = CompactSpec(context_window=10_000, compaction_retries=0)
    assert spec.compaction_retries == 0


def test_prune_config_derives_from_tokens() -> None:
    config = PruneConfig.from_tokens(40)
    assert config.max_tokens == 40
    with pytest.raises(ValueError):
        PruneConfig.from_tokens(5)


def test_fallback_defaults_are_transient_only() -> None:
    assert "SERVER" in DEFAULT_FALLBACK_CODES
    assert "TIMEOUT" in DEFAULT_FALLBACK_CODES
    assert "AUTH" not in DEFAULT_FALLBACK_CODES
    assert "QUOTA" not in DEFAULT_FALLBACK_CODES
    assert "INVALID_REQUEST" not in DEFAULT_FALLBACK_CODES


def test_tool_policy_has_single_parallel_default() -> None:
    assert DEFAULT_TOOL_POLICY.max_parallel == 10
    with pytest.raises(ValueError):
        DEFAULT_TOOL_POLICY.__class__(max_parallel=0)


def test_evidence_budget_is_derived_and_bounded(monkeypatch) -> None:
    spec = CompactSpec(context_window=100_000, reserved_completion=8_000)
    assert spec.evidence_tokens == 2_000
    assert evidence_budgets(2400) == (2400, 1200, 600, 300)
    small = CompactSpec(
        context_window=10_000,
        reserved_completion=64,
        summary_max_tokens=64,
    )
    assert small.evidence_tokens == 128


def test_circuit_env_is_fail_fast(monkeypatch) -> None:
    monkeypatch.setenv("HARNESS_LLM_CIRCUIT_THRESHOLD", "4")
    monkeypatch.setenv("HARNESS_LLM_CIRCUIT_COOLDOWN_S", "12.5")
    monkeypatch.setenv("HARNESS_LLM_CIRCUIT_ENABLED", "off")
    config = CircuitConfig.from_env()
    assert config.failure_threshold == 4
    assert config.cooldown_s == 12.5
    assert config.enabled is False
    monkeypatch.setenv("HARNESS_LLM_CIRCUIT_THRESHOLD", "not-an-int")
    with pytest.raises(ValueError, match="integer"):
        CircuitConfig.from_env()
    monkeypatch.setenv("HARNESS_LLM_CIRCUIT_THRESHOLD", "0")
    with pytest.raises(ValueError, match="positive"):
        CircuitConfig.from_env()
    monkeypatch.setenv("HARNESS_LLM_CIRCUIT_THRESHOLD", "3")
    monkeypatch.setenv("HARNESS_LLM_CIRCUIT_COOLDOWN_S", "nan")
    with pytest.raises(ValueError, match="positive finite"):
        CircuitConfig.from_env()
