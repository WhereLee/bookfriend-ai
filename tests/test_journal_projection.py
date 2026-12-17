from __future__ import annotations

import json
from pathlib import Path

from a5_journal_helpers import (
    FIXED_MS,
    citation,
    completed_turn_events,
    create_session,
    make_harness,
    make_record,
    seed_turn,
    write_raw_session,
)
from bookfriend.harness.session.types import SessionEvent
from bookfriend.journal import journal_digest
from bookfriend.journal_projection import (
    filter_current_fingerprint,
    legacy_original_meta,
    project_journal_entries,
)


def test_projection_matches_golden_entries_and_digest(tmp_path: Path) -> None:
    record = make_record(tmp_path, fingerprint="fp-1")
    harness = make_harness(tmp_path, record)
    try:
        handle = create_session(harness, record, "sess-rich")
        try:
            seed_turn(
                handle,
                turn=1,
                question="一灯用什么功夫替黄蓉疗伤？",
                answer="一阳指。" * 3,
                runtime_context=True,
                tools=("search_text", "read_chapter", "search_text"),
                citations=(
                    citation(1, 2, "一灯大师用一阳指替黄蓉疗伤。", kind="read"),
                    citation(1, 5, "一阳指是王重阳的绝学。", kind="quoted"),
                ),
            )
            seed_turn(
                handle,
                turn=2,
                question="郭靖在哪里？",
                answer="桃" + "花岛" * 400,
                tools=("stats",),
                citations=(citation(2, 4, "郭靖离开了桃花岛。"),),
            )
        finally:
            handle.close()
        expected = harness.journal_entries("sess-rich")
        read = harness.persistence.open("sess-rich", access="read")
        try:
            header = read.header
            events = list(read.read())
        finally:
            read.close()
    finally:
        harness.close()

    projection = project_journal_entries(
        session_id="sess-rich",
        header=header,
        events=events,
        record=record,
        legacy_meta=legacy_original_meta(record, "sess-rich", header),
    )
    filtered = filter_current_fingerprint(
        projection.entries,
        current_fingerprint=record.corpus_fingerprint,
        default_fingerprint=projection.default_fingerprint,
    )
    assert projection.default_fingerprint == "fp-1"
    assert projection.events_scanned == len(events)
    assert projection.next_event_seq == int(events[-1].seq)
    assert projection.last_turn == 2
    assert [entry.to_dict() for entry in filtered] == expected["entries"]
    assert journal_digest(filtered, limit=8) == expected["digest"]


def test_incremental_tail_uses_event_seq_not_list_index(
    tmp_path: Path,
) -> None:
    record = make_record(tmp_path, fingerprint="fp-1")
    harness = make_harness(tmp_path, record)
    try:
        prefix = [
            SessionEvent(
                seq=index,
                time=FIXED_MS + index,
                type="tool/call",
                data={
                    "turn": 0,
                    "step": 1,
                    "callId": f"pre-{index}",
                    "name": "stats",
                    "arguments": "{}",
                },
            )
            for index in range(8)
        ]
        turn1 = completed_turn_events(
            len(prefix), 1, question="第一问", answer="第一答"
        )
        events = prefix + turn1
        turn1_end = int(events[-1].seq)
        events.extend(
            completed_turn_events(
                len(events), 2, question="第二问", answer="第二答"
            )
        )
        write_raw_session(harness, record, "sess-incremental", events)
        read = harness.persistence.open("sess-incremental", access="read")
        try:
            header = read.header
            persisted = list(read.read())
        finally:
            read.close()
    finally:
        harness.close()

    turn2_tail = persisted[turn1_end + 1 :]
    assert turn1_end >= 9
    assert len(turn2_tail) < turn1_end
    incremental = project_journal_entries(
        session_id="sess-incremental",
        header=header,
        events=turn2_tail,
        record=record,
        after_event_seq=turn1_end,
    )
    assert [entry.turn for entry in incremental.entries] == [2]
    assert incremental.entries[0].question == "第二问"
    assert incremental.entries[0].answer_excerpt == "第二答"
    assert incremental.next_event_seq == int(persisted[-1].seq)
    assert incremental.last_turn == 2
    assert incremental.events_scanned == len(turn2_tail)

    full_with_cursor = project_journal_entries(
        session_id="sess-incremental",
        header=header,
        events=persisted,
        record=record,
        after_event_seq=turn1_end,
    )
    assert [entry.to_dict() for entry in full_with_cursor.entries] == [
        entry.to_dict() for entry in incremental.entries
    ]
    assert full_with_cursor.events_scanned == len(turn2_tail)
    assert full_with_cursor.next_event_seq == incremental.next_event_seq


def test_incremental_projection_waits_for_closed_turn(tmp_path: Path) -> None:
    record = make_record(tmp_path, fingerprint="fp-1")
    harness = make_harness(tmp_path, record)
    try:
        events = completed_turn_events(0, 1, question="问一", answer="答一")
        turn1_end = int(events[-1].seq)
        open_turn = completed_turn_events(
            len(events), 2, question="问二", answer="答二"
        )[:-1]
        events.extend(open_turn)
        write_raw_session(harness, record, "sess-open", events)
        read = harness.persistence.open("sess-open", access="read")
        try:
            header = read.header
            persisted = list(read.read())
        finally:
            read.close()
    finally:
        harness.close()

    incremental = project_journal_entries(
        session_id="sess-open",
        header=header,
        events=persisted,
        record=record,
        after_event_seq=turn1_end,
    )
    assert incremental.entries == []
    assert incremental.next_event_seq == turn1_end
    assert incremental.last_turn == 0
    assert incremental.events_scanned == len(open_turn)

    full = project_journal_entries(
        session_id="sess-open",
        header=header,
        events=persisted,
        record=record,
    )
    assert [entry.turn for entry in full.entries] == [1]
    assert full.next_event_seq == turn1_end
    assert full.last_turn == 1


def test_fingerprint_filtering_and_legacy_meta_fallback(tmp_path: Path) -> None:
    record = make_record(tmp_path, fingerprint="fp-current")
    harness = make_harness(tmp_path, record)
    try:
        events = completed_turn_events(0, 1, question="旧问", answer="旧答")
        write_raw_session(
            harness,
            record,
            "sess-legacy-meta",
            events,
            metadata={"legacy": {"source": "old.jsonl"}},
        )
        (record.sessions_dir / "sess-legacy-meta.json").write_text(
            json.dumps(
                {
                    "id": "sess-legacy-meta",
                    "corpus_fingerprint": "fp-old",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        read = harness.persistence.open("sess-legacy-meta", access="read")
        try:
            header = read.header
            persisted = list(read.read())
        finally:
            read.close()
    finally:
        harness.close()

    meta = legacy_original_meta(record, "sess-legacy-meta", header)
    assert meta == {"id": "sess-legacy-meta", "corpus_fingerprint": "fp-old"}
    projection = project_journal_entries(
        session_id="sess-legacy-meta",
        header=header,
        events=persisted,
        record=record,
        legacy_meta=meta,
    )
    assert projection.default_fingerprint == "fp-old"
    assert [entry.corpus_fingerprint for entry in projection.entries] == [
        "fp-old"
    ]
    assert (
        filter_current_fingerprint(
            projection.entries,
            current_fingerprint="fp-current",
            default_fingerprint=projection.default_fingerprint,
        )
        == []
    )
    assert (
        len(
            filter_current_fingerprint(
                projection.entries,
                current_fingerprint="fp-old",
                default_fingerprint=projection.default_fingerprint,
            )
        )
        == 1
    )
    no_meta = project_journal_entries(
        session_id="sess-legacy-meta",
        header=header,
        events=persisted,
        record=record,
    )
    assert no_meta.default_fingerprint == "fp-current"
