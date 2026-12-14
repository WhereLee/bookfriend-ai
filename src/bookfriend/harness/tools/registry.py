
from __future__ import annotations

from typing import Callable

from ..llm.types import ToolSchema
from .errors import ToolCompositionError
from .types import ToolDefinition


class ToolRegistry:
    def __init__(self, name: str = "tool registry") -> None:
        self.name = name
        self._own: dict[str, ToolDefinition] = {}
        self._includes: dict[int, ToolRegistry] = {}

    def register(self, tool: ToolDefinition) -> Callable[[], None]:
        if not isinstance(tool, ToolDefinition):
            raise TypeError("registry entries must be ToolDefinition values")
        if tool.name in self._own:
            raise ToolCompositionError(
                f'duplicate tool "{tool.name}" in {self.name}'
            )
        self._own[tool.name] = tool
        active = True

        def dispose() -> None:
            nonlocal active
            if not active:
                return
            active = False
            if self._own.get(tool.name) is tool:
                del self._own[tool.name]

        return dispose

    def include(self, registry: "ToolRegistry") -> Callable[[], None]:
        if not isinstance(registry, ToolRegistry):
            raise TypeError("included registry must be a ToolRegistry")
        if registry is self:
            raise ToolCompositionError("a tool registry cannot include itself")
        key = id(registry)
        if key in self._includes:
            raise ToolCompositionError("registry already included")
        self._includes[key] = registry
        active = True

        def dispose() -> None:
            nonlocal active
            if not active:
                return
            active = False
            self._includes.pop(key, None)

        return dispose

    def get(self, name: str) -> ToolDefinition | None:
        for tool in self.get_all():
            if tool.name == name:
                return tool
        return None

    def get_all(self) -> tuple[ToolDefinition, ...]:
        entries: list[ToolDefinition] = []
        self._flatten(entries, set())
        return tuple(entries)

    def model_schemas(self) -> tuple[ToolSchema, ...]:
        return tuple(tool.tool_schema() for tool in self.get_all())

    def _flatten(
        self,
        entries: list[ToolDefinition],
        visiting: set[int],
    ) -> None:
        identity = id(self)
        if identity in visiting:
            raise ToolCompositionError("tool registry include cycle")
        visiting.add(identity)
        try:
            entries.extend(self._own.values())
            for registry in self._includes.values():
                registry._flatten(entries, visiting)
        finally:
            visiting.discard(identity)
        seen: set[str] = set()
        for tool in entries:
            if tool.name in seen:
                raise ToolCompositionError(
                    f'duplicate tool "{tool.name}" across included registries'
                )
            seen.add(tool.name)


__all__ = ["ToolRegistry"]
