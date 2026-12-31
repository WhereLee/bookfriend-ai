
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Callable, Iterator, Union

from .assembler import BlockAssembler
from .stream import AssistantStreamAccumulator, AssistantStreamRecord
from .types import (
    Aborted,
    AssistantMessage,
    ContentBlock,
    Error,
    FinishReason,
    LlmFailure,
    ModelMessageSource,
    ReplayEnvelope,
    StreamChunk,
    TokenUsage,
)


@dataclass(frozen=True)
class AttemptStart:
    attempt_id: str
    provider: str
    model: str
    type: str = "attempt-start"


@dataclass(frozen=True)
class AttemptChunk:
    attempt_id: str
    index: int
    time: int
    chunk: StreamChunk
    type: str = "attempt-chunk"


@dataclass(frozen=True)
class SuccessOutcome:
    message: AssistantMessage
    usage: TokenUsage | None
    finish: FinishReason
    stream: tuple[AssistantStreamRecord, ...]
    replay_state: ReplayEnvelope | None = None
    provider_request_id: str | None = None
    kind: str = "success"


@dataclass(frozen=True)
class FailureOutcome:
    failure: LlmFailure
    usage: TokenUsage | None
    stream: tuple[AssistantStreamRecord, ...]
    kind: str = "failure"


@dataclass(frozen=True)
class AbortedOutcome:
    failure: LlmFailure
    visible_blocks: tuple[ContentBlock, ...]
    usage: TokenUsage | None
    stream: tuple[AssistantStreamRecord, ...]
    replay_state: ReplayEnvelope | None = None
    kind: str = "aborted"


AttemptOutcome = Union[SuccessOutcome, FailureOutcome, AbortedOutcome]


@dataclass(frozen=True)
class AttemptEnd:
    attempt_id: str
    index: int
    outcome: AttemptOutcome
    type: str = "attempt-end"


@dataclass(frozen=True)
class AttemptRun:
    provider: str
    model: str
    stream: Iterator[StreamChunk]


CallFrame = Union[AttemptStart, AttemptChunk, AttemptEnd]

Clock = Callable[[], int]


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


class AttemptAccumulator:

    def __init__(
        self,
        attempt_id: str,
        provider: str,
        model: str,
        *,
        clock: Clock | None = None,
    ):
        if not attempt_id:
            raise ValueError("attempt_id must not be empty")
        if not provider:
            raise ValueError("provider must not be empty")
        if not model:
            raise ValueError("model must not be empty")
        self.attempt_id = attempt_id
        self.provider = provider
        self.model = model
        self._stream = AssistantStreamAccumulator()
        self._assembler = BlockAssembler()
        self._clock = clock or _now_ms
        self._index = 0
        self._ended = False

    @property
    def ended(self) -> bool:
        return self._ended

    @property
    def index(self) -> int:
        return self._index

    def push(self, chunk: StreamChunk, time_ms: int | None = None) -> AttemptChunk:
        if self._ended:
            raise RuntimeError("attempt is already settled")
        timed = self._stream.push(self._clock() if time_ms is None else time_ms, chunk)
        self._assembler.push(timed.chunk)
        frame = AttemptChunk(
            attempt_id=self.attempt_id,
            index=self._index,
            time=timed.time,
            chunk=timed.chunk,
        )
        self._index += 1
        return frame

    def finish(self) -> AttemptOutcome:
        if self._ended:
            raise RuntimeError("attempt is already settled")
        self._ended = True
        reason = self._assembler.finish
        usage = self._assembler.usage
        stream = self._stream.snapshot()
        if isinstance(reason, Aborted):
            return AbortedOutcome(
                failure=reason.failure,
                visible_blocks=self._assembler.interrupted_blocks(),
                usage=usage,
                stream=stream,
                replay_state=self._assembler.replay_state,
            )
        if isinstance(reason, Error):
            return FailureOutcome(
                failure=reason.failure,
                usage=usage,
                stream=stream,
            )
        replay = self._assembler.replay_state
        return SuccessOutcome(
            message=self._assembler.message(
                ModelMessageSource(
                    provider=self.provider,
                    model=self.model,
                    replay_state=(
                        None if replay is None else replay.to_record()
                    ),
                )
            ),
            usage=usage,
            finish=reason,
            stream=stream,
            replay_state=replay,
            provider_request_id=self._assembler.request_id,
        )

    def finish_failure(self, failure: LlmFailure) -> FailureOutcome:
        if self._ended:
            raise RuntimeError("attempt is already settled")
        self._ended = True
        return FailureOutcome(
            failure=failure,
            usage=self._assembler.usage,
            stream=self._stream.snapshot(),
        )

    def finish_aborted(self, failure: LlmFailure) -> AbortedOutcome:
        if self._ended:
            raise RuntimeError("attempt is already settled")
        self._ended = True
        return AbortedOutcome(
            failure=failure,
            visible_blocks=self._assembler.interrupted_blocks(),
            usage=self._assembler.usage,
            stream=self._stream.snapshot(),
            replay_state=self._assembler.replay_state,
        )

    def end(self, outcome: AttemptOutcome) -> AttemptEnd:
        return AttemptEnd(
            attempt_id=self.attempt_id,
            index=self._index,
            outcome=outcome,
        )


def new_attempt_id() -> str:
    return uuid.uuid4().hex


__all__ = [
    "AbortedOutcome",
    "AttemptAccumulator",
    "AttemptChunk",
    "AttemptEnd",
    "AttemptOutcome",
    "AttemptRun",
    "AttemptStart",
    "CallFrame",
    "FailureOutcome",
    "SuccessOutcome",
    "new_attempt_id",
]
