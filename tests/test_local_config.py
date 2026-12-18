from __future__ import annotations

import pytest

from bookfriend.local.config import LocalSettings, ModelEndpoint


def test_generic_openai_compatible_env() -> None:
    settings = LocalSettings.from_env(
        {
            "HARNESS_PROVIDER": "openrouter",
            "HARNESS_MODEL": "some-model",
            "HARNESS_BASE_URL": "https://example.invalid/v1",
            "HARNESS_API_KEY": "key",
            "HARNESS_PROTOCOL": "chat_completions",
            "HARNESS_CONTEXT_WINDOW": "650000",
            "HARNESS_MAX_OUTPUT_TOKENS": "16384",
        }
    )
    endpoint = settings.primary
    assert endpoint.provider == "openrouter"
    assert endpoint.model == "some-model"
    assert endpoint.base_url == "https://example.invalid/v1"
    assert endpoint.api_key == "key"
    assert endpoint.configured is True
    assert endpoint.context_window == 650_000
    assert endpoint.max_output_tokens == 16_384


def test_deepseek_env_fallback() -> None:
    settings = LocalSettings.from_env(
        {
            "DEEPSEEK_API_KEY": "ds-key",
            "DEEPSEEK_BASE_URL": "https://api.deepseek.example",
            "HARNESS_CONTEXT_WINDOW": "128000",
            "HARNESS_MAX_OUTPUT_TOKENS": "8192",
        }
    )
    endpoint = settings.primary
    assert endpoint.provider == "deepseek"
    assert endpoint.api_key == "ds-key"
    assert endpoint.base_url == "https://api.deepseek.example"
    assert endpoint.configured is True


def test_mimo_headers_use_resolved_key() -> None:
    settings = LocalSettings.from_env(
        {
            "MIMO_API_KEY": "mimo-key",
            "HARNESS_PROVIDER": "mimo",
            "HARNESS_CONTEXT_WINDOW": "128000",
            "HARNESS_MAX_OUTPUT_TOKENS": "8192",
        }
    )
    assert settings.primary.headers == {"api-key": "mimo-key"}


def test_fallback_endpoint() -> None:
    settings = LocalSettings.from_env(
        {
            "HARNESS_PROVIDER": "deepseek",
            "HARNESS_API_KEY": "primary-key",
            "HARNESS_CONTEXT_WINDOW": "128000",
            "HARNESS_MAX_OUTPUT_TOKENS": "8192",
            "HARNESS_FALLBACK_PROVIDER": "mimo",
            "HARNESS_FALLBACK_API_KEY": "fallback-key",
            "HARNESS_FALLBACK_CONTEXT_WINDOW": "128000",
            "HARNESS_FALLBACK_MAX_OUTPUT_TOKENS": "8192",
        }
    )
    assert settings.fallback is not None
    assert settings.fallback.provider == "mimo"
    assert settings.fallback.api_key == "fallback-key"
    assert settings.fallback.configured is True


def test_no_key_means_unconfigured() -> None:
    settings = LocalSettings.from_env({})
    assert settings.model_configured is False
    with pytest.raises(ValueError):
        ModelEndpoint(provider="p", model="m", context_window=0)


def test_agent_limits_are_opt_in() -> None:
    settings = LocalSettings.from_env({})
    assert settings.turn_time_budget_s is None
    assert settings.max_steps is None
    assert settings.max_tool_calls is None

    limited = LocalSettings.from_env(
        {
            "HARNESS_TURN_TIME_BUDGET_S": "30",
            "HARNESS_MAX_STEPS": "10",
            "HARNESS_MAX_TOOL_CALLS": "20",
        }
    )
    assert limited.turn_time_budget_s == 30.0
    assert limited.max_steps == 10
    assert limited.max_tool_calls == 20


def _profile_env(**overrides: str) -> dict[str, str]:
    env = {
        "HARNESS_PROVIDER": "p",
        "HARNESS_MODEL": "m",
        "HARNESS_BASE_URL": "http://example.invalid",
        "HARNESS_API_KEY": "key",
        "HARNESS_CONTEXT_WINDOW": "200000",
        "HARNESS_MAX_OUTPUT_TOKENS": "1024",
    }
    env.update(overrides)
    return env


def test_configured_route_requires_explicit_capabilities() -> None:
    with pytest.raises(ValueError, match="context_window and max_output_tokens"):
        LocalSettings.from_env(
            {
                "HARNESS_API_KEY": "key",
                "HARNESS_BASE_URL": "http://example.invalid",
            }
        )


def test_effective_profile_is_derived_from_model_capabilities() -> None:
    settings = LocalSettings.from_env(_profile_env())
    profile = settings.effective_profile()
    assert profile is not None
    assert profile.context_window == 200_000
    assert profile.usable_window == 198_976
    assert profile.max_output_tokens == 1_024
    assert profile.message_budget == 198_976
    assert profile.threshold == 160_000
    assert profile.retain == int(198_976 * 0.16)
    assert profile.summary_max_tokens == 1_024
    assert profile.prune_budget_tokens == min(1_024, 198_976 // 8)


def test_effective_profile_uses_safe_envelope_for_fallback() -> None:
    settings = LocalSettings.from_env(
        _profile_env(
            HARNESS_FALLBACK_PROVIDER="mimo",
            HARNESS_FALLBACK_MODEL="m2",
            HARNESS_FALLBACK_BASE_URL="http://fallback.invalid",
            HARNESS_FALLBACK_API_KEY="fallback",
            HARNESS_FALLBACK_CONTEXT_WINDOW="128000",
            HARNESS_FALLBACK_MAX_OUTPUT_TOKENS="4096",
        )
    )
    profile = settings.effective_profile()
    assert profile is not None
    assert [route.provider for route in profile.routes] == ["p", "mimo"]
    assert profile.context_window == 128_000
    assert profile.max_output_tokens == 1_024
    assert profile.threshold == min(128_000 * 0.8, 123_904)
    assert profile.retain == int(123_904 * 0.16)
    assert profile.summary_max_tokens == 1_024


def test_fallback_partial_configuration_fails() -> None:
    with pytest.raises(ValueError, match="HARNESS_FALLBACK"):
        LocalSettings.from_env(
            _profile_env(HARNESS_FALLBACK_PROVIDER="mimo")
        )


def test_invalid_compaction_configuration_fails_fast() -> None:
    with pytest.raises(ValueError, match="SUMMARY"):
        LocalSettings.from_env(
            _profile_env(HARNESS_COMPACT_SUMMARY_MAX_TOKENS="2048")
        )
    with pytest.raises(ValueError, match="headroom|message budget"):
        LocalSettings.from_env(
            _profile_env(HARNESS_COMPACT_HEADROOM_TOKENS="200000")
        )
    with pytest.raises(ValueError, match="retain"):
        LocalSettings.from_env(
            _profile_env(
                HARNESS_COMPACT_RETAIN_TOKENS="160000",
                HARNESS_COMPACT_THRESHOLD_RATIO="0.8",
            )
        )
    with pytest.raises(ValueError):
        LocalSettings.from_env(
            _profile_env(HARNESS_COMPACT_THRESHOLD_RATIO="nan")
        )


def test_loopback_host_is_enforced() -> None:
    assert LocalSettings.from_env(_profile_env()).host == "127.0.0.1"
    assert LocalSettings.from_env(_profile_env(HARNESS_HOST="localhost")).host == "localhost"
    with pytest.raises(ValueError, match="loopback"):
        LocalSettings.from_env(_profile_env(HARNESS_HOST="0.0.0.0"))


def test_compaction_retries_allow_zero() -> None:
    settings = LocalSettings.from_env(
        _profile_env(
            HARNESS_COMPACT_RETRIES="0",
            HARNESS_COMPACT_OVERFLOW_RETRIES="0",
        )
    )
    assert settings.compact_retries == 0
    assert settings.compact_overflow_retries == 0


def test_orchestration_defaults_and_overrides() -> None:
    settings = LocalSettings.from_env(_profile_env())
    assert settings.jobs_enabled is True
    assert settings.subagents_enabled is True
    assert settings.job_max_concurrent_total == 64
    assert settings.job_max_concurrent_per_owner == 10
    assert settings.subagent_max_active == 8
    assert settings.subagent_max_depth == 1
    assert settings.subagent_max_active_total == 64
    configured = LocalSettings.from_env(
        _profile_env(
            HARNESS_JOBS_ENABLED="off",
            HARNESS_JOB_GLOBAL_LIMIT="12",
            HARNESS_JOB_MAX_CONCURRENT_PER_OWNER="3",
            HARNESS_SUBAGENTS_ENABLED="off",
            HARNESS_SUBAGENT_MAX_ACTIVE="2",
            HARNESS_SUBAGENT_MAX_DEPTH="2",
            HARNESS_MAX_ACTIVE_SUBAGENTS="5",
        )
    )
    assert configured.jobs_enabled is False
    assert configured.subagents_enabled is False
    assert configured.job_max_concurrent_total == 12
    assert configured.job_max_concurrent_per_owner == 3
    assert configured.subagent_max_active == 2
    assert configured.subagent_max_depth == 2
    assert configured.subagent_max_active_total == 5
    for env in (
        {"HARNESS_JOB_GLOBAL_LIMIT": "0"},
        {"HARNESS_JOB_MAX_CONCURRENT_PER_OWNER": "-1"},
        {"HARNESS_SUBAGENT_MAX_ACTIVE": "0"},
        {"HARNESS_SUBAGENT_MAX_DEPTH": "-1"},
        {"HARNESS_MAX_ACTIVE_SUBAGENTS": "0"},
        {"HARNESS_JOBS_ENABLED": "maybe"},
        {"HARNESS_SUBAGENTS_ENABLED": "maybe"},
    ):
        with pytest.raises(ValueError):
            LocalSettings.from_env(_profile_env(**env))


def test_env_example_is_consistent_and_does_not_enable_blank_fallback() -> None:
    from pathlib import Path

    example = Path(__file__).resolve().parents[1] / ".env.example"
    env: dict[str, str] = {}
    for line in example.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        env[key.strip()] = value.strip()
    env["HARNESS_API_KEY"] = "key"
    env["HARNESS_CONTEXT_WINDOW"] = "128000"
    env["HARNESS_MAX_OUTPUT_TOKENS"] = "8192"
    settings = LocalSettings.from_env(env)
    assert settings.fallback is None
    assert settings.model_configured is True
    profile = settings.effective_profile()
    assert profile is not None
    assert profile.summary_max_tokens == 8192
    assert settings.compact_retries == 1
