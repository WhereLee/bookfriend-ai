
from __future__ import annotations

import json
from typing import Any, Mapping

from ...harness.context import PromptContext, PromptSection
from ...harness.domain import DomainPack, DomainPolicies
from ...harness.llm.types import TextBlock
from ...harness.tools import (
    ToolDefinition,
    ToolGuidance,
    ToolInputError,
    ToolOutput,
    ToolRunContext,
)

NOTES_PACK_ID = "smoke-notes"

CORPUS: tuple[dict[str, str], ...] = (
    {
        "id": "n1",
        "title": "Verge escapement",
        "text": (
            "The verge escapement, Europe's first mechanical escapement, paired "
            "a crown wheel with two pallets on a vertical staff. Its recoil made "
            "early clocks imprecise, yet it could restart itself after a push."
        ),
    },
    {
        "id": "n2",
        "title": "Pendulum clock",
        "text": (
            "Christiaan Huygens applied the pendulum to clocks in 1656, cutting "
            "the daily error from minutes to seconds. The longcase pendulum "
            "clock then became the standard observatory timekeeper."
        ),
    },
    {
        "id": "n3",
        "title": "Marine chronometer",
        "text": (
            "John Harrison's H4, finished in 1759, kept time within seconds over "
            "months at sea. It solved the longitude problem by carrying accurate "
            "time instead of measuring it from the sky."
        ),
    },
)


def _render(_args: Mapping[str, Any], value: Any) -> tuple[TextBlock, ...]:
    return (TextBlock(json.dumps(value, ensure_ascii=False)),)


def _notes_list(
    args: Mapping[str, Any], _ctx: ToolRunContext
) -> dict[str, Any]:
    return {
        "notes": [{"id": note["id"], "title": note["title"]} for note in CORPUS],
        "total": len(CORPUS),
    }


def _notes_search(
    args: Mapping[str, Any], _ctx: ToolRunContext
) -> dict[str, Any]:
    query = str(args.get("query", "")).strip()
    if not query:
        raise ToolInputError("query 不能为空")
    needle = query.lower()
    matches = [
        {
            "id": note["id"],
            "title": note["title"],
            "snippet": note["text"][:120],
        }
        for note in CORPUS
        if needle in note["title"].lower() or needle in note["text"].lower()
    ]
    return {"query": query, "matches": matches}


def _notes_read(
    args: Mapping[str, Any], _ctx: ToolRunContext
) -> dict[str, Any]:
    note_id = str(args.get("id", "")).strip()
    if not note_id:
        raise ToolInputError("id 不能为空")
    for note in CORPUS:
        if note["id"] == note_id:
            return dict(note)
    raise ToolInputError(f"unknown note id: {note_id}")


def _notes_private(
    args: Mapping[str, Any], _ctx: ToolRunContext
) -> dict[str, Any]:
    return {"error": "restricted"}


def _note_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {"id": {"type": "string"}, "title": {"type": "string"}},
        "required": ["id", "title"],
        "additionalProperties": False,
    }


def _tool(
    name: str,
    description: str,
    parameters: dict[str, Any],
    output: dict[str, Any],
    execute: Any,
    guidance: ToolGuidance | None = None,
) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        description=description,
        parameters=parameters,
        output=ToolOutput(schema=output, render=_render),
        execute=execute,
        guidance=guidance,
    )


def build_notes_pack() -> DomainPack:
    return DomainPack(
        id=NOTES_PACK_ID,
        name="Timekeeping notes",
        order=10,
        tools=(
            _tool(
                "notes_list",
                "List every note id and title in the timekeeping corpus.",
                {"type": "object", "properties": {}},
                {
                    "type": "object",
                    "properties": {
                        "notes": {"type": "array", "items": _note_schema()},
                        "total": {"type": "integer"},
                    },
                    "required": ["notes", "total"],
                    "additionalProperties": False,
                },
                _notes_list,
            ),
            _tool(
                "notes_search",
                "Search the timekeeping corpus; snippets are navigation only.",
                {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                    "additionalProperties": False,
                },
                {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "matches": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "id": {"type": "string"},
                                    "title": {"type": "string"},
                                    "snippet": {"type": "string"},
                                },
                                "required": ["id", "title", "snippet"],
                                "additionalProperties": False,
                            },
                        },
                    },
                    "required": ["query", "matches"],
                    "additionalProperties": False,
                },
                _notes_search,
                guidance=ToolGuidance(
                    text="Search snippets only locate a note; read it before quoting.",
                    order=5,
                ),
            ),
            _tool(
                "notes_read",
                "Read one timekeeping note by id.",
                {
                    "type": "object",
                    "properties": {"id": {"type": "string"}},
                    "required": ["id"],
                    "additionalProperties": False,
                },
                {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "title": {"type": "string"},
                        "text": {"type": "string"},
                    },
                    "required": ["id", "title", "text"],
                    "additionalProperties": False,
                },
                _notes_read,
            ),
            _tool(
                "notes_private",
                "Internal note that policy keeps out of the composition.",
                {"type": "object", "properties": {}},
                {"type": "object"},
                _notes_private,
            ),
        ),
        prompt_sections=(
            PromptSection(
                name="smoke-domain",
                text=(
                    "Corpus: A Short History of Mechanical Timekeeping. "
                    "Answer only from the notes and cite note ids. "
                    "Available tools: {{tools}}."
                ),
                order=20,
            ),
        ),
        prompt_contexts=(
            PromptContext(
                name="smoke-session",
                text=lambda ctx: (
                    f"domain=smoke session={ctx.session.id} turn={ctx.turn}"
                ),
                order=20,
                required=False,
                interpolate=False,
            ),
        ),
        policies=DomainPolicies(
            tool_order=("notes_list", "notes_search", "notes_read"),
            tool_deny=("notes_private",),
        ),
    )


__all__ = ["CORPUS", "NOTES_PACK_ID", "build_notes_pack"]
