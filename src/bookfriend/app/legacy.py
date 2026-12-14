
from __future__ import annotations

import hashlib
import json
import logging
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from bookfriend.evidence import (
    citations_from_spans,
    mark_quoted,
    quote_hash,
    rank_spans_for_answer,
    spans_from_tool_trace,
)
from bookfriend.app.citations import quoted_texts
from bookfriend.harness.session import (
    SURFACE_EVENT_TYPES,
    SessionEvent,
    SessionHeader,
    SurfaceOp,
    now_ms,
)
from bookfriend.harness.session.events import validate_event
from bookfriend.harness.session.jsonl import JsonlSessionPersistence
from bookfriend.library import BookRecord

LEGACY_PROVIDER = "legacy"
LEGACY_MODEL = "legacy"

log = logging.getLogger(__name__)


@dataclass
class LegacySession:
    session_id: str
    book_id: str
    meta: dict[str, Any] = field(default_factory=dict)
    records: list[dict[str, Any]] = field(default_factory=list)
    log_path: Path | None = None

    @property
    def title(self) -> str:
        return str(self.meta.get("title") or "")

    @property
    def corpus_fingerprint(self) -> str:
        return str(self.meta.get("corpus_fingerprint") or "")


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_records(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        log.warning("legacy: cannot read session log %s: %s", path, error)
        return []
    skipped = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            skipped += 1
            continue
        if isinstance(record, dict):
            out.append(record)
        else:
            skipped += 1
    if skipped:
        log.warning(
            "legacy: skipped %d unreadable line(s) in %s", skipped, path
        )
    return out


def read_legacy_sessions(record: BookRecord) -> list[LegacySession]:
    root = record.sessions_dir
    if not root.is_dir():
        return []
    ids = {
        path.stem
        for path in root.iterdir()
        if path.suffix in {".json", ".jsonl"} and path.is_file()
    }
    out: list[LegacySession] = []
    for session_id in sorted(ids):
        meta = _read_json(root / f"{session_id}.json")
        log = root / f"{session_id}.jsonl"
        out.append(
            LegacySession(
                session_id=session_id,
                book_id=str(meta.get("book_id") or record.id),
                meta=meta,
                records=_read_records(log),
                log_path=log if log.is_file() else None,
            )
        )
    return out


def _time_ms(value: Any, fallback: int) -> int:
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return max(0, int(parsed.timestamp() * 1000))
        except ValueError:
            pass
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = int(value)
        return max(0, number if number > 1_000_000_000_000 else number * 1000)
    return fallback


def _created_ms(meta: dict[str, Any]) -> int:
    return _time_ms(meta.get("created_at"), now_ms())


def header_for(legacy: LegacySession, record: BookRecord) -> SessionHeader:
    legacy_info: dict[str, Any] = {
        "source": legacy.log_path.name if legacy.log_path else "",
        "sessionId": legacy.session_id,
        "corpusFingerprint": legacy.corpus_fingerprint,
    }
    if "answered_count" in legacy.meta:
        try:
            legacy_info["answeredCount"] = int(
                legacy.meta.get("answered_count") or 0
            )
        except (TypeError, ValueError):
            pass
    metadata: dict[str, Any] = {
        "bookId": record.id,
        "title": _legacy_title(legacy),
        "corpusFingerprint": legacy.corpus_fingerprint or record.corpus_fingerprint,
        "legacy": legacy_info,
    }
    return SessionHeader(
        id=legacy.session_id,
        created_at=_created_ms(legacy.meta),
        cwd=str(record.root),
        metadata=metadata,
    )


def _user_message(text: str, message_id: str) -> dict[str, Any]:
    return {
        "id": message_id,
        "role": "user",
        "content": [{"type": "text", "text": text}],
    }


def _assistant_data(text: str, turn: int, time: int) -> dict[str, Any]:
    return {
        "turn": turn,
        "step": 1,
        "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": text}],
            "source": {
                "kind": "model",
                "provider": LEGACY_PROVIDER,
                "model": LEGACY_MODEL,
            },
        },
        "stream": [{"kind": "text", "text": text, "time": time}],
    }


def _citation_record(citation: dict[str, Any]) -> dict[str, Any] | None:
    text = str(citation.get("text") or "")
    if not citation:
        return None
    return {
        "chapter": int(citation.get("chapter") or 0),
        "title": str(citation.get("title") or ""),
        "line": int(citation.get("line") or 0),
        "end": int(citation.get("end") or 0),
        "text": text,
        "kind": str(citation.get("kind") or "observed"),
        "quote_hash": str(citation.get("quote_hash") or quote_hash(text)),
    }


def _turn_fingerprint(turn: dict[str, Any], legacy: LegacySession) -> str:
    return str(turn.get("corpus_fingerprint") or legacy.corpus_fingerprint or "")


def _turn_is_stale(
    record: BookRecord, turn: dict[str, Any], legacy: LegacySession
) -> bool:
    if not record.corpus_fingerprint:
        return False
    return _turn_fingerprint(turn, legacy) != record.corpus_fingerprint


def _legacy_citations(
    record: BookRecord,
    turn: dict[str, Any],
    legacy: LegacySession,
    answer: str,
) -> list[dict[str, Any]]:

    if str(turn.get("status") or "") in {"cancelled", "error"}:
        return []
    if _turn_is_stale(record, turn, legacy):
        return []
    stored = turn.get("citations")
    if isinstance(stored, list) and stored:
        return [dict(item) for item in stored if isinstance(item, dict)]
    trace = turn.get("tool_trace")
    if not isinstance(trace, list):
        return []
    spans = spans_from_tool_trace(trace)
    if answer:
        quoted = quoted_texts(answer)
        span_marked = mark_quoted(spans, quoted)
    else:
        span_marked = spans
    selected = rank_spans_for_answer(span_marked, answer, limit=12)
    return citations_from_spans(selected, text_limit=500)


def _status_reason(status: str) -> dict[str, Any]:
    if status == "cancelled":
        return {"kind": "aborted", "reason": {"kind": "user"}}
    if status == "error":
        return {"kind": "error"}
    if status == "interrupted":
        return {"kind": "interrupted"}
    if status in {"failed", "ask", "refused"}:
        return {"kind": "completed", "legacyStatus": status}
    return {"kind": "completed"}


def import_events(legacy: LegacySession, record: BookRecord) -> list[SessionEvent]:

    created = _created_ms(legacy.meta)
    events: list[SessionEvent] = []
    seq = 0

    def emit(
        event_type: str,
        data: dict[str, Any],
        *,
        time: int,
        ignorable: bool = False,
    ) -> SessionEvent:
        nonlocal seq
        event = SessionEvent(
            seq=seq,
            time=max(0, time),
            type=event_type,
            data=data,
            surface_op=(
                SurfaceOp("append") if event_type in SURFACE_EVENT_TYPES else None
            ),
            ignorable=ignorable,
        )
        validate_event(event)
        seq += 1
        events.append(event)
        return event

    pending_starts: dict[str, dict[str, Any]] = {}
    ask_pending = False
    turn_no = 0
    last_turn_time = created

    history_anchor: int | None = None
    for index, record_ in enumerate(legacy.records):
        if record_.get("type") not in ("turn", "compaction"):
            continue
        history = record_.get("history")
        if (
            isinstance(history, list)
            and history
            and not _turn_is_stale(record, record_, legacy)
        ):
            history_anchor = index

    def emit_history(
        history: list[Any], anchor_index: int, time: int
    ) -> None:
        for position, item in enumerate(history):
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "")
            content = str(item.get("content") or "")
            if role == "user":
                emit(
                    "user/message",
                    _user_message(
                        content, f"legacy-history-{anchor_index}-{position}"
                    ),
                    time=time,
                )
            elif role == "assistant":
                emit(
                    "assistant/message",
                    _assistant_data(content, turn_no, time),
                    time=time,
                )
            elif role in {"system", "developer"}:
                if role == "system":
                    emit(
                        "system/message",
                        {
                            "turn": turn_no or 1,
                            "step": 1,
                            "message": {
                                "role": "system",
                                "content": [{"type": "text", "text": content}],
                            },
                        },
                        time=time,
                    )
                else:
                    emit(
                        "developer/message",
                        {
                            "role": "developer",
                            "content": [{"type": "text", "text": content}],
                        },
                        time=time,
                    )
            else:
                emit(
                    "legacy/history",
                    {"index": anchor_index, "item": item},
                    time=time,
                    ignorable=True,
                )

    def start_turn(record_: dict[str, Any]) -> int:
        nonlocal turn_no
        turn_no += 1
        turn_time = _time_ms(record_.get("ts"), created)
        data: dict[str, Any] = {"turn": turn_no}
        turn_id = str(record_.get("turn_id") or "")
        if turn_id:
            data["turn_id"] = turn_id
        emit("turn/start", data, time=turn_time)
        return turn_no

    for index, record_ in enumerate(legacy.records):
        record_type = record_.get("type")
        if record_type == "turn_start":
            turn_id = str(record_.get("turn_id") or "")
            if turn_id:
                pending_starts[turn_id] = record_
            continue
        if record_type == "compaction":
            compaction_time = _time_ms(record_.get("ts"), created)
            compaction_id = f"legacy-compaction-{index}"
            emit(
                "compaction/start",
                {
                    "compactionId": compaction_id,
                    "turn": turn_no or None,
                }
                if turn_no
                else {"compactionId": compaction_id},
                time=compaction_time,
            )
            end_data: dict[str, Any] = {"compactionId": compaction_id}
            if record_.get("error"):
                end_data["error"] = str(record_.get("error"))
            emit("compaction/end", end_data, time=compaction_time)
            emit(
                "legacy/compaction",
                {
                    "index": index,
                    "record": record_,
                },
                time=compaction_time,
                ignorable=True,
            )
            if history_anchor == index:
                emit_history(record_["history"], index, compaction_time)
            continue
        if record_type == "turn_snapshot":
            continue
        if record_type != "turn":
            emit(
                "legacy/record",
                {"index": index, "record": record_},
                time=_time_ms(record_.get("ts"), created),
                ignorable=True,
            )
            continue

        turn_id = str(record_.get("turn_id") or "")
        pending = pending_starts.pop(turn_id, None) if turn_id else None
        turn = start_turn(pending or record_)
        turn_time = _time_ms(record_.get("ts"), created)
        last_turn_time = turn_time
        question = str(record_.get("question") or "").strip()
        status = str(record_.get("status") or "ok")
        ask = record_.get("ask")
        ask_question = (
            str(ask.get("question") or "").strip()
            if isinstance(ask, dict)
            else ""
        )
        answer = str(record_.get("answer") or "").strip()
        stale = _turn_is_stale(record, record_, legacy)
        before_history = history_anchor is not None and index <= history_anchor
        hidden = status in {"cancelled", "error"} or stale or before_history
        citations = _legacy_citations(record, record_, legacy, answer)
        raw_citations = record_.get("citations")
        stored_citations = (
            [
                dict(citation)
                for citation in raw_citations
                if isinstance(citation, dict)
            ]
            if isinstance(raw_citations, list)
            else []
        )
        emit(
            "legacy/turn-meta",
            {
                "turn": turn,
                "corpus_fingerprint": _turn_fingerprint(record_, legacy),
                "stale": stale,
            },
            time=turn_time,
            ignorable=True,
        )

        def emit_ask() -> None:
            nonlocal ask_pending
            options = ask.get("options") if isinstance(ask, dict) else None
            emit(
                "ask/request",
                {
                    "question": ask_question,
                    "options": [
                        str(item) for item in options if str(item).strip()
                    ]
                    if isinstance(options, list)
                    else [],
                },
                time=turn_time,
            )
            ask_pending = True

        def emit_citations(message: SessionEvent) -> None:
            observed_spans = int(record_.get("observed_spans") or 0)
            if not citations and not observed_spans:
                return
            normalized = [
                item
                for item in (
                    _citation_record(c) for c in citations if isinstance(c, dict)
                )
                if item
            ]
            emit(
                "citation/attached",
                {
                    "turn": turn,
                    "messageSeq": message.seq,
                    "citations": normalized,
                    "rawCitations": stored_citations or citations,
                    "observedSpans": observed_spans,
                },
                time=turn_time,
            )

        if not hidden:
            if question:
                if ask_pending:
                    emit("ask/resolved", {"reason": "answered"}, time=turn_time)
                    ask_pending = False
                emit(
                    "user/message",
                    _user_message(question, f"legacy-{turn_id or turn}-user"),
                    time=turn_time,
                )
            if answer:
                emit_citations(
                    emit(
                        "assistant/message",
                        _assistant_data(answer, turn, turn_time),
                        time=turn_time,
                    )
                )
            elif ask_question:
                emit_citations(
                    emit(
                        "assistant/message",
                        _assistant_data(ask_question, turn, turn_time),
                        time=turn_time,
                    )
                )
            if ask_question:
                emit_ask()
            if status in {"failed", "ask", "refused", "interrupted"} or not (
                answer or ask_question
            ):
                emit(
                    "legacy/turn",
                    {
                        "turn": turn,
                        "status": status,
                        "question": question,
                        "answer": answer,
                        "error": str(record_.get("error") or ""),
                        "ask": ask if isinstance(ask, dict) else None,
                        "citations": citations,
                        "storedCitations": stored_citations,
                        "observedSpans": int(record_.get("observed_spans") or 0),
                        "corpus_fingerprint": _turn_fingerprint(record_, legacy),
                        "stale": stale,
                    },
                    time=turn_time,
                    ignorable=True,
                )
        else:
            if question and ask_pending:
                emit("ask/resolved", {"reason": "answered"}, time=turn_time)
                ask_pending = False
            emit(
                "legacy/turn",
                {
                    "turn": turn,
                    "status": status,
                    "question": question,
                    "answer": answer,
                    "error": str(record_.get("error") or ""),
                    "ask": ask if isinstance(ask, dict) else None,
                    "citations": citations,
                    "storedCitations": stored_citations,
                    "observedSpans": int(record_.get("observed_spans") or 0),
                    "corpus_fingerprint": _turn_fingerprint(record_, legacy),
                    "stale": stale,
                    "history": (
                        record_.get("history")
                        if history_anchor == index
                        else None
                    ),
                },
                time=turn_time,
                ignorable=True,
            )

        trace = record_.get("tool_trace")
        if isinstance(trace, list) and trace:
            emit(
                "legacy/tool",
                {"turn": turn, "tool_trace": trace},
                time=turn_time,
                ignorable=True,
            )
        trace_events = record_.get("trace")
        if isinstance(trace_events, list) and trace_events:
            emit(
                "legacy/trace",
                {"turn": turn, "trace": trace_events},
                time=turn_time,
                ignorable=True,
            )
        emit("turn/end", {"turn": turn, "reason": _status_reason(status)}, time=turn_time)

        if history_anchor == index:
            history = record_.get("history")
            if isinstance(history, list):
                emit_history(history, index, turn_time)

    for turn_id, record_ in pending_starts.items():
        turn_time = _time_ms(record_.get("ts"), created)
        if ask_pending:
            emit("ask/resolved", {"reason": "answered"}, time=turn_time)
            ask_pending = False
        snapshot = next(
            (
                item
                for item in reversed(legacy.records)
                if item.get("type") == "turn_snapshot"
                and str(item.get("turn_id") or "") == turn_id
            ),
            None,
        )
        emit(
            "legacy/pending-turn",
            {
                "turn_id": turn_id,
                "ts": record_.get("ts"),
                "question": str(record_.get("question") or ""),
                "snapshot": dict(snapshot) if isinstance(snapshot, dict) else None,
            },
            time=turn_time,
            ignorable=True,
        )

    pending_ask = legacy.meta.get("pending_ask")
    if isinstance(pending_ask, dict) and pending_ask.get("question"):
        question = str(pending_ask.get("question"))
        if _new_pending_ask(events) != question:
            options = pending_ask.get("options")
            emit(
                "ask/request",
                {
                    "question": question,
                    "options": [str(item) for item in options]
                    if isinstance(options, list)
                    else [],
                },
                time=last_turn_time,
            )
    elif _new_pending_ask(events):
        emit("ask/resolved", {"reason": "legacy-meta-empty"}, time=last_turn_time)

    source = legacy.log_path
    digest = ""
    if source is not None and source.is_file():
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
    emit(
        "legacy/import",
        {
            "version": 1,
            "sessionId": legacy.session_id,
            "bookId": record.id,
            "source": source.name if source else "",
            "sha256": digest,
            "turnCount": turn_no,
            "records": len(legacy.records),
        },
        time=last_turn_time,
        ignorable=True,
    )
    return events


def backup_legacy(legacy: LegacySession, backup_root: Path) -> None:
    if legacy.log_path is None or not legacy.log_path.is_file():
        return
    target = backup_root / legacy.book_id / legacy.log_path.name
    if target.is_file():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(legacy.log_path, target)


def import_session(
    persistence: JsonlSessionPersistence,
    legacy: LegacySession,
    record: BookRecord,
    *,
    backup_root: Path | None = None,
) -> bool:

    path = persistence.path(legacy.session_id)
    if path.exists():
        return False
    if backup_root is not None:
        backup_legacy(legacy, backup_root)
    events = import_events(legacy, record)
    handle = persistence.create(header_for(legacy, record), seed_events=events)
    try:
        handle.session.flush()
    finally:
        handle.close()
    return True




def _legacy_title(legacy: LegacySession) -> str:
    title = legacy.title
    if title and title != "新对话":
        return title
    for record_ in legacy.records:
        if record_.get("type") != "turn":
            continue
        question = str(record_.get("question") or "").strip()
        if question:
            return " ".join(question.split())[:28]
    return title or "新对话"


def _legacy_messages(
    record: BookRecord, legacy: LegacySession
) -> list[dict[str, str]]:
    fingerprint = record.corpus_fingerprint
    fallback = legacy.corpus_fingerprint

    def is_current(turn: dict[str, Any]) -> bool:
        if not fingerprint:
            return True
        turn_fingerprint = str(turn.get("corpus_fingerprint") or fallback or "")
        return bool(turn_fingerprint and turn_fingerprint == fingerprint)

    out: list[dict[str, str]] = []
    start = 0
    for index, record_ in enumerate(legacy.records):
        if record_.get("type") not in ("turn", "compaction"):
            continue
        history = record_.get("history")
        if isinstance(history, list) and history and is_current(record_):
            out = [
                {
                    "role": str(item.get("role") or ""),
                    "content": str(item.get("content") or ""),
                }
                for item in history
                if isinstance(item, dict)
            ]
            start = index + 1
    for record_ in legacy.records[start:]:
        if record_.get("type") != "turn":
            continue
        if record_.get("status") in ("cancelled", "error"):
            continue
        if not is_current(record_):
            continue
        question = str(record_.get("question") or "").strip()
        answer = str(record_.get("answer") or "").strip()
        ask = record_.get("ask")
        if question:
            out.append({"role": "user", "content": question})
        if answer:
            out.append({"role": "assistant", "content": answer})
        elif isinstance(ask, dict) and ask.get("question"):
            out.append(
                {"role": "assistant", "content": str(ask.get("question"))}
            )
    return out


def _text_of(message: dict[str, Any]) -> str:
    content = message.get("content")
    if not isinstance(content, list):
        return ""
    return "".join(
        str(block.get("text") or "")
        for block in content
        if isinstance(block, dict) and block.get("type") == "text"
    )


def _new_transcript(events: list[SessionEvent]) -> list[dict[str, str]]:
    from bookfriend.harness.projection.definitions import TranscriptProjection
    from bookfriend.harness.session.events import derive_event_message

    projection = TranscriptProjection()
    state: list[dict[str, Any]] = []
    for event in events:
        state = projection.apply(state, event)
    indexed: list[tuple[int, dict[str, str]]] = []
    for entry in state:
        if entry.get("type") not in {"user/message", "assistant/message"}:
            continue
        message = entry.get("message")
        if not isinstance(message, dict):
            continue
        indexed.append(
            (
                int(entry.get("seq", 0)),
                {
                    "role": str(message.get("role") or ""),
                    "content": _text_of(message),
                },
            )
        )
    for event in events:
        if event.type not in {"system/message", "developer/message"}:
            continue
        message = derive_event_message(event)
        if not isinstance(message, dict):
            continue
        indexed.append(
            (
                event.seq,
                {
                    "role": str(message.get("role") or ""),
                    "content": _text_of(message),
                },
            )
        )
    indexed.sort(key=lambda item: item[0])
    return [entry for _, entry in indexed]


def _legacy_citations_per_turn(
    record: BookRecord, legacy: LegacySession
) -> list[list[dict[str, Any]]]:
    out: list[list[dict[str, Any]]] = []
    for record_ in legacy.records:
        if record_.get("type") != "turn":
            continue
        answer = str(record_.get("answer") or "").strip()
        out.append(_legacy_citations(record, record_, legacy, answer))
    return out


def _new_citations_per_turn(events: list[SessionEvent]) -> list[list[dict[str, Any]]]:
    out: list[list[dict[str, Any]]] = []
    hidden: dict[int, list[dict[str, Any]]] = {}
    turn = 0
    for event in events:
        if event.type == "turn/start":
            out.append([])
            turn = int(event.data.get("turn") or turn + 1)
        elif event.type == "citation/attached" and out:
            raw = event.data.get("rawCitations")
            source = raw if isinstance(raw, list) else event.data.get("citations")
            out[-1] = [dict(item) for item in source or []]
        elif event.type == "legacy/turn":
            index = int(event.data.get("turn") or turn) - 1
            stored = event.data.get("storedCitations")
            visible = event.data.get("citations")
            source = (
                stored
                if isinstance(stored, list)
                and stored
                and isinstance(visible, list)
                and visible
                else visible
            )
            citations = [dict(item) for item in source or []]
            if 0 <= index < len(out) and citations:
                hidden[index] = citations
    for index, citations in hidden.items():
        if not out[index]:
            out[index] = citations
    return out


def _legacy_status(legacy: LegacySession) -> str:
    turns = [r for r in legacy.records if r.get("type") == "turn"]
    if not turns:
        return "idle"
    status = str(turns[-1].get("status") or "ok")
    return {
        "ok": "completed",
        "ask": "completed",
        "failed": "completed",
        "cancelled": "aborted",
        "error": "error",
        "interrupted": "interrupted",
        "refused": "refused",
    }.get(status, status)


def _new_status(events: list[SessionEvent]) -> str:
    for event in reversed(events):
        if event.type == "turn/end":
            reason = event.data.get("reason") or {}
            kind = str(reason.get("kind") or "completed")
            if kind == "completed" and str(reason.get("legacyStatus") or "") == "refused":
                return "refused"
            return kind
        if event.type == "turn/start":
            return "running"
    return "idle"


def _new_pending_ask(events: list[SessionEvent]) -> str:
    pending = ""
    for event in events:
        if event.type == "ask/request":
            pending = str(event.data.get("question") or "")
        elif event.type == "ask/resolved":
            pending = ""
    return pending


def _status_value(events: list[SessionEvent]) -> tuple[int, int, int]:
    turns = 0
    answered = 0
    interrupted = 0
    for event in events:
        if event.type == "turn/start":
            turns += 1
        elif event.type == "legacy/pending-turn":
            interrupted += 1
        elif event.type == "turn/end":
            reason = event.data.get("reason") or {}
            kind = str(reason.get("kind") or "completed")
            if kind in {"completed", "interrupted"}:
                answered += 1
    return turns, answered, interrupted


def _legacy_status_values(legacy: LegacySession) -> tuple[int, int, int]:
    turns = [r for r in legacy.records if r.get("type") == "turn"]
    answered = sum(
        1 for turn in turns if turn.get("status") not in ("cancelled", "error")
    )
    closed = {str(r.get("turn_id") or "") for r in turns}
    pending = [
        r
        for r in legacy.records
        if r.get("type") == "turn_start"
        and str(r.get("turn_id") or "") not in closed
    ]
    return len(turns), answered, len(pending)


def _value_digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]


def parity_session(
    record: BookRecord,
    legacy: LegacySession,
    events: list[SessionEvent],
    header: SessionHeader | None = None,
) -> dict[str, Any]:
    old_messages = _legacy_messages(record, legacy)
    new_messages = _new_transcript(events)
    old_citations = _legacy_citations_per_turn(record, legacy)
    new_citations = _new_citations_per_turn(events)
    diffs: list[str] = []
    if old_messages != new_messages:
        diffs.append(
            "messages differ: old=%d new=%d first_old=%r first_new=%r"
            % (
                len(old_messages),
                len(new_messages),
                old_messages[:1],
                new_messages[:1],
            )
        )
    if len(old_citations) != len(new_citations):
        diffs.append(
            f"citation turns differ: old={len(old_citations)} new={len(new_citations)}"
        )
    for index, (old, new) in enumerate(zip(old_citations, new_citations)):
        if old != new:
            diffs.append(f"citations differ at turn index {index}")
            break
    old_turns, old_answered, old_interrupted = _legacy_status_values(legacy)
    new_turns, new_answered, new_interrupted = _status_value(events)
    if old_turns != new_turns:
        diffs.append(f"turn count differs: old={old_turns} new={new_turns}")
    if old_answered != new_answered:
        diffs.append(
            f"answered turns differ: old={old_answered} new={new_answered}"
        )
    if old_interrupted != new_interrupted:
        diffs.append(
            f"interrupted turns differ: old={old_interrupted} new={new_interrupted}"
        )
    old_status = _legacy_status(legacy)
    new_status = _new_status(events)
    if old_status != new_status:
        diffs.append(f"status differs: old={old_status} new={new_status}")
    header_title = ""
    if header is not None:
        header_title = str(header.metadata.get("title") or "")
        expected_title = _legacy_title(legacy)
        if header_title != expected_title:
            diffs.append(
                f"title differs: old={expected_title!r} new={header_title!r}"
            )
    old_ask = legacy.meta.get("pending_ask")
    old_pending = (
        str(old_ask.get("question") or "")
        if isinstance(old_ask, dict)
        else ""
    )
    new_pending = _new_pending_ask(events)
    if old_pending != new_pending:
        diffs.append(
            f"pending ask differs: old={old_pending!r} new={new_pending!r}"
        )
    history_records = [
        record_
        for record_ in legacy.records
        if isinstance(record_.get("history"), list)
    ]
    return {
        "sessionId": legacy.session_id,
        "bookId": legacy.book_id,
        "pass": not diffs,
        "title": _legacy_title(legacy),
        "messages": len(new_messages),
        "messageDigest": _value_digest(new_messages),
        "citationTurns": sum(1 for item in new_citations if item),
        "citationDigests": [
            _value_digest(item) for item in new_citations if item
        ],
        "turns": new_turns,
        "answered": new_answered,
        "status": new_status,
        "askEvents": sum(1 for event in events if event.type == "ask/request"),
        "historyRecords": len(history_records),
        "headerTitle": header_title,
        "diffs": diffs,
    }


def _export_iso(ms: int) -> str:
    return datetime.fromtimestamp(
        max(0, ms) / 1000, tz=timezone.utc
    ).isoformat()


def export_session(
    persistence: JsonlSessionPersistence,
    session_id: str,
    record: BookRecord,
    out_dir: Path,
) -> dict[str, Any]:

    from bookfriend.harness.session.events import (
        CONTEXT_SOURCE_KINDS,
        derive_event_message,
        message_text,
    )

    handle = persistence.open(session_id, access="read")
    try:
        header = handle.header
        events = list(handle.session.events)
    finally:
        handle.close()

    citations: dict[int, list[dict[str, Any]]] = {}
    raw_citations: dict[int, list[dict[str, Any]]] = {}
    observed_spans: dict[int, int] = {}
    tools_by_turn: dict[int, list[dict[str, Any]]] = {}
    stored_citations: dict[int, list[dict[str, Any]]] = {}
    turn_fingerprints: dict[int, str] = {}
    pending_turns: list[dict[str, Any]] = []
    pending_ask: dict[str, Any] | None = None
    for event in events:
        if event.type == "citation/attached":
            turn = int(event.data.get("turn", 0))
            citations[turn] = [
                dict(item) for item in event.data.get("citations") or []
            ]
            raw = event.data.get("rawCitations")
            if isinstance(raw, list):
                raw_citations[turn] = [
                    dict(item) for item in raw if isinstance(item, dict)
                ]
            if event.data.get("observedSpans") is not None:
                observed_spans[turn] = int(event.data.get("observedSpans") or 0)
        elif event.type == "legacy/tool":
            trace = event.data.get("tool_trace")
            if isinstance(trace, list):
                tools_by_turn[int(event.data.get("turn") or 0)] = [
                    dict(item) for item in trace if isinstance(item, dict)
                ]
        elif event.type == "legacy/turn":
            turn = int(event.data.get("turn") or 0)
            stored = event.data.get("storedCitations")
            if turn and isinstance(stored, list):
                stored_citations[turn] = [
                    dict(item) for item in stored if isinstance(item, dict)
                ]
        elif event.type == "legacy/turn-meta":
            turn = int(event.data.get("turn") or 0)
            if turn:
                turn_fingerprints[turn] = str(
                    event.data.get("corpus_fingerprint") or ""
                )
        elif event.type == "legacy/pending-turn":
            pending_turns.append(dict(event.data))
        elif event.type == "ask/request":
            pending_ask = {
                "question": str(event.data.get("question") or ""),
                "options": list(event.data.get("options") or []),
            }
        elif event.type in {"ask/resolved", "turn/start", "user/message"}:
            if event.type != "turn/start":
                pending_ask = None

    legacy_info = header.metadata.get("legacy")
    legacy_fingerprint: str | None = None
    if isinstance(legacy_info, dict):
        if "corpusFingerprint" in legacy_info:
            legacy_fingerprint = str(
                legacy_info.get("corpusFingerprint") or ""
            )
        else:
            original_meta = _read_json(
                record.sessions_dir / f"{session_id}.json"
            )
            if "corpus_fingerprint" in original_meta:
                legacy_fingerprint = str(
                    original_meta.get("corpus_fingerprint") or ""
                )
    header_fingerprint = (
        legacy_fingerprint
        if legacy_fingerprint is not None
        else str(
            header.metadata.get("corpusFingerprint")
            or record.corpus_fingerprint
            or ""
        )
    )
    imported_session = any(event.type == "legacy/import" for event in events)
    default_fingerprint = (
        header_fingerprint
        if imported_session
        else str(record.corpus_fingerprint or "")
    )
    turns: list[dict[str, Any]] = []
    log_records: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for event in events:
        if event.type == "turn/start":
            current = {
                "turn": int(event.data.get("turn", 0)),
                "turn_id": str(event.data.get("turn_id") or ""),
                "ts": _export_iso(event.time),
                "question": "",
                "answer": "",
                "ask": None,
                "status": "ok",
            }
            continue
        if event.type == "legacy/compaction":
            record_ = event.data.get("record")
            if isinstance(record_, dict):
                log_records.append(dict(record_))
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
        elif event.type == "legacy/turn":
            if current is not None and int(event.data.get("turn") or 0) == int(
                current["turn"]
            ):
                question = str(event.data.get("question") or "")
                answer = str(event.data.get("answer") or "")
                if question:
                    current["question"] = question
                if answer:
                    current["answer"] = answer
                if event.data.get("status"):
                    current["legacy_status"] = str(event.data["status"])
                current["error"] = str(event.data.get("error") or "")
                ask = event.data.get("ask")
                if isinstance(ask, dict) and ask.get("question"):
                    current["ask"] = {
                        "question": str(ask.get("question") or ""),
                        "options": list(ask.get("options") or []),
                    }
                if event.data.get("observedSpans") is not None:
                    current["observed_spans"] = int(
                        event.data.get("observedSpans") or 0
                    )
                if "corpus_fingerprint" in event.data:
                    current["legacy_fp"] = str(
                        event.data.get("corpus_fingerprint") or ""
                    )
                history = event.data.get("history")
                if isinstance(history, list) and history:
                    current["history"] = history
        elif event.type == "ask/request":
            current["ask"] = {
                "question": str(event.data.get("question") or ""),
                "options": list(event.data.get("options") or []),
            }
        elif event.type == "turn/end":
            reason = event.data.get("reason") or {}
            kind = str(reason.get("kind") or "completed")
            status = "ok" if kind == "completed" else "cancelled" if kind == "aborted" else kind
            if current.get("legacy_status"):
                status = str(current["legacy_status"])
            turn = int(current["turn"])
            ask = current["ask"]
            answer = current["answer"]
            if (
                isinstance(ask, dict)
                and answer.strip()
                == str(ask.get("question") or "").strip()
            ):
                answer = ""
            turns.append(
                {
                    "type": "turn",
                    "ts": _export_iso(event.time),
                    "turn_id": current["turn_id"] or f"exported-{turn}",
                    "question": current["question"],
                    "answer": answer,
                    "status": status,
                    "error": str(current.get("error") or ""),
                    "ask": ask,
                    "corpus_fingerprint": str(
                        current["legacy_fp"]
                        if "legacy_fp" in current
                        else turn_fingerprints.get(
                            turn, default_fingerprint
                        )
                    ),
                    "tool_trace": tools_by_turn.get(turn, []),
                    "citations": (
                        stored_citations.get(turn)
                        or raw_citations.get(turn)
                        or citations.get(turn)
                        or []
                    ),
                    "observed_spans": int(
                        current.get("observed_spans")
                        if current.get("observed_spans") is not None
                        else observed_spans.get(
                            turn, len(citations.get(turn, []))
                        )
                    ),
                }
            )
            if current.get("history"):
                turns[-1]["history"] = current["history"]
            log_records.append(turns[-1])
            current = None

    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / f"{session_id}.jsonl"
    meta_path = out_dir / f"{session_id}.json"
    log_lines = [
        json.dumps(record_, ensure_ascii=False) + "\n"
        for record_ in log_records
    ]
    for pending in pending_turns:
        turn_id = str(pending.get("turn_id") or "")
        if not turn_id:
            continue
        log_lines.append(
            json.dumps(
                {
                    "type": "turn_start",
                    "turn_id": turn_id,
                    "ts": str(pending.get("ts") or ""),
                    "question": str(pending.get("question") or ""),
                },
                ensure_ascii=False,
            )
            + "\n"
        )
        snapshot = pending.get("snapshot")
        if isinstance(snapshot, dict) and snapshot:
            record_ = {**snapshot, "type": "turn_snapshot", "turn_id": turn_id}
            log_lines.append(json.dumps(record_, ensure_ascii=False) + "\n")
    log_path.write_text("".join(log_lines), encoding="utf-8")
    last_time = events[-1].time if events else header.created_at
    last_pending = pending_turns[-1] if pending_turns else {}
    legacy_info = header.metadata.get("legacy")
    baseline_answered: int | None = None
    if isinstance(legacy_info, dict) and "answeredCount" in legacy_info:
        try:
            baseline_answered = int(legacy_info.get("answeredCount") or 0)
        except (TypeError, ValueError):
            baseline_answered = None
    imported_turns = 0
    for event in events:
        if event.type == "legacy/import":
            imported_turns = int(event.data.get("turnCount") or 0)
    if baseline_answered is None:
        answered_count = sum(
            1 for turn in turns if turn["status"] not in ("cancelled", "error")
        )
    else:
        answered_count = baseline_answered + sum(
            1
            for index, turn in enumerate(turns, start=1)
            if index > imported_turns
            and turn["status"] not in ("cancelled", "error")
        )
    meta = {
        "id": session_id,
        "book_id": record.id,
        "title": str(header.metadata.get("title") or "新对话"),
        "created_at": _export_iso(header.created_at),
        "updated_at": _export_iso(last_time),
        "pending_ask": pending_ask,
        "message_count": len(turns),
        "answered_count": answered_count,
        "prior_id": "",
        "corpus_fingerprint": header_fingerprint,
        "active_turn_id": str(last_pending.get("turn_id") or ""),
        "active_question": str(last_pending.get("question") or ""),
        "active_started_at": str(last_pending.get("ts") or ""),
        "active_status": "running" if pending_turns else "",
    }
    meta_path.write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return {
        "sessionId": session_id,
        "turns": len(turns),
        "metaPath": str(meta_path),
        "logPath": str(log_path),
    }


__all__ = [
    "LegacySession",
    "backup_legacy",
    "export_session",
    "header_for",
    "import_events",
    "import_session",
    "parity_session",
    "read_legacy_sessions",
]
