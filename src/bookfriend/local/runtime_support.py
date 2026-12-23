from __future__ import annotations

import json
import logging
import queue
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from ..harness.agent import (
    Agent,
    AgentLoop,
    InboxProjection,
)
from ..harness.compaction import (
    CompactionError,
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
    SessionHeader,
)
from ..harness.session.jsonl import JsonlSessionHandle
from ..harness.tools import (
    PreToolDecision,
)
from .config import (
    EffectiveModelProfile,
    LocalSettings,
    ModelEndpoint,
)
from .errors import (
    LocalError,
    LocalValidationError,
    compaction_error_code,
    sse_error_payload,
)

log = logging.getLogger(__name__)
_ANTHROPIC_X_API_KEY_PROVIDERS = frozenset({"hy4", "hunyuan", "tokenhub"})


class _Subscription(queue.Queue):
    def __init__(self, maxsize: int) -> None:
        super().__init__(maxsize=maxsize)
        self.overflow = False

def _default_pre_execute(execution: Any) -> PreToolDecision:
    definition = execution.definition
    if definition.read_only and not definition.requires_approval:
        return PreToolDecision("allow")
    return PreToolDecision("ask")

@dataclass(frozen=True)
class _ModelRouteChoice:
    endpoint: ModelEndpoint
    route: Route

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
    context_key: tuple[Any, ...] | None = None
    context_tokens: int | None = None
    context_tool_key: tuple[tuple[str, int], ...] | None = None
    context_tool_meter: TokenMeter | None = None
    live_text: str = ""
    view_presentations: list[dict[str, Any]] | None = None
    view_usage: dict[str, Any] | None = None
    view_draft: dict[str, Any] | None = None
    published_event_count: int = 0
    route_plan: RoutePlan | None = None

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
            auth_style=(
                "x-api-key"
                if endpoint.provider in _ANTHROPIC_X_API_KEY_PROVIDERS
                else "bearer"
            ),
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
                "each configured model route must use a different provider/protocol route"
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
        log.info("configured model route %s -> %s", endpoint.describe(), route_id)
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

def _json_object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping) or not all(
        isinstance(key, str) for key in value
    ):
        raise LocalValidationError(f"{label} must be a JSON object")
    try:
        encoded = json.dumps(dict(value), ensure_ascii=False, allow_nan=False)
        decoded = json.loads(encoded)
    except (TypeError, ValueError) as exc:
        raise LocalValidationError(f"{label} must be JSON-serializable") from exc
    if not isinstance(decoded, dict):
        raise LocalValidationError(f"{label} must be a JSON object")
    return decoded

def _events_need_resume(
    header: SessionHeader,
    inherited_event_count: int,
    events: Sequence[Any],
) -> bool:
    try:
        projection = InboxProjection()
        state = projection.init(header, inherited_event_count)
        for event in events:
            state = projection.apply(state, event)
    except Exception:
        return False
    return bool(
        state.queues["next-turn"]
        or state.queues["next-step"]
        or state.claim["pending"]
        or state.claim["interrupted"]
    )

def _session_summary(
    *,
    session_id: str,
    title: str,
    created_at: int,
    updated_at: int,
    event_count: int,
    status: str,
    needs_resume: bool,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": session_id,
        "title": title,
        "createdAt": created_at,
        "updatedAt": updated_at,
        "eventCount": event_count,
        "status": status,
        "needsResume": needs_resume,
    }
    for key, value in (extra or {}).items():
        if key not in item:
            item[key] = value
    return item

