from __future__ import annotations

import json
from pathlib import Path

from bookfriend.harness.agent import AgentOptions, new_user_message
from bookfriend.harness.tools import ToolRegistry

from v1_03_helpers import make_tool
from v1_04_helpers import ScriptedAdapter, make_loop, make_session, text_script, tool_script


def _corpus() -> dict:
    path = Path(__file__).parent / "fixtures" / "nonfiction_smoke.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _registry(corpus: dict) -> ToolRegistry:
    registry = ToolRegistry()
    paragraphs = corpus["paragraphs"]

    def lookup(args, _ctx):
        term = str(args.get("term", "")).lower()
        return {
            "matches": [
                {"id": item["id"], "text": item["text"]}
                for item in paragraphs
                if term in item["text"].lower()
            ]
        }

    def read_note(args, _ctx):
        note_id = str(args.get("id", ""))
        for item in paragraphs:
            if item["id"] == note_id:
                return item
        return {"id": note_id, "text": ""}

    registry.register(
        make_tool(
            "lookup",
            lookup,
            parameters={
                "type": "object",
                "properties": {"term": {"type": "string"}},
                "required": ["term"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {"matches": {"type": "array"}},
                "required": ["matches"],
                "additionalProperties": False,
            },
        )
    )
    registry.register(
        make_tool(
            "read_note",
            read_note,
            parameters={
                "type": "object",
                "properties": {"id": {"type": "string"}},
                "required": ["id"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "text": {"type": "string"},
                },
                "required": ["id", "text"],
                "additionalProperties": False,
            },
        )
    )
    return registry


def test_nonfiction_smoke_multi_step_question() -> None:
    corpus = _corpus()
    adapter = ScriptedAdapter(
        [
            tool_script("c1", "lookup", '{"term":"engine"}'),
            tool_script("c2", "read_note", '{"id":"p2"}'),
            text_script(
                "Ada Lovelace described symbolic manipulation and wrote the first "
                "published algorithm for the Analytical Engine."
            ),
        ]
    )
    session = make_session("nonfiction")
    agent = make_loop(adapter, registry=_registry(corpus)).create(
        session, AgentOptions("p", "m")
    ).agent

    agent.followup(
        new_user_message(
            "What did Ada Lovelace contribute to the Analytical Engine?"
        )
    )
    agent.when_idle()

    types = [event.type for event in session.events]
    assert types.count("step/start") == 3
    assert types.count("tool/call") == 2
    assert types.count("tool/result") == 2
    assert session.events[-1].data["reason"] == {"kind": "completed"}
    final = [
        event for event in session.events if event.type == "assistant/message"
    ][-1]
    assert "Ada Lovelace" in final.data["message"]["content"][0]["text"]
