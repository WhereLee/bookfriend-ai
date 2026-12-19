from __future__ import annotations

from collections import defaultdict
from typing import Any, Iterator, Sequence

from bookfriend.harness.agent import AgentLoop, new_user_message
from bookfriend.harness.llm import (
    BlockStart,
    Error,
    FinishChunk,
    GenerateOptions,
    LlmAdapter,
    LlmFailure,
    LlmProviderInfo,
    LlmResolvedModelInfo,
    LlmRuntime,
    RetryPolicy,
    Stop,
    TextDelta,
    TokenUsage,
    ToolCallDelta,
    ToolCalls,
    UsageChunk,
)
from bookfriend.harness.session import Session, SessionHeader
from bookfriend.harness.tools import ToolRegistry


class ScriptedAdapter(LlmAdapter):
    def __init__(self, scripts: Sequence[object], *, policy: RetryPolicy | None = None) -> None:
        self.scripts = list(scripts)
        self.policy = policy
        self.calls: list[GenerateOptions] = []

    def provider_info(self, provider: str) -> LlmProviderInfo:
        return LlmProviderInfo(id=provider, name="Scripted")

    def provider_retry_policy(self, provider: str):
        return getattr(self, "policy", None)

    def resolve_model(self, provider: str, model: str, cancel=None):
        return LlmResolvedModelInfo(
            provider=provider, id=model, name=model, context_window=128_000, default_max_tokens=1024
        )

    def stream(self, options: GenerateOptions) -> Iterator[object]:
        self.calls.append(options)
        if not self.scripts:
            raise AssertionError("no scripted attempt left")
        script = self.scripts.pop(0)
        if isinstance(script, BaseException):
            raise script
        if callable(script):
            yield from script(options)
            return
        yield from script


class RouterAdapter(ScriptedAdapter):
    def __init__(self) -> None:
        super().__init__([])
        self.by_session: dict[str, list[object]] = defaultdict(list)
        self.any_scripts: list[object] = []

    def add(self, session_id: str, *scripts: object) -> None:
        self.by_session[session_id].extend(scripts)

    def add_any(self, *scripts: object) -> None:
        self.any_scripts.extend(scripts)

    def stream(self, options: GenerateOptions) -> Iterator[object]:
        self.calls.append(options)
        queue = self.by_session.get(options.session_id) or self.any_scripts
        if not queue:
            raise AssertionError(f"no scripted attempt left for {options.session_id}")
        script = queue.pop(0)
        if isinstance(script, BaseException):
            raise script
        if callable(script):
            yield from script(options)
            return
        yield from script


def text_script(text: str, *, usage: TokenUsage | None = None) -> list[object]:
    return [
        BlockStart(index=0, block_type="text"),
        TextDelta(index=0, text=text),
        UsageChunk(usage or TokenUsage(input_tokens=1, output_tokens=1)),
        FinishChunk(Stop()),
    ]


def tool_script(call_id: str, name: str, arguments: str) -> list[object]:
    return [
        BlockStart(index=0, block_type="tool-call"),
        ToolCallDelta(index=0, id=call_id, name=name, arguments_delta=arguments),
        FinishChunk(ToolCalls()),
    ]


def error_script(code: str = "SERVER", message: str = "boom") -> list[object]:
    return [FinishChunk(Error(LlmFailure(message=message, code=code)))]


def make_session(session_id: str = "s1") -> Session:
    return Session(SessionHeader(id=session_id, created_at=0))


def make_loop(adapter: LlmAdapter, *, registry: ToolRegistry | None = None, **kwargs):
    runtime = LlmRuntime()
    runtime.register_adapter(["p"], adapter)
    return AgentLoop(llm=runtime, tool_registry=registry or ToolRegistry(), **kwargs)


def user_text(text: str) -> dict[str, Any]:
    return new_user_message(text)
