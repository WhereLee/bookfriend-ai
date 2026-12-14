from __future__ import annotations

import json
from pathlib import Path

import pytest

from bookfriend.harness.llm import (
    AssistantMessage,
    BlockAssembler,
    GenerateOptions,
    MaxTokens,
    ModelMessageSource,
    ReasoningBlock,
    TextBlock,
    TokenUsage,
    ToolCallBlock,
    ToolCalls,
    ToolResultMessage,
    UsageChunk,
    UserMessage,
)
from bookfriend.harness.llm.adapters.messages_replay import (
    MessagesReplayBlock,
    make_replay_envelope,
)
from bookfriend.harness.llm.adapters.messages_serialize import serialize_request
from bookfriend.harness.llm.adapters.messages_translate import translate_messages
from bookfriend.harness.llm.sse import SseEvent, parse_event_stream

FIXTURES = Path(__file__).parent / "fixtures"


def event(payload: dict) -> SseEvent:
    return SseEvent(event=None, data=json.dumps(payload))


def test_dsh_style_fixture_assembles_text_thinking_tool() -> None:
    events = [
        event({"type": "message_start", "message": {"usage": {}}}),
        event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": "answer"},
            }
        ),
        event({"type": "content_block_stop", "index": 0}),
        event(
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "thinking", "thinking": "think", "signature": "sig"},
            }
        ),
        event({"type": "content_block_stop", "index": 1}),
        event(
            {
                "type": "content_block_start",
                "index": 2,
                "content_block": {
                    "type": "tool_use",
                    "id": "call-1",
                    "name": "search",
                    "input": {"q": "x"},
                },
            }
        ),
        event({"type": "content_block_stop", "index": 2}),
        event(
            {
                "type": "message_delta",
                "delta": {"stop_reason": "tool_use"},
                "usage": {"input_tokens": 1, "output_tokens": 2},
            }
        ),
        event({"type": "message_stop"}),
    ]
    chunks = list(translate_messages(iter(events), provider="p", model="m"))
    assembler = BlockAssembler()
    for chunk in chunks[:-1]:
        assembler.push(chunk)
    assert assembler.blocks() == (
        TextBlock("answer"),
        ReasoningBlock("think"),
        ToolCallBlock("call-1", "search", '{"q":"x"}'),
    )
    finish = chunks[-1]
    assert finish.replay_state is not None
    assert finish.replay_state.blocks == (
        {"type": "text"},
        {"type": "reasoning", "signature": "sig"},
        {"type": "tool-call"},
    )


def test_tool_result_is_error_is_serialized() -> None:
    body = serialize_request(
        GenerateOptions(
            provider="p",
            model="m",
            messages=(
                UserMessage((TextBlock("hi"),)),
                AssistantMessage(
                    content=(ToolCallBlock("call-1", "search", "{}"),),
                    source=ModelMessageSource("p", "m"),
                ),
                ToolResultMessage("call-1", (TextBlock("bad"),), is_error=True),
            ),
        ),
        provider="p",
        max_tokens=10,
        supports_output_effort=False,
    )
    assert body["messages"][2]["content"][0]["is_error"] is True


def test_replay_blocks_match_assistant_content() -> None:
    envelope = make_replay_envelope(
        "p",
        "m",
        [MessagesReplayBlock("text"), MessagesReplayBlock("reasoning", "sig")],
    )
    message = AssistantMessage(
        content=(TextBlock("answer"), ReasoningBlock("think")),
        source=ModelMessageSource("p", "m", replay_state=envelope.to_record()),
    )
    assert message.source.replay_state is not None


@pytest.mark.parametrize(
    ("fixture", "provider", "model", "blocks", "usage", "replay_blocks"),
    [
        (
            "messages_deepseek_stream.sse",
            "deepseek-messages",
            "deepseek-flash",
            (
                ReasoningBlock("Let me think."),
                TextBlock("I'll call echo."),
                ToolCallBlock("call_fixture", "echo", '{"text": "ok"}'),
            ),
            TokenUsage(
                input_tokens=169,
                output_tokens=74,
                total_tokens=371,
                cache_read_tokens=128,
                cache_write_tokens=0,
                reasoning_tokens=18,
            ),
            (
                {"type": "reasoning", "signature": "fixture-signature"},
                {"type": "text"},
                {"type": "tool-call"},
            ),
        ),
        (
            "messages_mimo_stream.sse",
            "mimo-messages",
            "mimo-v2.6-flash",
            (
                ReasoningBlock("Thinking."),
                ToolCallBlock("call_fixture", "echo", '{"text": "ok"}'),
            ),
            TokenUsage(
                input_tokens=25,
                output_tokens=37,
                total_tokens=126,
                cache_read_tokens=64,
            ),
            (
                {"type": "reasoning", "signature": "fixture-signature"},
                {"type": "tool-call"},
            ),
        ),
    ],
)
def test_recorded_provider_fixtures_round_trip(
    fixture: str,
    provider: str,
    model: str,
    blocks,
    usage: TokenUsage,
    replay_blocks,
) -> None:
    data = (FIXTURES / fixture).read_bytes()
    events = parse_event_stream([data])
    chunks = list(translate_messages(events, provider=provider, model=model))
    assembler = BlockAssembler()
    for chunk in chunks[:-2]:
        assembler.push(chunk)
    assert assembler.blocks() == blocks
    assert chunks[-2] == UsageChunk(usage=usage)
    finish = chunks[-1]
    assert finish.reason == ToolCalls()
    assert finish.replay_state is not None
    assert finish.replay_state.blocks == replay_blocks
    assert finish.replay_state.response["provider"] == provider
    assert finish.replay_state.response["model"] == model


def test_max_tokens_prunes_tool_call_and_replay() -> None:
    events = [
        event({"type": "message_start", "message": {"usage": {}}}),
        event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": "partial"},
            }
        ),
        event({"type": "content_block_stop", "index": 0}),
        event(
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {
                    "type": "tool_use",
                    "id": "call-1",
                    "name": "search",
                    "input": {},
                },
            }
        ),
        event(
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "input_json_delta", "partial_json": '{"q":'},
            }
        ),
        event({"type": "content_block_stop", "index": 1}),
        event(
            {
                "type": "message_delta",
                "delta": {"stop_reason": "max_tokens"},
                "usage": {"output_tokens": 5},
            }
        ),
        event({"type": "message_stop"}),
    ]
    chunks = list(translate_messages(iter(events), provider="p", model="m"))
    assembler = BlockAssembler()
    for chunk in chunks:
        assembler.push(chunk)
    assert assembler.finish == MaxTokens()
    assert assembler.blocks() == (TextBlock("partial"),)
    assert assembler.replay_state is not None
    assert assembler.replay_state.blocks == ({"type": "text"},)
