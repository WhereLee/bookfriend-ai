from __future__ import annotations

import logging
from typing import Any, Callable, Sequence

from ..harness.agent import (
    Agent,
    ToolStep,
)
from ..harness.jobs import (
    JobError,
    public_job,
)
from ..harness.meter import TokenMeter, estimate_messages
from ..harness.session import (
    SessionHeader,
)
from ..harness.session.read_model import SessionProjection
from ..harness.session.types import SessionNotFoundError
from ..harness.session.titles import (
    normalise_title,
    title_from_events,
)
from ..harness.session.views import (
    annotate_interrupted_messages,
    interrupted_draft_from_events,
    presentations_from_events,
    usage_from_events,
)
from .config import (
    SUBAGENT_RESULT_PREVIEW_CHARS,
)
from .errors import (
    LocalError,
    LocalValidationError,
    job_error_code,
)

from .runtime_support import (
    _blocks_text,
    _catalog_entry,
    _message_text,
    view_derived_fields,
)
from .session_runtime import SessionSlot as _SessionState

log = logging.getLogger(__name__)


class RuntimeViewsMixin:
    def _title(
        self,
        header: SessionHeader,
        load_events: Callable[[], Sequence[Any]],
    ) -> str:
        max_chars = self.settings.title_max_chars
        title = normalise_title(header.metadata.get("title") or "", max_chars)
        if title:
            return title
        try:
            events = load_events()
        except Exception:
            return "New chat"
        try:
            return title_from_events(events, max_chars=max_chars) or "New chat"
        except Exception:
            return "New chat"

    def _pending_items(self, state: _SessionState) -> list[dict[str, Any]]:
        if state.agent is None:
            return []
        inbox = state.agent.inbox
        messages = [*inbox.next_step, *inbox.next_turn]
        items: list[dict[str, Any]] = []
        for message in messages:
            if not isinstance(message, dict):
                continue
            items.append(
                {
                    "id": message.get("id"),
                    "role": "user",
                    "text": _message_text(message),
                }
            )
        return items

    def _context_meter(self, state: _SessionState, agent: Agent) -> TokenMeter:
        registry = agent.registry
        allow = agent.options.tool_filter
        allowed = None if allow is None else frozenset(allow)
        signature = tuple(
            (tool.name, id(tool))
            for tool in registry.get_all()
            if allowed is None or tool.name in allowed
        )
        if state.context_tool_key != signature or state.context_tool_meter is None:
            state.context_tool_key = signature
            state.context_tool_meter = TokenMeter(
                ToolStep.capture(registry, allow).tool_schemas()
            )
        return state.context_tool_meter

    def _context_tokens(self, state: _SessionState) -> int | None:
        if state.meter is None or state.agent is None:
            return None
        session = state.handle.session
        meter = self._context_meter(state, state.agent)
        key = (
            session.seq,
            session.surface_generation,
            state.status,
            state.context_tool_key,
        )
        if state.context_key == key:
            return state.context_tokens
        if state.status == "running" and state.context_tokens is not None:
            return state.context_tokens
        try:
            pending = list(state.agent.inbox.next_step)
            next_turn = state.agent.inbox.next_turn
            if next_turn:
                pending.append(next_turn[0])
            extra_tokens = estimate_messages(pending) if pending else 0
            tokens = meter.measure(session).total + extra_tokens
        except Exception:
            tokens = None
        state.context_key = key
        state.context_tokens = tokens
        return tokens

    def _read_events(self, session_id: str) -> list[Any]:
        with self._lock:
            state = self._states.get(session_id)
        if state is not None:
            return list(state.handle.session.events)
        handle = self.persistence.open(session_id, access="read")
        try:
            return list(handle.session.events)
        finally:
            handle.close()

    def _catalog_entries(self, events: Sequence[Any]) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        for event in events:
            entry = _catalog_entry(event)
            if entry is None or entry["childId"] in seen:
                continue
            seen.add(entry["childId"])
            entries.append(entry)
        return entries

    def _summarize_child_events(
        self, events: Sequence[Any]
    ) -> dict[str, Any]:
        status = "unknown"
        started_at = None
        ended_at = None
        stop_reason = None
        diagnostic = None
        interrupted = False
        last_text = ""
        for event in events:
            data = event.data
            if event.type == "subagent/start":
                status = "running"
                started_at = event.time
                ended_at = None
                stop_reason = None
                diagnostic = None
            elif event.type == "subagent/end":
                stop_reason = data.get("stopReason") or "ended"
                status = stop_reason
                ended_at = event.time
                diagnostic = data.get("diagnostic")
                last = data.get("lastAssistantMessage")
                if isinstance(last, list):
                    text = _blocks_text(last)
                    if text:
                        last_text = text
            elif event.type == "assistant/message":
                message = data.get("message")
                if isinstance(message, dict):
                    text = _message_text(message)
                    if text:
                        last_text = text
            elif event.type == "turn/end":
                reason = data.get("reason")
                if isinstance(reason, dict) and reason.get("kind") == "interrupted":
                    interrupted = True
        return {
            "status": status,
            "startedAt": started_at,
            "endedAt": ended_at,
            "stopReason": stop_reason,
            "diagnostic": diagnostic,
            "interrupted": interrupted,
            "resultText": last_text,
        }

    def _missing_child_summary(self) -> dict[str, Any]:
        return {
            "status": "missing",
            "startedAt": None,
            "endedAt": None,
            "stopReason": None,
            "diagnostic": None,
            "interrupted": False,
            "resultText": "",
        }

    def _subagent_result_preview(self, text: str) -> str:
        limit = SUBAGENT_RESULT_PREVIEW_CHARS
        if len(text) <= limit:
            return text
        return text[: limit - 1].rstrip() + "…"

    def _summary_payload(
        self,
        parent_id: str,
        entry: dict[str, Any],
        fields: dict[str, Any],
        *,
        full_result: bool,
    ) -> dict[str, Any]:
        result_text = fields["resultText"]
        return {
            **entry,
            "parentSessionId": parent_id,
            "status": fields["status"],
            "startedAt": fields["startedAt"],
            "endedAt": fields["endedAt"],
            "stopReason": fields["stopReason"],
            "diagnostic": fields["diagnostic"],
            "interrupted": fields["interrupted"],
            "resultText": (
                result_text
                if full_result
                else self._subagent_result_preview(result_text)
            ),
        }

    def _subagent_summary(
        self,
        parent_id: str,
        entry: dict[str, Any],
        *,
        full_result: bool = False,
    ) -> dict[str, Any]:
        child_id = entry["childId"]
        with self._lock:
            fields = self._subagent_summary_cache.get(child_id)
        if fields is None:
            try:
                handle = self.persistence.open(child_id, access="read")
            except SessionNotFoundError:
                return self._summary_payload(
                    parent_id,
                    entry,
                    self._missing_child_summary(),
                    full_result=full_result,
                )
            try:
                try:
                    fields = self._summarize_child_events(handle.session.events)
                except (KeyError, TypeError, ValueError) as exc:
                    raise LocalError(
                        "子会话记录读取失败，请稍后重试。",
                        code="STATE_READ_FAILED",
                    ) from exc
            finally:
                handle.close()
            with self._lock:
                self._subagent_summary_cache[child_id] = fields
        return self._summary_payload(
            parent_id, entry, fields, full_result=full_result
        )

    def subagents_info(
        self,
        session_id: str,
        events: Sequence[Any] | None = None,
        *,
        catalog: Sequence[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if self.subagents is None:
            return {"enabled": False, "capacity": None, "subagents": []}
        if catalog is None:
            if events is None:
                events = self._read_events(session_id)
            catalog = self._catalog_entries(events)
        children = [
            self._subagent_summary(session_id, entry)
            for entry in catalog
        ]
        capacity = self.subagents.capacity_snapshot()
        capacity["forSession"] = self.subagents.active_for_root(session_id)
        return {
            "enabled": True,
            "capacity": capacity,
            "subagents": children,
        }

    def jobs_info(self, session_id: str) -> dict[str, Any]:
        if self.jobs is None:
            return {"enabled": False, "jobs": []}
        jobs: list[dict[str, Any]] = []
        for view in self.jobs.list(session_id):
            try:
                jobs.append(public_job(view))
            except (KeyError, TypeError, ValueError) as exc:
                raise LocalError(
                    "任务状态读取失败，请稍后重试。",
                    code="STATE_READ_FAILED",
                ) from exc
        return {"enabled": True, "jobs": jobs}

    def kill_job(
        self,
        session_id: str,
        job_id: str,
        reason: str | None = None,
    ) -> dict[str, Any]:
        self.require_session_access(session_id)
        if self.jobs is None:
            raise LocalError(
                "background jobs are disabled",
                code="JOBS_DISABLED",
            )
        try:
            outcome = self.jobs.kill(job_id, session_id, reason)
            view = self.jobs.get(job_id, session_id)
        except JobError as exc:
            raise LocalError(
                exc.message,
                code=job_error_code(exc.code),
            ) from exc
        return {
            "sessionId": session_id,
            "outcome": outcome,
            "job": public_job(view),
        }

    def orchestration_info(self) -> dict[str, Any]:
        settings = self.settings
        return {
            "jobs": {
                "enabled": self.jobs is not None,
                "maxConcurrentTotal": settings.job_max_concurrent_total,
                "maxConcurrentPerOwner": settings.job_max_concurrent_per_owner,
            },
            "subagents": {
                "enabled": self.subagents is not None,
                "maxActive": settings.subagent_max_active,
                "maxDepth": settings.subagent_max_depth,
                "maxActiveTotal": settings.subagent_max_active_total,
                "active": (
                    self.subagents.active_total()
                    if self.subagents is not None
                    else 0
                ),
            },
        }

    def get_subagent(
        self, parent_id: str, child_id: str
    ) -> dict[str, Any]:
        events = self._read_events(parent_id)
        entry = next(
            (
                item
                for item in self._catalog_entries(events)
                if item["childId"] == child_id
            ),
            None,
        )
        if entry is None:
            raise LocalError(
                "subagent was not started by this session",
                code="SUBAGENT_NOT_FOUND",
            )
        try:
            handle = self.persistence.open(child_id, access="read")
        except Exception as exc:
            raise LocalError(
                f"subagent session is unavailable: {child_id}",
                code="SUBAGENT_NOT_FOUND",
            ) from exc
        try:
            session = handle.session
            summary = self._summary_payload(
                parent_id,
                entry,
                self._summarize_child_events(session.events),
                full_result=True,
            )
            return {
                "childId": child_id,
                "parentSessionId": parent_id,
                "title": entry["label"] or entry["name"],
                "run": summary,
                "messages": annotate_interrupted_messages(
                    session.events, session.derive_messages()
                ),
                "presentations": presentations_from_events(session.events),
                "usage": usage_from_events(session.events),
                "interruptedDraft": interrupted_draft_from_events(session.events),
            }
        finally:
            handle.close()

    def _view_title(
        self, header: SessionHeader, projection: SessionProjection
    ) -> str:
        max_chars = self.settings.title_max_chars
        title = normalise_title(header.metadata.get("title") or "", max_chars)
        if title:
            return title
        raw = projection.title_text or ""
        if raw:
            title = normalise_title(raw, max_chars)
            if title:
                return title
        return "New chat"

    def _session_view(self, state: _SessionState) -> dict[str, Any]:
        session = state.handle.session
        window = self.settings.session_message_window
        with self._lock:
            stream_seq = self._stream_seq
            live_text = state.live_text
            status = state.status
            projection = state.projection
            if not isinstance(projection, SessionProjection):
                projection = SessionProjection(session.snapshot()[1])
                state.projection = projection
            event_count = projection.event_count
            page = projection.page(limit=window)
            messages = [
                {**message, "anchorSeq": anchor}
                for message, anchor in zip(page.messages, page.anchors)
            ]
            presentations = projection.presentations_for(
                page.messages, include_running=True
            )
            usage = projection.usage()
            draft = projection.interrupted_draft()
            last_turn_error = projection.last_turn_error
            retry_state = dict(state.retry_state) if isinstance(state.retry_state, dict) else None
            updated_at = projection.updated_at or session.header.created_at
            catalog = tuple(state.catalog_entries)
        title = self._view_title(session.header, projection)
        pending = self._pending_items(state)
        fields = view_derived_fields(
            self.settings,
            self._effective,
            model_configured=self.model_configured,
        )
        busy = state.agent.busy if state.agent is not None else False
        view: dict[str, Any] = {
            "id": session.id,
            "title": title,
            "createdAt": session.header.created_at,
            "updatedAt": updated_at,
            "status": status,
            "busy": busy,
            "messages": messages,
            "messagesTotal": page.total,
            "hasEarlierMessages": page.has_earlier,
            "nextBefore": page.next_before,
            "messageWindow": window,
            "eventCount": event_count,
            "streamSeq": stream_seq,
            "liveText": live_text,
            "interruptedDraft": draft,
            "lastTurnError": last_turn_error,
            "lastFallback": projection.last_fallback,
            "retryState": retry_state,
            "presentations": presentations,
            "usage": usage,
            "pendingApprovals": self.approval_broker.pending(session.id),
            "circuit": self.circuit_metrics(),
            "instructions": self.instructions_info(),
            "jobs": self.jobs_info(session.id),
            "subagents": self.subagents_info(session.id, catalog=catalog),
            "pendingInputs": pending,
            "needsResume": (
                not busy
                and status != "running"
                and bool(pending)
            ),
            "contextTokens": self._context_tokens(state),
            "contextWindow": fields["contextWindow"],
            "compactEnabled": fields["compactEnabled"],
            "compactThresholdTokens": fields["compactThresholdTokens"],
            "compactRetainTokens": fields["compactRetainTokens"],
            "compactSummaryMaxTokens": fields["compactSummaryMaxTokens"],
            "headroomTokens": fields["headroomTokens"],
            "modelConfigured": fields["modelConfigured"],
        }
        for key, value in self._policy_view_fields(session.header).items():
            if key not in view:
                view[key] = value
        return view

    def get_session_messages(
        self,
        session_id: str,
        *,
        before: int | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        window = self.settings.session_message_window
        if before is not None and (
            isinstance(before, bool) or not isinstance(before, int) or before < 0
        ):
            raise LocalValidationError("before must be a non-negative integer")
        if limit is None:
            page_limit = window
        elif (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not (1 <= limit <= window)
        ):
            raise LocalValidationError(
                f"limit must be between 1 and {window}"
            )
        else:
            page_limit = limit
        with self._registry.lease(session_id) as state:
            with self._lock:
                projection = state.projection
                if not isinstance(projection, SessionProjection):
                    projection = SessionProjection(
                        state.handle.session.snapshot()[1]
                    )
                    state.projection = projection
                page = projection.page(limit=page_limit, before=before)
                presentations = projection.presentations_for(
                    page.messages, include_running=False
                )
                event_count = projection.event_count
                stream_seq = self._stream_seq
                resolved_id = state.handle.id
                window = self.settings.session_message_window
        messages = [
            {**message, "anchorSeq": anchor}
            for message, anchor in zip(page.messages, page.anchors)
        ]
        return {
            "sessionId": resolved_id,
            "messages": messages,
            "presentations": presentations,
            "messagesTotal": page.total,
            "hasEarlierMessages": page.has_earlier,
            "nextBefore": page.next_before,
            "cursorStale": page.cursor_stale,
            "messageWindow": window,
            "eventCount": event_count,
            "streamSeq": stream_seq,
        }

    def _slot_summary(
        self, state: _SessionState
    ) -> tuple[str, bool, int, int]:
        session = state.handle.session
        with self._lock:
            projection = state.projection
            if not isinstance(projection, SessionProjection):
                projection = SessionProjection(session.snapshot()[1])
                state.projection = projection
            event_count = projection.event_count
            updated_at = projection.updated_at or session.header.created_at
            title = self._view_title(session.header, projection)
            status = state.status
        pending = self._pending_items(state)
        busy = state.agent.busy if state.agent is not None else False
        needs_resume = (
            not busy and status != "running" and bool(pending)
        )
        return title, needs_resume, event_count, updated_at

