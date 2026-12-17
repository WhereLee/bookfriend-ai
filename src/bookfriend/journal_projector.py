from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .atomic import write_json_atomic
from .harness.session.events import parse_event_record
from .harness.session.repair import open_turn_closers
from .harness.session.types import (
    CorruptSessionError,
    SessionEvent,
    SessionHeader,
    SessionNotFoundError,
    SessionValidationError,
)
from .journal import JournalEntry, JournalStore
from .journal_projection import (
    filter_current_fingerprint,
    legacy_original_meta,
    project_journal_entries,
)
from .knowledge_db import KnowledgeDB
from .library import BookRecord

log = logging.getLogger(__name__)

JOURNAL_PROJECTION_ENV = "BOOKFRIEND_JOURNAL_PROJECTION"
JOURNAL_FILE_NAME = "journal.jsonl"
JOURNAL_ARCHIVE_DIR = "journal-archive"
JOURNAL_STATE_NAME = "journal-projection.json"
LIBRARIAN_STATE_NAME = "librarian.json"
STATE_VERSION = 1
_OFF_VALUES = frozenset({"0", "off", "false", "no", "none"})
_SAFE_ARCHIVE_RE = re.compile(r"^[0-9A-Za-z._-]{1,64}$")


def journal_projection_enabled() -> bool:
    value = os.environ.get(JOURNAL_PROJECTION_ENV, "").strip().lower()
    return value not in _OFF_VALUES


def _is_child_session(header: SessionHeader) -> bool:
    return header.origin == "subagent" or header.parent_session is not None


def _archive_key(fingerprint: str) -> str:
    value = str(fingerprint or "").strip()
    if not value:
        return "unknown"
    if _SAFE_ARCHIVE_RE.fullmatch(value) and value not in {"unknown"}:
        return value
    return "fp-" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


@dataclass
class SessionCursor:
    last_event_seq: int = -1
    last_turn: int = 0
    fingerprint: str = ""
    byte_offset: int = 0


@dataclass
class SessionProjection:
    session_id: str
    skipped: str = ""
    warning: str = ""
    full: bool = False
    events_scanned: int = 0
    bytes_read: int = 0
    entries: list[JournalEntry] = field(default_factory=list)
    entries_existing: int = 0
    appended: int = 0
    cursor: SessionCursor | None = None


@dataclass
class BookProjectionReport:
    book_id: str
    fingerprint: str
    enabled: bool
    dry_run: bool
    sessions: int = 0
    sessions_processed: int = 0
    sessions_changed: int = 0
    sessions_skipped: int = 0
    entries_new: int = 0
    entries_appended: int = 0
    entries_existing: int = 0
    full_projections: int = 0
    archived_entries: int = 0
    tombstone_entries_removed: int = 0
    state_rebuilt: bool = False
    events_scanned: int = 0
    bytes_read: int = 0
    cursor_repaired: bool = False
    cursor_before: str = ""
    cursor_after: str = ""
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "book_id": self.book_id,
            "fingerprint": self.fingerprint,
            "enabled": self.enabled,
            "dry_run": self.dry_run,
            "sessions": self.sessions,
            "sessions_processed": self.sessions_processed,
            "sessions_changed": self.sessions_changed,
            "sessions_skipped": self.sessions_skipped,
            "entries_new": self.entries_new,
            "entries_appended": self.entries_appended,
            "entries_existing": self.entries_existing,
            "full_projections": self.full_projections,
            "archived_entries": self.archived_entries,
            "tombstone_entries_removed": self.tombstone_entries_removed,
            "state_rebuilt": self.state_rebuilt,
            "events_scanned": self.events_scanned,
            "bytes_read": self.bytes_read,
            "cursor_repaired": self.cursor_repaired,
            "cursor_before": self.cursor_before,
            "cursor_after": self.cursor_after,
            "warnings": list(self.warnings),
        }


@dataclass
class _ReadEvents:
    header: SessionHeader
    events: list[SessionEvent]
    start_seq: int
    start_offset: int
    offsets: list[int]
    bytes_read: int
    full: bool


class JournalProjector:
    def __init__(
        self,
        persistence: Any,
        records: Callable[[str], BookRecord | None],
        *,
        enabled: bool | None = None,
    ) -> None:
        self.persistence = persistence
        self._records = records
        self._enabled = enabled
        self._write_lock = threading.RLock()
        self._cond = threading.Condition()
        self._pending: dict[tuple[str, str], None] = {}
        self._thread: threading.Thread | None = None
        self._processing = False
        self._closed = False

    @property
    def enabled(self) -> bool:
        if self._enabled is not None:
            return self._enabled
        return journal_projection_enabled()

    def locked(self) -> threading.RLock:
        return self._write_lock

    def enqueue(self, book_id: str, session_id: str) -> bool:
        if not self.enabled:
            return False
        with self._cond:
            if self._closed:
                return False
            key = (book_id, session_id)
            if key in self._pending:
                return False
            self._pending[key] = None
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._worker,
                    name="bookfriend-journal-projector",
                    daemon=True,
                )
                self._thread.start()
            self._cond.notify_all()
            return True

    def wait_idle(self, timeout: float | None = None) -> bool:
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._cond:
            while self._pending or self._processing:
                if deadline is None:
                    self._cond.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(remaining)
            return True

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join()

    def _worker(self) -> None:
        while True:
            with self._cond:
                while not self._pending and not self._closed:
                    self._cond.wait()
                if not self._pending and self._closed:
                    break
                key = next(iter(self._pending))
                del self._pending[key]
                self._processing = True
            try:
                self._run_job(*key)
            except Exception:
                log.warning(
                    "journal projection failed for session %s; "
                    "next reconcile/backfill will retry",
                    key[1],
                    exc_info=True,
                )
            finally:
                with self._cond:
                    self._processing = False
                    self._cond.notify_all()

    def _run_job(self, book_id: str, session_id: str) -> None:
        record = self._records(book_id)
        if record is None:
            log.warning(
                "journal projection skipped: unknown book %s for session %s",
                book_id,
                session_id,
            )
            return
        self.project_session(record, session_id)

    def _is_tombstoned(self, session_id: str) -> bool:
        return self.persistence.path(session_id).with_suffix(".deleted").is_file()

    def _load_state(self, record: BookRecord) -> tuple[dict[str, SessionCursor], str]:
        path = record.knowledge_root / JOURNAL_STATE_NAME
        if not path.is_file():
            return {}, "missing"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            log.warning(
                "journal projection state for %s is unreadable; "
                "rebuilding from durable events",
                record.id,
            )
            return {}, "corrupt"
        if (
            not isinstance(data, dict)
            or data.get("version") != STATE_VERSION
            or not isinstance(data.get("sessions"), dict)
        ):
            log.warning(
                "journal projection state for %s has an unsupported shape; "
                "rebuilding from durable events",
                record.id,
            )
            return {}, "corrupt"
        state: dict[str, SessionCursor] = {}
        for session_id, raw in data["sessions"].items():
            if not isinstance(session_id, str) or not session_id:
                return {}, "corrupt"
            if not isinstance(raw, dict):
                return {}, "corrupt"
            last_event_seq = raw.get("last_event_seq", -1)
            last_turn = raw.get("last_turn", 0)
            fingerprint = raw.get("fingerprint", "")
            byte_offset = raw.get("byte_offset", -1)
            if (
                isinstance(last_event_seq, bool)
                or not isinstance(last_event_seq, int)
                or last_event_seq < -1
                or isinstance(last_turn, bool)
                or not isinstance(last_turn, int)
                or last_turn < 0
                or not isinstance(fingerprint, str)
                or isinstance(byte_offset, bool)
                or not isinstance(byte_offset, int)
                or byte_offset < -1
            ):
                log.warning(
                    "journal projection state for %s has an invalid session "
                    "cursor; rebuilding from durable events",
                    record.id,
                )
                return {}, "corrupt"
            state[session_id] = SessionCursor(
                last_event_seq=last_event_seq,
                last_turn=last_turn,
                fingerprint=fingerprint,
                byte_offset=byte_offset,
            )
        return state, "ok"

    def _save_state(
        self, record: BookRecord, state: dict[str, SessionCursor]
    ) -> None:
        payload = {
            "version": STATE_VERSION,
            "sessions": {
                session_id: {
                    "last_event_seq": cursor.last_event_seq,
                    "last_turn": cursor.last_turn,
                    "fingerprint": cursor.fingerprint,
                    "byte_offset": cursor.byte_offset,
                }
                for session_id, cursor in sorted(state.items())
            },
        }
        write_json_atomic(record.knowledge_root / JOURNAL_STATE_NAME, payload)

    def _usable_cursor(
        self,
        session_id: str,
        cursor: SessionCursor | None,
        *,
        fingerprint: str,
        existing_ids: set[str],
    ) -> SessionCursor | None:
        if cursor is None:
            return None
        if cursor.fingerprint != fingerprint:
            return None
        if cursor.byte_offset < 0:
            return None
        if cursor.last_event_seq < -1:
            return None
        if cursor.last_turn > 0 and f"{session_id}:{cursor.last_turn}" not in existing_ids:
            return None
        return cursor

    @staticmethod
    def _parse_tail(
        data: bytes, *, expected_seq: int, base_offset: int
    ) -> tuple[list[SessionEvent], list[int]] | None:
        if not data:
            return [], []
        events: list[SessionEvent] = []
        offsets: list[int] = []
        position = base_offset
        seq = expected_seq
        for raw_line in data.splitlines(keepends=True):
            if not raw_line.endswith(b"\n"):
                break
            if not raw_line.strip():
                return None
            try:
                payload = json.loads(raw_line.decode("utf-8"))
                event = parse_event_record(payload)
            except (
                UnicodeDecodeError,
                json.JSONDecodeError,
                SessionValidationError,
                TypeError,
                ValueError,
                KeyError,
            ):
                return None
            if int(event.seq) != seq:
                return None
            events.append(event)
            position += len(raw_line)
            offsets.append(position)
            seq += 1
        return events, offsets

    @staticmethod
    def _file_event_offsets(
        path: Path, event_count: int
    ) -> tuple[int, list[int]]:
        raw = path.read_bytes()
        header_end = 0
        offsets: list[int] = []
        position = 0
        header_seen = False
        for raw_line in raw.splitlines(keepends=True):
            position += len(raw_line)
            if not header_seen:
                header_seen = True
                header_end = position
                continue
            if not raw_line.strip():
                continue
            if not raw_line.endswith(b"\n"):
                continue
            offsets.append(position)
        if not header_seen:
            header_end = position
        offsets = offsets[:event_count]
        while len(offsets) < event_count:
            offsets.append(len(raw))
        return header_end, offsets

    def _read_session_events(
        self,
        record: BookRecord,
        session_id: str,
        cursor: SessionCursor | None,
    ) -> _ReadEvents:
        path = self.persistence.path(session_id)
        if cursor is not None:
            try:
                header = self.persistence.read_header(session_id)
                size = path.stat().st_size
                if 0 <= cursor.byte_offset <= size:
                    with path.open("rb") as handle:
                        handle.seek(cursor.byte_offset)
                        data = handle.read()
                    parsed = self._parse_tail(
                        data,
                        expected_seq=cursor.last_event_seq + 1,
                        base_offset=cursor.byte_offset,
                    )
                    if parsed is not None:
                        events, offsets = parsed
                        return _ReadEvents(
                            header=header,
                            events=events,
                            start_seq=cursor.last_event_seq + 1,
                            start_offset=cursor.byte_offset,
                            offsets=offsets,
                            bytes_read=len(data),
                            full=False,
                        )
            except (
                SessionNotFoundError,
                CorruptSessionError,
                SessionValidationError,
                OSError,
            ):
                pass
        handle = self.persistence.open(session_id, access="read")
        try:
            header = handle.header
            events = list(handle.read())
        finally:
            handle.close()
        size = path.stat().st_size
        start_offset, offsets = self._file_event_offsets(path, len(events))
        return _ReadEvents(
            header=header,
            events=events,
            start_seq=0,
            start_offset=start_offset,
            offsets=offsets,
            bytes_read=size,
            full=True,
        )

    def _project_session_core(
        self,
        record: BookRecord,
        session_id: str,
        cursor: SessionCursor | None,
        existing_ids: set[str],
        *,
        allow_repair: bool = True,
    ) -> SessionProjection:
        tombstoned = self._is_tombstoned(session_id)
        path = self.persistence.path(session_id)
        if tombstoned or not path.is_file():
            return SessionProjection(
                session_id=session_id,
                skipped="deleted" if tombstoned else "missing",
            )
        fingerprint = str(record.corpus_fingerprint or "")
        usable = self._usable_cursor(
            session_id,
            cursor,
            fingerprint=fingerprint,
            existing_ids=existing_ids,
        )
        try:
            read = self._read_session_events(record, session_id, usable)
        except (
            SessionNotFoundError,
            CorruptSessionError,
            SessionValidationError,
            OSError,
        ) as exc:
            message = f"{type(exc).__name__}: {exc}"[:300]
            return SessionProjection(
                session_id=session_id,
                skipped="unreadable",
                warning=message,
            )
        header = read.header
        if _is_child_session(header):
            return SessionProjection(session_id=session_id, skipped="subagent")
        if str(header.metadata.get("bookId") or "") != record.id:
            return SessionProjection(session_id=session_id, skipped="other-book")
        if (
            allow_repair
            and self.enabled
            and open_turn_closers(read.events)
        ):
            if self._repair_open_turns(session_id):
                try:
                    read = self._read_session_events(
                        record, session_id, usable
                    )
                except (
                    SessionNotFoundError,
                    CorruptSessionError,
                    SessionValidationError,
                    OSError,
                ) as exc:
                    return SessionProjection(
                        session_id=session_id,
                        skipped="unreadable",
                        warning=f"{type(exc).__name__}: {exc}"[:300],
                    )
        full = usable is None or read.full
        after_event_seq = -1 if full else usable.last_event_seq
        projection = project_journal_entries(
            session_id=session_id,
            header=header,
            events=read.events,
            record=record,
            legacy_meta=legacy_original_meta(record, session_id, header),
            after_event_seq=after_event_seq,
        )
        active_entries = filter_current_fingerprint(
            projection.entries,
            current_fingerprint=fingerprint,
            default_fingerprint=projection.default_fingerprint,
        )
        new_entries = [
            entry for entry in active_entries if entry.id not in existing_ids
        ]
        next_seq = projection.next_event_seq
        if active_entries:
            last_turn = active_entries[-1].turn
        elif full:
            last_turn = 0
        else:
            last_turn = usable.last_turn if usable is not None else 0
        if next_seq > after_event_seq:
            index = next_seq - read.start_seq
            byte_offset = (
                read.offsets[index]
                if 0 <= index < len(read.offsets)
                else read.start_offset
            )
        else:
            byte_offset = read.start_offset
        new_cursor = SessionCursor(
            last_event_seq=next_seq,
            last_turn=last_turn,
            fingerprint=fingerprint,
            byte_offset=byte_offset,
        )
        return SessionProjection(
            session_id=session_id,
            full=full,
            events_scanned=projection.events_scanned,
            bytes_read=read.bytes_read,
            entries=new_entries,
            entries_existing=len(active_entries) - len(new_entries),
            cursor=new_cursor,
        )

    def _repair_open_turns(self, session_id: str) -> bool:
        repair = getattr(self.persistence, "repair_open_turns", None)
        if not callable(repair):
            return False
        try:
            outcome = repair(session_id)
        except (
            SessionNotFoundError,
            CorruptSessionError,
            SessionValidationError,
            OSError,
        ) as exc:
            log.warning(
                "journal projection skipped open-turn repair for %s: %s",
                session_id,
                type(exc).__name__,
            )
            return False
        if getattr(outcome, "status", "") != "repaired":
            return False
        log.info(
            "journal projection repaired %d open-turn closer event(s) for %s",
            getattr(outcome, "appended", 0),
            session_id,
        )
        return True

    def project_session(
        self,
        record: BookRecord,
        session_id: str,
        *,
        dry_run: bool = False,
    ) -> SessionProjection:
        with self._write_lock:
            state, _status = self._load_state(record)
            journal = JournalStore(record.knowledge_root / JOURNAL_FILE_NAME)
            existing_ids = {entry.id for entry in journal.entries()}
            cursor = state.get(session_id)
            outcome = self._project_session_core(
                record,
                session_id,
                cursor,
                existing_ids,
                allow_repair=not dry_run,
            )
            if outcome.skipped:
                if outcome.skipped in ("deleted", "missing") and session_id in state:
                    state.pop(session_id, None)
                    if not dry_run:
                        self._save_state(record, state)
                return outcome
            if dry_run or outcome.cursor is None:
                return outcome
            if outcome.entries:
                outcome.appended = journal.append_many(outcome.entries)
            if outcome.cursor != cursor:
                state[session_id] = outcome.cursor
                self._save_state(record, state)
            return outcome

    def _book_sessions(
        self, book_id: str, warnings: list[str]
    ) -> list[tuple[str, SessionHeader]]:
        found: list[tuple[int, str, SessionHeader]] = []
        for session_id in self.persistence.list_ids():
            if self._is_tombstoned(session_id):
                continue
            try:
                header = self.persistence.read_header(session_id)
            except (
                SessionNotFoundError,
                CorruptSessionError,
                SessionValidationError,
                OSError,
            ) as exc:
                warnings.append(
                    f"跳过无法读取的会话 {session_id}：{type(exc).__name__}"
                )
                continue
            if str(header.metadata.get("bookId") or "") != book_id:
                continue
            if _is_child_session(header):
                continue
            found.append((header.created_at, session_id, header))
        found.sort(key=lambda item: (item[0], item[1]))
        return [(session_id, header) for _, session_id, header in found]

    def _archive_entries(
        self, record: BookRecord, entries: list[JournalEntry]
    ) -> None:
        grouped: dict[str, list[JournalEntry]] = {}
        for entry in entries:
            grouped.setdefault(
                _archive_key(entry.corpus_fingerprint), []
            ).append(entry)
        archive_root = record.knowledge_root / JOURNAL_ARCHIVE_DIR
        for key, group in grouped.items():
            JournalStore(archive_root / f"{key}.jsonl").append_many(group)

    @staticmethod
    def _is_stale(entry: JournalEntry, current_fingerprint: str) -> bool:
        return bool(current_fingerprint) and bool(
            entry.corpus_fingerprint
        ) and entry.corpus_fingerprint != current_fingerprint

    def _cursor_repair(
        self,
        record: BookRecord,
        entries_before: list[JournalEntry],
        removed_ids: set[str],
        *,
        write: bool,
    ) -> tuple[str, str] | None:
        if not removed_ids:
            return None
        path = record.knowledge_root / LIBRARIAN_STATE_NAME
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            log.warning(
                "librarian state for %s is unreadable; cursor not repaired",
                record.id,
            )
            return None
        if not isinstance(data, dict):
            return None
        cursor = str(data.get("last_journal_id") or "")
        if not cursor or cursor not in removed_ids:
            return None
        index = next(
            (
                position
                for position, entry in enumerate(entries_before)
                if entry.id == cursor
            ),
            None,
        )
        if index is None:
            return None
        new_cursor = ""
        for entry in reversed(entries_before[:index]):
            if entry.id not in removed_ids:
                new_cursor = entry.id
                break
        data["last_journal_id"] = new_cursor
        if write:
            write_json_atomic(path, data)
        return cursor, new_cursor

    def delete_session(self, record: BookRecord, session_id: str) -> int:
        with self._write_lock:
            with self._cond:
                for key in [key for key in self._pending if key[1] == session_id]:
                    self._pending.pop(key, None)
            journal = JournalStore(record.knowledge_root / JOURNAL_FILE_NAME)
            entries_before = journal.entries()
            removed_ids = {
                entry.id
                for entry in entries_before
                if entry.session_id == session_id
            }
            removed = (
                journal.remove_entries(removed_ids) if removed_ids else 0
            )
            self._cursor_repair(
                record,
                entries_before,
                removed_ids,
                write=True,
            )
            state, status = self._load_state(record)
            if status == "ok" and session_id in state:
                state.pop(session_id, None)
                self._save_state(record, state)
            return removed

    def reconcile_book(
        self,
        record: BookRecord,
        *,
        dry_run: bool = False,
        batch_size: int = 50,
    ) -> BookProjectionReport:
        fingerprint = str(record.corpus_fingerprint or "")
        report = BookProjectionReport(
            book_id=record.id,
            fingerprint=fingerprint,
            enabled=self.enabled,
            dry_run=dry_run,
        )
        with self._write_lock:
            state, status = self._load_state(record)
            report.state_rebuilt = status == "corrupt"
            journal = JournalStore(record.knowledge_root / JOURNAL_FILE_NAME)
            entries_before = journal.entries()
            tombstoned = [
                entry
                for entry in entries_before
                if self._is_tombstoned(entry.session_id)
            ]
            stale = [
                entry
                for entry in entries_before
                if not self._is_tombstoned(entry.session_id)
                and self._is_stale(entry, fingerprint)
            ]
            removed_ids = {entry.id for entry in tombstoned} | {
                entry.id for entry in stale
            }
            kept_ids = {
                entry.id
                for entry in entries_before
                if entry.id not in removed_ids
            }
            if not report.enabled and not dry_run:
                return report
            state_dirty = report.state_rebuilt
            for session_id in list(state):
                if self._is_tombstoned(session_id):
                    state.pop(session_id)
                    state_dirty = True
            report.archived_entries = len(stale)
            report.tombstone_entries_removed = len(tombstoned)
            if removed_ids:
                repair = self._cursor_repair(
                    record,
                    entries_before,
                    removed_ids,
                    write=not dry_run,
                )
                if repair is not None:
                    report.cursor_repaired = True
                    report.cursor_before, report.cursor_after = repair
            if not dry_run and removed_ids:
                if stale:
                    self._archive_entries(record, stale)
                removed = journal.remove_entries(removed_ids)
                if removed != len(removed_ids):
                    log.warning(
                        "journal reconcile: removed %d of %d entries for %s",
                        removed,
                        len(removed_ids),
                        record.id,
                    )
            sessions = self._book_sessions(record.id, report.warnings)
            report.sessions = len(sessions)
            batch_size = max(1, int(batch_size))
            for start in range(0, len(sessions), batch_size):
                batch = sessions[start : start + batch_size]
                batch_new: list[JournalEntry] = []
                updates: dict[str, SessionCursor] = {}
                for session_id, _header in batch:
                    cursor = state.get(session_id)
                    outcome = self._project_session_core(
                        record,
                        session_id,
                        cursor,
                        kept_ids,
                        allow_repair=not dry_run,
                    )
                    report.events_scanned += outcome.events_scanned
                    report.bytes_read += outcome.bytes_read
                    if outcome.skipped:
                        report.sessions_skipped += 1
                        if outcome.warning:
                            report.warnings.append(
                                f"跳过会话 {session_id}：{outcome.warning}"
                            )
                        continue
                    report.sessions_processed += 1
                    if outcome.full:
                        report.full_projections += 1
                    report.entries_new += len(outcome.entries)
                    report.entries_existing += outcome.entries_existing
                    changed = bool(outcome.entries)
                    if outcome.cursor is not None and outcome.cursor != cursor:
                        updates[session_id] = outcome.cursor
                        changed = True
                    if changed:
                        report.sessions_changed += 1
                    batch_new.extend(outcome.entries)
                if dry_run:
                    continue
                if batch_new:
                    report.entries_appended += journal.append_many(batch_new)
                if updates:
                    state.update(updates)
                    state_dirty = True
                if state_dirty:
                    self._save_state(record, state)
                    state_dirty = False
            if not dry_run and state_dirty:
                self._save_state(record, state)
            if not dry_run and (
                report.entries_appended
                or report.archived_entries
                or report.tombstone_entries_removed
                or report.state_rebuilt
            ):
                try:
                    KnowledgeDB(record.knowledge_root).sync()
                except Exception:
                    log.warning(
                        "journal reconcile: KnowledgeDB sync failed for %s",
                        record.id,
                        exc_info=True,
                    )
                    report.warnings.append("KnowledgeDB 同步失败，读取时会重试")
            return report


__all__ = [
    "BookProjectionReport",
    "JOURNAL_ARCHIVE_DIR",
    "JOURNAL_FILE_NAME",
    "JOURNAL_PROJECTION_ENV",
    "JOURNAL_STATE_NAME",
    "JournalProjector",
    "SessionCursor",
    "SessionProjection",
    "journal_projection_enabled",
]
