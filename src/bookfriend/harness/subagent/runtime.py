
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Mapping, Sequence

from ..agent.loop import Agent, AgentLoop
from ..agent.types import AgentCancelCause, AgentOptions
from ..callbacks import note_failure, run_callback
from ..llm.fallback import RoutePlan
from ..llm.types import TextBlock
from ..session.types import SessionAlreadyOwnedError
from ..session import (
    Session,
    SessionEvent,
    SessionHandle,
    SessionHeader,
    SessionPersistence,
    now_ms,
)
from ..session.payloads import (
    session_end_seed_data,
    subagent_catalog_data,
    subagent_descriptor_data,
    subagent_run_data,
)
from ..standards import DIAGNOSTIC_MAX_BYTES
from ..tools import (
    INVALID_ARGS,
    ToolDefinition,
    ToolOutput,
    ToolRegistry,
    ToolRuntimeError,
    current_tool_context,
    validate_schema_value,
)
from .errors import SubagentError
from .names import ROOT_AGENT_NAME, NameReservations, is_agent_name, join_agent_path
from .types import (
    SubagentActivation,
    SubagentActivationSpec,
    SubagentCapacity,
    SubagentResult,
    SubagentRunInfo,
    SubagentStopReason,
)

CATALOG_VERSION = 3
DESCRIPTOR_VERSION = 3
_log = logging.getLogger(__name__)
_DESCRIPTOR_KEYS = frozenset(
    {
        "version",
        "mode",
        "provider",
        "label",
        "agentProvider",
        "agentModel",
        "agentReasoningEffort",
        "persona",
        "toolFilter",
    }
)
STRUCTURED_OUTPUT_TOOL = "structured_output"
STRUCTURED_OUTPUT_INSTRUCTION = (
    "When you have your final answer, you MUST report it by calling the "
    "`structured_output` tool with arguments matching its parameter schema "
    "exactly. Do not finish with a plain text answer: only the tool call "
    "counts as your result."
)
_TASK_GUIDANCE = (
    "Your final answer is delivered automatically if your parent is still "
    "online. Include the result and relevant evidence in that answer; the "
    "parent does not receive your full transcript, tool output, or reasoning. "
    "If your last action is a message to your parent, the completion notice "
    "omits your final answer; include the result and relevant evidence in "
    "that message."
)
_MAX_DIAGNOSTIC_BYTES = DIAGNOSTIC_MAX_BYTES
SETTLE_WAIT_SECONDS = 5.0
_DEFAULT_MAX_ACTIVE_TOTAL = object()


def _configured_max_active_total(value: Any) -> int | None:
    if value is _DEFAULT_MAX_ACTIVE_TOTAL:
        raw = os.environ.get("HARNESS_MAX_ACTIVE_SUBAGENTS", "").strip()
        if raw:
            try:
                parsed = int(raw)
            except ValueError:
                parsed = 0
            if parsed > 0:
                return parsed
        return 64
    return value


def _text_blocks(blocks: Sequence[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for block in blocks:
        if (
            isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
            and block["text"]
        ):
            out.append(dict(block))
    return out


def _parent_turn_token(agent: Any) -> Any | None:
    phase = getattr(agent, "_phase", None)
    token = getattr(phase, "token", None)
    if token is None or not callable(getattr(token, "add_callback", None)):
        return None
    return token


def _completed_turn_prefix(session: Session) -> list[SessionEvent]:
    last_end = -1
    for index, event in enumerate(session.events):
        if event.type == "turn/end":
            last_end = index
    if last_end < 0:
        return []
    return list(session.events[: last_end + 1])


def _last_assistant_output(events: Sequence[SessionEvent]) -> tuple[dict[str, Any], ...]:
    candidate: tuple[dict[str, Any], ...] | None = None
    partial: list[str] = []
    for event in events:
        if event.type == "assistant/message":
            message = event.data.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, list) and content:
                candidate = tuple(
                    dict(block) for block in content if isinstance(block, dict)
                )
        if event.type in {"assistant/message", "assistant/attempt"}:
            for record in event.data.get("stream") or []:
                if (
                    isinstance(record, dict)
                    and record.get("type") == "text"
                    and isinstance(record.get("text"), str)
                ):
                    partial.append(record["text"])
    if candidate is not None:
        return candidate
    text = "".join(partial)
    return ({"type": "text", "text": text},) if text else ()


def _last_turn_end(events: Sequence[SessionEvent]) -> dict[str, Any] | None:
    for event in reversed(events):
        if event.type == "turn/end":
            reason = event.data.get("reason")
            return dict(reason) if isinstance(reason, dict) else {"kind": "completed"}
    return None


def _stop_reason(
    reason: Mapping[str, Any] | None, *, cleared: bool
) -> SubagentStopReason:
    kind = reason.get("kind") if reason is not None else None
    if kind == "max-tokens":
        return "max-tokens"
    if kind in {"aborted", "interrupted"}:
        return "aborted"
    if kind == "error":
        return "error"
    if kind == "blocked":
        return "refusal"
    if kind in {None, "completed"}:
        return "aborted" if cleared else "completed"
    return "error"


def _diagnostic_of(
    reason: Mapping[str, Any] | None, failure: BaseException | None
) -> str | None:
    text: str | None = None
    if failure is not None:
        text = str(failure) or type(failure).__name__
    elif isinstance(reason, Mapping):
        error = reason.get("error")
        if isinstance(error, Mapping):
            message = error.get("message")
            code = error.get("code")
            text = str(message) if message else (str(code) if code else None)
        elif reason.get("reason") is not None and isinstance(reason.get("reason"), Mapping):
            text = str(reason["reason"].get("reason") or "")
    if not text:
        return None
    encoded = text.encode("utf-8")
    if len(encoded) > _MAX_DIAGNOSTIC_BYTES:
        text = encoded[:_MAX_DIAGNOSTIC_BYTES].decode("utf-8", "ignore")
    return text


def settlement_summary(name: str, stop_reason: SubagentStopReason) -> str:
    subject = f"Background subagent {name}"
    if stop_reason == "completed":
        return f"{subject} finished and will do no further work unless you send it more."
    if stop_reason == "aborted":
        return f"{subject} was stopped before it finished."
    if stop_reason == "max-tokens":
        return f"{subject} ran out of room before it finished."
    if stop_reason == "refusal":
        return f"{subject} declined the task."
    return f"{subject} failed before it finished."


def _settlement_message(
    act: "_Activation", terminal: SubagentResult
) -> dict[str, Any]:
    summary = settlement_summary(act.name, terminal.stop_reason)
    texts: list[str] = [summary]
    closing = _text_blocks(terminal.output)
    if act.omit_closing_text:
        texts.append(
            "It sent you a message just before finishing, so its closing "
            "message is omitted."
        )
    elif not closing:
        texts.append("It left no closing message.")
    else:
        texts.append("Its closing message:")
        texts.extend(block["text"] for block in closing)
    if terminal.structured is not None:
        texts.append(
            "Structured result: "
            + json.dumps(
                terminal.structured, ensure_ascii=False, separators=(",", ":")
            )
        )
    if terminal.diagnostic is not None:
        texts.append(terminal.diagnostic)
    return {
        "id": uuid.uuid4().hex,
        "role": "user",
        "content": [{"type": "text", "text": text} for text in texts],
        "source": {
            "kind": "subagent-settled",
            "form": "notice",
            "summary": summary,
            "stopReason": terminal.stop_reason,
            "senderSessionId": act.child_id,
        },
    }


def _agent_message(
    sender_id: str, sender_name: str, content: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    blocks: list[dict[str, Any]] = [
        {"type": "text", "text": f"Agent {sender_name} sent a message: "}
    ]
    blocks.extend(dict(block) for block in content)
    return {
        "id": uuid.uuid4().hex,
        "role": "user",
        "content": blocks,
        "source": {
            "kind": "agent-message",
            "form": "relay",
            "senderSessionId": sender_id,
        },
    }


@dataclass
class _StructuredCapture:
    schema: Mapping[str, Any]
    call_id: str | None = None
    value: Any | None = None
    closed: bool = False

    def accepts_input(self) -> bool:
        return not self.closed

    def captured(self) -> dict[str, Any] | None:
        if self.call_id is None:
            return None
        return {"value": self.value}


@dataclass
class _Activation:
    child_id: str
    run_id: str
    provider: str
    label: str
    name: str
    root: Agent
    parent: Agent | None
    ancestors: tuple[str, ...]
    delivery: str
    session_handle: SessionHandle
    agent: Agent
    epoch_start_seq: int
    release_slot: Callable[[], None]
    release_name: Callable[[], None]
    lock: threading.RLock
    structured: _StructuredCapture | None = None
    accepted: bool = False
    closing: bool = False
    closed: bool = False
    cleared_input: bool = False
    omit_closing_text: bool = False
    result: SubagentResult | None = None
    failure: BaseException | None = None
    event: threading.Event = field(default_factory=threading.Event)
    watcher: threading.Thread | None = None
    parent_cancel_remover: Callable[[], None] | None = None
    tool_cancel_remover: Callable[[], None] | None = None
    suppress_notify: bool = False
    stop_requested: bool = False
    waiters: list[threading.Event] = field(default_factory=list)

    def add_waiter(self, waiter: threading.Event) -> None:
        with self.lock:
            if self.event.is_set():
                waiter.set()
            else:
                self.waiters.append(waiter)

    @property
    def run_info(self) -> SubagentRunInfo:
        return SubagentRunInfo(
            run_id=self.run_id,
            provider=self.provider,
            parent_session_id=(self.ancestors[-1] if self.ancestors else self.root.id),
            child_id=self.child_id,
        )


class SubagentRuntime:

    def __init__(
        self,
        *,
        loop: AgentLoop,
        persistence: SessionPersistence,
        max_active_subagents: int = 8,
        max_depth: int = 1,
        max_active_total: Any = _DEFAULT_MAX_ACTIVE_TOTAL,
        allow_idle_wake: Callable[[Any], bool] | None = None,
        clock: Callable[[], int] = now_ms,
    ) -> None:
        if (
            isinstance(max_active_subagents, bool)
            or not isinstance(max_active_subagents, int)
            or max_active_subagents < 1
        ):
            raise ValueError("max_active_subagents must be a positive integer")
        if (
            isinstance(max_depth, bool)
            or not isinstance(max_depth, int)
            or max_depth < 0
        ):
            raise ValueError("max_depth must be a non-negative integer")
        max_active_total = _configured_max_active_total(max_active_total)
        if max_active_total is not None and (
            isinstance(max_active_total, bool)
            or not isinstance(max_active_total, int)
            or max_active_total < 1
        ):
            raise ValueError(
                "max_active_total must be a positive integer or None"
            )
        if allow_idle_wake is not None and not callable(allow_idle_wake):
            raise TypeError("allow_idle_wake must be callable or None")
        self.loop = loop
        self.persistence = persistence
        self.max_active_subagents = max_active_subagents
        self.max_depth = max_depth
        self.max_active_total = max_active_total
        self._allow_idle_wake = allow_idle_wake
        self.clock = clock
        self._lock = threading.RLock()
        self._agents: dict[str, Agent] = {}
        self._resident: dict[str, _Activation] = {}
        self._locks: dict[str, threading.RLock] = {}
        self._slots: dict[str, set[str]] = {}
        self._names = NameReservations()
        self._closed = False
        self._route_plan: RoutePlan | None = None
        self._wait_seen: dict[str, set[str]] = {}
        self._settling: dict[str, threading.Event] = {}
        self._session_listeners: list[Callable[[Session], None]] = []
        self._session_end_listeners: list[Callable[[str], None]] = []
        self._announced_sessions: set[str] = set()
        self._wait_cond = threading.Condition(self._lock)


    def register(self, agent: Agent) -> None:
        with self._lock:
            existing = self._agents.get(agent.id)
            if existing is not None and existing is not agent:
                raise SubagentError(
                    f'agent id "{agent.id}" is already registered', "UNAUTHORIZED"
                )
            self._agents[agent.id] = agent

    def unregister(self, agent: Agent) -> None:
        with self._lock:
            if self._agents.get(agent.id) is agent:
                del self._agents[agent.id]

    def add_session_listener(
        self, listener: Callable[[Session], None]
    ) -> Callable[[], None]:

        with self._lock:
            self._session_listeners.append(listener)

        def remove() -> None:
            with self._lock:
                try:
                    self._session_listeners.remove(listener)
                except ValueError:
                    return

        return remove

    def add_session_end_listener(
        self, listener: Callable[[str], None]
    ) -> Callable[[], None]:
        with self._lock:
            self._session_end_listeners.append(listener)

        def remove() -> None:
            with self._lock:
                try:
                    self._session_end_listeners.remove(listener)
                except ValueError:
                    return

        return remove

    def _announce_session(self, session: Session) -> None:
        with self._lock:
            listeners = tuple(self._session_listeners)
            self._announced_sessions.add(session.id)
        for listener in listeners:
            try:
                listener(session)
            except Exception:
                _log.warning(
                    "subagent session listener failed for %s",
                    session.id,
                    exc_info=True,
                )

    def _announce_session_end(self, session_id: str) -> None:
        with self._lock:
            if session_id not in self._announced_sessions:
                return
            self._announced_sessions.discard(session_id)
            listeners = tuple(self._session_end_listeners)
        for listener in listeners:
            try:
                listener(session_id)
            except Exception:
                _log.warning(
                    "subagent session end listener failed for %s",
                    session_id,
                    exc_info=True,
                )

    def live_agent(self, session_id: str) -> Agent | None:
        with self._lock:
            return self._agents.get(session_id)

    def _exact_live(self, agent: Agent) -> None:
        with self._lock:
            if self._agents.get(agent.id) is not agent:
                raise SubagentError(
                    "subagent operations require the exact live agent", "UNAUTHORIZED"
                )

    def root_of(self, caller: Agent) -> Agent:
        self._exact_live(caller)
        with self._lock:
            activation = self._resident.get(caller.id)
        if activation is not None:
            with self._lock:
                live_root = self._agents.get(activation.root.id)
            if live_root is activation.root:
                return activation.root
            raise SubagentError(
                "agent has no active runtime owner", "UNAUTHORIZED"
            )
        header = caller.session.header
        if header.origin == "subagent" or header.parent_session is not None:
            raise SubagentError("agent has no active runtime owner", "UNAUTHORIZED")
        return caller

    def _assert_admitting(self, agent: Agent) -> None:
        with self._lock:
            closed = self._closed
        if closed:
            raise SubagentError(
                "subagent runtime is shutting down; the operation was not accepted",
                "UNAUTHORIZED",
            )
        self._exact_live(agent)

    def capacity_of(self, agent: Agent) -> SubagentCapacity:
        root = self.root_of(agent)
        with self._lock:
            running = len(self._slots.get(root.id, ()))
        return SubagentCapacity(running=running, limit=self.max_active_subagents)

    def active_total(self) -> int:
        with self._lock:
            return sum(len(pool) for pool in self._slots.values())

    def _sync_agent_route(self, agent: Agent) -> None:
        plan = self._route_plan
        if plan is None or agent.busy or agent.options.route_plan is plan:
            return
        agent.set_route_plan(plan)

    def set_route_plan(self, route_plan: RoutePlan) -> None:
        if not isinstance(route_plan, RoutePlan):
            raise TypeError("route_plan must be a RoutePlan")
        with self._lock:
            self._route_plan = route_plan
            agents = list(self._agents.values())
        for agent in agents:
            if not agent.busy:
                agent.set_route_plan(route_plan)

    def active_for_root(self, root_id: str) -> int:
        with self._lock:
            return len(self._slots.get(root_id, ()))

    def capacity_snapshot(self) -> dict[str, Any]:
        with self._lock:
            by_root = {
                root_id: len(pool)
                for root_id, pool in self._slots.items()
                if pool
            }
        return {
            "active": sum(by_root.values()),
            "limit": self.max_active_total,
            "byRoot": by_root,
        }

    def _child_lock(self, child_id: str) -> threading.RLock:
        with self._lock:
            lock = self._locks.get(child_id)
            if lock is None:
                lock = threading.RLock()
                self._locks[child_id] = lock
            return lock

    def _reserve_slot(self, root_id: str) -> Callable[[], None]:
        with self._lock:
            pool = self._slots.setdefault(root_id, set())
            if len(pool) >= self.max_active_subagents:
                raise SubagentError(
                    "subagent limit reached (active child limit: "
                    f"{self.max_active_subagents}); wait for an existing child "
                    "to finish or complete this work with the current agents",
                    "ACTIVATION_LIMIT_REACHED",
                )
            if self.max_active_total is not None:
                active_total = sum(
                    len(active) for active in self._slots.values()
                )
                if active_total >= self.max_active_total:
                    raise SubagentError(
                        "subagent global limit reached (active subagent limit: "
                        f"{self.max_active_total}); wait for an existing "
                        "subagent to finish or complete this work with the "
                        "current agents",
                        "ACTIVATION_LIMIT_REACHED",
                    )
            token = uuid.uuid4().hex
            pool.add(token)
            released = False

            def release() -> None:
                nonlocal released
                with self._lock:
                    if released:
                        return
                    released = True
                    pool.discard(token)
                    if not pool:
                        self._slots.pop(root_id, None)

            return release

    def _session_for_read(self, session_id: str) -> tuple[Session, Any | None]:
        with self._lock:
            activation = self._resident.get(session_id)
            agent = self._agents.get(session_id)
        if activation is not None:
            return activation.session_handle.session, None
        if agent is not None:
            return agent.session, None
        handle = self.persistence.open(session_id, access="read")
        return handle.session, handle

    def _catalog_entries(self, parent_id: str) -> list[dict[str, Any]]:
        session, handle = self._session_for_read(parent_id)
        try:
            entries: list[dict[str, Any]] = []
            for event in session.events:
                if event.seq < session.inherited_event_count:
                    continue
                if event.type != "subagent/catalog":
                    continue
                entries.append(
                    {
                        "childId": str(event.data.get("childId")),
                        "name": str(event.data.get("name")),
                        "label": str(event.data.get("label") or ""),
                        "mode": str(event.data.get("mode")),
                        "createdAt": int(event.data.get("childCreatedAt") or 0),
                    }
                )
            return entries
        finally:
            if handle is not None:
                handle.close()

    def _lineage(self, root_id: str, target_id: str) -> tuple[str, ...] | None:
        if root_id == target_id:
            return (root_id,)
        stack: list[tuple[str, tuple[str, ...]]] = [(root_id, (root_id,))]
        seen = {root_id}
        while stack:
            parent_id, chain = stack.pop()
            try:
                children = self._catalog_entries(parent_id)
            except Exception:
                continue
            for entry in children:
                child_id = entry["childId"]
                if child_id in seen:
                    continue
                seen.add(child_id)
                child_chain = chain + (child_id,)
                if child_id == target_id:
                    return child_chain
                stack.append((child_id, child_chain))
        return None

    def _assert_tree_member(self, root: Agent, target_id: str) -> None:
        if target_id == root.id:
            return
        if self._lineage(root.id, target_id) is None:
            raise SubagentError(
                f'agent "{target_id}" was not found in this subagent tree; '
                "use list_agents to see the names",
                "AGENT_NAME_NOT_FOUND",
            )

    def _agent_name(self, agent: Agent) -> str:
        with self._lock:
            activation = self._resident.get(agent.id)
        return activation.name if activation is not None else ROOT_AGENT_NAME

    def _path_of(self, agent: Agent) -> str | None:
        root = self.root_of(agent)
        if agent.id == root.id:
            return None
        members, _diagnostics = self.list_descendants(root.id)
        for entry in members:
            if entry["id"] == agent.id:
                return entry["path"] or entry["id"]
        return self._agent_name(agent)

    def resolve_name(self, caller: Agent, name: str) -> str:
        if not isinstance(name, str) or not name:
            raise SubagentError("agent name must not be empty", "AGENT_NAME_NOT_FOUND")
        root = self.root_of(caller)
        if name == ROOT_AGENT_NAME:
            return root.id
        if "/" in name:
            current = root.id
            for segment in name.split("/"):
                if not is_agent_name(segment):
                    raise SubagentError(
                        f"agent name {name!r} was not found in this subagent tree; "
                        "use list_agents to see the names",
                        "AGENT_NAME_NOT_FOUND",
                    )
                match = None
                for entry in self._catalog_entries(current):
                    if entry["name"] == segment:
                        match = entry
                        break
                if match is None:
                    raise SubagentError(
                        f"agent name {name!r} was not found in this subagent tree; "
                        "use list_agents to see the names",
                        "AGENT_NAME_NOT_FOUND",
                    )
                current = match["childId"]
            return current
        for entry in self._catalog_entries(root.id):
            if entry["name"] == name:
                return entry["childId"]
        return name


    def start_activation(self, spec: SubagentActivationSpec) -> SubagentActivation:
        if not isinstance(spec, SubagentActivationSpec):
            raise TypeError("spec must be a SubagentActivationSpec")
        if spec.provider not in {"spawn", "fork"}:
            raise SubagentError(
                f'unknown subagent provider "{spec.provider}"', "UNKNOWN_PROVIDER"
            )
        parent = spec.parent
        root = self.root_of(parent)
        self._assert_admitting(parent)
        parent_token = _parent_turn_token(parent)
        if parent_token is not None and bool(
            getattr(parent_token, "cancelled", False)
        ):
            raise SubagentError(
                "subagent activation was cancelled before publication",
                "ACTIVATION_CLOSING",
            )
        if spec.delivery == "caller":
            tool_context = current_tool_context()
            tool_cancel = getattr(tool_context, "cancel", None)
            if tool_cancel is not None and bool(
                getattr(tool_cancel, "cancelled", False)
            ):
                raise SubagentError(
                    "subagent activation was cancelled before publication",
                    "ACTIVATION_CLOSING",
                )
        depth = self._resolve_depth(parent, spec.max_depth)
        committed = {entry["name"] for entry in self._catalog_entries(parent.id)}
        name, release_name = self._names.reserve(parent.id, committed, spec.name)
        try:
            child_id = spec.child_id or uuid.uuid4().hex
            if not isinstance(child_id, str) or not child_id:
                raise ValueError("child_id must be a non-empty string")
            lock = self._child_lock(child_id)
            with lock:
                self._check_signal(spec.signal)
                with self._lock:
                    resident = self._resident.get(child_id)
                if resident is not None or self.persistence.stat(child_id) is not None:
                    raise SubagentError(
                        f'subagent "{child_id}" already exists', "DUPLICATE_CHILD"
                    )
                release_slot = self._reserve_slot(root.id)
                try:
                    act, message_id = self._materialize(
                        spec,
                        parent,
                        root,
                        child_id,
                        name,
                        depth,
                        release_slot,
                        release_name,
                        lock,
                    )
                except BaseException:
                    release_slot()
                    raise
            return SubagentActivation(
                child_id=act.child_id,
                name=act.name,
                run_id=act.run_id,
                message_id=message_id,
                _wait=lambda timeout=None, cancel=None: self._await(
                    act, timeout, cancel
                ),
                _dispose=lambda: self._dispose(act),
            )
        except BaseException:
            release_name()
            raise

    def _check_signal(self, signal: Any | None) -> None:
        if signal is not None and bool(getattr(signal, "cancelled", False)):
            raise SubagentError(
                "subagent activation was cancelled before publication",
                "ACTIVATION_CLOSING",
            )

    def _resolve_depth(self, parent: Agent, max_depth: int | None) -> int:
        header_depth = int(parent.session.header.delegation_depth or 0)
        runtime_depth = parent.options.subagent_depth or 0
        if header_depth < 0 or runtime_depth < 0:
            raise SubagentError("subagent depth must be non-negative", "INVALID_DEPTH")
        child_depth = max(header_depth, runtime_depth) + 1
        limit = self.max_depth if max_depth is None else max_depth
        if child_depth > limit:
            raise SubagentError(
                f"subagent depth {child_depth} exceeds maxDepth {limit}",
                "DEPTH_EXCEEDED",
            )
        return child_depth

    def _descriptor_data(
        self, spec: SubagentActivationSpec
    ) -> dict[str, Any]:
        options = spec.agent_options
        return subagent_descriptor_data(
            version=DESCRIPTOR_VERSION,
            mode="continuable",
            provider=spec.provider,
            label=spec.label,
            agent_provider=options.provider if options is not None else None,
            agent_model=options.model if options is not None else None,
            agent_reasoning_effort=(
                options.reasoning_effort if options is not None else None
            ),
            persona=spec.preset,
            tool_filter=spec.tool_filter,
        )

    def _child_options(
        self, parent: Agent, spec: SubagentActivationSpec, depth: int
    ) -> AgentOptions:
        if spec.agent_options is not None:
            options = replace(spec.agent_options, subagent_depth=depth)
            if options.tool_filter is None and spec.tool_filter is not None:
                options = replace(options, tool_filter=spec.tool_filter)
        else:
            options = replace(
                parent.options,
                subagent_depth=depth,
                tool_filter=spec.tool_filter,
            )
        if spec.output_schema is not None and options.tool_filter is not None:
            options = replace(
                options,
                tool_filter=tuple(
                    dict.fromkeys((*options.tool_filter, STRUCTURED_OUTPUT_TOOL))
                ),
            )
        return options

    def _structured_tool(
        self, capture: _StructuredCapture
    ) -> ToolDefinition:
        def execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
            violations = validate_schema_value(capture.schema, args)
            if violations:
                raise ToolRuntimeError(
                    "structured output arguments are invalid: "
                    + "; ".join(violations),
                    INVALID_ARGS,
                )
            if capture.closed:
                raise ToolRuntimeError(
                    "structured output was already submitted; process pending "
                    "messages before submitting again",
                    "INPUT_CLOSED",
                )
            capture.call_id = context.call_id
            capture.value = dict(args)
            capture.closed = True
            return {"recorded": True}

        return ToolDefinition(
            name=STRUCTURED_OUTPUT_TOOL,
            description=STRUCTURED_OUTPUT_INSTRUCTION,
            parameters=capture.schema,
            output=ToolOutput(
                schema={
                    "type": "object",
                    "properties": {"recorded": {"type": "boolean"}},
                    "required": ["recorded"],
                    "additionalProperties": False,
                },
                render=lambda _args, _value: (
                    TextBlock("structured output recorded"),
                ),
            ),
            execute=execute,
        )

    def _child_registry(
        self, spec: SubagentActivationSpec
    ) -> tuple[ToolRegistry | None, _StructuredCapture | None]:
        if spec.output_schema is None:
            return None, None
        capture = _StructuredCapture(schema=spec.output_schema)
        registry = ToolRegistry("subagent tools")
        registry.include(self.loop.tool_registry)
        registry.register(self._structured_tool(capture))
        return registry, capture

    def _materialize(
        self,
        spec: SubagentActivationSpec,
        parent: Agent,
        root: Agent,
        child_id: str,
        name: str,
        depth: int,
        release_slot: Callable[[], None],
        release_name: Callable[[], None],
        lock: threading.RLock,
    ) -> tuple[_Activation, str]:
        ancestors = self._lineage(root.id, parent.id)
        if ancestors is None:
            raise SubagentError(
                f'parent "{parent.id}" is not a member of its own subagent tree',
                "UNAUTHORIZED",
            )
        full_name = join_agent_path(self._path_of(parent), name) or name
        seed = _completed_turn_prefix(parent.session) if spec.provider == "fork" else []
        header = SessionHeader(
            id=child_id,
            created_at=self.clock(),
            cwd=parent.session.header.cwd,
            parent_session=parent.id,
            is_seeded=bool(seed),
            origin="subagent",
            delegation_depth=depth,
            agent_preset=spec.preset or "",
            metadata=dict(parent.session.header.metadata),
        )
        handle = self.persistence.create(
            header,
            inherited_event_count=len(seed),
            seed_events=seed,
        )
        agent: Agent | None = None
        act: _Activation | None = None
        run_id: str | None = None
        try:
            session = handle.session
            if seed:
                session.append("session/end-seed", session_end_seed_data())
            session.append("subagent/descriptor", self._descriptor_data(spec))
            run_id = uuid.uuid4().hex
            info = SubagentRunInfo(
                run_id=run_id,
                provider=spec.provider,
                parent_session_id=ancestors[-1],
                child_id=child_id,
            )
            session.append("subagent/start", info.start_record())
            epoch_start_seq = session.seq
            session.flush()
            self._announce_session(session)

            registry, capture = self._child_registry(spec)
            options = self._child_options(parent, spec, depth)
            agent = self.loop.create(session, options, registry=registry).agent
            self.register(agent)
            act = _Activation(
                child_id=child_id,
                run_id=run_id,
                provider=spec.provider,
                label=spec.label,
                name=full_name,
                root=root,
                parent=parent,
                ancestors=ancestors,
                delivery=spec.delivery,
                session_handle=handle,
                agent=agent,
                epoch_start_seq=epoch_start_seq,
                release_slot=release_slot,
                release_name=release_name,
                lock=lock,
                structured=capture,
            )
            with self._lock:
                self._resident[child_id] = act
            task_id = self._deliver_materialized_task(
                act,
                agent,
                parent,
                spec,
                child_id=child_id,
                name=name,
                created_at=header.created_at,
                lock=lock,
            )
            return act, task_id
        except BaseException as error:
            self._rollback_materialize(
                error,
                spec=spec,
                ancestors=ancestors,
                handle=handle,
                agent=agent,
                act=act,
                run_id=run_id,
                child_id=child_id,
            )
            raise

    def _deliver_materialized_task(
        self,
        act: _Activation,
        agent: Agent,
        parent: Agent,
        spec: SubagentActivationSpec,
        *,
        child_id: str,
        name: str,
        created_at: int,
        lock: threading.RLock,
    ) -> str:
        task = _agent_message(parent.id, self._agent_name(parent), spec.prompt)
        if spec.delivery == "parent":
            task["content"].append({"type": "text", "text": _TASK_GUIDANCE})
        with lock:
            agent.followup(task)
            parent.session.append(
                "subagent/catalog",
                subagent_catalog_data(
                    version=CATALOG_VERSION,
                    child_id=child_id,
                    child_created_at=created_at,
                    mode="continuable",
                    label=spec.label,
                    name=name,
                ),
            )
            parent.session.flush()
            act.accepted = True
        act.watcher = threading.Thread(
            target=self._watch,
            args=(act,),
            name=f"subagent-watch-{child_id}",
            daemon=True,
        )
        act.watcher.start()
        parent_token = _parent_turn_token(parent)
        if parent_token is not None:
            act.parent_cancel_remover = parent_token.add_callback(
                lambda: self._cancel_for_parent(act)
            )
        if spec.delivery == "caller":
            tool_context = current_tool_context()
            tool_cancel = getattr(tool_context, "cancel", None)
            if (
                tool_cancel is not None
                and tool_cancel is not parent_token
                and callable(getattr(tool_cancel, "add_callback", None))
            ):
                act.tool_cancel_remover = tool_cancel.add_callback(
                    lambda: self._cancel_for_parent(act)
                )
        return task["id"]

    def _rollback_materialize(
        self,
        error: BaseException,
        *,
        spec: SubagentActivationSpec,
        ancestors: Any,
        handle: Any,
        agent: Agent | None,
        act: _Activation | None,
        run_id: str | None,
        child_id: str,
    ) -> None:
        if act is not None:
            with self._lock:
                self._resident.pop(child_id, None)
        if agent is not None:
            try:
                agent.dispose()
            except Exception as exc:
                _log.warning("subagent activation rollback dispose failed: %s", type(exc).__name__, exc_info=True)
            self.unregister(agent)
        try:
            if act is not None or agent is not None:
                handle.session.append(
                    "subagent/end",
                    subagent_run_data(
                        run_id=run_id or uuid.uuid4().hex,
                        provider=spec.provider,
                        parent_session_id=ancestors[-1],
                        child_id=child_id,
                        local=True,
                        stop_reason="error",
                        diagnostic=_diagnostic_of(None, error)
                        or "activation failed before acceptance",
                    ),
                )
                handle.session.flush()
        except Exception as exc:
            _log.warning(
                "subagent activation failure record append failed: %s",
                type(exc).__name__,
                exc_info=True,
            )
        try:
            handle.close()
        except Exception as exc:
            _log.warning("subagent activation handle close failed: %s", type(exc).__name__, exc_info=True)
        self._announce_session_end(child_id)

    def _watch(self, act: _Activation) -> None:
        try:
            while True:
                act.agent.when_idle()
                with act.lock:
                    if act.closing or act.closed:
                        return
                    if act.agent.status == "running":
                        continue
                    pending = act.agent.inbox.has_pending
                    blocked = pending and _turn_blocked(act)
                    ready = not pending or blocked or act.stop_requested
                    if ready:
                        act.closing = True
                if ready:
                    self._settle(act)
                    return
                resumed = act.agent.resume_pending()
                with act.lock:
                    if act.closing or act.closed:
                        return
                    if act.agent.status == "running":
                        continue
                    ready = (
                        not resumed
                        or act.stop_requested
                        or not act.agent.inbox.has_pending
                    )
                    if ready:
                        act.closing = True
                if ready:
                    self._settle(act)
                    return
        except BaseException as error:
            self._settle(act, failure=error)


    def _capture(
        self,
        act: _Activation,
        events: Sequence[SessionEvent],
        failure: BaseException | None,
    ) -> SubagentResult:
        reason = _last_turn_end(events)
        stop = _stop_reason(
            reason,
            cleared=act.cleared_input or act.stop_requested,
        )
        diagnostic = _diagnostic_of(reason, failure) if stop == "error" else None
        structured: Any | None = None
        if act.structured is not None:
            captured = act.structured.captured()
            call_id = act.structured.call_id
            if captured is not None:
                outcome = _tool_call_outcome(events, call_id)
                if outcome != "success":
                    captured = None
                    if outcome == "error":
                        act.structured.call_id = None
                        act.structured.value = None
                        act.structured.closed = False
            if captured is not None:
                structured = captured["value"]
            elif stop == "completed":
                stop = "error"
                diagnostic = diagnostic or "structured output was not captured"
        return SubagentResult(
            output=_last_assistant_output(events),
            stop_reason=stop,
            structured=structured,
            diagnostic=diagnostic,
        )

    def _settle(
        self, act: _Activation, failure: BaseException | None = None
    ) -> None:
        settling_event = threading.Event()
        with act.lock:
            if act.closed:
                return
            act.closed = True
            with self._lock:
                self._settling[act.child_id] = settling_event
            try:
                events = tuple(act.session_handle.session.events)[
                    act.epoch_start_seq:
                ]
                if act.omit_closing_text and not _closing_omission_stands(events):
                    act.omit_closing_text = False
                terminal = self._capture(act, events, failure)
            except Exception as error:
                terminal = SubagentResult(
                    output=(),
                    stop_reason="error",
                    diagnostic=_diagnostic_of(None, error)
                    or "subagent result capture failed",
                )
                failure = error
            act.result = terminal
            act.failure = failure
            with self._lock:
                if self._resident.get(act.child_id) is act:
                    del self._resident[act.child_id]
        try:
            remover = act.parent_cancel_remover
            act.parent_cancel_remover = None
            if remover is not None:
                try:
                    remover()
                except Exception as exc:
                    _log.warning("subagent parent cancel remover failed: %s", type(exc).__name__, exc_info=True)
            tool_remover = act.tool_cancel_remover
            act.tool_cancel_remover = None
            if tool_remover is not None:
                try:
                    tool_remover()
                except Exception as exc:
                    _log.warning("subagent tool cancel remover failed: %s", type(exc).__name__, exc_info=True)
            act.release_slot()
            act.release_name()
            try:
                act.agent.dispose()
            except Exception as exc:
                _log.warning("subagent dispose failed: %s", type(exc).__name__, exc_info=True)
            self.unregister(act.agent)
            self._notify(act, terminal)
            try:
                record = subagent_run_data(
                    run_id=act.run_info.run_id,
                    provider=act.run_info.provider,
                    parent_session_id=act.run_info.parent_session_id,
                    child_id=act.run_info.child_id,
                    local=act.run_info.local,
                    stop_reason=terminal.stop_reason,
                    last_assistant_message=terminal.output,
                    diagnostic=terminal.diagnostic,
                )
                act.session_handle.session.append("subagent/end", record)
                act.session_handle.session.flush()
            except Exception as exc:
                _log.warning(
                    "subagent end record append failed: %s",
                    type(exc).__name__,
                    exc_info=True,
                )
            try:
                act.session_handle.close()
            except Exception as exc:
                _log.warning("subagent session handle close failed: %s", type(exc).__name__, exc_info=True)
        finally:
            with self._lock:
                if self._settling.get(act.child_id) is settling_event:
                    del self._settling[act.child_id]
            settling_event.set()
            self._announce_session_end(act.child_id)
            with act.lock:
                waiters = list(act.waiters)
                act.waiters.clear()
                act.event.set()
            for waiter in waiters:
                waiter.set()

    def _notify(self, act: _Activation, terminal: SubagentResult) -> None:
        if not act.accepted or act.delivery != "parent" or act.parent is None:
            return
        if act.suppress_notify:
            return
        parent = act.parent
        with self._lock:
            live = self._agents.get(parent.id)
            closing = self._closed
        if live is not parent or parent.disposed:
            return
        try:
            if self.root_of(parent) is not act.root:
                return
        except Exception as error:
            note_failure(
                "subagent parent lineage check", error, logger=_log
            )
            return
        message = _settlement_message(act, terminal)

        def deliver() -> None:
            if closing:
                parent.inject(message)
            elif parent.status == "idle":
                allowed = True
                if self._allow_idle_wake is not None:
                    try:
                        allowed = self._allow_idle_wake(parent) is True
                    except Exception as error:
                        allowed = False
                        note_failure(
                            "subagent idle wake gate", error, logger=_log
                        )
                if allowed:
                    parent.followup(message)
                else:
                    parent.inject(message)
            else:
                parent.steer(message)

        run_callback(
            deliver,
            label="subagent settlement notification",
            logger=_log,
        )

    def _await(
        self,
        act: _Activation,
        timeout: float | None,
        cancel: Any | None = None,
    ) -> SubagentResult:
        if cancel is None:
            if not act.event.wait(timeout):
                raise TimeoutError("subagent result is not settled")
        else:
            wake = threading.Event()
            remove = cancel.add_callback(wake.set)
            act.add_waiter(wake)
            deadline = None if timeout is None else time.monotonic() + timeout
            try:
                while not act.event.is_set():
                    if bool(getattr(cancel, "cancelled", False)):
                        break
                    if deadline is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError("subagent result is not settled")
                        wake.wait(remaining)
                    else:
                        wake.wait()
                    wake.clear()
            finally:
                remove()
            if bool(getattr(cancel, "cancelled", False)) and not act.event.is_set():
                with act.lock:
                    act.suppress_notify = True
                self._dispose(act)
        if act.failure is not None:
            raise act.failure
        if act.result is None:
            raise RuntimeError("subagent settled without a result")
        return act.result

    def _cancel_for_parent(self, act: _Activation) -> None:
        closing = False
        with act.lock:
            if act.closed:
                return
            act.suppress_notify = True
            act.stop_requested = True
            if act.agent.inbox.has_pending:
                act.agent.inbox.clear()
                act.cleared_input = True
            closing = act.closing
        if closing:
            return
        try:
            act.agent.cancel(AgentCancelCause("parent"))
        except Exception:
            _log.warning(
                "failed to cancel subagent %s after parent cancellation",
                act.child_id,
                exc_info=True,
            )

    def cancel_descendants(
        self,
        parent: Agent,
        *,
        cause: AgentCancelCause | None = None,
        keep_inbox: bool = False,
        suppress_notify: bool = True,
    ) -> int:
        if not isinstance(parent, Agent):
            raise TypeError("parent must be an agent")
        self._exact_live(parent)
        target_cause = cause or AgentCancelCause("parent")
        with self._lock:
            acts = [
                act
                for act in self._resident.values()
                if act.parent is parent or parent.id in act.ancestors
            ]
        cancelled = 0
        for act in acts:
            try:
                with act.lock:
                    if act.closing or act.closed:
                        continue
                    if suppress_notify:
                        act.suppress_notify = True
                    if not keep_inbox:
                        act.stop_requested = True
                        if act.agent.inbox.has_pending:
                            act.agent.inbox.clear()
                            act.cleared_input = True
                act.agent.cancel(target_cause, keep_inbox=keep_inbox)
                cancelled += 1
            except Exception:
                _log.warning(
                    "failed to cancel descendant %s", act.child_id, exc_info=True
                )
        return cancelled

    def _dispose(self, act: _Activation) -> None:
        already = False
        with act.lock:
            if act.closed:
                already = True
            else:
                act.closing = True
                act.cleared_input = (
                    act.cleared_input or act.agent.inbox.has_pending
                )
        if not already:
            try:
                act.agent.cancel(AgentCancelCause("parent"))
            except Exception as exc:
                _log.warning("subagent parent cancel failed: %s", type(exc).__name__, exc_info=True)
            try:
                act.agent.when_idle()
            except Exception as exc:
                _log.warning("subagent wait idle failed: %s", type(exc).__name__, exc_info=True)
            self._settle(act)
        self._await(act, None)


    def send_message(
        self,
        sender: Agent,
        target: str,
        content: Sequence[Mapping[str, Any]],
        *,
        delivery: str = "steer",
        signal: Any | None = None,
    ) -> str:
        if not isinstance(content, (list, tuple)) or not content:
            raise ValueError("message content must be a non-empty sequence")
        if delivery not in {"steer", "queue"}:
            raise ValueError("delivery must be 'steer' or 'queue'")
        root = self.root_of(sender)
        self._assert_admitting(sender)
        self._check_signal(signal)
        target_id = self.resolve_name(sender, target)
        if not isinstance(target_id, str) or not target_id:
            raise SubagentError("agent name must not be empty", "AGENT_NAME_NOT_FOUND")
        if target_id == sender.id:
            raise SubagentError(
                "send_message requires another agent in the subagent tree",
                "UNAUTHORIZED",
            )
        self._assert_tree_member(root, target_id)
        message = _agent_message(sender.id, self._agent_name(sender), content)
        lock = self._child_lock(target_id)
        deadline = time.monotonic() + SETTLE_WAIT_SECONDS
        while True:
            wait_for: threading.Event | None = None
            done = False
            with lock:
                act = self._resident.get(target_id)
                if act is not None:
                    with act.lock:
                        closing = act.closing or act.closed
                    if not closing:
                        try:
                            self._sync_agent_route(act.agent)
                            self._deliver(act, message, delivery, sender)
                            done = True
                        except SubagentError as error:
                            if error.code != "ACTIVATION_CLOSING":
                                raise
                            wait_for = act.event
                    else:
                        wait_for = act.event
                else:
                    with self._lock:
                        settling = self._settling.get(target_id)
                    if settling is not None:
                        wait_for = settling
                    else:
                        target_agent = self._agents.get(target_id)
                        if target_agent is not None:
                            if target_agent.disposed:
                                raise SubagentError(
                                    "subagent activation is being disposed; the message "
                                    "was not accepted",
                                    "ACTIVATION_CLOSING",
                                )
                            self._sync_agent_route(target_agent)
                            self._deliver_agent(target_agent, message, delivery)
                        else:
                            act = self._restore(root, target_id)
                            self._deliver(act, message, delivery, sender)
                        done = True
            if done:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0 or wait_for is None or not wait_for.wait(remaining):
                raise SubagentError(
                    "subagent activation is closing; retry after it settles, "
                    "the message was not accepted",
                    "ACTIVATION_CLOSING",
                )
        with lock:
            with self._lock:
                sender_act = self._resident.get(sender.id)
            if sender_act is not None:
                sender_act.omit_closing_text = bool(
                    sender_act.ancestors and sender_act.ancestors[-1] == target_id
                )
        return message["id"]

    def _deliver_agent(
        self, agent: Agent, message: dict[str, Any], delivery: str
    ) -> None:
        if delivery == "steer":
            agent.steer(message)
        else:
            agent.followup(message)

    def _deliver(
        self,
        act: _Activation,
        message: dict[str, Any],
        delivery: str,
        sender: Agent,
    ) -> None:
        with act.lock:
            if act.closing or act.closed:
                raise SubagentError(
                    "subagent activation is being disposed; the message was not accepted",
                    "ACTIVATION_CLOSING",
                )
            if act.structured is not None and not act.structured.accepts_input():
                raise SubagentError(
                    "subagent is submitting or has submitted its structured "
                    "result; the message was not accepted",
                    "INPUT_CLOSED",
                )
            self._deliver_agent(act.agent, message, delivery)
            act.accepted = True

    def _descriptor_of(self, session: Session) -> dict[str, Any] | None:
        for event in session.events:
            if event.seq < session.inherited_event_count:
                continue
            if event.type != "subagent/descriptor":
                continue
            data = dict(event.data)
            if data.get("version") != DESCRIPTOR_VERSION:
                raise SubagentError(
                    "subagent descriptor version is not supported",
                    "NOT_RESUMABLE",
                )
            unknown = set(data) - _DESCRIPTOR_KEYS
            if unknown:
                raise SubagentError(
                    "subagent descriptor has unknown fields: "
                    + ", ".join(sorted(unknown)),
                    "NOT_RESUMABLE",
                )
            if data.get("mode") != "continuable":
                raise SubagentError(
                    "subagent descriptor is not continuable", "NOT_RESUMABLE"
                )
            if not isinstance(data.get("provider"), str) or not data["provider"]:
                raise SubagentError(
                    "subagent descriptor provider is invalid", "NOT_RESUMABLE"
                )
            if not isinstance(data.get("label"), str):
                raise SubagentError(
                    "subagent descriptor label is invalid", "NOT_RESUMABLE"
                )
            return data
        return None

    def _restore(self, root: Agent, child_id: str) -> _Activation:
        lineage = self._lineage(root.id, child_id)
        if lineage is None or len(lineage) < 2:
            raise SubagentError(
                f'agent "{child_id}" was not found in this subagent tree',
                "AGENT_NAME_NOT_FOUND",
            )
        probe = self.persistence.open(child_id, access="read")
        try:
            descriptor = self._descriptor_of(probe.session)
        finally:
            probe.close()
        if descriptor is None or descriptor.get("mode") != "continuable":
            raise SubagentError(
                f'subagent "{child_id}" has no supported continuation state '
                "and cannot be resumed; choose a different target",
                "NOT_RESUMABLE",
            )
        provider = str(descriptor.get("provider") or "")
        if provider not in {"spawn", "fork"}:
            raise SubagentError(
                f'subagent "{child_id}" was created by unknown provider '
                f'"{provider}"',
                "UNKNOWN_PROVIDER",
            )
        release_slot = self._reserve_slot(root.id)
        handle: SessionHandle | None = None
        try:
            try:
                handle = self.persistence.open(child_id, access="write")
            except SessionAlreadyOwnedError as error:
                raise SubagentError(
                    "subagent activation is still settling; the message was "
                    "not accepted",
                    "ACTIVATION_CLOSING",
                ) from error
            session = handle.session
            run_id = uuid.uuid4().hex
            parent_id = lineage[-2]
            info = SubagentRunInfo(
                run_id=run_id,
                provider=provider,
                parent_session_id=parent_id,
                child_id=child_id,
            )
            session.append("subagent/start", info.start_record())
            epoch_start_seq = session.seq
            session.flush()
            self._announce_session(session)
            with self._lock:
                parent = self._agents.get(parent_id)
            options = self._restore_options(
                parent, descriptor, int(session.header.delegation_depth or 0)
            )
            agent = self.loop.resume(session, options).agent
            self.register(agent)
            restored_name = lineage[-1]
            restored_members, _diagnostics = self.list_descendants(root.id)
            for member in restored_members:
                if member["id"] == child_id:
                    restored_name = member["path"] or child_id
                    break
            act = _Activation(
                child_id=child_id,
                run_id=run_id,
                provider=provider,
                label=str(descriptor.get("label") or ""),
                name=restored_name,
                root=root,
                parent=parent,
                ancestors=lineage[:-1],
                delivery="parent",
                session_handle=handle,
                agent=agent,
                epoch_start_seq=epoch_start_seq,
                release_slot=release_slot,
                release_name=lambda: None,
                lock=self._child_lock(child_id),
            )
            with self._lock:
                self._resident[child_id] = act
            act.watcher = threading.Thread(
                target=self._watch,
                args=(act,),
                name=f"subagent-watch-{child_id}",
                daemon=True,
            )
            act.watcher.start()
            return act
        except BaseException:
            release_slot()
            if handle is not None:
                try:
                    handle.close()
                except Exception as exc:
                    _log.warning("subagent handle close failed: %s", type(exc).__name__, exc_info=True)
            raise

    def _restore_options(
        self, parent: Agent | None, descriptor: Mapping[str, Any], depth: int
    ) -> Any:
        options = (
            replace(
                parent.options,
                subagent_depth=depth,
                tool_filter=None,
            )
            if parent is not None
            else AgentOptions(
                str(descriptor.get("agentProvider") or "unknown"),
                str(descriptor.get("agentModel") or "unknown"),
            )
        )
        descriptor_provider = descriptor.get("agentProvider")
        descriptor_model = descriptor.get("agentModel")
        if descriptor_provider or descriptor_model:
            options = replace(
                options,
                provider=str(descriptor_provider or options.provider),
                model=str(descriptor_model or options.model),
            )
        if descriptor.get("agentReasoningEffort"):
            options = replace(
                options,
                reasoning_effort=str(descriptor["agentReasoningEffort"]),
            )
        tool_filter = descriptor.get("toolFilter")
        if isinstance(tool_filter, Mapping):
            if "allow" in tool_filter:
                options = replace(
                    options,
                    tool_filter=tuple(str(name) for name in tool_filter["allow"]),
                )
            elif tool_filter.get("deny"):
                denied = {str(name) for name in tool_filter["deny"]}
                options = replace(
                    options,
                    tool_filter=tuple(
                        tool.name
                        for tool in self.loop.tool_registry.get_all()
                        if tool.name not in denied
                    ),
                )
        return options

    def interrupt(
        self,
        target_id: str,
        authority: Mapping[str, Any],
        *,
        signal: Any | None = None,
    ) -> None:
        if not isinstance(target_id, str) or not target_id:
            raise ValueError("target_id must be a non-empty string")
        if not isinstance(authority, Mapping) or authority.get("kind") not in {
            "user",
            "ancestor",
        }:
            raise ValueError("authority must be {'kind':'user'} or ancestor authority")
        self._check_signal(signal)
        with self._lock:
            act = self._resident.get(target_id)
        if act is None:
            return
        if authority.get("kind") == "ancestor":
            caller = authority.get("agent")
            if caller is None:
                raise SubagentError(
                    "ancestor interrupt authority requires an agent",
                    "UNAUTHORIZED",
                )
            root = self.root_of(caller)
            if caller.id == target_id:
                raise SubagentError(
                    f'agent "{caller.id}" cannot interrupt itself', "UNAUTHORIZED"
                )
            if root is not act.root or caller.id not in act.ancestors:
                raise SubagentError(
                    f'subagent "{target_id}" is not a live descendant of agent '
                    f'"{caller.id}"',
                    "UNAUTHORIZED",
                )
        with act.lock:
            if act.closing or act.closed:
                return
        cause = AgentCancelCause(
            "user" if authority.get("kind") == "user" else "parent"
        )
        act.agent.cancel(cause, keep_inbox=True)

    def list_descendants(
        self, root_id: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        members: list[dict[str, Any]] = []
        diagnostics: list[dict[str, Any]] = []
        stack: list[tuple[str, str | None, int]] = [(root_id, None, 0)]
        seen = {root_id}
        while stack:
            parent_id, parent_path, depth = stack.pop()
            try:
                children = self._catalog_entries(parent_id)
            except Exception:
                diagnostics.append(
                    {"kind": "diagnostic", "id": parent_id, "reason": "unavailable"}
                )
                continue
            for entry in children:
                child_id = entry["childId"]
                if child_id in seen:
                    continue
                seen.add(child_id)
                path = join_agent_path(parent_path, entry["name"])
                members.append(
                    {
                        "id": child_id,
                        "parentId": parent_id,
                        "depth": depth + 1,
                        "name": entry["name"],
                        "path": path,
                        "label": entry["label"],
                        "mode": entry["mode"],
                    }
                )
                stack.append((child_id, path, depth + 1))
        return members, diagnostics


    def recover(self, root_id: str) -> int:

        marked = 0
        members, _ = self.list_descendants(root_id)
        for entry in members:
            child_id = entry["id"]
            lock = self._child_lock(child_id)
            with lock:
                with self._lock:
                    if child_id in self._resident:
                        continue
                handle: SessionHandle | None = None
                try:
                    handle = self.persistence.open(child_id, access="write")
                    session = handle.session
                    last_start: SessionEvent | None = None
                    ended: set[str] = set()
                    for event in session.events:
                        if event.seq < session.inherited_event_count:
                            continue
                        if event.type == "subagent/start":
                            last_start = event
                        elif event.type == "subagent/end":
                            ended.add(str(event.data.get("runId")))
                    if last_start is None:
                        continue
                    if str(last_start.data.get("runId")) in ended:
                        continue
                    data = last_start.data
                    session.append(
                        "subagent/end",
                        subagent_run_data(
                            run_id=data.get("runId"),
                            provider=data.get("provider"),
                            parent_session_id=data.get("parentSessionId"),
                            child_id=data.get("id"),
                            local=True,
                            stop_reason="aborted",
                            diagnostic="orphaned: no live activation after restart",
                        ),
                    )
                    session.flush()
                    marked += 1
                except Exception:
                    continue
                finally:
                    if handle is not None:
                        handle.close()
        return marked


    def wait_for_input(
        self,
        caller: Agent,
        *,
        timeout_ms: int,
        root_call_id: str,
        signal: Any | None = None,
    ) -> bool:

        if (
            isinstance(timeout_ms, bool)
            or not isinstance(timeout_ms, int)
            or timeout_ms <= 0
        ):
            raise ValueError("timeout_ms must be a positive integer")
        self._exact_live(caller)
        deadline = time.monotonic() + timeout_ms / 1000
        with self._lock:
            baseline = self._wait_seen.get(root_call_id)
        seen = set(baseline) if baseline is not None else set()
        first = baseline is None
        current = self._pending_message_ids(caller)
        if first:
            if current:
                self._remember_wait(root_call_id, current)
                return False
        elif current - seen:
            self._remember_wait(root_call_id, current)
            return False
        condition = threading.Condition()

        def on_append(_events: Any) -> None:
            with condition:
                condition.notify_all()

        unsubscribe = caller.session.add_listener(on_append)
        try:
            while True:
                if signal is not None and bool(getattr(signal, "cancelled", False)):
                    raise TimeoutError("wait_agent was cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._remember_wait(root_call_id, current)
                    return True
                with condition:
                    condition.wait(min(remaining, 0.1))
                current = self._pending_message_ids(caller)
                if current - seen:
                    self._remember_wait(root_call_id, current)
                    return False
        finally:
            unsubscribe()

    def _pending_message_ids(self, caller: Agent) -> set[str]:
        return {
            str(message.get("id"))
            for message in caller.inbox.next_step
            if isinstance(message.get("id"), str)
        }

    def _remember_wait(self, root_call_id: str, ids: set[str]) -> None:
        with self._lock:
            self._wait_seen[root_call_id] = set(ids)


    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            acts = list(self._resident.values())
        for act in acts:
            try:
                self._dispose(act)
            except Exception as exc:
                _log.warning("subagent shutdown dispose failed: %s", type(exc).__name__, exc_info=True)
        for act in acts:
            watcher = act.watcher
            if watcher is not None and watcher is not threading.current_thread():
                watcher.join(timeout=5)
        with self._lock:
            remaining = list(self._announced_sessions)
        for session_id in remaining:
            self._announce_session_end(session_id)


def _turn_blocked(act: _Activation) -> bool:
    session = act.session_handle.session
    events = tuple(session.events)[act.epoch_start_seq :]
    reason = _last_turn_end(events)
    return bool(reason and reason.get("kind") == "blocked")


def _closing_omission_stands(events: Sequence[SessionEvent]) -> bool:
    last_call: str | None = None
    claimed_after = False
    for event in events:
        if event.type == "tool/call":
            last_call = str(event.data.get("name") or "")
            claimed_after = False
        elif event.type == "user/message":
            source = event.data.get("source")
            if not (
                isinstance(source, Mapping)
                and source.get("kind") == "runtime-context"
            ):
                claimed_after = True
    return last_call == "send_message" and not claimed_after


def _tool_call_outcome(
    events: Sequence[SessionEvent], call_id: str | None
) -> str | None:
    if call_id is None:
        return None
    outcome: str | None = None
    for event in events:
        if event.type != "tool/result":
            continue
        message = event.data.get("message")
        if not isinstance(message, Mapping):
            continue
        if message.get("toolCallId") != call_id:
            continue
        failed = event.data.get("error") is not None or message.get("isError") is True
        outcome = "error" if failed else "success"
    return outcome


__all__ = [
    "CATALOG_VERSION",
    "DESCRIPTOR_VERSION",
    "STRUCTURED_OUTPUT_TOOL",
    "SubagentRuntime",
    "settlement_summary",
]
