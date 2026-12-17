from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from a5_journal_helpers import (
    append_seeded_turn,
    append_raw_events,
    citation,
    completed_turn_events,
    create_session,
    make_cli_environment,
    make_data_env,
    seed_turn,
    write_raw_session,
)
from bookfriend import __main__ as bookfriend_main
from bookfriend import journal_cli
from bookfriend.journal import JournalEntry, JournalStore
from bookfriend.journal_projection import (
    filter_current_fingerprint,
    legacy_original_meta,
    project_journal_entries,
)
from bookfriend.journal_projector import (
    JOURNAL_ARCHIVE_DIR,
    JOURNAL_FILE_NAME,
    JOURNAL_STATE_NAME,
)
from bookfriend.knowledge_db import KnowledgeDB

JOURNAL = JOURNAL_FILE_NAME
STATE = JOURNAL_STATE_NAME


def journal_ids(record: Any) -> list[str]:
    return [
        entry.id
        for entry in JournalStore(record.knowledge_root / JOURNAL).entries()
    ]


def journal_entries(record: Any) -> list[JournalEntry]:
    return JournalStore(record.knowledge_root / JOURNAL).entries()


def events_count(harness: Any, session_id: str) -> int:
    return (
        len(
            harness.persistence.path(session_id)
            .read_text(encoding="utf-8")
            .splitlines()
        )
        - 1
    )


def read_state(record: Any) -> dict[str, Any]:
    return json.loads(
        (record.knowledge_root / STATE).read_text(encoding="utf-8")
    )


def archive_ids(record: Any, fingerprint: str) -> list[str]:
    path = record.knowledge_root / JOURNAL_ARCHIVE_DIR / f"{fingerprint}.jsonl"
    if not path.is_file():
        return []
    return [entry.id for entry in JournalStore(path).entries()]


def write_librarian(
    record: Any,
    cursor: str,
    *,
    runs: list[dict[str, Any]] | None = None,
) -> None:
    path = record.knowledge_root / "librarian.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "last_journal_id": cursor,
                "updated_at": "2026-01-01T00:00:00+00:00",
                "runs": runs if runs is not None else [],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def read_librarian(record: Any) -> dict[str, Any]:
    return json.loads(
        (record.knowledge_root / "librarian.json").read_text(encoding="utf-8")
    )


def test_reconcile_projects_current_fingerprint_and_is_idempotent(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        handle = create_session(harness, record, "sess-a", created_at=1000)
        try:
            seed_turn(
                handle,
                turn=1,
                question="问一",
                answer="答一",
                citations=(citation(1, 2, "一灯大师用一阳指替黄蓉疗伤。"),),
            )
            seed_turn(
                handle,
                turn=2,
                question="问二",
                answer="答二",
                tools=("search_text",),
            )
        finally:
            handle.close()
        handle = create_session(harness, record, "sess-b", created_at=2000)
        try:
            seed_turn(handle, turn=1, question="问三", answer="答三")
        finally:
            handle.close()
        journal_path = record.knowledge_root / JOURNAL
        state_path = record.knowledge_root / STATE
        assert not journal_path.exists()
        assert not state_path.exists()

        first = harness.journal_projector.reconcile_book(record)

        assert first.enabled is True
        assert first.sessions == 2
        assert first.sessions_processed == 2
        assert first.sessions_changed == 2
        assert first.entries_new == 3
        assert first.entries_appended == 3
        assert first.full_projections == 2
        assert first.entries_existing == 0
        assert first.archived_entries == 0
        assert first.bytes_read > 0
        assert journal_ids(record) == ["sess-a:1", "sess-a:2", "sess-b:1"]
        state = read_state(record)
        assert state["version"] == 1
        assert set(state["sessions"]) == {"sess-a", "sess-b"}
        for session_id in ("sess-a", "sess-b"):
            cursor = state["sessions"][session_id]
            path = harness.persistence.path(session_id)
            event_count = len(
                path.read_text(encoding="utf-8").splitlines()
            ) - 1
            assert cursor["fingerprint"] == "fp-1"
            assert cursor["last_event_seq"] == event_count - 1
            assert cursor["byte_offset"] == path.stat().st_size
        assert state["sessions"]["sess-a"]["last_turn"] == 2
        assert state["sessions"]["sess-b"]["last_turn"] == 1
        for session_id in ("sess-a", "sess-b"):
            read_side = harness.journal_entries(session_id)
            persisted = [
                entry.to_dict()
                for entry in JournalStore(journal_path).entries(
                    session_id=session_id
                )
            ]
            assert read_side["entries"] == persisted

        second = harness.journal_projector.reconcile_book(record)

        assert second.sessions == 2
        assert second.sessions_changed == 0
        assert second.entries_new == 0
        assert second.entries_appended == 0
        assert second.full_projections == 0
        assert second.events_scanned == 0
        assert second.bytes_read == 0
        assert journal_ids(record) == ["sess-a:1", "sess-a:2", "sess-b:1"]
    finally:
        harness.close()


def test_delete_session_cleans_journal_and_repairs_cursor(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path)
    try:
        for session_id, created_at, turns in (
            ("sess-a", 1000, 2),
            ("sess-b", 2000, 1),
            ("sess-c", 3000, 1),
        ):
            handle = create_session(
                harness, record, session_id, created_at=created_at
            )
            try:
                for turn in range(1, turns + 1):
                    seed_turn(
                        handle,
                        turn=turn,
                        question=f"{session_id}-{turn}",
                        answer=f"答{turn}",
                    )
            finally:
                handle.close()
        harness.journal_projector.reconcile_book(record)
        assert journal_ids(record) == [
            "sess-a:1",
            "sess-a:2",
            "sess-b:1",
            "sess-c:1",
        ]

        write_librarian(record, "sess-b:1", runs=[{"run_id": "keep"}])
        assert harness.delete_session("sess-b") is True
        assert journal_ids(record) == ["sess-a:1", "sess-a:2", "sess-c:1"]
        librarian = read_librarian(record)
        assert librarian["last_journal_id"] == "sess-a:2"
        assert librarian["runs"] == [{"run_id": "keep"}]
        state = read_state(record)
        assert set(state["sessions"]) == {"sess-a", "sess-c"}
        assert (
            harness.persistence.path("sess-b").with_suffix(".deleted").is_file()
        )

        write_librarian(record, "sess-c:1")
        handle = create_session(harness, record, "sess-d", created_at=4000)
        try:
            seed_turn(handle, turn=1, question="d", answer="d")
        finally:
            handle.close()
        harness.journal_projector.reconcile_book(record)
        assert harness.delete_session("sess-a") is True
        assert read_librarian(record)["last_journal_id"] == "sess-c:1"
        assert journal_ids(record) == ["sess-c:1", "sess-d:1"]

        write_librarian(record, "sess-c:1")
        assert harness.delete_session("sess-c") is True
        assert read_librarian(record)["last_journal_id"] == ""
        assert journal_ids(record) == ["sess-d:1"]
    finally:
        harness.close()


def test_delete_last_session_removes_journal_file(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path)
    try:
        handle = create_session(harness, record, "sess-a", created_at=1000)
        try:
            seed_turn(handle, turn=1, question="问一", answer="答一")
            seed_turn(handle, turn=2, question="问二", answer="答二")
        finally:
            handle.close()
        harness.journal_projector.reconcile_book(record)
        write_librarian(record, "sess-a:2")
        assert harness.delete_session("sess-a") is True
        assert not (record.knowledge_root / JOURNAL).exists()
        assert read_librarian(record)["last_journal_id"] == ""
        assert read_state(record)["sessions"] == {}
    finally:
        harness.close()


def test_delete_serializes_with_inflight_projection_and_does_not_resurrect(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    release = threading.Event()
    started = threading.Event()
    try:
        handle = create_session(harness, record, "sess-race", created_at=1000)
        try:
            seed_turn(handle, turn=1, question="问", answer="答")
        finally:
            handle.close()
        projector = harness.journal_projector
        original = projector._project_session_core

        def blocked(*args: Any, **kwargs: Any) -> Any:
            started.set()
            assert release.wait(5.0)
            return original(*args, **kwargs)

        monkeypatch.setattr(projector, "_project_session_core", blocked)
        assert projector.enqueue(record.id, "sess-race") is True
        assert started.wait(3.0)
        outcome: dict[str, Any] = {}

        def delete() -> None:
            outcome["deleted"] = harness.delete_session("sess-race")

        worker = threading.Thread(target=delete)
        worker.start()
        release.set()
        worker.join(5.0)
        assert projector.wait_idle(5.0)
        assert outcome.get("deleted") is True
        assert journal_ids(record) == []
        assert not (record.knowledge_root / JOURNAL).exists()
        assert "sess-race" not in read_state(record)["sessions"]
        assert not harness.persistence.path("sess-race").is_file()
        assert (
            harness.persistence.path("sess-race")
            .with_suffix(".deleted")
            .is_file()
        )
    finally:
        release.set()
        harness.close()


def test_reconcile_excludes_subagent_tombstoned_and_cleans_orphans(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path)
    try:
        parent = create_session(harness, record, "sess-parent", created_at=1000)
        try:
            seed_turn(parent, turn=1, question="父问", answer="父答")
        finally:
            parent.close()
        sub = create_session(
            harness,
            record,
            "sess-sub",
            created_at=2000,
            parent_session="sess-parent",
            origin="subagent",
            metadata={"bookId": record.id},
        )
        try:
            seed_turn(sub, turn=1, question="子问", answer="子答")
        finally:
            sub.close()
        child = create_session(
            harness,
            record,
            "sess-child",
            created_at=3000,
            parent_session="sess-parent",
        )
        try:
            seed_turn(child, turn=1, question="子二问", answer="子二答")
        finally:
            child.close()
        gone = create_session(harness, record, "sess-gone", created_at=4000)
        try:
            seed_turn(gone, turn=1, question="已删问", answer="已删答")
        finally:
            gone.close()

        first = harness.journal_projector.reconcile_book(record)
        assert first.sessions == 2
        assert journal_ids(record) == ["sess-parent:1", "sess-gone:1"]
        assert set(read_state(record)["sessions"]) == {
            "sess-parent",
            "sess-gone",
        }
        assert harness.journal_entries("sess-sub")["count"] == 1

        tombstone = harness.persistence.path("sess-gone").with_suffix(".deleted")
        tombstone.write_text("{}\n", encoding="utf-8")
        write_librarian(record, "sess-gone:1")
        second = harness.journal_projector.reconcile_book(record)
        assert second.archived_entries == 0
        assert second.tombstone_entries_removed == 1
        assert second.cursor_repaired is True
        assert (second.cursor_before, second.cursor_after) == (
            "sess-gone:1",
            "sess-parent:1",
        )
        assert journal_ids(record) == ["sess-parent:1"]
        assert set(read_state(record)["sessions"]) == {"sess-parent"}
        assert not (record.knowledge_root / JOURNAL_ARCHIVE_DIR).exists()

        assert harness.journal_projector.enqueue(record.id, "sess-sub") is True
        assert harness.journal_projector.wait_idle(5.0)
        assert journal_ids(record) == ["sess-parent:1"]
        assert "sess-sub" not in read_state(record)["sessions"]
    finally:
        harness.close()


def test_corpus_change_archives_and_rebuilds_with_cursor_repair(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        handle = create_session(harness, record, "sess-fp", created_at=1000)
        try:
            seed_turn(
                handle,
                turn=1,
                question="旧语料问",
                answer="旧答",
                fp_meta="fp-1",
                citations=(citation(1, 2, "一灯大师用一阳指替黄蓉疗伤。"),),
            )
        finally:
            handle.close()
        first = harness.journal_projector.reconcile_book(record)
        assert first.entries_appended == 1
        assert journal_ids(record) == ["sess-fp:1"]
        write_librarian(record, "sess-fp:1")

        record.corpus_fingerprint = "fp-2"
        append_seeded_turn(
            harness,
            "sess-fp",
            turn=2,
            question="新语料问",
            answer="新答",
            fp_meta="fp-2",
            citations=(citation(2, 4, "郭靖离开了桃花岛。"),),
        )
        second = harness.journal_projector.reconcile_book(record)
        assert second.archived_entries == 1
        assert second.entries_appended == 1
        assert second.cursor_repaired is True
        assert (second.cursor_before, second.cursor_after) == (
            "sess-fp:1",
            "",
        )
        assert journal_ids(record) == ["sess-fp:2"]
        assert [
            entry.corpus_fingerprint for entry in journal_entries(record)
        ] == ["fp-2"]
        assert archive_ids(record, "fp-1") == ["sess-fp:1"]
        assert read_librarian(record)["last_journal_id"] == ""

        write_librarian(record, "sess-fp:2")
        record.corpus_fingerprint = "fp-1"
        third = harness.journal_projector.reconcile_book(record)
        assert third.archived_entries == 1
        assert third.entries_appended == 1
        assert third.cursor_repaired is True
        assert (third.cursor_before, third.cursor_after) == (
            "sess-fp:2",
            "",
        )
        assert journal_ids(record) == ["sess-fp:1"]
        assert [
            entry.corpus_fingerprint for entry in journal_entries(record)
        ] == ["fp-1"]
        assert archive_ids(record, "fp-1") == ["sess-fp:1"]
        assert archive_ids(record, "fp-2") == ["sess-fp:2"]
        assert read_librarian(record)["last_journal_id"] == ""
        assert [
            entry.id
            for entry in JournalStore(
                record.knowledge_root / JOURNAL
            ).since("")
        ] == ["sess-fp:1"]

        fourth = harness.journal_projector.reconcile_book(record)
        assert fourth.entries_appended == 0
        assert fourth.archived_entries == 0
        assert fourth.full_projections == 0
        assert fourth.sessions_changed == 0
        assert journal_ids(record) == ["sess-fp:1"]
        assert archive_ids(record, "fp-1") == ["sess-fp:1"]
        assert archive_ids(record, "fp-2") == ["sess-fp:2"]
    finally:
        harness.close()


def test_worker_after_corpus_change_does_not_resurrect_old_fingerprint(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        handle = create_session(harness, record, "sess-fp", created_at=1000)
        try:
            seed_turn(
                handle, turn=1, question="旧问", answer="旧答", fp_meta="fp-1"
            )
        finally:
            handle.close()
        harness.journal_projector.reconcile_book(record)
        assert journal_ids(record) == ["sess-fp:1"]

        record.corpus_fingerprint = "fp-2"
        append_seeded_turn(
            harness, "sess-fp", turn=2, question="新问", answer="新答", fp_meta="fp-2"
        )
        assert harness.journal_projector.enqueue(record.id, "sess-fp") is True
        assert harness.journal_projector.wait_idle(5.0)
        assert journal_ids(record) == ["sess-fp:1", "sess-fp:2"]
        state = read_state(record)["sessions"]["sess-fp"]
        assert state["fingerprint"] == "fp-2"
        assert state["last_turn"] == 2

        report = harness.journal_projector.reconcile_book(record)
        assert report.archived_entries == 1
        assert journal_ids(record) == ["sess-fp:2"]
        assert archive_ids(record, "fp-1") == ["sess-fp:1"]
        assert read_state(record)["sessions"]["sess-fp"]["fingerprint"] == "fp-2"
    finally:
        harness.close()


def test_same_id_across_fingerprints_is_kept_in_per_fingerprint_archive(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        handle = create_session(
            harness,
            record,
            "sess-legacy",
            created_at=1000,
            metadata={"corpusFingerprint": ""},
        )
        try:
            seed_turn(handle, turn=1, question="问", answer="答")
        finally:
            handle.close()

        record.corpus_fingerprint = "fp-1"
        first = harness.journal_projector.reconcile_book(record)
        assert first.entries_appended == 1
        assert [
            entry.corpus_fingerprint for entry in journal_entries(record)
        ] == ["fp-1"]

        record.corpus_fingerprint = "fp-2"
        second = harness.journal_projector.reconcile_book(record)
        assert second.archived_entries == 1
        assert second.entries_appended == 1
        assert [
            entry.corpus_fingerprint for entry in journal_entries(record)
        ] == ["fp-2"]
        assert archive_ids(record, "fp-1") == ["sess-legacy:1"]

        record.corpus_fingerprint = "fp-3"
        third = harness.journal_projector.reconcile_book(record)
        assert third.archived_entries == 1
        assert third.entries_appended == 1
        assert [
            entry.corpus_fingerprint for entry in journal_entries(record)
        ] == ["fp-3"]
        assert archive_ids(record, "fp-2") == ["sess-legacy:1"]
        assert archive_ids(record, "fp-1") == ["sess-legacy:1"]

        record.corpus_fingerprint = "fp-2"
        fourth = harness.journal_projector.reconcile_book(record)
        assert fourth.archived_entries == 1
        assert fourth.entries_appended == 1
        assert [
            entry.corpus_fingerprint for entry in journal_entries(record)
        ] == ["fp-2"]
        for fingerprint in ("fp-1", "fp-2", "fp-3"):
            assert archive_ids(record, fingerprint) == ["sess-legacy:1"]
            archived = JournalStore(
                record.knowledge_root
                / JOURNAL_ARCHIVE_DIR
                / f"{fingerprint}.jsonl"
            ).entries()
            assert [entry.corpus_fingerprint for entry in archived] == [
                fingerprint
            ]
    finally:
        harness.close()


def test_state_corruption_missing_and_journal_loss_rebuild_idempotently(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        handle = create_session(harness, record, "sess-a", created_at=1000)
        try:
            seed_turn(handle, turn=1, question="问一", answer="答一")
        finally:
            handle.close()
        harness.journal_projector.reconcile_book(record)
        journal_path = record.knowledge_root / JOURNAL
        state_path = record.knowledge_root / STATE
        original = journal_path.read_text(encoding="utf-8")

        state_path.write_text("{broken", encoding="utf-8")
        report = harness.journal_projector.reconcile_book(record)
        assert report.state_rebuilt is True
        assert report.full_projections == 1
        assert report.entries_new == 0
        assert report.entries_appended == 0
        assert report.sessions_changed == 1
        assert journal_path.read_text(encoding="utf-8") == original
        assert read_state(record)["version"] == 1

        state_path.write_text(
            json.dumps({"version": 99, "sessions": {}}), encoding="utf-8"
        )
        report = harness.journal_projector.reconcile_book(record)
        assert report.state_rebuilt is True
        assert report.full_projections == 1
        assert journal_path.read_text(encoding="utf-8") == original

        state_path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "sessions": {"sess-a": {"last_event_seq": "bad"}},
                }
            ),
            encoding="utf-8",
        )
        report = harness.journal_projector.reconcile_book(record)
        assert report.state_rebuilt is True
        assert report.full_projections == 1
        assert journal_path.read_text(encoding="utf-8") == original

        state_path.unlink()
        journal_path.unlink()
        report = harness.journal_projector.reconcile_book(record)
        assert report.state_rebuilt is False
        assert report.full_projections == 1
        assert report.entries_new == 1
        assert report.entries_appended == 1
        assert journal_ids(record) == ["sess-a:1"]

        journal_path.unlink()
        report = harness.journal_projector.reconcile_book(record)
        assert report.full_projections == 1
        assert report.entries_appended == 1
        assert journal_ids(record) == ["sess-a:1"]

        state_path.unlink()
        report = harness.journal_projector.reconcile_book(record)
        assert report.full_projections == 1
        assert report.entries_new == 0
        assert report.entries_appended == 0
        assert report.sessions_changed == 1
        assert journal_ids(record) == ["sess-a:1"]
        assert read_state(record)["sessions"]["sess-a"]["last_turn"] == 1
    finally:
        harness.close()


def test_crash_between_append_and_state_replay_is_idempotent(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        handle = create_session(harness, record, "sess-a", created_at=1000)
        try:
            seed_turn(handle, turn=1, question="问一", answer="答一")
        finally:
            handle.close()
        harness.journal_projector.reconcile_book(record)
        state_before = read_state(record)

        append_seeded_turn(harness, "sess-a", turn=2, question="问二", answer="答二")
        read = harness.persistence.open("sess-a", access="read")
        try:
            header = read.header
            events = list(read.read())
        finally:
            read.close()
        projection = project_journal_entries(
            session_id="sess-a",
            header=header,
            events=events,
            record=record,
            legacy_meta=legacy_original_meta(record, "sess-a", header),
        )
        active = filter_current_fingerprint(
            projection.entries,
            current_fingerprint=record.corpus_fingerprint,
            default_fingerprint=projection.default_fingerprint,
        )
        assert (
            JournalStore(record.knowledge_root / JOURNAL).append_many(
                [entry for entry in active if entry.id == "sess-a:2"]
            )
            == 1
        )
        assert journal_ids(record) == ["sess-a:1", "sess-a:2"]
        assert read_state(record) == state_before

        report = harness.journal_projector.reconcile_book(record)
        assert report.full_projections == 0
        assert report.entries_new == 0
        assert report.entries_appended == 0
        assert report.sessions_changed == 1
        assert journal_ids(record) == ["sess-a:1", "sess-a:2"]
        state = read_state(record)
        assert state["sessions"]["sess-a"]["last_turn"] == 2
        assert (
            state["sessions"]["sess-a"]["byte_offset"]
            == harness.persistence.path("sess-a").stat().st_size
        )
        again = harness.journal_projector.reconcile_book(record)
        assert again.entries_new == 0
        assert again.entries_appended == 0
        assert again.bytes_read == 0
        assert journal_ids(record) == ["sess-a:1", "sess-a:2"]
    finally:
        harness.close()


def test_torn_session_tail_is_not_projected_until_repaired(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        handle = create_session(harness, record, "sess-torn", created_at=1000)
        try:
            seed_turn(handle, turn=1, question="问一", answer="答一")
        finally:
            handle.close()
        harness.journal_projector.reconcile_book(record)
        path = harness.persistence.path("sess-torn")
        with path.open("ab") as fh:
            fh.write(b'{"seq":99,"time":1,"type":"user/mess')

        report = harness.journal_projector.reconcile_book(record)
        assert report.sessions == 1
        assert report.sessions_processed == 1
        assert report.entries_appended == 0
        assert report.full_projections == 0
        assert journal_ids(record) == ["sess-torn:1"]
        assert read_state(record)["sessions"]["sess-torn"]["last_turn"] == 1

        handle = harness.persistence.open("sess-torn", access="write")
        try:
            seed_turn(handle, turn=2, question="问二", answer="答二")
            handle.session.flush()
        finally:
            handle.close()
        report = harness.journal_projector.reconcile_book(record)
        assert report.full_projections == 0
        assert report.entries_appended == 1
        assert journal_ids(record) == ["sess-torn:1", "sess-torn:2"]
        assert read_state(record)["sessions"]["sess-torn"]["last_turn"] == 2
    finally:
        harness.close()


def test_invalid_state_offset_falls_back_to_full_read_and_repairs(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        handle = create_session(harness, record, "sess-a", created_at=1000)
        try:
            seed_turn(handle, turn=1, question="问一", answer="答一")
            seed_turn(handle, turn=2, question="问二", answer="答二")
        finally:
            handle.close()
        harness.journal_projector.reconcile_book(record)
        state_path = record.knowledge_root / STATE
        state = read_state(record)
        expected_events = len(
            harness.persistence.path("sess-a")
            .read_text(encoding="utf-8")
            .splitlines()
        ) - 1
        state["sessions"]["sess-a"]["byte_offset"] = 10**9
        state_path.write_text(json.dumps(state), encoding="utf-8")

        report = harness.journal_projector.reconcile_book(record)

        assert report.full_projections == 1
        assert report.events_scanned == expected_events
        assert report.entries_new == 0
        assert report.entries_appended == 0
        repaired = read_state(record)["sessions"]["sess-a"]
        assert (
            repaired["byte_offset"]
            == harness.persistence.path("sess-a").stat().st_size
        )
        assert repaired["last_turn"] == 2
    finally:
        harness.close()


def test_reconcile_batches_append_and_limits_append_many_calls(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    calls: list[int] = []
    original = JournalStore.append_many

    def counted(self: JournalStore, entries: Any) -> int:
        batch = list(entries)
        calls.append(len(batch))
        return original(self, batch)

    monkeypatch.setattr(JournalStore, "append_many", counted)
    try:
        for index in range(3):
            handle = create_session(
                harness, record, f"sess-{index}", created_at=1000 + index
            )
            try:
                seed_turn(handle, turn=1, question=f"问{index}", answer=f"答{index}")
            finally:
                handle.close()
        report = harness.journal_projector.reconcile_book(record, batch_size=2)
        assert report.entries_appended == 3
        assert calls == [2, 1]
        assert journal_ids(record) == [
            "sess-0:1",
            "sess-1:1",
            "sess-2:1",
        ]
    finally:
        harness.close()


def test_projection_failure_is_recovered_by_next_enqueue_or_reconcile(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    original = JournalStore.append_many
    failures = {"remaining": 1}

    def flaky(self: JournalStore, entries: Any) -> int:
        if failures["remaining"] > 0:
            failures["remaining"] -= 1
            raise OSError("disk temporarily unavailable")
        return original(self, entries)

    monkeypatch.setattr(JournalStore, "append_many", flaky)
    try:
        handle = create_session(harness, record, "sess-fail", created_at=1000)
        try:
            seed_turn(handle, turn=1, question="问一", answer="答一")
        finally:
            handle.close()
        assert harness.journal_projector.enqueue(record.id, "sess-fail") is True
        assert harness.journal_projector.wait_idle(5.0)
        assert not (record.knowledge_root / JOURNAL).exists()
        assert not (record.knowledge_root / STATE).exists()

        append_seeded_turn(
            harness, "sess-fail", turn=2, question="问二", answer="答二"
        )
        assert harness.journal_projector.enqueue(record.id, "sess-fail") is True
        assert harness.journal_projector.wait_idle(5.0)
        assert journal_ids(record) == ["sess-fail:1", "sess-fail:2"]
        state = read_state(record)["sessions"]["sess-fail"]
        assert state["last_turn"] == 2
        assert state["last_event_seq"] == int(events_count(harness, "sess-fail")) - 1

        failures["remaining"] = 1
        handle = create_session(harness, record, "sess-fail-2", created_at=2000)
        try:
            seed_turn(handle, turn=1, question="问三", answer="答三")
        finally:
            handle.close()
        assert (
            harness.journal_projector.enqueue(record.id, "sess-fail-2")
            is True
        )
        assert harness.journal_projector.wait_idle(5.0)
        assert journal_ids(record) == ["sess-fail:1", "sess-fail:2"]
        monkeypatch.setattr(JournalStore, "append_many", original)
        report = harness.journal_projector.reconcile_book(record)
        assert report.entries_appended == 1
        assert journal_ids(record) == [
            "sess-fail:1",
            "sess-fail:2",
            "sess-fail-2:1",
        ]
    finally:
        harness.close()


def test_concurrent_enqueues_and_reconcile_are_serialized_without_duplicates(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        for index in range(3):
            handle = create_session(
                harness, record, f"sess-{index}", created_at=1000 + index
            )
            try:
                seed_turn(
                    handle,
                    turn=1,
                    question=f"问{index}",
                    answer=f"答{index}",
                )
            finally:
                handle.close()
        barrier = threading.Barrier(6)
        errors: list[BaseException] = []
        projector = harness.journal_projector

        def enqueue(index: int) -> None:
            try:
                barrier.wait(5.0)
                projector.enqueue(record.id, f"sess-{index % 3}")
            except BaseException as error:
                errors.append(error)

        def reconcile() -> None:
            try:
                barrier.wait(5.0)
                projector.reconcile_book(record)
            except BaseException as error:
                errors.append(error)

        threads = [
            threading.Thread(target=enqueue, args=(index,))
            for index in range(4)
        ] + [threading.Thread(target=reconcile) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10.0)
        assert errors == []
        assert projector.wait_idle(5.0)
        assert journal_ids(record) == [
            "sess-0:1",
            "sess-1:1",
            "sess-2:1",
        ]
        lines = [
            line
            for line in (record.knowledge_root / JOURNAL)
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip()
        ]
        assert len(lines) == 3
        assert set(read_state(record)["sessions"]) == {
            "sess-0",
            "sess-1",
            "sess-2",
        }
    finally:
        harness.close()


def test_append_many_uses_single_fsync_and_dedupes(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import bookfriend.journal as journal_module

    store = JournalStore(tmp_path / "journal.jsonl")
    fsyncs: list[int] = []
    original = journal_module.os.fsync

    def counting(fd: int) -> None:
        fsyncs.append(fd)
        original(fd)

    monkeypatch.setattr(journal_module.os, "fsync", counting)
    entries = [
        JournalEntry(
            id=f"s:{turn}",
            book_id="b",
            session_id="s",
            turn=turn,
            status="ok",
            question=f"问{turn}",
        )
        for turn in range(1, 4)
    ]
    assert store.append_many(entries) == 3
    assert len(fsyncs) == 1
    assert store.append_many(entries + [JournalEntry(id="s:4", book_id="b", session_id="s", turn=4, status="ok", question="问4")]) == 1
    assert len(fsyncs) == 2
    assert store.append_many([]) == 0
    assert store.append_many(entries) == 0
    assert len(fsyncs) == 2
    assert [entry.id for entry in store.entries()] == [
        "s:1",
        "s:2",
        "s:3",
        "s:4",
    ]


def test_long_session_incremental_projection_does_not_rescan(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        turns = 1000
        events: list[Any] = []
        for turn in range(1, turns + 1):
            events.extend(
                completed_turn_events(
                    len(events),
                    turn,
                    question=f"问{turn}",
                    answer=f"答{turn}",
                )
            )
        write_raw_session(harness, record, "sess-long", events)
        path = harness.persistence.path("sess-long")
        full_size = path.stat().st_size

        full = harness.journal_projector.reconcile_book(record)
        assert full.entries_appended == turns
        assert full.full_projections == 1
        assert full.events_scanned == len(events)
        assert full.bytes_read == full_size
        assert len(journal_entries(record)) == turns

        extra = completed_turn_events(
            len(events),
            turns + 1,
            question="问1001",
            answer="答1001",
        )
        appended_bytes = append_raw_events(harness, "sess-long", extra)
        outcome = harness.journal_projector.project_session(record, "sess-long")
        assert outcome.full is False
        assert outcome.events_scanned == len(extra) == 4
        assert outcome.bytes_read == len(appended_bytes)
        assert outcome.bytes_read < 4096
        assert outcome.bytes_read < full_size // 50
        assert outcome.appended == 1
        assert [entry.id for entry in outcome.entries] == ["sess-long:1001"]
        assert len(journal_entries(record)) == turns + 1
        state = read_state(record)["sessions"]["sess-long"]
        assert state["last_event_seq"] == len(events) + len(extra) - 1
        assert state["last_turn"] == turns + 1
        assert state["byte_offset"] == path.stat().st_size

        again = harness.journal_projector.project_session(record, "sess-long")
        assert again.full is False
        assert again.events_scanned == 0
        assert again.bytes_read == 0
        assert again.appended == 0

        reconcile = harness.journal_projector.reconcile_book(record)
        assert reconcile.events_scanned == 0
        assert reconcile.bytes_read == 0
        assert reconcile.full_projections == 0
        assert reconcile.entries_appended == 0
        assert len(journal_entries(record)) == turns + 1
    finally:
        harness.close()


def test_turn_by_turn_incremental_scans_each_event_once(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        write_raw_session(harness, record, "sess-step", [])
        events_per_turn = 4
        turns = 30
        scanned_total = 0
        bytes_total = 0
        for turn in range(1, turns + 1):
            batch = completed_turn_events(
                (turn - 1) * events_per_turn,
                turn,
                question=f"问{turn}",
                answer=f"答{turn}",
            )
            appended = append_raw_events(harness, "sess-step", batch)
            outcome = harness.journal_projector.project_session(
                record, "sess-step"
            )
            assert outcome.full is (turn == 1)
            assert outcome.events_scanned == events_per_turn
            if turn == 1:
                assert outcome.bytes_read == harness.persistence.path(
                    "sess-step"
                ).stat().st_size
            else:
                assert outcome.bytes_read == len(appended)
            assert outcome.appended == 1
            scanned_total += outcome.events_scanned
            bytes_total += outcome.bytes_read
        assert scanned_total == turns * events_per_turn
        assert bytes_total == harness.persistence.path("sess-step").stat().st_size
        assert [entry.id for entry in journal_entries(record)] == [
            f"sess-step:{turn}" for turn in range(1, turns + 1)
        ]
    finally:
        harness.close()


def test_cli_backfill_dry_run_apply_idempotent_and_disabled(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
    data_root, library, record, harness = make_cli_environment(tmp_path)
    try:
        handle = create_session(
            harness, record, "sess-cli-1", created_at=1000
        )
        try:
            seed_turn(
                handle,
                turn=1,
                question="问一",
                answer="答一",
                citations=(citation(1, 2, "一灯大师用一阳指替黄蓉疗伤。"),),
            )
            seed_turn(
                handle,
                turn=2,
                question="问二",
                answer="答二",
                end_reason={"kind": "aborted", "reason": {"kind": "user"}},
            )
        finally:
            handle.close()
        handle = create_session(
            harness, record, "sess-cli-2", created_at=2000
        )
        try:
            seed_turn(handle, turn=1, question="问三", answer="答三")
        finally:
            handle.close()
    finally:
        harness.close()
    journal_path = record.knowledge_root / JOURNAL
    state_path = record.knowledge_root / STATE
    knowledge_root = record.knowledge_root

    rc = journal_cli.main(
        [
            "backfill",
            "--library-root",
            str(library.root),
            "--dry-run",
            "--json",
        ]
    )
    assert rc == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["dry_run"] is True
    assert dry["enabled"] is True
    assert dry["totals"]["books"] == 1
    assert dry["totals"]["sessions"] == 2
    assert dry["totals"]["entries_new"] == 3
    assert dry["totals"]["entries_appended"] == 0
    assert dry["totals"]["full_projections"] == 2
    assert not journal_path.exists()
    assert not state_path.exists()
    assert not (knowledge_root / JOURNAL_ARCHIVE_DIR).exists()
    assert not (knowledge_root / "librarian.json").exists()
    assert not (knowledge_root / "knowledge.db").exists()

    rc = journal_cli.main(
        [
            "backfill",
            "--library-root",
            str(library.root),
            "--book",
            record.id,
            "--batch",
            "1",
            "--json",
        ]
    )
    assert rc == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["dry_run"] is False
    assert applied["totals"]["books"] == 1
    assert applied["totals"]["entries_appended"] == 3
    assert applied["totals"]["sessions_changed"] == 2
    assert journal_ids(record) == [
        "sess-cli-1:1",
        "sess-cli-1:2",
        "sess-cli-2:1",
    ]
    assert state_path.is_file()
    assert (knowledge_root / "knowledge.db").is_file()
    assert (
        KnowledgeDB(knowledge_root).overview(record.id)["journal"] == 3
    )

    rc = journal_cli.main(
        [
            "backfill",
            "--library-root",
            str(library.root),
            "--dry-run",
            "--json",
        ]
    )
    assert rc == 0
    dry_again = json.loads(capsys.readouterr().out)
    assert dry_again["totals"]["entries_new"] == 0
    assert dry_again["totals"]["sessions_changed"] == 0
    assert dry_again["totals"]["full_projections"] == 0
    assert dry_again["totals"]["bytes_read"] == 0

    rc = journal_cli.main(
        ["backfill", "--library-root", str(library.root), "--json"]
    )
    assert rc == 0
    applied_again = json.loads(capsys.readouterr().out)
    assert applied_again["totals"]["entries_appended"] == 0
    assert applied_again["totals"]["sessions_changed"] == 0

    rc = journal_cli.main(
        ["backfill", "--library-root", str(library.root)]
    )
    assert rc == 0
    human = capsys.readouterr().out
    assert "journal backfill (apply)" in human
    assert record.id in human

    rc = bookfriend_main.main(
        [
            "journal",
            "backfill",
            "--library-root",
            str(library.root),
            "--dry-run",
            "--json",
        ]
    )
    assert rc == 0
    dispatched = json.loads(capsys.readouterr().out)
    assert dispatched["command"] == "backfill"
    assert dispatched["totals"]["entries_new"] == 0

    missing_root = tmp_path / "missing-library"
    rc = journal_cli.main(
        [
            "backfill",
            "--library-root",
            str(missing_root),
            "--json",
        ]
    )
    assert rc == 0
    empty = json.loads(capsys.readouterr().out)
    assert empty["totals"]["books"] == 0
    assert not missing_root.exists()

    rc = journal_cli.main(
        [
            "backfill",
            "--library-root",
            str(library.root),
            "--book",
            "no-such-book",
        ]
    )
    assert rc == 2
    assert "找不到书" in capsys.readouterr().err

    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "off")
    rc = journal_cli.main(
        [
            "backfill",
            "--library-root",
            str(library.root),
            "--dry-run",
            "--json",
        ]
    )
    assert rc == 0
    disabled_dry = json.loads(capsys.readouterr().out)
    assert disabled_dry["enabled"] is False
    rc = journal_cli.main(
        ["backfill", "--library-root", str(library.root)]
    )
    assert rc == 2
    assert "BOOKFRIEND_JOURNAL_PROJECTION=off" in capsys.readouterr().err


def test_projection_switch_off_blocks_writes_but_keeps_reads_and_delete(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "off")
    record, harness = make_data_env(tmp_path, fingerprint="fp-1")
    try:
        handle = create_session(harness, record, "sess-off", created_at=1000)
        try:
            seed_turn(handle, turn=1, question="问一", answer="答一")
            seed_turn(handle, turn=2, question="问二", answer="答二")
        finally:
            handle.close()
        assert harness.journal_projector.enabled is False
        assert harness.journal_projector.enqueue(record.id, "sess-off") is False
        report = harness.journal_projector.reconcile_book(record)
        assert report.enabled is False
        assert not (record.knowledge_root / JOURNAL).exists()
        assert not (record.knowledge_root / STATE).exists()
        assert harness.journal_entries("sess-off")["count"] == 2

        monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "on")
        assert harness.journal_projector.reconcile_book(record).entries_appended == 2
        assert journal_ids(record) == ["sess-off:1", "sess-off:2"]

        monkeypatch.setenv("BOOKFRIEND_JOURNAL_PROJECTION", "off")
        append_seeded_turn(harness, "sess-off", turn=3, question="问三", answer="答三")
        off_report = harness.journal_projector.reconcile_book(record)
        assert off_report.enabled is False
        assert journal_ids(record) == ["sess-off:1", "sess-off:2"]
        assert harness.journal_entries("sess-off")["count"] == 3

        write_librarian(record, "sess-off:2")
        assert harness.delete_session("sess-off") is True
        assert not (record.knowledge_root / JOURNAL).exists()
        assert read_librarian(record)["last_journal_id"] == ""
    finally:
        harness.close()
