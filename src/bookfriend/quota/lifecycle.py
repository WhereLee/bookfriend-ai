from __future__ import annotations

import hashlib
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from .client import JOB_TYPE, SOURCE
from .errors import (
    QuotaConflictError,
    QuotaError,
    QuotaNotFoundError,
)

log = logging.getLogger("bookfriend.quota")

MAX_PLAUSIBLE_LEASE_S = 5 * 3600.0
_MAX_SOURCE_REQUEST_ID = 128
_MAX_REASON = 256


@dataclass(frozen=True, slots=True)
class TurnUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    cached_tokens: int = 0
    cache_miss_tokens: int = 0
    llm_calls: int = 0
    tool_calls: int = 0
    web_calls: int = 0

    @property
    def consumed(self) -> bool:
        return (
            self.prompt_tokens
            + self.completion_tokens
            + self.reasoning_tokens
            + self.cached_tokens
        ) > 0

    def as_dict(self) -> dict[str, int]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "cached_tokens": self.cached_tokens,
            "cache_miss_tokens": self.cache_miss_tokens,
            "llm_calls": self.llm_calls,
            "tool_calls": self.tool_calls,
            "web_calls": self.web_calls,
        }


@dataclass(frozen=True, slots=True)
class TurnOutcome:
    outcome: str
    zero_reason: str = ""


@dataclass(frozen=True, slots=True)
class CompletionResult:
    action: str
    outcome: str = ""
    response: dict[str, Any] | None = None
    error: str = ""


def _int(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _event_turn(event: Any) -> int | None:
    data = getattr(event, "data", None)
    if not isinstance(data, dict):
        return None
    value = data.get("turn")
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _event_seq(event: Any) -> int | None:
    seq = getattr(event, "seq", None)
    if isinstance(seq, bool) or not isinstance(seq, int):
        return None
    return seq


def _attempt_key(data: Mapping[str, Any]) -> str | None:
    value = data.get("attemptId")
    return value if isinstance(value, str) and value else None


def _compaction_turns(events: list[Any]) -> dict[str, int]:
    turns: dict[str, int] = {}
    for event in events:
        event_type = getattr(event, "type", "")
        if event_type not in ("compaction/start", "compaction/end"):
            continue
        data = getattr(event, "data", None)
        if not isinstance(data, dict):
            continue
        compaction_id = data.get("compactionId")
        if not isinstance(compaction_id, str) or not compaction_id:
            continue
        turn = _event_turn(event)
        if turn is None:
            continue
        if event_type == "compaction/start" or compaction_id not in turns:
            turns[compaction_id] = turn
    return turns


def _seq_in_window(
    seq: int | None,
    start_seq: int | None,
    end_seq: int | None,
) -> bool:
    if seq is None:
        return False
    if start_seq is not None and seq < start_seq:
        return False
    if end_seq is not None and seq >= end_seq:
        return False
    return True


def _turn_bounds(
    turn_number: int,
    turn_start: int | None,
    turn_end: int | None,
    *,
    seq_mode: bool,
) -> tuple[int | None, int | None]:
    if seq_mode:
        if turn_start is not None or turn_end is not None:
            return turn_start, turn_end
        return None, None
    low = turn_start if turn_start is not None else turn_number
    high = turn_end if turn_end is not None else turn_number
    return low, high


def _within_turn(
    turn: int | None,
    low: int | None,
    high: int | None,
) -> bool:
    if low is None and high is None:
        return True
    if turn is None:
        return False
    if low is not None and turn < low:
        return False
    if high is not None and turn > high:
        return False
    return True


def _snapshot_end_seq(events: list[Any]) -> int | None:
    seqs = [seq for event in events if (seq := _event_seq(event)) is not None]
    if not seqs:
        return None
    return max(seqs) + 1


def _snapshot_turn_end(events: list[Any], fallback: int) -> int:
    turns = [
        turn
        for event in events
        if (turn := _event_turn(event)) is not None
    ]
    return max([fallback, *turns])


def extract_turn_usage(
    events: Iterable[Any],
    turn_number: int,
    web_usage: Mapping[str, Any] | None = None,
    *,
    start_seq: int | None = None,
    end_seq: int | None = None,
    turn_start: int | None = None,
    turn_end: int | None = None,
) -> TurnUsage:
    snapshot = list(events)
    compaction_turns = _compaction_turns(snapshot)
    seq_mode = start_seq is not None or end_seq is not None
    low, high = _turn_bounds(
        turn_number, turn_start, turn_end, seq_mode=seq_mode
    )
    prompt = completion = reasoning = cached = 0
    llm_calls = tool_calls = web_calls = 0
    seen_seqs: set[Any] = set()
    seen_attempts: set[str] = set()
    for event in snapshot:
        event_type = getattr(event, "type", "")
        if event_type not in (
            "assistant/message",
            "assistant/attempt",
            "tool/call",
            "compaction/summary",
        ):
            continue
        data = getattr(event, "data", None)
        if not isinstance(data, dict):
            continue
        seq = _event_seq(event)
        if seq_mode and not _seq_in_window(seq, start_seq, end_seq):
            continue
        if seq is not None:
            if seq in seen_seqs:
                continue
            seen_seqs.add(seq)
        if event_type == "compaction/summary":
            compaction_id = data.get("compactionId")
            if not isinstance(compaction_id, str):
                continue
            owner = compaction_turns.get(compaction_id)
            if seq_mode:
                if (low is not None or high is not None) and not _within_turn(
                    owner, low, high
                ):
                    continue
            elif not _within_turn(owner, low, high):
                continue
            record = data.get("usage")
            if isinstance(record, dict):
                prompt += _int(record.get("inputTokens"))
                completion += _int(record.get("outputTokens"))
                reasoning += _int(record.get("reasoningTokens"))
                cached += _int(record.get("cacheReadTokens"))
                llm_calls += 1
            continue
        if not _within_turn(_event_turn(event), low, high):
            continue
        if event_type == "tool/call":
            tool_calls += 1
            continue
        attempt = _attempt_key(data)
        if attempt is not None and attempt in seen_attempts:
            continue
        record = data.get("usage")
        if event_type == "assistant/message":
            llm_calls += 1
            if attempt is not None:
                seen_attempts.add(attempt)
        if isinstance(record, dict):
            prompt += _int(record.get("inputTokens"))
            completion += _int(record.get("outputTokens"))
            reasoning += _int(record.get("reasoningTokens"))
            cached += _int(record.get("cacheReadTokens"))
            if event_type == "assistant/attempt":
                llm_calls += 1
                if attempt is not None:
                    seen_attempts.add(attempt)
    web = web_usage or {}
    prompt += _int(web.get("prompt_tokens"))
    completion += _int(web.get("completion_tokens"))
    reasoning += _int(web.get("reasoning_tokens"))
    cached += _int(web.get("cached_tokens"))
    llm_calls += _int(web.get("llm_calls"))
    tool_calls += _int(web.get("tool_calls"))
    web_calls += _int(web.get("web_calls"))
    return TurnUsage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        reasoning_tokens=reasoning,
        cached_tokens=cached,
        cache_miss_tokens=prompt,
        llm_calls=llm_calls,
        tool_calls=tool_calls,
        web_calls=web_calls,
    )


def classify_turn(
    events: Iterable[Any],
    turn_number: int,
    *,
    fallback_outcome: str = "ERROR",
    fallback_reason: str = "turn_not_started",
    start_seq: int | None = None,
    end_seq: int | None = None,
    turn_start: int | None = None,
    turn_end: int | None = None,
) -> TurnOutcome:
    seq_mode = start_seq is not None or end_seq is not None
    low, high = _turn_bounds(
        turn_number, turn_start, turn_end, seq_mode=seq_mode
    )
    kind: str | None = None
    open_turn = False
    for event in events:
        event_type = getattr(event, "type", "")
        if event_type not in ("turn/start", "turn/end"):
            continue
        data = getattr(event, "data", None)
        if not isinstance(data, dict):
            continue
        if seq_mode and not _seq_in_window(
            _event_seq(event), start_seq, end_seq
        ):
            continue
        if not _within_turn(_event_turn(event), low, high):
            continue
        if event_type == "turn/start":
            open_turn = True
            continue
        reason = data.get("reason")
        if isinstance(reason, dict):
            open_turn = False
            kind = str(reason.get("kind") or "completed")
    if kind is None or open_turn:
        return TurnOutcome(fallback_outcome, fallback_reason)
    if kind in ("completed", "max-tokens"):
        return TurnOutcome("SUCCESS", "")
    if kind == "aborted":
        return TurnOutcome("CANCELLED", "cancelled_without_usage")
    if kind == "blocked":
        return TurnOutcome("CANCELLED", "blocked_without_usage")
    if kind == "error":
        return TurnOutcome("ERROR", "error_without_usage")
    return TurnOutcome("ERROR", "turn_ended_without_usage")


def normalize_provider(provider: str | None) -> str | None:
    if not provider:
        return None
    return provider[:-5] if provider.endswith("-chat") else provider


def resolve_model_info(
    events: Iterable[Any],
    turn_number: int,
    provider: str | None,
    model: str | None,
    *,
    start_seq: int | None = None,
    end_seq: int | None = None,
    turn_start: int | None = None,
    turn_end: int | None = None,
) -> tuple[str | None, str | None]:
    seq_mode = start_seq is not None or end_seq is not None
    low, high = _turn_bounds(
        turn_number, turn_start, turn_end, seq_mode=seq_mode
    )
    resolved_provider = normalize_provider(provider)
    resolved_model = model
    for event in events:
        event_type = getattr(event, "type", "")
        if event_type not in ("assistant/message", "assistant/attempt"):
            continue
        data = getattr(event, "data", None)
        if not isinstance(data, dict):
            continue
        if seq_mode and not _seq_in_window(
            _event_seq(event), start_seq, end_seq
        ):
            continue
        if not _within_turn(_event_turn(event), low, high):
            continue
        if event_type == "assistant/message":
            message = data.get("message")
            source = message.get("source") if isinstance(message, dict) else None
            if not isinstance(source, dict):
                continue
            raw_provider = source.get("provider")
            raw_model = source.get("model")
        else:
            raw_provider = data.get("provider")
            raw_model = data.get("model")
        if isinstance(raw_provider, str) and raw_provider:
            resolved_provider = normalize_provider(raw_provider)
        if isinstance(raw_model, str) and raw_model:
            resolved_model = raw_model
    return resolved_provider, resolved_model


def source_request_id(turn_key: str, suffix: str) -> str:
    key = turn_key or "unknown"
    raw = f"turn-{key}:{suffix}"
    if len(raw) <= _MAX_SOURCE_REQUEST_ID:
        return raw
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:40]
    return f"turn-{digest}:{suffix}"


def _renew_delay(
    config: Any,
    expires_at: float | None,
    now: float,
) -> float:
    if config.renew_interval_s > 0:
        return max(0.001, float(config.renew_interval_s))
    if expires_at is not None:
        remaining = expires_at - now
        if 0 < remaining <= MAX_PLAUSIBLE_LEASE_S:
            return max(config.min_renew_interval_s, remaining / 3.0)
    return max(config.min_renew_interval_s, config.default_ttl_s / 3.0)


def _retry_delay(config: Any) -> float:
    base = config.renew_interval_s if config.renew_interval_s > 0 else 1.0
    return max(config.min_renew_interval_s, min(5.0, float(base)))


class QuotaTurn:

    def __init__(
        self,
        client: Any,
        *,
        user_id: int,
        session_id: str,
        turn_number: int,
        client_message_id: str,
        reservation: Any,
        provider: str | None = None,
        model: str | None = None,
        usage_base: Any = None,
        start_seq: int | None = None,
        end_seq: int | None = None,
        turn_end: int | None = None,
    ) -> None:
        self.client = client
        self.user_id = user_id
        self.session_id = session_id
        self.turn_number = turn_number
        self.client_message_id = client_message_id
        self.reservation_no = reservation.reservation_no
        self.reserved_credits = reservation.reserved_credits
        self.expires_at = reservation.expires_at
        self.provider = normalize_provider(provider)
        self.model = model
        self.usage_base = usage_base
        self.start_seq = start_seq
        self.end_seq = end_seq
        self.turn_end = turn_end
        self.usage_request_id = source_request_id(client_message_id, "usage")
        self.finalize_request_id = source_request_id(client_message_id, "finalize")
        self._lock = threading.Lock()
        self._finish_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started = False
        self._result: CompletionResult | None = None
        self.renewal_count = 0
        self.renewal_stop_reason = ""

    def start_renewals(self) -> None:
        with self._lock:
            if self._started or self._stop.is_set():
                return
            self._started = True
            thread = threading.Thread(
                target=self._renew_loop,
                name=f"quota-renewal-{self.reservation_no}",
                daemon=True,
            )
            self._thread = thread
        thread.start()

    def stop_renewals(self, *, join_timeout: float = 1.0) -> None:
        self._stop.set()
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=join_timeout)

    def _renew_loop(self) -> None:
        config = self.client.config
        delay = _renew_delay(config, self.expires_at, time.time())
        while not self._stop.wait(delay):
            if self._stop.is_set():
                return
            try:
                renewal = self.client.renew(self.reservation_no)
            except (QuotaConflictError, QuotaNotFoundError) as error:
                reason = (
                    "conflict"
                    if isinstance(error, QuotaConflictError)
                    else "not_found"
                )
                with self._lock:
                    self.renewal_stop_reason = reason
                log.warning(
                    "quota renewal stopped for reservation %s (session %s, "
                    "turn %s): %s",
                    self.reservation_no,
                    self.session_id,
                    self.turn_number,
                    error,
                )
                return
            except QuotaError as error:
                log.warning(
                    "quota renewal failed for reservation %s (session %s): %s; "
                    "will retry",
                    self.reservation_no,
                    self.session_id,
                    error,
                )
                delay = _retry_delay(config)
                continue
            except Exception as error:
                log.warning(
                    "quota renewal error for reservation %s (session %s): %r; "
                    "will retry",
                    self.reservation_no,
                    self.session_id,
                    error,
                )
                delay = _retry_delay(config)
                continue
            with self._lock:
                self.renewal_count += 1
                if renewal.expires_at is not None:
                    self.expires_at = renewal.expires_at
                expires_at = self.expires_at
            delay = _renew_delay(config, expires_at, time.time())

    def finish(
        self,
        events: Iterable[Any],
        web_usage: Mapping[str, Any] | None = None,
        *,
        fallback_outcome: str = "ERROR",
        fallback_reason: str = "turn_not_started",
        end_seq: int | None = None,
    ) -> CompletionResult:
        with self._finish_lock:
            if self._result is not None:
                return self._result
            self.stop_renewals()
            snapshot = list(events)
            scope_start = self.start_seq
            scope_end = end_seq if end_seq is not None else self.end_seq
            turn_end = self.turn_end
            if scope_start is not None and scope_end is None:
                scope_end = _snapshot_end_seq(snapshot)
                if scope_end is None:
                    scope_start = None
                    turn_end = _snapshot_turn_end(snapshot, self.turn_number)
            classification = classify_turn(
                snapshot,
                self.turn_number,
                fallback_outcome=fallback_outcome,
                fallback_reason=fallback_reason,
                start_seq=scope_start,
                end_seq=scope_end,
                turn_end=turn_end,
            )
            usage = extract_turn_usage(
                snapshot,
                self.turn_number,
                web_usage,
                start_seq=scope_start,
                end_seq=scope_end,
                turn_end=turn_end,
            )
            provider, model = resolve_model_info(
                snapshot,
                self.turn_number,
                self.provider,
                self.model,
                start_seq=scope_start,
                end_seq=scope_end,
                turn_end=turn_end,
            )
            try:
                if classification.outcome == "SUCCESS" or usage.consumed:
                    response = self.client.report_usage(
                        user_id=self.user_id,
                        reservation_no=self.reservation_no,
                        outcome=classification.outcome,
                        usage=usage.as_dict(),
                        source_request_id=self.usage_request_id,
                        job_type=JOB_TYPE,
                        provider=provider,
                        model=model,
                        source=SOURCE,
                    )
                    result = CompletionResult(
                        action="usage",
                        outcome=classification.outcome,
                        response=response,
                    )
                else:
                    response = self.client.finalize_unused(
                        self.reservation_no,
                        source_request_id=self.finalize_request_id,
                        reason=classification.zero_reason[:_MAX_REASON],
                        source=SOURCE,
                    )
                    result = CompletionResult(
                        action="finalize",
                        outcome=classification.outcome,
                        response=response,
                    )
            except QuotaError as error:
                log.warning(
                    "quota completion failed for reservation %s (session %s, "
                    "turn %s, action=%s/%s): %s",
                    self.reservation_no,
                    self.session_id,
                    self.turn_number,
                    "usage"
                    if classification.outcome == "SUCCESS" or usage.consumed
                    else "finalize",
                    classification.outcome,
                    error,
                )
                result = CompletionResult(
                    action="failed",
                    outcome=classification.outcome,
                    error=str(error),
                )
            except Exception as error:
                log.warning(
                    "quota completion error for reservation %s (session %s): %r",
                    self.reservation_no,
                    self.session_id,
                    error,
                )
                result = CompletionResult(
                    action="failed",
                    outcome=classification.outcome,
                    error=f"{type(error).__name__}: {error}",
                )
            self._result = result
            return result


__all__ = [
    "CompletionResult",
    "QuotaTurn",
    "TurnOutcome",
    "TurnUsage",
    "classify_turn",
    "extract_turn_usage",
    "normalize_provider",
    "resolve_model_info",
    "source_request_id",
]
