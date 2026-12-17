
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Literal

from .events import validate_event
from .types import SessionEvent, SurfaceOp

TOOL_NOT_STARTED = "TOOL_NOT_STARTED"
TOOL_OUTCOME_UNKNOWN = "TOOL_OUTCOME_UNKNOWN"

OpenTurnCloseCause = Literal["interrupted", "forked"]
OpenTurnRepairStatus = Literal[
    "clean",
    "repaired",
    "missing",
    "torn",
    "busy",
    "unreadable",
]


@dataclass(frozen=True, slots=True)
class OpenTurnRepair:
    session_id: str
    status: OpenTurnRepairStatus
    closers: tuple[SessionEvent, ...] = ()

    @property
    def repaired(self) -> bool:
        return self.status == "repaired"

    @property
    def appended(self) -> int:
        return len(self.closers) if self.status == "repaired" else 0

_CLOSER_TEXT = {
    "interrupted": {
        "started": (
            "The tool call was interrupted after it was recorded, but no result "
            "was durably recorded. Its outcome is unknown. Retry only if the "
            "operation is read-only or idempotent."
        ),
        "not_started": (
            "The tool call was interrupted before it was recorded as started. "
            "Retry it if it is still needed."
        ),
    },
    "forked": {
        "started": (
            "The inherited branch records this tool call starting but not its "
            "result. The parent may have completed it after the fork point. "
            "Retry only if the operation is read-only or idempotent."
        ),
        "not_started": (
            "The inherited branch has no record of this tool call starting. "
            "The parent may have executed it after the fork point. Retry only "
            "if the operation is read-only or idempotent."
        ),
    },
}


class ToolCallRecovery:

    def __init__(self, cause: OpenTurnCloseCause = "interrupted"):
        self.cause = cause
        self._pending: dict[str, dict[str, int | None]] = {}
        self._last: SessionEvent | None = None

    def observe(self, event: SessionEvent) -> None:
        self._last = event
        if event.type in {"turn/start", "turn/end", "step/end"}:
            self._pending.clear()
            return
        if event.type == "assistant/message":
            message = event.data.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, list):
                for block in content:
                    if (
                        isinstance(block, dict)
                        and block.get("type") == "tool-call"
                        and isinstance(block.get("id"), str)
                    ):
                        self._pending[block["id"]] = {
                            "turn": int(event.data.get("turn", 0)),
                            "step": int(event.data.get("step", 0)),
                            "call_seq": None,
                        }
            return
        if event.type == "tool/call":
            call_id = event.data.get("callId")
            if isinstance(call_id, str) and call_id in self._pending:
                self._pending[call_id]["call_seq"] = event.seq
            return
        if event.type == "tool/result":
            message = event.data.get("message")
            call_id = message.get("toolCallId") if isinstance(message, dict) else None
            if (
                event.surface_op is not None
                and event.surface_op.op == "append"
                and isinstance(call_id, str)
            ):
                entry = self._pending.get(call_id)
                if (
                    entry is not None
                    and entry["turn"] == event.data.get("turn")
                    and entry["step"] == event.data.get("step")
                ):
                    self._pending.pop(call_id, None)

    def results(self) -> list[SessionEvent]:
        if self._last is None or not self._pending:
            return []
        seq = self._last.seq + 1
        time = self._last.time
        results: list[SessionEvent] = []
        text = _CLOSER_TEXT[self.cause]
        for call_id, entry in self._pending.items():
            started = entry["call_seq"] is not None
            message = {
                "role": "tool",
                "toolCallId": call_id,
                "isError": True,
                "content": [
                    {
                        "type": "text",
                        "text": text["started"] if started else text["not_started"],
                    }
                ],
            }
            error = (
                {"name": "ToolOutcomeUnknownError", "code": TOOL_OUTCOME_UNKNOWN}
                if started
                else {"name": "ToolNotStartedError", "code": TOOL_NOT_STARTED}
            )
            event = SessionEvent(
                seq=seq,
                time=time,
                type="tool/result",
                data={
                    "turn": int(entry["turn"] or 0),
                    "step": int(entry["step"] or 0),
                    "message": message,
                    "error": error,
                },
                surface_op=SurfaceOp("append"),
                source_event_seqs=(
                    (int(entry["call_seq"]),) if started else ()
                ),
            )
            validate_event(event)
            results.append(event)
            seq += 1
        return results


def open_turn_closers(
    events: Iterable[SessionEvent],
    cause: OpenTurnCloseCause = "interrupted",
) -> list[SessionEvent]:

    event_list = list(events)
    open_turn: int | None = None
    open_step: int | None = None
    recovery = ToolCallRecovery(cause)
    for event in event_list:
        recovery.observe(event)
        if event.type == "turn/start":
            open_turn = int(event.data.get("turn", 0))
            open_step = None
        elif event.type == "turn/end":
            open_turn = None
            open_step = None
        elif event.type == "step/start":
            open_step = int(event.data.get("step", 0))
        elif event.type == "step/end":
            open_step = None

    last = event_list[-1] if event_list else None
    if open_turn is None or last is None:
        return []

    closers = recovery.results()
    seq = last.seq + len(closers) + 1
    time = last.time
    if open_step is not None:
        step_end = SessionEvent(
            seq=seq,
            time=time,
            type="step/end",
            data={"turn": open_turn, "step": open_step},
        )
        validate_event(step_end)
        closers.append(step_end)
        seq += 1
    turn_end = SessionEvent(
        seq=seq,
        time=time,
        type="turn/end",
        data={"turn": open_turn, "reason": {"kind": cause}},
    )
    validate_event(turn_end)
    closers.append(turn_end)
    return closers


def interrupted_turn_closers(events: Iterable[SessionEvent]) -> list[SessionEvent]:
    return open_turn_closers(events, "interrupted")


__all__ = [
    "TOOL_NOT_STARTED",
    "TOOL_OUTCOME_UNKNOWN",
    "OpenTurnCloseCause",
    "OpenTurnRepair",
    "OpenTurnRepairStatus",
    "ToolCallRecovery",
    "interrupted_turn_closers",
    "open_turn_closers",
]
