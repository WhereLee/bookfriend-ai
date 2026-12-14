
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from ..context.system_prompt import PromptContext, PromptSection
from ..tools.types import ToolDefinition


def _names(value: Any, label: str) -> tuple[str, ...]:
    if not isinstance(value, tuple):
        raise TypeError(f"{label} must be a tuple")
    seen: set[str] = set()
    for name in value:
        if not isinstance(name, str) or not name:
            raise ValueError(f"{label} entries must be non-empty strings")
        if name in seen:
            raise ValueError(f'{label} repeats "{name}"')
        seen.add(name)
    return value


@dataclass(frozen=True)
class DomainPolicies:

    tool_order: tuple[str, ...] = ()
    tool_allow: tuple[str, ...] | None = None
    tool_deny: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "tool_order", _names(self.tool_order, "tool_order")
        )
        object.__setattr__(self, "tool_deny", _names(self.tool_deny, "tool_deny"))
        if self.tool_allow is not None:
            object.__setattr__(
                self, "tool_allow", _names(self.tool_allow, "tool_allow")
            )
            if not self.tool_allow:
                raise ValueError(
                    "tool_allow=() is an empty mask; pass names or omit the policy"
                )
        if not self.tool_order and self.tool_allow is None and not self.tool_deny:
            raise ValueError("domain policies must declare order, allow, or deny")

    def to_record(self) -> dict[str, Any]:
        record: dict[str, Any] = {"toolOrder": list(self.tool_order)}
        if self.tool_allow is not None:
            record["toolAllow"] = list(self.tool_allow)
        if self.tool_deny:
            record["toolDeny"] = list(self.tool_deny)
        return record


@dataclass(frozen=True)
class DomainPack:

    id: str
    order: int = 0
    tools: tuple[ToolDefinition, ...] = ()
    prompt_sections: tuple[PromptSection, ...] = ()
    prompt_contexts: tuple[PromptContext, ...] = ()
    policies: DomainPolicies | None = None
    name: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("domain pack id must be a non-empty string")
        if not isinstance(self.order, int) or isinstance(self.order, bool):
            raise TypeError("domain pack order must be an integer")
        if not isinstance(self.name, str):
            raise TypeError("domain pack name must be a string")
        object.__setattr__(self, "tools", tuple(self.tools))
        object.__setattr__(self, "prompt_sections", tuple(self.prompt_sections))
        object.__setattr__(self, "prompt_contexts", tuple(self.prompt_contexts))
        for tool in self.tools:
            if not isinstance(tool, ToolDefinition):
                raise TypeError("domain pack tools must be ToolDefinition values")
        for section in self.prompt_sections:
            if not isinstance(section, PromptSection):
                raise TypeError("domain pack sections must be PromptSection values")
        for context in self.prompt_contexts:
            if not isinstance(context, PromptContext):
                raise TypeError("domain pack contexts must be PromptContext values")
        if self.policies is not None and not isinstance(self.policies, DomainPolicies):
            raise TypeError("domain pack policies must be DomainPolicies")
        _unique([tool.name for tool in self.tools], "tool")
        section_names = [section.name for section in self.prompt_sections]
        section_names.extend(
            guidance_section_name(tool) for tool in self.tools if tool.guidance
        )
        _unique(section_names, "prompt section")
        _unique([context.name for context in self.prompt_contexts], "prompt context")

    def tool_names(self) -> tuple[str, ...]:
        return tuple(tool.name for tool in self.tools)


def guidance_section_name(tool: ToolDefinition) -> str:
    guidance = tool.guidance
    if guidance is None:
        raise ValueError(f'tool "{tool.name}" declares no guidance')
    return guidance.section or f"tool:{tool.name}"


def _unique(names: Sequence[str], label: str) -> None:
    seen: set[str] = set()
    for name in names:
        if name in seen:
            raise ValueError(f'domain pack repeats {label} name "{name}"')
        seen.add(name)


__all__ = [
    "DomainPack",
    "DomainPolicies",
    "guidance_section_name",
]
