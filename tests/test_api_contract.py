from __future__ import annotations

import json
from pathlib import Path

from bookfriend.harness.api import (
    CONTRACT_VERSION,
    ERROR_CODES,
    EXTENSIONS,
    HarnessSessionService,
    ProjectionStream,
    build_contract_fixture,
    decode_client_frame,
    decode_server_frame,
)

from v1_06_helpers import contract_session


def _fixture() -> dict:
    return json.loads(
        open(Path(__file__).parent / "fixtures" / "V1-06-contract.json", encoding="utf-8").read()
    )


def test_fixture_matches_generated_snapshot() -> None:
    service = HarnessSessionService()
    service.register(contract_session())
    snapshot = service.snapshot("contract-session")
    fixture = _fixture()
    assert fixture["contractVersion"] == CONTRACT_VERSION
    assert fixture == build_contract_fixture(snapshot)
    assert fixture["snapshot"]["seq"] == 4


def test_projection_metadata_and_extensions() -> None:
    fixture = _fixture()
    assert set(fixture["projections"]) == {
        "transcript",
        "sessionList",
        "activeTurn",
        "latestTurn",
        "pendingAsk",
    }
    versions = {
        "transcript": 2,
        "sessionList": 1,
        "activeTurn": 1,
        "latestTurn": 1,
        "pendingAsk": 1,
    }
    for key, entry in fixture["projections"].items():
        assert entry["stateVersion"] == versions[key]
        assert entry["viewSchema"] == f"{key}.v{versions[key]}"
    assert fixture["extensions"] == EXTENSIONS
    assert fixture["extensions"]["jobs"]["owner"] == "V1-09"
    assert fixture["extensions"]["activations"]["owner"] == "V1-08"


def test_fixture_frames_are_decodable() -> None:
    fixture = _fixture()
    for frame in fixture["frames"]["client"]:
        assert decode_client_frame(frame)["type"] == frame["type"]
        assert decode_client_frame(frame)["streamId"] == "st1"
    for frame in fixture["frames"]["server"]:
        decoded = decode_server_frame(frame)
        assert decoded["type"] == frame["type"]
    item = next(
        frame
        for frame in fixture["frames"]["server"]
        if frame["type"] == "item"
    )
    patch = item["patches"][0]
    assert patch["stateVersion"] == 2
    assert patch["viewSchema"] == "transcript.v2"
    assert fixture["patchShape"]["type"] == "item"
    assert fixture["errors"] == sorted(ERROR_CODES)


def test_fixture_frames_are_client_applicable() -> None:
    fixture = _fixture()
    server = fixture["frames"]["server"]
    client = fixture["frames"]["client"]
    stream = ProjectionStream("st1")
    stream.open(decode_server_frame(server[0]))
    stream.accept(next(frame for frame in client if frame["type"] == "accept"))
    assert stream.state == "live"
    assert stream.applied["transcript"]["messages"][0]["message"]["role"] == (
        "user"
    )
    assert stream.item(decode_server_frame(server[1])) == "applied"
    assert stream.applied["transcript"] == {"messages": []}
    assert stream.last_seq == 5


def test_snapshot_values_are_projection_views() -> None:
    fixture = _fixture()
    snapshot = fixture["snapshot"]
    assert snapshot["projections"]["transcript"]["value"]["messages"][0][
        "message"
    ]["role"] == "user"
    assert snapshot["projections"]["activeTurn"]["value"]["status"] == "running"
    assert snapshot["projections"]["pendingAsk"]["value"]["question"] == "Continue?"
