
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Union

from ..llm.cancel import CancelToken
from ..llm.fallback import RoutePlan

AgentStatus = Literal["idle", "running"]


@dataclass(frozen=True)
class AgentCancelCause:
    kind: Literal["user", "parent", "hook", "disposed"]
    reason: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in {"user", "parent", "hook", "disposed"}:
            raise ValueError(f"unsupported cancel cause: {self.kind!r}")
        if self.reason is not None and not isinstance(self.reason, str):
            raise TypeError("cancel reason must be a string")
        if self.kind == "hook" and not self.reason:
            raise ValueError("hook cancellation requires a reason")

    def to_record(self) -> dict:
        record: dict = {"kind": self.kind}
        if self.reason is not None:
            record["reason"] = self.reason
        return record


@dataclass(frozen=True)
class AgentOptions:

    provider: str
    model: str
    reasoning_effort: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    stop: tuple[str, ...] | None = None
    turn_time_budget_s: float | None = None
    turn_token_budget: int | None = None
    max_parallel_tools: int = 10
    route_plan: RoutePlan | None = None
    tool_filter: tuple[str, ...] | None = None
    subagent_depth: int | None = None
    max_steps: int | None = 32
    max_tool_calls: int | None = 64

    def __post_init__(self) -> None:
        if not isinstance(self.provider, str) or not self.provider:
            raise ValueError("provider must be a non-empty string")
        if not isinstance(self.model, str) or not self.model:
            raise ValueError("model must be a non-empty string")
        if self.turn_time_budget_s is not None and self.turn_time_budget_s <= 0:
            raise ValueError("turn_time_budget_s must be positive")
        if self.turn_token_budget is not None and self.turn_token_budget <= 0:
            raise ValueError("turn_token_budget must be positive")
        if (
            isinstance(self.max_parallel_tools, bool)
            or not isinstance(self.max_parallel_tools, int)
            or self.max_parallel_tools <= 0
        ):
            raise ValueError("max_parallel_tools must be a positive integer")
        if self.route_plan is not None and not isinstance(self.route_plan, RoutePlan):
            raise TypeError("route_plan must be a RoutePlan")
        if self.tool_filter is not None:
            if not isinstance(self.tool_filter, tuple) or not all(
                isinstance(name, str) and name for name in self.tool_filter
            ):
                raise ValueError("tool_filter must be a tuple of non-empty tool names")
        if self.subagent_depth is not None:
            if (
                isinstance(self.subagent_depth, bool)
                or not isinstance(self.subagent_depth, int)
                or self.subagent_depth < 0
            ):
                raise ValueError("subagent_depth must be a non-negative integer")
        for name in ("max_steps", "max_tool_calls"):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value <= 0
            ):
                raise ValueError(f"{name} must be a positive integer or None")

    def call_controls(self) -> dict:
        return {
            "reasoning_effort": self.reasoning_effort,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "stop": self.stop,
        }


@dataclass
class IdlePhase:
    last_turn: int = 0


@dataclass
class MaintenancePhase:
    token: CancelToken
    last_turn: int
    wake_requested: bool = False


@dataclass
class RunningPhase:
    token: CancelToken
    turn: int
    step: int
    wake_requested: bool = False


Phase = Union[IdlePhase, MaintenancePhase, RunningPhase]


def phase_status(phase: Phase) -> AgentStatus:
    return "running" if isinstance(phase, RunningPhase) else "idle"


@dataclass(frozen=True)
class PreStepDecision:

    kind: Literal["enter", "reject"] = "enter"
    messages: tuple[dict, ...] | None = None


__all__ = [
    "AgentCancelCause",
    "AgentOptions",
    "AgentStatus",
    "IdlePhase",
    "MaintenancePhase",
    "Phase",
    "PreStepDecision",
    "RunningPhase",
    "phase_status",
]
