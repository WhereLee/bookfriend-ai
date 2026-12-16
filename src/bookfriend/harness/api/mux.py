
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from .controller import HarnessSessionService, ServiceError
from .protocol import (
    ProtocolError,
    decode_client_frame,
    end_frame,
    error_frame,
    item_frame,
    open_frame,
)


@dataclass
class StreamHandle:
    stream_id: str
    session_id: str
    generation: int
    keys: tuple[str, ...] | None = None
    last_entries: dict[str, dict[str, Any]] = field(default_factory=dict)
    baseline_seq: int = 0
    last_seq: int = 0
    accepted: bool = False
    release: Callable[[], None] | None = None
    live: bool = False


class MuxConnection:

    def __init__(
        self,
        service: HarnessSessionService,
        principal: str = "owner",
        *,
        max_streams: int = 64,
    ) -> None:
        self.service = service
        self.principal = principal
        self.max_streams = max(1, int(max_streams))
        self.generation = service.next_generation()
        self._streams: dict[str, StreamHandle] = {}

    @property
    def streams(self) -> tuple[StreamHandle, ...]:
        return tuple(self._streams.values())

    def _fail(
        self, stream_id: str, code: str, message: str
    ) -> dict[str, Any]:
        return error_frame(
            stream_id, self.generation, code, message
        )

    def handle(self, raw: Any) -> list[dict[str, Any]]:
        try:
            frame = decode_client_frame(raw)
        except ProtocolError as error:
            return [
                self._fail("", error.code, error.message)
            ]
        kind = frame["type"]
        if kind == "open":
            return self._open(frame)
        if kind == "cancel":
            return self._cancel(frame)
        return self._accept(frame)

    def _open(self, frame: dict[str, Any]) -> list[dict[str, Any]]:
        stream_id = frame["streamId"]
        session_id = frame["sessionId"]
        if not self.service.authorize(self.principal, session_id, "stream"):
            return [
                self._fail(stream_id, "ACCESS_DENIED", "stream access denied")
            ]
        if stream_id in self._streams:
            return [
                self._fail(
                    stream_id, "PROTOCOL_ERROR", "stream already open"
                )
            ]
        if len(self._streams) >= self.max_streams:
            return [
                self._fail(
                    stream_id, "PROTOCOL_ERROR", "too many open streams"
                )
            ]
        try:
            snapshot = self.service.snapshot(session_id)
        except ServiceError as error:
            return [self._fail(stream_id, error.code, error.message)]
        after_seq = frame.get("afterSeq")
        if after_seq is not None and after_seq > snapshot["seq"]:
            return [
                self._fail(
                    stream_id,
                    "STALE_CURSOR",
                    "afterSeq is ahead of the session",
                )
            ]
        keys = frame.get("keys")
        if keys is not None:
            snapshot = {
                **snapshot,
                "projections": {
                    key: entry
                    for key, entry in snapshot["projections"].items()
                    if key in keys
                },
            }
        handle = StreamHandle(
            stream_id=stream_id,
            session_id=session_id,
            generation=self.generation,
            keys=tuple(keys) if keys is not None else None,
            last_entries={
                key: entry
                for key, entry in snapshot["projections"].items()
                if keys is None or key in keys
            },
            baseline_seq=snapshot["seq"],
            last_seq=snapshot["seq"],
            live=bool(frame.get("live", False)),
        )
        handle.release = self.service.retain_session(session_id)
        self._streams[stream_id] = handle
        return [
            open_frame(
                stream_id, self.generation, snapshot["seq"], snapshot
            )
        ]

    def _cancel(self, frame: dict[str, Any]) -> list[dict[str, Any]]:
        stream_id = frame["streamId"]
        handle = self._streams.pop(stream_id, None)
        if handle is None:
            return [
                self._fail(stream_id, "NOT_FOUND", "unknown stream")
            ]
        if handle.release is not None:
            handle.release()
        return [end_frame(stream_id, self.generation, "cancelled")]

    def _accept(self, frame: dict[str, Any]) -> list[dict[str, Any]]:
        stream_id = frame["streamId"]
        handle = self._streams.get(stream_id)
        if handle is None:
            return [self._fail(stream_id, "NOT_FOUND", "unknown stream")]
        if int(frame["generation"]) != self.generation:
            return [
                self._fail(
                    stream_id,
                    "STALE_GENERATION",
                    "accept generation is not current",
                )
            ]
        if handle.accepted:
            return [
                self._fail(
                    stream_id, "PROTOCOL_ERROR", "stream already accepted"
                )
            ]
        if int(frame["seq"]) != handle.baseline_seq:
            return [
                self._fail(
                    stream_id,
                    "STALE_CURSOR",
                    "accept seq does not match the baseline",
                )
            ]
        handle.accepted = True
        return []

    def _end_session(
        self, session_id: str, reason: str
    ) -> list[dict[str, Any]]:
        frames: list[dict[str, Any]] = []
        for stream_id in [
            handle.stream_id
            for handle in self._streams.values()
            if handle.session_id == session_id
        ]:
            handle = self._streams.pop(stream_id)
            if handle.release is not None:
                handle.release()
            frames.append(end_frame(stream_id, self.generation, reason))
        return frames

    def emit(self, session_id: str) -> list[dict[str, Any]]:
        try:
            self.service.session(session_id)
        except ServiceError:
            return self._end_session(session_id, "session-ended")
        frames: list[dict[str, Any]] = []
        for handle in list(self._streams.values()):
            if handle.session_id != session_id or not handle.accepted:
                continue
            try:
                cuts = self.service.patches_since(
                    session_id,
                    handle.last_seq,
                    handle.last_entries,
                    keys=handle.keys,
                )
            except ServiceError as error:
                if error.code == "NOT_FOUND":
                    frames.extend(
                        self._end_session(session_id, "session-ended")
                    )
                    return frames
                if error.code == "STALE_CURSOR":
                    handle.accepted = False
                    self._streams.pop(handle.stream_id, None)
                    if handle.release is not None:
                        handle.release()
                    frames.append(
                        end_frame(
                            handle.stream_id, self.generation, "resync"
                        )
                    )
                    continue
                frames.append(
                    self._fail(handle.stream_id, error.code, error.message)
                )
                continue
            for seq, patches in cuts:
                for patch in patches:
                    handle.last_entries[patch["key"]] = patch
                handle.last_seq = seq
                frames.append(
                    item_frame(
                        handle.stream_id, self.generation, seq, patches
                    )
                )
        return frames

    def emit_all(self) -> list[dict[str, Any]]:
        frames: list[dict[str, Any]] = []
        known = self.service.session_ids()
        for session_id in known:
            frames.extend(self.emit(session_id))
        streamed = {
            handle.session_id for handle in self._streams.values()
        }
        for session_id in streamed - set(known):
            frames.extend(self._end_session(session_id, "session-ended"))
        return frames

    def live(
        self, session_id: str, payload: dict[str, Any]
    ) -> list[dict[str, Any]]:
        kind = payload.get("kind")
        delta = payload.get("delta")
        if kind not in {"text", "reasoning"}:
            return []
        if not isinstance(delta, str) or not delta:
            return []
        turn = payload.get("turn")
        step = payload.get("step")
        if (
            not isinstance(turn, int)
            or isinstance(turn, bool)
            or not isinstance(step, int)
            or isinstance(step, bool)
        ):
            return []
        frames: list[dict[str, Any]] = []
        for handle in self._streams.values():
            if handle.session_id != session_id or not handle.accepted:
                continue
            if not handle.live:
                continue
            if handle.keys is not None and "activeTurn" not in handle.keys:
                continue
            frames.append(
                {
                    "type": "live",
                    "streamId": handle.stream_id,
                    "generation": self.generation,
                    "sessionId": session_id,
                    "turn": turn,
                    "step": step,
                    "kind": kind,
                    "delta": delta,
                }
            )
        return frames

    def read_page(
        self, stream_id: str, after_seq: int
    ) -> list[dict[str, Any]]:
        handle = self._streams.get(stream_id)
        if handle is None:
            return [
                self._fail(stream_id, "NOT_FOUND", "unknown stream")
            ]
        try:
            page = self.service.read_page(
                handle.session_id, after_seq, keys=handle.keys
            )
        except ServiceError as error:
            return [self._fail(stream_id, error.code, error.message)]
        frame = item_frame(
            stream_id,
            self.generation,
            page["seq"],
            page["patches"],
        )
        frame["repair"] = True
        return [frame]

    def close(self, reason: str = "carrier-lost") -> list[dict[str, Any]]:
        frames = [
            end_frame(handle.stream_id, self.generation, reason)
            for handle in self._streams.values()
        ]
        for handle in self._streams.values():
            if handle.release is not None:
                handle.release()
        self._streams.clear()
        return frames


__all__ = ["MuxConnection", "StreamHandle"]
