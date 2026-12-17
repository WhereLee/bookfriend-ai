from __future__ import annotations

from pathlib import Path

import pytest
from quota_helpers import make_runtime
from v1_04_helpers import text_script

from bookfriend.harness import (
    JsonlSessionPersistence,
    Session,
    SessionClosedError,
    SessionHeader,
)
from bookfriend.harness.session import jsonl


def make_header(session_id: str = "s1") -> SessionHeader:
    return SessionHeader(
        id=session_id,
        created_at=1_700_000_000_000,
        metadata={"bookId": "book-1", "title": "测试书"},
    )


class RecordingSink:
    def __init__(
        self,
        *,
        flush_error: Exception | None = None,
        close_error: Exception | None = None,
    ) -> None:
        self.flush_error = flush_error
        self.close_error = close_error
        self.flushed = 0
        self.closed = 0
        self.events: list[object] = []

    def append(self, events) -> None:
        self.events.extend(events)

    def flush(self) -> None:
        self.flushed += 1
        if self.flush_error is not None:
            raise self.flush_error

    def close(self) -> None:
        self.closed += 1
        if self.close_error is not None:
            raise self.close_error


def test_session_close_flush_failure_closes_session_and_reports_error() -> None:
    sink = RecordingSink(flush_error=OSError("disk gone"))
    session = Session(make_header("close-fail"), sink=sink)

    with pytest.raises(OSError, match="disk gone"):
        session.close()

    assert session.closed is True
    assert isinstance(session.close_error, OSError)
    assert sink.flushed == 1
    assert sink.closed == 1

    session.close()
    assert session.closed is True
    assert isinstance(session.close_error, OSError)


def test_session_close_sink_close_failure_reports_error_and_closes() -> None:
    sink = RecordingSink(close_error=OSError("close gone"))
    session = Session(make_header("close-fail-2"), sink=sink)

    with pytest.raises(OSError, match="close gone"):
        session.close()

    assert session.closed is True
    assert isinstance(session.close_error, OSError)
    assert sink.flushed == 1
    assert sink.closed == 1


def test_session_close_preserves_flush_error_when_close_also_fails() -> None:
    sink = RecordingSink(
        flush_error=OSError("flush gone"),
        close_error=RuntimeError("close gone"),
    )
    session = Session(make_header("close-fail-3"), sink=sink)

    with pytest.raises(OSError, match="flush gone"):
        session.close()

    assert session.closed is True
    assert isinstance(session.close_error, OSError)
    assert sink.closed == 1


def test_jsonl_handle_close_failure_releases_lease_and_allows_reopen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    persistence = JsonlSessionPersistence(tmp_path)
    handle = persistence.create(make_header("s1"))
    handle.session.append("turn/start", {"turn": 0, "turn_id": "t1"})
    original_flush = jsonl._JsonlSink.flush
    state = {"fail": True}

    def flaky_flush(self) -> None:
        if state["fail"]:
            raise OSError("disk gone")
        original_flush(self)

    monkeypatch.setattr(jsonl._JsonlSink, "flush", flaky_flush)
    with pytest.raises(OSError, match="disk gone"):
        handle.close()

    assert handle.session.closed is True
    assert isinstance(handle.session.close_error, OSError)
    assert handle._closed is True
    assert handle._lease is None
    assert handle.access == "write"

    with pytest.raises(SessionClosedError):
        handle.read()
    with pytest.raises(SessionClosedError):
        handle.append([])
    handle.close()

    state["fail"] = False
    writer = persistence.open("s1", access="write")
    try:
        writer.session.append("turn/start", {"turn": 1, "turn_id": "t2"})
    finally:
        writer.close()

    readonly = persistence.open("s1", access="read")
    try:
        events = list(readonly.read())
        assert [event.type for event in events] == [
            "turn/start",
            "turn/end",
            "turn/start",
        ]
        assert events[1].data["reason"]["kind"] == "interrupted"
    finally:
        readonly.close()


def test_jsonl_handle_close_failure_on_sink_close_releases_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    persistence = JsonlSessionPersistence(tmp_path)
    handle = persistence.create(make_header("s2"))
    state = {"fail": True}

    def failing_close(self) -> None:
        if state["fail"]:
            raise OSError("close failed")
        return None

    monkeypatch.setattr(jsonl._JsonlSink, "close", failing_close)
    with pytest.raises(OSError, match="close failed"):
        handle.close()

    assert handle._closed is True
    assert handle._lease is None
    assert handle.session.closed is True
    assert isinstance(handle.session.close_error, OSError)

    state["fail"] = False
    writer = persistence.open("s2", access="write")
    try:
        writer.session.append("turn/start", {"turn": 0})
    finally:
        writer.close()


def test_evicted_runtime_close_failure_does_not_leak_write_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness, _record, adapter = make_runtime(
        tmp_path, [text_script("one"), text_script("two")], None
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        harness.submit(session_id, "first", client_message_id="m1")
        runtime = harness._runtimes[session_id]
        runtime._agent.when_idle()
        assert len(adapter.calls) == 1

        original_flush = jsonl._JsonlSink.flush
        state = {"fail": True}

        def flaky_flush(self) -> None:
            if state["fail"]:
                raise OSError("disk full")
            original_flush(self)

        monkeypatch.setattr(jsonl._JsonlSink, "flush", flaky_flush)
        previously_cached = harness._cache_ttl_s
        harness._cache_ttl_s = 0.0
        try:
            harness._evict_caches()
        finally:
            harness._cache_ttl_s = previously_cached
        assert session_id not in harness._runtimes
        state["fail"] = False

        harness.submit(session_id, "second", client_message_id="m2")
        reopened = harness._runtimes[session_id]
        reopened._agent.when_idle()
        assert len(adapter.calls) == 2
        events = list(reopened.session.events)
        assert [event.type for event in events].count("turn/start") == 2
        assert [event.type for event in events].count("turn/end") == 2
        assert not any(
            event.data.get("reason", {}).get("kind") == "interrupted"
            for event in events
            if event.type == "turn/end"
        )
    finally:
        harness.close()
