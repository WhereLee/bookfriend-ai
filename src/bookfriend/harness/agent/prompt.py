
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Protocol, Sequence

from ..llm.types import ToolSchema
from ..session.session import Session


@dataclass(frozen=True)
class SystemUpdate:

    system_messages: tuple[dict, ...] = ()
    replace_seq: int | None = None


@dataclass(frozen=True)
class PromptAssembly:

    system_messages: tuple[dict, ...] = ()
    contexts: tuple[tuple[str, str], ...] = ()
    context_groups: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = ()
    sections: tuple[dict, ...] = ()
    tools: tuple[ToolSchema, ...] = ()
    complete: bool = False
    system_updates: Callable[[bool], SystemUpdate] | None = field(
        default=None, compare=False
    )


class PromptAssembler(Protocol):
    def assemble(
        self,
        *,
        session: Session,
        turn: int,
        step: int,
        tools: Sequence[ToolSchema],
        known_names: Sequence[str] | None = None,
    ) -> PromptAssembly: ...


@dataclass(frozen=True)
class StaticSystemPrompt:

    text: str = ""

    def assemble(
        self,
        *,
        session: Session,
        turn: int,
        step: int,
        tools: Sequence[ToolSchema],
        known_names: Sequence[str] | None = None,
    ) -> PromptAssembly:
        if not self.text:
            return PromptAssembly()
        return PromptAssembly(
            (
                {
                    "role": "system",
                    "content": [{"type": "text", "text": self.text}],
                },
            )
        )


__all__ = [
    "PromptAssembler",
    "PromptAssembly",
    "StaticSystemPrompt",
    "SystemUpdate",
]
