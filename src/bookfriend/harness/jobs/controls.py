
from __future__ import annotations

import math
import time
from typing import Any, Callable, Mapping

from ..llm.types import TextBlock
from ..tools import ToolDefinition, ToolOutput, ToolRegistry, ToolRuntimeError
from ..tools.errors import INVALID_ARGS
from .notify import (
    DEFAULT_INLINE_OUTPUT_BYTES,
    JobsNotifier,
    fit_completion_notice,
    is_user_authored,
    public_job,
    read_body_text,
    status_line,
)
from .registry import JobRegistry
from .types import JobError, is_terminal

WAIT_DEFAULT_MS = 30_000
WAIT_CAP_MS = 600_000
JOB_OUTPUT_TIMEOUT_S = WAIT_CAP_MS / 1000 + 5.0
JOB_CONTROL_TIMEOUT_S = 10.0

JOBS_PROMPT_TEXT = (
    "Track every background job id you start. You are notified in-session when "
    "a job finishes — do not busy-poll or sleep on one; keep working on "
    "independent steps and do not duplicate a running job's work. Before "
    "giving a final answer, collect every still-relevant job with job_output "
    "(set wait: true only when you are genuinely blocked on it), and job_kill "
    "jobs that stopped mattering."
)

PUBLIC_JOB_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "id": {"type": "string"},
        "kind": {"type": "string"},
        "label": {"type": "string"},
        "status": {
            "type": "string",
            "enum": ["running", "stopping", "completed", "killed", "failed"],
        },
        "detail": {"type": "string"},
        "startedAt": {"type": "integer"},
        "finishedAt": {"type": "integer"},
    },
    "required": ["id", "kind", "label", "status", "startedAt"],
}


def _typed(call: Callable[[], Any]) -> Any:
    try:
        return call()
    except JobError as error:
        raise ToolRuntimeError(
            error.message, error.code, name="JobError"
        ) from error


def _abort_error() -> ToolRuntimeError:
    return ToolRuntimeError("wait aborted", "ABORTED", name="AbortError")


def _validate_job_id(value: Any) -> str:
    if not isinstance(value, str) or value == "":
        raise ToolRuntimeError(
            f"invalid job_id: expected a non-empty string, got {value!r}",
            INVALID_ARGS,
        )
    return value


def _require_agent(context: Any, tool_name: str) -> Any:
    agent = getattr(context, "agent", None)
    if agent is None:
        raise ToolRuntimeError(
            f"{tool_name} requires a calling agent (exec.agent was undefined)",
            "TOOL_ERROR",
            name="ToolContextUnavailableError",
        )
    return agent


def _user_steer_queued(agent: Any) -> bool:
    return any(is_user_authored(message) for message in agent.inbox.next_step)


def _render(text: str) -> Callable[[Mapping[str, Any], Any], tuple[TextBlock, ...]]:
    def render(_args: Mapping[str, Any], _value: Any) -> tuple[TextBlock, ...]:
        return (TextBlock(text),)

    return render


def _bound_body(body: str, max_bytes: int | None) -> str:
    if max_bytes is None or len(body.encode("utf-8")) <= max_bytes:
        return body
    omitted = "\n[result truncated]"
    raw = (body + omitted).encode("utf-8")
    limit = max(max_bytes, len(omitted.encode("utf-8")))
    if len(raw) <= limit:
        return body + omitted
    start = len(raw) - limit
    while start < len(raw) and (raw[start] & 0xC0) == 0x80:
        start += 1
    return raw[start:].decode("utf-8")


_JOB_OUTPUT_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "job_id": {
            "type": "string",
            "description": "Job id returned by the tool that started the background work.",
        },
        "wait": {
            "type": "boolean",
            "description": (
                "Block until the job finishes or the timeout "
                "expires; a timed-out wait leaves the job running. "
                "Defaults to false."
            ),
        },
        "timeout_ms": {
            "type": "number",
            "description": (
                "Max wait in milliseconds with wait: true. "
                "Defaults to and is capped by configuration."
            ),
        },
    },
    "required": ["job_id"],
}

_JOB_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "text": {"type": "string"},
        "job": dict(PUBLIC_JOB_SCHEMA),
    },
    "required": ["text", "job"],
}


def _build_job_output_tool(
    registry: JobRegistry,
    notifier: JobsNotifier,
    *,
    wait_default_ms: int,
    wait_cap_ms: int,
) -> ToolDefinition:
    def job_output_execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        job_id = _validate_job_id(args.get("job_id"))
        timeout_arg = args.get("timeout_ms")
        if timeout_arg is not None and (
            isinstance(timeout_arg, bool)
            or not isinstance(timeout_arg, (int, float))
            or not math.isfinite(timeout_arg)
            or timeout_arg <= 0
        ):
            raise ToolRuntimeError(
                "invalid timeout_ms: expected a positive number of "
                f"milliseconds, got {timeout_arg!r}",
                INVALID_ARGS,
            )
        agent = _require_agent(context, "job_output")
        caller = agent.id
        _typed(lambda: registry.get(job_id, caller))
        released_by: str | None = None
        end_released_read: Callable[[], None] | None = None
        try:
            if args.get("wait") is True:
                timeout_ms = min(
                    timeout_arg if timeout_arg is not None else wait_default_ms,
                    wait_cap_ms,
                )
                deadline = time.monotonic() + timeout_ms / 1000.0
                while True:
                    if context.cancel.cancelled:
                        raise _abort_error()
                    if _user_steer_queued(agent):
                        released_by = "user steered"
                        end_released_read = notifier.begin_released_read(job_id)
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    try:
                        registry.wait(
                            job_id,
                            min(remaining * 1000.0, 200.0),
                            caller,
                            context.cancel,
                        )
                    except JobError as error:
                        if error.name == "AbortError":
                            raise _abort_error() from error
                        raise
                    if is_terminal(registry.get(job_id, caller).status):
                        break
            read = _typed(lambda: registry.read(job_id, caller))
            body = read_body_text(
                read.chunks, read.lossy, read.result, read.job.spill_paths
            )
            if released_by is not None:
                notifier.consume_released(job_id)
            notice = notifier.take_pending(job_id)
            if notice is not None:
                agent.inbox.remove(notice["messageId"])
                if notice.get("held"):
                    body = f"{notice['held']}{body}"
            snapshot = public_job(read.job)
            if released_by is not None and snapshot["status"] in (
                "running",
                "stopping",
            ):
                existing = snapshot.get("detail")
                snapshot["detail"] = (
                    f"{existing}; {released_by}" if existing else released_by
                )
            body = _bound_body(body, read.job.output_limit_bytes)
            return {"text": body, "job": snapshot}
        finally:
            if end_released_read is not None:
                end_released_read()

    def job_output_render(
        _args: Mapping[str, Any], value: Any
    ) -> tuple[TextBlock, ...]:
        body = value["text"] if value["text"] != "" else "(no new output)"
        separator = "" if body.endswith("\n") else "\n"
        return (TextBlock(f"{body}{separator}{status_line(value['job'])}"),)

    jobs_output = ToolOutput(
        schema=_JOB_OUTPUT_SCHEMA,
        render=job_output_render,
    )
    return ToolDefinition(
        name="job_output",
        description=(
            "Read a background job: output since the previous read for "
            "stream jobs, or the result of a finished final-output job."
        ),
        parameters=_JOB_OUTPUT_PARAMETERS,
        output=jobs_output,
        execute=job_output_execute,
        timeout_s=JOB_OUTPUT_TIMEOUT_S,
    )


def _build_job_list_tool(registry: JobRegistry) -> ToolDefinition:
    def job_list_execute(_args: Mapping[str, Any], context: Any) -> list[dict[str, Any]]:
        agent = _require_agent(context, "job_list")
        return [public_job(view) for view in registry.list(agent.id)]

    def job_list_render(
        _args: Mapping[str, Any], jobs: Any
    ) -> tuple[TextBlock, ...]:
        if not jobs:
            return (TextBlock("(no background jobs)"),)
        lines = [
            f"{job['id']} [{job['kind']}] {job['status']} — {job['label']}"
            for job in jobs
        ]
        return (TextBlock("\n".join(lines)),)
    return ToolDefinition(
        name="job_list",
        description=(
            "List your background jobs (running and finished) with their "
            "ids, kinds, and statuses."
        ),
        parameters={"type": "object", "additionalProperties": False, "properties": {}},
        output=ToolOutput(
            schema={"type": "array", "items": dict(PUBLIC_JOB_SCHEMA)},
            render=job_list_render,
        ),
        execute=job_list_execute,
        concurrency_safe=lambda _args: True,
        timeout_s=JOB_CONTROL_TIMEOUT_S,
    )


def _build_job_kill_tool(
    registry: JobRegistry, notifier: JobsNotifier
) -> ToolDefinition:
    def job_kill_execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        job_id = _validate_job_id(args.get("job_id"))
        reason = args.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise ToolRuntimeError(
                f"invalid reason: expected a string, got {reason!r}", INVALID_ARGS
            )
        agent = _require_agent(context, "job_kill")
        caller = agent.id
        notifier.note_model_kill(job_id)
        try:
            outcome = _typed(lambda: registry.kill(job_id, caller, reason))
        except Exception:
            notifier.undo_model_kill(job_id)
            raise
        if outcome != "requested":
            notifier.undo_model_kill(job_id)
        view = _typed(lambda: registry.get(job_id, caller))
        reported = (
            "cancellation-requested" if outcome == "requested" else "already-finished"
        )
        return {"outcome": reported, "job": public_job(view)}

    def job_kill_render(
        _args: Mapping[str, Any], value: Any
    ) -> tuple[TextBlock, ...]:
        if value["outcome"] == "already-finished":
            text = (
                f"job {value['job']['id']} had already finished "
                f"{status_line(value['job'])}"
            )
        else:
            text = f"requested cancellation of job {value['job']['id']}"
        return (TextBlock(text),)

    jobs_kill_output = ToolOutput(
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "outcome": {
                    "type": "string",
                    "enum": ["cancellation-requested", "already-finished"],
                },
                "job": dict(PUBLIC_JOB_SCHEMA),
            },
            "required": ["outcome", "job"],
        },
        render=job_kill_render,
    )
    return ToolDefinition(
        name="job_kill",
        description="Request cancellation of a running background job.",
        parameters={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "job_id": {
                    "type": "string",
                    "description": "Job id returned by the tool that started the background work.",
                },
                "reason": {
                    "type": "string",
                    "description": "Optional short reason, recorded in the log and forwarded to the job.",
                },
            },
            "required": ["job_id"],
        },
        output=jobs_kill_output,
        execute=job_kill_execute,
        timeout_s=JOB_CONTROL_TIMEOUT_S,
    )


def register_job_tools(
    registry: JobRegistry,
    tools: ToolRegistry,
    *,
    notifier: JobsNotifier,
    wait_default_ms: int = WAIT_DEFAULT_MS,
    wait_cap_ms: int = WAIT_CAP_MS,
) -> None:
    if wait_default_ms <= 0 or wait_cap_ms <= 0:
        raise ValueError("wait timeouts must be positive")
    if wait_default_ms > wait_cap_ms:
        raise ValueError(
            f"wait_default_ms ({wait_default_ms}) exceeds "
            f"wait_cap_ms ({wait_cap_ms})"
        )
    tools.register(
        _build_job_output_tool(
            registry,
            notifier,
            wait_default_ms=wait_default_ms,
            wait_cap_ms=wait_cap_ms,
        )
    )
    tools.register(_build_job_list_tool(registry))
    tools.register(_build_job_kill_tool(registry, notifier))




def fit_notice(snapshot: Mapping[str, Any]) -> str:
    return fit_completion_notice(snapshot)


__all__ = [
    "DEFAULT_INLINE_OUTPUT_BYTES",
    "JOBS_PROMPT_TEXT",
    "PUBLIC_JOB_SCHEMA",
    "WAIT_CAP_MS",
    "WAIT_DEFAULT_MS",
    "register_job_tools",
]
