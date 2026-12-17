from __future__ import annotations

import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

from bookfriend.harness.agent import AgentLoop, AgentOptions
from bookfriend.harness.llm import (
    GenerateOptions,
    LlmAdapter,
    LlmProviderInfo,
    LlmResolvedModelInfo,
    LlmRuntime,
)
from bookfriend.harness.session import (
    JsonlSessionPersistence,
    SessionHandle,
    SessionHeader,
)
from bookfriend.harness.subagent import SubagentRuntime
from bookfriend.harness.tools import ToolRegistry

from v1_04_helpers import text_script, tool_script


class RouterAdapter(LlmAdapter):

    def __init__(self) -> None:
        self.by_session: dict[str, list[object]] = defaultdict(list)
        self.any_scripts: list[object] = []
        self.calls: list[GenerateOptions] = []

    def add(self, session_id: str, *scripts: object) -> None:
        self.by_session[session_id].extend(scripts)

    def add_any(self, *scripts: object) -> None:
        self.any_scripts.extend(scripts)

    def provider_info(self, provider: str) -> LlmProviderInfo:
        return LlmProviderInfo(id=provider, name="Scripted")

    def provider_retry_policy(self, provider: str):
        return None

    def resolve_model(self, provider: str, model: str, cancel=None):
        return LlmResolvedModelInfo(
            provider=provider,
            id=model,
            name=model,
            context_window=128_000,
            default_max_tokens=1024,
        )

    def stream(self, options: GenerateOptions) -> Iterator[object]:
        self.calls.append(options)
        queue = self.by_session.get(options.session_id)
        if not queue:
            queue = self.any_scripts
        if not queue:
            raise AssertionError(
                f"no scripted attempt left for session {options.session_id}"
            )
        script = queue.pop(0)
        if isinstance(script, BaseException):
            raise script
        if callable(script):
            yield from script(options)
            return
        yield from script


def gated_text(gate: threading.Event, text: str, timeout: float = 5.0):
    def script(options):
        cancel = getattr(options, "cancel", None)
        if cancel is None:
            if not gate.wait(timeout):
                raise AssertionError("gate was not opened")
        else:
            wake = threading.Event()
            remove = cancel.add_callback(wake.set)

            def watch_gate() -> None:
                if gate.wait(timeout):
                    wake.set()

            watcher = threading.Thread(target=watch_gate, daemon=True)
            watcher.start()
            try:
                wake.wait(timeout)
            finally:
                remove()
            if cancel.cancelled:
                return
            if not gate.is_set():
                raise AssertionError("gate was not opened")
        yield from text_script(text)

    return script


def make_env(
    tmp_path: Path,
    *,
    max_active: int = 8,
    max_depth: int = 1,
    control_tools: bool = False,
    max_active_total: int | None = 64,
    allow_idle_wake: Callable[[Any], bool] | None = None,
) -> tuple[SubagentRuntime, RouterAdapter, JsonlSessionPersistence, ToolRegistry]:
    adapter = RouterAdapter()
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    registry = ToolRegistry()
    loop = AgentLoop(llm=llm, tool_registry=registry)
    persistence = JsonlSessionPersistence(tmp_path / "sessions")
    runtime = SubagentRuntime(
        loop=loop,
        persistence=persistence,
        max_active_subagents=max_active,
        max_depth=max_depth,
        max_active_total=max_active_total,
        allow_idle_wake=allow_idle_wake,
    )
    if control_tools:
        from bookfriend.harness.subagent import register_subagent_tools

        register_subagent_tools(registry, runtime)
    return runtime, adapter, persistence, registry


def make_root(
    runtime: SubagentRuntime,
    persistence: JsonlSessionPersistence,
    *,
    session_id: str = "root",
    options: AgentOptions | None = None,
    metadata: dict[str, Any] | None = None,
) -> tuple[Any, SessionHandle]:
    handle = persistence.create(
        SessionHeader(id=session_id, created_at=0, metadata=metadata or {})
    )
    agent = runtime.loop.create(
        handle.session, options or AgentOptions("p", "m")
    ).agent
    runtime.register(agent)
    return agent, handle


def wait_until(
    predicate: Callable[[], bool],
    timeout: float = 5.0,
    label: str = "condition",
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError(f"{label} was not reached in time")


def child_events(persistence: JsonlSessionPersistence, child_id: str):
    handle = persistence.open(child_id, access="read")
    try:
        return list(handle.session.events)
    finally:
        handle.close()


def event_types(events: Sequence[Any]) -> list[str]:
    return [event.type for event in events]


__all__ = [
    "RouterAdapter",
    "child_events",
    "event_types",
    "gated_text",
    "make_env",
    "make_root",
    "text_script",
    "tool_script",
    "wait_until",
]
