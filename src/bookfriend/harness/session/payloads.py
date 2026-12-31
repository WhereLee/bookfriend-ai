from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence


def assistant_stream_data(
    turn: int,
    step: int,
    kind: str,
    delta: str,
) -> dict[str, Any]:
    return {"turn": turn, "step": step, "kind": kind, "delta": delta}


def _append_usage(
    data: dict[str, Any],
    *,
    usage: dict[str, Any] | None,
    usage_estimated: bool,
    usage_estimate: dict[str, Any] | None,
) -> None:
    if usage is not None:
        data["usage"] = usage
    if usage_estimated:
        data["usageEstimated"] = True
    if usage_estimate is not None:
        data["usageEstimate"] = usage_estimate


def assistant_message_data(
    turn: int,
    step: int,
    attempt_id: str,
    message: dict[str, Any],
    *,
    stream: list[Any],
    usage: dict[str, Any] | None = None,
    usage_estimated: bool = False,
    usage_estimate: dict[str, Any] | None = None,
    interrupted: bool = False,
    provider_request_id: str | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "turn": turn,
        "step": step,
        "attemptId": attempt_id,
        "message": message,
    }
    if interrupted:
        data["interrupted"] = True
    if provider_request_id:
        data["providerRequestId"] = provider_request_id
    _append_usage(
        data,
        usage=usage,
        usage_estimated=usage_estimated,
        usage_estimate=usage_estimate,
    )
    data["stream"] = stream
    return data


def assistant_attempt_data(
    turn: int,
    step: int,
    attempt_id: str,
    provider: str,
    model: str,
    *,
    stream: list[Any],
    usage: dict[str, Any] | None = None,
    usage_estimated: bool = False,
    usage_estimate: dict[str, Any] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "turn": turn,
        "step": step,
        "attemptId": attempt_id,
        "provider": provider,
        "model": model,
    }
    _append_usage(
        data,
        usage=usage,
        usage_estimated=usage_estimated,
        usage_estimate=usage_estimate,
    )
    data["stream"] = stream
    return data


def tool_side_effects_data(
    *,
    read_only: bool,
    idempotent: bool,
    destructive: bool,
    open_world: bool,
    requires_approval: bool,
) -> dict[str, Any]:
    return {
        "readOnly": read_only,
        "idempotent": idempotent,
        "destructive": destructive,
        "openWorld": open_world,
        "requiresApproval": requires_approval,
    }


def tool_call_data(
    turn: int,
    step: int,
    call_id: str,
    name: str,
    arguments: str,
    *,
    side_effects: dict[str, Any] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "turn": turn,
        "step": step,
        "callId": call_id,
        "name": name,
        "arguments": arguments,
    }
    if side_effects is not None:
        data["sideEffects"] = side_effects
    return data


def tool_result_data(
    turn: int,
    step: int,
    message: dict[str, Any],
    *,
    error: dict[str, Any] | None = None,
    meta: Any = None,
    truncated: bool = False,
    original_tokens: int | None = None,
    omitted_chars: int | None = None,
    spill_path: str | None = None,
    call_view: dict[str, Any] | None = None,
    result_view: dict[str, Any] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {"turn": turn, "step": step, "message": message}
    if error is not None:
        data["error"] = error
    if meta is not None:
        data["meta"] = meta
    if truncated:
        data["truncated"] = True
        if original_tokens is not None:
            data["originalTokens"] = original_tokens
        if omitted_chars is not None:
            data["omittedChars"] = omitted_chars
        if spill_path is not None:
            data["spillPath"] = spill_path
    if call_view is not None:
        data["callView"] = call_view
    if result_view is not None:
        data["resultView"] = result_view
    return data


def compaction_start_data(
    compaction_id: str,
    turn: int | None,
) -> dict[str, Any]:
    return {"compactionId": compaction_id, "turn": turn}


def compaction_end_data(
    compaction_id: str,
    turn: int | None,
    *,
    error: str | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {"compactionId": compaction_id, "turn": turn}
    if error is not None:
        data["error"] = error
    return data


def compaction_summary_data(
    compaction_id: str,
    *,
    summary: list[Any],
    shadowed_range: tuple[int, int],
    shadowed_seqs: list[int],
    shadowed_token_count: int,
    provider: str,
    model: str,
    max_tokens: int | None = None,
    usage: dict[str, Any] | None = None,
    usage_estimated: bool = False,
    raw_output: list[Any] | None = None,
    llm_stream_call: bool = False,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "compactionId": compaction_id,
        "summary": summary,
        "shadowedRange": {
            "start": shadowed_range[0],
            "end": shadowed_range[1],
        },
        "shadowedSeqs": shadowed_seqs,
        "shadowedTokenCount": shadowed_token_count,
        "provider": provider,
        "model": model,
    }
    if max_tokens is not None:
        data["maxTokens"] = max_tokens
    _append_usage(
        data,
        usage=usage,
        usage_estimated=usage_estimated,
        usage_estimate=None,
    )
    if raw_output is not None:
        data["rawOutput"] = raw_output
    if llm_stream_call:
        data["llmStreamCall"] = True
    return data


def compaction_prune_data(
    seq: int,
    shadowed_token_count: int,
    omitted_chars: int,
) -> dict[str, Any]:
    return {
        "shadowedRange": {"start": seq, "end": seq},
        "shadowedSeqs": [seq],
        "shadowedTokenCount": shadowed_token_count,
        "omittedChars": omitted_chars,
    }


def compaction_checkpoint_data(
    content: Sequence[Any],
    compaction_id: str,
) -> dict[str, Any]:
    return {
        "role": "user",
        "content": list(content),
        "source": {
            "kind": "compact-checkpoint",
            "compactionId": compaction_id,
        },
    }


def turn_start_data(turn: int) -> dict[str, Any]:
    return {"turn": turn}


def turn_end_data(turn: int, reason: Any) -> dict[str, Any]:
    return {"turn": turn, "reason": reason}


def step_data(turn: int, step: int) -> dict[str, Any]:
    return {"turn": turn, "step": step}


def system_message_data(
    turn: int,
    step: int,
    message: dict[str, Any],
) -> dict[str, Any]:
    return {"turn": turn, "step": step, "message": message}


def system_admission_data(
    turn: int,
    step: int,
    sections: Iterable[Mapping[str, Any]],
    *,
    complete: bool,
    reset: bool = False,
) -> dict[str, Any]:
    rendered: list[str] = []
    records: list[dict[str, Any]] = []
    for index, section in enumerate(sections):
        text = str(section.get("text") or "")
        if text.strip():
            rendered.append(text.strip())
        records.append(
            {
                "name": str(section.get("name") or ""),
                "state": "active",
                "contentIndex": str(index),
                "text": text,
                **(
                    {"order": int(section["order"])}
                    if section.get("order") is not None
                    else {}
                ),
            }
        )
    source: dict[str, Any] = {
        "kind": "system-prompt",
        "sections": records,
        "complete": bool(complete),
    }
    if reset:
        source["reset"] = True
    return {
        "turn": turn,
        "step": step,
        "message": {
            "role": "system",
            "content": [{"type": "text", "text": "\n\n".join(rendered)}],
            "source": source,
        },
    }


def request_header_data(
    header: dict[str, Any],
    reason: str,
) -> dict[str, Any]:
    return {"header": header, "reason": reason}


def request_context_data(
    provider: str,
    model: str,
    context_window: int | None,
    system_prompt_update: Any,
) -> dict[str, Any]:
    return {
        "provider": provider,
        "model": model,
        "contextWindow": context_window,
        "systemPromptUpdate": system_prompt_update,
    }


def llm_retry_data(
    *,
    retry_id: str,
    turn: int,
    step: int,
    provider: str,
    max_retries: int | None,
    policy_key: str,
    retry: int,
    delay_ms: int,
    failure: dict[str, Any],
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "retryId": retry_id,
        "turn": turn,
        "step": step,
        "provider": provider,
        "mode": "always" if max_retries is None else "normal",
        "policyKey": policy_key,
        "retry": retry,
        "delayMs": delay_ms,
        "failure": failure,
    }
    if max_retries is not None:
        data["maxRetries"] = max_retries
    return data


def llm_retry_started_data(
    retry_id: str,
    turn: int,
    step: int,
    retry: int,
) -> dict[str, Any]:
    return {
        "retryId": retry_id,
        "turn": turn,
        "step": step,
        "retry": retry,
    }


def llm_fallback_data(
    *,
    turn: int,
    step: int,
    kind: str,
    from_provider: str,
    from_model: str,
    to_provider: str | None,
    to_model: str | None,
    failure: dict[str, Any],
) -> dict[str, Any]:
    return {
        "turn": turn,
        "step": step,
        "kind": kind,
        "fromProvider": from_provider,
        "fromModel": from_model,
        "toProvider": to_provider,
        "toModel": to_model,
        "failure": failure,
    }


def approval_asked_data(
    request_id: str,
    tool_name: str,
    call_id: str | None,
    reason: str | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": request_id,
        "toolName": tool_name,
        "callId": call_id,
    }
    if reason is not None:
        data["reason"] = reason
    return data


def approval_decided_data(
    request_id: str,
    outcome: str,
) -> dict[str, Any]:
    return {"id": request_id, "outcome": outcome}


def inbox_spliced_data(
    target: str,
    start: int,
    inserted: Sequence[Mapping[str, Any]],
    *,
    removed_count: int | None = None,
    discarded: bool = False,
    discarded_claim_ids: Sequence[str] = (),
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "target": target,
        "start": start,
        "inserted": [dict(message) for message in inserted],
    }
    if removed_count:
        data["removedCount"] = removed_count
    if discarded and removed_count:
        data["outcome"] = "canceled"
    if discarded_claim_ids:
        data["discardedClaimIds"] = list(discarded_claim_ids)
    return data


def session_end_seed_data() -> dict[str, Any]:
    return {"inherited": True}


def subagent_run_data(
    *,
    run_id: str | None,
    provider: str | None,
    parent_session_id: str | None,
    child_id: str | None,
    local: bool = True,
    stop_reason: str | None = None,
    last_assistant_message: Sequence[Any] | None = None,
    diagnostic: str | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "runId": run_id,
        "provider": provider,
        "parentSessionId": parent_session_id,
        "id": child_id,
        "local": local,
    }
    if stop_reason is not None:
        data["stopReason"] = stop_reason
    if last_assistant_message:
        data["lastAssistantMessage"] = list(last_assistant_message)
    if diagnostic is not None:
        data["diagnostic"] = diagnostic
    return data


def subagent_descriptor_data(
    *,
    version: int,
    mode: str,
    provider: str,
    label: str,
    agent_provider: str | None = None,
    agent_model: str | None = None,
    agent_reasoning_effort: str | None = None,
    persona: str | None = None,
    tool_filter: Sequence[str] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "version": version,
        "mode": mode,
        "provider": provider,
        "label": label,
    }
    if agent_provider is not None:
        data["agentProvider"] = agent_provider
        data["agentModel"] = agent_model
        if agent_reasoning_effort:
            data["agentReasoningEffort"] = agent_reasoning_effort
    if persona:
        data["persona"] = persona
    if tool_filter is not None:
        data["toolFilter"] = {"allow": list(tool_filter)}
    return data


def subagent_catalog_data(
    *,
    version: int,
    child_id: str,
    child_created_at: int,
    mode: str,
    label: str,
    name: str,
) -> dict[str, Any]:
    return {
        "version": version,
        "childId": child_id,
        "childCreatedAt": child_created_at,
        "mode": mode,
        "label": label,
        "name": name,
    }


def job_registered_data(
    *,
    job_id: str,
    owner: str | None,
    kind: str,
    label: str,
    started_at: int,
    tool_call: Mapping[str, Any] | None = None,
    scope: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "jobId": job_id,
        "owner": owner,
        "kind": kind,
        "label": label,
        "startedAt": started_at,
    }
    if tool_call is not None:
        data["toolCall"] = dict(tool_call)
    if scope is not None:
        data["scope"] = dict(scope)
    return data


def job_settled_data(
    base: Mapping[str, Any],
    *,
    finished_at: int,
    status: str,
    cause: str,
    producer_reported: bool,
    detail: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    data = dict(base)
    data["finishedAt"] = finished_at
    data["status"] = status
    data["cause"] = cause
    data["producerReported"] = producer_reported
    if detail is not None:
        data["detail"] = detail
    if extra is not None:
        for key, value in extra.items():
            if key in {
                "finishedAt",
                "status",
                "cause",
                "producerReported",
                "detail",
            }:
                continue
            data[key] = value
    return data


__all__ = [
    "approval_asked_data",
    "approval_decided_data",
    "assistant_attempt_data",
    "assistant_message_data",
    "assistant_stream_data",
    "compaction_checkpoint_data",
    "compaction_end_data",
    "compaction_prune_data",
    "compaction_start_data",
    "compaction_summary_data",
    "inbox_spliced_data",
    "job_registered_data",
    "job_settled_data",
    "llm_fallback_data",
    "llm_retry_data",
    "llm_retry_started_data",
    "request_context_data",
    "request_header_data",
    "session_end_seed_data",
    "step_data",
    "subagent_catalog_data",
    "subagent_descriptor_data",
    "subagent_run_data",
    "system_admission_data",
    "system_message_data",
    "tool_call_data",
    "tool_result_data",
    "tool_side_effects_data",
    "turn_end_data",
    "turn_start_data",
]
