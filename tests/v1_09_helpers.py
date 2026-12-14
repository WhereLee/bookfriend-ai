from __future__ import annotations

import threading
import time
from concurrent.futures import Future
from typing import Any, Sequence

from bookfriend.harness.agent.inbox import AgentInbox
from bookfriend.harness.jobs import (
    JobOutcome,
    JobOutputSource,
    JobRun,
    JobSourceRead,
)
from bookfriend.harness.session import Session, SessionHeader


def wait_until(predicate, timeout: float = 5.0, label: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError(f"timed out waiting for {label}")


class FakeAgent:

    def __init__(self, session_id: str, status: str = "idle") -> None:
        self.id = session_id
        self.session = Session(SessionHeader(id=session_id, created_at=1))
        self.inbox = AgentInbox(self.session)
        self._status = status
        self.followups: list[dict[str, Any]] = []
        self.injects: list[dict[str, Any]] = []

    @property
    def status(self) -> str:
        return self._status

    @status.setter
    def status(self, value: str) -> None:
        self._status = value

    def followup(self, message: dict[str, Any]) -> None:
        self.followups.append(message)
        self.inbox.append("next-turn", message)

    def inject(self, message: dict[str, Any]) -> None:
        self.injects.append(message)
        self.inbox.append("next-step", message)


def instant_producer(
    *,
    outcome: JobOutcome | None = None,
    chunks: Sequence[tuple[str, "str | None"]] = (),
    progress: str | None = None,
    staged: bool = False,
    reject: BaseException | None = None,
):

    def run(handle):
        if staged:
            for text, channel in chunks:
                handle.append(text, channel=channel)
            if progress is not None:
                handle.update_progress(progress)
        done: Future[JobOutcome] = Future()
        cancel_log: list[str | None] = []

        def cancel(reason: str | None) -> None:
            cancel_log.append(reason)

        if reject is not None:
            done.set_exception(reject)
        else:
            done.set_result(outcome or JobOutcome(status="completed"))
        return JobRun(done=done, cancel=cancel)

    return run


def gated_producer(
    gate: threading.Event,
    *,
    outcome: JobOutcome | None = None,
    chunks: Sequence[tuple[str, "str | None"]] = (),
    progress: str | None = None,
    kill_outcome: JobOutcome | None = None,
    delay: float = 0.0,
):

    def run(handle):
        state = {"reason": None}
        done: Future[JobOutcome] = Future()
        stop = threading.Event()

        def cancel(reason: str | None) -> None:
            state["reason"] = reason
            stop.set()

        def work() -> None:
            try:
                if delay:
                    time.sleep(delay)
                for text, channel in chunks:
                    handle.append(text, channel=channel)
                if progress is not None:
                    handle.update_progress(progress)
                while not gate.is_set() and not stop.is_set():
                    stop.wait(0.01)
                if state["reason"] is not None:
                    done.set_result(
                        kill_outcome
                        or JobOutcome(
                            status="killed", detail="signal: SIGTERM", exit_code=-15
                        )
                    )
                else:
                    done.set_result(outcome or JobOutcome(status="completed"))
            except BaseException as error:
                if not done.done():
                    done.set_exception(error)

        threading.Thread(target=work, daemon=True).start()
        return JobRun(done=done, cancel=cancel)

    return run


def buffer_source(text: str, channel: str | None = None) -> JobOutputSource:

    def read(from_byte: int) -> JobSourceRead:
        raw = text.encode("utf-8")
        data = raw[from_byte:].decode("utf-8")
        return JobSourceRead(text=data, next_offset=len(raw))

    return JobOutputSource(read=read, channel=channel)


def failing_source() -> JobOutputSource:
    def read(from_byte: int) -> JobSourceRead:
        raise RuntimeError("source exploded")

    return JobOutputSource(read=read, channel=None)


def events_of(session: Session, event_type: str) -> list[Any]:
    return [event for event in session.events if event.type == event_type]


def collect_events(registry) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    registry.subscribe(lambda event, _owner: seen.append(event))
    return seen


def user_message(message_id: str, text: str) -> dict[str, Any]:
    return {
        "id": message_id,
        "role": "user",
        "content": [{"type": "text", "text": text}],
    }


def all_inbox_messages(agent: FakeAgent) -> list[dict[str, Any]]:
    return list(agent.inbox.next_turn) + list(agent.inbox.next_step)
