
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping, Union

from .assembler import BlockAssembler
from .errors import MALFORMED_RESPONSE, LlmError
from .types import (
    BlockEnd,
    ContentBlock,
    ReasoningDelta,
    StreamChunk,
    TextDelta,
    ToolCallDelta,
    chunk_from_record,
    chunk_to_record,
)


def _safe_int(value: int, label: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an integer")
    if value < minimum:
        raise TypeError(f"{label} must be >= {minimum}")
    return value


def _safe_gap(previous: int, current: int) -> int | None:
    gap = current - previous
    if isinstance(gap, bool) or not isinstance(gap, int) or gap < 0:
        return None
    return gap


@dataclass(frozen=True)
class TimedStreamChunk:
    time: int
    chunk: StreamChunk

    def __post_init__(self) -> None:
        _safe_int(self.time, "time")


@dataclass(frozen=True)
class TextChunks:
    time0: int
    index: int
    dt: tuple[int, ...]
    texts: tuple[str, ...]
    type: str = "text-chunks"

    def __post_init__(self) -> None:
        _validate_run(self.time0, self.index, self.dt, self.texts, "text-chunks")


@dataclass(frozen=True)
class ReasoningChunks:
    time0: int
    index: int
    dt: tuple[int, ...]
    texts: tuple[str, ...]
    type: str = "reasoning-chunks"

    def __post_init__(self) -> None:
        _validate_run(self.time0, self.index, self.dt, self.texts, "reasoning-chunks")


@dataclass(frozen=True)
class ToolCallChunks:
    time0: int
    index: int
    dt: tuple[int, ...]
    id: str
    args: tuple[str, ...]
    name: str | None = None
    type: str = "tool-call-chunks"

    def __post_init__(self) -> None:
        _validate_run(self.time0, self.index, self.dt, self.args, "tool-call-chunks")
        if not self.id:
            raise TypeError("tool-call-chunks id must not be empty")
        if self.name is not None and not self.name:
            raise TypeError("tool-call-chunks name must not be empty")


@dataclass(frozen=True)
class RawChunk:
    time: int
    chunk: StreamChunk
    type: str = "chunk"

    def __post_init__(self) -> None:
        _safe_int(self.time, "time")


AssistantStreamRecord = Union[TextChunks, ReasoningChunks, ToolCallChunks, RawChunk]


def assistant_stream_record_to_record(record: AssistantStreamRecord) -> dict[str, object]:
    if isinstance(record, TextChunks):
        return {
            "type": "text-chunks",
            "time0": record.time0,
            "index": record.index,
            "dt": list(record.dt),
            "texts": list(record.texts),
        }
    if isinstance(record, ReasoningChunks):
        return {
            "type": "reasoning-chunks",
            "time0": record.time0,
            "index": record.index,
            "dt": list(record.dt),
            "texts": list(record.texts),
        }
    if isinstance(record, ToolCallChunks):
        result: dict[str, object] = {
            "type": "tool-call-chunks",
            "time0": record.time0,
            "index": record.index,
            "dt": list(record.dt),
            "id": record.id,
            "args": list(record.args),
        }
        if record.name is not None:
            result["name"] = record.name
        return result
    return {
        "type": "chunk",
        "time": record.time,
        "chunk": chunk_to_record(record.chunk),
    }


def assistant_stream_record_from_record(
    record: Mapping[str, object],
) -> AssistantStreamRecord:
    kind = record.get("type")
    if kind == "text-chunks":
        return TextChunks(
            time0=record["time0"],
            index=record["index"],
            dt=tuple(record["dt"]),
            texts=tuple(record["texts"]),
        )
    if kind == "reasoning-chunks":
        return ReasoningChunks(
            time0=record["time0"],
            index=record["index"],
            dt=tuple(record["dt"]),
            texts=tuple(record["texts"]),
        )
    if kind == "tool-call-chunks":
        return ToolCallChunks(
            time0=record["time0"],
            index=record["index"],
            dt=tuple(record["dt"]),
            id=str(record["id"]),
            args=tuple(record["args"]),
            name=record.get("name") if isinstance(record.get("name"), str) else None,
        )
    if kind == "chunk":
        return RawChunk(
            time=record["time"],
            chunk=chunk_from_record(record["chunk"]),
        )
    raise TypeError(f"unsupported assistant stream record: {kind!r}")


def _validate_run(
    time0: int,
    index: int,
    dt: tuple[int, ...],
    members: tuple[str, ...],
    label: str,
) -> None:
    _safe_int(time0, f"{label} time0")
    _safe_int(index, f"{label} index")
    if not members:
        raise TypeError(f"{label} members must not be empty")
    if len(dt) != len(members) - 1:
        raise TypeError(f"{label} dt length must be one less than its members")
    for gap in dt:
        _safe_int(gap, f"{label} dt")


class _MutableRun:
    __slots__ = ("kind", "time0", "index", "dt", "members", "last_time", "id", "name")

    def __init__(
        self,
        kind: str,
        time0: int,
        index: int,
        *,
        id: str | None = None,
        name: str | None = None,
    ):
        self.kind = kind
        self.time0 = time0
        self.index = index
        self.dt: list[int] = []
        self.members: list[str] = []
        self.last_time = time0
        self.id = id
        self.name = name


class AssistantStreamAccumulator:

    def __init__(self) -> None:
        self._records: list[_MutableRun | RawChunk] = []

    def push(self, time_ms: int, chunk: StreamChunk) -> TimedStreamChunk:
        _safe_int(time_ms, "time")
        if isinstance(chunk, TextDelta | ReasoningDelta):
            kind = "text" if isinstance(chunk, TextDelta) else "reasoning"
            previous = self._records[-1] if self._records else None
            gap = (
                _safe_gap(previous.last_time, time_ms)
                if isinstance(previous, _MutableRun)
                and previous.kind == kind
                and previous.index == chunk.index
                else None
            )
            if gap is not None:
                previous.dt.append(gap)
                previous.members.append(chunk.text)
                previous.last_time = time_ms
            else:
                run = _MutableRun(kind, time_ms, chunk.index)
                run.members.append(chunk.text)
                self._records.append(run)
            return TimedStreamChunk(time_ms, chunk)
        if isinstance(chunk, ToolCallDelta):
            if chunk.id == "" or chunk.name == "":
                self._records.append(RawChunk(time=time_ms, chunk=chunk))
                return TimedStreamChunk(time_ms, chunk)
            previous = self._records[-1] if self._records else None
            same_name = (
                isinstance(previous, _MutableRun)
                and previous.kind == "tool-call"
                and previous.name == chunk.name
            )
            gap = (
                _safe_gap(previous.last_time, time_ms)
                if isinstance(previous, _MutableRun)
                and previous.kind == "tool-call"
                and previous.index == chunk.index
                and previous.id == chunk.id
                and same_name
                else None
            )
            if gap is not None:
                previous.dt.append(gap)
                previous.members.append(chunk.arguments_delta)
                previous.last_time = time_ms
            else:
                run = _MutableRun(
                    "tool-call",
                    time_ms,
                    chunk.index,
                    id=chunk.id,
                    name=chunk.name,
                )
                run.members.append(chunk.arguments_delta)
                self._records.append(run)
            return TimedStreamChunk(time_ms, chunk)
        self._records.append(RawChunk(time=time_ms, chunk=chunk))
        return TimedStreamChunk(time_ms, chunk)

    def snapshot(self) -> tuple[AssistantStreamRecord, ...]:
        records: list[AssistantStreamRecord] = []
        for record in self._records:
            if isinstance(record, RawChunk):
                records.append(record)
            elif record.kind == "text":
                records.append(
                    TextChunks(
                        time0=record.time0,
                        index=record.index,
                        dt=tuple(record.dt),
                        texts=tuple(record.members),
                    )
                )
            elif record.kind == "reasoning":
                records.append(
                    ReasoningChunks(
                        time0=record.time0,
                        index=record.index,
                        dt=tuple(record.dt),
                        texts=tuple(record.members),
                    )
                )
            else:
                records.append(
                    ToolCallChunks(
                        time0=record.time0,
                        index=record.index,
                        dt=tuple(record.dt),
                        id=record.id or "",
                        args=tuple(record.members),
                        name=record.name,
                    )
                )
        return tuple(records)


def expand_assistant_stream(
    records: Iterable[AssistantStreamRecord],
) -> tuple[TimedStreamChunk, ...]:
    chunks: list[TimedStreamChunk] = []
    for record in records:
        if isinstance(record, RawChunk):
            chunks.append(TimedStreamChunk(record.time, record.chunk))
            continue
        if isinstance(record, TextChunks):
            kind = "text"
        elif isinstance(record, ReasoningChunks):
            kind = "reasoning"
        elif isinstance(record, ToolCallChunks):
            kind = "tool-call"
        else:
            raise TypeError(f"unsupported stream record: {record!r}")
        time = record.time0
        for index, member in enumerate(record.texts if kind != "tool-call" else record.args):
            if index > 0:
                time += record.dt[index - 1]
            if kind == "text":
                chunk: StreamChunk = TextDelta(index=record.index, text=member)
            elif kind == "reasoning":
                chunk = ReasoningDelta(index=record.index, text=member)
            else:
                assert isinstance(record, ToolCallChunks)
                chunk = ToolCallDelta(
                    index=record.index,
                    id=record.id,
                    name=record.name,
                    arguments_delta=member,
                )
            chunks.append(TimedStreamChunk(time, chunk))
    return tuple(chunks)


def last_chunk(
    records: Iterable[AssistantStreamRecord],
    chunk_type: str,
) -> StreamChunk | None:
    result: StreamChunk | None = None
    for record in records:
        if isinstance(record, RawChunk) and record.chunk.type == chunk_type:
            result = record.chunk
    return result


def join_text(records: Iterable[AssistantStreamRecord]) -> str:
    parts: list[str] = []
    for record in records:
        if isinstance(record, TextChunks):
            parts.extend(record.texts)
        elif isinstance(record, RawChunk) and isinstance(record.chunk, TextDelta):
            parts.append(record.chunk.text)
    return "".join(parts)


def first_token_time(records: Iterable[AssistantStreamRecord]) -> int | None:
    for record in records:
        if isinstance(record, RawChunk):
            if isinstance(record.chunk, TextDelta | ReasoningDelta) and record.chunk.text != "":
                return record.time
            if isinstance(record.chunk, ToolCallDelta) and (
                record.chunk.arguments_delta != "" or record.chunk.name is not None
            ):
                return record.time
            continue
        if isinstance(record, ToolCallChunks):
            if record.name is not None:
                return record.time0
            for index, member in enumerate(record.args):
                if member != "":
                    return record.time0 + sum(record.dt[:index])
            continue
        for index, member in enumerate(record.texts):
            if member != "":
                return record.time0 + sum(record.dt[:index])
    return None


def has_visible_content(records: Iterable[AssistantStreamRecord]) -> bool:
    for record in records:
        if isinstance(record, RawChunk):
            chunk = record.chunk
            if isinstance(chunk, TextDelta | ReasoningDelta) and chunk.text.strip() != "":
                return True
            if isinstance(chunk, BlockEnd):
                block: ContentBlock = chunk.block
                if block.type == "text" and block.text.strip() != "":
                    return True
                if block.type == "reasoning" and block.text.strip() != "":
                    return True
            continue
        if isinstance(record, ToolCallChunks):
            continue
        if any(member.strip() != "" for member in record.texts):
            return True
    return False


def assemble_stream(
    records: Iterable[AssistantStreamRecord],
    assembler: BlockAssembler | None = None,
) -> BlockAssembler:
    target = assembler or BlockAssembler()
    for timed in expand_assistant_stream(records):
        target.push(timed.chunk)
    return target


def validate_stream_record(record: AssistantStreamRecord) -> None:

    if not isinstance(record, TextChunks | ReasoningChunks | ToolCallChunks | RawChunk):
        raise LlmError.create(
            "assistant stream record has an unsupported shape",
            MALFORMED_RESPONSE,
        )


__all__ = [
    "AssistantStreamAccumulator",
    "AssistantStreamRecord",
    "RawChunk",
    "ReasoningChunks",
    "TextChunks",
    "TimedStreamChunk",
    "ToolCallChunks",
    "assemble_stream",
    "expand_assistant_stream",
    "first_token_time",
    "has_visible_content",
    "join_text",
    "last_chunk",
    "validate_stream_record",
]
