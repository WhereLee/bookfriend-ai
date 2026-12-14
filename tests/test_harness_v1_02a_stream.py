from __future__ import annotations

from bookfriend.harness.llm import (
    AssistantStreamAccumulator,
    BlockEnd,
    RawChunk,
    TextChunks,
    assistant_stream_record_from_record,
    assistant_stream_record_to_record,
    TextDelta,
    ToolCallChunks,
    ToolCallDelta,
    assemble_stream,
    expand_assistant_stream,
    first_token_time,
    has_visible_content,
    join_text,
)
from bookfriend.harness.llm.stream import last_chunk
from bookfriend.harness.llm.types import Stop, TextBlock, UsageChunk, TokenUsage, FinishChunk


def test_text_runs_preserve_delta_boundaries() -> None:
    accumulator = AssistantStreamAccumulator()
    accumulator.push(100, TextDelta(index=0, text="a"))
    accumulator.push(120, TextDelta(index=0, text="b"))
    accumulator.push(150, TextDelta(index=1, text="c"))
    records = accumulator.snapshot()
    assert records[0] == TextChunks(time0=100, index=0, dt=(20,), texts=("a", "b"))
    assert records[1] == TextChunks(time0=150, index=1, dt=(), texts=("c",))
    expanded = expand_assistant_stream(records)
    assert [item.time for item in expanded] == [100, 120, 150]
    assert join_text(records) == "abc"
    assert first_token_time(records) == 100
    assert has_visible_content(records)


def test_tool_call_run_requires_matching_id_name_and_gap() -> None:
    accumulator = AssistantStreamAccumulator()
    accumulator.push(1, ToolCallDelta(0, "call-1", "search", "{"))
    accumulator.push(2, ToolCallDelta(0, "call-1", "search", '"q":'))
    accumulator.push(5, ToolCallDelta(0, "call-1", "other", "}"))
    records = accumulator.snapshot()
    assert isinstance(records[0], ToolCallChunks)
    assert records[0].args == ("{", '"q":')
    assert records[1].args == ("}",)


def test_reasoning_run_and_visible_content() -> None:
    accumulator = AssistantStreamAccumulator()
    accumulator.push(1, TextDelta(0, "  "))
    assert not has_visible_content(accumulator.snapshot())
    accumulator.push(2, TextDelta(0, "answer"))
    assert has_visible_content(accumulator.snapshot())


def test_last_chunk_reads_usage_and_finish() -> None:
    usage = UsageChunk(usage=TokenUsage(1, 2))
    finish = FinishChunk(Stop())
    accumulator = AssistantStreamAccumulator()
    accumulator.push(1, usage)
    accumulator.push(2, finish)
    records = accumulator.snapshot()
    assert last_chunk(records, "usage") == usage
    assert last_chunk(records, "finish") == finish


def test_assemble_stream_uses_compact_runs() -> None:
    accumulator = AssistantStreamAccumulator()
    accumulator.push(1, TextDelta(0, "a"))
    accumulator.push(2, TextDelta(0, "b"))
    records = accumulator.snapshot()
    assembler = assemble_stream(records)
    assert assembler.blocks() == (TextBlock("ab"),)


def test_block_end_is_raw_and_preserved() -> None:
    accumulator = AssistantStreamAccumulator()
    end = BlockEnd(index=0, block=TextBlock("done"))
    accumulator.push(4, end)
    assert accumulator.snapshot()[0].chunk == end


def test_stream_record_round_trip() -> None:
    records = (
        TextChunks(time0=1, index=0, dt=(1,), texts=("a", "b")),
        ToolCallChunks(
            time0=2,
            index=1,
            dt=(1,),
            id="call-1",
            args=("{", "}"),
            name="search",
        ),
        RawChunk(time=4, chunk=BlockEnd(index=0, block=TextBlock("a"))),
    )
    for record in records:
        assert assistant_stream_record_from_record(
            assistant_stream_record_to_record(record)
        ) == record
