
from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

from ..llm.types import ToolSchema
from ..tools.registry import ToolRegistry
from ..tools.types import ToolDefinition


@dataclass(frozen=True)
class ToolStep:

    entries: Mapping[str, ToolDefinition]

    @classmethod
    def capture(
        cls,
        registry: ToolRegistry,
        allow: tuple[str, ...] | None = None,
    ) -> "ToolStep":
        allowed = None if allow is None else frozenset(allow)
        entries = {
            tool.name: tool
            for tool in registry.get_all()
            if allowed is None or tool.name in allowed
        }
        return cls(MappingProxyType(entries))

    def definition(self, name: str) -> ToolDefinition | None:
        return self.entries.get(name)

    def declares(self, name: str, definition: ToolDefinition | None = None) -> bool:
        captured = self.entries.get(name)
        if definition is None:
            return captured is not None
        return captured is definition

    def frozen_registry(self) -> ToolRegistry:
        registry = ToolRegistry("step tools")
        for definition in self.entries.values():
            registry.register(definition)
        return registry

    def tool_schemas(self) -> tuple[ToolSchema, ...]:
        return tuple(tool.tool_schema() for tool in self.entries.values())


__all__ = ["ToolStep"]
