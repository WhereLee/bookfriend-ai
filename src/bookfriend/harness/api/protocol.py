
from __future__ import annotations

from typing import Any, Mapping

CLIENT_FRAME_TYPES = frozenset({"open", "accept", "cancel"})
BASE_PROJECTION_KEYS = frozenset(
    {"transcript", "sessionList", "activeTurn", "latestTurn", "pendingAsk"}
)
EXTENSION_PROJECTION_KEYS = frozenset(
    {"subagentCatalog", "subagentRun", "jobCatalog"}
)
PROJECTION_KEYS = BASE_PROJECTION_KEYS | EXTENSION_PROJECTION_KEYS
SERVER_FRAME_TYPES = frozenset({"open", "item", "end", "error", "live"})
ERROR_CODES = frozenset(
    {
        "PROTOCOL_ERROR",
        "STALE_GENERATION",
        "STALE_CURSOR",
        "ACCESS_DENIED",
        "SEQ_GAP",
        "NOT_FOUND",
    }
)


class ProtocolError(Exception):
    def __init__(self, code: str, message: str, details: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def _require_mapping(frame: Any) -> dict[str, Any]:
    if not isinstance(frame, Mapping):
        raise ProtocolError("PROTOCOL_ERROR", "frame must be an object")
    return dict(frame)


def _require_str(frame: dict[str, Any], name: str) -> str:
    value = frame.get(name)
    if not isinstance(value, str) or not value:
        raise ProtocolError("PROTOCOL_ERROR", f"{name} must be a non-empty string")
    return value


def _require_int(
    frame: dict[str, Any], name: str, *, minimum: int = 0
) -> int:
    value = frame.get(name)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ProtocolError(
            "PROTOCOL_ERROR", f"{name} must be an integer >= {minimum}"
        )
    return value


def decode_client_frame(frame: Any) -> dict[str, Any]:
    data = _require_mapping(frame)
    kind = _require_str(data, "type")
    if kind not in CLIENT_FRAME_TYPES:
        raise ProtocolError("PROTOCOL_ERROR", f"unknown client frame: {kind!r}")
    if kind == "open":
        stream_id = _require_str(data, "streamId")
        session_id = _require_str(data, "sessionId")
        after_seq = data.get("afterSeq")
        if after_seq is not None:
            after_seq = _require_int(data, "afterSeq")
        keys = data.get("keys")
        if keys is not None:
            if not isinstance(keys, list) or any(
                not isinstance(key, str) or key not in PROJECTION_KEYS
                for key in keys
            ):
                raise ProtocolError(
                    "PROTOCOL_ERROR", "open.keys must be projection keys"
                )
            keys = list(dict.fromkeys(keys))
        live = data.get("live", False)
        if not isinstance(live, bool):
            raise ProtocolError("PROTOCOL_ERROR", "open.live must be a boolean")
        return {
            "type": "open",
            "streamId": stream_id,
            "sessionId": session_id,
            "afterSeq": after_seq,
            "keys": keys,
            "live": live,
        }
    if kind == "accept":
        return {
            "type": "accept",
            "streamId": _require_str(data, "streamId"),
            "generation": _require_int(data, "generation"),
            "seq": _require_int(data, "seq"),
        }
    return {"type": "cancel", "streamId": _require_str(data, "streamId")}


def decode_server_frame(frame: Any) -> dict[str, Any]:
    data = _require_mapping(frame)
    kind = _require_str(data, "type")
    if kind not in SERVER_FRAME_TYPES:
        raise ProtocolError("PROTOCOL_ERROR", f"unknown server frame: {kind!r}")
    if kind == "live":
        delta_kind = _require_str(data, "kind")
        if delta_kind not in {"text", "reasoning"}:
            raise ProtocolError(
                "PROTOCOL_ERROR", "live.kind must be text or reasoning"
            )
        delta = data.get("delta")
        if not isinstance(delta, str) or not delta:
            raise ProtocolError(
                "PROTOCOL_ERROR", "live.delta must be a non-empty string"
            )
        return {
            "type": "live",
            "streamId": _require_str(data, "streamId"),
            "generation": _require_int(data, "generation"),
            "sessionId": _require_str(data, "sessionId"),
            "turn": _require_int(data, "turn"),
            "step": _require_int(data, "step"),
            "kind": delta_kind,
            "delta": delta,
        }
    if kind in {"open", "item", "end"}:
        base = {
            "type": kind,
            "streamId": _require_str(data, "streamId"),
            "generation": _require_int(data, "generation"),
        }
        if kind in {"open", "item"}:
            base["seq"] = _require_int(data, "seq")
        if kind == "open":
            snapshot = data.get("snapshot")
            if not isinstance(snapshot, dict):
                raise ProtocolError(
                    "PROTOCOL_ERROR", "open.snapshot must be an object"
                )
            base["snapshot"] = snapshot
        elif kind == "item":
            patches = data.get("patches")
            if not isinstance(patches, list):
                raise ProtocolError(
                    "PROTOCOL_ERROR", "item.patches must be an array"
                )
            for patch in patches:
                if not isinstance(patch, dict):
                    raise ProtocolError(
                        "PROTOCOL_ERROR", "patch must be an object"
                    )
                if patch.get("key") not in PROJECTION_KEYS:
                    raise ProtocolError(
                        "PROTOCOL_ERROR", "patch key is outside the contract"
                    )
                if "value" not in patch:
                    raise ProtocolError(
                        "PROTOCOL_ERROR", "patch is missing its value"
                    )
            base["patches"] = list(patches)
            if "repair" in data:
                base["repair"] = bool(data["repair"])
        else:
            base["reason"] = str(data.get("reason") or "ended")
        return base
    error = data.get("error")
    if not isinstance(error, dict):
        raise ProtocolError("PROTOCOL_ERROR", "error.error must be an object")
    code = error.get("code")
    if code not in ERROR_CODES:
        raise ProtocolError("PROTOCOL_ERROR", f"unknown error code: {code!r}")
    stream_id = data.get("streamId")
    if stream_id is None:
        stream_id = ""
    elif not isinstance(stream_id, str):
        raise ProtocolError(
            "PROTOCOL_ERROR", "error.streamId must be a string"
        )
    generation = data.get("generation")
    if (
        isinstance(generation, bool)
        or not isinstance(generation, int)
        or generation < 0
    ):
        raise ProtocolError(
            "PROTOCOL_ERROR",
            "error.generation must be a non-negative integer",
        )
    return {
        "type": "error",
        "streamId": stream_id,
        "generation": generation,
        "error": {
            "code": code,
            "message": str(error.get("message") or ""),
            **({"details": error["details"]} if "details" in error else {}),
        },
    }


def open_frame(
    stream_id: str,
    generation: int,
    seq: int,
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    return {
        "type": "open",
        "streamId": stream_id,
        "generation": generation,
        "seq": seq,
        "snapshot": snapshot,
    }


def item_frame(
    stream_id: str,
    generation: int,
    seq: int,
    patches: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "type": "item",
        "streamId": stream_id,
        "generation": generation,
        "seq": seq,
        "patches": patches,
    }


def end_frame(
    stream_id: str,
    generation: int,
    reason: str = "ended",
) -> dict[str, Any]:
    return {
        "type": "end",
        "streamId": stream_id,
        "generation": generation,
        "reason": reason,
    }


def live_frame(
    stream_id: str,
    generation: int,
    session_id: str,
    *,
    turn: int,
    step: int,
    kind: str,
    delta: str,
) -> dict[str, Any]:
    return {
        "type": "live",
        "streamId": stream_id,
        "generation": generation,
        "sessionId": session_id,
        "turn": turn,
        "step": step,
        "kind": kind,
        "delta": delta,
    }


def error_frame(
    stream_id: str,
    generation: int,
    code: str,
    message: str,
    details: Any = None,
) -> dict[str, Any]:
    if code not in ERROR_CODES:
        code = "PROTOCOL_ERROR"
    frame: dict[str, Any] = {
        "type": "error",
        "streamId": stream_id,
        "generation": generation,
        "error": {"code": code, "message": message},
    }
    if details is not None:
        frame["error"]["details"] = details
    return frame


__all__ = [
    "BASE_PROJECTION_KEYS",
    "CLIENT_FRAME_TYPES",
    "ERROR_CODES",
    "EXTENSION_PROJECTION_KEYS",
    "PROJECTION_KEYS",
    "SERVER_FRAME_TYPES",
    "ProtocolError",
    "decode_client_frame",
    "decode_server_frame",
    "end_frame",
    "error_frame",
    "item_frame",
    "live_frame",
    "open_frame",
]
