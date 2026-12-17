from __future__ import annotations

import pytest

from bookfriend.harness.agent import AgentOptions
from bookfriend.harness.context import SystemPrompt, render_prompt
from bookfriend.harness.llm import ToolSchema
from bookfriend.harness.session import Session, SessionHeader

from v1_04_helpers import make_loop, text_script, user_text


def _session() -> Session:
    return Session(SessionHeader(id="assembly", created_at=0))


def _tools() -> tuple[ToolSchema, ...]:
    return (
        ToolSchema(name="b", description="B"),
        ToolSchema(name="a", description="A"),
    )


def test_sections_render_in_order_and_interpolate() -> None:
    prompt = SystemPrompt()
    prompt.section("late", "late {{turn}}", order=20)
    prompt.section("early", "early {{tools}}", order=10)
    assembly = prompt.assemble(
        session=_session(), turn=3, step=1, tools=_tools()
    )
    assert render_prompt(assembly) == "early a,b\n\nlate 3"


def test_undefined_variable_is_strict() -> None:
    prompt = SystemPrompt()
    prompt.section("broken", "value {{missing}}")
    with pytest.raises(ValueError, match="undefined prompt variable"):
        prompt.assemble(session=_session(), turn=1, step=1, tools=())


def test_complete_section_suppresses_others() -> None:
    prompt = SystemPrompt()
    prompt.section("base", "base text")
    prompt.section("only", "complete text", order=5, complete=True)
    assembly = prompt.assemble(session=_session(), turn=1, step=1, tools=())
    assert render_prompt(assembly) == "complete text"
    assert assembly.complete is True


def test_retired_section_is_dropped() -> None:
    prompt = SystemPrompt()
    prompt.section("base", "keep")
    prompt.section("gone", "drop", retire=True)
    assembly = prompt.assemble(session=_session(), turn=1, step=1, tools=())
    assert render_prompt(assembly) == "keep"


def test_tool_order_validation_and_ordering() -> None:
    prompt = SystemPrompt(default_text="hi")
    prompt.tool_order(["a", "b"])
    assembly = prompt.assemble(
        session=_session(), turn=1, step=1, tools=_tools()
    )
    assert tuple(tool.name for tool in assembly.tools) == ("a", "b")
    prompt.tool_order(["missing"])
    with pytest.raises(ValueError, match="unknown tools"):
        prompt.assemble(session=_session(), turn=1, step=1, tools=_tools())


def test_contexts_evaluate_and_suppress_non_required() -> None:
    prompt = SystemPrompt(default_text="hi")
    prompt.context("time", lambda _ctx: "now", order=2)
    prompt.context("needed", lambda _ctx: "required", order=1, required=True)
    assembly = prompt.assemble(session=_session(), turn=1, step=1, tools=())
    assert assembly.contexts == (("needed", "required"), ("time", "now"))
    suppressed = prompt.assemble(
        session=_session(), turn=1, step=1, tools=(), suppress=True
    )
    assert suppressed.contexts == (("needed", "required"),)


def test_context_channels_are_grouped_for_append_only_projection() -> None:
    prompt = SystemPrompt(default_text="hi")
    prompt.context("book", lambda _ctx: "book text", order=10, channel="book")
    prompt.context("turn", lambda _ctx: "turn text", order=20, channel="turn")
    assembly = prompt.assemble(session=_session(), turn=1, step=1, tools=())
    assert assembly.contexts == (("book", "book text"), ("turn", "turn text"))
    assert assembly.context_groups == (
        ("book", (("book", "book text"),)),
        ("turn", (("turn", "turn text"),)),
    )


def test_section_dispose_removes_registration() -> None:
    prompt = SystemPrompt()
    dispose = prompt.section("temp", "temp text")
    dispose()
    prompt.section("base", "base text")
    assembly = prompt.assemble(session=_session(), turn=1, step=1, tools=())
    assert render_prompt(assembly) == "base text"


def test_loop_uses_system_prompt_assembler_and_writes_admission() -> None:
    prompt = SystemPrompt(default_text="You are terse.")
    from v1_04_helpers import ScriptedAdapter

    adapter = ScriptedAdapter([text_script("done")])
    loop = make_loop(adapter, system_prompt=prompt)
    session = _session()
    agent = loop.create(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("hello"))
    agent.when_idle()
    system = [e for e in session.events if e.type == "system/message"]
    assert len(system) == 1
    assert system[0].data["message"]["source"]["kind"] == "system-prompt"
    assert system[0].data["message"]["source"]["sections"][0]["name"] == "base"
