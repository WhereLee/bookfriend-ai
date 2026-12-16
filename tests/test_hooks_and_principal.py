from __future__ import annotations

from types import SimpleNamespace

from quota_helpers import FakeQuotaClient, make_runtime
from v1_04_helpers import text_script

from bookfriend.harness.api import HarnessSessionService, MuxConnection
from bookfriend.harness.api.principal import (
    Principal,
    principal_is_owner,
    principal_subject,
)
from bookfriend.harness.api.subagent import tree_authorizer


class RecordingHooks:
    def __init__(self) -> None:
        self.created: list[object] = []
        self.reserved: list[dict] = []
        self.finished: list[dict] = []
        self.aborted: list[dict] = []

    def create_policy(self, session):
        self.created.append(session)
        return SimpleNamespace(
            post_execute=lambda *args, **kwargs: None,
            on_turn_stopping=lambda *args, **kwargs: None,
        )

    def reserve(self, runtime, **kwargs):
        self.reserved.append(kwargs)
        return None

    def finish(self, runtime, **kwargs):
        self.finished.append(kwargs)

    def abort(self, runtime, turn, **kwargs):
        self.aborted.append(kwargs)


def test_turn_hooks_are_injectable(tmp_path):
    hooks = RecordingHooks()
    harness, _record, _adapter = make_runtime(
        tmp_path,
        [text_script("答")],
        FakeQuotaClient(),
        turn_hooks=hooks,
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        assert harness.turn_hooks is hooks
        assert hooks.created == [runtime.session]
        assert runtime.policy is not None
        runtime._on_status("idle")
        assert hooks.finished
    finally:
        harness.close()


def test_principal_is_an_explicit_authorization_seam():
    service = HarnessSessionService()
    assert service.authorize("owner", "s1", "read")
    assert not service.authorize("alice", "s1", "read")
    owner = Principal("alice", owner=True, claims={"role": "owner"})
    assert service.authorize(owner, "s1", "write")
    assert principal_subject(owner) == "alice"
    assert principal_is_owner(owner)
    denied = Principal("owner", owner=False)
    assert not service.authorize(denied, "s1", "read")

    seen: list[tuple[str, str, str]] = []
    custom = HarnessSessionService(
        authorizer=lambda p, r, a: seen.append((p, r, a)) or p == "alice"
    )
    assert custom.authorize(Principal("alice", owner=False), "s1", "read")
    assert seen[-1] == ("alice", "session:s1", "read")

    mux = MuxConnection(service, principal=owner)
    opened = mux.handle(
        {"type": "open", "streamId": "st1", "sessionId": "s1"}
    )
    assert opened[0]["type"] == "error"  # no session registered, but access passed
    denied_mux = MuxConnection(service, principal=Principal("bob", owner=False))
    denied_frame = denied_mux.handle(
        {"type": "open", "streamId": "st1", "sessionId": "s1"}
    )[0]
    assert denied_frame["error"]["code"] == "ACCESS_DENIED"

    tree = tree_authorizer(lambda _session_id: None)
    assert tree(owner, "session:s1", "read")
    assert not tree(denied, "session:s1", "read")
