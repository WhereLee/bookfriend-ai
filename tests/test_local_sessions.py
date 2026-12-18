from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from bookfriend.harness.context import PromptContext
from bookfriend.harness.domain import DomainPack
from bookfriend.harness.llm import (
    LlmRuntime,
    RetryPolicy,
    Route,
    RoutePlan,
)
from bookfriend.local.config import LocalSettings, ModelEndpoint
from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.server import create_app

from test_local_tools import _wait_idle
from v1_04_helpers import ScriptedAdapter, text_script


def _runtime(
    tmp_path: Path,
    scripts: list[object],
    *,
    domains: tuple[DomainPack, ...] = (),
    **overrides,
) -> tuple[LocalRuntime, ScriptedAdapter]:
    adapter = ScriptedAdapter(
        scripts, policy=RetryPolicy(max_retries=0, timeout_max_retries=0)
    )
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    values = {
        "data_dir": tmp_path,
        "compact_enabled": False,
        "jobs_enabled": False,
        "subagents_enabled": False,
        "primary": ModelEndpoint(
            provider="p",
            model="m",
            base_url="http://test.invalid",
            api_key="test-key",
            context_window=200_000,
            max_output_tokens=1024,
            max_retries=0,
            timeout_max_retries=0,
        ),
    }
    values.update(overrides)
    runtime = LocalRuntime(
        LocalSettings(**values),
        llm=llm,
        route_plan=RoutePlan(routes=(Route("p", "m"),)),
        domains=domains,
    )
    return runtime, adapter


def test_corrupt_session_file_is_isolated_from_list_and_maps_to_422(
    tmp_path: Path,
) -> None:
    runtime, _adapter = _runtime(tmp_path, [])
    app = create_app(runtime)
    try:
        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            good = client.post("/api/sessions", json={"title": "good"}).json()
            sessions_dir = tmp_path / "sessions"
            (sessions_dir / "broken.jsonl").write_text(
                "{not valid json\n", encoding="utf-8"
            )
            (sessions_dir / "bad name.jsonl").write_text(
                "{}\n", encoding="utf-8"
            )
            listed = client.get("/api/sessions")
            assert listed.status_code == 200
            assert [item["id"] for item in listed.json()["sessions"]] == [
                good["id"]
            ]
            broken = client.get("/api/sessions/broken")
            assert broken.status_code == 422
            assert broken.json()["error"]["code"] == "SESSION_CORRUPT"
            created = client.post("/api/sessions", json={"title": "after"})
            assert created.status_code == 201
    finally:
        runtime.close()


def test_title_is_derived_from_first_human_message_and_ignores_context(
    tmp_path: Path,
) -> None:
    pack = DomainPack(
        id="context",
        prompt_contexts=(
            PromptContext(
                name="runtime-note",
                order=1,
                text="RUNTIME-ONLY CONTEXT",
            ),
        ),
    )
    runtime, _adapter = _runtime(
        tmp_path, [text_script("answer")], domains=(pack,)
    )
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "  What is the real question?  ")
        view = _wait_idle(runtime, session_id)
        assert view["title"] == "What is the real question?"
        user_texts = [
            block["text"]
            for message in view["messages"]
            if message.get("role") == "user"
            for block in message.get("content", [])
            if block.get("type") == "text"
        ]
        assert any("RUNTIME-ONLY CONTEXT" in text for text in user_texts)
        listed = runtime.list_sessions()
        assert listed[0]["title"] == "What is the real question?"
    finally:
        runtime.close()


def test_explicit_title_is_preserved_normalised_and_bounded(
    tmp_path: Path,
) -> None:
    runtime, _adapter = _runtime(tmp_path, [text_script("answer")])
    try:
        long_title = "Lighthouse " * 30
        created = runtime.create_session(long_title)
        assert created["title"].startswith("Lighthouse")
        assert len(created["title"]) <= 80
        assert created["title"].endswith("…")
        runtime.submit(created["id"], "different first message")
        view = _wait_idle(runtime, created["id"])
        assert view["title"] == created["title"]
        assert runtime.list_sessions()[0]["title"] == created["title"]
    finally:
        runtime.close()


def test_list_reflects_new_turns_and_titles(tmp_path: Path) -> None:
    runtime, _adapter = _runtime(tmp_path, [text_script("first answer")])
    try:
        session_id = runtime.create_session()["id"]
        assert runtime.list_sessions()[0]["title"] == "New chat"
        runtime.submit(session_id, "listed question")
        _wait_idle(runtime, session_id)
        listed = runtime.list_sessions()
        assert listed[0]["id"] == session_id
        assert listed[0]["title"] == "listed question"
        assert listed[0]["status"] == "idle"
        assert listed[0]["eventCount"] > 0
    finally:
        runtime.close()
