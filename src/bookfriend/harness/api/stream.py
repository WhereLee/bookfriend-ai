
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .protocol import PROJECTION_KEYS


class StreamProtocolError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class ProjectionStream:

    stream_id: str
    generation: int = 0
    state: str = "idle"
    last_seq: int = 0
    applied: dict[str, Any] = field(default_factory=dict)
    pending_snapshot: dict[str, Any] | None = None
    pending_generation: int = 0
    gap_after: int | None = None

    def _check_stream(self, frame: dict[str, Any]) -> None:
        if frame.get("streamId") != self.stream_id:
            raise StreamProtocolError(
                "PROTOCOL_ERROR", "frame belongs to another stream"
            )

    def _frame_int(self, frame: dict[str, Any], name: str) -> int:
        value = frame.get(name)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise StreamProtocolError(
                "PROTOCOL_ERROR",
                f"{name} must be a non-negative integer",
            )
        return value

    @staticmethod
    def _validate_snapshot(snapshot: Any) -> None:
        if not isinstance(snapshot, dict):
            raise StreamProtocolError(
                "PROTOCOL_ERROR", "open snapshot must be an object"
            )
        seq = snapshot.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
            raise StreamProtocolError(
                "PROTOCOL_ERROR",
                "open snapshot must carry a non-negative integer seq",
            )
        projections = snapshot.get("projections")
        if not isinstance(projections, dict):
            raise StreamProtocolError(
                "PROTOCOL_ERROR", "open snapshot projections must be an object"
            )
        for key, entry in projections.items():
            if key not in PROJECTION_KEYS:
                raise StreamProtocolError(
                    "PROTOCOL_ERROR", "snapshot key is outside the contract"
                )
            if not isinstance(entry, dict) or "value" not in entry:
                raise StreamProtocolError(
                    "PROTOCOL_ERROR",
                    "snapshot projection entries must carry a value",
                )

    def open(self, frame: dict[str, Any]) -> None:
        self._check_stream(frame)
        generation = self._frame_int(frame, "generation")
        if generation < self.generation:
            raise StreamProtocolError(
                "STALE_GENERATION", "open generation is older than current"
            )
        if generation == self.generation and self.state != "idle":
            raise StreamProtocolError(
                "PROTOCOL_ERROR", "duplicate open for the current generation"
            )
        snapshot = frame.get("snapshot")
        self._validate_snapshot(snapshot)
        self.pending_snapshot = snapshot
        self.pending_generation = generation
        self.gap_after = None
        self.state = "awaiting_accept"

    def accept(self, frame: dict[str, Any]) -> None:
        self._check_stream(frame)
        if self.state != "awaiting_accept" or self.pending_snapshot is None:
            raise StreamProtocolError(
                "PROTOCOL_ERROR", "accept without a pending baseline"
            )
        generation = self._frame_int(frame, "generation")
        if generation != self.pending_generation:
            raise StreamProtocolError(
                "PROTOCOL_ERROR", "accept generation does not match baseline"
            )
        snapshot = self.pending_snapshot
        seq = int(snapshot["seq"])
        if self._frame_int(frame, "seq") != seq:
            raise StreamProtocolError(
                "PROTOCOL_ERROR", "accept seq does not match baseline seq"
            )
        self.applied = {
            key: entry["value"]
            for key, entry in snapshot["projections"].items()
        }
        self.generation = generation
        self.last_seq = seq
        self.pending_snapshot = None
        self.pending_generation = 0
        self.state = "live"

    def item(self, frame: dict[str, Any]) -> str:
        self._check_stream(frame)
        generation = self._frame_int(frame, "generation")
        known_generation = max(self.generation, self.pending_generation)
        if generation < known_generation:
            return "stale_generation"
        if generation > known_generation:
            raise StreamProtocolError(
                "PROTOCOL_ERROR", "item arrived before its baseline"
            )
        if self.state == "idle":
            raise StreamProtocolError(
                "PROTOCOL_ERROR", "item arrived before a baseline"
            )
        if self.state == "awaiting_accept":
            raise StreamProtocolError(
                "PROTOCOL_ERROR", "item arrived before baseline accept"
            )
        if self.state == "gap":
            raise StreamProtocolError(
                "SEQ_GAP", "stream must be repaired before applying items"
            )
        if self.state in {"ended", "error"}:
            raise StreamProtocolError(
                "PROTOCOL_ERROR", "stream is already closed"
            )
        seq = self._frame_int(frame, "seq")
        if seq <= self.last_seq:
            return "stale"
        if seq > self.last_seq + 1:
            self.state = "gap"
            self.gap_after = self.last_seq
            return f"repair:{self.last_seq}"
        patches = frame.get("patches")
        if not isinstance(patches, list):
            raise StreamProtocolError(
                "PROTOCOL_ERROR", "item.patches must be an array"
            )
        self._apply(patches)
        self.last_seq = seq
        return "applied"

    def repair(self, frame: dict[str, Any]) -> None:
        self._check_stream(frame)
        if self._frame_int(frame, "generation") != self.generation:
            raise StreamProtocolError(
                "STALE_GENERATION", "repair page generation mismatch"
            )
        if self.state != "gap":
            raise StreamProtocolError(
                "PROTOCOL_ERROR", "repair requires an observed seq gap"
            )
        seq = self._frame_int(frame, "seq")
        if seq < self.last_seq:
            raise StreamProtocolError(
                "STALE_CURSOR", "repair page is older than applied state"
            )
        patches = frame.get("patches")
        if not isinstance(patches, list):
            raise StreamProtocolError(
                "PROTOCOL_ERROR", "repair.patches must be an array"
            )
        covered = {
            patch.get("key")
            for patch in patches
            if isinstance(patch, dict)
        }
        missing = set(self.applied) - covered
        if missing:
            raise StreamProtocolError(
                "PROTOCOL_ERROR",
                "repair page does not cover applied projections: "
                + ", ".join(sorted(missing)),
            )
        self._apply(patches)
        self.last_seq = seq
        self.gap_after = None
        self.state = "live"

    def end(self, frame: dict[str, Any]) -> None:
        self._check_stream(frame)
        generation = self._frame_int(frame, "generation")
        known = max(self.generation, self.pending_generation)
        if generation < known:
            return
        if generation > known:
            raise StreamProtocolError(
                "PROTOCOL_ERROR", "end arrived before its baseline"
            )
        self.state = "ended"

    def error(self, frame: dict[str, Any]) -> None:
        self._check_stream(frame)
        generation = self._frame_int(frame, "generation")
        known = max(self.generation, self.pending_generation)
        if generation < known:
            return
        if generation > known:
            raise StreamProtocolError(
                "PROTOCOL_ERROR", "error arrived before its baseline"
            )
        payload = frame.get("error")
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("code"), str)
            or not payload.get("code")
        ):
            raise StreamProtocolError(
                "PROTOCOL_ERROR", "error frame must carry a code"
            )
        self.state = "error"
        raise StreamProtocolError(
            payload["code"], str(payload.get("message") or "")
        )

    def _apply(self, patches: list[dict[str, Any]]) -> None:
        validated: list[tuple[str, Any]] = []
        for patch in patches:
            key = patch.get("key")
            if not isinstance(key, str) or key not in PROJECTION_KEYS:
                raise StreamProtocolError(
                    "PROTOCOL_ERROR", "patch key is outside the contract"
                )
            if "value" not in patch:
                raise StreamProtocolError(
                    "PROTOCOL_ERROR", "patch is missing its value"
                )
            validated.append((key, patch["value"]))
        for key, value in validated:
            self.applied[key] = value


__all__ = ["ProjectionStream", "StreamProtocolError"]
