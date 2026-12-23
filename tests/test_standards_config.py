from __future__ import annotations
import re
from pathlib import Path
import pytest
from bookfriend.harness.agent import AgentOptions
from bookfriend.harness.compaction import CompactSpec
from bookfriend.harness.llm.fallback import DEFAULT_FALLBACK_CODES
from bookfriend.harness.llm.adapters.common import provider_error
from bookfriend.harness.llm.adapters.common import http_failure
from bookfriend.harness.meter import estimate_text
from bookfriend.harness.standards import (
    COMPACTION_HEADROOM_TOKENS,
    COMPACTION_RETAIN_RATIO,
    COMPACTION_THRESHOLD_RATIO,
    TokenPolicy,
)
from bookfriend.local.config import LocalSettings
from bookfriend.local.instructions import (
    DEFAULT_INSTRUCTIONS_MAX_BYTES,
    load_instructions,
    parse_instruction_files,
)
REPO = Path(__file__).resolve().parents[1]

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

def test_token_policy_compaction_formulas_and_transient_fallback_codes() -> None:
    assert estimate_text("") == 0
    assert estimate_text("abcd") == 1
    assert estimate_text("中文") == 2
    with pytest.raises(ValueError):
        TokenPolicy(ascii_chars_per_token=0)
    with pytest.raises(ValueError):
        TokenPolicy(wide_chars_per_token=float("nan"))
    spec = CompactSpec(context_window=100_000, reserved_completion=8_000)
    assert spec.headroom == COMPACTION_HEADROOM_TOKENS == 0
    assert spec.threshold_ratio == COMPACTION_THRESHOLD_RATIO
    assert spec.retain_ratio == COMPACTION_RETAIN_RATIO
    assert spec.message_budget == 92_000
    assert spec.threshold == 80_000
    assert spec.retain == int(92_000 * COMPACTION_RETAIN_RATIO)
    assert spec.prune_tokens == min(8_000, int(92_000 / 8))
    with pytest.raises(ValueError):
        CompactSpec(context_window=10_000, reserved_completion=1_000, summary_max_tokens=2_000)
    with pytest.raises(ValueError):
        CompactSpec(context_window=10_000, retain_tokens=9_000)
    assert "SERVER" in DEFAULT_FALLBACK_CODES
    assert "TIMEOUT" in DEFAULT_FALLBACK_CODES
    assert "AUTH" not in DEFAULT_FALLBACK_CODES
    assert "QUOTA" not in DEFAULT_FALLBACK_CODES
    options = AgentOptions("p", "m")
    assert options.max_steps is None
    assert options.max_tool_calls is None
    assert options.turn_time_budget_s is None
    assert not hasattr(options, "turn_token_budget")


def test_tokenhub_error_payloads_keep_request_id_and_classification() -> None:
    import json

    body = json.dumps(
        {
            "error": {
                "message": "rate limited",
                "message_zh": "触发限流",
                "code": 429001,
                "type": "gateway_error",
                "request_id": "req-tokenhub-1",
            }
        }
    ).encode()
    rate = http_failure(429, {"Retry-After": "3"}, body)
    assert rate.failure.code == "RATE_LIMIT"
    assert rate.failure.request_id == "req-tokenhub-1"
    assert rate.failure.provider_retry_after_ms == 3000
    assert rate.failure.status == 429

    quota = http_failure(
        402,
        {},
        json.dumps(
            {"error": {"code": "401007", "message": "no free package"}}
        ).encode(),
    )
    assert quota.failure.code == "QUOTA" and quota.failure.status == 402

    refused = http_failure(
        451,
        {},
        json.dumps(
            {"error": {"code": "451001", "message": "content filtered"}}
        ).encode(),
    )
    assert refused.failure.code == "CONTENT_REFUSED"

    stream_error = provider_error(
        {"error": {"code": "401002", "message": "bad key", "request_id": "req-2"}}
    )
    assert stream_error.failure.code == "AUTH"
    assert stream_error.failure.request_id == "req-2"
    stream_rate = provider_error(
        {"error": {"code": "429006", "message": "busy", "reqid": "req-3"}}
    )
    assert stream_rate.failure.code == "RATE_LIMIT"
    assert stream_rate.failure.request_id == "req-3"

def test_local_settings_fail_fast_and_effective_profile() -> None:
    assert LocalSettings.from_env({}).model_configured is False
    assert LocalSettings.from_env(_profile_env()).host == "127.0.0.1"
    assert LocalSettings.from_env(_profile_env(HARNESS_HOST="localhost")).host == "localhost"
    with pytest.raises(ValueError, match="loopback"):
        LocalSettings.from_env(_profile_env(HARNESS_HOST="0.0.0.0"))
    with pytest.raises(ValueError, match="context_window and max_output_tokens"):
        LocalSettings.from_env({"HARNESS_API_KEY": "key", "HARNESS_BASE_URL": "http://x.invalid"})
    with pytest.raises(ValueError, match="no message budget"):
        LocalSettings.from_env(_profile_env(HARNESS_COMPACT_HEADROOM_TOKENS="200000"))
    with pytest.raises(ValueError):
        LocalSettings.from_env(_profile_env(HARNESS_COMPACT_THRESHOLD_RATIO="nan"))
    settings = LocalSettings.from_env(_profile_env())
    profile = settings.effective_profile()
    assert profile is not None
    assert (profile.context_window, profile.max_output_tokens) == (200_000, 1_024)
    assert profile.threshold == 160_000
    assert profile.retain == int((200_000 - 1_024) * 0.16)
    assert profile.summary_max_tokens == 1_024
    assert settings.model_configured is True
    plain = LocalSettings.from_env({})
    assert (plain.turn_time_budget_s, plain.max_steps, plain.max_tool_calls) == (None, None, None)
    limited = LocalSettings.from_env(
        {
            "HARNESS_TURN_TIME_BUDGET_S": "30",
            "HARNESS_MAX_STEPS": "10",
            "HARNESS_MAX_TOOL_CALLS": "20",
        }
    )
    assert (limited.turn_time_budget_s, limited.max_steps, limited.max_tool_calls) == (30.0, 10, 20)

def test_env_example_and_settings_keys_stay_in_sync() -> None:
    example = (REPO / ".env.example").read_text(encoding="utf-8")
    config = (REPO / "src" / "bookfriend" / "local" / "config.py").read_text(encoding="utf-8")
    example_keys = re.findall(r"^(HARNESS_[A-Z0-9_]+)=", example, re.M)
    assert len(example_keys) == len(set(example_keys)), "duplicate keys in .env.example"
    config_keys = set(re.findall(r'"(HARNESS_[A-Z0-9_]+)"', config))
    source_keys: set[str] = set()
    for path in (REPO / "src" / "bookfriend").rglob("*.py"):
        source_keys |= set(
            re.findall(r'"(HARNESS_[A-Z0-9_]+)"', path.read_text(encoding="utf-8"))
        )
    # Route fields are built from a shared prefix + suffix, so allow the generated families.
    suffixes = {
        "PROVIDER",
        "MODEL",
        "BASE_URL",
        "API_KEY",
        "PROTOCOL",
        "CONTEXT_WINDOW",
        "MAX_OUTPUT_TOKENS",
        "REQUEST_TIMEOUT_S",
        "STREAM_IDLE_TIMEOUT_S",
        "MAX_RETRIES",
        "TIMEOUT_MAX_RETRIES",
        "HEADERS",
    }
    generated = (
        {f"HARNESS_{s}" for s in suffixes}
        | {f"HARNESS_FALLBACK_{s}" for s in suffixes}
        | {f"HARNESS_THIRD_{s}" for s in suffixes}
    )
    example_set = set(example_keys)
    stale = config_keys - {"HARNESS_FALLBACK_", "HARNESS_THIRD_"} - example_set
    unknown = example_set - source_keys - generated
    assert not stale, f"config keys missing from .env.example: {sorted(stale)}"
    assert not unknown, f".env.example keys not referenced by any source/config: {sorted(unknown)}"
    for key in ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "MIMO_API_KEY", "MIMO_BASE_URL", "TOKENHUB_API_KEY", "TOKENHUB_BASE_URL"):
        assert key in config, f"provider fallback env {key} missing from config"


def test_three_configured_routes_are_selectable_and_kept_in_fallback_order() -> None:
    settings = LocalSettings.from_env(
        {
            "HARNESS_PROVIDER": "hy4",
            "HARNESS_API_KEY": "hy4-key",
            "HARNESS_MODEL": "hy4-flash",
            "HARNESS_BASE_URL": "https://tokenhub.tencentmaas.com/v1",
            "HARNESS_CONTEXT_WINDOW": "1048576",
            "HARNESS_MAX_OUTPUT_TOKENS": "65536",
            "HARNESS_FALLBACK_PROVIDER": "deepseek",
            "HARNESS_FALLBACK_API_KEY": "ds-key",
            "HARNESS_FALLBACK_MODEL": "deepseek-flash",
            "HARNESS_FALLBACK_BASE_URL": "https://api.deepseek.com",
            "HARNESS_FALLBACK_CONTEXT_WINDOW": "1048576",
            "HARNESS_FALLBACK_MAX_OUTPUT_TOKENS": "65536",
            "HARNESS_THIRD_PROVIDER": "mimo",
            "HARNESS_THIRD_API_KEY": "mimo-key",
            "HARNESS_THIRD_MODEL": "mimo-v2.6-flash",
            "HARNESS_THIRD_BASE_URL": "https://token-plan-cn.xiaomimimo.com/v1",
            "HARNESS_THIRD_CONTEXT_WINDOW": "1048576",
            "HARNESS_THIRD_MAX_OUTPUT_TOKENS": "65536",
        }
    )
    endpoints = settings.configured_endpoints()
    assert [(item.provider, item.model) for item in endpoints] == [
        ("hy4", "hy4-flash"),
        ("deepseek", "deepseek-flash"),
        ("mimo", "mimo-v2.6-flash"),
    ]
    assert settings.third is not None and settings.third.api_key == "mimo-key"
    with pytest.raises(ValueError, match="HARNESS_THIRD_.*partially configured"):
        LocalSettings.from_env(
            {
                **_profile_env(),
                "HARNESS_THIRD_PROVIDER": "mimo",
                "HARNESS_THIRD_MODEL": "mimo-v2.6-flash",
            }
        )


def test_hy4_provider_defaults_env_fallbacks_and_anthropic_auth() -> None:
    from bookfriend.local.config import ModelEndpoint
    from bookfriend.local.runtime_support import _build_adapter

    for provider in ("hy4", "hunyuan", "tokenhub"):
        settings = LocalSettings.from_env(
            {
                "HARNESS_PROVIDER": provider,
                "TOKENHUB_API_KEY": "tokenhub-key",
                "HARNESS_CONTEXT_WINDOW": "1048576",
                "HARNESS_MAX_OUTPUT_TOKENS": "65536",
            }
        )
        assert settings.primary.provider == provider
        assert settings.primary.model == "hy4-flash"
        assert settings.primary.base_url == "https://tokenhub.tencentmaas.com/v1"
        assert settings.primary.api_key == "tokenhub-key"
        assert settings.primary.protocol == "chat_completions"
        assert settings.primary.capabilities_configured is True
    explicit = LocalSettings.from_env(
        {
            "HARNESS_PROVIDER": "hy4",
            "TOKENHUB_API_KEY": "fallback-key",
            "HARNESS_API_KEY": "explicit-key",
            "HARNESS_BASE_URL": "https://tokenhub-intl.tencentmaas.com/v1",
            "HARNESS_CONTEXT_WINDOW": "1048576",
            "HARNESS_MAX_OUTPUT_TOKENS": "65536",
        }
    )
    assert explicit.primary.api_key == "explicit-key"
    assert explicit.primary.base_url == "https://tokenhub-intl.tencentmaas.com/v1"
    endpoint = ModelEndpoint(
        provider="hy4",
        model="hy4-flash",
        protocol="anthropic_messages",
        base_url="https://tokenhub.tencentmaas.com/v1",
        api_key="tokenhub-key",
        context_window=1048576,
        max_output_tokens=65536,
    )
    adapter, route_id, _retry = _build_adapter(endpoint)
    assert route_id == "hy4-messages"
    assert adapter.config.auth_style == "x-api-key"
    assert adapter._headers()["x-api-key"] == "tokenhub-key"

def test_instructions_fail_fast_discovery_and_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "one.md").write_text("rule one", encoding="utf-8")
    (tmp_path / "two.md").write_text("rule two", encoding="utf-8")
    settings = LocalSettings.from_env(
        _profile_env(HARNESS_INSTRUCTIONS_FILES="one.md;two.md")
    )
    assert settings.instructions_loaded == ("one.md", "two.md")
    assert "rule one" in settings.instructions and "rule two" in settings.instructions
    with pytest.raises(ValueError, match="not found"):
        LocalSettings.from_env(_profile_env(HARNESS_INSTRUCTIONS_FILES="missing.md"))
    (tmp_path / "large.md").write_text("x" * 100, encoding="utf-8")
    with pytest.raises(ValueError, match="exceed"):
        LocalSettings.from_env(
            _profile_env(
                HARNESS_INSTRUCTIONS_FILES="large.md",
                HARNESS_INSTRUCTIONS_MAX_BYTES="10",
            )
        )
    (tmp_path / "bad.md").write_bytes(b"\xff\xfe")
    with pytest.raises(ValueError, match="UTF-8"):
        LocalSettings.from_env(_profile_env(HARNESS_INSTRUCTIONS_FILES="bad.md"))
    assert parse_instruction_files("") == (("AGENTS.md",), True)
    assert DEFAULT_INSTRUCTIONS_MAX_BYTES == 64 * 1024
    loaded = load_instructions([str(tmp_path / "one.md"), str(tmp_path / "two.md")], max_bytes=16)
    assert len(loaded.files) == 2
    with pytest.raises(ValueError, match="exceed"):
        load_instructions([str(tmp_path / "one.md"), str(tmp_path / "two.md")], max_bytes=15)
