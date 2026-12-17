from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .harness.session.events import (
    CONTEXT_SOURCE_KINDS,
    derive_event_message,
    message_text,
)
from .harness.session.types import SessionEvent, SessionHeader
from .journal import JournalEntry
from .library import BookRecord


@dataclass(frozen=True)
class JournalProjection:
    entries: list[JournalEntry]
    next_event_seq: int
    last_turn: int
    default_fingerprint: str
    events_scanned: int


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def legacy_original_meta(
    record: BookRecord,
    session_id: str,
    header: SessionHeader,
) -> dict[str, Any]:
    info = header.metadata.get("legacy")
    if not isinstance(info, dict) or "corpusFingerprint" in info:
        return {}
    path = record.sessions_dir / f"{session_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def project_journal_entries(
    *,
    session_id: str,
    header: SessionHeader,
    events: Sequence[SessionEvent],
    record: BookRecord,
    legacy_meta: Mapping[str, Any] | None = None,
    after_event_seq: int = -1,
) -> JournalProjection:
    citations: dict[int, list[dict[str, Any]]] = {}
    turn_fingerprints: dict[int, str] = {}
    legacy_turn_fps: dict[int, str] = {}
    total = len(events)
    start_index = 0
    while start_index < total and int(events[start_index].seq) <= after_event_seq:
        start_index += 1
    for index in range(start_index, total):
        event = events[index]
        if event.type == "citation/attached":
            citations[int(event.data.get("turn", 0))] = [
                dict(item) for item in event.data.get("citations") or []
            ]
        elif event.type == "legacy/turn-meta":
            turn = int(event.data.get("turn") or 0)
            if turn:
                turn_fingerprints[turn] = str(
                    event.data.get("corpus_fingerprint") or ""
                )
        elif (
            event.type == "legacy/turn"
            and "corpus_fingerprint" in event.data
        ):
            turn = int(event.data.get("turn") or 0)
            if turn:
                legacy_turn_fps[turn] = str(
                    event.data.get("corpus_fingerprint") or ""
                )

    legacy_info = header.metadata.get("legacy")
    legacy_fingerprint: str | None = None
    if isinstance(legacy_info, dict):
        if "corpusFingerprint" in legacy_info:
            legacy_fingerprint = str(
                legacy_info.get("corpusFingerprint") or ""
            )
        else:
            original_meta = legacy_meta or {}
            if "corpus_fingerprint" in original_meta:
                legacy_fingerprint = str(
                    original_meta.get("corpus_fingerprint") or ""
                )
    default_fingerprint = (
        legacy_fingerprint
        if legacy_fingerprint is not None
        else str(
            header.metadata.get("corpusFingerprint")
            or record.corpus_fingerprint
            or ""
        )
    )

    entries: list[JournalEntry] = []
    current: dict[str, Any] | None = None
    next_event_seq = after_event_seq
    last_turn = 0
    for index in range(start_index, total):
        event = events[index]
        if event.type == "turn/start":
            current = {
                "turn": int(event.data.get("turn", 0)),
                "question": "",
                "answer": "",
                "tools": [],
                "created_at": _iso(event.time),
                "status": "ok",
                "error": "",
                "legacyStatus": "",
            }
            continue
        if current is None:
            continue
        if event.type == "user/message":
            message = derive_event_message(event)
            if message is None:
                continue
            source = message.get("source")
            if (
                isinstance(source, dict)
                and source.get("kind") in CONTEXT_SOURCE_KINDS
            ):
                continue
            text = message_text(message).strip()
            if text and not current["question"]:
                current["question"] = text
        elif event.type == "assistant/message":
            text = message_text(derive_event_message(event)).strip()
            if text:
                current["answer"] = text
        elif event.type == "tool/call":
            name = str(event.data.get("name") or "")
            if name:
                current["tools"].append(name)
        elif event.type == "legacy/tool":
            trace = event.data.get("tool_trace")
            if isinstance(trace, list):
                for item in trace:
                    name = (
                        str(item.get("tool") or item.get("name") or "")
                        if isinstance(item, dict)
                        else ""
                    )
                    if name:
                        current["tools"].append(name)
        elif event.type == "legacy/turn":
            if int(event.data.get("turn") or 0) == int(current["turn"]):
                question = str(event.data.get("question") or "").strip()
                answer = str(event.data.get("answer") or "").strip()
                if question:
                    current["question"] = question
                if answer:
                    current["answer"] = answer
                error = str(event.data.get("error") or "").strip()
                if error:
                    current["error"] = error
                legacy_status = str(event.data.get("status") or "")
                if legacy_status:
                    current["legacyStatus"] = legacy_status
        elif event.type == "turn/end":
            reason = event.data.get("reason") or {}
            kind = str(reason.get("kind") or "completed")
            status = current["legacyStatus"] or {
                "completed": "ok",
                "aborted": "cancelled",
            }.get(kind, kind)
            turn = int(current["turn"])
            answer_excerpt = current["answer"]
            if status == "cancelled":
                answer_excerpt = "（已停止）"
            elif status == "error":
                answer_excerpt = ""
            entries.append(
                JournalEntry(
                    id=f"{session_id}:{turn}",
                    book_id=record.id,
                    session_id=session_id,
                    turn=turn,
                    status=status,
                    question=current["question"],
                    answer_excerpt=answer_excerpt,
                    error=str(
                        current["error"] or reason.get("message") or ""
                    ),
                    tool_names=list(current["tools"]),
                    citations=citations.get(turn, []),
                    created_at=_iso(event.time),
                    corpus_fingerprint=(
                        legacy_turn_fps[turn]
                        if turn in legacy_turn_fps
                        else turn_fingerprints.get(
                            turn, default_fingerprint
                        )
                    ),
                )
            )
            next_event_seq = int(event.seq)
            last_turn = turn
            current = None

    return JournalProjection(
        entries=entries,
        next_event_seq=next_event_seq,
        last_turn=last_turn,
        default_fingerprint=default_fingerprint,
        events_scanned=total - start_index,
    )


def filter_current_fingerprint(
    entries: Sequence[JournalEntry],
    *,
    current_fingerprint: str,
    default_fingerprint: str,
) -> list[JournalEntry]:
    if not current_fingerprint:
        return list(entries)
    return [
        entry
        for entry in entries
        if (entry.corpus_fingerprint or default_fingerprint or "")
        == current_fingerprint
    ]


__all__ = [
    "JournalProjection",
    "filter_current_fingerprint",
    "legacy_original_meta",
    "project_journal_entries",
]
