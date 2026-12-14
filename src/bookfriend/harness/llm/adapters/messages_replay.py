
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from ..types import AssistantMessage, ReplayEnvelope

REPLAY_KIND = "anthropic-messages"
REPLAY_VERSION = 1


@dataclass(frozen=True)
class MessagesReplayBlock:
    type: str
    signature: str | None = None

    def __post_init__(self) -> None:
        if self.type not in {"text", "reasoning", "tool-call"}:
            raise ValueError(f"unsupported replay block type: {self.type!r}")
        if self.signature is not None and not isinstance(self.signature, str):
            raise TypeError("replay signature must be a string")

    def to_record(self) -> dict[str, Any]:
        record: dict[str, Any] = {"type": self.type}
        if self.signature is not None:
            record["signature"] = self.signature
        return record


def make_replay_envelope(
    provider: str,
    model: str,
    blocks: Sequence[MessagesReplayBlock],
    *,
    stop_reason: str | None = None,
) -> ReplayEnvelope:
    response: dict[str, Any] = {
        "kind": REPLAY_KIND,
        "version": REPLAY_VERSION,
        "provider": provider,
        "model": model,
    }
    if stop_reason is not None:
        response["stopReason"] = stop_reason
    return ReplayEnvelope(
        response=response,
        blocks=tuple(block.to_record() for block in blocks),
    )


def read_replay(
    message: AssistantMessage,
    provider: str,
    model: str,
    *,
    on_degrade: Callable[[str], None] | None = None,
) -> tuple[MessagesReplayBlock, ...] | None:

    source = message.source
    if source.replay_state is None:
        return None
    if source.provider != provider or source.model != model:
        _degrade(on_degrade, "provider or model does not match the target route")
        return None
    envelope = source.replay_state
    if not isinstance(envelope, Mapping):
        _degrade(on_degrade, "replay envelope is not an object")
        return None
    response = envelope.get("response")
    if not isinstance(response, Mapping):
        _degrade(on_degrade, "replay response is not an object")
        return None
    version = response.get("version")
    if (
        response.get("kind") != REPLAY_KIND
        or type(version) is not int
        or version != REPLAY_VERSION
        or response.get("provider") != provider
        or response.get("model") != model
    ):
        _degrade(on_degrade, "unsupported replay kind, version or route")
        return None
    raw_blocks = envelope.get("blocks")
    if not isinstance(raw_blocks, list | tuple):
        _degrade(on_degrade, "replay blocks are not an array")
        return None
    if len(raw_blocks) != len(message.content):
        _degrade(on_degrade, "replay block count does not match content")
        return None
    result: list[MessagesReplayBlock] = []
    for index, raw in enumerate(raw_blocks):
        if not isinstance(raw, Mapping):
            _degrade(on_degrade, "replay block is not an object")
            return None
        block_type = raw.get("type")
        content_type = message.content[index].type
        if block_type != content_type or block_type not in {
            "text",
            "reasoning",
            "tool-call",
        }:
            _degrade(on_degrade, "replay block type does not match content")
            return None
        signature = raw.get("signature")
        if signature is not None:
            if block_type != "reasoning" or not isinstance(signature, str):
                _degrade(on_degrade, "replay signature is invalid")
                return None
        result.append(
            MessagesReplayBlock(
                type=str(block_type),
                signature=signature if isinstance(signature, str) else None,
            )
        )
    return tuple(result)


def _degrade(callback: Callable[[str], None] | None, reason: str) -> None:
    if callback is not None:
        callback(reason)


__all__ = [
    "MessagesReplayBlock",
    "REPLAY_KIND",
    "REPLAY_VERSION",
    "make_replay_envelope",
    "read_replay",
]
