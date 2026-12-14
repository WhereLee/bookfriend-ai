
from __future__ import annotations

import logging
import threading
import uuid
import weakref
from typing import Any, Callable, Mapping, Sequence

from .registry import JobRegistry
from .types import JobChunk, JobView

CONTEXT_SUMMARY_MAX_CHARS = 120
DEFAULT_INLINE_OUTPUT_BYTES = 2048
_BYTES = "utf-8"

log = logging.getLogger("bookfriend.harness.jobs")


def _byte_len(text: str) -> int:
    return len(text.encode(_BYTES))


def _retain_head(text: str, max_bytes: int) -> str:
    raw = text.encode(_BYTES)
    if len(raw) <= max_bytes:
        return text
    end = max_bytes
    while end > 0 and (raw[end] & 0xC0) == 0x80:
        end -= 1
    return raw[:end].decode(_BYTES)


def _retain_tail(text: str, max_bytes: int) -> str:
    raw = text.encode(_BYTES)
    if len(raw) <= max_bytes:
        return text
    start = len(raw) - max_bytes
    while start < len(raw) and (raw[start] & 0xC0) == 0x80:
        start += 1
    return raw[start:].decode(_BYTES)


def bound_context_summary(summary: str) -> str:
    return (
        summary
        if len(summary) <= CONTEXT_SUMMARY_MAX_CHARS
        else f"{summary[: CONTEXT_SUMMARY_MAX_CHARS - 1]}…"
    )


def public_job(job: JobView | Mapping[str, Any]) -> dict[str, Any]:
    data = job.to_dict() if isinstance(job, JobView) else dict(job)
    detail = data.get("progress") if data.get("progress") is not None else data.get("detail")
    snapshot: dict[str, Any] = {
        "id": data["id"],
        "kind": data["kind"],
        "label": data["label"],
        "status": data["status"],
        "startedAt": data["startedAt"],
    }
    if detail is not None:
        snapshot["detail"] = detail
    if data.get("finishedAt") is not None:
        snapshot["finishedAt"] = data["finishedAt"]
    return snapshot


def status_line(snapshot: Mapping[str, Any]) -> str:
    detail = snapshot.get("detail")
    return (
        f"[status: {snapshot['status']}, {detail}]"
        if detail is not None
        else f"[status: {snapshot['status']}]"
    )


def render_model_delta(
    chunks: Sequence[JobChunk],
    lossy: bool,
    spill_paths: Sequence[str],
) -> str:
    visible = [chunk for chunk in chunks if chunk.channel != "log"]
    out = "".join(chunk.text for chunk in visible if chunk.channel != "stderr")
    err = "".join(chunk.text for chunk in visible if chunk.channel == "stderr")
    separator = "\n" if out and not out.endswith("\n") else ""
    body = out + (f"{separator}[stderr]\n{err}" if err else "")
    if not lossy and not any(chunk.gap_before for chunk in visible):
        return body
    full = ", ".join(spill_paths) if spill_paths else "(unavailable)"
    notice = f"[some output was dropped from memory; full output: {full}]"
    joiner = "\n" if body and not body.endswith("\n") else ""
    return f"{body}{joiner}{notice}"


def read_body_text(read_chunks: Sequence[JobChunk], lossy: bool, result: str | None, spill_paths: Sequence[str]) -> str:
    delta = render_model_delta(read_chunks, lossy, spill_paths)
    if result is None:
        return delta
    joiner = "\n" if delta and not delta.endswith("\n") else ""
    return f"{delta}{joiner}{result}"


def notice_detail(snapshot: Mapping[str, Any]) -> str:
    label = str(snapshot.get("label", "")).lstrip()
    newline = label.find("\n")
    first = label if newline == -1 else f"{label[:newline]}…"
    return (
        f" ({snapshot['kind']}: {bound_context_summary(first)}) "
        f"finished {status_line(snapshot)}"
    )


def fit_completion_notice(snapshot: Mapping[str, Any]) -> str:
    prefix = f"background job {snapshot['id']}"
    detail = notice_detail(snapshot)
    action = "\nDone; job_output."
    complete = f"{prefix}{detail}. Read its output with job_output."
    max_bytes = snapshot.get("outputLimitBytes")
    if max_bytes is None or _byte_len(complete) <= max_bytes:
        return complete
    omitted = "\n[notice truncated]"
    fixed = f"{prefix}{omitted}{action}"
    fixed_bytes = _byte_len(fixed)
    if fixed_bytes <= max_bytes:
        if fixed_bytes == max_bytes:
            return fixed
        return f"{prefix}{_retain_head(detail, max_bytes - fixed_bytes)}{omitted}{action}"
    compact = f"{prefix}{action}"
    if _byte_len(compact) <= max_bytes:
        return compact
    recovery = "background job ended; use job_list for id."
    if _byte_len(recovery) <= max_bytes:
        return recovery
    return _retain_head("job_list", max_bytes)


def inline_completion_notice(
    snapshot: Mapping[str, Any], output: str, max_bytes: int
) -> str | None:
    head = f"background job {snapshot['id']}{notice_detail(snapshot)}"
    if output == "":
        text = f"{head}. No new output."
    else:
        text = f"{head}. Output:\n{output.rstrip(chr(10))}"
    limit = snapshot.get("outputLimitBytes")
    size = _byte_len(text)
    if size <= max_bytes and (limit is None or size <= limit):
        return text
    return None


def completion_summary(snapshot: Mapping[str, Any]) -> str:
    return bound_context_summary(
        f"{snapshot['kind']} {snapshot['label']} {status_line(snapshot)}"
    )


def is_user_authored(message: Mapping[str, Any]) -> bool:
    source = message.get("source")
    return not isinstance(source, Mapping) or source.get("kind") in (None, "user")


class JobsNotifier:

    def __init__(
        self,
        registry: JobRegistry,
        *,
        agents: Callable[[str], Any | None],
        completion_delivery: str = "wakeup",
        max_consecutive_wakes: int | None = None,
        inline_output_bytes: int = DEFAULT_INLINE_OUTPUT_BYTES,
        logger: logging.Logger | None = None,
    ) -> None:
        if completion_delivery not in ("quiet", "wakeup"):
            raise ValueError(
                "completion_delivery must be 'quiet' or 'wakeup', "
                f"got {completion_delivery!r}"
            )
        if max_consecutive_wakes is not None and (
            isinstance(max_consecutive_wakes, bool)
            or not isinstance(max_consecutive_wakes, int)
            or max_consecutive_wakes < 1
        ):
            raise ValueError(
                "max_consecutive_wakes must be a positive whole number of turns, "
                f"got {max_consecutive_wakes!r}"
            )
        if (
            isinstance(inline_output_bytes, bool)
            or not isinstance(inline_output_bytes, int)
            or inline_output_bytes < 0
        ):
            raise ValueError(
                "inline_output_bytes must be a non-negative integer, "
                f"got {inline_output_bytes!r}"
            )
        self._registry = registry
        self._agents = agents
        self._delivery = completion_delivery
        self._wake_budget = max_consecutive_wakes
        self._inline_bytes = inline_output_bytes
        self._logger = logger or log
        self._lock = threading.RLock()
        self._pending: dict[str, dict[str, Any]] = {}
        self._killed_by_model: set[str] = set()
        self._released: dict[str, dict[str, int]] = {}
        self._suppressed: dict[str, dict[str, Any]] = {}
        self._spent: "weakref.WeakKeyDictionary[Any, int]" = weakref.WeakKeyDictionary()
        self._watched: set[int] = set()
        self._unsubscribe = registry.subscribe(self._on_event)


    def watch_agent(self, agent: Any) -> None:
        with self._lock:
            if id(agent) in self._watched:
                return
            self._watched.add(id(agent))
        agent.inbox.set_claim_listener(
            lambda claimed: self._on_claimed(agent, claimed)
        )

    def _on_claimed(self, agent: Any, claimed: Sequence[Mapping[str, Any]]) -> None:
        if any(is_user_authored(message) for message in claimed):
            with self._lock:
                self._spent.pop(agent, None)

    def close(self) -> None:
        self._unsubscribe()


    def note_model_kill(self, job_id: str) -> None:
        with self._lock:
            self._killed_by_model.add(job_id)

    def undo_model_kill(self, job_id: str) -> None:
        with self._lock:
            self._killed_by_model.discard(job_id)

    def begin_released_read(self, job_id: str) -> Callable[[], None]:
        with self._lock:
            claim = self._released.setdefault(job_id, {"pending": 0})
            claim["pending"] += 1

        def release() -> None:
            with self._lock:
                claim["pending"] -= 1
                if claim["pending"] != 0:
                    return
                self._released.pop(job_id, None)
                pending = self._suppressed.pop(job_id, None)
            if pending is not None:
                self._deliver(pending)

        return release

    def take_pending(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._pending.pop(job_id, None)

    def consume_released(self, job_id: str) -> None:

        with self._lock:
            self._suppressed.pop(job_id, None)


    def _on_event(self, event: Mapping[str, Any], owner_id: str | None) -> None:
        if event.get("type") == "removed":
            job_id = event["job"]["id"]
            with self._lock:
                self._killed_by_model.discard(job_id)
                self._pending.pop(job_id, None)
            return
        if event.get("type") != "settled":
            return
        job_id = event["job"]["id"]
        with self._lock:
            killed = job_id in self._killed_by_model
            self._killed_by_model.discard(job_id)
            released = job_id in self._released
            if not killed and not event.get("awaited") and released:
                self._suppressed[job_id] = dict(event)
                return
        if killed or event.get("awaited"):
            return
        self._deliver(dict(event))

    def _read_body(self, owner_id: str, job_id: str) -> str:
        read = self._registry.read(job_id, owner_id)
        return read_body_text(
            read.chunks, read.lossy, read.result, read.job.spill_paths
        )

    def _deliver(self, event: dict[str, Any]) -> None:
        raw = event["job"]
        snapshot = public_job(raw)
        owner_id = raw.get("owner")
        if event.get("cause") == "teardown" or owner_id is None:
            return
        owner = self._agents(owner_id)
        if owner is None:
            return
        held: str | None = None
        if self._inline_bytes > 0 and raw["output"]["total"] <= self._inline_bytes:
            held = self._read_body(owner_id, snapshot["id"])
        inline = (
            inline_completion_notice(raw, held, self._inline_bytes)
            if held is not None
            else None
        )
        message = {
            "id": uuid.uuid4().hex,
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": inline
                    if inline is not None
                    else fit_completion_notice(raw),
                }
            ],
            "source": {
                "kind": "tool-jobs",
                "form": "notice",
                "summary": completion_summary(snapshot),
            },
        }
        with self._lock:
            self._pending[snapshot["id"]] = {
                "owner": owner_id,
                "messageId": message["id"],
                "inline": inline is not None,
                "held": held,
            }
        if self._delivery == "wakeup" and getattr(owner, "status", None) == "idle":
            budget = self._wake_budget
            if budget is None:
                owner.followup(message)
                return
            with self._lock:
                spent = self._spent.get(owner, 0)
                if spent < budget:
                    self._spent[owner] = spent + 1
                    wake = True
                else:
                    wake = False
            if wake:
                owner.followup(message)
                return
        owner.inject(message)


__all__ = [
    "CONTEXT_SUMMARY_MAX_CHARS",
    "DEFAULT_INLINE_OUTPUT_BYTES",
    "JobsNotifier",
    "bound_context_summary",
    "completion_summary",
    "fit_completion_notice",
    "inline_completion_notice",
    "is_user_authored",
    "notice_detail",
    "public_job",
    "read_body_text",
    "render_model_delta",
    "status_line",
]
