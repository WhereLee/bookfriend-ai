
from __future__ import annotations

from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any, Callable, Literal, Mapping

JobStatus = Literal["running", "stopping", "completed", "killed", "failed"]
JobSettleCause = Literal["producer", "kill", "teardown"]
JobChannel = Literal["stdout", "stderr", "log"]

TERMINAL_STATUSES = frozenset({"completed", "killed", "failed"})
ACTIVE_STATUSES = frozenset({"running", "stopping"})


def is_terminal(status: str) -> bool:
    return status in TERMINAL_STATUSES


class JobError(Exception):

    def __init__(
        self, message: str, code: str, *, name: str | None = None
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.name = name or "JobError"


@dataclass(frozen=True)
class JobOutcome:

    status: Literal["completed", "killed", "failed"]
    detail: str | None = None
    exit_code: int | None = None
    result: str | None = None


@dataclass(frozen=True)
class JobSourceRead:

    text: str
    next_offset: int
    lossy: bool = False
    spill_path: str | None = None


@dataclass(frozen=True)
class JobOutputSource:

    read: Callable[[int], JobSourceRead]
    channel: str | None = None
    wait: Callable[[float | None], bool] | None = None


@dataclass(frozen=True)
class JobRun:

    done: "Future[JobOutcome]"
    cancel: Callable[[str | None], None]


@dataclass(frozen=True)
class JobSpec:

    kind: str
    label: str
    run: Callable[[Any], JobRun]
    owner: str | None = None
    output_limit_bytes: int | None = None
    output: tuple[JobOutputSource, ...] = ()
    tool_call: Mapping[str, Any] | None = None
    scope: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class JobChunk:

    at: int
    text: str
    channel: str | None = None
    gap_before: bool = False

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"at": self.at, "text": self.text}
        if self.channel is not None:
            data["channel"] = self.channel
        if self.gap_before:
            data["gapBefore"] = True
        return data


@dataclass(frozen=True)
class JobView:

    id: str
    kind: str
    label: str
    owner: str | None
    output_limit_bytes: int | None
    status: str
    progress: str | None
    detail: str | None
    exit_code: int | None
    started_at: int
    finished_at: int | None
    output_total: int
    output_earliest: int
    scope: Mapping[str, Any] | None = None
    spill_paths: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "status": self.status,
            "startedAt": self.started_at,
            "output": {
                "total": self.output_total,
                "earliest": self.output_earliest,
            },
        }
        if self.owner is not None:
            data["owner"] = self.owner
        if self.output_limit_bytes is not None:
            data["outputLimitBytes"] = self.output_limit_bytes
        if self.progress is not None:
            data["progress"] = self.progress
        if self.detail is not None:
            data["detail"] = self.detail
        if self.exit_code is not None:
            data["exitCode"] = self.exit_code
        if self.finished_at is not None:
            data["finishedAt"] = self.finished_at
        if self.scope is not None:
            data["scope"] = dict(self.scope)
        if self.spill_paths:
            data["output"]["spillPaths"] = list(self.spill_paths)
        return data


@dataclass(frozen=True)
class JobRead:

    chunks: tuple[JobChunk, ...]
    lossy: bool
    result: str | None
    job: JobView


@dataclass(frozen=True)
class JobOutputRead:

    chunks: tuple[JobChunk, ...]
    next_offset: int
    lossy: bool


__all__ = [
    "ACTIVE_STATUSES",
    "JobChannel",
    "JobChunk",
    "JobError",
    "JobOutcome",
    "JobOutputRead",
    "JobOutputSource",
    "JobRead",
    "JobRun",
    "JobSettleCause",
    "JobSourceRead",
    "JobSpec",
    "JobStatus",
    "JobView",
    "TERMINAL_STATUSES",
    "is_terminal",
]
