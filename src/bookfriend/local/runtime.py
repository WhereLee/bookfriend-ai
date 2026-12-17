from __future__ import annotations

import queue
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..harness.agent import (
    Agent,
    AgentCancelCause,
    AgentLoop,
    AgentOptions,
    new_user_message,
)
from ..harness.compaction import (
    BasicCompactionEngine,
    CompactSpec,
    LlmSummarizer,
)
from ..harness.context import SystemPrompt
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
    now_ms,
)
from ..harness.session.jsonl import JsonlSessionHandle
from ..harness.session.types import SessionNotFoundError
from ..harness.tools import ToolRegistry
from .config import LocalSettings, ModelEndpoint


@dataclass
class _SessionState:
    handle: JsonlSessionHandle
    loop: AgentLoop | None
    agent: Agent | None
    meter: TokenMeter | None
    unsubscribe: Callable[[], None]
    status: str = "idle"


def _build_adapter(
    endpoint: ModelEndpoint,
) -> tuple[Any, str, RetryPolicy]:
    protocol = normalize_protocol(endpoint.protocol)
    route_id = protocol_route_id(endpoint.provider, protocol)
    retry = RetryPolicy(
        max_retries=endpoint.max_retries,
        timeout_max_retries=endpoint.timeout_max_retries,
    )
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
) -> tuple[LlmRuntime | None, RoutePlan | None, ProviderCircuitBreaker, bool]:
    llm = LlmRuntime()
    routes: list[Route] = []
    breaker = ProviderCircuitBreaker.from_env()
    endpoints = [settings.primary]
    if settings.fallback is not None and settings.fallback.configured:
        endpoints.append(settings.fallback)
    seen_routes: set[str] = set()
    for endpoint in endpoints:
        if not endpoint.configured:
            continue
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


def _title_from_messages(messages: list[dict[str, Any]]) -> str:
    for message in messages:
        if message.get("role") != "user":
            continue
        text = _message_text(message)
        if text:
            compact = " ".join(text.split())
            return compact[:80]
    return "New chat"


class LocalRuntime:

    def __init__(
        self,
        settings: LocalSettings | None = None,
        *,
        llm: LlmRuntime | None = None,
        route_plan: RoutePlan | None = None,
        circuit_breaker: ProviderCircuitBreaker | None = None,
        tools: ToolRegistry | None = None,
    ) -> None:
        self.settings = settings or LocalSettings.from_env()
        self._data_dir = Path(self.settings.data_dir)
        self._data_dir.mkdir(parents=True, exist_ok=True)
        self.persistence = JsonlSessionPersistence(self._data_dir / "sessions")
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
        self._lock = threading.RLock()
        self._states: dict[str, _SessionState] = {}
        self._subscribers: dict[str, set[queue.Queue[dict[str, Any]]]] = {}
        self._closed = False

    @property
    def context_window(self) -> int:
        return self.settings.primary.context_window

    def _publish(self, session_id: str, payload: dict[str, Any]) -> None:
        with self._lock:
            subscribers = tuple(self._subscribers.get(session_id, ()))
        for subscriber in subscribers:
            subscriber.put(payload)

    def _on_status(self, session_id: str, status: str) -> None:
        with self._lock:
            state = self._states.get(session_id)
            if state is not None:
                state.status = status
        if status == "idle":
            with self._lock:
                state = self._states.get(session_id)
            if state is not None:
                try:
                    state.handle.session.flush()
                except Exception:
                    pass
        self._publish(
            session_id,
            {"type": "status", "sessionId": session_id, "status": status},
        )

    def _on_live(self, session_id: str, payload: dict[str, Any]) -> None:
        self._publish(
            session_id,
            {"type": "live", "sessionId": session_id, "delta": payload},
        )

    def _on_error(self, session_id: str, error: BaseException | None) -> None:
        self._publish(
            session_id,
            {
                "type": "error",
                "sessionId": session_id,
                "message": str(error) if error is not None else "unknown error",
            },
        )

    def _on_events(self, session_id: str, events: list[Any]) -> None:
        for event in events:
            self._publish(
                session_id,
                {
                    "type": "event",
                    "sessionId": session_id,
                    "event": event.to_record(),
                },
            )

    def _compaction(
        self, route: Route, meter: TokenMeter
    ) -> BasicCompactionEngine | None:
        settings = self.settings
        if not settings.compact_enabled or self.llm is None:
            return None
        assert self.route_plan is not None
        spec = CompactSpec(
            context_window=settings.primary.context_window,
            reserved_completion=settings.primary.max_output_tokens,
            headroom=settings.compact_headroom_tokens,
            threshold_ratio=settings.compact_threshold_ratio,
            retain_ratio=settings.compact_retain_ratio,
            retain_tokens=settings.compact_retain_tokens,
            summary_max_tokens=settings.compact_summary_max_tokens,
        )
        summarizer = LlmSummarizer(
            self.llm,
            provider=route.provider,
            model=route.model,
            max_tokens=settings.compact_summary_max_tokens,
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
        if not self.model_configured or self.llm is None or self.route_plan is None:
            return _SessionState(
                handle=handle,
                loop=None,
                agent=None,
                meter=None,
                unsubscribe=unsubscribe,
            )
        route = self.route_plan.routes[0]
        meter = TokenMeter()
        compaction = self._compaction(route, meter)
        loop = AgentLoop(
            llm=self.llm,
            tool_registry=self.tools,
            system_prompt=SystemPrompt(default_text=self.settings.system_prompt),
            token_meter=meter,
            compaction=compaction,
            persist_stream_events=False,
            live_stream_listener=self._on_live,
            status_listener=lambda status: self._on_status(session_id, status),
            error_listener=lambda error: self._on_error(session_id, error),
            circuit_breaker=self.circuit_breaker,
        )
        options = AgentOptions(
            provider=route.provider,
            model=route.model,
            temperature=self.settings.temperature,
            turn_time_budget_s=self.settings.turn_time_budget_s,
            max_steps=self.settings.max_steps,
            max_tool_calls=self.settings.max_tool_calls,
            route_plan=self.route_plan,
        )
        agent = loop.resume(handle.session, options).agent
        return _SessionState(
            handle=handle,
            loop=loop,
            agent=agent,
            meter=meter,
            unsubscribe=unsubscribe,
        )

    def _ensure_state(self, session_id: str) -> _SessionState:
        with self._lock:
            state = self._states.get(session_id)
            if state is not None:
                return state
            handle = self.persistence.open(session_id, access="write")
            state = self._build_state(handle)
            self._states[session_id] = state
            return state

    def _session_view(self, state: _SessionState) -> dict[str, Any]:
        session = state.handle.session
        messages = session.derive_messages()
        title = (
            str(session.header.metadata.get("title") or "").strip()
            or _title_from_messages(messages)
        )
        updated_at = (
            session.events[-1].time if session.events else session.header.created_at
        )
        context_tokens: int | None = None
        if state.meter is not None:
            try:
                context_tokens = state.meter.measure(session).total
            except Exception:
                context_tokens = None
        return {
            "id": session.id,
            "title": title,
            "createdAt": session.header.created_at,
            "updatedAt": updated_at,
            "status": state.status,
            "messages": messages,
            "eventCount": session.seq,
            "contextTokens": context_tokens,
            "contextWindow": self.context_window,
            "modelConfigured": self.model_configured,
        }

    def list_sessions(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for stat in self.persistence.list():
            state = self._states.get(stat.id)
            if state is not None:
                view = self._session_view(state)
                out.append(
                    {
                        "id": view["id"],
                        "title": view["title"],
                        "createdAt": view["createdAt"],
                        "updatedAt": view["updatedAt"],
                        "eventCount": view["eventCount"],
                        "status": view["status"],
                    }
                )
                continue
            title = str(stat.header.metadata.get("title") or "").strip()
            if not title:
                try:
                    handle = self.persistence.open(stat.id, access="read")
                    try:
                        title = _title_from_messages(
                            handle.session.derive_messages()
                        )
                    finally:
                        handle.close()
                except Exception:
                    title = "New chat"
            out.append(
                {
                    "id": stat.id,
                    "title": title or "New chat",
                    "createdAt": stat.header.created_at,
                    "updatedAt": stat.updated_at,
                    "eventCount": stat.event_count,
                    "status": "idle",
                }
            )
        out.sort(key=lambda item: (item["updatedAt"], item["createdAt"]), reverse=True)
        return out

    def create_session(self, title: str = "") -> dict[str, Any]:
        session_id = uuid.uuid4().hex
        header = SessionHeader(
            id=session_id,
            created_at=now_ms(),
            metadata={"title": title.strip()[:200]},
        )
        handle = self.persistence.create(header)
        state = self._build_state(handle)
        with self._lock:
            self._states[session_id] = state
        return self._session_view(state)

    def get_session(self, session_id: str) -> dict[str, Any]:
        state = self._ensure_state(session_id)
        return self._session_view(state)

    def submit(self, session_id: str, text: str) -> dict[str, Any]:
        state = self._ensure_state(session_id)
        if not self.model_configured:
            raise RuntimeError(
                "model is not configured; set HARNESS_API_KEY and "
                "HARNESS_BASE_URL (or DEEPSEEK_API_KEY) in the environment"
            )
        message = text.strip()
        if not message:
            raise ValueError("message must not be empty")
        assert state.agent is not None
        state.agent.followup(new_user_message(message))
        return {"accepted": True, "sessionId": session_id}

    def cancel(self, session_id: str) -> bool:
        state = self._ensure_state(session_id)
        if state.agent is None:
            return False
        if state.agent.status != "running":
            return False
        state.agent.cancel(AgentCancelCause("user"))
        return True

    def compact(self, session_id: str) -> dict[str, Any]:
        if not self.model_configured:
            raise RuntimeError("model is not configured")
        state = self._ensure_state(session_id)
        if state.agent is None:
            raise RuntimeError("session has no active agent")
        result = state.agent.compact_now()
        return {
            "compacted": result is not None,
            "sessionId": session_id,
        }

    def delete_session(self, session_id: str) -> bool:
        with self._lock:
            state = self._states.pop(session_id, None)
            subscribers = tuple(self._subscribers.pop(session_id, ()))
        for subscriber in subscribers:
            subscriber.put({"type": "closed"})
        if state is not None:
            state.unsubscribe()
            if state.agent is not None:
                try:
                    state.agent.dispose()
                except Exception:
                    pass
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
    ) -> tuple[queue.Queue[dict[str, Any]], Callable[[], None]]:
        self._ensure_state(session_id)
        subscriber: queue.Queue[dict[str, Any]] = queue.Queue()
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
            states = list(self._states.values())
            self._states.clear()
            subscriber_buses = list(self._subscribers.values())
            self._subscribers.clear()
        for subscribers in subscriber_buses:
            for subscriber in subscribers:
                subscriber.put({"type": "closed"})
        for state in states:
            state.unsubscribe()
            if state.agent is not None:
                try:
                    state.agent.dispose()
                except Exception:
                    pass
            try:
                state.handle.close()
            except Exception:
                pass

    def __enter__(self) -> "LocalRuntime":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


__all__ = ["LocalRuntime"]
