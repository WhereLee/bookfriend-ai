from __future__ import annotations

import json
import logging
import os
import uuid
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
    SessionValidationError,
    UnsupportedSessionVersionError,
)

from .runtime_support import (
    _events_need_resume,
    _session_summary,
)

log = logging.getLogger(__name__)


class RuntimeIndexMixin:
    def _session_index_path(self, session_id: str) -> Path:
        return self._session_index_dir / f"{session_id}.json"

    def _summarize_session_events(
        self,
        header: SessionHeader,
        inherited_event_count: int,
        events: Sequence[Any],
    ) -> tuple[str, bool, int, int]:
        max_chars = self.settings.title_max_chars
        title = normalise_title(
            header.metadata.get("title") or "", max_chars
        )
        if not title:
            try:
                title = title_from_events(
                    events, max_chars=max_chars
                ) or "New chat"
            except Exception:
                title = "New chat"
        needs_resume = _events_need_resume(
            header, inherited_event_count, events
        )
        updated_at = events[-1].time if events else header.created_at
        return title, needs_resume, len(events), updated_at

    def _write_session_index_payload(
        self,
        session_id: str,
        signature: tuple[int, int],
        title: str,
        needs_resume: bool,
        event_count: int,
        updated_at: int,
    ) -> None:
        try:
            self._session_index_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "signature": [signature[0], signature[1]],
                "title": title,
                "needsResume": needs_resume,
                "eventCount": event_count,
                "updatedAt": updated_at,
            }
            temp = self._session_index_dir / (
                f".{session_id}.{uuid.uuid4().hex[:8]}.tmp"
            )
            temp.write_text(
                json.dumps(payload, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(temp, self._session_index_path(session_id))
        except OSError:
            log.warning(
                "failed to persist session summary index for %s",
                session_id,
                exc_info=True,
            )

    def _write_session_index(self, session: Any) -> None:
        try:
            signature = self.persistence.file_signature(session.id)
            if signature is None:
                return
            events = session.persisted_events
            title, needs_resume, event_count, updated_at = (
                self._summarize_session_events(
                    session.header,
                    session.inherited_event_count,
                    events,
                )
            )
            self._write_session_index_payload(
                session.id,
                signature,
                title,
                needs_resume,
                event_count,
                updated_at,
            )
        except Exception:
            log.warning(
                "failed to update session summary index for %s",
                session.id,
                exc_info=True,
            )

    def _read_session_index(
        self, session_id: str, signature: tuple[int, int]
    ) -> tuple[str, bool, int, int] | None:
        try:
            payload = json.loads(
                self._session_index_path(session_id).read_text(
                    encoding="utf-8"
                )
            )
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        if (
            not isinstance(payload, dict)
            or payload.get("signature") != [signature[0], signature[1]]
        ):
            return None
        title = payload.get("title")
        needs_resume = payload.get("needsResume")
        event_count = payload.get("eventCount")
        updated_at = payload.get("updatedAt")
        if (
            not isinstance(title, str)
            or not isinstance(needs_resume, bool)
            or not isinstance(event_count, int)
            or isinstance(event_count, bool)
            or event_count < 0
            or not isinstance(updated_at, int)
            or isinstance(updated_at, bool)
        ):
            return None
        return title, needs_resume, event_count, updated_at

    def _unloaded_listing(
        self, header: SessionHeader, session_id: str
    ) -> tuple[str, bool, int, int] | None:
        with self._file_lock:
            signature = self.persistence.file_signature(session_id)
        if signature is None:
            return None
        indexed = self._read_session_index(session_id, signature)
        if indexed is not None:
            return indexed
        started_signature = signature
        with self._file_lock:
            try:
                handle = self.persistence.open(
                    session_id, access="read"
                )
            except (
                CorruptSessionError,
                UnsupportedSessionVersionError,
                SessionValidationError,
                OSError,
            ) as exc:
                log.warning(
                    "skipping unreadable session %s: %s",
                    session_id,
                    exc,
                )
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
        latest = self.persistence.file_signature(session_id)
        if latest == started_signature:
            title, needs_resume, event_count, updated_at = listing
            self._write_session_index_payload(
                session_id,
                latest,
                title,
                needs_resume,
                event_count,
                updated_at,
            )
        return listing

    def list_sessions(self) -> list[dict[str, Any]]:
        with self._lifecycle:
            return self._list_sessions_locked()

    def _list_sessions_locked(self) -> list[dict[str, Any]]:
        with self._lock:
            version = self._data_version
            if self._list_cache_version == version:
                return [dict(item) for item in self._list_cache]
        out: list[dict[str, Any]] = []
        with self._file_lock:
            session_ids = self.persistence.list_ids()
        for session_id in session_ids:
            try:
                with self._file_lock:
                    header = self.persistence.read_header(session_id)
            except (
                CorruptSessionError,
                UnsupportedSessionVersionError,
                SessionValidationError,
                OSError,
            ) as exc:
                log.warning(
                    "skipping unreadable session %s: %s",
                    session_id,
                    exc,
                )
                continue
            if header.origin == "subagent":
                continue
            with self._lock:
                if session_id in self._deleting:
                    continue
                state = self._states.get(session_id)
                extra = self._policy_view_fields(header)
            if state is not None:
                view = self._session_view(state)
                out.append(
                    _session_summary(
                        session_id=view["id"],
                        title=view["title"],
                        created_at=view["createdAt"],
                        updated_at=view["updatedAt"],
                        event_count=view["eventCount"],
                        status=view["status"],
                        needs_resume=view["needsResume"],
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
        out.sort(key=lambda item: (item["updatedAt"], item["createdAt"]), reverse=True)
        with self._lock:
            self._list_cache = [dict(item) for item in out]
            self._list_cache_version = version
        return out

