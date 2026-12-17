from __future__ import annotations

import json
from pathlib import Path

import pytest

from bookfriend.harness import (
    JsonlSessionPersistence,
    SessionAlreadyOwnedError,
    SessionClosedError,
    SessionEvent,
    SessionHeader,
    SessionReadOnlyError,
    SessionValidationError,
    CorruptSessionError,
    UnsupportedSessionVersionError,
    text_message,
)
from bookfriend.harness.session.jsonl import HEADER_TYPE


def make_header(session_id: str = "s1") -> SessionHeader:
    return SessionHeader(
        id=session_id,
        created_at=1_700_000_000_000,
        metadata={"book_id": "book-1", "title": "测试书"},
    )


def test_create_append_flush_reopen(tmp_path: Path) -> None:
    persistence = JsonlSessionPersistence(tmp_path)
    handle = persistence.create(make_header())
    session = handle.session
    session.append("turn/start", {"turn": 0, "turn_id": "t1"})
    session.append("user/message", text_message("user", "问题"))
    session.append(
        "assistant/message",
        {
            "turn": 0,
            "step": 1,
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "回答"}],
            },
            "stream": [{"kind": "text", "text": "回答", "time": 1}],
        },
    )
    session.append("turn/end", {"turn": 0, "reason": {"kind": "completed"}})
    session.flush()
    handle.close()

    reopened = persistence.open("s1", access="read")
    assert [event.type for event in reopened.read()] == [
        "turn/start",
        "user/message",
        "assistant/message",
        "turn/end",
    ]
    assert reopened.session.derive_messages()[-1]["content"][0]["text"] == "回答"
    assert reopened.session.read_only is True
    reopened.close()

    stat = persistence.stat("s1")
    assert stat is not None and stat.event_count == 4
    assert [item.id for item in persistence.list()] == ["s1"]


def test_empty_session_is_materialized_and_reopenable(tmp_path: Path) -> None:
    persistence = JsonlSessionPersistence(tmp_path)
    handle = persistence.create(make_header())
    handle.close()
    reopened = persistence.open("s1", access="read")
    assert reopened.read() == []
    reopened.close()


def test_torn_tail_is_ignored_readonly_and_trimmed_writable(tmp_path: Path) -> None:
    persistence = JsonlSessionPersistence(tmp_path)
    handle = persistence.create(make_header())
    handle.close()
    path = persistence.path("s1")
    with path.open("a", encoding="utf-8") as file:
        file.write('{"seq":0,"time":1,"type":"user/message"')

    before = path.read_bytes()
    readonly = persistence.open("s1", access="read")
    assert readonly.read() == []
    readonly.close()
    assert path.read_bytes() == before

    writable = persistence.open("s1", access="write")
    assert writable.read() == []
    writable.close()
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["type"] == HEADER_TYPE
    assert not path.with_name(path.name + ".tmp").exists()


def test_middle_corruption_fails_closed(tmp_path: Path) -> None:
    persistence = JsonlSessionPersistence(tmp_path)
    path = persistence.path("s1")
    path.write_text(
        json.dumps(
            {
                "type": HEADER_TYPE,
                "header": make_header().to_record(),
                "inheritedEventCount": 0,
            }
        )
        + "\n"
        + "not-json\n"
        + json.dumps(
            {
                "seq": 0,
                "time": 1,
                "type": "user/message",
                "data": text_message("user", "x"),
                "surfaceOp": {"op": "append"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(CorruptSessionError):
        persistence.open("s1", access="read")


def test_unknown_required_event_on_last_line_fails_closed(tmp_path: Path) -> None:
    persistence = JsonlSessionPersistence(tmp_path)
    path = persistence.path("s1")
    path.write_text(
        json.dumps(
            {
                "type": HEADER_TYPE,
                "header": make_header().to_record(),
                "inheritedEventCount": 0,
            }
        )
        + "\n"
        + json.dumps(
            {
                "seq": 0,
                "time": 1,
                "type": "future/required",
                "data": {},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(CorruptSessionError):
        persistence.open("s1", access="read")


def test_version_mismatch_fails_closed(tmp_path: Path) -> None:
    persistence = JsonlSessionPersistence(tmp_path)
    path = persistence.path("s1")
    header = make_header().to_record()
    header["version"] = 99
    path.write_text(
        json.dumps(
            {
                "type": HEADER_TYPE,
                "header": header,
                "inheritedEventCount": 0,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(UnsupportedSessionVersionError):
        persistence.open("s1", access="read")


def test_write_lease_is_exclusive_but_read_is_not(tmp_path: Path) -> None:
    persistence = JsonlSessionPersistence(tmp_path)
    handle = persistence.create(make_header())
    with pytest.raises(SessionAlreadyOwnedError):
        persistence.open("s1", access="write")
    readonly = persistence.open("s1", access="read")
    with pytest.raises(SessionReadOnlyError):
        readonly.append([])
    readonly.close()
    with pytest.raises(SessionClosedError):
        readonly.read()
    handle.close()
    again = persistence.open("s1", access="write")
    with pytest.raises(SessionValidationError):
        again.read(length=-1)
    again.close()


def test_ignorable_unknown_event_is_readable(tmp_path: Path) -> None:
    persistence = JsonlSessionPersistence(tmp_path)
    handle = persistence.create(make_header())
    handle.session.append("future/optional", {"x": 1}, ignorable=True)
    handle.flush()
    handle.close()
    reopened = persistence.open("s1", access="read")
    assert reopened.read()[0].type == "future/optional"
    reopened.close()


def test_surface_replace_roundtrips_through_jsonl(tmp_path: Path) -> None:
    persistence = JsonlSessionPersistence(tmp_path)
    handle = persistence.create(make_header())
    session = handle.session
    user = session.append("user/message", text_message("user", "旧问题"))
    assistant = session.append(
        "assistant/message",
        {
            "turn": 0,
            "step": 1,
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "旧回答"}],
            },
            "stream": [{"kind": "text", "text": "旧回答", "time": 1}],
        },
    )
    session.compact(
        message=text_message("user", "之前聊过旧问题。"),
        start_seq=user.seq,
        end_seq=assistant.seq,
    )
    session.flush()
    handle.close()

    reopened = persistence.open("s1", access="read")
    assert reopened.session.derive_messages() == [
        text_message("user", "之前聊过旧问题。")
    ]
    transcript = reopened.session.events
    assert any(
        event.type == "user/message" and event.surface_op is not None
        and event.surface_op.op == "replace"
        for event in transcript
    )
    reopened.close()


def test_create_failure_after_write_quarantines_the_log(
    tmp_path: Path, caplog
) -> None:
    import logging

    persistence = JsonlSessionPersistence(tmp_path)
    bad_seed = [
        SessionEvent(type="turn/start", seq=5, time=1, data={"turn": 0}),
    ]
    with caplog.at_level(logging.ERROR):
        with pytest.raises(SessionValidationError):
            persistence.create(make_header("keep-me"), seed_events=bad_seed)
    path = tmp_path / "keep-me.jsonl"
    assert not path.exists()
    quarantined = list(tmp_path.glob("keep-me.jsonl.rejected-*"))
    assert len(quarantined) == 1
    assert quarantined[0].read_text(encoding="utf-8").strip()
    assert persistence.list() == []
    assert any(
        "preserved as" in record.getMessage() for record in caplog.records
    )
    handle = persistence.create(make_header("keep-me"))
    handle.close()
    assert path.is_file()


def test_close_failure_is_reported_and_session_is_closed(tmp_path: Path) -> None:
    class FailFlushSink:
        def __init__(self):
            self.fail = True

        def append(self, events) -> None:
            return None

        def flush(self) -> None:
            if self.fail:
                raise OSError("disk gone")

        def close(self) -> None:
            return None

    from bookfriend.harness.session.session import Session

    sink = FailFlushSink()
    session = Session(make_header("close-fail"), sink=sink)
    with pytest.raises(OSError):
        session.close()
    assert session.closed is True
    assert isinstance(session.close_error, OSError)
    sink.fail = False
    session.close()
    assert session.closed is True
    assert isinstance(session.close_error, OSError)


def test_close_failure_releases_write_lease_and_allows_reopen(
    tmp_path: Path, monkeypatch
) -> None:
    from bookfriend.harness.session import jsonl

    persistence = JsonlSessionPersistence(tmp_path)
    handle = persistence.create(make_header("s1"))
    name = "s1"
    original_flush = jsonl._JsonlSink.flush
    state = {"fail": True}

    def flaky_flush(self) -> None:
        if state["fail"]:
            raise OSError("disk gone")
        original_flush(self)

    monkeypatch.setattr(jsonl._JsonlSink, "flush", flaky_flush)
    with pytest.raises(OSError):
        handle.close()
    assert handle.session.closed is True
    assert isinstance(handle.session.close_error, OSError)
    assert handle._closed is True
    assert handle._lease is None

    reader = persistence.open(name, access="read")
    reader.close()

    state["fail"] = False
    writer = persistence.open(name, access="write")
    writer.session.append("turn/start", {"turn": 0})
    writer.close()

    handle.close()
    assert handle.session.closed is True
    assert isinstance(handle.session.close_error, OSError)
    assert handle._closed is True
    assert handle._lease is None

    reopened = persistence.open(name, access="read")
    assert [event.type for event in reopened.read()] == ["turn/start"]
    reopened.close()
