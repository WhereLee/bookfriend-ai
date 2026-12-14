from __future__ import annotations

import pytest

from bookfriend.harness.api import HarnessSessionService, ServiceError
from bookfriend.harness.session import Session, SessionHeader

from v1_06_helpers import live_session, service_with


def test_snapshot_contains_all_five_projections() -> None:
    session = live_session()
    service = service_with(session)
    snapshot = service.snapshot("s1")
    assert snapshot["seq"] == session.seq
    assert set(snapshot["projections"]) == {
        "transcript",
        "sessionList",
        "activeTurn",
        "latestTurn",
        "pendingAsk",
    }
    for key, entry in snapshot["projections"].items():
        assert entry["viewSchema"] == f"{key}.v{entry['stateVersion']}"
        assert entry["key"] == key


def test_patches_only_include_changed_keys() -> None:
    session = live_session()
    service = service_with(session)
    snapshot = service.snapshot("s1")
    previous = dict(snapshot["projections"])
    session.append(
        "assistant/message",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "ok"}],
                "source": {"kind": "model", "provider": "p", "model": "m"},
            },
            "stream": [],
        },
    )
    seq, patches = service.patches("s1", previous)
    keys = {patch["key"] for patch in patches}
    assert seq == session.seq
    assert "transcript" in keys
    assert "sessionList" in keys
    for patch in patches:
        assert patch["viewSchema"] == f"{patch['key']}.v{patch['stateVersion']}"


def test_patches_do_not_refresh_unchanged_keys() -> None:
    session = live_session()
    service = service_with(session)
    snapshot = service.snapshot("s1")
    _seq, patches = service.patches("s1", dict(snapshot["projections"]))
    assert patches == []


def test_read_page_returns_full_values_for_repair() -> None:
    session = live_session()
    service = service_with(session)
    page = service.read_page("s1", 0, keys=("transcript",))
    assert page["seq"] == session.seq
    assert page["repair"] is True
    assert [patch["key"] for patch in page["patches"]] == ["transcript"]
    assert page["patches"][0]["value"]["messages"]


def test_read_page_rejects_ahead_cursor_and_negative() -> None:
    service = service_with(live_session())
    with pytest.raises(ServiceError) as error:
        service.read_page("s1", 999)
    assert error.value.code == "STALE_CURSOR"
    with pytest.raises(ServiceError) as error:
        service.read_page("s1", -1)
    assert error.value.code == "PROTOCOL_ERROR"


def test_patches_since_yields_one_frame_per_committed_seq() -> None:
    session = live_session()
    service = service_with(session)
    snapshot = service.snapshot("s1")
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "three"}]},
    )
    session.append(
        "request/header",
        {"header": {"provider": "p"}, "reason": "initial"},
    )
    frames = service.patches_since(
        "s1", snapshot["seq"], snapshot["projections"]
    )
    assert [seq for seq, _patches in frames] == [3, 4]
    assert frames[0][1]
    applied = dict(snapshot["projections"])
    for _seq, patches in frames:
        for patch in patches:
            applied[patch["key"]] = patch
    current = service.snapshot("s1")["projections"]
    assert {
        key: entry["value"] for key, entry in applied.items()
    } == {
        key: entry["value"] for key, entry in current.items()
    }


def test_reregistering_a_session_invalidates_the_fold_cache() -> None:
    service = HarnessSessionService()
    service.register(live_session())
    snapshot = service.snapshot("s1")
    service.patches_since(
        "s1", snapshot["seq"], snapshot["projections"]
    )
    replacement = Session(SessionHeader(id="s1", created_at=0))
    replacement.append("turn/start", {"turn": 2})
    replacement.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "other"}]},
    )
    service.register(replacement)
    current = service.snapshot("s1")
    applied: dict = {}
    for _seq, patches in service.patches_since("s1", 0, {}):
        for patch in patches:
            applied[patch["key"]] = patch["value"]
    assert (
        applied["transcript"]
        == current["projections"]["transcript"]["value"]
    )
    assert (
        applied["sessionList"]
        == current["projections"]["sessionList"]["value"]
    )


def test_session_list_filters_by_principal() -> None:
    service = service_with(live_session())
    assert service.session_list("owner")["sessions"] == [
        {"id": "s1", "seq": 2}
    ]
    assert service.session_list("guest")["sessions"] == []


def test_authorizer_defaults_to_owner_only() -> None:
    service = HarnessSessionService()
    assert service.authorize("owner", "s1", "stream") is True
    assert service.authorize("guest", "s1", "stream") is False
    denied = HarnessSessionService(authorizer=lambda _p, _r, _a: False)
    assert denied.authorize("owner", "s1", "stream") is False


def test_unknown_session_is_not_found() -> None:
    service = HarnessSessionService()
    with pytest.raises(ServiceError) as error:
        service.snapshot("missing")
    assert error.value.code == "NOT_FOUND"
