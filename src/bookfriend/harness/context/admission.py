
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from ..session.events import message_text
from ..session.session import Session
from ..session.types import SessionEvent, SurfaceOp


@dataclass
class AdmissionState:

    sections: dict[str, dict[str, Any]] = field(default_factory=dict)
    complete: bool = False
    head_seq: int | None = None
    needs_rebuild: bool = False


def _admission_source(event: SessionEvent) -> dict[str, Any] | None:
    if event.type != "system/message":
        return None
    message = event.data.get("message")
    if not isinstance(message, dict):
        return None
    source = message.get("source")
    if not isinstance(source, dict) or source.get("kind") != "system-prompt":
        return None
    return source


def read_admission(session: Session) -> AdmissionState:

    state = AdmissionState()
    last_admission_seq = -1
    last_summary_seq = -1
    for event in session.events:
        if event.type == "compaction/summary":
            last_summary_seq = event.seq
            continue
        source = _admission_source(event)
        if source is None:
            continue
        last_admission_seq = event.seq
        state.sections = {}
        if source.get("reset"):
            state.complete = False
        for section in source.get("sections") or ():
            if not isinstance(section, dict):
                continue
            name = str(section.get("name") or "")
            if not name:
                continue
            if section.get("state") == "retired":
                state.sections.pop(name, None)
                continue
            state.sections[name] = {
                "name": name,
                "state": "active",
                "contentIndex": str(section.get("contentIndex") or ""),
                "order": section.get("order"),
                "text": str(section.get("text") or ""),
            }
        if source.get("complete") is not None:
            state.complete = bool(source.get("complete"))
    state.needs_rebuild = last_summary_seq > last_admission_seq
    surface = set(session.surface_nodes)
    for seq in reversed(session.surface_nodes):
        event = session.event_at(seq)
        if event is None or seq not in surface:
            continue
        if _admission_source(event) is not None:
            state.head_seq = event.seq
            break
    return state


def _payload_for(
    sections: Iterable[dict[str, Any]],
    *,
    turn: int,
    step: int,
    complete: bool,
    reset: bool = False,
) -> dict[str, Any]:
    rendered: list[str] = []
    records: list[dict[str, Any]] = []
    for index, section in enumerate(sections):
        text = str(section.get("text") or "")
        if text.strip():
            rendered.append(text.strip())
        records.append(
            {
                "name": str(section.get("name") or ""),
                "state": "active",
                "contentIndex": str(index),
                "text": text,
                **(
                    {"order": int(section["order"])}
                    if section.get("order") is not None
                    else {}
                ),
            }
        )
    source: dict[str, Any] = {
        "kind": "system-prompt",
        "sections": records,
        "complete": bool(complete),
    }
    if reset:
        source["reset"] = True
    message = {
        "role": "system",
        "content": [{"type": "text", "text": "\n\n".join(rendered)}],
        "source": source,
    }
    return {"turn": turn, "step": step, "message": message}


def _same_state(state: AdmissionState, sections: list[dict[str, Any]]) -> bool:
    current = {
        name: {
            "contentIndex": str(entry.get("contentIndex") or ""),
            "order": entry.get("order"),
            "text": str(entry.get("text") or "").strip(),
        }
        for name, entry in state.sections.items()
    }
    incoming = {
        str(section.get("name") or ""): {
            "contentIndex": str(index),
            "order": section.get("order"),
            "text": str(section.get("text") or "").strip(),
        }
        for index, section in enumerate(sections)
        if section.get("name")
    }
    return current == incoming


def assemble_system_admission(
    state: AdmissionState,
    sections: list[dict[str, Any]],
    *,
    turn: int,
    step: int,
    retry: bool = False,
) -> tuple[tuple[dict[str, Any], ...], int | None]:

    complete = any(bool(section.get("complete")) for section in sections)
    active = [
        section
        for section in sections
        if not section.get("retire") and str(section.get("text") or "")
    ]
    if retry and not state.needs_rebuild:
        return (), None
    if retry and state.head_seq is None:
        return (), None
    unchanged = (
        state.head_seq is not None
        and not state.needs_rebuild
        and state.complete == complete
        and _same_state(state, active)
    )
    if unchanged:
        return (), None
    payload = _payload_for(
        active,
        turn=turn,
        step=step,
        complete=complete,
        reset=state.needs_rebuild,
    )
    return (payload,), state.head_seq


def apply_system_update(session: Session, update: Any) -> None:
    payloads = update.system_messages
    replace_seq = update.replace_seq
    for payload in payloads:
        if replace_seq is None:
            session.append("system/message", payload)
        else:
            session.append(
                "system/message",
                payload,
                surface_op=SurfaceOp("replace", replace_seq, replace_seq),
                source_event_seqs=(replace_seq,),
            )


def system_text(session: Session) -> str:

    for seq in reversed(session.surface_nodes):
        event = session.event_at(seq)
        if event is None or _admission_source(event) is None:
            continue
        message = event.data.get("message")
        if isinstance(message, dict):
            return message_text(message)
    return ""


__all__ = [
    "AdmissionState",
    "apply_system_update",
    "assemble_system_admission",
    "read_admission",
    "system_text",
]
