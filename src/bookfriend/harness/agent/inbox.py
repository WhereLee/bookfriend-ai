
from __future__ import annotations

import logging
import math
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Sequence

from ..callbacks import run_callback
from ..session.payloads import inbox_spliced_data
from ..session.session import Session
from ..session.types import SessionEvent

log = logging.getLogger(__name__)

InboxTarget = Literal["next-turn", "next-step"]
_TARGETS = ("next-turn", "next-step")


def new_user_message(text: str, *, message_id: str | None = None) -> dict[str, Any]:
    return {
        "id": message_id or uuid.uuid4().hex,
        "role": "user",
        "content": [{"type": "text", "text": text}],
    }


def _message_id(message: Any) -> str:
    if not isinstance(message, dict):
        raise ValueError("inbox messages must be objects")
    message_id = message.get("id")
    if not isinstance(message_id, str) or not message_id:
        raise ValueError("inbox messages require a non-empty id")
    if message.get("role") != "user":
        raise ValueError("inbox messages must be user messages")
    return message_id


def _validate_unique(queues: dict[str, list[dict]]) -> None:
    seen: set[str] = set()
    for target in _TARGETS:
        for message in queues[target]:
            message_id = _message_id(message)
            if message_id in seen:
                raise ValueError(f'message "{message_id}" is already pending')
            seen.add(message_id)


@dataclass
class InboxState:
    queues: dict[str, list[dict]] = field(
        default_factory=lambda: {"next-turn": [], "next-step": []}
    )
    claim: dict[str, list[dict]] = field(
        default_factory=lambda: {"pending": [], "interrupted": []}
    )


def _without_message(state: InboxState, message_id: str) -> InboxState | None:
    def keep(messages: list[dict]) -> tuple[list[dict], bool]:
        kept = [
            message for message in messages if _message_id(message) != message_id
        ]
        return kept, len(kept) != len(messages)

    queues: dict[str, list[dict]] = {}
    changed = False
    for target in _TARGETS:
        kept, removed = keep(state.queues[target])
        queues[target] = kept
        changed = changed or removed
    pending, removed_pending = keep(state.claim["pending"])
    interrupted, removed_interrupted = keep(state.claim["interrupted"])
    changed = changed or removed_pending or removed_interrupted
    if not changed:
        return None
    return InboxState(
        queues=queues,
        claim={"pending": pending, "interrupted": interrupted},
    )


class InboxProjection:
    key = "inbox"
    state_version = 1

    def init(self, header, inherited_event_count: int) -> InboxState:
        return InboxState()

    def apply(self, state: InboxState, event: SessionEvent) -> InboxState:
        if event.type == "agent/inbox/spliced":
            return _fold_splice(state, event)
        if event.type == "user/message":
            message_id = event.data.get("id")
            if not isinstance(message_id, str) or not message_id:
                return state
            updated = _without_message(state, message_id)
            return state if updated is None else updated
        if event.type == "step/start":
            if not state.claim["pending"]:
                return state
            return InboxState(
                queues={key: list(value) for key, value in state.queues.items()},
                claim={"pending": [], "interrupted": list(state.claim["interrupted"])},
            )
        if event.type == "turn/end":
            pending = state.claim["pending"]
            interrupted = state.claim["interrupted"]
            if not pending and not interrupted:
                return state
            reason = event.data.get("reason")
            kind = reason.get("kind") if isinstance(reason, dict) else None
            return InboxState(
                queues={key: list(value) for key, value in state.queues.items()},
                claim={
                    "pending": [],
                    "interrupted": list(pending) if kind == "interrupted" else [],
                },
            )
        if event.type == "session/end-seed":
            if event.data.get("inherited") is not True:
                return state
            if not state.claim["pending"] and not state.claim["interrupted"]:
                return state
            return InboxState(
                queues={key: list(value) for key, value in state.queues.items()},
                claim={"pending": [], "interrupted": []},
            )
        return state

    def view(self, state: InboxState) -> dict[str, Any]:
        return {key: list(state.queues[key]) for key in _TARGETS}


def _fold_splice(state: InboxState, event: SessionEvent) -> InboxState:
    data = event.data
    target = data.get("target")
    if target not in _TARGETS:
        raise ValueError(f"invalid persisted inbox target: {target!r}")
    queue = list(state.queues[target])
    start = int(data.get("start", 0))
    removed_count = int(data.get("removedCount", 0) or 0)
    inserted = [dict(message) for message in data.get("inserted", [])]
    if start < 0 or removed_count < 0 or start + removed_count > len(queue):
        raise ValueError(f"invalid persisted inbox splice at seq {event.seq}")
    removed = queue[start : start + removed_count]
    queue[start : start + removed_count] = inserted
    queues = {key: list(value) for key, value in state.queues.items()}
    queues[target] = queue
    _validate_unique(queues)
    discarded_claims = {
        str(message_id) for message_id in data.get("discardedClaimIds", ())
    }
    if not removed:
        if not discarded_claims:
            return InboxState(queues=queues, claim=dict(state.claim))
        pending = [
            message
            for message in state.claim["pending"]
            if _message_id(message) not in discarded_claims
        ]
        interrupted = [
            message
            for message in state.claim["interrupted"]
            if _message_id(message) not in discarded_claims
        ]
        return InboxState(
            queues=queues,
            claim={"pending": pending, "interrupted": interrupted},
        )
    pending = list(state.claim["pending"])
    interrupted = list(state.claim["interrupted"])
    if data.get("outcome") != "canceled":
        pending.extend(removed)
    else:
        discarded = {_message_id(message) for message in removed}
        discarded -= {_message_id(message) for message in inserted}
        pending = [message for message in pending if _message_id(message) not in discarded]
        interrupted = [
            message for message in interrupted if _message_id(message) not in discarded
        ]
    if discarded_claims:
        pending = [
            message
            for message in pending
            if _message_id(message) not in discarded_claims
        ]
        interrupted = [
            message
            for message in interrupted
            if _message_id(message) not in discarded_claims
        ]
    return InboxState(queues=queues, claim={"pending": pending, "interrupted": interrupted})


class AgentInbox:

    def __init__(self, session: Session):
        self._session = session
        self._lock = threading.RLock()
        self._cache: InboxState | None = None
        self._cache_seq = -1
        self._claim_listener: Callable[[Sequence[dict]], None] | None = None
        self.claim_discarded = False
        self._superseded: set[str] = set()

    def set_claim_listener(
        self, listener: Callable[[Sequence[dict]], None] | None
    ) -> Callable[[], None]:

        self._claim_listener = listener

        def remove() -> None:
            if self._claim_listener is listener:
                self._claim_listener = None

        return remove

    def _state(self) -> InboxState:
        with self._session.lock:
            seq = self._session.seq
            if self._cache is not None and self._cache_seq == seq:
                return self._cache
            projection = InboxProjection()
            if self._cache is not None and 0 <= self._cache_seq < seq:
                state = self._cache
                start = self._cache_seq
            else:
                state = projection.init(
                    self._session.header,
                    self._session.inherited_event_count,
                )
                start = 0
            for index in range(start, seq):
                event = self._session.event_at(index)
                if event is None:
                    raise RuntimeError(
                        f"session {self._session.id!r} event {index} is missing"
                    )
                state = projection.apply(state, event)
            self._cache = state
            self._cache_seq = seq
            return state

    @property
    def next_turn(self) -> tuple[dict, ...]:
        with self._lock:
            return tuple(self._state().queues["next-turn"])

    @property
    def next_step(self) -> tuple[dict, ...]:
        with self._lock:
            return tuple(self._state().queues["next-step"])

    @property
    def has_pending(self) -> bool:
        with self._lock:
            state = self._state()
            return bool(state.queues["next-turn"] or state.queues["next-step"])

    def splice(
        self,
        target: InboxTarget,
        start: int,
        delete_count: int,
        inserted: list[dict],
        *,
        discard_removed: bool,
    ) -> list[dict]:
        with self._lock, self._session.lock:
            if target not in _TARGETS:
                raise ValueError(f"unsupported inbox target: {target!r}")
            state = self._state()
            queue = state.queues[target]
            offset = int(start)
            if math.isnan(float(offset)):
                offset = 0
            actual_start = (
                max(len(queue) + offset, 0) if offset < 0 else min(offset, len(queue))
            )
            actual_delete = min(max(int(delete_count), 0), len(queue) - actual_start)
            if actual_delete == 0 and not inserted:
                return []
            for message in inserted:
                _message_id(message)
            preview = {key: list(value) for key, value in state.queues.items()}
            preview[target] = (
                queue[:actual_start]
                + [dict(message) for message in inserted]
                + queue[actual_start + actual_delete :]
            )
            _validate_unique(preview)
            event = self._session.append(
                "agent/inbox/spliced",
                inbox_spliced_data(
                    target,
                    actual_start,
                    inserted,
                    removed_count=actual_delete,
                    discarded=discard_removed,
                ),
            )
            self._cache = InboxProjection().apply(state, event)
            self._cache_seq = event.seq + 1
            return state.queues[target][actual_start : actual_start + actual_delete]

    def append(self, target: InboxTarget, message: dict) -> None:
        with self._lock:
            self.splice(
                target,
                len(self._state().queues[target]),
                0,
                [message],
                discard_removed=False,
            )

    def prepend(self, target: InboxTarget, message: dict) -> None:
        with self._lock:
            self.splice(target, 0, 0, [message], discard_removed=False)

    def claim(self, target: InboxTarget, turn: int) -> list[dict]:
        with self._lock:
            self.claim_discarded = False
            claimed = self.splice(
                "next-step", 0, len(self.next_step), [], discard_removed=False
            )
            if target == "next-turn":
                claimed.extend(
                    self.splice("next-turn", 0, 1, [], discard_removed=False)
                )
            pending = {
                _message_id(message)
                for message in self._state().claim["pending"]
            }
            self._superseded &= pending
            listener = self._claim_listener
        if listener is not None:
            run_callback(
                listener,
                tuple(claimed),
                label="inbox claim listener",
                logger=log,
            )
        return claimed

    def remove(self, message_id: str) -> bool:

        with self._lock:
            for target in _TARGETS:
                queue = self._state().queues[target]
                for index, message in enumerate(queue):
                    if _message_id(message) == message_id:
                        self.splice(
                            target, index, 1, [], discard_removed=False
                        )
                        return True
            return False

    def return_claims(self, *, force: bool = False) -> None:
        with self._lock:
            if force or not self.claim_discarded:
                self._return_claim("pending")

    def restore_interrupted(self) -> None:
        with self._lock:
            self._return_claim("interrupted")

    def _return_claim(self, source: str) -> None:
        state = self._state()
        claims = state.claim[source]
        if not claims:
            return
        queued = {
            _message_id(message)
            for message in (*state.queues["next-turn"], *state.queues["next-step"])
        }
        superseded = self._superseded if source == "pending" else frozenset()
        restored = [
            message
            for message in claims
            if _message_id(message) not in queued
            and _message_id(message) not in superseded
        ]
        if restored:
            self.splice("next-turn", 0, 0, restored, discard_removed=False)

    def clear(self, *, keep_ids: frozenset[str] = frozenset()) -> None:
        with self._lock:
            self.claim_discarded = not keep_ids
            state = self._state()
            for target in _TARGETS:
                queue = state.queues[target]
                if not queue:
                    continue
                keep = [
                    message
                    for message in queue
                    if _message_id(message) in keep_ids
                ]
                if len(keep) == len(queue):
                    continue
                self.splice(
                    target,
                    0,
                    len(queue),
                    keep,
                    discard_removed=True,
                )

    def pending_claim_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(
                _message_id(message)
                for message in self._state().claim["pending"]
            )

    def commit_claims(self, *, persist: bool = True) -> None:
        with self._lock:
            self.claim_discarded = True
            state = self._state()
            pending = state.claim["pending"]
            if not pending:
                return
            ids = [_message_id(message) for message in pending]
            self._superseded.update(ids)
            if not persist:
                return
            event = self._session.append(
                "agent/inbox/spliced",
                inbox_spliced_data("next-turn", 0, (), discarded_claim_ids=ids),
            )
            self._cache = InboxProjection().apply(state, event)
            self._cache_seq = event.seq + 1


__all__ = [
    "AgentInbox",
    "InboxProjection",
    "InboxState",
    "InboxTarget",
    "new_user_message",
]
