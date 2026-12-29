from __future__ import annotations

import logging
import queue
from typing import Any, Sequence

from ..harness.agent import (
    AgentLoop,
)
from ..harness.jobs import (
    JobRegistry,
    JobsNotifier,
    public_job,
    register_job_tools,
)
from ..harness.subagent import SubagentRuntime, register_subagent_tools
from ..harness.tools import (
    PreToolDecision,
)

from .runtime_support import (
    _catalog_entry,
    _default_pre_execute,
    _error_payload,
)
from .sse import SubscriptionBuffer as _Subscription
from ..harness.session.read_model import SessionProjection

log = logging.getLogger(__name__)


class RuntimeEventsMixin:
    def _agent_for_job(self, owner_id: str | None) -> Any | None:
        if not isinstance(owner_id, str) or not owner_id:
            return None
        with self._lock:
            state = self._states.get(owner_id)
        if state is not None and state.agent is not None:
            return state.agent
        if self.subagents is not None:
            return self.subagents.live_agent(owner_id)
        return None

    def _setup_jobs(self) -> None:
        if not self.settings.jobs_enabled:
            return
        self.jobs = JobRegistry(
            agents=self._agent_for_job,
            max_concurrent_per_owner=self.settings.job_max_concurrent_per_owner,
            max_concurrent_total=self.settings.job_max_concurrent_total,
        )
        self._jobs_detach = self.jobs.attach_controller()
        self.jobs_notifier = JobsNotifier(
            self.jobs,
            agents=self._agent_for_job,
        )
        register_job_tools(self.jobs, self.tools, notifier=self.jobs_notifier)
        self._job_event_unsubscribe = self.jobs.subscribe(self._on_job_event)

    def _setup_subagents(self) -> None:
        if (
            not self.settings.subagents_enabled
            or not self.model_configured
            or self.llm is None
            or self.route_plan is None
        ):
            return
        loop = AgentLoop(
            llm=self.llm,
            tool_registry=self.tools,
            prompt_assembler=self.prompt,
            approval=self._approval,
            pre_execute=self._pre_execute or self._local_pre_execute,
            post_execute=self._post_execute,
            persist_stream_events=True,
            circuit_breaker=self.circuit_breaker,
            tool_output_policy=self.tool_output_policy,
            tool_default_timeout_s=self.settings.tool_default_timeout_s,
        )
        self.subagents = SubagentRuntime(
            loop=loop,
            persistence=self.persistence,
            max_active_subagents=self.settings.subagent_max_active,
            max_depth=self.settings.subagent_max_depth,
            max_active_total=self.settings.subagent_max_active_total,
            allow_idle_wake=self._allow_subagent_wake,
        )
        self._subagent_tool_disposers = register_subagent_tools(
            self.tools, self.subagents
        )
        self._subagent_session_unsubscribe = self.subagents.add_session_listener(
            self._on_child_session
        )
        self._subagent_session_end_unsubscribe = (
            self.subagents.add_session_end_listener(self._on_child_session_end)
        )
        self.approval_broker.set_session_resolver(self._approval_session)

    def _approval_session(self, session_id: str) -> str:
        if self.subagents is not None:
            agent = self.subagents.live_agent(session_id)
            if agent is not None:
                try:
                    return self.subagents.root_of(agent).id
                except Exception:
                    return session_id
        return session_id

    def _on_job_event(self, event: dict[str, Any], owner_id: str | None) -> None:
        if self.jobs is None:
            return
        job = event.get("job")
        snapshot = None
        if isinstance(job, dict):
            try:
                snapshot = public_job(job)
            except Exception:
                snapshot = None
        if owner_id is None:
            targets = list(self._states)
        else:
            target = self._approval_session(owner_id)
            targets = [target] if target in self._states else []
        for session_id in targets:
            self._publish(
                session_id,
                {
                    "type": "job_event",
                    "sessionId": session_id,
                    "eventType": event.get("type"),
                    "job": snapshot,
                },
            )

    def _on_child_session(self, session: Any) -> None:
        parent_id = getattr(session.header, "parent_session", None)
        if not isinstance(parent_id, str) or not parent_id:
            return
        with self._lock:
            self._subagent_summary_cache.pop(session.id, None)

        def listener(
            events: list[Any],
            *,
            parent: str = parent_id,
            child: str = session.id,
        ) -> None:
            self._on_child_events(parent, child, events)

        remover = session.add_listener(listener)
        with self._lock:
            previous = self._child_listener_disposers.get(session.id)
            self._child_listener_disposers[session.id] = (parent_id, remover)
        if previous is not None:
            try:
                previous[1]()
            except Exception as exc:
                log.warning("child listener disposer failed: %s", type(exc).__name__, exc_info=True)
        self._publish(
            parent_id,
            {
                "type": "subagent_event",
                "sessionId": parent_id,
                "childId": session.id,
                "eventTypes": ["session"],
            },
        )

    def _on_child_session_end(self, session_id: str) -> None:
        with self._lock:
            entry = self._child_listener_disposers.pop(session_id, None)
        if entry is not None:
            try:
                entry[1]()
            except Exception as exc:
                log.warning("child listener disposer failed: %s", type(exc).__name__, exc_info=True)

    def _release_child_listeners(self, *, parent_id: str | None = None) -> None:
        with self._lock:
            if parent_id is None:
                entries = list(self._child_listener_disposers.values())
                self._child_listener_disposers.clear()
            else:
                entries = []
                for child_id, entry in list(
                    self._child_listener_disposers.items()
                ):
                    if entry[0] == parent_id:
                        entries.append(entry)
                        self._child_listener_disposers.pop(child_id, None)
        for _parent, remover in entries:
            try:
                remover()
            except Exception as exc:
                log.warning("child listener disposer failed: %s", type(exc).__name__, exc_info=True)

    def _on_child_events(
        self,
        parent_id: str,
        child_id: str,
        events: list[Any],
    ) -> None:
        summary_types = {
            "subagent/start",
            "subagent/end",
            "assistant/message",
            "turn/end",
        }
        if any(event.type in summary_types for event in events):
            with self._lock:
                self._subagent_summary_cache.pop(child_id, None)
        milestones = {
            "subagent/start",
            "subagent/end",
            "turn/start",
            "turn/end",
            "assistant/message",
            "tool/call",
            "tool/result",
        }
        kinds = [event.type for event in events if event.type in milestones]
        if not kinds:
            return
        self._publish(
            parent_id,
            {
                "type": "subagent_event",
                "sessionId": parent_id,
                "childId": child_id,
                "eventTypes": kinds,
            },
        )

    def _local_pre_execute(self, execution: Any) -> PreToolDecision:
        if execution.definition.name in self._orchestration_tool_names:
            return PreToolDecision("allow")
        return _default_pre_execute(execution)

    def _allow_subagent_wake(self, agent: Any) -> bool:
        with self._lock:
            state = self._states.get(getattr(agent, "id", None))
            return state is not None and state.agent is agent

    def _publish(self, session_id: str, payload: dict[str, Any]) -> None:
        with self._lock:
            self._stream_seq += 1
            message = {**payload, "seq": self._stream_seq}
            subscribers = tuple(self._subscribers.get(session_id, ()))
            for subscriber in subscribers:
                try:
                    subscriber.put_nowait(message)
                except queue.Full:
                    subscriber.overflow = True
                    bucket = self._subscribers.get(session_id)
                    if bucket is not None:
                        bucket.discard(subscriber)
                        if not bucket:
                            self._subscribers.pop(session_id, None)
                    notify = getattr(subscriber, "notify", None)
                    if callable(notify):
                        notify()

    def _close_subscribers(self, subscribers: Sequence[_Subscription]) -> None:
        if not subscribers:
            return
        with self._lock:
            self._stream_seq += 1
            message = {"type": "closed", "seq": self._stream_seq}
        for subscriber in subscribers:
            try:
                subscriber.put_nowait(message)
            except queue.Full:
                subscriber.overflow = True
                notify = getattr(subscriber, "notify", None)
                if callable(notify):
                    notify()

    def _on_status(self, session_id: str, status: str) -> None:
        if status == "idle":
            with self._lock:
                state = self._states.get(session_id)
            if state is not None:
                try:
                    state.handle.session.flush()
                except Exception:
                    log.warning("failed to flush session %s", session_id, exc_info=True)
                plan = self.route_plan
                if plan is not None:
                    self._sync_state_route(state, plan)
        retry_attempt: int | None = None
        with self._lock:
            state = self._states.get(session_id)
            if state is not None:
                state.status = status
                if status != "running":
                    state.live_text = ""
                if status == "idle":
                    retry_attempt = self._advance_retry_state_locked(state)
            self._data_version += 1
            self._publish(
                session_id,
                {"type": "status", "sessionId": session_id, "status": status},
            )
        if retry_attempt is not None:
            self._spawn_auto_retry(session_id, retry_attempt)

    def _on_live(self, session_id: str, payload: dict[str, Any]) -> None:
        with self._lock:
            state = self._states.get(session_id)
            if state is not None and payload.get("kind") == "text":
                delta = payload.get("delta")
                if isinstance(delta, str) and delta:
                    state.live_text += delta
            self._publish(
                session_id,
                {"type": "live", "sessionId": session_id, "delta": payload},
            )

    def _on_error(self, session_id: str, error: BaseException | None) -> None:
        self._publish(session_id, _error_payload(session_id, error))

    def _on_warning(self, session_id: str, error: BaseException | None) -> None:
        payload = _error_payload(session_id, error)
        payload["type"] = "warning"
        payload["severity"] = "warning"
        self._publish(session_id, payload)

    def _advance_projection(self, state: Any, events: list[Any]) -> None:
        projection = state.projection
        if not isinstance(projection, SessionProjection):
            return
        try:
            for event in events:
                if event.seq < projection.event_count:
                    continue
                projection.apply(event)
        except Exception:
            try:
                count, prefix, _ = state.handle.session.snapshot_at(
                    state.published_event_count
                )
                state.projection = SessionProjection(prefix[:count])
            except Exception:
                log.warning(
                    "failed to rebuild session projection",
                    exc_info=True,
                )
        for event in events:
            entry = _catalog_entry(event)
            if entry is None or entry["childId"] in state.catalog_ids:
                continue
            state.catalog_ids.add(entry["childId"])
            state.catalog_entries.append(entry)

    def _on_events(self, session_id: str, events: list[Any]) -> None:
        session = None
        with self._lock:
            state = self._states.get(session_id)
            if state is not None:
                session = state.handle.session
            for event in events:
                if state is not None:
                    if event.type in {
                        "assistant/message",
                        "assistant/attempt",
                        "turn/start",
                        "turn/end",
                    }:
                        state.live_text = ""
                    if event.seq + 1 > state.published_event_count:
                        state.published_event_count = event.seq + 1
            if state is not None:
                self._advance_projection(state, events)
            for event in events:
                self._publish(
                    session_id,
                    {
                        "type": "event",
                        "sessionId": session_id,
                        "event": event.to_record(),
                    },
                )
            self._data_version += 1
        if session is not None and any(
            event.type in {"turn/end", "session/end-seed"} for event in events
        ):
            self._write_session_index(session)
        with self._lock:
            listeners = tuple(self._session_event_listeners)
        event_tuple = tuple(events)
        for listener in listeners:
            try:
                listener(session_id, event_tuple)
            except Exception:
                log.warning("session event listener failed", exc_info=True)

