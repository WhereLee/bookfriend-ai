
from __future__ import annotations

import json
import math
import re
from typing import Any, Callable, Iterable

from ..standards import DIAGNOSTIC_MAX_BYTES
from .types import (
    KNOWN_SESSION_EVENT_TYPES,
    SUBAGENT_STOP_REASONS,
    SURFACE_EVENT_TYPES,
    TURN_END_KINDS,
    SessionEvent,
    SessionValidationError,
    UnknownSessionEventTypeError,
)


def json_value(value: Any) -> Any:

    _assert_lossless(value)
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    return json.loads(encoded)


def _assert_lossless(value: Any, path: str = "$") -> None:
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TypeError(f"{path}: non-finite numbers are not JSON")
        if value == 0.0 and math.copysign(1.0, value) < 0:
            raise TypeError(f"{path}: negative zero is not canonical JSON")
        return
    if isinstance(value, str):
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _assert_lossless(item, f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"{path}: object keys must be strings")
            _assert_lossless(item, f"{path}.{key}")
        return
    raise TypeError(f"{path}: {type(value).__name__} is not lossless JSON")


def _require_dict(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SessionValidationError(f"{name} must be an object")
    return value


def _require_list(value: Any, name: str) -> list[Any]:
    if not isinstance(value, list):
        raise SessionValidationError(f"{name} must be an array")
    return value


def _require_int(value: Any, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SessionValidationError(f"{name} must be an integer")
    if value < minimum:
        raise SessionValidationError(f"{name} must be >= {minimum}")
    return value


def _require_str(value: Any, name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise SessionValidationError(f"{name} must be a string")
    if not allow_empty and not value:
        raise SessionValidationError(f"{name} must not be empty")
    return value


def _validate_blocks(
    blocks: Any,
    *,
    allow_tool_call: bool,
    allow_reasoning: bool = False,
) -> None:
    for index, block in enumerate(_require_list(blocks, "message.content")):
        block = _require_dict(block, f"message.content[{index}]")
        block_type = _require_str(block.get("type"), f"content[{index}].type")
        if block_type == "text":
            _require_str(block.get("text"), f"content[{index}].text", allow_empty=True)
        elif block_type == "reasoning":
            if not allow_reasoning:
                raise SessionValidationError(
                    f"content[{index}]: reasoning is only valid on assistant messages"
                )
            _require_str(
                block.get("text"),
                f"content[{index}].text",
                allow_empty=True,
            )
        elif block_type == "tool-call":
            if not allow_tool_call:
                raise SessionValidationError(
                    f"content[{index}]: tool-call is only valid on assistant messages"
                )
            _require_str(block.get("id"), f"content[{index}].id")
            _require_str(block.get("name"), f"content[{index}].name")
            _require_str(
                block.get("arguments"),
                f"content[{index}].arguments",
                allow_empty=True,
            )
        else:
            raise SessionValidationError(
                f"content[{index}]: unsupported content block {block_type!r}"
            )


def _validate_message(
    message: Any,
    *,
    expected_role: str,
    allow_tool_call: bool = False,
    allow_reasoning: bool = False,
) -> None:
    message = _require_dict(message, "message")
    if message.get("role") != expected_role:
        raise SessionValidationError(
            f"message.role must be {expected_role!r}, got {message.get('role')!r}"
        )
    _validate_blocks(
        message.get("content"),
        allow_tool_call=allow_tool_call,
        allow_reasoning=allow_reasoning,
    )
    if expected_role == "assistant":
        _validate_message_source(message.get("source"))
    elif expected_role == "user" and message.get("source") is not None:
        _validate_user_message_source(message.get("source"))
    elif expected_role == "system":
        _validate_system_message_source(message.get("source"))
    elif expected_role == "developer":
        _validate_user_message_source(message.get("source"))
    if expected_role == "tool":
        _require_str(message.get("toolCallId"), "message.toolCallId")
        if message.get("isError") is not None and not isinstance(
            message.get("isError"), bool
        ):
            raise SessionValidationError("message.isError must be a boolean")


def _validate_message_source(source: Any) -> None:

    if source is None:
        return
    source = _require_dict(source, "message.source")
    if source.get("kind") != "model":
        raise SessionValidationError("message.source.kind must be 'model'")
    _require_str(source.get("provider"), "message.source.provider")
    _require_str(source.get("model"), "message.source.model")
    replay_state = source.get("replayState")
    if replay_state is not None:
        try:
            _assert_lossless(replay_state, "message.source.replayState")
        except TypeError as exc:
            raise SessionValidationError(str(exc)) from exc


CONTEXT_SOURCE_KINDS = frozenset(
    {
        "runtime-context",
        "compact-checkpoint",
        "system-prompt",
        "agent-instructions",
        "time-context",
        "session-reference",
    }
)

INTERNAL_USER_SOURCE_KINDS = CONTEXT_SOURCE_KINDS | frozenset(
    {
        "agent-message",
        "subagent-settled",
        "tool-jobs",
    }
)


def is_internal_user_message(message: Any) -> bool:

    if not isinstance(message, dict):
        return False
    source = message.get("source")
    return (
        isinstance(source, dict)
        and source.get("kind") in INTERNAL_USER_SOURCE_KINDS
    )


def is_context_source(message: Any) -> bool:

    return is_internal_user_message(message)


def _validate_sections(sections: Any, *, require_text: bool) -> None:
    for index, section in enumerate(_require_list(sections, "source.sections")):
        section = _require_dict(section, f"source.sections[{index}]")
        _require_str(section.get("name"), f"source.sections[{index}].name")
        if require_text:
            _require_str(
                section.get("text"),
                f"source.sections[{index}].text",
                allow_empty=True,
            )


def _validate_user_message_source(source: Any) -> None:

    if source is None:
        return
    source = _require_dict(source, "message.source")
    kind = _require_str(source.get("kind"), "message.source.kind")
    if kind == "compact-checkpoint":
        _require_str(source.get("compactionId"), "message.source.compactionId")
        if source.get("sourceCommandId") is not None:
            _require_str(
                source.get("sourceCommandId"), "message.source.sourceCommandId"
            )
        return
    if kind == "runtime-context":
        form = _require_str(source.get("form"), "message.source.form")
        if form != "snapshot":
            raise SessionValidationError(
                "runtime-context source.form must be 'snapshot'"
            )
        channel = source.get("channel")
        if channel is not None:
            _require_str(channel, "message.source.channel")
        _validate_sections(source.get("sections"), require_text=True)
        return
    if kind in CONTEXT_SOURCE_KINDS:
        form = source.get("form")
        if form is not None:
            form = _require_str(form, "message.source.form")
            if form not in {"snapshot", "recall"}:
                raise SessionValidationError(
                    f"unsupported context source form: {form!r}"
                )
        if source.get("sections") is not None:
            _validate_sections(source.get("sections"), require_text=False)
        return
    if kind == "agent-message":
        form = _require_str(source.get("form"), "message.source.form")
        if form != "relay":
            raise SessionValidationError(
                "agent-message source.form must be 'relay'"
            )
        _require_str(source.get("senderSessionId"), "message.source.senderSessionId")
        return
    if kind == "subagent-settled":
        form = _require_str(source.get("form"), "message.source.form")
        if form != "notice":
            raise SessionValidationError(
                "subagent-settled source.form must be 'notice'"
            )
        _require_str(source.get("summary"), "message.source.summary")
        _require_str(
            source.get("senderSessionId"), "message.source.senderSessionId"
        )
        if source.get("stopReason") is not None:
            stop_reason = _require_str(
                source.get("stopReason"), "message.source.stopReason"
            )
            if stop_reason not in SUBAGENT_STOP_REASONS:
                raise SessionValidationError(
                    f"unsupported subagent stop reason: {stop_reason!r}"
                )
        return
    if kind == "tool-jobs":
        form = _require_str(source.get("form"), "message.source.form")
        if form != "notice":
            raise SessionValidationError(
                "tool-jobs source.form must be 'notice'"
            )
        _require_str(source.get("summary"), "message.source.summary")
        return
    raise SessionValidationError(
        f"unsupported user message source kind: {kind!r}"
    )


def _validate_system_message_source(source: Any) -> None:

    if source is None:
        return
    source = _require_dict(source, "message.source")
    kind = _require_str(source.get("kind"), "message.source.kind")
    if kind != "system-prompt":
        raise SessionValidationError(
            "system message source.kind must be 'system-prompt'"
        )
    sections = _require_list(source.get("sections"), "message.source.sections")
    for index, section in enumerate(sections):
        section = _require_dict(section, f"source.sections[{index}]")
        _require_str(section.get("name"), f"source.sections[{index}].name")
        _require_str(
            section.get("contentIndex"),
            f"source.sections[{index}].contentIndex",
            allow_empty=True,
        )
        state = _require_str(
            section.get("state"), f"source.sections[{index}].state"
        )
        if state not in {"active", "retired"}:
            raise SessionValidationError(
                f"unsupported system section state: {state!r}"
            )
        order = section.get("order")
        if order is not None:
            if isinstance(order, bool) or not isinstance(order, int):
                raise SessionValidationError(
                    f"source.sections[{index}].order must be an integer"
                )
    for flag in ("reset", "complete"):
        if source.get(flag) is not None and not isinstance(
            source.get(flag), bool
        ):
            raise SessionValidationError(
                f"message.source.{flag} must be a boolean"
            )


def _validate_shadowed_ref(prefix: str, data: dict[str, Any]) -> None:
    shadow_range = _require_dict(
        data.get("shadowedRange"), f"{prefix}shadowedRange"
    )
    _require_int(
        shadow_range.get("start"), f"{prefix}shadowedRange.start"
    )
    _require_int(
        shadow_range.get("end"), f"{prefix}shadowedRange.end"
    )
    seqs = _require_list(data.get("shadowedSeqs"), f"{prefix}shadowedSeqs")
    if not seqs:
        raise SessionValidationError(f"{prefix}shadowedSeqs must not be empty")
    seen: set[int] = set()
    for index, seq in enumerate(seqs):
        value = _require_int(seq, f"{prefix}shadowedSeqs[{index}]")
        if value in seen:
            raise SessionValidationError(
                f"{prefix}shadowedSeqs must be unique"
            )
        seen.add(value)
    _require_int(
        data.get("shadowedTokenCount"), f"{prefix}shadowedTokenCount"
    )


def _validate_usage(usage: Any) -> None:
    usage = _require_dict(usage, "usage")
    _require_int(usage.get("inputTokens"), "usage.inputTokens")
    output_tokens = _require_int(usage.get("outputTokens"), "usage.outputTokens")
    for key in (
        "totalTokens",
        "cacheReadTokens",
        "cacheWriteTokens",
        "reasoningTokens",
    ):
        value = usage.get(key)
        if value is not None:
            _require_int(value, f"usage.{key}")
    reasoning = usage.get("reasoningTokens")
    if reasoning is not None and reasoning > output_tokens:
        raise SessionValidationError("usage.reasoningTokens must not exceed outputTokens")


def _validate_stream(stream: Any) -> None:
    for index, record in enumerate(_require_list(stream, "stream")):
        record = _require_dict(record, f"stream[{index}]")
        kind = _require_str(record.get("kind"), f"stream[{index}].kind")
        if kind not in {"text", "reasoning"}:
            raise SessionValidationError(
                f"stream[{index}].kind must be text or reasoning"
            )
        _require_str(record.get("text"), f"stream[{index}].text", allow_empty=True)
        if record.get("time") is not None:
            _require_int(record.get("time"), f"stream[{index}].time")


def _validate_failure(failure: Any) -> None:
    failure = _require_dict(failure, "failure")
    _require_str(failure.get("message"), "failure.message")
    _require_str(failure.get("code"), "failure.code")
    if failure.get("status") is not None:
        status = _require_int(failure.get("status"), "failure.status", minimum=100)
        if status > 599:
            raise SessionValidationError("failure.status must be <= 599")
    if failure.get("providerRetryAfterMs") is not None:
        _require_int(
            failure.get("providerRetryAfterMs"),
            "failure.providerRetryAfterMs",
            minimum=1,
        )
    if failure.get("requestId") is not None:
        _require_str(failure.get("requestId"), "failure.requestId")


def validate_event_data(event_type: str, data: dict[str, Any]) -> None:
    if event_type not in KNOWN_SESSION_EVENT_TYPES:
        return
    data = _require_dict(data, "event data")
    validator = _EVENT_DATA_VALIDATORS.get(event_type)
    if validator is not None:
        validator(data)


def _validate_turn_start_event(data: dict[str, Any]) -> None:
    _require_int(data.get("turn"), "turn")
    if data.get("turn_id") is not None:
        _require_str(data.get("turn_id"), "turn_id")


def _validate_turn_end_event(data: dict[str, Any]) -> None:
    _require_int(data.get("turn"), "turn")
    reason = _require_dict(data.get("reason"), "reason")
    kind = _require_str(reason.get("kind"), "reason.kind")
    if kind not in TURN_END_KINDS:
        raise SessionValidationError(f"unsupported turn end kind: {kind!r}")
    if kind == "aborted":
        _require_dict(reason.get("reason"), "reason.reason")


def _validate_step_bounds_event(data: dict[str, Any]) -> None:
    _require_int(data.get("turn"), "turn")
    _require_int(data.get("step"), "step")


def _validate_user_message_event(data: dict[str, Any]) -> None:
    _validate_message(data, expected_role="user")


def _validate_developer_message_event(data: dict[str, Any]) -> None:
    _validate_message(data, expected_role="developer")


def _validate_system_message_event(data: dict[str, Any]) -> None:
    _require_int(data.get("turn"), "turn")
    _require_int(data.get("step"), "step")
    _validate_message(data.get("message"), expected_role="system")


def _validate_assistant_message_event(data: dict[str, Any]) -> None:
    _require_int(data.get("turn"), "turn")
    _require_int(data.get("step"), "step")
    _validate_message(
        data.get("message"),
        expected_role="assistant",
        allow_tool_call=True,
        allow_reasoning=True,
    )
    _validate_stream(data.get("stream"))
    if data.get("usage") is not None:
        _validate_usage(data.get("usage"))
    if data.get("attemptId") is not None:
        _require_str(data.get("attemptId"), "attemptId")
    if data.get("interrupted") is not None and data.get("interrupted") is not True:
        raise SessionValidationError("assistant/message interrupted must be true")


def _validate_assistant_attempt_event(data: dict[str, Any]) -> None:
    _require_int(data.get("turn"), "turn")
    _require_int(data.get("step"), "step")
    _validate_stream(data.get("stream"))
    if data.get("attemptId") is not None:
        _require_str(data.get("attemptId"), "attemptId")
    for key in ("provider", "model"):
        if data.get(key) is not None:
            _require_str(data.get(key), key)
    if data.get("usage") is not None:
        _validate_usage(data.get("usage"))


def _validate_assistant_stream_event(data: dict[str, Any]) -> None:
    _require_int(data.get("turn"), "turn")
    _require_int(data.get("step"), "step")
    kind = _require_str(data.get("kind"), "kind")
    if kind not in {"text", "reasoning"}:
        raise SessionValidationError(
            "assistant/stream kind must be text or reasoning"
        )
    _require_str(data.get("delta"), "delta")


def _validate_tool_call_event(data: dict[str, Any]) -> None:
    _require_int(data.get("turn"), "turn")
    _require_int(data.get("step"), "step")
    _require_str(data.get("callId"), "callId")
    _require_str(data.get("name"), "name")
    _require_str(data.get("arguments"), "arguments", allow_empty=True)


def _validate_tool_result_event(data: dict[str, Any]) -> None:
    _require_int(data.get("turn"), "turn")
    _require_int(data.get("step"), "step")
    _validate_message(data.get("message"), expected_role="tool")
    if data.get("error") is not None:
        error = _require_dict(data.get("error"), "error")
        _require_str(error.get("name"), "error.name")
        _require_str(error.get("code"), "error.code")


def _validate_request_header_event(data: dict[str, Any]) -> None:
    _require_dict(data.get("header"), "header")
    _require_str(data.get("reason"), "reason")


def _validate_no_data_event(data: dict[str, Any]) -> None:
    return None


def _validate_inbox_spliced_event(data: dict[str, Any]) -> None:
    target = _require_str(data.get("target"), "target")
    if target not in {"next-turn", "next-step"}:
        raise SessionValidationError(f"unsupported inbox target: {target!r}")
    _require_int(data.get("start"), "start")
    if data.get("removedCount") is not None:
        _require_int(data.get("removedCount"), "removedCount")
    inserted = _require_list(data.get("inserted"), "inserted")
    for index, message in enumerate(inserted):
        _validate_message(message, expected_role="user")
        _require_str(message.get("id"), f"inserted[{index}].id")
    if data.get("outcome") is not None:
        outcome = _require_str(data.get("outcome"), "outcome")
        if outcome != "canceled":
            raise SessionValidationError(
                f"unsupported inbox splice outcome: {outcome!r}"
            )
    if data.get("discardedClaimIds") is not None:
        discarded_ids = _require_list(
            data.get("discardedClaimIds"), "discardedClaimIds"
        )
        for index, message_id in enumerate(discarded_ids):
            _require_str(message_id, f"discardedClaimIds[{index}]")


def _validate_llm_retry_event(data: dict[str, Any]) -> None:
    _require_str(data.get("retryId"), "retryId")
    _require_int(data.get("turn"), "turn")
    _require_int(data.get("step"), "step")
    _require_str(data.get("provider"), "provider")
    mode = _require_str(data.get("mode"), "mode")
    if mode not in {"normal", "always"}:
        raise SessionValidationError(f"unsupported retry mode: {mode!r}")
    _require_str(data.get("policyKey"), "policyKey")
    retry = _require_int(data.get("retry"), "retry")
    if retry < 1:
        raise SessionValidationError("retry must be >= 1")
    if mode == "normal":
        _require_int(data.get("maxRetries"), "maxRetries")
    elif data.get("maxRetries") is not None:
        raise SessionValidationError("always-mode retry must not carry maxRetries")
    _require_int(data.get("delayMs"), "delayMs")
    _validate_failure(data.get("failure"))


def _validate_llm_fallback_event(data: dict[str, Any]) -> None:
    _require_int(data.get("turn"), "turn")
    _require_int(data.get("step"), "step")
    kind = _require_str(data.get("kind"), "kind")
    if kind not in {"switch", "circuit-skip"}:
        raise SessionValidationError(
            f"unsupported llm/fallback kind: {kind!r}"
        )
    _require_str(data.get("fromProvider"), "fromProvider")
    _require_str(data.get("fromModel"), "fromModel")
    to_provider = data.get("toProvider")
    to_model = data.get("toModel")
    if kind == "switch":
        _require_str(to_provider, "toProvider")
        _require_str(to_model, "toModel")
    else:
        if to_provider is not None:
            _require_str(to_provider, "toProvider")
        if to_model is not None:
            _require_str(to_model, "toModel")
    _validate_failure(data.get("failure"))


def _validate_llm_retry_started_event(data: dict[str, Any]) -> None:
    _require_str(data.get("retryId"), "retryId")
    _require_int(data.get("turn"), "turn")
    _require_int(data.get("step"), "step")
    retry = _require_int(data.get("retry"), "retry")
    if retry < 1:
        raise SessionValidationError("retry must be >= 1")


def _validate_approval_asked_event(data: dict[str, Any]) -> None:
    _require_str(data.get("id"), "id")
    _require_str(data.get("toolName"), "toolName")
    if data.get("callId") is not None:
        _require_str(data.get("callId"), "callId")
    if data.get("reason") is not None:
        _require_str(data.get("reason"), "reason")


def _validate_approval_decided_event(data: dict[str, Any]) -> None:
    _require_str(data.get("id"), "id")
    outcome = _require_str(data.get("outcome"), "outcome")
    if outcome not in {"allowed-once", "rejected", "cancelled", "unavailable"}:
        raise SessionValidationError(f"unsupported approval outcome: {outcome!r}")


def _validate_session_end_seed_event(data: dict[str, Any]) -> None:
    if data.get("inherited") is not None and data.get("inherited") is not True:
        raise SessionValidationError("session/end-seed inherited must be true")


def _validate_compaction_start_event(data: dict[str, Any]) -> None:
    _require_str(data.get("compactionId"), "compactionId")
    if data.get("sourceCommandId") is not None:
        _require_str(data.get("sourceCommandId"), "sourceCommandId")
    if data.get("turn") is not None:
        _require_int(data.get("turn"), "turn")


def _validate_compaction_summary_event(data: dict[str, Any]) -> None:
    _require_str(data.get("compactionId"), "compactionId")
    if data.get("sourceCommandId") is not None:
        _require_str(data.get("sourceCommandId"), "sourceCommandId")
    _validate_blocks(data.get("summary"), allow_tool_call=False)
    _validate_shadowed_ref("", data)
    _require_str(data.get("provider"), "provider")
    _require_str(data.get("model"), "model")
    if data.get("maxTokens") is not None:
        _require_int(data.get("maxTokens"), "maxTokens")
    if data.get("usage") is not None:
        _validate_usage(data.get("usage"))
    if "usageEstimated" in data and data["usageEstimated"] is not True:
        raise SessionValidationError("usageEstimated must be true")
    raw_output = data.get("rawOutput")
    if raw_output is not None:
        _validate_blocks(raw_output, allow_tool_call=False, allow_reasoning=True)
        if data.get("llmStreamCall") is not True:
            raise SessionValidationError("rawOutput requires llmStreamCall=true")
    elif data.get("llmStreamCall") is not None:
        raise SessionValidationError("llmStreamCall requires rawOutput")
    if data.get("llmStreamCall") is not None and data.get("llmStreamCall") is not True:
        raise SessionValidationError("llmStreamCall must be true")


def _validate_compaction_end_event(data: dict[str, Any]) -> None:
    _require_str(data.get("compactionId"), "compactionId")
    if data.get("sourceCommandId") is not None:
        _require_str(data.get("sourceCommandId"), "sourceCommandId")
    if data.get("turn") is not None:
        _require_int(data.get("turn"), "turn")
    if data.get("error") is not None:
        _require_str(data.get("error"), "error")


def _validate_compaction_prune_event(data: dict[str, Any]) -> None:
    _validate_shadowed_ref("", data)


def _validate_subagent_start_event(data: dict[str, Any]) -> None:
    _validate_subagent_run(data, ended=False)


def _validate_subagent_end_event(data: dict[str, Any]) -> None:
    _validate_subagent_run(data, ended=True)




def _validate_job_registered(data: dict[str, Any]) -> None:
    _require_str(data.get("jobId"), "jobId")
    _require_str(data.get("owner"), "owner")
    _require_str(data.get("kind"), "kind")
    _require_str(data.get("label"), "label", allow_empty=True)
    _require_int(data.get("startedAt"), "startedAt")
    if data.get("toolCall") is not None and not isinstance(
        data.get("toolCall"), dict
    ):
        raise SessionValidationError("toolCall must be an object")


def _validate_job_settled(data: dict[str, Any]) -> None:
    _validate_job_registered(data)
    _require_int(data.get("finishedAt"), "finishedAt")
    if data.get("status") not in ("completed", "killed", "failed"):
        raise SessionValidationError(
            "job/settled status must be completed, killed, or failed"
        )
    if data.get("cause") not in ("producer", "kill", "teardown"):
        raise SessionValidationError(
            "job/settled cause must be producer, kill, or teardown"
        )
    if not isinstance(data.get("producerReported"), bool):
        raise SessionValidationError("producerReported must be a boolean")
    if data.get("detail") is not None:
        _require_str(data.get("detail"), "detail", allow_empty=True)


_AGENT_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_SUBAGENT_DESCRIPTOR_KEYS = frozenset(
    {
        "version",
        "mode",
        "provider",
        "label",
        "agentProvider",
        "agentModel",
        "agentReasoningEffort",
        "persona",
        "toolFilter",
    }
)


def _validate_agent_name(value: Any, name: str) -> str:
    text = _require_str(value, name)
    if not _AGENT_NAME_PATTERN.fullmatch(text) or text == "lead":
        raise SessionValidationError(
            f"{name} must match 1-32 lower-case letters, digits, or hyphens "
            "starting with a letter, other than 'lead'"
        )
    return text


def _validate_subagent_catalog(data: dict[str, Any]) -> None:
    if _require_int(data.get("version"), "version", minimum=1) != 3:
        raise SessionValidationError("subagent/catalog version must be 3")
    _require_str(data.get("childId"), "childId")
    _require_int(data.get("childCreatedAt"), "childCreatedAt")
    if data.get("mode") != "continuable":
        raise SessionValidationError("subagent/catalog mode must be 'continuable'")
    _require_str(data.get("label"), "label", allow_empty=True)
    _validate_agent_name(data.get("name"), "name")


def _validate_subagent_descriptor(data: dict[str, Any]) -> None:
    unknown = set(data) - _SUBAGENT_DESCRIPTOR_KEYS
    if unknown:
        raise SessionValidationError(
            "subagent/descriptor has unknown field: " + ", ".join(sorted(unknown))
        )
    if _require_int(data.get("version"), "version", minimum=1) != 3:
        raise SessionValidationError("subagent/descriptor version must be 3")
    if data.get("mode") != "continuable":
        raise SessionValidationError("subagent/descriptor mode must be 'continuable'")
    _require_str(data.get("provider"), "provider")
    _require_str(data.get("label"), "label", allow_empty=True)
    for key in ("agentProvider", "agentModel", "agentReasoningEffort", "persona"):
        if data.get(key) is not None:
            _require_str(data.get(key), key, allow_empty=True)
    filter_value = data.get("toolFilter")
    if filter_value is not None:
        filter_value = _require_dict(filter_value, "toolFilter")
        unknown_filter = set(filter_value) - {"allow", "deny"}
        if unknown_filter:
            raise SessionValidationError(
                "subagent/descriptor toolFilter has unknown field: "
                + ", ".join(sorted(unknown_filter))
            )
        for key in ("allow", "deny"):
            if filter_value.get(key) is None:
                continue
            for index, entry in enumerate(
                _require_list(filter_value.get(key), f"toolFilter.{key}")
            ):
                _require_str(entry, f"toolFilter.{key}[{index}]")


def _validate_subagent_run(data: dict[str, Any], *, ended: bool) -> None:
    _require_str(data.get("runId"), "runId")
    _require_str(data.get("provider"), "provider")
    _require_str(data.get("parentSessionId"), "parentSessionId")
    _require_str(data.get("id"), "id")
    if data.get("local") is not True:
        raise SessionValidationError("subagent run events require local=true")
    if not ended:
        return
    stop_reason = _require_str(data.get("stopReason"), "stopReason")
    if stop_reason not in SUBAGENT_STOP_REASONS:
        raise SessionValidationError(
            f"unsupported subagent stop reason: {stop_reason!r}"
        )
    if data.get("lastAssistantMessage") is not None:
        _validate_blocks(
            data.get("lastAssistantMessage"),
            allow_tool_call=True,
            allow_reasoning=True,
        )
    if data.get("diagnostic") is not None:
        diagnostic = _require_str(data.get("diagnostic"), "diagnostic", allow_empty=True)
        if len(diagnostic.encode("utf-8")) > DIAGNOSTIC_MAX_BYTES:
            raise SessionValidationError(
                f"diagnostic must be at most {DIAGNOSTIC_MAX_BYTES} UTF-8 bytes"
            )


def validate_event(event: SessionEvent) -> None:

    if event.type not in KNOWN_SESSION_EVENT_TYPES and not event.ignorable:
        raise UnknownSessionEventTypeError(
            f"unknown required session event type: {event.type!r}"
        )
    if event.type in SURFACE_EVENT_TYPES:
        if event.surface_op is None:
            raise SessionValidationError(
                f"surface event {event.type!r} requires a surface operation"
            )
    elif event.surface_op is not None or event.source_event_seqs:
        raise SessionValidationError(
            f"non-surface event {event.type!r} must not carry surface metadata"
        )
    if event.type == "assistant/message" and event.source_event_seqs:
        raise SessionValidationError(
            "assistant/message embeds its stream and must not cite source events"
        )
    if any(seq >= event.seq for seq in event.source_event_seqs):
        raise SessionValidationError(
            "source_event_seqs must refer to earlier events"
        )
    if event.surface_op is not None and event.surface_op.op == "replace":
        if not event.source_event_seqs:
            raise SessionValidationError("replace requires source_event_seqs")
    validate_event_data(event.type, event.data)


def parse_event_record(record: dict[str, Any]) -> SessionEvent:

    event = SessionEvent.from_record(record)
    validate_event(event)
    return event


def is_surface_event(event: SessionEvent) -> bool:
    return event.type in SURFACE_EVENT_TYPES and event.surface_op is not None


def is_append_surface_event(event: SessionEvent) -> bool:
    return is_surface_event(event) and event.surface_op is not None and event.surface_op.op == "append"


def is_replacement_surface_event(event: SessionEvent) -> bool:
    return is_surface_event(event) and event.surface_op is not None and event.surface_op.op == "replace"


def derive_event_message(event: SessionEvent) -> dict[str, Any] | None:

    if not is_surface_event(event):
        return None
    if event.type == "user/message":
        return event.data
    if event.type == "developer/message":
        message = (
            event.data
            if event.data.get("role") == "developer"
            else event.data.get("message")
        )
        if not isinstance(message, dict):
            return None
        content = message.get("content")
        if not isinstance(content, list) or not content:
            return None
        return message
    if event.type in {"system/message", "assistant/message"}:
        message = event.data.get("message")
        if not isinstance(message, dict):
            return None
        content = message.get("content")
        if not isinstance(content, list) or not content:
            return None
        if event.type == "assistant/message":
            request_id = event.data.get("providerRequestId")
            if (
                isinstance(request_id, str)
                and request_id
                and "providerRequestId" not in message
            ):
                return {**message, "providerRequestId": request_id}
        return message
    if event.type == "tool/result":
        message = event.data.get("message")
        return message if isinstance(message, dict) else None
    return None


def message_text(message: dict[str, Any] | None) -> str:

    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "".join(parts)


def stream_text(records: Iterable[Any], kind: str = "text") -> str:
    parts: list[str] = []
    for record in records:
        if (
            isinstance(record, dict)
            and record.get("kind") == kind
            and isinstance(record.get("text"), str)
        ):
            parts.append(record["text"])
    return "".join(parts)


def text_message(role: str, text: str, **extra: Any) -> dict[str, Any]:

    message: dict[str, Any] = {
        "role": role,
        "content": [{"type": "text", "text": text}],
    }
    message.update(extra)
    return message


__all__ = [
    "INTERNAL_USER_SOURCE_KINDS",
    "derive_event_message",
    "is_append_surface_event",
    "is_context_source",
    "is_internal_user_message",
    "is_replacement_surface_event",
    "is_surface_event",
    "json_value",
    "message_text",
    "parse_event_record",
    "stream_text",
    "text_message",
    "validate_event",
    "validate_event_data",
]


_EVENT_DATA_VALIDATORS: dict[str, Callable[[dict[str, Any]], None]] = {
    "turn/start": _validate_turn_start_event,
    "turn/end": _validate_turn_end_event,
    "step/start": _validate_step_bounds_event,
    "step/end": _validate_step_bounds_event,
    "user/message": _validate_user_message_event,
    "developer/message": _validate_developer_message_event,
    "system/message": _validate_system_message_event,
    "assistant/message": _validate_assistant_message_event,
    "assistant/attempt": _validate_assistant_attempt_event,
    "assistant/stream": _validate_assistant_stream_event,
    "tool/call": _validate_tool_call_event,
    "tool/result": _validate_tool_result_event,
    "request/header": _validate_request_header_event,
    "request/context": _validate_no_data_event,
    "agent/inbox/spliced": _validate_inbox_spliced_event,
    "llm/retry": _validate_llm_retry_event,
    "llm/fallback": _validate_llm_fallback_event,
    "llm/retry-started": _validate_llm_retry_started_event,
    "approval/asked": _validate_approval_asked_event,
    "approval/decided": _validate_approval_decided_event,
    "session/end-seed": _validate_session_end_seed_event,
    "compaction/start": _validate_compaction_start_event,
    "compaction/summary": _validate_compaction_summary_event,
    "compaction/end": _validate_compaction_end_event,
    "compaction/prune": _validate_compaction_prune_event,
    "subagent/catalog": _validate_subagent_catalog,
    "subagent/descriptor": _validate_subagent_descriptor,
    "subagent/start": _validate_subagent_start_event,
    "subagent/end": _validate_subagent_end_event,
    "job/registered": _validate_job_registered,
    "job/settled": _validate_job_settled,
}
