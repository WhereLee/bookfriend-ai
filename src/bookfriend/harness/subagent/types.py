
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Mapping

from ..agent.types import AgentOptions
from ..session.payloads import subagent_run_data

SubagentStopReason = Literal[
    "completed", "aborted", "error", "max-tokens", "refusal"
]
SubagentDelivery = Literal["parent", "caller"]


@dataclass(frozen=True)
class SubagentCapacity:

    running: int
    limit: int

    def to_record(self) -> dict[str, int]:
        return {"running": self.running, "limit": self.limit}


@dataclass(frozen=True)
class SubagentResult:

    output: tuple[dict[str, Any], ...]
    stop_reason: SubagentStopReason
    structured: Any | None = None
    diagnostic: str | None = None

    def to_record(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "output": list(self.output),
            "stopReason": self.stop_reason,
        }
        if self.structured is not None:
            record["structured"] = self.structured
        if self.diagnostic is not None:
            record["diagnostic"] = self.diagnostic
        return record


@dataclass(frozen=True)
class SubagentRunInfo:
    run_id: str
    provider: str
    parent_session_id: str
    child_id: str
    local: bool = True

    def start_record(self) -> dict[str, Any]:
        return subagent_run_data(
            run_id=self.run_id,
            provider=self.provider,
            parent_session_id=self.parent_session_id,
            child_id=self.child_id,
            local=self.local,
        )


@dataclass(frozen=True)
class SubagentActivationSpec:

    label: str
    prompt: tuple[dict[str, Any], ...]
    parent: Any
    provider: str = "spawn"
    name: str | None = None
    child_id: str | None = None
    delivery: SubagentDelivery = "parent"
    signal: Any | None = None
    output_schema: Mapping[str, Any] | None = None
    agent_options: AgentOptions | None = None
    tool_filter: tuple[str, ...] | None = None
    preset: str | None = None
    max_depth: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.label, str):
            raise TypeError("label must be a string")
        if not isinstance(self.provider, str) or not self.provider:
            raise ValueError("provider must be a non-empty string")
        if not isinstance(self.prompt, tuple) or not self.prompt:
            raise ValueError("prompt must be a non-empty tuple of content blocks")
        if not all(isinstance(block, dict) for block in self.prompt):
            raise TypeError("prompt blocks must be objects")
        if self.delivery not in {"parent", "caller"}:
            raise ValueError("delivery must be 'parent' or 'caller'")
        if self.output_schema is not None and not isinstance(self.output_schema, Mapping):
            raise TypeError("output_schema must be an object schema")
        if self.tool_filter is not None and not isinstance(self.tool_filter, tuple):
            raise TypeError("tool_filter must be a tuple of tool names")
        if self.max_depth is not None and (
            isinstance(self.max_depth, bool)
            or not isinstance(self.max_depth, int)
            or self.max_depth < 0
        ):
            raise ValueError("max_depth must be a non-negative integer")


@dataclass(frozen=True)
class SubagentActivation:

    child_id: str
    name: str
    run_id: str
    message_id: str | None
    _wait: Callable[..., SubagentResult] = field(repr=False)
    _dispose: Callable[[], None] = field(repr=False)

    def wait(
        self,
        timeout: float | None = None,
        *,
        cancel: Any | None = None,
    ) -> SubagentResult:

        if cancel is None:
            return self._wait(timeout)
        return self._wait(timeout, cancel=cancel)

    def dispose(self) -> None:

        self._dispose()


__all__ = [
    "SubagentActivation",
    "SubagentActivationSpec",
    "SubagentCapacity",
    "SubagentDelivery",
    "SubagentResult",
    "SubagentRunInfo",
    "SubagentStopReason",
]
