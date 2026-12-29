
from __future__ import annotations

import json
import logging
import random as random_module
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Generator, Iterator

from .attempts import (
    AbortedOutcome,
    AttemptAccumulator,
    AttemptChunk,
    AttemptOutcome,
    AttemptRun,
    AttemptStart,
    CallFrame,
    FailureOutcome,
    SuccessOutcome,
    new_attempt_id,
)
from .cancel import CancelToken
from .errors import (
    ABORTED,
    DEFAULT_RETRYABLE_CODES,
    LlmError,
    TIMEOUT,
    normalize_failure,
)
from .types import (
    BlockEnd,
    LlmFailure,
    ReasoningDelta,
    StreamChunk,
    TextDelta,
    ToolCallDelta,
)
from ..standards import (
    LLM_DEFAULT_MAX_RETRIES,
    LLM_RETRY_INITIAL_DELAY_MS,
    LLM_RETRY_JITTER_RATIO,
    LLM_RETRY_MAX_DELAY_MS,
    LLM_RETRY_MAX_EXPONENT,
    LLM_TIMEOUT_RETRIES,
)

MAX_EXPONENT = LLM_RETRY_MAX_EXPONENT
log = logging.getLogger(__name__)


def chunk_has_content(chunk: StreamChunk) -> bool:
    if isinstance(chunk, TextDelta | ReasoningDelta):
        return chunk.text != ""
    if isinstance(chunk, ToolCallDelta):
        return True
    if isinstance(chunk, BlockEnd):
        block = chunk.block
        if block.type == "text" or block.type == "reasoning":
            return block.text.strip() != ""
        if block.type == "tool-call":
            return True
    return False


@dataclass(frozen=True)
class RetryPolicy:
    mode: str = "normal"
    max_retries: int = LLM_DEFAULT_MAX_RETRIES
    retryable_codes: frozenset[str] = field(
        default_factory=lambda: frozenset(DEFAULT_RETRYABLE_CODES)
    )
    initial_delay_ms: int = LLM_RETRY_INITIAL_DELAY_MS
    max_delay_ms: int = LLM_RETRY_MAX_DELAY_MS
    jitter_ratio: float = LLM_RETRY_JITTER_RATIO
    timeout_max_retries: int = LLM_TIMEOUT_RETRIES

    def __post_init__(self) -> None:
        if self.mode not in {"normal", "always"}:
            raise ValueError("retry mode must be normal or always")
        if isinstance(self.max_retries, bool) or not isinstance(
            self.max_retries, int
        ):
            raise TypeError("max_retries must be an integer")
        if self.max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        if (
            isinstance(self.timeout_max_retries, bool)
            or not isinstance(self.timeout_max_retries, int)
        ):
            raise TypeError("timeout_max_retries must be an integer")
        if self.timeout_max_retries < 0:
            raise ValueError("timeout_max_retries must be non-negative")
        codes = frozenset(str(code) for code in self.retryable_codes)
        if any(not code for code in codes):
            raise ValueError("retryable_codes must not contain empty strings")
        if self.mode == "normal" and not codes:
            raise ValueError("normal retry policy needs retryable codes")
        object.__setattr__(self, "retryable_codes", codes)
        if (
            isinstance(self.initial_delay_ms, bool)
            or not isinstance(self.initial_delay_ms, int)
            or self.initial_delay_ms <= 0
        ):
            raise ValueError("initial_delay_ms must be a positive integer")
        if (
            isinstance(self.max_delay_ms, bool)
            or not isinstance(self.max_delay_ms, int)
            or self.max_delay_ms <= 0
        ):
            raise ValueError("max_delay_ms must be a positive integer")
        if self.initial_delay_ms > self.max_delay_ms:
            raise ValueError("initial_delay_ms must not exceed max_delay_ms")
        if not isinstance(self.jitter_ratio, (int, float)) or isinstance(
            self.jitter_ratio, bool
        ):
            raise TypeError("jitter_ratio must be a number")
        if not 0 <= float(self.jitter_ratio) <= 1:
            raise ValueError("jitter_ratio must be between 0 and 1")

    def policy_key(self) -> str:
        if self.mode == "always":
            payload = [
                self.mode,
                self.initial_delay_ms,
                self.max_delay_ms,
                self.jitter_ratio,
            ]
        else:
            payload = [
                self.mode,
                self.max_retries,
                self.timeout_max_retries,
                sorted(self.retryable_codes),
                self.initial_delay_ms,
                self.max_delay_ms,
                self.jitter_ratio,
            ]
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


@dataclass(frozen=True)
class RetryState:
    retry: int = 0
    retry_id: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.retry, bool) or not isinstance(self.retry, int):
            raise TypeError("retry must be an integer")
        if self.retry < 0:
            raise ValueError("retry must be non-negative")
        if self.retry_id is not None and not self.retry_id:
            raise ValueError("retry_id must not be empty")


@dataclass(frozen=True)
class RetrySchedule:
    retry_id: str
    provider: str
    policy_key: str
    retry: int
    max_retries: int | None
    delay_ms: int
    failure: LlmFailure
    type: str = "retry-schedule"


@dataclass(frozen=True)
class RetryStarted:
    retry_id: str
    retry: int
    type: str = "retry-started"


def local_delay(
    policy: RetryPolicy,
    retry: int,
    random: Callable[[], float] | None = None,
) -> int:
    sample = random_module.random if random is None else random
    exponent = min(max(retry - 1, 0), MAX_EXPONENT)
    exponential = min(
        policy.initial_delay_ms * (2**exponent),
        policy.max_delay_ms,
    )
    jitter = 1 - policy.jitter_ratio + 2 * policy.jitter_ratio * sample()
    return min(int(exponential * jitter), policy.max_delay_ms)


class RetryExecutor:

    def stream(
        self,
        attempt_factory: Callable[[RetryState], AttemptRun],
        policy: RetryPolicy,
        state: RetryState,
        cancel: CancelToken,
        on_scheduled: Callable[[RetrySchedule], None] | None = None,
        on_started: Callable[[RetryStarted], None] | None = None,
        random: Callable[[], float] | None = None,
        clock: Callable[[], int] | None = None,
        *,
        provider: str,
        model: str,
    ) -> Iterator[CallFrame]:
        if not isinstance(policy, RetryPolicy):
            raise TypeError("policy must be a RetryPolicy")
        if not isinstance(state, RetryState):
            raise TypeError("state must be a RetryState")
        if not provider or not model:
            raise ValueError("provider and model must not be empty")
        current = state
        content_seen = False
        while True:
            if cancel.cancelled:
                return
            attempt = self._attempt(
                provider,
                model,
                attempt_factory,
                current,
                cancel,
                clock,
            )
            outcome: AttemptOutcome | None = None
            try:
                while True:
                    try:
                        frame = next(attempt)
                    except StopIteration as stop:
                        outcome = stop.value
                        break
                    if isinstance(frame, AttemptChunk) and chunk_has_content(
                        frame.chunk
                    ):
                        content_seen = True
                    yield frame
            finally:
                close = getattr(attempt, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception as exc:
                        log.warning("retry attempt stream close failed: %s", type(exc).__name__, exc_info=True)
            if outcome is None:
                return
            if isinstance(outcome, SuccessOutcome | AbortedOutcome):
                return
            assert isinstance(outcome, FailureOutcome)
            failure = outcome.failure
            if failure.code == ABORTED:
                return
            if cancel.cancelled:
                return
            effective_max = self._retry_allowance(
                policy,
                current,
                failure,
                content_seen=content_seen,
                provider=provider,
                model=model,
            )
            if effective_max is None:
                return
            retry = current.retry + 1
            retry_id = current.retry_id or uuid.uuid4().hex
            delay_ms = self._delay_ms(policy, failure, retry, random)
            if delay_ms is None:
                log.warning(
                    "LLM provider retry-after exceeds policy cap provider=%s model=%s code=%s request_id=%s retry_after_ms=%s",
                    provider, model, failure.code, failure.request_id,
                    failure.provider_retry_after_ms,
                )
                return
            schedule = RetrySchedule(
                retry_id=retry_id,
                provider=provider,
                policy_key=policy.policy_key(),
                retry=retry,
                max_retries=None if policy.mode == "always" else effective_max,
                delay_ms=delay_ms,
                failure=failure,
            )
            if on_scheduled is not None:
                on_scheduled(schedule)
            log.warning(
                "LLM retry scheduled provider=%s model=%s retry=%s/%s delay_ms=%s code=%s status=%s request_id=%s: %s",
                provider, model, retry,
                "inf" if schedule.max_retries is None else schedule.max_retries,
                delay_ms, failure.code, failure.status, failure.request_id,
                failure.message[:300],
            )
            yield schedule
            if cancel.wait(delay_ms / 1000):
                return
            started = RetryStarted(retry_id=retry_id, retry=retry)
            if on_started is not None:
                on_started(started)
            yield started
            current = RetryState(retry=retry, retry_id=retry_id)

    def _retry_allowance(
        self,
        policy: RetryPolicy,
        current: RetryState,
        failure: Any,
        *,
        content_seen: bool,
        provider: str,
        model: str,
    ) -> int | None:
        if content_seen:
            log.warning(
                "LLM stream failed after content provider=%s model=%s code=%s status=%s request_id=%s retry=%s: %s",
                provider, model, failure.code, failure.status,
                failure.request_id, current.retry, failure.message[:300],
            )
            return
        effective_max = policy.max_retries
        if policy.mode == "normal":
            if failure.code not in policy.retryable_codes:
                log.warning(
                    "LLM call failed provider=%s model=%s code=%s status=%s request_id=%s retry=%s: %s",
                    provider, model, failure.code, failure.status,
                    failure.request_id, current.retry, failure.message[:300],
                )
                return
            if failure.code == TIMEOUT:
                effective_max = min(
                    policy.max_retries, policy.timeout_max_retries
                )
            if current.retry >= effective_max:
                log.warning(
                    "LLM retries exhausted provider=%s model=%s code=%s status=%s request_id=%s retry=%s/%s: %s",
                    provider, model, failure.code, failure.status,
                    failure.request_id, current.retry, effective_max,
                    failure.message[:300],
                )
                return
        return effective_max

    def _attempt(
        self,
        provider: str,
        model: str,
        attempt_factory: Callable[[RetryState], AttemptRun],
        state: RetryState,
        cancel: CancelToken,
        clock: Callable[[], int] | None,
    ) -> Generator:
        accumulator = AttemptAccumulator(
            new_attempt_id(),
            provider,
            model,
            clock=clock,
        )
        yield AttemptStart(
            attempt_id=accumulator.attempt_id,
            provider=provider,
            model=model,
        )
        try:
            run = attempt_factory(state)
            if not isinstance(run, AttemptRun):
                raise TypeError("attempt_factory must return an AttemptRun")
        except Exception as error:
            failure = normalize_failure(error)
            if cancel.cancelled:
                outcome = accumulator.finish_aborted(failure)
            else:
                outcome = accumulator.finish_failure(failure)
            yield accumulator.end(outcome)
            return outcome
        outcome = yield from self._consume(accumulator, run.stream, cancel)
        yield accumulator.end(outcome)
        return outcome

    def _consume(
        self,
        accumulator: AttemptAccumulator,
        stream: Iterator[object],
        cancel: CancelToken,
    ) -> Generator:
        iterator = iter(stream)
        try:
            while True:
                try:
                    chunk = next(iterator)
                except StopIteration:
                    if cancel.cancelled:
                        return accumulator.finish_aborted(
                            LlmError.create(
                                "LLM call was cancelled", ABORTED
                            ).failure
                        )
                    return accumulator.finish()
                except Exception as error:
                    return self._settle_failure(accumulator, error, cancel)
                if cancel.cancelled:
                    return accumulator.finish_aborted(
                        LlmError.create("LLM call was cancelled", ABORTED).failure
                    )
                try:
                    frame = accumulator.push(chunk)
                except Exception as error:
                    return self._settle_failure(accumulator, error, cancel)
                yield frame
        finally:
            close = getattr(iterator, "close", None)
            if callable(close):
                try:
                    close()
                except Exception as exc:
                    log.warning("retry stream close failed: %s", type(exc).__name__, exc_info=True)

    @staticmethod
    def _settle_failure(
        accumulator: AttemptAccumulator,
        error: Exception,
        cancel: CancelToken,
    ) -> AttemptOutcome:
        if isinstance(error, LlmError):
            if error.failure.code == ABORTED or cancel.cancelled:
                return accumulator.finish_aborted(error.failure)
            return accumulator.finish_failure(error.failure)
        failure = normalize_failure(error)
        if cancel.cancelled:
            return accumulator.finish_aborted(failure)
        return accumulator.finish_failure(failure)

    def _delay_ms(
        self,
        policy: RetryPolicy,
        failure: LlmFailure,
        retry: int,
        random: Callable[[], float] | None,
    ) -> int | None:
        requested = failure.provider_retry_after_ms
        if requested is not None:
            if requested <= policy.max_delay_ms:
                return requested
            if policy.mode == "normal":
                return None
        return local_delay(policy, retry, random)


__all__ = [
    "MAX_EXPONENT",
    "RetryExecutor",
    "RetryPolicy",
    "RetrySchedule",
    "RetryStarted",
    "RetryState",
    "chunk_has_content",
    "local_delay",
]
