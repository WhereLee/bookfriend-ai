from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Collection, Mapping, Sequence

CHAT_COMPLETIONS = "chat_completions"
RESPONSES = "responses"
ANTHROPIC_MESSAGES = "anthropic_messages"

PROTOCOL_ORDER: tuple[str, ...] = (
    CHAT_COMPLETIONS,
    RESPONSES,
    ANTHROPIC_MESSAGES,
)

AGENT_REQUIRED_CAPABILITIES: frozenset[str] = frozenset(
    {"tools", "parallel_tools", "reasoning_replay"}
)

REASONING_REPLAY_NONE = "none"
REASONING_REPLAY_CONTENT = "content"
REASONING_REPLAY_SIGNED = "signed"

_ALIASES = {
    "chat": CHAT_COMPLETIONS,
    "chat_completions": CHAT_COMPLETIONS,
    "openai_chat": CHAT_COMPLETIONS,
    "responses": RESPONSES,
    "openai_responses": RESPONSES,
    "anthropic": ANTHROPIC_MESSAGES,
    "anthropic_messages": ANTHROPIC_MESSAGES,
    "messages": ANTHROPIC_MESSAGES,
}


@dataclass(frozen=True)
class ProtocolCapabilities:
    name: str
    adapter_suffix: str
    tools: bool
    parallel_tools: bool
    reasoning_replay: str
    replay_reasoning_without_tools: bool = False
    cache_usage: bool = False
    system_updates: bool = False
    stateful: bool = False

    def supports(self, required: frozenset[str]) -> bool:
        for capability in required:
            if capability == "reasoning_replay":
                if self.reasoning_replay == REASONING_REPLAY_NONE:
                    return False
                continue
            if capability not in {
                "tools",
                "parallel_tools",
                "cache_usage",
                "system_updates",
                "stateful",
                "replay_reasoning_without_tools",
            }:
                raise ValueError(f"unknown protocol capability: {capability!r}")
            if not bool(getattr(self, capability)):
                return False
        return True


PROTOCOLS: dict[str, ProtocolCapabilities] = {
    CHAT_COMPLETIONS: ProtocolCapabilities(
        name=CHAT_COMPLETIONS,
        adapter_suffix="-chat",
        tools=True,
        parallel_tools=True,
        reasoning_replay=REASONING_REPLAY_CONTENT,
        replay_reasoning_without_tools=False,
        cache_usage=True,
        system_updates=False,
        stateful=False,
    ),
    RESPONSES: ProtocolCapabilities(
        name=RESPONSES,
        adapter_suffix="",
        tools=True,
        parallel_tools=True,
        reasoning_replay=REASONING_REPLAY_NONE,
        replay_reasoning_without_tools=False,
        cache_usage=True,
        system_updates=False,
        stateful=False,
    ),
    ANTHROPIC_MESSAGES: ProtocolCapabilities(
        name=ANTHROPIC_MESSAGES,
        adapter_suffix="-messages",
        tools=True,
        parallel_tools=True,
        reasoning_replay=REASONING_REPLAY_SIGNED,
        replay_reasoning_without_tools=False,
        cache_usage=True,
        system_updates=False,
        stateful=False,
    ),
}


def normalize_protocol(name: str) -> str:
    key = str(name or "").strip().lower()
    normalized = _ALIASES.get(key, key)
    if normalized not in PROTOCOLS:
        raise ValueError(
            "unsupported protocol: "
            f"{name!r}; expected one of {', '.join(PROTOCOL_ORDER)}"
        )
    return normalized


def protocol_route_id(provider: str, protocol: str) -> str:
    normalized = normalize_protocol(protocol)
    suffix = PROTOCOLS[normalized].adapter_suffix
    return f"{provider}{suffix}" if suffix else provider


def route_protocol(provider: str, route_id: str) -> str | None:
    if route_id == provider:
        return RESPONSES
    for name, capabilities in PROTOCOLS.items():
        suffix = capabilities.adapter_suffix
        if suffix and route_id == f"{provider}{suffix}":
            return name
    return None


def configured_protocol_order(
    provider: str,
    *,
    supported: Sequence[str] = PROTOCOL_ORDER,
    environ: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    env = os.environ if environ is None else environ
    explicit_raw = (
        env.get(f"{provider.upper()}_PROTOCOL")
        or env.get("BOOKFRIEND_PROTOCOL")
        or ""
    ).strip()
    supported_normalized = tuple(normalize_protocol(item) for item in supported)
    if explicit_raw:
        explicit = normalize_protocol(explicit_raw)
        ordered = (explicit,) + tuple(
            name for name in supported_normalized if name != explicit
        )
        return ordered
    return supported_normalized


def protocol_preference(
    provider: str,
    *,
    supported: Sequence[str] = PROTOCOL_ORDER,
    environ: Mapping[str, str] | None = None,
) -> tuple[tuple[str, ...], str]:
    env = os.environ if environ is None else environ
    explicit_raw = (
        env.get(f"{provider.upper()}_PROTOCOL")
        or env.get("BOOKFRIEND_PROTOCOL")
        or ""
    ).strip()
    order = configured_protocol_order(
        provider, supported=supported, environ=env
    )
    if explicit_raw:
        return order, normalize_protocol(explicit_raw)
    return order, order[0] if order else ""


@dataclass(frozen=True)
class ProtocolSelection:
    requested: str
    protocols: tuple[str, ...]
    skipped: tuple[tuple[str, str], ...] = ()
    fallback_reason: str = ""

    @property
    def selected(self) -> str:
        return self.protocols[0] if self.protocols else ""


def select_protocols(
    provider: str,
    *,
    available: Collection[str],
    required: frozenset[str] = frozenset(),
    supported: Sequence[str] = PROTOCOL_ORDER,
    environ: Mapping[str, str] | None = None,
) -> ProtocolSelection:
    order, requested = protocol_preference(
        provider, supported=supported, environ=environ
    )
    available_set = {normalize_protocol(item) for item in available}
    selected: list[str] = []
    skipped: list[tuple[str, str]] = []
    for name in order:
        if name not in available_set:
            skipped.append((name, "not_registered"))
            continue
        capabilities = PROTOCOLS[name]
        if not capabilities.supports(required):
            missing = sorted(
                capability
                for capability in required
                if capability != "reasoning_replay"
                and not bool(getattr(capabilities, capability, False))
            )
            if (
                "reasoning_replay" in required
                and capabilities.reasoning_replay == REASONING_REPLAY_NONE
            ):
                missing.append("reasoning_replay")
            skipped.append((name, "missing:" + ",".join(missing)))
            continue
        selected.append(name)
    selected_tuple = tuple(selected)
    fallback_reason = ""
    if requested and requested not in selected_tuple:
        reasons = {
            name: reason for name, reason in skipped if name == requested
        }
        if reasons:
            fallback_reason = (
                f"{requested} skipped ({reasons[requested]}); "
                f"using {selected_tuple[0] if selected_tuple else 'no protocol'}"
            )
        else:
            fallback_reason = (
                f"{requested} unavailable; "
                f"using {selected_tuple[0] if selected_tuple else 'no protocol'}"
            )
    elif not selected_tuple:
        fallback_reason = "no capable protocol registered"
    return ProtocolSelection(
        requested=requested,
        protocols=selected_tuple,
        skipped=tuple(skipped),
        fallback_reason=fallback_reason,
    )


__all__ = [
    "AGENT_REQUIRED_CAPABILITIES",
    "ANTHROPIC_MESSAGES",
    "CHAT_COMPLETIONS",
    "PROTOCOLS",
    "PROTOCOL_ORDER",
    "ProtocolCapabilities",
    "ProtocolSelection",
    "REASONING_REPLAY_CONTENT",
    "REASONING_REPLAY_NONE",
    "REASONING_REPLAY_SIGNED",
    "RESPONSES",
    "configured_protocol_order",
    "normalize_protocol",
    "protocol_preference",
    "protocol_route_id",
    "route_protocol",
    "select_protocols",
]
