from __future__ import annotations

from dataclasses import dataclass

CHAT_COMPLETIONS = "chat_completions"
RESPONSES = "responses"
ANTHROPIC_MESSAGES = "anthropic_messages"

PROTOCOL_ORDER: tuple[str, ...] = (
    CHAT_COMPLETIONS,
    RESPONSES,
    ANTHROPIC_MESSAGES,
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


__all__ = [
    "ANTHROPIC_MESSAGES",
    "CHAT_COMPLETIONS",
    "PROTOCOLS",
    "PROTOCOL_ORDER",
    "ProtocolCapabilities",
    "REASONING_REPLAY_CONTENT",
    "REASONING_REPLAY_NONE",
    "REASONING_REPLAY_SIGNED",
    "RESPONSES",
    "normalize_protocol",
    "protocol_route_id",
    "route_protocol",
]
