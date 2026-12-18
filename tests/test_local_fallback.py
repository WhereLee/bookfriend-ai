from __future__ import annotations

import time
from pathlib import Path

from bookfriend.harness.llm import (
    LlmRuntime,
    RetryPolicy,
    Route,
    RoutePlan,
)
from bookfriend.local.config import LocalSettings, ModelEndpoint
from bookfriend.local.runtime import LocalRuntime

from v1_04_helpers import ScriptedAdapter, error_script, text_script


def _settings(tmp_path: Path) -> LocalSettings:
    return LocalSettings(
        data_dir=tmp_path,
        compact_enabled=False,
        jobs_enabled=False,
        subagents_enabled=False,
        primary=ModelEndpoint(
            provider="p",
            model="m",
            base_url="http://primary.invalid",
            api_key="primary-key",
            context_window=8000,
            max_output_tokens=1024,
            max_retries=0,
            timeout_max_retries=0,
        ),
        fallback=ModelEndpoint(
            provider="q",
            model="m2",
            base_url="http://fallback.invalid",
            api_key="fallback-key",
            context_window=4000,
            max_output_tokens=512,
            max_retries=0,
            timeout_max_retries=0,
        ),
    )


def _runtime(
    tmp_path: Path,
    primary_scripts: list[object],
    fallback_scripts: list[object],
) -> tuple[LocalRuntime, ScriptedAdapter, ScriptedAdapter]:
    policy = RetryPolicy(max_retries=0, timeout_max_retries=0)
    primary = ScriptedAdapter(primary_scripts, policy=policy)
    fallback = ScriptedAdapter(fallback_scripts, policy=policy)
    llm = LlmRuntime()
    llm.register_adapter(["p"], primary)
    llm.register_adapter(["q"], fallback)
    runtime = LocalRuntime(
        _settings(tmp_path),
        llm=llm,
        route_plan=RoutePlan(
            routes=(
                Route("p", "m", retry_policy=policy),
                Route("q", "m2", retry_policy=policy),
            )
        ),
    )
    return runtime, primary, fallback


def _wait_for(runtime: LocalRuntime, session_id: str, predicate) -> dict:
    deadline = time.monotonic() + 5.0
    last: dict = {}
    while time.monotonic() < deadline:
        last = runtime.get_session(session_id)
        if predicate(last):
            return last
        time.sleep(0.01)
    raise AssertionError(f"timed out: {last}")


def test_local_runtime_uses_fallback_on_transient_error(tmp_path: Path) -> None:
    runtime, primary, fallback = _runtime(
        tmp_path,
        [error_script("SERVER", "primary down")],
        [text_script("fallback answer")],
    )
    try:
        profile = runtime.effective_profile
        assert profile is not None
        assert profile.context_window == 4000
        assert profile.max_output_tokens == 512
        assert runtime.context_window == 4000
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "hello")
        view = _wait_for(
            runtime,
            session_id,
            lambda item: item["status"] == "idle"
            and any(
                message.get("role") == "assistant"
                for message in item["messages"]
            ),
        )
        assert view["messages"][-1]["content"][0]["text"] == "fallback answer"
        assert len(primary.calls) == 1
        assert len(fallback.calls) == 1
        assert view["contextWindow"] == 4000
        assert view["compactSummaryMaxTokens"] == 512
    finally:
        runtime.close()


def test_local_runtime_does_not_fallback_on_terminal_auth_error(
    tmp_path: Path,
) -> None:
    runtime, primary, fallback = _runtime(
        tmp_path,
        [error_script("AUTH", "bad key")],
        [text_script("must not run")],
    )
    try:
        session_id = runtime.create_session()["id"]
        runtime.submit(session_id, "hello")
        view = _wait_for(
            runtime,
            session_id,
            lambda item: len(primary.calls) >= 1
            and item["status"] == "idle"
            and not item["busy"],
        )
        assert len(primary.calls) == 1
        assert fallback.calls == []
        assert not any(
            message.get("role") == "assistant" for message in view["messages"]
        )
    finally:
        runtime.close()
