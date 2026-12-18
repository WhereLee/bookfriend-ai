from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from ..harness.llm.cancel import CancelToken
from ..harness.session import now_ms
from ..harness.tools.approval import ApprovalOutcome, ApprovalRequest


@dataclass
class PendingApproval:
    id: str
    session_id: str
    call_id: str
    tool_name: str
    arguments: dict[str, Any]
    reason: str | None
    side_effects: dict[str, Any]
    created_at: int
    event: threading.Event = field(
        default_factory=threading.Event, repr=False, compare=False
    )
    outcome: ApprovalOutcome | None = field(default=None, repr=False, compare=False)
    resolved_at: int | None = None

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "sessionId": self.session_id,
            "callId": self.call_id,
            "toolName": self.tool_name,
            "arguments": self.arguments,
            "reason": self.reason,
            "sideEffects": self.side_effects,
            "createdAt": self.created_at,
        }


class LocalApprovalBroker:
    def __init__(self, publish: Callable[[str, dict[str, Any]], None]) -> None:
        self._publish = publish
        self._lock = threading.RLock()
        self._pending: dict[str, PendingApproval] = {}
        self._session_resolver: Callable[[str], str] | None = None

    def set_session_resolver(
        self, resolver: Callable[[str], str] | None
    ) -> None:
        self._session_resolver = resolver

    def request(self, request: ApprovalRequest) -> ApprovalOutcome:
        session_id = request.session_id or "__unknown__"
        if self._session_resolver is not None:
            session_id = self._session_resolver(session_id)
        entry = PendingApproval(
            id=f"apr_{uuid.uuid4().hex}",
            session_id=session_id,
            call_id=request.call_id,
            tool_name=request.tool_name,
            arguments=dict(request.arguments),
            reason=request.reason,
            side_effects=dict(request.side_effects or {}),
            created_at=now_ms(),
        )
        with self._lock:
            self._pending[entry.id] = entry
        self._publish(
            session_id,
            {
                "type": "approval",
                "sessionId": session_id,
                "approval": entry.public(),
            },
        )
        cancel = request.cancel
        remove_cancel: Callable[[], None] | None = None
        if isinstance(cancel, CancelToken):
            remove_cancel = cancel.add_callback(
                lambda: self._resolve_entry(entry, "cancelled")
            )
        try:
            entry.event.wait()
            return entry.outcome or "cancelled"
        finally:
            if remove_cancel is not None:
                remove_cancel()
            with self._lock:
                self._pending.pop(entry.id, None)

    def _resolve_entry(
        self, entry: PendingApproval, outcome: ApprovalOutcome
    ) -> bool:
        with self._lock:
            if entry.outcome is not None:
                return False
            if self._pending.get(entry.id) is not entry:
                return False
            entry.outcome = outcome
            entry.resolved_at = now_ms()
            self._pending.pop(entry.id, None)
        entry.event.set()
        self._publish(
            entry.session_id,
            {
                "type": "approval_resolved",
                "sessionId": entry.session_id,
                "approvalId": entry.id,
                "callId": entry.call_id,
                "toolName": entry.tool_name,
                "outcome": outcome,
            },
        )
        return True

    def resolve(
        self,
        session_id: str,
        approval_id: str,
        decision: str,
    ) -> ApprovalOutcome | None:
        if decision not in {"allow", "reject"}:
            raise ValueError("decision must be allow or reject")
        outcome = "allow_once" if decision == "allow" else "rejected"
        with self._lock:
            entry = self._pending.get(approval_id)
        if entry is None or entry.session_id != session_id:
            return None
        if not self._resolve_entry(entry, outcome):
            return None
        return outcome

    def pending(self, session_id: str) -> list[dict[str, Any]]:
        with self._lock:
            entries = [
                entry
                for entry in self._pending.values()
                if entry.session_id == session_id
            ]
        entries.sort(key=lambda item: item.created_at)
        return [entry.public() for entry in entries]

    def cancel_session(self, session_id: str) -> int:
        with self._lock:
            entries = [
                entry
                for entry in self._pending.values()
                if entry.session_id == session_id
            ]
        count = 0
        for entry in entries:
            if self._resolve_entry(entry, "cancelled"):
                count += 1
        return count

    def cancel_all(self) -> int:
        with self._lock:
            entries = list(self._pending.values())
        count = 0
        for entry in entries:
            if self._resolve_entry(entry, "cancelled"):
                count += 1
        return count


__all__ = ["LocalApprovalBroker", "PendingApproval"]
