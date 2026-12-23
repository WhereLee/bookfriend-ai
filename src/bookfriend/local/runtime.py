from __future__ import annotations

import logging
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ..harness.agent import (
    AgentCancelCause,
    AgentLoop,
    AgentOptions,
    new_user_message,
)
from ..harness.agent.errors import (
    AgentBusyError,
    AgentError,
    CompactionEngineMissingError,
)
from ..harness.compaction import (
    BasicCompactionEngine,
    CompactSpec,
    CompactionError,
    LlmSummarizer,
)
from ..harness.context import SystemPrompt
from ..harness.domain import DomainPack, DomainPackRegistry
from ..harness.jobs import (
    JobRegistry,
    JobsNotifier,
)
from ..harness.llm import (
    LlmRuntime,
    ProviderCircuitBreaker,
    Route,
    RoutePlan,
)
from ..harness.llm.errors import LlmError
from ..harness.meter import TokenMeter
from ..harness.session import (
    JsonlSessionPersistence,
    SessionHeader,
    now_ms,
)
from ..harness.session.jsonl import JsonlSessionHandle
from ..harness.session.titles import (
    normalise_title,
)
from ..harness.session.types import (
    SessionNotFoundError,
)
from ..harness.subagent import SubagentRuntime
from ..harness.tools import (
    ApprovalProvider,
    PostToolDecision,
    PreToolDecision,
    ToolRegistry,
)
from ..harness.tools.output import ToolOutputPolicy
from .approval import LocalApprovalBroker
from .config import (
    LocalSettings,
    UNTRUSTED_CONTENT_SECTION,
)
from .errors import (
    CompactionFailureError,
    CompactionUnavailableError,
    LocalError,
    LocalValidationError,
    ModelNotConfiguredError,
    PendingInputsError,
    SessionBusyError,
    compaction_error,
)
from .features import SessionPolicy


from .runtime_events import RuntimeEventsMixin
from .runtime_index import RuntimeIndexMixin
from .runtime_routing import RuntimeRoutingMixin
from .runtime_support import (
    _Subscription as _Subscription,
    _default_pre_execute as _default_pre_execute,
    _ModelRouteChoice as _ModelRouteChoice,
    _SessionState as _SessionState,
    _build_adapter as _build_adapter,
    _build_llm as _build_llm,
    _partial_text as _partial_text,
    _message_text as _message_text,
    _blocks_text as _blocks_text,
    _error_payload as _error_payload,
    view_derived_fields as view_derived_fields,
    _json_object as _json_object,
    _events_need_resume as _events_need_resume,
    _session_summary as _session_summary,
)
from .runtime_views import RuntimeViewsMixin

log = logging.getLogger(__name__)



class LocalRuntime(
    RuntimeEventsMixin,
    RuntimeRoutingMixin,
    RuntimeViewsMixin,
    RuntimeIndexMixin,
):
    def __init__(
        self,
        settings: LocalSettings | None = None,
        *,
        llm: LlmRuntime | None = None,
        route_plan: RoutePlan | None = None,
        circuit_breaker: ProviderCircuitBreaker | None = None,
        tools: ToolRegistry | None = None,
        domains: Sequence[DomainPack] | None = None,
        session_policy: SessionPolicy | None = None,
        approval: ApprovalProvider | None = None,
        pre_execute: Callable[[Any], PreToolDecision] | None = None,
        post_execute: Callable[[Any, Any], PostToolDecision | None] | None = None,
    ) -> None:
        self.settings = settings or LocalSettings.from_env()
        self._closed = False
        self._lock = threading.RLock()
        self._lifecycle = threading.RLock()
        self._file_lock = threading.Lock()
        self._states: dict[str, _SessionState] = {}
        self._deleting: set[str] = set()
        self._subscribers: dict[str, set[_Subscription]] = {}
        self._stream_seq = 0
        self._data_version = 0
        self._list_cache_version = -1
        self._list_cache: list[dict[str, Any]] = []
        self._subagent_summary_cache: dict[str, dict[str, Any]] = {}
        self._session_policy = session_policy
        self.approval_broker = LocalApprovalBroker(self._publish)
        self._approval = approval or self.approval_broker
        self._pre_execute = pre_execute
        self._post_execute = post_execute
        self._orchestration_tool_names: frozenset[str] = frozenset()
        self.jobs: JobRegistry | None = None
        self.jobs_notifier: JobsNotifier | None = None
        self.subagents: SubagentRuntime | None = None
        self._job_event_unsubscribe: Callable[[], None] | None = None
        self._jobs_detach: Callable[[], None] | None = None
        self._subagent_session_unsubscribe: Callable[[], None] | None = None
        self._subagent_session_end_unsubscribe: Callable[[], None] | None = None
        self._subagent_tool_disposers: list[Callable[[], None]] = []
        self._child_listener_disposers: dict[
            str, tuple[str, Callable[[], None]]
        ] = {}
        self._effective = self.settings.effective_profile()
        self._data_dir = Path(self.settings.data_dir)
        self._data_dir.mkdir(parents=True, exist_ok=True)
        self._session_index_dir = self._data_dir / "session-index"
        self.persistence = JsonlSessionPersistence(self._data_dir / "sessions")
        self._repairs = self.persistence.repair_all_open_turns()
        if llm is not None:
            if route_plan is None:
                raise ValueError("route_plan is required when llm is injected")
            self.llm = llm
            self.route_plan = route_plan
            self.circuit_breaker = circuit_breaker or ProviderCircuitBreaker()
            self.model_configured = True
        else:
            (
                self.llm,
                self.route_plan,
                self.circuit_breaker,
                self.model_configured,
            ) = _build_llm(self.settings)
        self._base_route_plan = self.route_plan
        self._model_choices = self._build_model_choices()
        self._active_model_index = 0
        if self._model_choices:
            self._load_model_selection()
        self.tools = tools or ToolRegistry()
        output_budget = self.settings.tool_output_max_tokens
        if output_budget is None and self._effective is not None:
            output_budget = self._effective.prune_budget_tokens
        self.tool_output_policy = ToolOutputPolicy(
            max_tokens=output_budget,
            spill_dir=self._data_dir / "artifacts",
        )
        self.prompt = SystemPrompt(default_text=self.settings.system_prompt)
        if self.settings.instructions:
            self.prompt.section(
                "local-instructions",
                self.settings.instructions,
            )
        self.prompt.section("local-untrusted-content", UNTRUSTED_CONTENT_SECTION)
        base_tool_names = {tool.name for tool in self.tools.get_all()}
        self._setup_jobs()
        self._setup_subagents()
        self._orchestration_tool_names = (
            frozenset(tool.name for tool in self.tools.get_all()) - base_tool_names
        )
        if pre_execute is None:
            self._pre_execute = self._local_pre_execute
        self._domains = DomainPackRegistry()
        for pack in domains or ():
            self._domains.register(pack)
        self._domain_mount = (
            self._domains.mount(tools=self.tools, prompt=self.prompt)
            if len(self._domains)
            else None
        )
        binder = getattr(self._session_policy, "bind_tools", None)
        if callable(binder):
            binder(self.tools)

    def _compaction(
        self,
        route: Route,
        meter: TokenMeter,
        *,
        route_plan: RoutePlan | None = None,
    ) -> BasicCompactionEngine | None:
        settings = self.settings
        if not settings.compact_enabled or self.llm is None:
            return None
        profile = self._effective
        if profile is None:
            return None
        plan = route_plan if route_plan is not None else self.route_plan
        assert plan is not None
        spec = CompactSpec(
            context_window=profile.context_window,
            reserved_completion=profile.context_window - profile.usable_window,
            headroom=settings.compact_headroom_tokens,
            threshold_ratio=settings.compact_threshold_ratio,
            retain_ratio=settings.compact_retain_ratio,
            retain_tokens=profile.retain,
            compaction_retries=settings.compact_retries,
            max_overflow_retries=settings.compact_overflow_retries,
            summary_max_tokens=profile.summary_max_tokens,
            prune_budget_tokens=profile.prune_budget_tokens,
            pin_first_user_brief=settings.compact_pin_user_brief,
        )
        summarizer = LlmSummarizer(
            self.llm,
            provider=route.provider,
            model=route.model,
            max_tokens=profile.summary_max_tokens,
            warm_prefix=settings.compact_warm_prefix,
            max_input_tokens=max(
                1, profile.context_window - profile.summary_max_tokens
            ),
            route_plan=plan,
            circuit_breaker=self.circuit_breaker,
        )
        return BasicCompactionEngine(
            ask_model=summarizer,
            meter=meter,
            spec=spec,
            provider=route.provider,
            model=route.model,
        )

    def _build_state(self, handle: JsonlSessionHandle) -> _SessionState:
        session_id = handle.id
        unsubscribe = handle.session.add_listener(
            lambda events: self._on_events(session_id, events)
        )
        if (
            not self.model_configured
            or self.llm is None
            or self.route_plan is None
        ):
            return _SessionState(
                handle=handle,
                loop=None,
                agent=None,
                meter=None,
                unsubscribe=unsubscribe,
                live_text=_partial_text(handle.session),
                published_event_count=handle.session.seq,
                route_plan=self.route_plan,
            )
        route = self.route_plan.routes[0]
        meter = TokenMeter()
        compaction = self._compaction(route, meter)
        loop = AgentLoop(
            llm=self.llm,
            tool_registry=self.tools,
            prompt_assembler=self.prompt,
            token_meter=meter,
            compaction=compaction,
            approval=self._approval,
            pre_execute=self._pre_execute,
            post_execute=self._post_execute,
            persist_stream_events=True,
            live_stream_listener=self._on_live,
            status_listener=lambda status: self._on_status(session_id, status),
            error_listener=lambda error: self._on_error(session_id, error),
            warning_listener=lambda error: self._on_warning(session_id, error),
            circuit_breaker=self.circuit_breaker,
            tool_output_policy=self.tool_output_policy,
            tool_default_timeout_s=self.settings.tool_default_timeout_s,
        )
        tool_filter: tuple[str, ...] | None = None
        if self._session_policy is not None:
            policy_filter = self._session_policy.tool_filter(handle.session.header)
            if policy_filter is not None:
                tool_filter = tuple(policy_filter)
        options = AgentOptions(
            provider=route.provider,
            model=route.model,
            temperature=self.settings.temperature,
            turn_time_budget_s=self.settings.turn_time_budget_s,
            max_steps=self.settings.max_steps,
            max_tool_calls=self.settings.max_tool_calls,
            max_parallel_tools=self.settings.max_parallel_tools,
            route_plan=self.route_plan,
            tool_filter=tool_filter,
        )
        agent = loop.resume(handle.session, options).agent
        if self.subagents is not None:
            self.subagents.register(agent)
        if self.jobs_notifier is not None:
            self.jobs_notifier.watch_agent(agent)
        return _SessionState(
            handle=handle,
            loop=loop,
            agent=agent,
            meter=meter,
            unsubscribe=unsubscribe,
            live_text=_partial_text(handle.session),
            published_event_count=handle.session.seq,
            route_plan=self.route_plan,
        )

    def _reject_subagent_session(self, header: SessionHeader | None) -> None:
        if header is not None and header.origin == "subagent":
            raise LocalError(
                "subagent sessions are read-only; open them through the "
                "parent session",
                code="SUBAGENT_SESSION_READ_ONLY",
            )

    def _ensure_state(self, session_id: str) -> _SessionState:
        with self._lock:
            if self._closed:
                raise RuntimeError("runtime is closed")
            if session_id in self._deleting:
                raise SessionNotFoundError(session_id)
            state = self._states.get(session_id)
            if state is not None:
                return state
            try:
                header = self.persistence.stat(session_id).header
            except Exception:
                header = None
            self._reject_subagent_session(header)
            handle = self.persistence.open(session_id, access="write")
            try:
                state = self._build_state(handle)
            except Exception:
                try:
                    handle.close()
                except Exception:
                    pass
                raise
            self._states[session_id] = state
            return state

    def create_session(
        self,
        title: str = "",
        *,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lifecycle:
            return self._create_session_locked(title, metadata)

    def _create_session_locked(
        self,
        title: str,
        metadata: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        with self._lock:
            if self._closed:
                raise RuntimeError("runtime is closed")
        raw_metadata = _json_object(
            {} if metadata is None else metadata,
            "metadata",
        )
        if self._session_policy is not None:
            prepared = self._session_policy.prepare_metadata(raw_metadata)
            session_metadata = _json_object(prepared, "prepared metadata")
        else:
            session_metadata = raw_metadata
        session_metadata["title"] = normalise_title(
            title, self.settings.title_max_chars
        )
        session_id = uuid.uuid4().hex
        header = SessionHeader(
            id=session_id,
            created_at=now_ms(),
            metadata=session_metadata,
        )
        handle = self.persistence.create(header)
        try:
            state = self._build_state(handle)
        except Exception:
            try:
                handle.close()
            except Exception:
                pass
            try:
                self.persistence.path(session_id).unlink(missing_ok=True)
            except OSError:
                log.warning("failed to remove orphan session %s", session_id, exc_info=True)
            raise
        with self._lock:
            if self._closed:
                try:
                    state.unsubscribe()
                except Exception:
                    pass
                if state.agent is not None:
                    try:
                        state.agent.dispose(keep_inbox=False)
                    except Exception:
                        pass
                try:
                    state.handle.close()
                except Exception:
                    pass
                try:
                    self.persistence.path(session_id).unlink(missing_ok=True)
                except OSError:
                    pass
                raise RuntimeError("runtime is closed")
            self._states[session_id] = state
            self._data_version += 1
        self._write_session_index(handle.session)
        return self._session_view(state)

    def get_session(self, session_id: str) -> dict[str, Any]:
        with self._lifecycle:
            with self._lock:
                state = self._ensure_state(session_id)
            return self._session_view(state)

    def submit(self, session_id: str, text: str) -> dict[str, Any]:
        with self._lifecycle:
            with self._lock:
                state = self._ensure_state(session_id)
            if not self.model_configured:
                raise ModelNotConfiguredError(
                    "model is not configured; set HARNESS_API_KEY and "
                    "HARNESS_BASE_URL (or DEEPSEEK_API_KEY) in the environment"
                )
            message = text.strip()
            if not message:
                raise LocalValidationError("message must not be empty")
            assert state.agent is not None
            if state.status != "running" and not state.agent.busy and state.agent.inbox.has_pending:
                raise PendingInputsError(
                    "pending inputs require an explicit resume before sending a new message"
                )
            state.agent.followup(new_user_message(message))
        return {"accepted": True, "sessionId": session_id}

    def cancel(self, session_id: str) -> bool:
        state = self._ensure_state(session_id)
        if state.agent is None:
            return False
        cause = AgentCancelCause("user")
        cancelled = state.agent.cancel(cause)
        descendants = 0
        if self.subagents is not None:
            try:
                descendants = self.subagents.cancel_descendants(
                    state.agent, cause=cause
                )
            except Exception:
                log.warning(
                    "failed to cancel subagents for %s", session_id, exc_info=True
                )
        self.approval_broker.cancel_session(session_id)
        return bool(cancelled or descendants)

    def resolve_approval(
        self,
        session_id: str,
        approval_id: str,
        decision: str,
    ) -> dict[str, Any]:
        self._ensure_state(session_id)
        if decision not in {"allow", "reject"}:
            raise LocalValidationError("decision must be 'allow' or 'reject'")
        outcome = self.approval_broker.resolve(session_id, approval_id, decision)
        if outcome is None:
            raise LocalError(
                "approval request is not pending",
                code="APPROVAL_NOT_PENDING",
            )
        return {
            "resolved": True,
            "sessionId": session_id,
            "approvalId": approval_id,
            "outcome": outcome,
        }

    def resume(self, session_id: str) -> dict[str, Any]:
        with self._lifecycle:
            with self._lock:
                state = self._ensure_state(session_id)
            if not self.model_configured:
                raise ModelNotConfiguredError("model is not configured")
            assert state.agent is not None
            if state.agent.busy:
                raise SessionBusyError("agent is busy; wait for the current turn to finish")
            state.agent.inbox.restore_interrupted()
            resumed = state.agent.resume_pending()
        return {"resumed": resumed, "sessionId": session_id}

    def compact(self, session_id: str) -> dict[str, Any]:
        if not self.model_configured:
            raise ModelNotConfiguredError("model is not configured")
        if not self.settings.compact_enabled or self._effective is None:
            raise CompactionUnavailableError(
                "compaction is disabled; set HARNESS_COMPACT_ENABLED=on"
            )
        state = self._ensure_state(session_id)
        if state.agent is None:
            raise ModelNotConfiguredError("session has no active agent")
        if state.agent.busy:
            raise SessionBusyError("agent is busy; wait for the current turn to finish")
        try:
            result = state.agent.compact_now()
        except AgentBusyError as exc:
            raise SessionBusyError(str(exc)) from exc
        except CompactionEngineMissingError as exc:
            raise CompactionUnavailableError(str(exc)) from exc
        except AgentError as exc:
            raise CompactionFailureError(str(exc)) from exc
        except CompactionError as exc:
            raise compaction_error(str(exc), exc.code) from exc
        except LlmError as exc:
            raise compaction_error(str(exc), "summary") from exc
        with self._lock:
            state.context_key = None
            state.view_seq = -1
        return {
            "compacted": result is not None,
            "sessionId": session_id,
        }

    def delete_session(self, session_id: str) -> bool:
        with self._lifecycle:
            return self._delete_session_locked(session_id)

    def _delete_session_locked(self, session_id: str) -> bool:
        with self._lock:
            if session_id in self._deleting:
                raise SessionNotFoundError(session_id)
            state = self._states.get(session_id)
            if state is not None:
                header = state.handle.session.header
            else:
                try:
                    header = self.persistence.stat(session_id).header
                except Exception:
                    header = None
            self._reject_subagent_session(header)
            path = self.persistence.path(session_id)
            if state is None and not path.is_file():
                raise SessionNotFoundError(session_id)
            self._deleting.add(session_id)
            state = self._states.pop(session_id, None)
            subscribers = tuple(self._subscribers.pop(session_id, ()))
            self._data_version += 1
            self._list_cache_version = -1
        try:
            self._release_child_listeners(parent_id=session_id)
            self.approval_broker.cancel_session(session_id)
            self._close_subscribers(subscribers)
            if state is not None:
                try:
                    state.unsubscribe()
                except Exception:
                    pass
                if state.agent is not None:
                    self._cancel_agent_orchestration(state.agent)
                    try:
                        state.agent.dispose(keep_inbox=False)
                    except Exception:
                        log.warning(
                            "failed to dispose agent for %s",
                            session_id,
                            exc_info=True,
                        )
                try:
                    state.handle.close()
                except Exception:
                    pass
            try:
                with self._file_lock:
                    path.unlink()
            except FileNotFoundError as exc:
                raise SessionNotFoundError(session_id) from exc
            except OSError as exc:
                log.warning(
                    "failed to delete session %s", session_id, exc_info=True
                )
                raise LocalError(
                    "failed to delete session", code="AGENT_ERROR"
                ) from exc
            try:
                self._session_index_path(session_id).unlink(missing_ok=True)
            except OSError:
                log.warning(
                    "failed to remove session summary index %s",
                    session_id,
                    exc_info=True,
                )
            return True
        finally:
            with self._lock:
                self._deleting.discard(session_id)
                self._data_version += 1
                self._list_cache_version = -1

    def subscribe(
        self, session_id: str
    ) -> tuple[_Subscription, Callable[[], None]]:
        with self._lifecycle:
            with self._lock:
                if self._closed:
                    raise RuntimeError("runtime is closed")
                self._ensure_state(session_id)
                subscriber = _Subscription(self.settings.sse_queue_max_events)
                self._subscribers.setdefault(session_id, set()).add(subscriber)

        def unsubscribe() -> None:
            with self._lock:
                subscribers = self._subscribers.get(session_id)
                if subscribers is not None:
                    subscribers.discard(subscriber)
                    if not subscribers:
                        self._subscribers.pop(session_id, None)

        return subscriber, unsubscribe

    def close(self) -> None:
        with self._lifecycle:
            self._close_locked()

    def _close_locked(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self.approval_broker.cancel_all()
        with self._lock:
            states = list(self._states.values())
            self._states.clear()
            self._deleting.clear()
            subscriber_buses = list(self._subscribers.values())
            self._subscribers.clear()
            self._subagent_summary_cache.clear()
            self._data_version += 1
            self._list_cache_version = -1
        for subscribers in subscriber_buses:
            self._close_subscribers(tuple(subscribers))
        for state in states:
            state.unsubscribe()
            if state.agent is not None:
                self._cancel_agent_orchestration(state.agent)
                try:
                    state.agent.dispose(keep_inbox=True)
                except Exception:
                    log.warning(
                        "failed to dispose agent for %s", state.handle.id, exc_info=True
                    )
            try:
                self._write_session_index(state.handle.session)
            except Exception:
                pass
            try:
                state.handle.close()
            except Exception:
                pass
        if self._job_event_unsubscribe is not None:
            try:
                self._job_event_unsubscribe()
            except Exception:
                pass
            self._job_event_unsubscribe = None
        if self.jobs_notifier is not None:
            try:
                self.jobs_notifier.close()
            except Exception:
                log.warning("failed to close jobs notifier", exc_info=True)
            self.jobs_notifier = None
        if self.jobs is not None:
            try:
                self.jobs.dispose_all()
            except Exception:
                log.warning("failed to dispose jobs", exc_info=True)
            if self._jobs_detach is not None:
                try:
                    self._jobs_detach()
                except Exception:
                    pass
                self._jobs_detach = None
            self.jobs = None
        if self._subagent_session_unsubscribe is not None:
            try:
                self._subagent_session_unsubscribe()
            except Exception:
                pass
            self._subagent_session_unsubscribe = None
        if self._subagent_session_end_unsubscribe is not None:
            try:
                self._subagent_session_end_unsubscribe()
            except Exception:
                pass
            self._subagent_session_end_unsubscribe = None
        for disposer in self._subagent_tool_disposers:
            try:
                disposer()
            except Exception:
                pass
        self._subagent_tool_disposers = []
        self._release_child_listeners()
        if self.subagents is not None:
            try:
                self.subagents.shutdown()
            except Exception:
                log.warning("failed to shut down subagents", exc_info=True)
            self.subagents = None
        if self._domain_mount is not None:
            try:
                self._domain_mount()
            except Exception:
                log.warning("failed to unmount domain packs", exc_info=True)
            self._domain_mount = None

    def _cancel_agent_orchestration(self, agent: Any) -> None:
        if self.subagents is not None:
            try:
                self.subagents.cancel_descendants(
                    agent,
                    keep_inbox=False,
                    suppress_notify=True,
                )
            except Exception:
                log.warning(
                    "failed to cancel subagents for %s", agent.id, exc_info=True
                )
            try:
                self.subagents.unregister(agent)
            except Exception:
                pass
        if self.jobs is not None:
            try:
                self.jobs.dispose_owner(agent)
            except Exception:
                log.warning(
                    "failed to dispose jobs for %s", agent.id, exc_info=True
                )

    def __enter__(self) -> "LocalRuntime":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


__all__ = [
    "LocalRuntime",
    "_Subscription",
    "_default_pre_execute",
    "_ModelRouteChoice",
    "_SessionState",
    "_build_adapter",
    "_build_llm",
    "_partial_text",
    "_message_text",
    "_blocks_text",
    "_error_payload",
    "view_derived_fields",
    "_json_object",
    "_events_need_resume",
    "_session_summary",
]
