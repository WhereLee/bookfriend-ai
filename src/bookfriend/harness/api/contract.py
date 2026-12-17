
from __future__ import annotations

import json
from typing import Any

from ..projection.registry import ProjectionRegistry, default_registry
from .protocol import ERROR_CODES, live_frame

CONTRACT_VERSION = 1
EXTENSIONS = {
    "jobs": {
        "owner": "V1-09",
        "stateVersion": 1,
        "keys": ["jobCatalog"],
        "viewSchemas": {"jobCatalog": "jobCatalog.v1"},
        "implementedIn": "V1-09b",
    },
    "activations": {
        "owner": "V1-08",
        "stateVersion": 1,
        "keys": ["subagentCatalog", "subagentRun"],
        "viewSchemas": {
            "subagentCatalog": "subagentCatalog.v1",
            "subagentRun": "subagentRun.v1",
        },
        "implementedIn": "V1-08a",
    },
}


def view_schema(key: str, state_version: int) -> str:
    return f"{key}.v{state_version}"


def projection_entries(
    registry: ProjectionRegistry,
    views: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    entries: dict[str, dict[str, Any]] = {}
    for projection in registry.projections:
        key = projection.key
        entries[key] = {
            "key": key,
            "stateVersion": projection.state_version,
            "viewSchema": view_schema(key, projection.state_version),
            "value": views.get(key),
        }
    return entries


def snapshot_contract(
    *,
    session_id: str,
    seq: int,
    header: dict[str, Any],
    registry: ProjectionRegistry,
    views: dict[str, Any],
) -> dict[str, Any]:
    return {
        "contractVersion": CONTRACT_VERSION,
        "sessionId": session_id,
        "seq": seq,
        "header": header,
        "projections": projection_entries(registry, views),
    }


def patch_entries(
    registry: ProjectionRegistry,
    views: dict[str, Any],
    previous: dict[str, dict[str, Any]],
    keys: tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for projection in registry.projections:
        key = projection.key
        if keys is not None and key not in keys:
            continue
        value = views.get(key)
        old = previous.get(key)
        if old is not None and old.get("value") == value:
            continue
        entries.append(
            {
                "key": key,
                "stateVersion": projection.state_version,
                "viewSchema": view_schema(key, projection.state_version),
                "value": value,
            }
        )
    return entries


def fixture_frames(
    snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    minimal = {"contractVersion": CONTRACT_VERSION, "seq": 4, "projections": {}}
    live_deltas = (
        (0, "reasoning", "先确认"),
        (0, "text", "H"),
        (0, "text", "i"),
    )
    return {
        "client": [
            {
                "type": "open",
                "streamId": "st1",
                "sessionId": "contract-session",
                "afterSeq": 0,
            },
            {"type": "accept", "streamId": "st1", "generation": 1, "seq": 4},
            {"type": "cancel", "streamId": "st1"},
        ],
        "server": [
            {"type": "open", "streamId": "st1", "generation": 1, "seq": 4,
             "snapshot": minimal if snapshot is None else snapshot},
            {"type": "item", "streamId": "st1", "generation": 1, "seq": 5,
             "patches": [
                 {
                     "key": "transcript",
                     "stateVersion": 2,
                     "viewSchema": "transcript.v2",
                     "value": {"messages": []},
                 }
             ]},
            {"type": "end", "streamId": "st1", "generation": 1,
             "reason": "completed"},
            {"type": "error", "streamId": "st1", "generation": 1,
             "error": {"code": "ACCESS_DENIED", "message": "denied"}},
        ],
        "live": {
            "client": [
                {
                    "type": "open",
                    "streamId": "st1",
                    "sessionId": "contract-session",
                    "afterSeq": 0,
                    "live": True,
                }
            ],
            "server": [
                live_frame(
                    "st1",
                    1,
                    "contract-session",
                    turn=1,
                    step=step,
                    kind=kind,
                    delta=delta,
                )
                for step, kind, delta in live_deltas
            ],
        },
    }


def build_contract_fixture(snapshot: dict[str, Any]) -> dict[str, Any]:
    registry = default_registry()
    return {
        "contractVersion": CONTRACT_VERSION,
        "generatedFrom": "src/bookfriend/harness/api/contract.py",
        "projections": {
            projection.key: {
                "stateVersion": projection.state_version,
                "viewSchema": view_schema(
                    projection.key, projection.state_version
                ),
            }
            for projection in registry.projections
        },
        "extensions": EXTENSIONS,
        "frames": fixture_frames(snapshot),
        "snapshot": snapshot,
        "patchShape": {
            "type": "item",
            "streamId": "st1",
            "generation": 1,
            "seq": "<session seq>",
            "patches": [
                {
                    "key": "<projection key>",
                    "stateVersion": "<int>",
                    "viewSchema": "<key>.v<int>",
                    "value": "<projection view>",
                }
            ],
        },
        "errors": sorted(ERROR_CODES),
    }


def write_contract_fixture(path: str, snapshot: dict[str, Any]) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(
            build_contract_fixture(snapshot),
            handle,
            ensure_ascii=False,
            indent=2,
        )
        handle.write("\n")


__all__ = [
    "CONTRACT_VERSION",
    "EXTENSIONS",
    "build_contract_fixture",
    "fixture_frames",
    "patch_entries",
    "projection_entries",
    "snapshot_contract",
    "view_schema",
    "write_contract_fixture",
]
