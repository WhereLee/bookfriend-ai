from __future__ import annotations

from typing import Any

from ...harness.llm import (
    Aborted,
    Error,
    FinishChunk,
    GenerateOptions,
    TextBlock,
    TextDelta,
    UserMessage,
)
from .errors import MemoryUnavailableError


class RuntimeChatClient:
    def __init__(
        self,
        runtime: Any,
        *,
        provider: str = "",
        model: str = "",
    ) -> None:
        self.runtime = runtime
        self.provider = provider
        self.model = model

    def _route(self) -> Any:
        llm = getattr(self.runtime, "llm", None)
        plan = getattr(self.runtime, "route_plan", None)
        if llm is None or plan is None or not getattr(plan, "routes", None):
            raise MemoryUnavailableError("no configured chat route for memory pipeline")
        routes = tuple(plan.routes)
        if self.provider and self.model:
            for route in routes:
                if route.provider == self.provider and route.model == self.model:
                    return route
            for route in routes:
                if route.model == self.model:
                    return route
        return routes[0]

    def complete(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int,
        timeout: float,
        purpose: str,
    ) -> str:
        route = self._route()
        options = GenerateOptions(
            provider=route.provider,
            model=route.model,
            system=system,
            messages=(UserMessage(content=(TextBlock(text=user),)),),
            max_tokens=max_tokens,
            request_timeout_s=timeout,
            stream_idle_timeout_s=timeout,
            purpose=purpose,
        )
        parts: list[str] = []
        finish_reason = None
        error: str | None = None
        try:
            for chunk in self.runtime.llm.stream(options):
                if isinstance(chunk, TextDelta):
                    parts.append(chunk.text)
                elif isinstance(chunk, FinishChunk):
                    finish_reason = chunk.reason
                    if isinstance(chunk.reason, (Error, Aborted)):
                        failure = getattr(chunk.reason, "failure", None)
                        error = getattr(failure, "message", None) or chunk.reason.kind
        except Exception as exc:  # noqa: BLE001 - background model failures are reported
            raise MemoryUnavailableError(f"memory model call failed: {exc}") from exc
        text = "".join(parts).strip()
        if error is not None:
            raise MemoryUnavailableError(f"memory model call failed: {error}")
        if finish_reason is None or not text:
            raise MemoryUnavailableError("memory model returned empty output")
        return text


__all__ = ["RuntimeChatClient"]
