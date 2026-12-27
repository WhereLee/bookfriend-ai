from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from bookfriend.harness.llm import LlmRuntime, RetryPolicy, Route, RoutePlan
from bookfriend.local.config import LocalSettings
from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.server import create_app
from support.local import wait_view
from support.scripted import ScriptedAdapter, text_script

BASE = "http://127.0.0.1:8000"
REPO = Path(__file__).resolve().parents[2]


def _env_example_values(key: str) -> list[str]:
    values: list[str] = []
    for raw in (REPO / ".env.example").read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if name.strip() != key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        values.append(value)
    return values


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = {
        "HARNESS_DATA_DIR": str(tmp_path / "data"),
        "HARNESS_PROVIDER": "p",
        "HARNESS_MODEL": "m",
        "HARNESS_BASE_URL": "http://test.invalid",
        "HARNESS_API_KEY": "key",
        "HARNESS_CONTEXT_WINDOW": "200000",
        "HARNESS_MAX_OUTPUT_TOKENS": "1024",
        "HARNESS_COMPACT_ENABLED": "off",
        "HARNESS_JOBS_ENABLED": "off",
        "HARNESS_SUBAGENTS_ENABLED": "off",
    }
    env.update(extra)
    return env


def _runtime(settings: LocalSettings) -> tuple[LocalRuntime, ScriptedAdapter]:
    adapter = ScriptedAdapter(
        [text_script("ok")], policy=RetryPolicy(max_retries=0, timeout_max_retries=0)
    )
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    runtime = LocalRuntime(
        settings, llm=llm, route_plan=RoutePlan(routes=(Route("p", "m"),))
    )
    return runtime, adapter


def _run_once(client: TestClient, runtime: LocalRuntime) -> None:
    created = client.post("/api/sessions", json={})
    assert created.status_code == 201
    session_id = created.json()["id"]
    sent = client.post(
        f"/api/sessions/{session_id}/messages", json={"text": "你好"}
    )
    assert sent.status_code == 202
    wait_view(
        runtime,
        session_id,
        lambda view: view["status"] == "idle"
        and any(
            message.get("role") == "assistant" for message in view["messages"]
        ),
    )


def _prompt_text(options: object) -> str:
    parts = [getattr(options, "system", None) or ""]
    for message in getattr(options, "messages", ()):
        for block in getattr(message, "content", ()):
            text = getattr(block, "text", None)
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts)


def test_health_exposes_metadata_and_explicit_instructions_reach_prompt(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    instructions = tmp_path / "reader-note.md"
    marker = "ACME-INSTRUCTION-MARKER-741"
    dev_marker = "ACME-AUTO-DISCOVERED-DEV-MARKER-193"
    instructions.write_text(f"产品运行指令：{marker}\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(f"开发指南：{dev_marker}\n", encoding="utf-8")
    settings = LocalSettings.from_env(
        _env(tmp_path, HARNESS_INSTRUCTIONS_FILES=str(instructions))
    )
    runtime, adapter = _runtime(settings)
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            response = client.get("/api/health")
            assert response.status_code == 200
            info = response.json()["instructions"]
            assert info["files"] == ["reader-note.md"]
            assert info["chars"] > len(marker)
            assert info["maxBytes"] == 65536
            assert marker not in response.text
            _run_once(client, runtime)
        assert len(adapter.calls) == 1
        assert marker in _prompt_text(adapter.calls[0])
        assert dev_marker not in _prompt_text(adapter.calls[0])
    finally:
        runtime.close()


def test_instructions_off_disables_loading_and_auto_discovers_agents_md(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    marker = "ACME-AGENTS-MARKER-852"
    (tmp_path / "AGENTS.md").write_text(f"运行期约定：{marker}\n", encoding="utf-8")

    off_settings = LocalSettings.from_env(
        _env(tmp_path, HARNESS_INSTRUCTIONS_FILES="off")
    )
    off_runtime, off_adapter = _runtime(off_settings)
    try:
        with TestClient(create_app(off_runtime), base_url=BASE) as client:
            info = client.get("/api/health").json()["instructions"]
            assert info["files"] == []
            assert info["chars"] == 0
            _run_once(client, off_runtime)
        assert marker not in _prompt_text(off_adapter.calls[0])
    finally:
        off_runtime.close()

    auto_settings = LocalSettings.from_env(_env(tmp_path))
    auto_runtime, auto_adapter = _runtime(auto_settings)
    try:
        with TestClient(create_app(auto_runtime), base_url=BASE) as client:
            info = client.get("/api/health").json()["instructions"]
            assert info["files"] == ["AGENTS.md"]
            assert info["chars"] > len(marker)
            _run_once(client, auto_runtime)
        assert marker in _prompt_text(auto_adapter.calls[0])
    finally:
        auto_runtime.close()


def test_repo_env_example_sets_instructions_files_off() -> None:
    """仓库配置契约：.env.example 必须显式 off，不能留空触发开发 AGENTS.md 自动加载。"""
    values = _env_example_values("HARNESS_INSTRUCTIONS_FILES")
    assert len(values) == 1
    assert values[0] == "off"


def test_repo_env_example_config_disables_agents_md_for_runtime(
    tmp_path: Path, monkeypatch
) -> None:
    values = _env_example_values("HARNESS_INSTRUCTIONS_FILES")
    assert len(values) == 1
    configured = values[0]
    monkeypatch.chdir(tmp_path)
    marker = "ACME-DEV-AGENTS-NOT-FOR-RUNTIME-963"
    (tmp_path / "AGENTS.md").write_text(f"开发指南：{marker}\n", encoding="utf-8")

    settings = LocalSettings.from_env(
        _env(tmp_path, HARNESS_INSTRUCTIONS_FILES=configured)
    )
    assert settings.instructions == ""
    assert settings.instructions_files == ()
    runtime, adapter = _runtime(settings)
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            response = client.get("/api/health")
            assert response.status_code == 200
            info = response.json()["instructions"]
            assert info["files"] == []
            assert info["chars"] == 0
            assert marker not in response.text
            _run_once(client, runtime)
        assert len(adapter.calls) == 1
        assert marker not in _prompt_text(adapter.calls[0])
    finally:
        runtime.close()


def test_repo_gitignore_excludes_local_env_but_keeps_example() -> None:
    lines = [
        line.strip()
        for line in (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
    ]
    assert ".env" in lines
    assert "!.env.example" in lines
