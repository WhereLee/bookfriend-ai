from __future__ import annotations
import re
from pathlib import Path
import pytest
from bookfriend.harness.agent import AgentOptions
from bookfriend.harness.compaction import CompactSpec
from bookfriend.harness.llm.fallback import DEFAULT_FALLBACK_CODES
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
    generated = {f"HARNESS_{s}" for s in suffixes} | {f"HARNESS_FALLBACK_{s}" for s in suffixes}
    example_set = set(example_keys)
    stale = config_keys - {"HARNESS_FALLBACK_"} - example_set
    unknown = example_set - source_keys - generated
    assert not stale, f"config keys missing from .env.example: {sorted(stale)}"
    assert not unknown, f".env.example keys not referenced by any source/config: {sorted(unknown)}"
    for key in ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "MIMO_API_KEY", "MIMO_BASE_URL"):
        assert key in config, f"provider fallback env {key} missing from config"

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
