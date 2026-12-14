from __future__ import annotations

from bookfriend.harness.api import HarnessSessionService, MuxConnection
from bookfriend.harness.session import Session, SessionHeader

from v1_06_helpers import live_session


def _open(connection: MuxConnection, stream_id: str = "st1") -> dict:
    return connection.handle(
        {"type": "open", "streamId": stream_id, "sessionId": "s1"}
    )[0]


def _accept(
    connection: MuxConnection, opened: dict, stream_id: str = "st1"
) -> None:
    connection.handle(
        {
            "type": "accept",
            "streamId": stream_id,
            "generation": connection.generation,
            "seq": opened["seq"],
        }
    )


def test_denied_open_has_no_side_effect() -> None:
    session = live_session()
    service = HarnessSessionService(authorizer=lambda _p, _r, _a: False)
    service.register(session)
    connection = MuxConnection(service)
    frame = _open(connection)
    assert frame["type"] == "error"
    assert frame["error"]["code"] == "ACCESS_DENIED"
    assert connection.streams == ()


def test_open_emit_and_cancel() -> None:
    session = live_session()
    service = HarnessSessionService()
    service.register(session)
    connection = MuxConnection(service)
    opened = _open(connection)
    assert opened["type"] == "open"
    assert opened["generation"] == connection.generation
    assert opened["snapshot"]["sessionId"] == "s1"
    assert connection.emit("s1") == []
    _accept(connection, opened)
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
    items = connection.emit("s1")
    assert len(items) == 1
    assert items[0]["type"] == "item"
    assert {p["key"] for p in items[0]["patches"]} >= {"transcript"}
    cancelled = connection.handle({"type": "cancel", "streamId": "st1"})[0]
    assert cancelled["type"] == "end"
    assert cancelled["reason"] == "cancelled"


def test_emit_is_contiguous_per_committed_seq() -> None:
    session = live_session()
    service = HarnessSessionService()
    service.register(session)
    connection = MuxConnection(service)
    opened = _open(connection)
    _accept(connection, opened)
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "one"}]},
    )
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "two"}]},
    )
    items = connection.emit("s1")
    assert [item["seq"] for item in items] == [3, 4]
    assert items[0]["patches"]
    assert items[1]["patches"]
    assert connection.emit("s1") == []


def test_emit_advances_seq_for_silent_events() -> None:
    session = Session(SessionHeader(id="quiet", created_at=0))
    service = HarnessSessionService()
    service.register(session)
    connection = MuxConnection(service)
    opened = connection.handle(
        {"type": "open", "streamId": "st1", "sessionId": "quiet"}
    )[0]
    connection.handle(
        {
            "type": "accept",
            "streamId": "st1",
            "generation": connection.generation,
            "seq": opened["seq"],
        }
    )
    session.append(
        "request/header",
        {"header": {"provider": "p"}, "reason": "initial"},
    )
    silent = connection.emit("quiet")
    assert [item["seq"] for item in silent] == [1]
    assert silent[0]["patches"] == []


def test_read_page_and_stale_cursor() -> None:
    service = HarnessSessionService()
    service.register(live_session())
    connection = MuxConnection(service)
    opened = _open(connection)
    _accept(connection, opened)
    page = connection.read_page("st1", 0)[0]
    assert page["type"] == "item"
    assert page["repair"] is True
    assert page["seq"] == 2
    stale = connection.read_page("st1", 99)[0]
    assert stale["type"] == "error"
    assert stale["error"]["code"] == "STALE_CURSOR"


def test_unknown_session_and_duplicate_stream() -> None:
    service = HarnessSessionService()
    connection = MuxConnection(service)
    unknown = connection.handle(
        {"type": "open", "streamId": "st1", "sessionId": "missing"}
    )[0]
    assert unknown["error"]["code"] == "NOT_FOUND"
    service.register(live_session())
    _open(connection)
    duplicate = _open(connection)
    assert duplicate["error"]["code"] == "PROTOCOL_ERROR"


def test_accept_requires_baseline_seq_and_rejects_reaccept() -> None:
    service = HarnessSessionService()
    service.register(live_session())
    connection = MuxConnection(service)
    opened = _open(connection)
    bad = connection.handle(
        {
            "type": "accept",
            "streamId": "st1",
            "generation": connection.generation,
            "seq": opened["seq"] - 1,
        }
    )[0]
    assert bad["error"]["code"] == "STALE_CURSOR"
    assert connection.emit("s1") == []
    accepted = {
        "type": "accept",
        "streamId": "st1",
        "generation": connection.generation,
        "seq": opened["seq"],
    }
    assert connection.handle(accepted) == []
    again = connection.handle(accepted)[0]
    assert again["type"] == "error"
    assert again["error"]["code"] == "PROTOCOL_ERROR"


def test_open_keys_filter_snapshot_and_patches() -> None:
    session = live_session()
    service = HarnessSessionService()
    service.register(session)
    connection = MuxConnection(service)
    opened = connection.handle(
        {
            "type": "open",
            "streamId": "st1",
            "sessionId": "s1",
            "keys": ["sessionList"],
        }
    )[0]
    assert set(opened["snapshot"]["projections"]) == {"sessionList"}
    connection.handle(
        {
            "type": "accept",
            "streamId": "st1",
            "generation": connection.generation,
            "seq": opened["seq"],
        }
    )
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "one"}]},
    )
    items = connection.emit("s1")
    assert items
    assert {patch["key"] for patch in items[0]["patches"]} == {"sessionList"}


def test_unregister_notifies_subscribers_and_ends_streams() -> None:
    service = HarnessSessionService()
    service.register(live_session())
    connection = MuxConnection(service)
    opened = _open(connection)
    _accept(connection, opened)
    pushed: list[dict] = []
    unsubscribe = service.subscribe(
        lambda _session_id: pushed.extend(connection.emit_all())
    )
    service.unregister("s1")
    unsubscribe()
    assert pushed
    assert pushed[0]["type"] == "end"
    assert pushed[0]["reason"] == "session-ended"
    assert connection.streams == ()


def test_close_ends_streams() -> None:
    service = HarnessSessionService()
    service.register(live_session())
    connection = MuxConnection(service)
    _open(connection)
    frames = connection.close()
    assert frames[0]["type"] == "end"
    assert frames[0]["reason"] == "carrier-lost"
    assert connection.streams == ()


def test_stale_cursor_ends_stream_for_resync() -> None:
    session = live_session()
    service = HarnessSessionService()
    service.register(session)
    connection = MuxConnection(service)
    opened = _open(connection)
    _accept(connection, opened)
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
    assert connection.emit("s1")[0]["type"] == "item"
    service.register(Session(session.header, list(session.events)[:1]))
    frames = connection.emit("s1")
    assert [frame["type"] for frame in frames] == ["end"]
    assert frames[0]["reason"] == "resync"
    assert connection.streams == ()
