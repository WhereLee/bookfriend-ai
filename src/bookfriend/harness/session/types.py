
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

SESSION_FORMAT_VERSION = 1


class FrozenDict(dict):

    def _immutable(self, *args: object, **kwargs: object) -> None:
        raise TypeError("session event data is immutable")

    __setitem__ = _immutable
    __delitem__ = _immutable
    clear = _immutable
    pop = _immutable
    popitem = _immutable
    setdefault = _immutable
    update = _immutable
    __ior__ = _immutable


class FrozenList(list):

    def _immutable(self, *args: object, **kwargs: object) -> None:
        raise TypeError("session event data is immutable")

    __setitem__ = _immutable
    __delitem__ = _immutable
    append = _immutable
    clear = _immutable
    extend = _immutable
    insert = _immutable
    pop = _immutable
    remove = _immutable
    reverse = _immutable
    sort = _immutable
    __iadd__ = _immutable
    __imul__ = _immutable


def freeze_json(value: Any) -> Any:

    if isinstance(value, FrozenDict | FrozenList):
        return value
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TypeError("non-finite numbers are not JSON")
        if value == 0.0 and math.copysign(1.0, value) < 0:
            raise TypeError("negative zero is not canonical JSON")
        return value
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        frozen: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("JSON object keys must be strings")
            frozen[key] = freeze_json(item)
        return FrozenDict(frozen)
    if isinstance(value, (list, tuple)):
        return FrozenList(freeze_json(item) for item in value)
    raise TypeError(f"{type(value).__name__} is not lossless JSON")

KNOWN_SESSION_EVENT_TYPES = frozenset(
    {
        "turn/start",
        "turn/end",
        "step/start",
        "step/end",
        "user/message",
        "developer/message",
        "system/message",
        "assistant/message",
        "assistant/attempt",
        "assistant/stream",
        "tool/call",
        "tool/result",
        "request/header",
        "request/context",
        "session/end-seed",
        "agent/inbox/spliced",
        "llm/retry",
        "llm/retry-started",
        "approval/asked",
        "approval/decided",
        "ask/request",
        "ask/resolved",
        "compaction/start",
        "compaction/summary",
        "compaction/end",
        "compaction/prune",
        "subagent/catalog",
        "subagent/descriptor",
        "subagent/start",
        "subagent/end",
        "job/registered",
        "job/settled",
        "citation/attached",
    }
)

SURFACE_EVENT_TYPES = frozenset(
    {
        "system/message",
        "developer/message",
        "user/message",
        "assistant/message",
        "tool/result",
    }
)

TURN_END_KINDS = frozenset(
    {"completed", "aborted", "blocked", "error", "max-tokens", "interrupted", "forked"}
)

SUBAGENT_STOP_REASONS = frozenset(
    {"completed", "aborted", "error", "max-tokens", "refusal"}
)

SURFACE_OPS = frozenset({"append", "replace"})


class SessionError(Exception):
    pass


class SessionValidationError(SessionError, ValueError):
    pass


class UnknownSessionEventTypeError(SessionValidationError):
    pass


class CorruptSessionError(SessionError):
    pass


class UnsupportedSessionVersionError(CorruptSessionError):
    pass


class SessionNotFoundError(SessionError, FileNotFoundError):
    pass


class SessionAlreadyExistsError(SessionError, FileExistsError):
    pass


class SessionAlreadyOwnedError(SessionError):
    pass


class SessionReadOnlyError(SessionError):
    pass


class SessionClosedError(SessionError):
    pass


@dataclass(frozen=True)
class SurfaceOp:

    op: str
    start_seq: int | None = None
    end_seq: int | None = None

    def __post_init__(self) -> None:
        if self.op not in SURFACE_OPS:
            raise SessionValidationError(f"unsupported surface op: {self.op!r}")
        if self.op == "append":
            if self.start_seq is not None or self.end_seq is not None:
                raise SessionValidationError("append must not carry a range")
            return
        if self.start_seq is None or self.end_seq is None:
            raise SessionValidationError("replace requires start_seq and end_seq")
        if self.start_seq < 0 or self.end_seq < 0:
            raise SessionValidationError("replace range must be non-negative")

    def to_record(self) -> str | dict[str, Any]:
        if self.op == "append":
            return "append"
        return {
            "op": "replace",
            "startSeq": self.start_seq,
            "endSeq": self.end_seq,
        }

    @classmethod
    def from_record(cls, record: Any) -> "SurfaceOp":
        if record == "append":
            return cls("append")
        if not isinstance(record, dict):
            raise SessionValidationError("surfaceOp must be 'append' or an object")
        op = str(record.get("op", ""))
        if op == "append":
            return cls("append")
        try:
            return cls(
                op=op,
                start_seq=int(record["startSeq"]),
                end_seq=int(record["endSeq"]),
            )
        except KeyError as exc:
            raise SessionValidationError(
                "replace surfaceOp requires startSeq and endSeq"
            ) from exc


@dataclass(frozen=True)
class SessionHeader:

    id: str
    created_at: int
    version: int = SESSION_FORMAT_VERSION
    cwd: str | None = None
    parent_session: str | None = None
    is_seeded: bool = False
    origin: str | None = None
    delegation_depth: int = 0
    agent_preset: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id:
            raise SessionValidationError("session id must not be empty")
        if self.created_at < 0:
            raise SessionValidationError("created_at must be non-negative")
        if self.version != SESSION_FORMAT_VERSION:
            raise UnsupportedSessionVersionError(
                f"unsupported session version: {self.version}"
            )
        if self.origin not in (None, "subagent", "side"):
            raise SessionValidationError(f"unsupported origin: {self.origin!r}")
        if self.delegation_depth < 0:
            raise SessionValidationError("delegation_depth must be non-negative")
        if not isinstance(self.metadata, dict):
            raise SessionValidationError("header metadata must be an object")
        object.__setattr__(self, "metadata", freeze_json(self.metadata))

    def to_record(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "version": self.version,
            "id": self.id,
            "createdAt": self.created_at,
            "isSeeded": self.is_seeded,
            "delegationDepth": self.delegation_depth,
            "agentPreset": self.agent_preset,
            "metadata": self.metadata,
        }
        if self.cwd is not None:
            record["cwd"] = self.cwd
        if self.parent_session is not None:
            record["parentSession"] = self.parent_session
        if self.origin is not None:
            record["origin"] = self.origin
        return record

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "SessionHeader":
        if not isinstance(record, dict):
            raise SessionValidationError("session header must be an object")
        origin = record.get("origin")
        return cls(
            id=str(record["id"]),
            created_at=int(record["createdAt"]),
            version=int(record.get("version", SESSION_FORMAT_VERSION)),
            cwd=str(record["cwd"]) if record.get("cwd") is not None else None,
            parent_session=(
                str(record["parentSession"])
                if record.get("parentSession") is not None
                else None
            ),
            is_seeded=bool(record.get("isSeeded", False)),
            origin=str(origin) if origin is not None else None,
            delegation_depth=int(record.get("delegationDepth", 0)),
            agent_preset=str(record.get("agentPreset", "")),
            metadata=dict(record.get("metadata") or {}),
        )


@dataclass(frozen=True)
class SessionEvent:

    seq: int
    time: int
    type: str
    data: dict[str, Any]
    surface_op: SurfaceOp | None = None
    source_event_seqs: tuple[int, ...] = ()
    ignorable: bool = False

    def __post_init__(self) -> None:
        if self.seq < 0:
            raise SessionValidationError("seq must be non-negative")
        if self.time < 0:
            raise SessionValidationError("time must be non-negative")
        if not self.type:
            raise SessionValidationError("event type must not be empty")
        if self.surface_op is not None and not isinstance(self.surface_op, SurfaceOp):
            raise SessionValidationError("surface_op must be a SurfaceOp")
        if not isinstance(self.ignorable, bool):
            raise SessionValidationError("ignorable must be a boolean")
        if any(seq < 0 for seq in self.source_event_seqs):
            raise SessionValidationError("source_event_seqs must be non-negative")
        if len(set(self.source_event_seqs)) != len(self.source_event_seqs):
            raise SessionValidationError("source_event_seqs must be unique")
        if self.type in SURFACE_EVENT_TYPES and self.surface_op is None:
            raise SessionValidationError(
                f"{self.type} requires a surface operation"
            )
        if self.type not in SURFACE_EVENT_TYPES and (
            self.surface_op is not None or self.source_event_seqs
        ):
            raise SessionValidationError(
                f"{self.type} must not carry surface metadata"
            )
        if not isinstance(self.data, dict):
            raise SessionValidationError("event data must be an object")
        object.__setattr__(self, "data", freeze_json(self.data))

    def to_record(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "seq": self.seq,
            "time": self.time,
            "type": self.type,
            "data": self.data,
        }
        if self.surface_op is not None:
            record["surfaceOp"] = self.surface_op.to_record()
        if self.source_event_seqs:
            record["sourceEventSeqs"] = list(self.source_event_seqs)
        if self.ignorable:
            record["ignorable"] = True
        return record

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "SessionEvent":
        if not isinstance(record, dict):
            raise SessionValidationError("session event must be an object")
        surface = record.get("surfaceOp")
        ignorable = record.get("ignorable", False)
        if not isinstance(ignorable, bool):
            raise SessionValidationError("ignorable must be a boolean")
        source = record.get("sourceEventSeqs") or ()
        if not isinstance(source, list | tuple):
            raise SessionValidationError("sourceEventSeqs must be an array")
        return cls(
            seq=int(record["seq"]),
            time=int(record["time"]),
            type=str(record["type"]),
            data=dict(record.get("data") or {}),
            surface_op=SurfaceOp.from_record(surface)
            if surface is not None
            else None,
            source_event_seqs=tuple(int(item) for item in source),
            ignorable=ignorable,
        )


@dataclass(frozen=True)
class EventInput:

    type: str
    data: dict[str, Any]
    surface_op: SurfaceOp | None = None
    source_event_seqs: tuple[int, ...] = ()
    ignorable: bool = False
    time: int | None = None


@dataclass(frozen=True)
class SessionStat:

    id: str
    header: SessionHeader
    event_count: int
    updated_at: int

    def to_record(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "header": self.header.to_record(),
            "eventCount": self.event_count,
            "updatedAt": self.updated_at,
        }


__all__ = [
    "FrozenDict",
    "FrozenList",
    "KNOWN_SESSION_EVENT_TYPES",
    "SESSION_FORMAT_VERSION",
    "SURFACE_EVENT_TYPES",
    "SURFACE_OPS",
    "SUBAGENT_STOP_REASONS",
    "TURN_END_KINDS",
    "CorruptSessionError",
    "EventInput",
    "freeze_json",
    "SessionAlreadyExistsError",
    "SessionAlreadyOwnedError",
    "SessionClosedError",
    "SessionError",
    "SessionEvent",
    "SessionHeader",
    "SessionNotFoundError",
    "SessionReadOnlyError",
    "SessionStat",
    "SessionValidationError",
    "SurfaceOp",
    "UnknownSessionEventTypeError",
    "UnsupportedSessionVersionError",
]
