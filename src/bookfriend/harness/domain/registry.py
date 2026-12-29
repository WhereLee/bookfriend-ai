
from __future__ import annotations

import threading
import weakref
from typing import Callable, Sequence

from ..context.system_prompt import PromptContext, PromptSection, SystemPrompt
from ..tools.errors import DomainCompositionError, ToolCompositionError
from ..tools.registry import ToolRegistry
from ..tools.types import ToolDefinition
from .types import DomainPack, guidance_section_name

_order_guard = threading.RLock()
_order_owners: dict[int, tuple[weakref.ref, object]] = {}


def _drop_owner(key: int, ref: "weakref.ref") -> None:
    with _order_guard:
        entry = _order_owners.get(key)
        if entry is not None and entry[0] is ref:
            del _order_owners[key]


def _order_owner(prompt: SystemPrompt) -> object | None:
    with _order_guard:
        entry = _order_owners.get(id(prompt))
        if entry is None or entry[0]() is not prompt:
            return None
        return entry[1]


def _claim_order(prompt: SystemPrompt, token: object) -> None:
    key = id(prompt)
    with _order_guard:
        if _order_owner(prompt) is not None:
            raise DomainCompositionError(
                "another mounted domain composition already owns this prompt "
                "surface's tool_order"
            )
        _order_owners[key] = (
            weakref.ref(
                prompt, lambda ref, _key=key: _drop_owner(_key, ref)
            ),
            token,
        )


def _release_order(prompt: SystemPrompt, token: object) -> None:
    with _order_guard:
        if _order_owner(prompt) is token:
            del _order_owners[id(prompt)]


class DomainPackRegistry:
    def __init__(self, name: str = "domain pack registry") -> None:
        self.name = name
        self._lock = threading.RLock()
        self._packs: dict[str, tuple[int, DomainPack]] = {}
        self._counter = 0

    def register(self, pack: DomainPack) -> Callable[[], None]:
        if not isinstance(pack, DomainPack):
            raise TypeError("domain registry entries must be DomainPack values")
        with self._lock:
            if pack.id in self._packs:
                raise DomainCompositionError(
                    f'duplicate domain pack "{pack.id}" in {self.name}'
                )
            self._counter += 1
            self._packs[pack.id] = (self._counter, pack)
        active = True

        def dispose() -> None:
            nonlocal active
            with self._lock:
                if not active:
                    return
                active = False
                entry = self._packs.get(pack.id)
                if entry is not None and entry[1] is pack:
                    del self._packs[pack.id]

        return dispose

    def get(self, pack_id: str) -> DomainPack | None:
        with self._lock:
            entry = self._packs.get(pack_id)
        return entry[1] if entry is not None else None

    def packs(self) -> tuple[DomainPack, ...]:
        with self._lock:
            entries = sorted(self._packs.values(), key=lambda item: (item[1].order, item[0]))
        return tuple(pack for _index, pack in entries)

    def __len__(self) -> int:
        with self._lock:
            return len(self._packs)

    def _select(self, only: Sequence[str] | None) -> tuple[DomainPack, ...]:
        packs = self.packs()
        if only is None:
            return packs
        if isinstance(only, str | bytes) or not isinstance(only, Sequence):
            raise TypeError("domain pack selection must be a sequence of ids")
        if not only:
            raise DomainCompositionError(
                "domain pack selection is empty; pass ids or omit `only`"
            )
        known = {pack.id for pack in packs}
        requested: list[str] = []
        for pack_id in only:
            if not isinstance(pack_id, str) or not pack_id:
                raise DomainCompositionError(
                    "domain pack selection must contain non-empty ids"
                )
            if pack_id not in known:
                raise DomainCompositionError(
                    f'unknown domain pack "{pack_id}" in {self.name}'
                )
            requested.append(pack_id)
        wanted = set(requested)
        return tuple(pack for pack in packs if pack.id in wanted)

    def mount(
        self,
        *,
        tools: ToolRegistry,
        prompt: SystemPrompt | None = None,
        only: Sequence[str] | None = None,
    ) -> Callable[[], None]:
        if not isinstance(tools, ToolRegistry):
            raise TypeError("domain mount target must be a ToolRegistry")
        if prompt is not None and not isinstance(prompt, SystemPrompt):
            raise TypeError("domain prompt surface must be a SystemPrompt")
        selected = self._select(only)

        base_tools = {tool.name for tool in tools.get_all()}
        composed, visible, order = self._compose_mount(selected, base_tools)
        registered_sections, registered_contexts = self._collect_prompt_mount(
            selected, composed, visible, prompt, order
        )
        order_token: object | None = None
        if order:
            assert prompt is not None
            order_token = object()
            _claim_order(prompt, order_token)

        def release_order() -> None:
            if order_token is not None and prompt is not None:
                _release_order(prompt, order_token)
        disposers = self._mount_composed_items(
            tools,
            prompt,
            visible,
            composed,
            registered_sections,
            registered_contexts,
            order,
            release_order,
        )
        active = True

        def dispose() -> None:
            nonlocal active
            if not active:
                return
            active = False
            for item in reversed(disposers):
                item()
            release_order()

        return dispose

    def _compose_mount(
        self, selected: Sequence[DomainPack], base_tools: set[str]
    ) -> tuple[dict[str, tuple[str, ToolDefinition]], list[str], tuple[str, ...]]:
        composed: dict[str, tuple[str, ToolDefinition]] = {}
        for pack in selected:
            for tool in pack.tools:
                if tool.name in base_tools:
                    raise ToolCompositionError(
                        f'domain pack "{pack.id}" tool "{tool.name}" conflicts '
                        "with a tool already mounted in the registry"
                    )
                if tool.name in composed:
                    raise ToolCompositionError(
                        f'duplicate tool "{tool.name}" across domain packs '
                        f'"{composed[tool.name][0]}" and "{pack.id}"'
                    )
                composed[tool.name] = (pack.id, tool)

        orders = [
            pack.policies.tool_order
            for pack in selected
            if pack.policies is not None and pack.policies.tool_order
        ]
        allows = [
            pack.policies.tool_allow
            for pack in selected
            if pack.policies is not None and pack.policies.tool_allow is not None
        ]
        denies = [
            name
            for pack in selected
            if pack.policies is not None
            for name in pack.policies.tool_deny
        ]
        if len(orders) > 1:
            raise DomainCompositionError(
                "ambiguous tool_order: more than one mounted pack declares it"
            )
        if len(allows) > 1:
            raise DomainCompositionError(
                "ambiguous tool_allow: more than one mounted pack declares it"
            )
        allow = allows[0] if allows else None
        if allow is not None:
            unknown = [name for name in allow if name not in composed]
            if unknown:
                raise DomainCompositionError(
                    "tool_allow names unknown composed tools: " + ", ".join(unknown)
                )
        for name in denies:
            if name in base_tools:
                raise DomainCompositionError(
                    f'tool_deny cannot restrict base registry tool "{name}": '
                    "pack policies only govern the mounted composition"
                )
        denied = set(denies)
        visible = [
            name
            for name in composed
            if (allow is None or name in allow) and name not in denied
        ]

        order = orders[0] if orders else ()
        if order:
            known = set(visible) | base_tools
            unknown = [name for name in order if name not in known]
            if unknown:
                raise DomainCompositionError(
                    "tool_order names unknown tools: " + ", ".join(unknown)
                )
        return composed, visible, order

    def _collect_prompt_mount(
        self,
        selected: Sequence[DomainPack],
        composed: dict[str, tuple[str, ToolDefinition]],
        visible: list[str],
        prompt: SystemPrompt | None,
        order: tuple[str, ...],
    ) -> tuple[list[tuple[PromptSection, str]], list[PromptContext]]:
        registered_sections: list[tuple[PromptSection, str]] = []
        registered_contexts: list[PromptContext] = []
        for pack in selected:
            for section in pack.prompt_sections:
                registered_sections.append((section, pack.id))
            for context in pack.prompt_contexts:
                registered_contexts.append(context)
            for name in visible:
                owner, tool = composed[name]
                if owner == pack.id and tool.guidance is not None:
                    guidance = tool.guidance
                    registered_sections.append(
                        (
                            PromptSection(
                                name=guidance_section_name(tool),
                                text=guidance.text,
                                order=guidance.order,
                                interpolate=False,
                            ),
                            pack.id,
                        )
                    )
        needs_prompt = bool(registered_sections or registered_contexts or order)
        if prompt is None and needs_prompt:
            raise DomainCompositionError(
                "domain pack composition declares prompts or tool_order; "
                "mount it with a SystemPrompt surface"
            )
        if prompt is not None:
            existing_sections = set(prompt.section_names())
            section_owners: dict[str, str] = {}
            for section, owner in registered_sections:
                if section.name in section_owners:
                    raise DomainCompositionError(
                        f'prompt section "{section.name}" is declared by domain '
                        f'packs "{section_owners[section.name]}" and "{owner}"'
                    )
                if section.name in existing_sections:
                    raise DomainCompositionError(
                        f'prompt section "{section.name}" from domain pack '
                        f'"{owner}" conflicts with the mounted prompt surface'
                    )
                section_owners[section.name] = owner
            existing_contexts = set(prompt.context_names())
            context_names: set[str] = set()
            for context in registered_contexts:
                if context.name in context_names:
                    raise DomainCompositionError(
                        f'prompt context "{context.name}" is declared twice '
                        "across domain packs"
                    )
                if context.name in existing_contexts:
                    raise DomainCompositionError(
                        f'prompt context "{context.name}" conflicts with the '
                        "mounted prompt surface"
                    )
                context_names.add(context.name)
        return registered_sections, registered_contexts

    def _mount_composed_items(
        self,
        tools: ToolRegistry,
        prompt: SystemPrompt | None,
        visible: list[str],
        composed: dict[str, tuple[str, ToolDefinition]],
        registered_sections: list[tuple[PromptSection, str]],
        registered_contexts: list[PromptContext],
        order: tuple[str, ...],
        release_order: Callable[[], None],
    ) -> list[Callable[[], None]]:
        disposers: list[Callable[[], None]] = []
        try:
            for name in visible:
                disposers.append(tools.register(composed[name][1]))
            if prompt is not None:
                for section, _owner in registered_sections:
                    disposers.append(
                        prompt.section(
                            section.name,
                            section.text,
                            order=section.order,
                            complete=section.complete,
                            replacement=section.replacement,
                            retire=section.retire,
                            interpolate=section.interpolate,
                        )
                    )
                for context in registered_contexts:
                    disposers.append(
                        prompt.context(
                            context.name,
                            context.text,
                            order=context.order,
                            required=context.required,
                            interpolate=context.interpolate,
                            channel=context.channel,
                        )
                    )
                if order:
                    disposers.append(prompt.tool_order(order))
        except Exception:
            for dispose in reversed(disposers):
                dispose()
            release_order()
            raise
        return disposers

__all__ = ["DomainPackRegistry"]
