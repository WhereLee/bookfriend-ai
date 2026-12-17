
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..session.session import Session
from ..session.types import SessionEvent

if TYPE_CHECKING:
    from ..agent.prompt import PromptAssembly

CLEARED_TEXT = "<system-reminder>CLEARED</system-reminder>"


def escape_context_text(text: str) -> str:
    return text.replace("</system-reminder>", "&lt;/system-reminder&gt;")


def escape_section_name(name: str) -> str:

    return (
        name.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#x27;")
    )


def render_context_sections(
    contexts: tuple[tuple[str, str], ...],
) -> tuple[tuple[str, str], ...]:
    return tuple(
        (name, text)
        for name, text in contexts
        if text is not None and text.strip()
    )


def context_message(
    state: tuple[tuple[str, str], ...], *, channel: str = ""
) -> dict:
    body = "\n".join(
        f"<{escape_section_name(name)}>\n{escape_context_text(text)}\n</{escape_section_name(name)}>"
        for name, text in state
    )
    if body:
        text = f"<system-reminder>\n{body}\n</system-reminder>"
    else:
        text = CLEARED_TEXT
    source: dict = {
        "kind": "runtime-context",
        "form": "snapshot",
        "sections": [{"name": name, "text": text} for name, text in state],
    }
    if channel:
        source["channel"] = channel
    return {
        "role": "user",
        "content": [{"type": "text", "text": text}],
        "source": source,
    }


def _source_state(
    event: SessionEvent, *, channel: str = ""
) -> tuple[tuple[str, str], ...] | None:
    if event.type != "user/message":
        return None
    message = event.data
    source = message.get("source")
    if not isinstance(source, dict) or source.get("kind") != "runtime-context":
        return None
    if str(source.get("channel") or "") != channel:
        return None
    sections = source.get("sections")
    if not isinstance(sections, list):
        return ()
    return tuple(
        (str(section.get("name") or ""), str(section.get("text") or ""))
        for section in sections
        if isinstance(section, dict)
    )


@dataclass
class RuntimeContextProjection:

    session: Session
    channel: str = ""

    def __post_init__(self) -> None:
        self._seq: int | None = None
        self._sections: tuple[tuple[str, str], ...] = ()
        for seq in self.session.surface_nodes:
            event = self.session.event_at(seq)
            if event is None:
                continue
            state = _source_state(event, channel=self.channel)
            if state is not None:
                self._seq = seq
                self._sections = state
        self._known_seq = self.session.seq
        self._pending: tuple[tuple[str, str], ...] | None = None

    def catch_up(self) -> None:
        for event in self.session.events[self._known_seq:]:
            state = _source_state(event, channel=self.channel)
            if state is not None:
                if event.surface_op is not None and event.surface_op.op == "append":
                    self._seq = event.seq
                    self._sections = state
                continue
            if (
                event.surface_op is not None
                and self._seq is not None
                and self._seq in event.source_event_seqs
            ):
                self._seq = None
                self._sections = ()
        self._known_seq = self.session.seq

    def project(self, sections: tuple[tuple[str, str], ...]) -> dict | None:
        self.catch_up()
        if sections == self._sections or sections == self._pending:
            return None
        self._pending = sections
        return context_message(sections, channel=self.channel)

    def commit(self) -> None:
        if self._pending is not None:
            self._sections = self._pending
            self._pending = None
        self.catch_up()

    @property
    def retained(self) -> tuple[int | None, tuple[tuple[str, str], ...]]:
        self.catch_up()
        return self._seq, self._sections


def refresh_context(
    assembly: "PromptAssembly",
    projection: RuntimeContextProjection,
) -> dict | None:
    return projection.project(render_context_sections(assembly.contexts))


__all__ = [
    "CLEARED_TEXT",
    "RuntimeContextProjection",
    "context_message",
    "escape_context_text",
    "refresh_context",
    "render_context_sections",
]
