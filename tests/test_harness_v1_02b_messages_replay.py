from __future__ import annotations

import json

from bookfriend.harness.llm import (
    AssistantMessage,
    ModelMessageSource,
    ReasoningBlock,
    TextBlock,
    ToolCallBlock,
)
from bookfriend.harness.llm.adapters.messages_replay import (
    MessagesReplayBlock,
    make_replay_envelope,
    read_replay,
)


def message(
    *,
    provider: str = "p",
    model: str = "m",
    replay=None,
) -> AssistantMessage:
    return AssistantMessage(
        content=(
            TextBlock("answer"),
            ReasoningBlock("thinking"),
            ToolCallBlock("call-1", "search", "{}"),
        ),
        source=ModelMessageSource(provider, model, replay_state=replay),
    )


def valid_replay() -> dict:
    record = make_replay_envelope(
        "p",
        "m",
        [
            MessagesReplayBlock("text"),
            MessagesReplayBlock("reasoning", "sig"),
            MessagesReplayBlock("tool-call"),
        ],
        stop_reason="end_turn",
    ).to_record()
    return json.loads(json.dumps(record))


def test_read_replay_returns_index_aligned_blocks() -> None:
    blocks = read_replay(message(replay=valid_replay()), "p", "m")
    assert blocks is not None
    assert [block.type for block in blocks] == ["text", "reasoning", "tool-call"]
    assert blocks[1].signature == "sig"


def test_read_replay_rejects_other_provider_or_model() -> None:
    assert read_replay(message(replay=valid_replay()), "other", "m") is None
    assert read_replay(message(replay=valid_replay()), "p", "other") is None


def test_read_replay_rejects_block_count_mismatch() -> None:
    replay = valid_replay()
    replay["blocks"] = replay["blocks"][:2]
    assert read_replay(message(replay=replay), "p", "m") is None


def test_read_replay_rejects_block_type_mismatch() -> None:
    replay = valid_replay()
    replay["blocks"][0] = {"type": "reasoning", "signature": "sig"}
    assert read_replay(message(replay=replay), "p", "m") is None


def test_read_replay_rejects_signature_on_non_reasoning_block() -> None:
    replay = valid_replay()
    replay["blocks"][0] = {"type": "text", "signature": "sig"}
    assert read_replay(message(replay=replay), "p", "m") is None


def test_read_replay_rejects_bad_kind_or_version() -> None:
    replay = valid_replay()
    replay["response"]["kind"] = "other"
    assert read_replay(message(replay=replay), "p", "m") is None
    replay = valid_replay()
    replay["response"]["version"] = 2
    assert read_replay(message(replay=replay), "p", "m") is None


def test_read_replay_rejects_boolean_version() -> None:
    replay = valid_replay()
    replay["response"]["version"] = True
    reasons: list[str] = []
    assert read_replay(message(replay=replay), "p", "m", on_degrade=reasons.append) is None
    assert reasons


def test_read_replay_degrades_with_callback() -> None:
    reasons: list[str] = []
    replay = valid_replay()
    replay["response"]["provider"] = "other"
    assert read_replay(message(replay=replay), "p", "m", on_degrade=reasons.append) is None
    assert reasons
