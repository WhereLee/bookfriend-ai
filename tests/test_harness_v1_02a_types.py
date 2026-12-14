from __future__ import annotations

import pytest

from bookfriend.harness.llm import (
    Aborted,
    AssistantMessage,
    AttemptAccumulator,
    FinishChunk,
    GenerateOptions,
    LlmCallConfig,
    LlmFailure,
    ModelMessageSource,
    ReasoningBlock,
    Stop,
    TextBlock,
    TextDelta,
    TokenUsage,
    ToolCallBlock,
    ToolCallDelta,
    ToolSchema,
    UserMessage,
    call_config_equals,
    chunk_from_record,
    chunk_to_record,
    finish_from_record,
    finish_to_record,
)
from bookfriend.harness.llm.errors import ABORTED


def source() -> ModelMessageSource:
    return ModelMessageSource(provider="p", model="m")


def test_assistant_message_serializes_all_blocks() -> None:
    message = AssistantMessage(
        content=(
            TextBlock("answer"),
            ReasoningBlock("thinking"),
            ToolCallBlock("call-1", "search", '{"q":"x"}'),
        ),
        source=source(),
    )
    record = message.to_record()
    assert record["role"] == "assistant"
    assert record["source"] == {"kind": "model", "provider": "p", "model": "m"}
    assert [block["type"] for block in record["content"]] == [
        "text",
        "reasoning",
        "tool-call",
    ]
    assert record["content"][2]["arguments"] == '{"q":"x"}'


def test_token_usage_rejects_contradictory_counts() -> None:
    with pytest.raises(TypeError):
        TokenUsage(input_tokens=1, output_tokens=1, reasoning_tokens=2)
    with pytest.raises(TypeError):
        TokenUsage(input_tokens=1, output_tokens=1, total_tokens=1)
    usage = TokenUsage(input_tokens=1, output_tokens=2, total_tokens=3)
    assert usage.to_record() == {
        "inputTokens": 1,
        "outputTokens": 2,
        "totalTokens": 3,
    }


def test_finish_reason_round_trip() -> None:
    failure = LlmFailure("boom", "SERVER", status=500)
    reason = Aborted(failure)
    record = finish_to_record(reason)
    assert record == {
        "kind": "aborted",
        "failure": {"message": "boom", "code": "SERVER", "status": 500},
    }
    assert finish_from_record(record) == reason
    assert finish_to_record(Stop()) == {"kind": "stop"}


def test_stream_chunk_round_trip() -> None:
    chunk = FinishChunk(Stop())
    record = chunk_to_record(chunk)
    assert record == {"type": "finish", "reason": {"kind": "stop"}}
    assert chunk_from_record(record) == chunk


def test_generate_options_rejects_empty_messages() -> None:
    with pytest.raises(TypeError):
        GenerateOptions(provider="p", model="m", messages=())


def test_tool_schema_detaches_parameters() -> None:
    parameters = {"type": "object", "properties": {"q": {"type": "string"}}}
    schema = ToolSchema("search", "find", parameters)
    parameters["type"] = "changed"
    assert schema.parameters["type"] == "object"
    with pytest.raises(TypeError):
        schema.parameters["new"] = 1


def test_call_config_equals_compares_stop(  ) -> None:
    left = LlmCallConfig("p", "m", stop=("a", "b"))
    right = LlmCallConfig("p", "m", stop=("a", "b"))
    other = LlmCallConfig("p", "m", stop=("a",))
    assert call_config_equals(left, right)
    assert not call_config_equals(left, other)


def test_tool_call_delta_accepts_an_empty_name() -> None:
    delta = ToolCallDelta(index=0, id="call-1", name="", arguments_delta="")
    assert delta.name == ""


def test_user_message_rejects_reasoning() -> None:
    with pytest.raises(TypeError):
        UserMessage((ReasoningBlock("x"),))


def test_attempt_accumulator_success_and_aborted_prefix() -> None:
    success = AttemptAccumulator("a1", "p", "m", clock=lambda: 1)
    success.push(TextDelta(index=0, text="ok"))
    success.push(FinishChunk(Stop()))
    outcome = success.finish()
    assert outcome.kind == "success"
    assert outcome.message.content == (TextBlock("ok"),)

    aborted = AttemptAccumulator("a2", "p", "m", clock=lambda: 1)
    aborted.push(TextDelta(index=0, text="partial"))
    failure = LlmFailure("cancelled", ABORTED)
    aborted.push(FinishChunk(Aborted(failure)))
    outcome = aborted.finish()
    assert outcome.kind == "aborted"
    assert outcome.visible_blocks == (TextBlock("partial"),)
