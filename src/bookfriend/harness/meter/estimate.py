
from __future__ import annotations

import logging
import json
from typing import Any, Mapping, Sequence

from ..standards import DEFAULT_TOKEN_POLICY, TokenPolicy

log = logging.getLogger(__name__)


def estimate_text(
    text: str,
    policy: TokenPolicy = DEFAULT_TOKEN_POLICY,
) -> int:
    return policy.tokens(text)


def _serialized_tokens(
    value: Any,
    policy: TokenPolicy = DEFAULT_TOKEN_POLICY,
) -> int:

    sizes: list[int] = []
    try:
        sizes.append(
            len(
                json.dumps(
                    value,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    sort_keys=True,
                )
            )
        )
    except (TypeError, ValueError, RecursionError) as exc:
        log.debug("value json serialization failed: %s", type(exc).__name__)
    try:
        sizes.append(len(str(value)))
    except Exception as exc:
        log.debug("value str size failed: %s", type(exc).__name__)
    if not sizes:
        sizes.append(len(type(value).__name__))
    return estimate_text("x" * max(sizes), policy)


def estimate_block(
    block: Mapping[str, Any],
    policy: TokenPolicy = DEFAULT_TOKEN_POLICY,
) -> int:
    overhead = policy.block_overhead_tokens
    if not isinstance(block, Mapping):
        return overhead + _serialized_tokens(block, policy)
    kind = block.get("type")
    if kind == "tool-call":
        name = str(block.get("name") or "")
        arguments = str(block.get("arguments") or "")
        return (
            overhead
            + estimate_text(name, policy)
            + estimate_text(arguments, policy)
        )
    text = block.get("text")
    if isinstance(text, str):
        return overhead + estimate_text(text, policy)
    if text is None:
        return overhead + _serialized_tokens(block, policy)
    return overhead + _serialized_tokens(text, policy)


def estimate_message(
    message: Mapping[str, Any],
    policy: TokenPolicy = DEFAULT_TOKEN_POLICY,
) -> int:
    overhead = policy.block_overhead_tokens
    if not isinstance(message, Mapping):
        return overhead + _serialized_tokens(message, policy)
    blocks = message.get("content")
    if isinstance(blocks, list):
        if message.get("role") == "system" and not blocks:
            return 0
        return overhead + sum(estimate_block(block, policy) for block in blocks)
    if blocks is None:
        return overhead
    if isinstance(blocks, str):
        return overhead + estimate_text(blocks, policy)
    return overhead + _serialized_tokens(blocks, policy)


def estimate_messages(
    messages: Sequence[Mapping[str, Any]],
    policy: TokenPolicy = DEFAULT_TOKEN_POLICY,
) -> int:
    total = 0
    for message in messages:
        try:
            total += estimate_message(message, policy)
        except Exception:
            total += policy.block_overhead_tokens + _serialized_tokens(
                message, policy
            )
    return total


def estimate_tools(
    tools: Sequence[Any],
    policy: TokenPolicy = DEFAULT_TOKEN_POLICY,
) -> int:
    total = 0
    for tool in tools:
        try:
            record = tool.to_record() if hasattr(tool, "to_record") else tool
        except Exception:
            record = tool
        total += _serialized_tokens(record, policy) + policy.block_overhead_tokens
    return total


__all__ = [
    "estimate_block",
    "estimate_message",
    "estimate_messages",
    "estimate_text",
    "estimate_tools",
]
