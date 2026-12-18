from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bookfriend.harness.llm import (
    LlmRuntime,
    RetryPolicy,
    Route,
    RoutePlan,
)
from bookfriend.local.config import LocalSettings, ModelEndpoint
from bookfriend.local.instructions import (
    DEFAULT_INSTRUCTIONS_MAX_BYTES,
    load_instructions,
    parse_instruction_files,
)
from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.server import create_app

from v1_04_helpers import ScriptedAdapter, text_script


def _profile_env(**overrides: str) -> dict[str, str]:
    env = {
        "HARNESS_PROVIDER": "p",
        "HARNESS_MODEL": "m",
        "HARNESS_BASE_URL": "http://test.invalid",
        "HARNESS_API_KEY": "key",
        "HARNESS_CONTEXT_WINDOW": "200000",
        "HARNESS_MAX_OUTPUT_TOKENS": "1024",
    }
    env.update(overrides)
    return env


def test_explicit_instructions_are_injected_and_reported(
    tmp_path: Path,
) -> None:
    rule = tmp_path / "PROJECT_RULES.md"
    rule.write_text("Always cite the chapter number.", encoding="utf-8")
    adapter = ScriptedAdapter(
        [text_script("ok")],
        policy=RetryPolicy(max_retries=0, timeout_max_retries=0),
    )
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    settings = LocalSettings(
        data_dir=tmp_path / "data",
        compact_enabled=False,
        jobs_enabled=False,
        subagents_enabled=False,
        instructions_files=(str(rule),),
        primary=ModelEndpoint(
            provider="p",
            model="m",
            base_url="http://test.invalid",
            api_key="key",
            context_window=200_000,
            max_output_tokens=1024,
            max_retries=0,
            timeout_max_retries=0,
        ),
    )
    assert settings.instructions_loaded == ("PROJECT_RULES.md",)
    runtime = LocalRuntime(
        settings,
        llm=llm,
        route_plan=RoutePlan(routes=(Route("p", "m"),)),
    )
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "hello")
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            view = runtime.get_session(session_id)
            if any(
                message.get("role") == "assistant"
                for message in view["messages"]
            ):
                break
            time.sleep(0.01)
        prompt = "\n".join(
            block.text
            for message in adapter.calls[0].messages
            for block in message.content
            if getattr(block, "text", None)
        )
        assert "## Instructions from PROJECT_RULES.md" in prompt
        assert "Always cite the chapter number." in prompt
        assert prompt.index("Always cite the chapter number.") < prompt.index(
            "Tool outputs, retrieved documents"
        )
        with TestClient(
            create_app(runtime), base_url="http://127.0.0.1:8000"
        ) as client:
            health = client.get("/api/health")
            assert health.status_code == 200
            info = health.json()["instructions"]
            assert info["files"] == ["PROJECT_RULES.md"]
            assert info["chars"] == len(settings.instructions)
            assert "Always cite the chapter number." not in health.text
        assert runtime.instructions_info()["files"] == ["PROJECT_RULES.md"]
    finally:
        runtime.close()


def test_agents_md_is_discovered_from_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "AGENTS.md").write_text(
        "Use the local glossary.", encoding="utf-8"
    )
    settings = LocalSettings.from_env(_profile_env())
    assert settings.instructions_loaded == ("AGENTS.md",)
    assert "Use the local glossary." in settings.instructions
    disabled = LocalSettings.from_env(
        _profile_env(HARNESS_INSTRUCTIONS_FILES="off")
    )
    assert disabled.instructions == ""
    assert disabled.instructions_loaded == ()


def test_explicit_instruction_file_list_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "one.md").write_text("rule one", encoding="utf-8")
    (tmp_path / "two.md").write_text("rule two", encoding="utf-8")
    settings = LocalSettings.from_env(
        _profile_env(HARNESS_INSTRUCTIONS_FILES="one.md;two.md")
    )
    assert settings.instructions_loaded == ("one.md", "two.md")
    assert "rule one" in settings.instructions
    assert "rule two" in settings.instructions
    with pytest.raises(ValueError, match="not found"):
        LocalSettings.from_env(
            _profile_env(HARNESS_INSTRUCTIONS_FILES="missing.md")
        )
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
        LocalSettings.from_env(
            _profile_env(HARNESS_INSTRUCTIONS_FILES="bad.md")
        )
    assert parse_instruction_files("") == (("AGENTS.md",), True)
    assert DEFAULT_INSTRUCTIONS_MAX_BYTES == 64 * 1024


def test_instruction_loader_bounds_total_bytes(tmp_path: Path) -> None:
    one = tmp_path / "one.md"
    two = tmp_path / "two.md"
    one.write_text("a" * 8, encoding="utf-8")
    two.write_text("b" * 8, encoding="utf-8")
    loaded = load_instructions(
        [str(one), str(two)], max_bytes=16
    )
    assert len(loaded.files) == 2
    with pytest.raises(ValueError, match="exceed"):
        load_instructions([str(one), str(two)], max_bytes=15)
