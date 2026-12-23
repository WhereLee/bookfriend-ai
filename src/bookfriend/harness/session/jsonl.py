
from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Callable, Sequence

from ..standards import SESSION_ID_MAX_CHARS, SESSION_REPAIR_TAIL_BYTES
from .events import parse_event_record
from .persistence import SessionAccess, SessionHandle, SessionLease, SessionPersistence
from .repair import OpenTurnCloseCause, OpenTurnRepair, open_turn_closers
from .session import Session
from .types import (
    SESSION_FORMAT_VERSION,
    CorruptSessionError,
    SessionAlreadyExistsError,
    SessionAlreadyOwnedError,
    SessionClosedError,
    SessionEvent,
    SessionHeader,
    SessionNotFoundError,
    SessionReadOnlyError,
    SessionStat,
    SessionValidationError,
    UnsupportedSessionVersionError,
)

HEADER_TYPE = "session/header"
_SESSION_ID_RE = re.compile(
    rf"^[A-Za-z0-9][A-Za-z0-9_-]{{0,{SESSION_ID_MAX_CHARS - 1}}}$"
)

log = logging.getLogger(__name__)


def _validate_session_id(session_id: str) -> str:
    if not _SESSION_ID_RE.fullmatch(session_id):
        raise SessionValidationError(
            f"session id must be 1-{SESSION_ID_MAX_CHARS} chars of "
            "A-Z, a-z, 0-9, '_' or '-'"
        )
    return session_id


class _HeldLease:
    def __init__(self, manager: "InProcessLeaseManager", session_id: str):
        self._manager = manager
        self._session_id = session_id
        self._released = False

    @property
    def session_id(self) -> str:
        return self._session_id

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._manager._release(self._session_id)


class InProcessLeaseManager:

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: set[str] = set()

    def acquire(self, session_id: str) -> SessionLease:
        with self._lock:
            if session_id in self._held:
                raise SessionAlreadyOwnedError(
                    f"session {session_id!r} already has a write owner"
                )
            self._held.add(session_id)
        return _HeldLease(self, session_id)

    def _release(self, session_id: str) -> None:
        with self._lock:
            self._held.discard(session_id)


class _JsonlSink:
    def __init__(self, path: Path):
        self.path = path

    def append(self, events: Sequence[SessionEvent]) -> None:
        if not events:
            return
        lines = "".join(
            json.dumps(
                event.to_record(),
                ensure_ascii=False,
                separators=(",", ":"),
            )
            + "\n"
            for event in events
        )
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(lines)
            handle.flush()

    def flush(self) -> None:
        if not self.path.is_file():
            return
        with self.path.open("rb+") as handle:
            os.fsync(handle.fileno())

    def close(self) -> None:
        return None


class JsonlSessionHandle:
    def __init__(
        self,
        session: Session,
        access: SessionAccess,
        *,
        lease: SessionLease | None = None,
    ):
        self._session = session
        self._access = access
        self._lease = lease
        self._closed = False

    @property
    def session(self) -> Session:
        return self._session

    @property
    def access(self) -> SessionAccess:
        return self._access

    @property
    def id(self) -> str:
        return self._session.id

    @property
    def header(self) -> SessionHeader:
        return self._session.header

    @property
    def inherited_event_count(self) -> int:
        return self._session.inherited_event_count

    @property
    def persisted_event_count(self) -> int:
        self._assert_open()
        return self._session.persisted_event_count

    def _assert_open(self) -> None:
        if self._closed:
            raise SessionClosedError(f"session handle {self.id!r} is closed")

    def read(self, offset: int = 0, length: int | None = None) -> list[SessionEvent]:
        self._assert_open()
        if offset < 0:
            raise SessionValidationError("offset must be non-negative")
        if length is not None and length < 0:
            raise SessionValidationError("length must be non-negative")
        events = self._session.persisted_events
        end = len(events) if length is None else offset + length
        return list(events[offset:end])

    def append(self, events: Sequence[SessionEvent]) -> None:
        self._assert_open()
        if self._access != "write":
            raise SessionReadOnlyError(f"session {self.id!r} is open read-only")
        self._session.append_committed(events)

    def flush(self) -> None:
        self._assert_open()
        self._session.flush()

    def close(self) -> None:
        if self._closed:
            return
        try:
            self._session.close()
        finally:
            self._closed = True
            lease = self._lease
            self._lease = None
            if lease is not None:
                lease.release()


class JsonlSessionPersistence(SessionPersistence):

    def __init__(
        self,
        root: Path,
        *,
        leases: InProcessLeaseManager | None = None,
    ):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._leases = leases or InProcessLeaseManager()

    def path(self, session_id: str) -> Path:
        return self.root / f"{_validate_session_id(session_id)}.jsonl"

    def list_ids(self) -> list[str]:
        if not self.root.is_dir():
            return []
        out: list[str] = []
        for path in sorted(self.root.glob("*.jsonl")):
            session_id = path.stem
            try:
                _validate_session_id(session_id)
            except SessionValidationError:
                continue
            out.append(session_id)
        return out

    def file_signature(self, session_id: str) -> tuple[int, int] | None:
        path = self.path(session_id)
        try:
            stat = path.stat()
        except OSError:
            return None
        return stat.st_mtime_ns, stat.st_size

    def read_header(self, session_id: str) -> SessionHeader:
        _validate_session_id(session_id)
        path = self.path(session_id)
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                line = handle.readline()
        except OSError as exc:
            raise CorruptSessionError(
                f"cannot read session {session_id!r}: {exc}"
            ) from exc
        if not line:
            raise CorruptSessionError(f"session {session_id!r} is empty")
        try:
            header_record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise CorruptSessionError(
                f"invalid session header for {session_id!r}"
            ) from exc
        if not isinstance(header_record, dict) or header_record.get("type") != HEADER_TYPE:
            raise CorruptSessionError(f"not a session file: {path}")
        try:
            header = SessionHeader.from_record(header_record["header"])
        except (KeyError, TypeError, ValueError) as exc:
            raise CorruptSessionError(
                f"invalid session header for {session_id!r}: {exc}"
            ) from exc
        if header.version != SESSION_FORMAT_VERSION:
            raise UnsupportedSessionVersionError(
                f"session {session_id!r} format version {header.version}"
            )
        if header.id != session_id:
            raise CorruptSessionError(
                f"session id mismatch: header {header.id!r}, file {session_id!r}"
            )
        return header

    def create(
        self,
        header: SessionHeader,
        *,
        inherited_event_count: int | None = None,
        seed_events: Sequence[SessionEvent] = (),
    ) -> SessionHandle:
        path = self.path(header.id)
        if path.exists():
            raise SessionAlreadyExistsError(f"session {header.id!r} already exists")
        seed = list(seed_events)
        inherited = len(seed) if inherited_event_count is None else inherited_event_count
        if inherited < 0 or inherited > len(seed):
            raise SessionValidationError(
                "inherited_event_count must be between 0 and the seed length"
            )
        lease = self._leases.acquire(header.id)
        tmp = path.with_name(f"{path.name}.tmp")
        replaced = False
        try:
            self._write_header(tmp, header, inherited)
            if seed:
                _JsonlSink(tmp).append(seed)
            if path.exists():
                raise SessionAlreadyExistsError(
                    f"session {header.id!r} already exists"
                )
            os.replace(tmp, path)
            replaced = True
            session = Session(
                header,
                seed,
                inherited_event_count=inherited,
                sink=_JsonlSink(path),
            )
            return JsonlSessionHandle(session, "write", lease=lease)
        except Exception:
            lease.release()
            tmp.unlink(missing_ok=True)
            if replaced:
                self._quarantine_failed_create(path)
            raise

    def _quarantine_failed_create(self, path: Path) -> None:
        quarantine = path.with_name(
            f"{path.name}.rejected-{uuid.uuid4().hex[:8]}"
        )
        try:
            os.replace(path, quarantine)
        except OSError:
            log.error(
                "session create failed after writing %s and the log could "
                "not be quarantined; left in place",
                path,
                exc_info=True,
            )
            return
        log.error(
            "session create failed after writing %s; preserved as %s",
            path,
            quarantine,
        )

    def open(
        self,
        session_id: str,
        *,
        access: SessionAccess = "read",
    ) -> SessionHandle:
        _validate_session_id(session_id)
        if access not in ("read", "write"):
            raise SessionValidationError(f"unsupported session access: {access!r}")
        path = self.path(session_id)
        if not path.is_file():
            raise SessionNotFoundError(session_id)
        lease: SessionLease | None = None
        if access == "write":
            lease = self._leases.acquire(session_id)
        try:
            header, inherited, events, torn = self._read_file(path, session_id)
            if torn and access == "write":
                self._trim_torn_tail(path, header, inherited, events)
            if access == "read":
                closers = open_turn_closers(events)
                session = Session(
                    header,
                    [*events, *closers],
                    inherited_event_count=inherited,
                    persisted_event_count=len(events),
                    read_only=True,
                )
            else:
                session = Session(
                    header,
                    events,
                    inherited_event_count=inherited,
                    sink=_JsonlSink(path),
                    persisted_event_count=len(events),
                )
                closers = open_turn_closers(session.events)
                for closer in closers:
                    session.append(
                        closer.type,
                        closer.data,
                        surface_op=closer.surface_op,
                        source_event_seqs=closer.source_event_seqs,
                        time=closer.time,
                    )
                if closers:
                    session.flush()
            return JsonlSessionHandle(session, access, lease=lease)
        except Exception:
            if lease is not None:
                lease.release()
            raise

    def _tail_turn_closed(self, path: Path) -> bool:
        try:
            size = path.stat().st_size
            if size <= 0:
                return False
            with path.open("rb") as handle:
                position = size
                buffer = b""
                while True:
                    chunk_size = min(SESSION_REPAIR_TAIL_BYTES, position)
                    position -= chunk_size
                    handle.seek(position)
                    buffer = handle.read(chunk_size) + buffer
                    if not buffer.endswith(b"\n"):
                        return False
                    lines = buffer.split(b"\n")
                    start_index = 0 if position == 0 else 1
                    for raw in reversed(lines[start_index:]):
                        if not raw.strip():
                            continue
                        try:
                            record = json.loads(raw.decode("utf-8"))
                        except (UnicodeDecodeError, json.JSONDecodeError):
                            return False
                        if not isinstance(record, dict):
                            return False
                        event_type = record.get("type")
                        if event_type == HEADER_TYPE:
                            continue
                        if event_type == "turn/end":
                            return True
                        if event_type == "turn/start":
                            return False
                    if position == 0:
                        return True
        except OSError:
            return False

    def repair_open_turns(
        self,
        session_id: str,
        *,
        cause: OpenTurnCloseCause = "interrupted",
    ) -> OpenTurnRepair:
        _validate_session_id(session_id)
        path = self.path(session_id)
        if not path.is_file():
            return OpenTurnRepair(session_id, "missing")
        try:
            lease = self._leases.acquire(session_id)
        except SessionAlreadyOwnedError:
            return OpenTurnRepair(session_id, "busy")
        try:
            if not path.is_file():
                return OpenTurnRepair(session_id, "missing")
            self.read_header(session_id)
            if self._tail_turn_closed(path):
                return OpenTurnRepair(session_id, "clean")
            header, inherited, events, torn = self._read_file(path, session_id)
            closers = open_turn_closers(events, cause)
            if torn and not closers:
                return OpenTurnRepair(session_id, "torn")
            if torn:
                self._trim_torn_tail(path, header, inherited, events)
            if not closers:
                return OpenTurnRepair(session_id, "clean")
            expected_size = path.stat().st_size
            payload = "".join(
                json.dumps(
                    event.to_record(),
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                + "\n"
                for event in closers
            ).encode("utf-8")
            flags = os.O_WRONLY | os.O_APPEND | getattr(os, "O_CLOEXEC", 0)
            try:
                fd = os.open(path, flags)
            except FileNotFoundError:
                return OpenTurnRepair(session_id, "missing")
            try:
                if os.fstat(fd).st_size != expected_size:
                    return OpenTurnRepair(session_id, "busy")
                view = memoryview(payload)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        raise OSError(
                            "short write while repairing open turn"
                        )
                    view = view[written:]
                os.fsync(fd)
            finally:
                os.close(fd)
            return OpenTurnRepair(session_id, "repaired", tuple(closers))
        finally:
            lease.release()

    def repair_all_open_turns(
        self,
        *,
        skip: Callable[[str], bool] | None = None,
        cause: OpenTurnCloseCause = "interrupted",
    ) -> list[OpenTurnRepair]:
        results: list[OpenTurnRepair] = []
        for session_id in self.list_ids():
            if skip is not None and skip(session_id):
                continue
            try:
                results.append(
                    self.repair_open_turns(session_id, cause=cause)
                )
            except (CorruptSessionError, OSError) as exc:
                log.warning(
                    "failed to repair open turn for session %s: %s",
                    session_id,
                    exc,
                )
                results.append(OpenTurnRepair(session_id, "unreadable"))
        return results

    def stat(self, session_id: str) -> SessionStat | None:
        path = self.path(session_id)
        if not path.is_file():
            return None
        header, inherited, events, _torn = self._read_file(path, session_id)
        updated = events[-1].time if events else header.created_at
        return SessionStat(
            id=header.id,
            header=header,
            event_count=len(events),
            updated_at=updated,
        )

    def list(self, *, strict: bool = False) -> list[SessionStat]:
        out: list[SessionStat] = []
        for path in sorted(self.root.glob("*.jsonl")):
            try:
                stat = self.stat(path.stem)
            except (
                CorruptSessionError,
                UnsupportedSessionVersionError,
                SessionValidationError,
            ) as exc:
                if strict:
                    raise
                log.warning(
                    "skipping unreadable session %s: %s", path.stem, exc
                )
                continue
            except OSError:
                if path.is_file():
                    if strict:
                        raise
                    log.warning(
                        "skipping unreadable session %s", path.stem, exc_info=True
                    )
                continue
            if stat is not None:
                out.append(stat)
        return out

    def _write_header(
        self,
        path: Path,
        header: SessionHeader,
        inherited_event_count: int,
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "type": HEADER_TYPE,
            "header": header.to_record(),
            "inheritedEventCount": inherited_event_count,
        }
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _read_file(
        self,
        path: Path,
        expected_id: str,
    ) -> tuple[SessionHeader, int, list[SessionEvent], bool]:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            raise CorruptSessionError(f"cannot read session {expected_id!r}: {exc}") from exc
        if not lines:
            raise CorruptSessionError(f"session {expected_id!r} is empty")
        try:
            header_record = json.loads(lines[0])
        except json.JSONDecodeError as exc:
            raise CorruptSessionError(
                f"invalid session header for {expected_id!r}"
            ) from exc
        if not isinstance(header_record, dict) or header_record.get("type") != HEADER_TYPE:
            raise CorruptSessionError(f"not a session file: {path}")
        try:
            header = SessionHeader.from_record(header_record["header"])
        except (KeyError, TypeError, ValueError) as exc:
            raise CorruptSessionError(
                f"invalid session header for {expected_id!r}: {exc}"
            ) from exc
        if header.version != SESSION_FORMAT_VERSION:
            raise UnsupportedSessionVersionError(
                f"session {expected_id!r} format version {header.version}"
            )
        if header.id != expected_id:
            raise CorruptSessionError(
                f"session id mismatch: header {header.id!r}, file {expected_id!r}"
            )
        inherited = int(header_record.get("inheritedEventCount", 0))
        if inherited < 0:
            raise CorruptSessionError("inheritedEventCount must be non-negative")

        events: list[SessionEvent] = []
        torn = False
        for index, line in enumerate(lines[1:], start=0):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                if index == len(lines[1:]) - 1:
                    torn = True
                    break
                raise CorruptSessionError(
                    f"corrupt session event at line {index + 2}: {exc}"
                ) from exc
            try:
                event = parse_event_record(record)
            except (TypeError, ValueError, KeyError) as exc:
                raise CorruptSessionError(
                    f"invalid session event at line {index + 2}: {exc}"
                ) from exc
            if event.seq != len(events):
                raise CorruptSessionError(
                    f"session {expected_id!r} gap: expected seq {len(events)}, got {event.seq}"
                )
            events.append(event)
        return header, inherited, events, torn

    def _trim_torn_tail(
        self,
        path: Path,
        header: SessionHeader,
        inherited: int,
        events: list[SessionEvent],
    ) -> None:
        temp = path.with_name(path.name + ".tmp")
        try:
            with temp.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(
                    json.dumps(
                        {
                            "type": HEADER_TYPE,
                            "header": header.to_record(),
                            "inheritedEventCount": inherited,
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
                for event in events:
                    handle.write(
                        json.dumps(
                            event.to_record(),
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )
                        + "\n"
                    )
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, path)
        finally:
            if temp.exists():
                temp.unlink(missing_ok=True)


__all__ = [
    "HEADER_TYPE",
    "InProcessLeaseManager",
    "JsonlSessionHandle",
    "JsonlSessionPersistence",
]
