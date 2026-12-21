from __future__ import annotations

import logging
import queue
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from ..harness.agent import (
    Agent,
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
    JobError,
    JobRegistry,
    JobsNotifier,
    public_job,
    register_job_tools,
)
from ..harness.llm import (
    LlmProviderConfig,
    LlmRuntime,
    ProviderCircuitBreaker,
    RetryPolicy,
    Route,
    RoutePlan,
)
from ..harness.llm.adapters import (
    AnthropicMessagesAdapter,
    AnthropicMessagesConfig,
    OpenAIChatAdapter,
    OpenAIResponsesAdapter,
)
from ..harness.llm.config import LlmModelConfig
from ..harness.llm.errors import DEFAULT_RETRYABLE_CODES, LlmError
from ..harness.llm.protocols import (
    ANTHROPIC_MESSAGES,
    CHAT_COMPLETIONS,
    RESPONSES,
    normalize_protocol,
    protocol_route_id,
)
from ..harness.meter import TokenMeter
from ..harness.session import (
    JsonlSessionPersistence,
    SessionHeader,
    SessionStat,
    now_ms,
)
from ..harness.session.jsonl import JsonlSessionHandle
from ..harness.session.titles import (
    normalise_title,
    title_from_events,
)
from ..harness.session.types import SessionNotFoundError
from ..harness.session.views import (
    annotate_interrupted_messages,
    interrupted_draft_from_events,
    presentations_from_events,
    usage_from_events,
)
from ..harness.subagent import SubagentRuntime, register_subagent_tools
from ..harness.tools import (
    ApprovalProvider,
    PostToolDecision,
    PreToolDecision,
    ToolRegistry,
)
from ..harness.tools.output import ToolOutputPolicy
from .approval import LocalApprovalBroker
from .config import (
    EffectiveModelProfile,
    LocalSettings,
    ModelEndpoint,
    REGULAR_HIDDEN_TOOL_NAMES,
    SUBAGENT_RESULT_PREVIEW_CHARS,
    UNTRUSTED_CONTENT_SECTION,
)
from .novel_mode import (
    DEFAULT_NOVEL_MODE,
    NOVEL_MODE_METADATA_KEY,
    NOVEL_MODE_REGULAR,
    normalize_novel_mode,
    session_novel_mode,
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
    compaction_error_code,
    job_error_code,
    sse_error_payload,
)

log = logging.getLogger(__name__)


class _Subscription(queue.Queue):
    def __init__(self, maxsize: int) -> None:
        super().__init__(maxsize=maxsize)
        self.overflow = False


def _default_pre_execute(execution: Any) -> PreToolDecision:
    definition = execution.definition
    if definition.read_only and not definition.requires_approval:
        return PreToolDecision("allow")
    return PreToolDecision("ask")


@dataclass
class _SessionState:
    handle: JsonlSessionHandle
    loop: AgentLoop | None
    agent: Agent | None
    meter: TokenMeter | None
    unsubscribe: Callable[[], None]
    status: str = "idle"
    view_seq: int = -1
    view_messages: list[dict[str, Any]] | None = None
    context_key: tuple[int, int] | None = None
    context_tokens: int | None = None
    live_text: str = ""
    view_presentations: list[dict[str, Any]] | None = None
    view_usage: dict[str, Any] | None = None
    view_draft: dict[str, Any] | None = None
    published_event_count: int = 0


def _build_adapter(
    endpoint: ModelEndpoint,
) -> tuple[Any, str, RetryPolicy]:
    protocol = normalize_protocol(endpoint.protocol)
    route_id = protocol_route_id(endpoint.provider, protocol)
    retry = RetryPolicy(
        max_retries=endpoint.max_retries,
        timeout_max_retries=endpoint.timeout_max_retries,
    )
    assert endpoint.context_window is not None
    assert endpoint.max_output_tokens is not None
    model = LlmModelConfig(
        id=endpoint.model,
        name=endpoint.model,
        context_window=endpoint.context_window,
        max_tokens=endpoint.max_output_tokens,
    )
    if protocol == ANTHROPIC_MESSAGES:
        config = AnthropicMessagesConfig(
            provider=endpoint.provider,
            display_name=endpoint.provider,
            messages_base_url=endpoint.base_url,
            api_key=endpoint.api_key,
            headers=endpoint.headers,
            request_timeout_s=endpoint.request_timeout_s,
            stream_idle_timeout_s=endpoint.stream_idle_timeout_s,
            max_output_tokens=endpoint.max_output_tokens,
            models=(model,),
            retry_policy=retry,
        )
        return AnthropicMessagesAdapter(config), route_id, retry
    config = LlmProviderConfig(
        provider=endpoint.provider,
        display_name=endpoint.provider,
        base_url=endpoint.base_url,
        api_key=endpoint.api_key,
        headers=endpoint.headers,
        request_timeout_s=endpoint.request_timeout_s,
        stream_idle_timeout_s=endpoint.stream_idle_timeout_s,
        max_output_tokens=endpoint.max_output_tokens,
        models=(model,),
        retry_policy=retry,
    )
    if protocol == CHAT_COMPLETIONS:
        return OpenAIChatAdapter(config), route_id, retry
    if protocol == RESPONSES:
        return OpenAIResponsesAdapter(config), route_id, retry
    raise ValueError(f"unsupported protocol: {endpoint.protocol!r}")


def _build_llm(
    settings: LocalSettings,
) -> tuple[
    LlmRuntime | None,
    RoutePlan | None,
    ProviderCircuitBreaker,
    bool,
]:
    llm = LlmRuntime()
    routes: list[Route] = []
    breaker = ProviderCircuitBreaker.from_env()
    endpoints = list(settings.configured_endpoints())
    seen_routes: set[str] = set()
    for endpoint in endpoints:
        if not endpoint.capabilities_configured:
            raise ValueError(
                f"model route {endpoint.describe()} is missing context_window "
                "or max_output_tokens"
            )
        adapter, route_id, retry = _build_adapter(endpoint)
        if route_id in seen_routes:
            raise ValueError(
                "fallback must use a different provider/protocol route than primary"
            )
        seen_routes.add(route_id)
        llm.register_adapter([route_id], adapter)
        routes.append(
            Route(
                provider=route_id,
                model=endpoint.model,
                retry_policy=retry,
            )
        )
    if not routes:
        return None, None, breaker, False
    return llm, RoutePlan(routes=tuple(routes)), breaker, True


def _partial_text(session: Any) -> str:
    parts: list[str] = []
    for event in reversed(session.events):
        if event.type in {
            "assistant/message",
            "assistant/attempt",
            "turn/start",
            "turn/end",
        }:
            break
        if event.type == "assistant/stream" and event.data.get("kind") == "text":
            delta = event.data.get("delta")
            if isinstance(delta, str) and delta:
                parts.append(delta)
    return "".join(reversed(parts))


def _message_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts).strip()


def _blocks_text(blocks: Any) -> str:
    if not isinstance(blocks, list):
        return ""
    parts: list[str] = []
    for block in blocks:
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts).strip()


def _error_payload(session_id: str, error: BaseException | None) -> dict[str, Any]:
    if error is None:
        return sse_error_payload(session_id, "UNKNOWN", "unknown error")
    if isinstance(error, LocalError):
        return sse_error_payload(
            session_id,
            error.code,
            str(error),
            retryable=error.retryable,
        )
    if isinstance(error, LlmError):
        return sse_error_payload(
            session_id,
            error.failure.code or "LLM_ERROR",
            str(error) or error.failure.message,
            retryable=error.failure.code in DEFAULT_RETRYABLE_CODES,
        )
    if isinstance(error, CompactionError):
        return sse_error_payload(
            session_id,
            compaction_error_code(error.code),
            str(error) or "compaction failed",
        )
    code = getattr(error, "code", None)
    return sse_error_payload(
        session_id,
        code if isinstance(code, str) and code else "AGENT_ERROR",
        str(error) or type(error).__name__,
        retryable=False,
    )


def view_derived_fields(
    settings: LocalSettings,
    profile: EffectiveModelProfile | None,
    *,
    model_configured: bool,
    fallback_to_primary: bool = False,
) -> dict[str, Any]:
    primary = settings.primary
    return {
        "modelConfigured": model_configured,
        "contextWindow": (
            profile.context_window
            if profile is not None
            else (primary.context_window if fallback_to_primary else None)
        ),
        "maxOutputTokens": (
            profile.max_output_tokens
            if profile is not None
            else (primary.max_output_tokens if fallback_to_primary else None)
        ),
        "compactEnabled": bool(settings.compact_enabled and profile is not None),
        "compactThresholdTokens": profile.threshold if profile is not None else None,
        "compactRetainTokens": profile.retain if profile is not None else None,
        "compactSummaryMaxTokens": (
            profile.summary_max_tokens if profile is not None else None
        ),
        "headroomTokens": settings.compact_headroom_tokens,
    }


def _header_book_id(header: SessionHeader) -> str | None:
    value = header.metadata.get("bookId")
    return value if isinstance(value, str) and value else None


def _session_summary(
    *,
    session_id: str,
    title: str,
    created_at: int,
    updated_at: int,
    event_count: int,
    status: str,
    needs_resume: bool,
    book_id: str | None = None,
    mode: str = "",
) -> dict[str, Any]:
    return {
        "id": session_id,
        "title": title,
        "createdAt": created_at,
        "updatedAt": updated_at,
        "eventCount": event_count,
        "status": status,
        "needsResume": needs_resume,
        "bookId": book_id,
        "mode": mode,
    }


class LocalRuntime:
    def __init__(
        self,
        settings: LocalSettings | None = None,
        *,
        llm: LlmRuntime | None = None,
        route_plan: RoutePlan | None = None,
        circuit_breaker: ProviderCircuitBreaker | None = None,
        tools: ToolRegistry | None = None,
        domains: Sequence[DomainPack] | None = None,
        approval: ApprovalProvider | None = None,
        pre_execute: Callable[[Any], PreToolDecision] | None = None,
        post_execute: Callable[[Any, Any], PostToolDecision | None] | None = None,
    ) -> None:
        self.settings = settings or LocalSettings.from_env()
        self._closed = False
        self._lock = threading.RLock()
        self._states: dict[str, _SessionState] = {}
        self._subscribers: dict[str, set[_Subscription]] = {}
        self._stream_seq = 0
        self._data_version = 0
        self._list_cache_version = -1
        self._list_cache: list[dict[str, Any]] = []
        self._subagent_summary_cache: dict[str, dict[str, Any]] = {}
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
        self._subagent_tool_disposers: list[Callable[[], None]] = []
        self._child_listener_disposers: list[Callable[[], None]] = []
        self._effective = self.settings.effective_profile()
        self._data_dir = Path(self.settings.data_dir)
        self._data_dir.mkdir(parents=True, exist_ok=True)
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
        self._child_listener_disposers.append(remover)
        self._publish(
            parent_id,
            {
                "type": "subagent_event",
                "sessionId": parent_id,
                "childId": session.id,
                "eventTypes": ["session"],
            },
        )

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

    @property
    def context_window(self) -> int | None:
        if self._effective is not None:
            return self._effective.context_window
        return self.settings.primary.context_window

    @property
    def effective_profile(self) -> EffectiveModelProfile | None:
        return self._effective

    @property
    def web_approvals(self) -> bool:
        return self._approval is self.approval_broker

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

    def _on_status(self, session_id: str, status: str) -> None:
        if status == "idle":
            with self._lock:
                state = self._states.get(session_id)
            if state is not None:
                try:
                    state.handle.session.flush()
                except Exception:
                    log.warning("failed to flush session %s", session_id, exc_info=True)
        with self._lock:
            state = self._states.get(session_id)
            if state is not None:
                state.status = status
                if status != "running":
                    state.live_text = ""
            self._data_version += 1
            self._publish(
                session_id,
                {"type": "status", "sessionId": session_id, "status": status},
            )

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

    def _on_events(self, session_id: str, events: list[Any]) -> None:
        with self._lock:
            state = self._states.get(session_id)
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
                self._publish(
                    session_id,
                    {
                        "type": "event",
                        "sessionId": session_id,
                        "event": event.to_record(),
                    },
                )
            self._data_version += 1

    def _compaction(
        self, route: Route, meter: TokenMeter
    ) -> BasicCompactionEngine | None:
        settings = self.settings
        if not settings.compact_enabled or self.llm is None:
            return None
        profile = self._effective
        if profile is None:
            return None
        assert self.route_plan is not None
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
            route_plan=self.route_plan,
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
        mode = session_novel_mode(handle.session.header)
        tool_filter = None
        if mode == NOVEL_MODE_REGULAR:
            tool_filter = tuple(
                tool.name
                for tool in self.tools.get_all()
                if tool.name not in REGULAR_HIDDEN_TOOL_NAMES
            )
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
        )

    def _reject_subagent_session(self, header: SessionHeader | None) -> None:
        if header is not None and header.origin == "subagent":
            raise LocalError(
                "subagent sessions are read-only; open them through the "
                "parent session",
                code="SUBAGENT_SESSION_READ_ONLY",
            )

    def _ensure_state(self, session_id: str) -> _SessionState:
        if self._closed:
            raise RuntimeError("runtime is closed")
        with self._lock:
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

    def _context_tokens(self, state: _SessionState) -> int | None:
        if state.meter is None:
            return None
        session = state.handle.session
        key = (session.seq, session.surface_generation)
        if state.context_key == key:
            return state.context_tokens
        if state.status == "running" and state.context_tokens is not None:
            return state.context_tokens
        try:
            tokens = state.meter.measure(session).total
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
            if event.type != "subagent/catalog":
                continue
            data = event.data
            child_id = data.get("childId")
            if not isinstance(child_id, str) or not child_id or child_id in seen:
                continue
            seen.add(child_id)
            entries.append(
                {
                    "childId": child_id,
                    "name": data.get("name") or child_id,
                    "label": data.get("label") or "",
                    "mode": data.get("mode") or "continuable",
                    "createdAt": data.get("childCreatedAt") or 0,
                }
            )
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
            except Exception:
                return self._summary_payload(
                    parent_id,
                    entry,
                    self._missing_child_summary(),
                    full_result=full_result,
                )
            try:
                fields = self._summarize_child_events(handle.session.events)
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
    ) -> dict[str, Any]:
        if self.subagents is None:
            return {"enabled": False, "capacity": None, "subagents": []}
        if events is None:
            try:
                events = self._read_events(session_id)
            except Exception:
                events = []
        children = [
            self._subagent_summary(session_id, entry)
            for entry in self._catalog_entries(events)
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
            except Exception:
                continue
        return {"enabled": True, "jobs": jobs}

    def kill_job(
        self,
        session_id: str,
        job_id: str,
        reason: str | None = None,
    ) -> dict[str, Any]:
        self._ensure_state(session_id)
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

    def _session_view(self, state: _SessionState) -> dict[str, Any]:
        session = state.handle.session
        with self._lock:
            stream_seq = self._stream_seq
            published = state.published_event_count
            live_text = state.live_text
            status = state.status
            cached = (
                (
                    state.view_messages,
                    state.view_presentations or [],
                    state.view_usage or {},
                    state.view_draft,
                )
                if state.view_seq == published and state.view_messages is not None
                else None
            )
        if cached is not None:
            messages, presentations, usage, draft = cached
            _, all_events = session.snapshot()
            events = all_events[:published]
            event_count = len(events)
            if event_count != published:
                cached = None
        if cached is None:
            event_count, events, raw_messages = session.snapshot_at(published)
            messages = annotate_interrupted_messages(events, raw_messages)
            presentations = presentations_from_events(events)
            usage = usage_from_events(events)
            draft = interrupted_draft_from_events(events)
            with self._lock:
                if event_count >= state.view_seq:
                    state.view_messages = messages
                    state.view_presentations = presentations
                    state.view_usage = usage
                    state.view_draft = draft
                    state.view_seq = event_count
        title = self._title(session.header, lambda: events)
        updated_at = events[-1].time if events else session.header.created_at
        pending = self._pending_items(state)
        fields = view_derived_fields(
            self.settings,
            self._effective,
            model_configured=self.model_configured,
        )
        busy = state.agent.busy if state.agent is not None else False
        return {
            "id": session.id,
            "title": title,
            "bookId": _header_book_id(session.header),
            "mode": session_novel_mode(session.header),
            "createdAt": session.header.created_at,
            "updatedAt": updated_at,
            "status": status,
            "busy": busy,
            "messages": messages,
            "eventCount": event_count,
            "streamSeq": stream_seq,
            "liveText": live_text,
            "interruptedDraft": draft,
            "presentations": presentations,
            "usage": usage,
            "pendingApprovals": self.approval_broker.pending(session.id),
            "circuit": self.circuit_metrics(),
            "instructions": self.instructions_info(),
            "jobs": self.jobs_info(session.id),
            "subagents": self.subagents_info(session.id, events),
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

    def circuit_metrics(self) -> dict[str, Any]:
        return {
            "providers": self.circuit_breaker.snapshot(),
            "counters": self.circuit_breaker.counters(),
            "config": {
                "enabled": self.circuit_breaker.config.enabled,
                "failureThreshold": self.circuit_breaker.config.failure_threshold,
                "cooldownS": self.circuit_breaker.config.cooldown_s,
            },
        }

    def instructions_info(self) -> dict[str, Any]:
        return {
            "files": list(self.settings.instructions_loaded),
            "chars": len(self.settings.instructions),
            "maxBytes": self.settings.instructions_max_bytes,
        }

    def _unloaded_title(self, stat: SessionStat) -> str:
        def load_events() -> Sequence[Any]:
            handle = self.persistence.open(stat.id, access="read")
            try:
                return handle.session.events
            finally:
                handle.close()

        return self._title(stat.header, load_events)

    def list_sessions(self) -> list[dict[str, Any]]:
        with self._lock:
            version = self._data_version
            if self._list_cache_version == version:
                return [dict(item) for item in self._list_cache]
        out: list[dict[str, Any]] = []
        for stat in self.persistence.list():
            if stat.header.origin == "subagent":
                continue
            state = self._states.get(stat.id)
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
                        book_id=view["bookId"],
                        mode=view["mode"],
                    )
                )
                continue
            out.append(
                _session_summary(
                    session_id=stat.id,
                    title=self._unloaded_title(stat),
                    created_at=stat.header.created_at,
                    updated_at=stat.updated_at,
                    event_count=stat.event_count,
                    status="idle",
                    needs_resume=False,
                    book_id=_header_book_id(stat.header),
                    mode=session_novel_mode(stat.header),
                )
            )
        out.sort(key=lambda item: (item["updatedAt"], item["createdAt"]), reverse=True)
        with self._lock:
            self._list_cache = [dict(item) for item in out]
            self._list_cache_version = version
        return out

    def create_session(
        self,
        title: str = "",
        *,
        book_id: str | None = None,
        mode: str | None = None,
    ) -> dict[str, Any]:
        if self._closed:
            raise RuntimeError("runtime is closed")
        normalized_mode = (
            DEFAULT_NOVEL_MODE if mode is None else normalize_novel_mode(mode)
        )
        if normalized_mode is None:
            raise LocalValidationError("mode must be regular or research")
        session_id = uuid.uuid4().hex
        metadata: dict[str, Any] = {
            "title": normalise_title(title, self.settings.title_max_chars),
            NOVEL_MODE_METADATA_KEY: normalized_mode,
        }
        if book_id is not None:
            cleaned = book_id.strip()
            if cleaned:
                metadata["bookId"] = cleaned
        header = SessionHeader(
            id=session_id,
            created_at=now_ms(),
            metadata=metadata,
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
            self._states[session_id] = state
            self._data_version += 1
        return self._session_view(state)

    def get_session(self, session_id: str) -> dict[str, Any]:
        state = self._ensure_state(session_id)
        return self._session_view(state)

    def submit(self, session_id: str, text: str) -> dict[str, Any]:
        self._ensure_state(session_id)
        if not self.model_configured:
            raise ModelNotConfiguredError(
                "model is not configured; set HARNESS_API_KEY and "
                "HARNESS_BASE_URL (or DEEPSEEK_API_KEY) in the environment"
            )
        message = text.strip()
        if not message:
            raise LocalValidationError("message must not be empty")
        state = self._ensure_state(session_id)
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
        self._ensure_state(session_id)
        if not self.model_configured:
            raise ModelNotConfiguredError("model is not configured")
        state = self._ensure_state(session_id)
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
        with self._lock:
            state = self._states.get(session_id)
        if state is not None:
            self._reject_subagent_session(state.handle.session.header)
        else:
            try:
                header = self.persistence.stat(session_id).header
            except Exception:
                header = None
            self._reject_subagent_session(header)
        self.approval_broker.cancel_session(session_id)
        with self._lock:
            state = self._states.pop(session_id, None)
            subscribers = tuple(self._subscribers.pop(session_id, ()))
            self._data_version += 1
            self._list_cache_version = -1
        self._close_subscribers(subscribers)
        if state is not None:
            state.unsubscribe()
            if state.agent is not None:
                self._cancel_agent_orchestration(state.agent)
                try:
                    state.agent.dispose(keep_inbox=False)
                except Exception:
                    log.warning(
                        "failed to dispose agent for %s", session_id, exc_info=True
                    )
            try:
                state.handle.close()
            except Exception:
                pass
        path = self.persistence.path(session_id)
        if not path.is_file():
            raise SessionNotFoundError(session_id)
        path.unlink()
        return True

    def subscribe(
        self, session_id: str
    ) -> tuple[_Subscription, Callable[[], None]]:
        if self._closed:
            raise RuntimeError("runtime is closed")
        self._ensure_state(session_id)
        subscriber = _Subscription(self.settings.sse_queue_max_events)
        with self._lock:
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
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self.approval_broker.cancel_all()
        with self._lock:
            states = list(self._states.values())
            self._states.clear()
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
        for disposer in self._subagent_tool_disposers:
            try:
                disposer()
            except Exception:
                pass
        self._subagent_tool_disposers = []
        for remover in self._child_listener_disposers:
            try:
                remover()
            except Exception:
                pass
        self._child_listener_disposers = []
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


__all__ = ["LocalRuntime"]
