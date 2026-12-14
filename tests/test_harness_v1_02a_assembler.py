from __future__ import annotations

import pytest

from bookfriend.harness.llm import (
    BlockAssembler,
    BlockEnd,
    BlockStart,
    Error,
    FinishChunk,
    LlmError,
    LlmFailure,
    MaxTokens,
    ModelMessageSource,
    ReasoningBlock,
    ReasoningDelta,
    ReplayEnvelope,
    Stop,
    TextBlock,
    TextDelta,
    TokenUsage,
    ToolCallBlock,
    ToolCallDelta,
    ToolCalls,
    UsageChunk,
)


def source() -> ModelMessageSource:
    return ModelMessageSource(provider="p", model="m")


def test_assembles_interleaved_blocks_in_first_seen_order() -> None:
    assembler = BlockAssembler()
    assembler.push(BlockStart(index=0, block_type="text"))
    assembler.push(TextDelta(index=0, text="答"))
    assembler.push(BlockStart(index=1, block_type="reasoning"))
    assembler.push(ReasoningDelta(index=1, text="想"))
    assembler.push(BlockStart(index=2, block_type="tool-call"))
    assembler.push(
        ToolCallDelta(
            index=2,
            id="call-1",
            name="search",
            arguments_delta='{"q":',
        )
    )
    assembler.push(TextDelta(index=0, text="案"))
    assembler.push(ToolCallDelta(index=2, id="call-1", name=None, arguments_delta='"x"}'))
    assembler.push(BlockEnd(index=2, block=ToolCallBlock("call-1", "search", '{"q":"x"}')))
    assembler.push(BlockEnd(index=0, block=TextBlock("答案")))
    assembler.push(BlockEnd(index=1, block=ReasoningBlock("想")))
    assembler.push(UsageChunk(TokenUsage(1, 2, total_tokens=3)))
    assembler.push(FinishChunk(ToolCalls()))

    assert assembler.blocks() == (
        TextBlock("答案"),
        ReasoningBlock("想"),
        ToolCallBlock("call-1", "search", '{"q":"x"}'),
    )
    assert assembler.usage == TokenUsage(1, 2, total_tokens=3)
    assert assembler.finish == ToolCalls()
    message = assembler.message(source())
    assert message.content == assembler.blocks()


def test_delta_only_stream_assembles() -> None:
    assembler = BlockAssembler()
    assembler.push(TextDelta(index=0, text="a"))
    assembler.push(TextDelta(index=0, text="b"))
    assembler.push(FinishChunk(Stop()))
    assert assembler.blocks() == (TextBlock("ab"),)


def test_max_tokens_drops_tool_calls_and_replay_entries() -> None:
    assembler = BlockAssembler()
    assembler.push(TextDelta(index=0, text="partial"))
    assembler.push(
        ToolCallDelta(index=1, id="call-1", name="search", arguments_delta="{")
    )
    assembler.push(
        FinishChunk(
            MaxTokens(),
            ReplayEnvelope(response={"id": "r"}, blocks=({"a": 1}, {"b": 2})),
        )
    )
    assert assembler.blocks() == (TextBlock("partial"),)
    assert assembler.replay_state == ReplayEnvelope(
        response={"id": "r"}, blocks=({"a": 1},)
    )


def test_max_tokens_can_drop_a_nameless_truncated_tool_call() -> None:
    assembler = BlockAssembler()
    assembler.push(TextDelta(index=0, text="partial"))
    assembler.push(
        ToolCallDelta(index=1, id="call-1", name=None, arguments_delta="{")
    )
    assembler.push(FinishChunk(MaxTokens()))
    assert assembler.blocks() == (TextBlock("partial"),)


def test_interrupted_prefix_excludes_tool_calls_and_whitespace() -> None:
    assembler = BlockAssembler()
    assembler.push(TextDelta(index=0, text="可见"))
    assembler.push(ReasoningDelta(index=1, text="  "))
    assembler.push(
        ToolCallDelta(index=2, id="call-1", name="search", arguments_delta="{}")
    )
    assert assembler.interrupted_blocks() == (TextBlock("可见"),)


def test_usage_last_wins_and_finish_defaults_to_stop() -> None:
    assembler = BlockAssembler()
    assembler.push(UsageChunk(TokenUsage(1, 1)))
    assembler.push(UsageChunk(TokenUsage(2, 2)))
    assert assembler.usage == TokenUsage(2, 2)
    assert assembler.finish == Stop()


def test_chunk_after_finish_is_rejected() -> None:
    assembler = BlockAssembler()
    assembler.push(FinishChunk(Stop()))
    with pytest.raises(LlmError):
        assembler.push(TextDelta(index=0, text="late"))


def test_replay_state_dropped_when_block_count_mismatches() -> None:
    assembler = BlockAssembler()
    assembler.push(TextDelta(index=0, text="a"))
    assembler.push(
        FinishChunk(
            Stop(),
            ReplayEnvelope(response={}, blocks=({"x": 1}, {"y": 2})),
        )
    )
    assert assembler.replay_state is None


def test_error_finish_carries_failure() -> None:
    failure = LlmFailure("boom", "SERVER")
    assembler = BlockAssembler()
    assembler.push(TextDelta(index=0, text="部分"))
    assembler.push(FinishChunk(Error(failure)))
    assert assembler.finish == Error(failure)
    assert assembler.interrupted_blocks() == (TextBlock("部分"),)
