from __future__ import annotations

import logging
import threading
from enum import Enum
from typing import Any

from bookfriend.app.runtime_types import SessionBusy

log = logging.getLogger("bookfriend.app.turn_coordinator")


class TurnPhase(str, Enum):
    IDLE = "idle"
    RESERVING = "reserving"
    RUNNING = "running"
    SETTLING = "settling"
    CLOSED = "closed"


class TurnCoordinator:

    def __init__(self, runtime: Any, hooks: Any) -> None:
        self.runtime = runtime
        self.hooks = hooks
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._phase = TurnPhase.IDLE
        self._closing = False
        self._cancel_requested = False
        self._quota_turn: Any | None = None
        self._turn_number = 0
        self._client_message_id: str | None = None

    @property
    def phase(self) -> TurnPhase:
        with self._lock:
            return self._phase

    @property
    def quota_turn(self) -> Any | None:
        with self._lock:
            return self._quota_turn

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._phase in {
                TurnPhase.RESERVING,
                TurnPhase.RUNNING,
                TurnPhase.SETTLING,
            }

    def claim_submit(self) -> None:
        with self._lock:
            if self._closing or self._phase is TurnPhase.CLOSED:
                raise SessionBusy("session is closed")
            if self._phase is not TurnPhase.IDLE:
                raise SessionBusy("this session is already running a turn")
            self._phase = TurnPhase.RESERVING
            self._cancel_requested = False

    def end_submit(self) -> None:
        with self._lock:
            if self._phase is not TurnPhase.RESERVING:
                return
            self._phase = TurnPhase.IDLE
            self._cancel_requested = False
            self._condition.notify_all()

    def _accepted_message_ids(self) -> set[str]:
        ids: set[str] = set()
        _seq, events = self.runtime.session.snapshot()
        for event in events:
            if event.type == "user/message":
                message_id = event.data.get("id")
                if isinstance(message_id, str) and message_id:
                    ids.add(message_id)
                continue
            if event.type != "agent/inbox/spliced":
                continue
            for message in event.data.get("inserted") or ():
                if not isinstance(message, dict):
                    continue
                message_id = message.get("id")
                if isinstance(message_id, str) and message_id:
                    ids.add(message_id)
        return ids

    def submit(
        self,
        text: str,
        *,
        client_message_id: str | None = None,
        user_id: int | None = None,
        context_error: str = "",
        claimed: bool = False,
    ) -> None:
        clean = text.strip()
        if not clean:
            raise ValueError("text must not be empty")
        if not claimed:
            self.claim_submit()
        reservation: Any | None = None
        accepted = False
        rollback_outcome = "ERROR"
        rollback_reason = "submit_failed_without_usage"
        try:
            with self._lock:
                if self._closing or self._cancel_requested:
                    rollback_outcome = "CANCELLED"
                    rollback_reason = "cancelled_before_turn_started"
                    raise SessionBusy("cancelled before turn started")
            if (
                client_message_id
                and client_message_id in self._accepted_message_ids()
            ):
                raise SessionBusy("该消息已经提交过")
            turn_number = self.runtime._next_turn_number()
            reservation = self.hooks.reserve(
                self.runtime,
                client_message_id=client_message_id,
                user_id=user_id,
                context_error=context_error,
                turn_number=turn_number,
            )
            with self._lock:
                if (
                    self._closing
                    or self._cancel_requested
                    or self._phase is not TurnPhase.RESERVING
                ):
                    rollback_outcome = "CANCELLED"
                    rollback_reason = "cancelled_before_turn_started"
                    accepted = False
                    raise SessionBusy("cancelled before turn started")
                self._phase = TurnPhase.RUNNING
                self._quota_turn = reservation
                self._turn_number = turn_number
                self._client_message_id = client_message_id
                start_renewals = getattr(reservation, "start_renewals", None)
                if callable(start_renewals):
                    start_renewals()
                try:
                    self.runtime._begin_agent_turn(
                        clean,
                        client_message_id,
                        turn_number,
                    )
                except BaseException:
                    self._phase = TurnPhase.SETTLING
                    accepted = False
                    raise
                accepted = True
        except BaseException:
            if not accepted and reservation is not None:
                self._abort_unaccepted(
                    reservation,
                    fallback_outcome=rollback_outcome,
                    fallback_reason=rollback_reason,
                )
            elif not accepted:
                self._reset_idle()
            raise
        finally:
            if not claimed:
                self.end_submit()

    def _abort_unaccepted(
        self,
        reservation: Any | None,
        *,
        fallback_outcome: str,
        fallback_reason: str,
    ) -> None:
        with self._lock:
            self._phase = TurnPhase.SETTLING
            self._quota_turn = reservation
        try:
            if reservation is not None:
                self.hooks.abort(
                    self.runtime,
                    reservation,
                    fallback_outcome=fallback_outcome,
                    fallback_reason=fallback_reason,
                )
        except Exception:
            log.warning(
                "quota rollback failed for session %s",
                self.runtime.session.id,
                exc_info=True,
            )
        finally:
            self._reset_idle()

    def _reset_idle(self) -> None:
        with self._lock:
            self._phase = TurnPhase.IDLE
            self._cancel_requested = False
            self._quota_turn = None
            self._turn_number = 0
            self._client_message_id = None
            self._condition.notify_all()

    def cancel(self) -> bool:
        with self._lock:
            if self._phase in {
                TurnPhase.IDLE,
                TurnPhase.SETTLING,
                TurnPhase.CLOSED,
            }:
                return False
            if self._phase is TurnPhase.RESERVING:
                self._cancel_requested = True
                return True
            agent = self.runtime._agent
            if agent is None or agent.status == "idle":
                return False
            self._cancel_requested = True
        return bool(self.runtime._cancel_agent())

    def on_agent_idle(self) -> None:
        with self._lock:
            active = self._phase is TurnPhase.RUNNING
            if active:
                self._phase = TurnPhase.SETTLING
            elif self._phase is not TurnPhase.IDLE:
                return
        try:
            self.hooks.finish(
                self.runtime,
                fallback_outcome="ERROR",
                fallback_reason="turn_not_started",
            )
        finally:
            if active:
                self._reset_idle()

    def settle_fallback(
        self,
        *,
        fallback_outcome: str = "ERROR",
        fallback_reason: str = "turn_not_started",
    ) -> None:
        with self._lock:
            if self._phase is not TurnPhase.RUNNING:
                return
            self._phase = TurnPhase.SETTLING
        try:
            self.hooks.finish(
                self.runtime,
                fallback_outcome=fallback_outcome,
                fallback_reason=fallback_reason,
            )
        finally:
            self._reset_idle()

    def begin_close(self) -> bool:
        with self._lock:
            if self._phase is TurnPhase.CLOSED:
                return False
            self._closing = True
            if self._phase is TurnPhase.RESERVING:
                self._cancel_requested = True
            agent = self.runtime._agent
            return (
                self._phase is TurnPhase.RUNNING
                and agent is not None
                and agent.status != "idle"
            )

    def finish_close(
        self,
        *,
        fallback_outcome: str = "CANCELLED",
        fallback_reason: str = "runtime_closed_without_usage",
    ) -> None:
        while True:
            active = False
            with self._lock:
                if self._phase is TurnPhase.CLOSED:
                    return
                if self._phase in {TurnPhase.RESERVING, TurnPhase.SETTLING}:
                    self._condition.wait()
                    continue
                if self._phase is TurnPhase.RUNNING:
                    self._phase = TurnPhase.SETTLING
                    active = True
                else:
                    break
            if active:
                try:
                    self.hooks.finish(
                        self.runtime,
                        fallback_outcome=fallback_outcome,
                        fallback_reason=fallback_reason,
                    )
                except Exception:
                    log.warning(
                        "quota settlement failed while closing session %s",
                        self.runtime.session.id,
                        exc_info=True,
                    )
                finally:
                    self._reset_idle()
        with self._lock:
            self._phase = TurnPhase.CLOSED
            self._cancel_requested = False
            self._condition.notify_all()


__all__ = ["TurnCoordinator", "TurnPhase"]
