from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Sequence

from ..harness.session import (
    SessionHeader,
)
from ..harness.session.titles import (
    normalise_title,
    title_from_events,
)
from ..harness.session.types import (
    CorruptSessionError,
    SessionNotFoundError,
    SessionValidationError,
    UnsupportedSessionVersionError,
)

from .runtime_support import (
    _events_need_resume,
    _session_summary,
)
from .session_index import SessionIndexEntry, file_signature

from .errors import LocalError, LocalValidationError

log = logging.getLogger(__name__)


class RuntimeIndexMixin:
    def _session_index_path(self, session_id: str) -> Path:
        return self._session_index.path(session_id)

    def _stored_title(self, header: SessionHeader) -> str:
        max_chars = self.settings.title_max_chars
        override = self._session_titles.get(header.id)
        if isinstance(override, str) and override.strip():
            return normalise_title(override, max_chars)
        return normalise_title(header.metadata.get("title") or "", max_chars)

    def rename_session(self, session_id: str, title: str) -> dict[str, Any]:
        if not isinstance(title, str):
            raise LocalValidationError("title must be a string")
        cleaned = " ".join(title.split())
        if not cleaned:
            raise LocalValidationError("title must not be empty")
        max_chars = self.settings.title_max_chars
        if len(cleaned) > max_chars:
            raise LocalValidationError(
                f"title must be at most {max_chars} characters"
            )
        self._require_header(session_id)
        try:
            self._session_titles.set(session_id, cleaned)
        except OSError as exc:
            raise LocalError(
                "failed to persist session title", code="SESSION_RENAME_FAILED"
            ) from exc
        with self._lock:
            self._data_version += 1
            self._list_cache_version = -1
        slot = self._registry.loaded(session_id)
        if slot is not None:
            self._write_session_index(slot.handle.session)
        return self.get_session(session_id)

    def _summarize_session_events(
        self,
        header: SessionHeader,
        inherited_event_count: int,
        events: Sequence[Any],
    ) -> tuple[str, bool, int, int]:
        max_chars = self.settings.title_max_chars
        title = self._stored_title(header)
        if not title:
            title = (
                title_from_events(events, max_chars=max_chars) or "New chat"
            )
        needs_resume = _events_need_resume(
            header, inherited_event_count, events
        )
        updated_at = events[-1].time if events else header.created_at
        return title, needs_resume, len(events), updated_at

    def _write_session_index(self, session: Any) -> None:
        try:
            with self._lock:
                state = self._states.get(session.id)
            if state is not None:
                title, needs_resume, event_count, updated_at = (
                    self._slot_summary(state)
                )
            else:
                events = session.persisted_events
                title, needs_resume, event_count, updated_at = (
                    self._summarize_session_events(
                        session.header,
                        session.inherited_event_count,
                        events,
                    )
                )
            with self._file_lock:
                signature = file_signature(self.persistence.path(session.id))
            if signature is None:
                return
            self._session_index.write(
                session.id,
                signature,
                SessionIndexEntry(
                    title=title,
                    needs_resume=needs_resume,
                    event_count=event_count,
                    updated_at=updated_at,
                ),
            )
        except Exception:
            log.warning(
                "failed to update session summary index for %s",
                session.id,
                exc_info=True,
            )

    def _unloaded_listing(
        self, header: SessionHeader, session_id: str
    ) -> tuple[str, bool, int, int] | None:
        path = self.persistence.path(session_id)
        with self._file_lock:
            signature = file_signature(path)
        if signature is None:
            return None
        indexed = self._session_index.read(session_id, signature)
        if indexed is not None:
            title = indexed.title
            override = self._session_titles.get(session_id)
            if isinstance(override, str) and override.strip():
                title = normalise_title(override, self.settings.title_max_chars)
            return (
                title,
                indexed.needs_resume,
                indexed.event_count,
                indexed.updated_at,
            )
        started_signature = signature
        with self._file_lock:
            try:
                handle = self.persistence.open(
                    session_id, access="read"
                )
            except SessionNotFoundError:
                return None
            try:
                session = handle.session
                events = session.persisted_events
                listing = self._summarize_session_events(
                    header,
                    session.inherited_event_count,
                    events,
                )
            finally:
                handle.close()
        with self._file_lock:
            latest = file_signature(path)
        if latest == started_signature:
            title, needs_resume, event_count, updated_at = listing
            self._session_index.write(
                session_id,
                latest,
                SessionIndexEntry(
                    title=title,
                    needs_resume=needs_resume,
                    event_count=event_count,
                    updated_at=updated_at,
                ),
            )
        return listing

    def list_sessions(self) -> list[dict[str, Any]]:
        with self._lifecycle:
            sessions, _errors = self._list_sessions_and_errors_locked()
            return sessions

    def list_sessions_report(self) -> dict[str, Any]:
        with self._lifecycle:
            sessions, errors = self._list_sessions_and_errors_locked()
            return {"sessions": sessions, "errors": errors}

    def _list_sessions_and_errors_locked(
        self,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        with self._lock:
            version = self._data_version
            if self._list_cache_version == version:
                return (
                    [dict(item) for item in self._list_cache],
                    [dict(item) for item in self._list_errors_cache],
                )
        out: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        with self._file_lock:
            session_ids = self.persistence.list_ids()
        for session_id in session_ids:
            try:
                with self._file_lock:
                    header = self.persistence.read_header(session_id)
                if header.origin == "subagent":
                    continue
                with self._lock:
                    if session_id in self._deleting:
                        continue
                    state = self._states.get(session_id)
                    extra = self._policy_view_fields(header)
                if state is not None:
                    title, needs_resume, event_count, updated_at = (
                        self._slot_summary(state)
                    )
                    with self._lock:
                        status = state.status
                    out.append(
                        _session_summary(
                            session_id=session_id,
                            title=title,
                            created_at=header.created_at,
                            updated_at=updated_at,
                            event_count=event_count,
                            status=status,
                            needs_resume=needs_resume,
                            extra=extra,
                        )
                    )
                    continue
                listing = self._unloaded_listing(header, session_id)
                if listing is None:
                    continue
                title, needs_resume, event_count, updated_at = listing
                with self._lock:
                    if session_id in self._deleting:
                        continue
                out.append(
                    _session_summary(
                        session_id=session_id,
                        title=title,
                        created_at=header.created_at,
                        updated_at=updated_at,
                        event_count=event_count,
                        status="idle",
                        needs_resume=needs_resume,
                        extra=extra,
                    )
                )
            except SessionNotFoundError:
                continue
            except UnsupportedSessionVersionError as exc:
                log.warning(
                    "skipping unsupported-version session in listing %s: %s",
                    session_id,
                    exc,
                )
                errors.append(
                    {
                        "id": session_id,
                        "code": "SESSION_VERSION_UNSUPPORTED",
                        "message": "会话文件版本不受支持，未在列表中显示。",
                    }
                )
            except (CorruptSessionError, SessionValidationError) as exc:
                log.warning(
                    "skipping corrupt session in listing %s: %s",
                    session_id,
                    exc,
                )
                errors.append(
                    {
                        "id": session_id,
                        "code": "SESSION_CORRUPT",
                        "message": "会话文件损坏或无法读取，未在列表中显示。",
                    }
                )
            except (ValueError, RuntimeError, OSError) as exc:
                log.warning(
                    "skipping unreadable session in listing %s: %s",
                    session_id,
                    exc,
                    exc_info=True,
                )
                errors.append(
                    {
                        "id": session_id,
                        "code": "SESSION_CORRUPT",
                        "message": "会话文件损坏或无法读取，未在列表中显示。",
                    }
                )
        out.sort(key=lambda item: (item["updatedAt"], item["createdAt"]), reverse=True)
        errors.sort(key=lambda item: item["id"])
        with self._lock:
            self._list_cache = [dict(item) for item in out]
            self._list_errors_cache = [dict(item) for item in errors]
            self._list_cache_version = version
        return [dict(item) for item in out], [dict(item) for item in errors]

