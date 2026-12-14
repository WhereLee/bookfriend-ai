from __future__ import annotations

import json
from pathlib import Path

from bookfriend.harness.api import (
    BASE_PROJECTION_KEYS,
    EXTENSION_PROJECTION_KEYS,
    EXTENSIONS,
    PROJECTION_KEYS,
    view_schema,
)
from bookfriend.harness.projection.registry import default_registry
from bookfriend.harness.subagent import subagent_registry


def test_project_keys_split_matches_default_and_subagent_registries():
    base_keys = {projection.key for projection in default_registry().projections}
    subagent_keys = {
        projection.key for projection in subagent_registry().projections
    }
    assert base_keys == set(BASE_PROJECTION_KEYS)
    assert subagent_keys - base_keys == {"subagentCatalog", "subagentRun"}
    assert subagent_keys <= set(PROJECTION_KEYS)
    assert set(PROJECTION_KEYS) == set(BASE_PROJECTION_KEYS) | set(
        EXTENSION_PROJECTION_KEYS
    )


def test_contract_extensions_pin_the_subagent_keys():
    activations = EXTENSIONS["activations"]
    assert activations["owner"] == "V1-08"
    assert activations["keys"] == ["subagentCatalog", "subagentRun"]
    for key in activations["keys"]:
        assert activations["viewSchemas"][key] == view_schema(key, 1)
    assert activations["implementedIn"] == "V1-08a"
    assert EXTENSIONS["jobs"]["owner"] == "V1-09"
    assert set(activations["keys"]) | set(EXTENSIONS["jobs"]["keys"]) == set(
        EXTENSION_PROJECTION_KEYS
    )


def test_fixture_keeps_the_base_contract_and_declares_the_extension():
    fixture = json.loads(
        open(Path(__file__).parent / "fixtures" / "V1-06-contract.json", encoding="utf-8").read()
    )
    assert set(fixture["projections"]) == set(BASE_PROJECTION_KEYS)
    assert fixture["extensions"] == EXTENSIONS
    assert fixture["extensions"]["activations"]["keys"] == [
        "subagentCatalog",
        "subagentRun",
    ]
    assert fixture["extensions"]["jobs"]["keys"] == ["jobCatalog"]


def test_subagent_projection_state_versions():
    projections = {
        projection.key: projection
        for projection in subagent_registry().projections
        if projection.key in {"subagentCatalog", "subagentRun"}
    }
    assert set(projections) == {"subagentCatalog", "subagentRun"}
    for projection in projections.values():
        assert projection.state_version == 1


def _event(seq: int, kind: str, data: dict):
    from bookfriend.harness.session import SessionEvent

    return SessionEvent(seq=seq, time=100 + seq, type=kind, data=data)


def test_subagent_error_has_a_standard_default_code():
    from bookfriend.harness.subagent import SubagentError

    error = SubagentError("boom")
    assert error.code == "SUBAGENT_ERROR"
    assert error.to_record() == {"code": "SUBAGENT_ERROR", "message": "boom"}


def test_projections_reject_dirty_values_instead_of_writing_none_strings():
    from bookfriend.harness.session import SessionHeader
    from bookfriend.harness.subagent import (
        SubagentCatalogProjection,
        SubagentRunProjection,
    )

    header = SessionHeader(id="child", created_at=0)
    run = SubagentRunProjection()
    state = run.init(header, 0)
    state = run.apply(state, _event(0, "subagent/start", {}))
    assert run.view(state)["runId"] is None
    assert run.view(state)["status"] == "idle"
    state = run.apply(
        state, _event(1, "subagent/start", {"runId": "run-1"})
    )
    view = run.view(state)
    assert view["status"] == "running"
    assert view["provider"] is None
    assert view["parentSessionId"] is None

    catalog = SubagentCatalogProjection()
    cstate = catalog.init(header, 0)
    cstate = catalog.apply(cstate, _event(0, "subagent/catalog", {}))
    assert catalog.view(cstate) == {"children": []}


def test_end_for_a_different_run_is_surfaced_not_left_running():
    from bookfriend.harness.session import SessionHeader
    from bookfriend.harness.subagent import SubagentRunProjection

    header = SessionHeader(id="child", created_at=0)
    run = SubagentRunProjection()
    state = run.init(header, 0)
    state = run.apply(
        state,
        _event(
            0,
            "subagent/start",
            {"runId": "run-a", "provider": "spawn", "parentSessionId": "root"},
        ),
    )
    state = run.apply(
        state,
        _event(1, "subagent/end", {"runId": "run-b", "stopReason": "completed"}),
    )
    view = run.view(state)
    assert view["status"] == "unknown"
    assert "run id mismatch" in view["diagnostic"]
    state = run.apply(
        state,
        _event(2, "subagent/end", {"runId": "run-a", "stopReason": "aborted"}),
    )
    view = run.view(state)
    assert view["status"] == "aborted"
    assert view["stopReason"] == "aborted"
