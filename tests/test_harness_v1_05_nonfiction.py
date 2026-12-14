from __future__ import annotations

import json

from bookfriend.harness.agent import AgentLoop, AgentOptions
from bookfriend.harness.compaction import (
    BasicCompactionEngine,
    CompactSpec,
    LlmSummarizer,
)
from bookfriend.harness.context import SystemPrompt
from bookfriend.harness.llm import LlmRuntime
from bookfriend.harness.meter import TokenMeter
from bookfriend.harness.session import Session, SessionHeader
from bookfriend.harness.tools import ToolRegistry

from v1_04_helpers import ScriptedAdapter, text_script, user_text


def _summary_text() -> str:
    return (
        "The user is drafting a short non-fiction piece about a harbor town. "
        "Keep the working title 'Tide Tables', the 1932 setting, and the "
        "decision to narrate through the lighthouse keeper."
    )


def test_long_session_compacts_and_continues_without_orphan_results() -> None:
    adapter = ScriptedAdapter(
        [
            text_script("draft one"),
            text_script(_summary_text()),
            text_script("continued after checkpoint"),
        ]
    )
    runtime = LlmRuntime()
    runtime.register_adapter(["p"], adapter)
    summarizer = LlmSummarizer(runtime, provider="p", model="m")
    spec = CompactSpec(
        context_window=200_000,
        threshold_ratio=0.9,
        retain_tokens=0,
        summary_max_tokens=512,
    )
    engine = BasicCompactionEngine(
        ask_model=summarizer,
        meter=TokenMeter(),
        spec=spec,
        provider="p",
        model="m",
    )
    loop = AgentLoop(
        llm=runtime,
        tool_registry=ToolRegistry(),
        system_prompt=SystemPrompt(default_text="You are a writing assistant."),
        compaction=engine,
    )
    session = Session(SessionHeader(id="nonfiction", created_at=0))
    handle = loop.create(session, AgentOptions("p", "m"))
    handle.agent.followup(
        user_text(
            "Working title: Tide Tables. Setting: a harbor town, 1932. "
            "Narrate through the lighthouse keeper. " + "context " * 600
        )
    )
    handle.agent.when_idle()
    result = handle.compact_now()
    assert result is not None
    assert session.derive_messages()[-1]["source"]["kind"] == "compact-checkpoint"
    assert any(e.type == "compaction/summary" for e in session.events)
    assert adapter.calls[1].purpose == "compaction"

    handle.agent.followup(user_text("Continue with the opening paragraph."))
    handle.agent.when_idle()
    endings = [e for e in session.events if e.type == "turn/end"]
    assert endings[-1].data["reason"]["kind"] == "completed"
    assert "continued after checkpoint" in json.dumps(
        session.derive_messages(), ensure_ascii=False
    )
    calls = [e for e in session.events if e.type == "tool/call"]
    results = [e for e in session.events if e.type == "tool/result"]
    assert len(calls) == len(results)
    handle.dispose()
