
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from ..agent.prompt import PromptAssembly, SystemUpdate
from ..llm.types import ToolSchema
from ..session.session import Session
from .admission import assemble_system_admission, read_admission

AGENT_INSTRUCTIONS = "agent-instructions"
TIME_CONTEXT = "time-context"
SESSION_REFERENCE = "session-reference"

_VAR_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}")


@dataclass(frozen=True)
class PromptSection:
    name: str
    text: str
    order: int = 0
    complete: bool = False
    replacement: str | None = None
    retire: bool = False
    interpolate: bool = True


@dataclass(frozen=True)
class AssembleContext:
    session: Session
    turn: int
    step: int
    tools: Sequence[ToolSchema]
    variables: dict[str, str]


@dataclass(frozen=True)
class PromptContext:
    name: str
    order: int
    text: str | Callable[[AssembleContext], str]
    required: bool = False
    interpolate: bool = True
    channel: str = ""


@dataclass
class SystemPrompt:

    default_text: str = ""
    _sections: list[tuple[int, PromptSection]] = field(default_factory=list)
    _contexts: list[tuple[int, PromptContext]] = field(default_factory=list)
    _tool_order: list[str] | None = field(default_factory=list)
    _counter: int = 0

    def section(
        self,
        name: str,
        text: str = "",
        *,
        order: int = 0,
        complete: bool = False,
        replacement: str | None = None,
        retire: bool = False,
        interpolate: bool = True,
    ) -> Callable[[], None]:
        if not name:
            raise ValueError("section name must not be empty")
        if not isinstance(order, int) or isinstance(order, bool):
            raise TypeError("section order must be an integer")
        section = PromptSection(
            name=name,
            text=text,
            order=order,
            complete=complete,
            replacement=replacement,
            retire=retire,
            interpolate=interpolate,
        )
        self._counter += 1
        key = self._counter
        self._sections.append((key, section))
        active = True

        def dispose() -> None:
            nonlocal active
            if not active:
                return
            active = False
            self._sections = [
                (item_key, item)
                for item_key, item in self._sections
                if item_key != key
            ]

        return dispose

    def context(
        self,
        name: str,
        text: str | Callable[[AssembleContext], str],
        *,
        order: int = 0,
        required: bool = False,
        interpolate: bool = True,
        channel: str = "",
    ) -> Callable[[], None]:
        if not name:
            raise ValueError("context name must not be empty")
        context = PromptContext(
            name=name,
            order=order,
            text=text,
            required=required,
            interpolate=interpolate,
            channel=channel,
        )
        self._counter += 1
        key = self._counter
        self._contexts.append((key, context))
        active = True

        def dispose() -> None:
            nonlocal active
            if not active:
                return
            active = False
            self._contexts = [
                (item_key, item)
                for item_key, item in self._contexts
                if item_key != key
            ]

        return dispose

    def tool_order(self, names: Sequence[str]) -> Callable[[], None]:
        ordered = [str(name) for name in names]
        seen: set[str] = set()
        for name in ordered:
            if not name:
                raise ValueError("toolOrder names must be non-empty strings")
            if name in seen:
                raise ValueError(f'toolOrder lists "{name}" more than once')
            seen.add(name)
        previous = self._tool_order
        self._tool_order = ordered
        active = True

        def dispose() -> None:
            nonlocal active
            if not active:
                return
            active = False
            self._tool_order = previous

        return dispose

    def section_names(self) -> tuple[str, ...]:
        return tuple(section.name for section in self._registered_sections())

    def context_names(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(context.name for _key, context in self._contexts)
        )

    def _registered_sections(self) -> list[PromptSection]:
        latest: dict[str, tuple[int, PromptSection]] = {}
        for key, section in self._sections:
            latest[section.name] = (key, section)
        if self.default_text and "base" not in latest:
            latest["base"] = (-1_000_000, PromptSection("base", self.default_text))
        ordered = sorted(latest.values(), key=lambda item: (item[1].order, item[0]))
        return [section for _key, section in ordered]

    def _ordered_tools(
        self,
        tools: Sequence[ToolSchema],
        known_names: Sequence[str] | None = None,
    ) -> tuple[ToolSchema, ...]:
        if not self._tool_order:
            return tuple(sorted(tools, key=lambda tool: tool.name))
        by_name = {tool.name: tool for tool in tools}
        known = set(by_name)
        if known_names is not None:
            known.update(known_names)
        missing = [name for name in self._tool_order if name not in known]
        if missing:
            raise ValueError(
                "toolOrder names unknown tools: " + ", ".join(missing)
            )
        ordered = [
            by_name[name] for name in self._tool_order if name in by_name
        ]
        used = set(self._tool_order)
        ordered.extend(
            sorted(
                (tool for tool in tools if tool.name not in used),
                key=lambda tool: tool.name,
            )
        )
        return tuple(ordered)

    @staticmethod
    def _interpolate(text: str, variables: dict[str, str]) -> str:
        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in variables:
                raise ValueError(f"undefined prompt variable: {name!r}")
            return variables[name]

        return _VAR_PATTERN.sub(replace, text)

    def assemble(
        self,
        *,
        session: Session,
        turn: int,
        step: int,
        tools: Sequence[ToolSchema],
        variables: dict[str, str] | None = None,
        suppress: bool = False,
        known_names: Sequence[str] | None = None,
    ) -> PromptAssembly:
        ordered_tools = self._ordered_tools(tools, known_names)
        values = {
            "sessionId": session.id,
            "turn": str(turn),
            "step": str(step),
            "tools": ",".join(tool.name for tool in ordered_tools),
        }
        if variables:
            values.update({str(key): str(value) for key, value in variables.items()})

        raw_sections = self._registered_sections()
        complete_sections = [section for section in raw_sections if section.complete]
        if len(complete_sections) > 1:
            raise ValueError("only one prompt section may set complete=True")
        if complete_sections:
            raw_sections = complete_sections
        rendered_sections: list[dict[str, Any]] = []
        for section in raw_sections:
            if section.retire:
                continue
            text = section.text
            if section.interpolate:
                text = self._interpolate(text, values)
            rendered_sections.append(
                {
                    "name": section.name,
                    "text": text.strip(),
                    "order": section.order,
                    "complete": section.complete,
                }
            )

        ctx = AssembleContext(session, turn, step, ordered_tools, values)
        contexts: list[tuple[str, str]] = []
        grouped: dict[str, list[tuple[str, str]]] = {}
        for _key, context in sorted(self._contexts, key=lambda item: (item[1].order, item[0])):
            if suppress and not context.required:
                continue
            text = context.text(ctx) if callable(context.text) else context.text
            if context.interpolate:
                text = self._interpolate(text, values)
            channel_items = grouped.setdefault(context.channel, [])
            if text.strip():
                item = (context.name, text.strip())
                contexts.append(item)
                channel_items.append(item)
        context_groups = tuple(
            (channel, tuple(items)) for channel, items in grouped.items()
        )

        def system_updates(retry: bool) -> SystemUpdate:
            current = read_admission(session)
            payloads, replace_seq = assemble_system_admission(
                current,
                rendered_sections,
                turn=turn,
                step=step,
                retry=retry,
            )
            return SystemUpdate(payloads, replace_seq)

        return PromptAssembly(
            system_messages=(),
            contexts=tuple(contexts),
            context_groups=context_groups,
            sections=tuple(rendered_sections),
            tools=ordered_tools,
            complete=any(section.complete for section in raw_sections),
            system_updates=system_updates,
        )


def render_prompt(assembly: PromptAssembly) -> str:

    parts = [
        str(section.get("text") or "").strip()
        for section in assembly.sections
        if not section.get("retire")
    ]
    return "\n\n".join(part for part in parts if part)


__all__ = [
    "AGENT_INSTRUCTIONS",
    "SESSION_REFERENCE",
    "TIME_CONTEXT",
    "AssembleContext",
    "PromptContext",
    "PromptSection",
    "SystemPrompt",
    "render_prompt",
]
