
from __future__ import annotations

from typing import Any, Callable

from ..llm.assembler import BlockAssembler
from ..llm.stream import AssistantStreamAccumulator, expand_assistant_stream
from ..llm.types import (
    ContentBlock,
    FinishReason,
    ReasoningDelta,
    StreamChunk,
    TextDelta,
    TokenUsage,
    chunk_to_record,
)


class AssistantStreamAttempt:

    def __init__(
        self,
        session_id: str,
        attempt_id: str,
        provider: str,
        model: str,
        next_revision: Callable[[], int],
        turn: int,
        step: int,
        emit_frame: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.session_id = session_id
        self.attempt_id = attempt_id
        self.provider = provider
        self.model = model
        self.turn = turn
        self.step = step
        self._next_revision = next_revision
        self._emit_frame = emit_frame
        self._stream = AssistantStreamAccumulator()
        self._assembler = BlockAssembler()
        self._index = 0
        self.started = False
        self.terminal = False

    @property
    def stream(self) -> tuple[dict[str, Any], ...]:

        records: list[dict[str, Any]] = []
        for timed in expand_assistant_stream(self._stream.snapshot()):
            if isinstance(timed.chunk, TextDelta):
                records.append(
                    {"kind": "text", "text": timed.chunk.text, "time": timed.time}
                )
            elif isinstance(timed.chunk, ReasoningDelta):
                records.append(
                    {
                        "kind": "reasoning",
                        "text": timed.chunk.text,
                        "time": timed.time,
                    }
                )
        return tuple(records)

    @property
    def blocks(self) -> tuple[ContentBlock, ...]:
        return self._assembler.blocks()

    @property
    def interrupted_blocks(self) -> tuple[ContentBlock, ...]:
        return self._assembler.interrupted_blocks()

    @property
    def usage(self) -> TokenUsage | None:
        return self._assembler.usage

    @property
    def finish(self) -> FinishReason:
        return self._assembler.finish

    def start(self) -> None:
        if self.started:
            raise RuntimeError("assistant attempt already started")
        self.started = True

    def push(self, chunk: StreamChunk, time_ms: int | None = None) -> None:
        if self.terminal:
            raise RuntimeError("assistant attempt is already settled")
        timed = self._stream.push(
            time_ms if time_ms is not None else _now_ms(), chunk
        )
        self._assembler.push(timed.chunk)
        if self._emit_frame is not None:
            self._emit_frame(
                {
                    "attemptId": self.attempt_id,
                    "revision": self._next_revision(),
                    "index": self._index,
                    "time": timed.time,
                    "chunk": chunk_to_record(timed.chunk),
                }
            )
        self._index += 1

    def settle(self, event_type: str, append: Callable[[], int]) -> int:

        try:
            seq = append()
        except Exception:
            self.abandon()
            raise
        self.terminal = True
        if self._emit_frame is not None:
            self._emit_frame(
                {
                    "attemptId": self.attempt_id,
                    "revision": self._next_revision(),
                    "index": self._index,
                    "outcome": {
                        "kind": "committed",
                        "eventType": event_type,
                        "seq": seq,
                    },
                }
            )
        return seq

    def abandon(self) -> None:
        if self.terminal:
            return
        self.terminal = True
        if self._emit_frame is not None:
            self._emit_frame(
                {
                    "attemptId": self.attempt_id,
                    "revision": self._next_revision(),
                    "index": self._index,
                    "outcome": {"kind": "abandoned"},
                }
            )


def _now_ms() -> int:
    import time

    return int(time.time() * 1000)


__all__ = ["AssistantStreamAttempt"]
