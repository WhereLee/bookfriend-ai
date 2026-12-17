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
        }
    )
    endpoint = settings.primary
    assert endpoint.provider == "deepseek"
    assert endpoint.api_key == "ds-key"
    assert endpoint.base_url == "https://api.deepseek.example"
    assert endpoint.configured is True


def test_mimo_headers_use_resolved_key() -> None:
    settings = LocalSettings.from_env(
        {"MIMO_API_KEY": "mimo-key", "HARNESS_PROVIDER": "mimo"}
    )
    assert settings.primary.headers == {"api-key": "mimo-key"}


def test_fallback_endpoint() -> None:
    settings = LocalSettings.from_env(
        {
            "HARNESS_PROVIDER": "deepseek",
            "HARNESS_API_KEY": "primary-key",
            "HARNESS_FALLBACK_PROVIDER": "mimo",
            "HARNESS_FALLBACK_API_KEY": "fallback-key",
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
