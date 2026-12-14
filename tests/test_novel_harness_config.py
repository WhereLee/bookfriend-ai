from __future__ import annotations

from pathlib import Path

import pytest

from novel_harness.config import (
    PROJECT_ROOT,
    _dotenv_value,
    _resolve_project_root,
    get_provider_config,
    load_env,
)


def test_project_root_is_resolved_from_a_marker_not_a_fixed_depth(
    tmp_path: Path,
) -> None:
    checkout = tmp_path / "checkout"
    module = checkout / "src" / "novel_harness" / "config.py"
    module.parent.mkdir(parents=True)
    module.write_text("", encoding="utf-8")
    (checkout / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    assert _resolve_project_root(module) == checkout.resolve()


def test_installed_layout_does_not_climb_to_a_bogus_grandparent(
    tmp_path: Path,
) -> None:
    site_packages = tmp_path / "venv" / "Lib" / "site-packages"
    module = site_packages / "novel_harness" / "config.py"
    module.parent.mkdir(parents=True)
    module.write_text("", encoding="utf-8")
    assert _resolve_project_root(module) == site_packages.resolve()
    assert PROJECT_ROOT.is_dir()


def test_dotenv_value_only_strips_a_matching_quote_pair() -> None:
    assert _dotenv_value(' "hello world" ') == "hello world"
    assert _dotenv_value("'single'") == "single"
    assert _dotenv_value('"abc\'') == "\"abc'"
    assert _dotenv_value('trailing"') == 'trailing"'
    assert _dotenv_value('""inner""') == '"inner"'
    assert _dotenv_value(r'"keep\"quote"') == 'keep"quote'


def test_load_env_reads_quoted_dotenv_values_without_truncation(
    tmp_path: Path, monkeypatch
) -> None:
    key = "BOOKFRIEND_TEST_QUOTED_VALUE"
    monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(
        f'{key}="value with spaces"\n', encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    load_env()
    import os

    assert os.environ[key] == "value with spaces"


def test_invalid_env_numbers_raise_explicit_errors(monkeypatch) -> None:
    monkeypatch.setenv("MIMO_MAX_RETRIES", "many")
    with pytest.raises(ValueError, match="MIMO_MAX_RETRIES"):
        get_provider_config("mimo")

    monkeypatch.setenv("MIMO_MAX_RETRIES", "10")
    monkeypatch.setenv("MIMO_TIMEOUT", "fast")
    with pytest.raises(ValueError, match="MIMO_TIMEOUT"):
        get_provider_config("mimo")

    monkeypatch.setenv("DEEPSEEK_MAX_OUTPUT_TOKENS", "12.5")
    with pytest.raises(ValueError, match="DEEPSEEK_MAX_OUTPUT_TOKENS"):
        get_provider_config("deepseek")

    monkeypatch.setenv("MIMO_TIMEOUT", "10")
    monkeypatch.setenv("MIMO_STREAM_TIMEOUT", "slow")
    with pytest.raises(ValueError, match="MIMO_STREAM_TIMEOUT"):
        get_provider_config("mimo")


def test_valid_env_numbers_are_parsed(monkeypatch) -> None:
    monkeypatch.setenv("MIMO_TIMEOUT", "12.5")
    monkeypatch.setenv("MIMO_MAX_RETRIES", "3")
    monkeypatch.setenv("MIMO_MAX_OUTPUT_TOKENS", "4000")
    config = get_provider_config("mimo")
    assert config.timeout == 12.5
    assert config.max_retries == 3
    assert config.max_output_tokens == 4000
