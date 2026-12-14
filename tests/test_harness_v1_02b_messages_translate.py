from __future__ import annotations

import json

import pytest

from bookfriend.harness.llm import (
    BlockAssembler,
    BlockEnd,
    BlockStart,
    FinishChunk,
    LlmError,
    ReasoningDelta,
    Stop,
    TextBlock,
    TextDelta,
    TokenUsage,
    ToolCallDelta,
    ToolCalls,
    UsageChunk,
)
from bookfriend.harness.llm.adapters.messages_translate import translate_messages
from bookfriend.harness.llm.sse import SseEvent


def event(payload: dict, name: str | None = None) -> SseEvent:
    return SseEvent(event=name, data=json.dumps(payload))


def base_events() -> list[SseEvent]:
    return [
        event(
            {
                "type": "message_start",
                "message": {
                    "usage": {
                        "input_tokens": 11,
                        "output_tokens": 0,
                        "cache_read_input_tokens": 1,
                        "cache_creation_input_tokens": 0,
                    }
                },
            }
        ),
        event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            }
        ),
        event(
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "答"},
            }
        ),
        event({"type": "content_block_stop", "index": 0}),
        event(
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "thinking", "thinking": "", "signature": ""},
            }
        ),
        event(
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "thinking_delta", "thinking": "想"},
            }
        ),
        event(
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "signature_delta", "signature": "sig"},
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
                    "input": {},
                },
            }
        ),
        event(
            {
                "type": "content_block_delta",
                "index": 2,
                "delta": {"type": "input_json_delta", "partial_json": '{"q":'},
            }
        ),
        event(
            {
                "type": "content_block_delta",
                "index": 2,
                "delta": {"type": "input_json_delta", "partial_json": '"x"}'},
            }
        ),
        event({"type": "content_block_stop", "index": 2}),
        event(
            {
                "type": "message_delta",
                "delta": {"stop_reason": "tool_use"},
                "usage": {
                    "input_tokens": 10,
                    "output_tokens": 2,
                    "cache_read_input_tokens": 3,
                    "cache_creation_input_tokens": 0,
                },
            }
        ),
        event({"type": "message_stop"}),
    ]


def test_translates_text_thinking_tool_usage_and_replay() -> None:
    chunks = list(translate_messages(iter(base_events()), provider="p", model="m"))
    assert any(isinstance(chunk, TextDelta) for chunk in chunks)
    assert any(isinstance(chunk, ReasoningDelta) for chunk in chunks)
    assert any(isinstance(chunk, ToolCallDelta) for chunk in chunks)
    assert isinstance(chunks[-2], UsageChunk)
    assert chunks[-2].usage.input_tokens == 10
    assert chunks[-2].usage.cache_read_tokens == 3
    assert chunks[-2].usage.total_tokens == 15
    finish = chunks[-1]
    assert isinstance(finish, FinishChunk)
    assert finish.reason == ToolCalls()
    replay = finish.replay_state
    assert replay is not None
    assert replay.response["kind"] == "anthropic-messages"
    assert replay.response["provider"] == "p"
    assert replay.blocks[1] == {"type": "reasoning", "signature": "sig"}
    assert finish.replay_state.to_record()["response"]["stopReason"] == "tool_use"


def test_initial_usage_is_fallback_and_not_summed() -> None:
    events = [
        event(
            {
                "type": "message_start",
                "message": {
                    "usage": {"input_tokens": 5, "output_tokens": 1}
                },
            }
        ),
        event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": "ok"},
            }
        ),
        event({"type": "content_block_stop", "index": 0}),
        event({"type": "message_delta", "delta": {"stop_reason": "end_turn"}}),
        event({"type": "message_stop"}),
    ]
    chunks = list(translate_messages(iter(events), provider="p", model="m"))
    usage = next(chunk for chunk in chunks if isinstance(chunk, UsageChunk))
    assert usage.usage.input_tokens == 5
    assert usage.usage.output_tokens == 1


def test_partial_message_delta_usage_merges_with_message_start() -> None:
    events = [
        event(
            {
                "type": "message_start",
                "message": {
                    "usage": {
                        "input_tokens": 11,
                        "output_tokens": 0,
                        "cache_read_input_tokens": 4,
                        "cache_creation_input_tokens": 2,
                    }
                },
            }
        ),
        event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            }
        ),
        event(
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "ok"},
            }
        ),
        event({"type": "content_block_stop", "index": 0}),
        event(
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn"},
                "usage": {"output_tokens": 2},
            }
        ),
        event({"type": "message_stop"}),
    ]
    chunks = list(translate_messages(iter(events), provider="p", model="m"))
    usage = next(chunk for chunk in chunks if isinstance(chunk, UsageChunk))
    assert usage.usage.input_tokens == 11
    assert usage.usage.output_tokens == 2
    assert usage.usage.cache_read_tokens == 4
    assert usage.usage.cache_write_tokens == 2
    assert usage.usage.total_tokens == 19


def test_message_stop_usage_is_merged_as_final_values() -> None:
    events = [
        event(
            {
                "type": "message_start",
                "message": {
                    "usage": {
                        "input_tokens": 5,
                        "output_tokens": 0,
                        "output_tokens_details": {"thinking_tokens": 0},
                    }
                },
            }
        ),
        event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": "ok"},
            }
        ),
        event({"type": "content_block_stop", "index": 0}),
        event({"type": "message_delta", "delta": {"stop_reason": "end_turn"}}),
        event(
            {
                "type": "message_stop",
                "usage": {
                    "output_tokens": 3,
                    "output_tokens_details": {"thinking_tokens": 1},
                },
            }
        ),
    ]
    chunks = list(translate_messages(iter(events), provider="p", model="m"))
    usage = next(chunk for chunk in chunks if isinstance(chunk, UsageChunk))
    assert usage.usage.input_tokens == 5
    assert usage.usage.output_tokens == 3
    assert usage.usage.reasoning_tokens == 1


def test_inconsistent_usage_is_malformed() -> None:
    events = [
        event(
            {
                "type": "message_start",
                "message": {
                    "usage": {
                        "input_tokens": 5,
                        "output_tokens": 1,
                        "output_tokens_details": {"thinking_tokens": 2},
                    }
                },
            }
        ),
        event({"type": "message_delta", "delta": {"stop_reason": "end_turn"}}),
        event({"type": "message_stop"}),
    ]
    with pytest.raises(LlmError) as info:
        list(translate_messages(iter(events), provider="p", model="m"))
    assert info.value.failure.code == "MALFORMED_RESPONSE"


def test_content_block_start_after_settlement_is_rejected() -> None:
    events = [
        event({"type": "message_start", "message": {"usage": {}}}),
        event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": "ok"},
            }
        ),
        event({"type": "content_block_stop", "index": 0}),
        event({"type": "message_delta", "delta": {"stop_reason": "end_turn"}}),
        event(
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "text", "text": "late"},
            }
        ),
        event({"type": "message_stop"}),
    ]
    with pytest.raises(LlmError) as info:
        list(translate_messages(iter(events), provider="p", model="m"))
    assert info.value.failure.code == "MALFORMED_RESPONSE"


def test_ping_is_ignored() -> None:
    events = base_events()
    events.insert(1, event({"type": "ping"}, name="ping"))
    events.insert(2, SseEvent(event="ping", data=""))
    chunks = list(translate_messages(iter(events), provider="p", model="m"))
    assert isinstance(chunks[-1], FinishChunk)


def test_refusal_reports_usage_before_raising() -> None:
    events = [
        event(
            {
                "type": "message_start",
                "message": {"usage": {"input_tokens": 4, "output_tokens": 0}},
            }
        ),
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
                "type": "message_delta",
                "delta": {"stop_reason": "refusal"},
                "usage": {"input_tokens": 4, "output_tokens": 1},
            }
        ),
        event({"type": "message_stop"}),
    ]
    stream = translate_messages(iter(events), provider="p", model="m")
    seen_usage = False
    with pytest.raises(LlmError) as info:
        for chunk in stream:
            if isinstance(chunk, UsageChunk):
                seen_usage = True
    assert seen_usage
    assert info.value.failure.code == "CONTENT_REFUSED"


def test_content_filter_maps_to_refusal() -> None:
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
                "type": "message_delta",
                "delta": {"stop_reason": "content_filter"},
                "usage": {"input_tokens": 1, "output_tokens": 1},
            }
        ),
        event({"type": "message_stop"}),
    ]
    with pytest.raises(LlmError) as info:
        list(translate_messages(iter(events), provider="p", model="m"))
    assert info.value.failure.code == "CONTENT_REFUSED"


def test_in_band_error_without_type_is_classified() -> None:
    events = [
        event({"error": {"type": "overloaded_error", "message": "busy"}})
    ]
    with pytest.raises(LlmError) as info:
        list(translate_messages(iter(events), provider="p", model="m"))
    assert info.value.failure.code == "SERVER"


def test_empty_response_is_rejected() -> None:
    events = [
        event(
            {
                "type": "message_start",
                "message": {"usage": {"input_tokens": 1, "output_tokens": 0}},
            }
        ),
        event({"type": "message_delta", "delta": {"stop_reason": "end_turn"}}),
        event({"type": "message_stop"}),
    ]
    with pytest.raises(LlmError) as info:
        list(translate_messages(iter(events), provider="p", model="m"))
    assert info.value.failure.code == "EMPTY_RESPONSE"


def test_open_block_is_rejected() -> None:
    events = [
        event({"type": "message_start", "message": {"usage": {}}}),
        event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": "x"},
            }
        ),
        event({"type": "message_delta", "delta": {"stop_reason": "end_turn"}}),
        event({"type": "message_stop"}),
    ]
    with pytest.raises(LlmError) as info:
        list(translate_messages(iter(events), provider="p", model="m"))
    assert info.value.failure.code == "MALFORMED_RESPONSE"


def test_repetition_truncation_maps_to_stop_and_preserves_raw_reason() -> None:
    events = [
        event({"type": "message_start", "message": {"usage": {}}}),
        event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": "x"},
            }
        ),
        event({"type": "content_block_stop", "index": 0}),
        event(
            {
                "type": "message_delta",
                "delta": {"stop_reason": "repetition_truncation"},
            }
        ),
        event({"type": "message_stop"}),
    ]
    chunks = list(translate_messages(iter(events), provider="p", model="m"))
    finish = chunks[-1]
    assert finish.reason == Stop()
    assert finish.replay_state.response["stopReason"] == "repetition_truncation"


def test_message_delta_before_message_start_is_rejected() -> None:
    events = [
        event(
            {
                "type": "message_delta",
                "delta": {"stop_reason": "tool_use"},
            }
        ),
        event({"type": "message_start", "message": {"usage": {}}}),
        event({"type": "message_stop"}),
    ]
    with pytest.raises(LlmError) as info:
        list(translate_messages(iter(events), provider="p", model="m"))
    assert info.value.failure.code == "MALFORMED_RESPONSE"


def test_refusal_wins_over_open_block_validation_and_reports_usage() -> None:
    events = [
        event(
            {
                "type": "message_start",
                "message": {"usage": {"input_tokens": 7, "output_tokens": 0}},
            }
        ),
        event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": "partial"},
            }
        ),
        event(
            {
                "type": "message_delta",
                "delta": {"stop_reason": "refusal"},
                "usage": {"output_tokens": 2},
            }
        ),
        event({"type": "message_stop", "usage": {"output_tokens": 3}}),
    ]
    stream = translate_messages(iter(events), provider="p", model="m")
    usage = None
    with pytest.raises(LlmError) as info:
        for chunk in stream:
            if isinstance(chunk, UsageChunk):
                usage = chunk.usage
    assert info.value.failure.code == "CONTENT_REFUSED"
    assert usage is not None
    assert usage.input_tokens == 7
    assert usage.output_tokens == 3
    assert usage.total_tokens == 10


def test_refusal_without_usage_reports_zero_usage() -> None:
    events = [
        event({"type": "message_start", "message": {}}),
        event(
            {
                "type": "message_delta",
                "delta": {"stop_reason": "content_filter"},
            }
        ),
        event({"type": "message_stop"}),
    ]
    stream = translate_messages(iter(events), provider="p", model="m")
    usage = None
    with pytest.raises(LlmError) as info:
        for chunk in stream:
            if isinstance(chunk, UsageChunk):
                usage = chunk.usage
    assert info.value.failure.code == "CONTENT_REFUSED"
    assert usage == TokenUsage(
        input_tokens=0,
        output_tokens=0,
        total_tokens=0,
    )


def test_wire_block_indices_are_compacted_to_emission_order() -> None:
    events = [
        event({"type": "message_start", "message": {"usage": {}}}),
        event(
            {
                "type": "content_block_start",
                "index": 4,
                "content_block": {"type": "text", "text": "a"},
            }
        ),
        event(
            {
                "type": "content_block_delta",
                "index": 4,
                "delta": {"type": "text_delta", "text": "b"},
            }
        ),
        event({"type": "content_block_stop", "index": 4}),
        event(
            {
                "type": "content_block_start",
                "index": 9,
                "content_block": {"type": "text", "text": "c"},
            }
        ),
        event({"type": "content_block_stop", "index": 9}),
        event({"type": "message_delta", "delta": {"stop_reason": "end_turn"}}),
        event({"type": "message_stop"}),
    ]
    chunks = list(translate_messages(iter(events), provider="p", model="m"))
    starts = [chunk.index for chunk in chunks if isinstance(chunk, BlockStart)]
    deltas = [chunk.index for chunk in chunks if isinstance(chunk, TextDelta)]
    ends = [chunk.index for chunk in chunks if isinstance(chunk, BlockEnd)]
    assert starts == [0, 1]
    assert deltas == [0, 0, 1]
    assert ends == [0, 1]
    assembler = BlockAssembler()
    for chunk in chunks[:-2]:
        assembler.push(chunk)
    assert assembler.blocks() == (TextBlock("ab"), TextBlock("c"))


def test_absent_usage_still_emits_zero_usage() -> None:
    events = [
        event({"type": "message_start", "message": {}}),
        event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": "ok"},
            }
        ),
        event({"type": "content_block_stop", "index": 0}),
        event({"type": "message_delta", "delta": {"stop_reason": "end_turn"}}),
        event({"type": "message_stop"}),
    ]
    chunks = list(translate_messages(iter(events), provider="p", model="m"))
    usage = next(chunk for chunk in chunks if isinstance(chunk, UsageChunk))
    assert usage.usage == TokenUsage(
        input_tokens=0,
        output_tokens=0,
        total_tokens=0,
    )


def test_stream_closed_before_message_stop() -> None:
    with pytest.raises(LlmError) as info:
        list(translate_messages(iter(base_events()[:-1]), provider="p", model="m"))
    assert info.value.failure.code == "STREAM_CLOSED"


@pytest.mark.parametrize("stop_reason", ["end_turn", "stop_sequence"])
def test_stop_reasons_map_to_stop(stop_reason: str) -> None:
    events = [
        event({"type": "message_start", "message": {"usage": {}}}),
        event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": "ok"},
            }
        ),
        event({"type": "content_block_stop", "index": 0}),
        event(
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop_reason},
            }
        ),
        event({"type": "message_stop"}),
    ]
    chunks = list(translate_messages(iter(events), provider="p", model="m"))
    assert isinstance(chunks[-1], FinishChunk)
    assert chunks[-1].reason == Stop()


def test_empty_tool_identity_is_malformed() -> None:
    events = [
        event({"type": "message_start", "message": {"usage": {}}}),
        event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {
                    "type": "tool_use",
                    "id": "",
                    "name": "search",
                    "input": {},
                },
            }
        ),
        event({"type": "message_stop"}),
    ]
    with pytest.raises(LlmError) as info:
        list(translate_messages(iter(events), provider="p", model="m"))
    assert info.value.failure.code == "MALFORMED_RESPONSE"


def test_non_object_tool_input_is_malformed() -> None:
    events = [
        event({"type": "message_start", "message": {"usage": {}}}),
        event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {
                    "type": "tool_use",
                    "id": "call-1",
                    "name": "search",
                    "input": [],
                },
            }
        ),
        event({"type": "message_stop"}),
    ]
    with pytest.raises(LlmError) as info:
        list(translate_messages(iter(events), provider="p", model="m"))
    assert info.value.failure.code == "MALFORMED_RESPONSE"


def test_unknown_stop_reason_is_malformed() -> None:
    events = [
        event({"type": "message_start", "message": {"usage": {}}}),
        event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": "x"},
            }
        ),
        event({"type": "content_block_stop", "index": 0}),
        event({"type": "message_delta", "delta": {"stop_reason": "weird"}}),
        event({"type": "message_stop"}),
    ]
    with pytest.raises(LlmError) as info:
        list(translate_messages(iter(events), provider="p", model="m"))
    assert info.value.failure.code == "MALFORMED_RESPONSE"


def test_event_type_mismatch_is_rejected() -> None:
    payload = {"type": "message_start", "message": {"usage": {}}}
    events = [SseEvent(event="content_block_start", data=json.dumps(payload))]
    with pytest.raises(LlmError) as info:
        list(translate_messages(iter(events), provider="p", model="m"))
    assert info.value.failure.code == "MALFORMED_RESPONSE"
