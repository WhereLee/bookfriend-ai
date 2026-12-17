from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from a5_journal_helpers import (
    create_session,
    make_data_env,
    seed_turn,
    user_message,
)
from bookfriend.harness import (
    JsonlSessionPersistence,
    SessionHeader,
    TOOL_NOT_STARTED,
    TOOL_OUTCOME_UNKNOWN,
    default_registry,
    open_turn_closers,
)
from bookfriend.journal import JournalStore
from bookfriend.journal_projector import JOURNAL_FILE_NAME, JOURNAL_STATE_NAME


def journal_ids(record: Any) -> list[str]:
    return [
        entry.id
        for entry in JournalStore(record.knowledge_root / JOURNAL_FILE_NAME).entries()
    ]


def read_state(record: Any) -> dict[str, Any]:
    return json.loads(
        (record.knowledge_root / JOURNAL_STATE_NAME).read_text(encoding="utf-8")
    )


def file_event_count(persistence: Any, session_id: str) -> int:
    return (
        len(
            persistence.path(session_id)
            .read_text(encoding="utf-8")
            .splitlines()
        )
        - 1
    )


def persisted_events(persistence: Any, session_id: str):
    handle = persistence.open(session_id, access="read")
    try:
        return list(handle.read())
    finally:
        handle.close()


def assistant_with_tool_call(call_id: str, turn: int) -> dict[str, Any]:
    return {
        "turn": turn,
        "step": 1,
        "message": {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "我先查一下。"},
                {
                    "type": "tool-call",
                    "id": call_id,
                    "name": "search_text",
                    "arguments": "{}",
                },
            ],
        },
        "stream": [{"kind": "text", "text": "我先查一下。", "time": 1}],
    }


def append_crashed_open_turn(
    persistence: JsonlSessionPersistence,
    session_id: str,
    *,
    turn: int = 2,
    question: str = "问二",
    call_id: str = "call-2",
) -> None:
    handle = persistence.open(session_id, access="write")
    try:
        session = handle.session
        session.append("turn/start", {"turn": turn, "turn_id": f"t{turn}"})
        session.append("user/message", user_message(question, f"u-{turn}"))
        session.append("step/start", {"turn": turn, "step": 1})
        session.append(
            "assistant/message", assistant_with_tool_call(call_id, turn)
        )
        session.append(
            "tool/call",
            {
                "turn": turn,
                "step": 1,
                "callId": call_id,
                "name": "search_text",
                "arguments": "{}",
            },
        )
        session.flush()
    finally:
        handle.close()


def test_crashed_open_turn_is_repaired_by_journal_reconcile_incrementally(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        handle = create_session(harness, record, "sess-open", created_at=1000)
        try:
            seed_turn(handle, turn=1, question="问一", answer="答一")
        finally:
            handle.close()
        first = harness.journal_projector.reconcile_book(record)
        assert first.entries_appended == 1
        assert journal_ids(record) == ["sess-open:1"]
        cursor_before = read_state(record)["sessions"]["sess-open"]
        assert cursor_before["last_turn"] == 1

        append_crashed_open_turn(harness.persistence, "sess-open")
        persisted_before = file_event_count(harness.persistence, "sess-open")
        assert persisted_events(harness.persistence, "sess-open")[-1].type == "tool/call"

        report = harness.journal_projector.reconcile_book(record)

        assert report.entries_appended == 1
        assert report.events_scanned == 8
        assert journal_ids(record) == ["sess-open:1", "sess-open:2"]
        entries = harness.journal_entries("sess-open")["entries"]
        assert [entry["id"] for entry in entries] == ["sess-open:1", "sess-open:2"]
        crashed = entries[1]
        assert crashed["question"] == "问二"
        assert crashed["status"] == "interrupted"
        assert crashed["tool_names"] == ["search_text"]
        persisted_journal = [
            entry.to_dict()
            for entry in JournalStore(
                record.knowledge_root / JOURNAL_FILE_NAME
            ).entries()
        ]
        assert entries == persisted_journal

        repaired = persisted_events(harness.persistence, "sess-open")
        assert len(repaired) == persisted_before + 3
        assert [event.type for event in repaired[-3:]] == [
            "tool/result",
            "step/end",
            "turn/end",
        ]
        tool_result = repaired[-3]
        assert tool_result.data["error"]["code"] == TOOL_OUTCOME_UNKNOWN
        assert tool_result.source_event_seqs == (persisted_before - 1,)
        assert repaired[-2].data == {"turn": 2, "step": 1}
        assert repaired[-1].data == {"turn": 2, "reason": {"kind": "interrupted"}}
        assert open_turn_closers(repaired) == []
        assert sum(1 for event in repaired if event.type == "turn/end") == 2

        state = read_state(record)["sessions"]["sess-open"]
        assert state["last_turn"] == 2
        assert state["last_event_seq"] == len(repaired) - 1
        assert (
            state["byte_offset"]
            == harness.persistence.path("sess-open").stat().st_size
        )

        again = harness.journal_projector.reconcile_book(record)
        assert again.entries_appended == 0
        assert again.events_scanned == 0
        assert again.bytes_read == 0
        assert file_event_count(harness.persistence, "sess-open") == len(repaired)
        assert journal_ids(record) == ["sess-open:1", "sess-open:2"]
        assert open_turn_closers(repaired) == []
    finally:
        harness.close()


def test_readonly_open_exposes_closers_without_writing_and_journal_matches_after_repair(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        handle = create_session(harness, record, "sess-ro", created_at=1000)
        handle.close()
        append_crashed_open_turn(harness.persistence, "sess-ro", turn=1)
        path = harness.persistence.path("sess-ro")
        before = path.read_bytes()
        state_before = read_state(record) if (
            record.knowledge_root / JOURNAL_STATE_NAME
        ).is_file() else None
        assert state_before is None

        readonly = harness.persistence.open("sess-ro", access="read")
        try:
            assert readonly.read()[-1].type == "tool/call"
            assert [event.type for event in readonly.session.events][-3:] == [
                "tool/result",
                "step/end",
                "turn/end",
            ]
            assert readonly.session.persisted_event_count == 5
            view = default_registry().snapshot(readonly.session)
            assert view["activeTurn"] is None
            assert view["latestTurn"]["status"] == "interrupted"
        finally:
            readonly.close()
        assert path.read_bytes() == before

        read_journal = harness.journal_entries("sess-ro")
        assert [entry["id"] for entry in read_journal["entries"]] == ["sess-ro:1"]
        sessions = harness.book_sessions(record.id)
        assert sessions[0]["message_count"] == 3
        assert path.read_bytes() == before

        report = harness.journal_projector.reconcile_book(record)
        assert report.entries_appended == 1
        assert journal_ids(record) == ["sess-ro:1"]
        read_journal = harness.journal_entries("sess-ro")
        persisted = [
            entry.to_dict()
            for entry in JournalStore(
                record.knowledge_root / JOURNAL_FILE_NAME
            ).entries()
        ]
        assert read_journal["entries"] == persisted
        assert read_journal["count"] == 1

        reopened = harness.persistence.open("sess-ro", access="read")
        try:
            events = list(reopened.read())
            assert [event.type for event in events][-3:] == [
                "tool/result",
                "step/end",
                "turn/end",
            ]
            assert [event.type for event in reopened.session.events] == [
                "turn/start",
                "user/message",
                "step/start",
                "assistant/message",
                "tool/call",
                "tool/result",
                "step/end",
                "turn/end",
            ]
        finally:
            reopened.close()
    finally:
        harness.close()


def test_repair_open_turns_statuses_idempotent_and_torn_tail(
    tmp_path: Path,
) -> None:
    persistence = JsonlSessionPersistence(tmp_path)

    missing = persistence.repair_open_turns("nope")
    assert missing.status == "missing"
    assert missing.appended == 0

    handle = persistence.create(SessionHeader(id="s1", created_at=1))
    handle.close()
    clean = persistence.repair_open_turns("s1")
    assert clean.status == "clean"
    assert clean.appended == 0

    handle = persistence.open("s1", access="write")
    session = handle.session
    session.append("turn/start", {"turn": 0, "turn_id": "t1"})
    session.append("step/start", {"turn": 0, "step": 1})
    session.append(
        "assistant/message", assistant_with_tool_call("call-1", 0)
    )
    session.flush()
    active = persistence.repair_open_turns("s1")
    assert active.status == "busy"
    assert file_event_count(persistence, "s1") == 3
    handle.close()

    repaired = persistence.repair_open_turns("s1")
    assert repaired.status == "repaired"
    assert [event.type for event in repaired.closers] == [
        "tool/result",
        "step/end",
        "turn/end",
    ]
    assert repaired.appended == 3
    assert repaired.closers[0].data["error"]["code"] == TOOL_NOT_STARTED
    assert repaired.closers[-1].data == {
        "turn": 0,
        "reason": {"kind": "interrupted"},
    }
    count_after = file_event_count(persistence, "s1")
    assert count_after == 6

    again = persistence.repair_open_turns("s1")
    assert again.status == "clean"
    assert again.appended == 0
    assert file_event_count(persistence, "s1") == count_after

    torn_path = persistence.path("s1")
    with torn_path.open("ab") as fh:
        fh.write(b'{"seq":99,"time":1,"type":"user/mess')
    torn_bytes = torn_path.read_bytes()
    torn = persistence.repair_open_turns("s1")
    assert torn.status == "torn"
    assert torn.appended == 0
    assert torn_path.read_bytes() == torn_bytes
    writable = persistence.open("s1", access="write")
    try:
        assert len(writable.read()) == 6
    finally:
        writable.close()
    assert torn_path.read_bytes() != torn_bytes

    handle = persistence.open("s1", access="write")
    session = handle.session
    session.append("turn/start", {"turn": 1, "turn_id": "t2"})
    session.flush()
    handle.close()
    with torn_path.open("ab") as fh:
        fh.write(b'{"seq":7,"time":1,"type":"tool/call"')
    repaired_torn = persistence.repair_open_turns("s1")
    assert repaired_torn.status == "repaired"
    assert [event.type for event in repaired_torn.closers] == ["turn/end"]
    events = persisted_events(persistence, "s1")
    assert events[-1].type == "turn/end"
    assert events[-1].data == {"turn": 1, "reason": {"kind": "interrupted"}}
    assert open_turn_closers(events) == []


def test_active_writer_is_not_closed_by_repair_or_reconcile(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        handle = create_session(harness, record, "sess-active", created_at=1000)
        try:
            seed_turn(handle, turn=1, question="问一", answer="答一")
        finally:
            handle.close()
        harness.journal_projector.reconcile_book(record)
        assert journal_ids(record) == ["sess-active:1"]

        active = harness.persistence.open("sess-active", access="write")
        session = active.session
        session.append("turn/start", {"turn": 2, "turn_id": "t2"})
        session.append("user/message", user_message("进行中", "u-2"))
        session.flush()
        size_before = harness.persistence.path("sess-active").stat().st_size

        assert harness.persistence.repair_open_turns("sess-active").status == "busy"
        report = harness.journal_projector.reconcile_book(record)
        assert report.entries_appended == 0
        assert report.sessions_changed == 0
        assert harness.persistence.path("sess-active").stat().st_size == size_before
        assert journal_ids(record) == ["sess-active:1"]
        assert [
            event.type
            for event in persisted_events(harness.persistence, "sess-active")
        ][-2:] == ["turn/start", "user/message"]

        session.append("step/start", {"turn": 2, "step": 1})
        session.append(
            "assistant/message",
            {
                "turn": 2,
                "step": 1,
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "答二"}],
                },
                "stream": [{"kind": "text", "text": "答二", "time": 1}],
            },
        )
        session.append("turn/end", {"turn": 2, "reason": {"kind": "completed"}})
        session.flush()
        active.close()

        report = harness.journal_projector.reconcile_book(record)
        assert report.entries_appended == 1
        assert journal_ids(record) == ["sess-active:1", "sess-active:2"]
        events = persisted_events(harness.persistence, "sess-active")
        assert [event.type for event in events].count("turn/end") == 2
        assert open_turn_closers(events) == []
    finally:
        harness.close()


def test_dry_run_reconcile_skips_repair_and_writes_nothing(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        handle = create_session(harness, record, "sess-dry", created_at=1000)
        try:
            seed_turn(handle, turn=1, question="问一", answer="答一")
        finally:
            handle.close()
        harness.journal_projector.reconcile_book(record)
        append_crashed_open_turn(harness.persistence, "sess-dry")
        path = harness.persistence.path("sess-dry")
        before = path.read_bytes()

        report = harness.journal_projector.reconcile_book(record, dry_run=True)

        assert path.read_bytes() == before
        assert report.dry_run is True
        assert report.entries_appended == 0
        assert journal_ids(record) == ["sess-dry:1"]
        assert persisted_events(harness.persistence, "sess-dry")[-1].type == "tool/call"
        assert open_turn_closers(
            persisted_events(harness.persistence, "sess-dry")
        ) != []
    finally:
        harness.close()


def test_project_session_enqueued_path_repairs_open_turn(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        handle = create_session(harness, record, "sess-enq", created_at=1000)
        handle.close()
        append_crashed_open_turn(harness.persistence, "sess-enq", turn=1)

        outcome = harness.journal_projector.project_session(record, "sess-enq")

        assert outcome.appended == 1
        assert journal_ids(record) == ["sess-enq:1"]
        assert [
            event.type
            for event in persisted_events(harness.persistence, "sess-enq")
        ][-3:] == ["tool/result", "step/end", "turn/end"]
        again = harness.journal_projector.project_session(record, "sess-enq")
        assert again.appended == 0
        assert journal_ids(record) == ["sess-enq:1"]
    finally:
        harness.close()


def test_tombstoned_session_is_not_repaired_or_resurrected(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        handle = create_session(harness, record, "sess-del", created_at=1000)
        handle.close()
        append_crashed_open_turn(harness.persistence, "sess-del", turn=1)
        path = harness.persistence.path("sess-del")
        tombstone = path.with_suffix(".deleted")
        tombstone.write_text('{"deletedAt":1}\n', encoding="utf-8")
        path.unlink()

        outcome = harness.persistence.repair_open_turns("sess-del")
        assert outcome.status == "missing"
        assert not path.exists()

        report = harness.journal_projector.reconcile_book(record)
        assert report.sessions == 0
        assert not path.exists()
        assert journal_ids(record) == []

        handles = [
            item
            for item in harness.persistence.list_ids()
            if item == "sess-del"
        ]
        assert handles == []
    finally:
        harness.close()


def test_repair_open_turn_with_unstarted_tool_call_uses_not_started_code(
    tmp_path: Path,
) -> None:
    persistence = JsonlSessionPersistence(tmp_path)
    handle = persistence.create(SessionHeader(id="s2", created_at=1))
    session = handle.session
    session.append("turn/start", {"turn": 0, "turn_id": "t1"})
    session.append("step/start", {"turn": 0, "step": 1})
    session.append(
        "assistant/message", assistant_with_tool_call("call-1", 0)
    )
    session.flush()
    handle.close()

    outcome = persistence.repair_open_turns("s2")
    assert outcome.status == "repaired"
    assert [event.type for event in outcome.closers] == [
        "tool/result",
        "step/end",
        "turn/end",
    ]
    assert outcome.closers[0].data["error"]["code"] == TOOL_NOT_STARTED
    assert outcome.closers[0].surface_op is not None
    assert outcome.closers[0].surface_op.op == "append"
    assert outcome.closers[1].data == {"turn": 0, "step": 1}
    assert outcome.closers[2].data == {
        "turn": 0,
        "reason": {"kind": "interrupted"},
    }
    events = persisted_events(persistence, "s2")
    assert events[-1].data["reason"]["kind"] == "interrupted"
    assert open_turn_closers(events) == []


def test_active_open_turn_saved_cursor_is_repaired_after_crash(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    handle = create_session(
        harness, record, "sess-crash-after-active", created_at=1000
    )
    try:
        session = handle.session
        session.append("turn/start", {"turn": 1, "turn_id": "t1"})
        session.append("user/message", user_message("崩溃前的问", "u-1"))
        session.append("step/start", {"turn": 1, "step": 1})
        session.flush()

        first = harness.journal_projector.reconcile_book(record)
        assert first.entries_appended == 0
        state = read_state(record)["sessions"]["sess-crash-after-active"]
        assert state["last_event_seq"] == -1
        assert state["last_turn"] == 0
        assert open_turn_closers(
            persisted_events(harness.persistence, "sess-crash-after-active")
        ) != []
    finally:
        handle.close()
    try:
        second = harness.journal_projector.reconcile_book(record)
        assert second.entries_appended == 1
        assert journal_ids(record) == ["sess-crash-after-active:1"]
        entries = harness.journal_entries("sess-crash-after-active")["entries"]
        assert entries[0]["question"] == "崩溃前的问"
        assert entries[0]["status"] == "interrupted"
        events = persisted_events(
            harness.persistence, "sess-crash-after-active"
        )
        assert [event.type for event in events][-2:] == [
            "step/end",
            "turn/end",
        ]
        assert events[-1].data == {
            "turn": 1,
            "reason": {"kind": "interrupted"},
        }
        assert open_turn_closers(events) == []
        state = read_state(record)["sessions"]["sess-crash-after-active"]
        assert state["last_turn"] == 1
        assert state["last_event_seq"] == len(events) - 1
    finally:
        harness.close()


def test_repair_all_open_turns_reports_clean_repaired_unreadable_and_skip(
    tmp_path: Path,
) -> None:
    persistence = JsonlSessionPersistence(tmp_path)
    clean = persistence.create(SessionHeader(id="clean", created_at=1))
    clean.close()
    open_handle = persistence.create(SessionHeader(id="open", created_at=2))
    open_handle.session.append("turn/start", {"turn": 0, "turn_id": "t1"})
    open_handle.session.flush()
    open_handle.close()
    corrupt_path = persistence.path("corrupt")
    corrupt_path.write_text("not a session\n", encoding="utf-8")
    skipped = persistence.create(SessionHeader(id="skip", created_at=3))
    skipped.close()

    results = persistence.repair_all_open_turns(skip=lambda sid: sid == "skip")

    assert {item.session_id: item.status for item in results} == {
        "clean": "clean",
        "corrupt": "unreadable",
        "open": "repaired",
    }
    assert file_event_count(persistence, "open") == 2
    assert file_event_count(persistence, "skip") == 0


def test_repair_open_turns_supports_forked_cause(tmp_path: Path) -> None:
    persistence = JsonlSessionPersistence(tmp_path)
    handle = persistence.create(SessionHeader(id="forked", created_at=1))
    handle.session.append("turn/start", {"turn": 0, "turn_id": "t1"})
    handle.session.flush()
    handle.close()

    outcome = persistence.repair_open_turns("forked", cause="forked")

    assert outcome.status == "repaired"
    assert outcome.closers[-1].data == {
        "turn": 0,
        "reason": {"kind": "forked"},
    }
