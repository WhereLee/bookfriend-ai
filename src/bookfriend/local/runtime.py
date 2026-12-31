from __future__ import annotations

import logging
import re
import threading
import time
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
    RetryPolicy,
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
from ..harness.session.events import (
    derive_event_message,
    is_internal_user_message,
    message_text,
)
from ..harness.session.read_model import SessionProjection
from ..harness.session.titles import normalise_title
from ..harness.session.types import (
    CorruptSessionError,
    SessionNotFoundError,
    SessionValidationError,
    UnsupportedSessionVersionError,
)
from ..harness.jobs import ACTIVE_STATUSES
from ..harness.subagent import SubagentRuntime
from ..harness.tools import (
    ApprovalProvider,
    ArtifactStore,
    PostToolDecision,
    PreToolDecision,
    ToolRegistry,
)
from ..harness.tools.output import ToolOutputPolicy
from .approval import LocalApprovalBroker
from .cloud import CLOUD_ROUTE_ID, CloudService
from .config import (
    LocalSettings,
    UNTRUSTED_CONTENT_SECTION,
    compute_effective_profile,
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
    _default_pre_execute as _default_pre_execute,
    _ModelRouteChoice as _ModelRouteChoice,
    _CloudChatAdapter as _CloudChatAdapter,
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
    _catalog_entry as _catalog_entry,
)
from .runtime_views import RuntimeViewsMixin
from .session_index import SessionIndexStore
from .session_runtime import SessionRegistry, SessionSlot as _SessionState
from .session_titles import SessionTitleStore
from .sse import SubscriptionBuffer as _Subscription

log = logging.getLogger(__name__)

MESSAGE_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")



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
        self._registry = SessionRegistry(self)
        self._states: dict[str, _SessionState] = self._registry.slots
        self._deleting: set[str] = self._registry.deleting
        self._subscribers: dict[str, set[_Subscription]] = {}
        self._session_event_listeners: list[Callable[[str, tuple[Any, ...]], None]] = []
        self._session_deleted_listeners: list[Callable[[str], None]] = []
        self._stream_seq = 0
        self._data_version = 0
        self._list_cache_version = -1
        self._list_cache: list[dict[str, Any]] = []
        self._list_errors_cache: list[dict[str, Any]] = []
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
        self._init_storage()
        self.cloud = self._build_cloud_service()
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
        self._local_routes = (
            list(self.route_plan.routes) if self.route_plan is not None else []
        )
        if self.cloud is not None:
            if self.llm is None:
                self.llm = LlmRuntime()
            self.llm.register_adapter(
                [CLOUD_ROUTE_ID],
                _CloudChatAdapter(
                    token_provider=self.cloud.ensure_access_token,
                    models_provider=self.cloud.chat_models,
                    base_url=f"{self.settings.cloud_base_url.rstrip('/')}/v1",
                    route_id=CLOUD_ROUTE_ID,
                    retry_policy=RetryPolicy(),
                ),
            )
            routes = (*self._local_routes, *self._cloud_routes())
            self._base_route_plan = RoutePlan(routes=routes) if routes else None
            self.route_plan = self._base_route_plan
            self.model_configured = bool(routes)
            self._effective = compute_effective_profile(
                self.settings, self._candidate_endpoints()
            )
        else:
            self._base_route_plan = self.route_plan
        self._model_choices = self._build_model_choices()
        self._active_model_index = 0
        self._model_selection_warning: dict[str, Any] | None = None
        if self._model_choices:
            self._load_model_selection()
        self.tools = tools or ToolRegistry()
        output_budget = self.settings.tool_output_max_tokens
        if output_budget is None and self._effective is not None:
            output_budget = self._effective.prune_budget_tokens
        self.tool_output_policy = ToolOutputPolicy(
            max_tokens=output_budget,
            artifact_store=self.artifacts,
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
        if self.cloud is not None:
            self.cloud.set_on_change(self._on_cloud_changed)
            self.cloud.start_background_refresh()

    def _build_cloud_service(self) -> CloudService | None:
        if not self.settings.cloud_base_url:
            return None
        return CloudService(
            self.settings.cloud_base_url,
            self.settings.cloud_timeout_s,
            self.settings.cloud_device_poll_max_s,
            self._data_dir,
        )

    def _on_cloud_changed(self) -> None:
        try:
            self.reload_cloud_routes()
        except Exception:
            log.warning("failed to reload cloud routes", exc_info=True)

    def _init_storage(self) -> None:
        self._effective = self.settings.effective_profile()
        self._data_dir = Path(self.settings.data_dir)
        self._data_dir.mkdir(parents=True, exist_ok=True)
        self._session_index = SessionIndexStore(self._data_dir / "session-index")
        self._session_titles = SessionTitleStore(self._data_dir / "session-titles.json")
        self.persistence = JsonlSessionPersistence(self._data_dir / "sessions")
        self.artifacts = ArtifactStore(
            self._data_dir / "artifacts",
            max_total_bytes=(
                self.settings.artifacts_max_bytes
                if self.settings.artifacts_max_bytes > 0
                else None
            ),
        )
        try:
            self.artifacts.cleanup_orphans(set(self.persistence.list_ids()))
        except Exception:
            log.warning("failed to clean orphan artifacts", exc_info=True)
        self._repairs = self.persistence.repair_all_open_turns()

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

    def _build_projection(
        self, session: Any
    ) -> tuple[SessionProjection, list[dict[str, Any]], set[str]]:
        events = session.snapshot()[1]
        projection = SessionProjection(events)
        catalog: list[dict[str, Any]] = []
        catalog_ids: set[str] = set()
        for event in events:
            entry = _catalog_entry(event)
            if entry is None or entry["childId"] in catalog_ids:
                continue
            catalog_ids.add(entry["childId"])
            catalog.append(entry)
        return projection, catalog, catalog_ids

    def _build_state(self, handle: JsonlSessionHandle) -> _SessionState:
        session_id = handle.id
        projection, catalog, catalog_ids = self._build_projection(
            handle.session
        )
        unsubscribe = handle.session.add_listener(
            lambda events: self._on_events(session_id, events)
        )
        state = _SessionState(
            handle=handle,
            loop=None,
            agent=None,
            meter=None,
            unsubscribe=unsubscribe,
            live_text=_partial_text(handle.session),
            published_event_count=handle.session.seq,
            route_plan=self.route_plan,
            projection=projection,
            catalog_entries=catalog,
            catalog_ids=catalog_ids,
        )
        if (
            self.model_configured
            and self.llm is not None
            and self.route_plan is not None
        ):
            self._attach_agent(state)
        return state

    def _attach_agent(self, state: _SessionState) -> None:
        """Builds the loop/agent for a slot when a model route is available."""
        if (
            not self.model_configured
            or self.llm is None
            or self.route_plan is None
            or state.agent is not None
        ):
            return
        session_id = state.handle.id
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
            policy_filter = self._session_policy.tool_filter(
                state.handle.session.header
            )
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
        agent = loop.resume(state.handle.session, options).agent
        if self.subagents is not None:
            self.subagents.register(agent)
        if self.jobs_notifier is not None:
            self.jobs_notifier.watch_agent(agent)
        state.loop = loop
        state.agent = agent
        state.meter = meter
        state.route_plan = self.route_plan
        state.context_key = None
        state.view_seq = -1

    def _reject_subagent_session(self, header: SessionHeader | None) -> None:
        if header is not None and header.origin == "subagent":
            raise LocalError(
                "subagent sessions are read-only; open them through the "
                "parent session",
                code="SUBAGENT_SESSION_READ_ONLY",
            )

    def _load_session_slot(self, session_id: str) -> _SessionState:
        self.persistence.path(session_id)
        header: SessionHeader | None = None
        try:
            header = self.persistence.read_header(session_id)
        except Exception as exc:
            log.warning(
                "failed to read session header for %s: %s",
                session_id,
                type(exc).__name__,
                exc_info=True,
            )
            header = None
        self._reject_subagent_session(header)
        handle = self.persistence.open(session_id, access="write")
        try:
            return self._build_state(handle)
        except Exception:
            try:
                handle.close()
            except Exception:
                log.warning(
                    "runtime cleanup failed: %s",
                    "handle.close()",
                    exc_info=True,
                )
            raise

    def _discard_slot(self, slot: _SessionState) -> None:
        try:
            slot.unsubscribe()
        except Exception:
            log.warning(
                "runtime cleanup failed: %s",
                "slot.unsubscribe()",
                exc_info=True,
            )
        if slot.agent is not None:
            try:
                slot.agent.dispose(keep_inbox=True)
            except Exception:
                log.warning(
                    "runtime cleanup failed: %s",
                    "slot.agent.dispose(keep_inbox=True)",
                    exc_info=True,
                )
        try:
            slot.handle.close()
        except Exception:
            log.warning(
                "runtime cleanup failed: %s",
                "slot.handle.close()",
                exc_info=True,
            )

    def _require_header(self, session_id: str) -> SessionHeader:
        self.persistence.path(session_id)
        with self._lock:
            if self._closed:
                raise RuntimeError("runtime is closed")
            if session_id in self._deleting:
                raise SessionNotFoundError(session_id)
            state = self._states.get(session_id)
            header = state.handle.session.header if state is not None else None
        if header is None:
            if not self.persistence.path(session_id).is_file():
                raise SessionNotFoundError(session_id)
            header = self.persistence.read_header(session_id)
        self._reject_subagent_session(header)
        return header

    def require_session_access(self, session_id: str) -> SessionHeader:
        return self._require_header(session_id)

    def _slot_pinned(self, session_id: str, slot: _SessionState) -> bool:
        if slot.lifecycle != "ready" or slot.active_leases > 0:
            return True
        if slot.status == "running":
            return True
        agent = slot.agent
        if agent is not None:
            try:
                if agent.busy or agent.inbox.has_pending:
                    return True
            except Exception:
                log.warning(
                    "pin probe failed for %s; treating as pinned",
                    session_id,
                    exc_info=True,
                )
                return True
        with self._lock:
            subscribers = self._subscribers.get(session_id)
            if subscribers:
                return True
        try:
            if self.approval_broker.pending(session_id):
                return True
        except Exception:
            log.warning(
                "approval probe failed for %s; treating as pinned",
                session_id,
                exc_info=True,
            )
            return True
        if self.subagents is not None:
            try:
                if self.subagents.active_for_root(session_id):
                    return True
            except Exception:
                log.warning(
                    "subagent probe failed for %s; treating as pinned",
                    session_id,
                    exc_info=True,
                )
                return True
        if self.jobs is not None:
            try:
                for job in self.jobs.list(session_id):
                    if job.status in ACTIVE_STATUSES:
                        return True
            except Exception:
                log.warning(
                    "job probe failed for %s; treating as pinned",
                    session_id,
                    exc_info=True,
                )
                return True
        return False

    def _maybe_evict_idle(self) -> None:
        max_loaded = self.settings.session_max_loaded
        ttl = self.settings.session_idle_unload_s
        if max_loaded == 0 and ttl == 0:
            return
        with self._lifecycle:
            now = time.monotonic()
            with self._lock:
                if self._closed:
                    return
                entries = [
                    (slot.last_used, session_id, slot)
                    for session_id, slot in self._states.items()
                    if slot.lifecycle == "ready"
                ]
            candidates = [
                item
                for item in entries
                if not self._slot_pinned(item[1], item[2])
            ]
            candidates.sort(key=lambda item: item[0])
            selected: list[tuple[str, _SessionState]] = []
            selected_ids: set[str] = set()
            if ttl > 0:
                for last_used, session_id, slot in candidates:
                    if now - last_used >= ttl:
                        selected.append((session_id, slot))
                        selected_ids.add(session_id)
            if max_loaded > 0:
                remaining = len(entries) - len(selected)
                if remaining > max_loaded:
                    for _last_used, session_id, slot in candidates:
                        if remaining <= max_loaded:
                            break
                        if session_id in selected_ids:
                            continue
                        selected.append((session_id, slot))
                        selected_ids.add(session_id)
                        remaining -= 1
            if not selected:
                return
            evicted: list[tuple[str, _SessionState]] = []
            with self._lock:
                for session_id, slot in selected:
                    if self._states.get(session_id) is not slot:
                        continue
                    if slot.active_leases > 0 or slot.lifecycle != "ready":
                        continue
                    if self._subscribers.get(session_id):
                        continue
                    detached = self._registry.detach(session_id)
                    if detached is None:
                        continue
                    self._registry.begin_closing(session_id, detached)
                    self._data_version += 1
                    evicted.append((session_id, detached))
            self._list_cache_version = -1
            for session_id, slot in evicted:
                try:
                    self._unload_slot(slot)
                finally:
                    self._registry.end_closing(session_id)
                    with self._lock:
                        self._data_version += 1
                        self._list_cache_version = -1

    def _unload_slot(self, slot: _SessionState) -> None:
        try:
            self._release_child_listeners(parent_id=slot.handle.id)
            try:
                slot.unsubscribe()
            except Exception:
                log.warning(
                    "runtime cleanup failed: %s",
                    "slot.unsubscribe()",
                    exc_info=True,
                )
            if slot.agent is not None:
                self._cancel_agent_orchestration(slot.agent)
                try:
                    slot.agent.dispose(keep_inbox=True)
                except Exception:
                    log.warning(
                        "failed to dispose unloaded session %s",
                        slot.handle.id,
                        exc_info=True,
                    )
            try:
                self._write_session_index(slot.handle.session)
            except Exception:
                log.warning(
                    "runtime cleanup failed: %s",
                    "self._write_session_index(slot.handle.session)",
                    exc_info=True,
                )
        finally:
            try:
                slot.handle.close()
            except Exception:
                log.warning(
                    "failed to close unloaded session %s",
                    slot.handle.id,
                    exc_info=True,
                )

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
                log.warning(
                    "runtime cleanup failed: %s",
                    "handle.close()",
                    exc_info=True,
                )
            try:
                self.persistence.path(session_id).unlink(missing_ok=True)
            except OSError:
                log.warning("failed to remove orphan session %s", session_id, exc_info=True)
            raise
        try:
            self._registry.register(session_id, state)
        except Exception:
            self._discard_slot(state)
            try:
                self.persistence.path(session_id).unlink(missing_ok=True)
            except OSError:
                log.warning(
                    "runtime cleanup failed: %s",
                    "self.persistence.path(session_id).unlink(missing_ok=True)",
                    exc_info=True,
                )
            raise
        with self._lock:
            self._data_version += 1
        self._write_session_index(handle.session)
        view = self._session_view(state)
        self._maybe_evict_idle()
        return view

    def get_session(self, session_id: str) -> dict[str, Any]:
        with self._registry.lease(session_id) as state:
            view = self._session_view(state)
        self._maybe_evict_idle()
        return view

    def submit(
        self, session_id: str, text: str, *, message_id: str | None = None
    ) -> dict[str, Any]:
        with self._registry.lease(session_id) as state:
            if not self.model_configured:
                raise ModelNotConfiguredError(
                    "model is not configured; set HARNESS_API_KEY and "
                    "HARNESS_BASE_URL (or DEEPSEEK_API_KEY) in the environment"
                )
            message = text.strip()
            if not message:
                raise LocalValidationError("message must not be empty")
            assert state.agent is not None
            if message_id is not None:
                message_id = message_id.strip() if isinstance(message_id, str) else ""
                if not MESSAGE_ID_RE.fullmatch(message_id):
                    raise LocalValidationError(
                        "messageId must be 1-128 URL-safe characters"
                    )
                used_in_events = any(
                    event.type == "user/message"
                    and event.data.get("id") == message_id
                    for event in state.handle.session.events
                )
                used_in_inbox = any(
                    pending.get("id") == message_id
                    for pending in (
                        *state.agent.inbox.next_step,
                        *state.agent.inbox.next_turn,
                    )
                )
                if used_in_events or used_in_inbox:
                    raise LocalValidationError("messageId is already in use")
            if state.status != "running" and not state.agent.busy and state.agent.inbox.has_pending:
                raise PendingInputsError(
                    "pending inputs require an explicit resume before sending a new message"
                )
            with self._lock:
                state.retry_state = None
            pending = new_user_message(message, message_id=message_id)
            state.agent.followup(pending, committed=True)
        self._maybe_evict_idle()
        return {
            "accepted": True,
            "sessionId": session_id,
            "messageId": pending["id"],
        }

    def _last_real_user_text(self, events: Sequence[Any]) -> str:
        for event in reversed(events):
            if event.type != "user/message":
                continue
            message = derive_event_message(event)
            if message is None or is_internal_user_message(message):
                continue
            text = message_text(message).strip()
            if text:
                return text
        return ""

    def _retry_user_message(self, text: str) -> dict[str, Any]:
        message = new_user_message(text)
        message["source"] = {
            "kind": "runtime-context",
            "form": "snapshot",
            "channel": "retry",
            "sections": [{"name": "retry", "text": "retry failed turn"}],
        }
        return message

    def _advance_retry_state_locked(self, state: Any) -> int | None:
        projection = state.projection
        failure = (
            projection.last_turn_error
            if isinstance(projection, SessionProjection)
            else None
        )
        if failure is None:
            state.retry_state = None
            return None
        if failure.get("code") != "CONTENT_REFUSED":
            state.retry_state = None
            return None
        max_attempts = 2
        retry_state = state.retry_state
        if (
            not isinstance(retry_state, dict)
            or retry_state.get("code") != "CONTENT_REFUSED"
        ):
            retry_state = {
                "code": "CONTENT_REFUSED",
                "attempt": 0,
                "maxAttempts": max_attempts,
                "active": False,
                "exhausted": False,
            }
        if retry_state.get("active") and int(retry_state.get("attempt") or 0) > 0:
            attempt = int(retry_state["attempt"])
            if attempt < max_attempts:
                retry_state["attempt"] = attempt + 1
                retry_state["active"] = True
                retry_state["exhausted"] = False
                state.retry_state = retry_state
                return int(retry_state["attempt"])
            retry_state["active"] = False
            retry_state["exhausted"] = True
            state.retry_state = retry_state
            return None
        retry_state["attempt"] = 1
        retry_state["active"] = True
        retry_state["exhausted"] = False
        state.retry_state = retry_state
        return 1

    def _spawn_auto_retry(self, session_id: str, attempt: int) -> None:
        threading.Thread(
            target=self._start_retry_turn,
            args=(session_id, attempt),
            name=f"bookfriend-retry-{session_id[:8]}",
            daemon=True,
        ).start()

    def _start_retry_turn(self, session_id: str, attempt: int) -> bool:
        try:
            with self._registry.lease(session_id) as state:
                with self._lock:
                    retry_state = state.retry_state
                    if (
                        not isinstance(retry_state, dict)
                        or not retry_state.get("active")
                        or int(retry_state.get("attempt") or 0) != attempt
                    ):
                        return False
                if state.agent is None or state.agent.busy or state.status == "running":
                    return False
                if state.agent.inbox.has_pending:
                    with self._lock:
                        if isinstance(state.retry_state, dict):
                            state.retry_state = {
                                **state.retry_state,
                                "active": False,
                                "exhausted": True,
                            }
                    return False
                projection = state.projection
                if not isinstance(projection, SessionProjection):
                    projection = SessionProjection(state.handle.session.events)
                if projection.last_turn_error is None:
                    with self._lock:
                        state.retry_state = None
                    return False
                original_text = self._last_real_user_text(state.handle.session.events)
                if not original_text:
                    with self._lock:
                        if isinstance(state.retry_state, dict):
                            state.retry_state = {
                                **state.retry_state,
                                "active": False,
                                "exhausted": True,
                            }
                    return False
                with self._lock:
                    state.retry_state = {
                        **state.retry_state,
                        "active": True,
                    }
                state.agent.followup(self._retry_user_message(original_text))
                return True
        except Exception:  # noqa: BLE001 - auto retry never crashes runtime
            log.warning("automatic retry failed to start", exc_info=True)
            return False

    def retry(self, session_id: str) -> dict[str, Any]:
        with self._registry.lease(session_id) as state:
            if not self.model_configured:
                raise ModelNotConfiguredError(
                    "model is not configured; set HARNESS_API_KEY and "
                    "HARNESS_BASE_URL (or DEEPSEEK_API_KEY) in the environment"
                )
            if state.status == "running" or (
                state.agent is not None and state.agent.busy
            ):
                raise SessionBusyError(
                    "agent is busy; wait for the current turn to finish"
                )
            assert state.agent is not None
            if state.agent.inbox.has_pending:
                raise PendingInputsError(
                    "pending inputs require an explicit resume before retrying"
                )
            projection = state.projection
            if not isinstance(projection, SessionProjection):
                projection = SessionProjection(state.handle.session.events)
            failure = projection.last_turn_error
            if failure is None:
                raise LocalValidationError("no failed turn to retry")
            with self._lock:
                if isinstance(state.retry_state, dict) and state.retry_state.get("active"):
                    return {"accepted": True, "sessionId": session_id, "retry": True}
            original_text = self._last_real_user_text(state.handle.session.events)
            if not original_text:
                raise LocalValidationError("no user message available to retry")
            with self._lock:
                if failure.get("code") == "CONTENT_REFUSED":
                    state.retry_state = {
                        "code": "CONTENT_REFUSED",
                        "attempt": 1,
                        "maxAttempts": 2,
                        "active": True,
                        "exhausted": False,
                    }
                else:
                    state.retry_state = None
            state.agent.followup(self._retry_user_message(original_text))
        self._maybe_evict_idle()
        return {"accepted": True, "sessionId": session_id, "retry": True}

    def cancel(self, session_id: str) -> bool:
        with self._registry.lease(session_id) as state:
            with self._lock:
                state.retry_state = None
            if state.agent is None:
                result = False
            else:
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
                            "failed to cancel subagents for %s",
                            session_id,
                            exc_info=True,
                        )
                self.approval_broker.cancel_session(session_id)
                result = bool(cancelled or descendants)
        self._maybe_evict_idle()
        return result

    def resolve_approval(
        self,
        session_id: str,
        approval_id: str,
        decision: str,
    ) -> dict[str, Any]:
        self._require_header(session_id)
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
        with self._registry.lease(session_id) as state:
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
        with self._registry.lease(session_id) as state:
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
            compacted = result is not None
        self._maybe_evict_idle()
        return {
            "compacted": compacted,
            "sessionId": session_id,
        }

    def _artifact_owner_ids(
        self, session_id: str, state: _SessionState | None
    ) -> list[str]:
        ids = [session_id]
        if state is not None:
            events: Sequence[Any] = state.handle.session.events
            entries = self._catalog_entries(events)
        else:
            try:
                handle = self.persistence.open(session_id, access="read")
            except UnsupportedSessionVersionError:
                raise
            except CorruptSessionError as exc:
                log.warning(
                    "failed to read session catalog for deletion %s",
                    session_id,
                    exc_info=True,
                )
                raise CorruptSessionError(
                    "session log is corrupt or unreadable"
                ) from exc
            try:
                entries = self._catalog_entries(handle.session.events)
            finally:
                handle.close()
        for entry in entries:
            child_id = entry["childId"]
            if not isinstance(child_id, str):
                raise CorruptSessionError(
                    "session catalog contains an invalid child id"
                )
            try:
                self.persistence.path(child_id)
            except SessionValidationError as exc:
                raise CorruptSessionError(
                    "session catalog contains an invalid child id"
                ) from exc
            ids.append(child_id)
        return list(dict.fromkeys(ids))

    def delete_session(self, session_id: str) -> bool:
        with self._lifecycle:
            return self._delete_session_locked(session_id)

    def _delete_session_locked(self, session_id: str) -> bool:
        path = self.persistence.path(session_id)
        self._registry.wait_for_load(session_id)
        self._registry.wait_not_closing(session_id)
        with self._lock:
            if self._closed:
                raise RuntimeError("runtime is closed")
            if session_id in self._deleting:
                raise SessionNotFoundError(session_id)
            state = self._states.get(session_id)
            header = state.handle.session.header if state is not None else None
        if header is None:
            if not path.is_file():
                raise SessionNotFoundError(session_id)
            header = self.persistence.read_header(session_id)
        self._reject_subagent_session(header)
        with self._lock:
            current_state = self._states.get(session_id)
        artifact_owners = self._artifact_owner_ids(session_id, current_state)
        with self._lock:
            if session_id in self._deleting:
                raise SessionNotFoundError(session_id)
            state = self._states.pop(session_id, None)
            if state is not None:
                state.lifecycle = "closing"
            self._deleting.add(session_id)
            subscribers = tuple(self._subscribers.pop(session_id, ()))
            self._data_version += 1
            self._list_cache_version = -1
            self._registry.notify_all()
        try:
            self._release_child_listeners(parent_id=session_id)
            self.approval_broker.cancel_session(session_id)
            self._close_subscribers(subscribers)
            if state is not None:
                try:
                    state.unsubscribe()
                except Exception:
                    log.warning(
                        "runtime cleanup failed: %s",
                        "state.unsubscribe()",
                        exc_info=True,
                    )
                if state.agent is not None:
                    self._cancel_agent_orchestration(state.agent)
                    try:
                        state.agent.cancel(
                            AgentCancelCause("disposed"), keep_inbox=False
                        )
                    except Exception:
                        log.warning(
                            "runtime cleanup failed: %s",
                            "state.agent.cancel(",
                            exc_info=True,
                        )
                self._registry.wait_for_leases(state)
                if state.agent is not None:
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
                    log.warning(
                        "runtime cleanup failed: %s",
                        "state.handle.close()",
                        exc_info=True,
                    )
            for owner_id in artifact_owners:
                try:
                    self.artifacts.delete_session(owner_id)
                except OSError as exc:
                    log.warning(
                        "failed to remove artifacts for %s",
                        owner_id,
                        exc_info=True,
                    )
                    raise LocalError(
                        "会话临时文件清理失败，请稍后重试删除。",
                        code="SESSION_DELETE_FAILED",
                    ) from exc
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
            self._session_index.remove(session_id)
            self._session_titles.remove(session_id)
            with self._lock:
                listeners = tuple(self._session_deleted_listeners)
            for listener in listeners:
                try:
                    listener(session_id)
                except Exception:
                    log.warning("session deleted listener failed", exc_info=True)
            return True
        finally:
            with self._lock:
                self._deleting.discard(session_id)
                self._data_version += 1
                self._list_cache_version = -1
                self._registry.notify_all()

    def add_session_event_listener(
        self, listener: Callable[[str, tuple[Any, ...]], None]
    ) -> Callable[[], None]:
        if not callable(listener):
            raise TypeError("session event listener must be callable")
        with self._lock:
            self._session_event_listeners.append(listener)

        def unsubscribe() -> None:
            with self._lock:
                try:
                    self._session_event_listeners.remove(listener)
                except ValueError:
                    pass

        return unsubscribe

    def add_session_deleted_listener(
        self, listener: Callable[[str], None]
    ) -> Callable[[], None]:
        if not callable(listener):
            raise TypeError("session deleted listener must be callable")
        with self._lock:
            self._session_deleted_listeners.append(listener)

        def unsubscribe() -> None:
            with self._lock:
                try:
                    self._session_deleted_listeners.remove(listener)
                except ValueError:
                    pass

        return unsubscribe

    def subscribe(
        self, session_id: str
    ) -> tuple[_Subscription, Callable[[], None]]:
        with self._registry.lease(session_id):
            with self._lock:
                if self._closed:
                    raise RuntimeError("runtime is closed")
                if session_id in self._deleting:
                    raise SessionNotFoundError(session_id)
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
            states = list(self._states.values())
            self._states.clear()
            self._deleting.clear()
            subscriber_buses = list(self._subscribers.values())
            self._subscribers.clear()
            self._session_event_listeners.clear()
            self._session_deleted_listeners.clear()
            self._subagent_summary_cache.clear()
            self._data_version += 1
            self._list_cache_version = -1
            self._registry.notify_all()
        self.approval_broker.cancel_all()
        for subscribers in subscriber_buses:
            self._close_subscribers(tuple(subscribers))
        for state in states:
            state.lifecycle = "closing"
            try:
                state.unsubscribe()
            except Exception:
                log.warning(
                    "runtime cleanup failed: %s",
                    "state.unsubscribe()",
                    exc_info=True,
                )
            if state.agent is not None:
                self._cancel_agent_orchestration(state.agent)
                try:
                    state.agent.cancel(
                        AgentCancelCause("disposed"), keep_inbox=True
                    )
                except Exception:
                    log.warning(
                        "runtime cleanup failed: %s",
                        "state.agent.cancel(",
                        exc_info=True,
                    )
            self._registry.wait_for_leases(state)
            if state.agent is not None:
                try:
                    state.agent.dispose(keep_inbox=True)
                except Exception:
                    log.warning(
                        "failed to dispose agent for %s", state.handle.id, exc_info=True
                    )
            try:
                self._write_session_index(state.handle.session)
            except Exception:
                log.warning(
                    "runtime cleanup failed: %s",
                    "self._write_session_index(state.handle.session)",
                    exc_info=True,
                )
            try:
                state.handle.close()
            except Exception:
                log.warning(
                    "runtime cleanup failed: %s",
                    "state.handle.close()",
                    exc_info=True,
                )
        self._close_subsystems()

    def _close_subsystems(self) -> None:
        if self._job_event_unsubscribe is not None:
            try:
                self._job_event_unsubscribe()
            except Exception:
                log.warning(
                    "runtime cleanup failed: %s",
                    "self._job_event_unsubscribe()",
                    exc_info=True,
                )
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
                    log.warning(
                        "runtime cleanup failed: %s",
                        "self._jobs_detach()",
                        exc_info=True,
                    )
                self._jobs_detach = None
            self.jobs = None
        if self._subagent_session_unsubscribe is not None:
            try:
                self._subagent_session_unsubscribe()
            except Exception:
                log.warning(
                    "runtime cleanup failed: %s",
                    "self._subagent_session_unsubscribe()",
                    exc_info=True,
                )
            self._subagent_session_unsubscribe = None
        if self._subagent_session_end_unsubscribe is not None:
            try:
                self._subagent_session_end_unsubscribe()
            except Exception:
                log.warning(
                    "runtime cleanup failed: %s",
                    "self._subagent_session_end_unsubscribe()",
                    exc_info=True,
                )
            self._subagent_session_end_unsubscribe = None
        for disposer in self._subagent_tool_disposers:
            try:
                disposer()
            except Exception:
                log.warning("runtime cleanup failed: %s", "disposer()", exc_info=True)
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
        cloud = getattr(self, "cloud", None)
        if cloud is not None:
            try:
                cloud.close()
            except Exception:
                log.warning("failed to close cloud service", exc_info=True)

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
                log.warning(
                    "runtime cleanup failed: %s",
                    "self.subagents.unregister(agent)",
                    exc_info=True,
                )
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
