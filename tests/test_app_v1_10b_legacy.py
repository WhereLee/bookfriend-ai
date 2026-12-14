from __future__ import annotations

import copy
import json
from pathlib import Path

from bookfriend.app.legacy import (
    LegacySession,
    export_session,
    import_session,
    parity_session,
    read_legacy_sessions,
)
from bookfriend.harness.projection.definitions import (
    SessionListProjection,
    TranscriptProjection,
)
from bookfriend.harness.session.jsonl import JsonlSessionPersistence
from bookfriend.library import BookRecord

CITATION = {
    "chapter": 1,
    "title": "第一回",
    "line": 2,
    "end": 4,
    "text": "原文",
    "kind": "quoted",
    "quote_hash": "hash",
}


def make_record(tmp_path: Path) -> BookRecord:
    record = BookRecord(id="book-1", title="测试书").bind(tmp_path / "book-1")
    record.sessions_dir.mkdir(parents=True, exist_ok=True)
    return record


def make_filtered_legacy(record: BookRecord) -> LegacySession:
    record.corpus_fingerprint = "fp-new"
    log_path = record.sessions_dir / "s2.jsonl"
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "旧问",
            "answer": "旧答",
            "status": "ok",
            "citations": [CITATION],
            "corpus_fingerprint": "fp-old",
        },
        {
            "type": "turn",
            "turn_id": "t2",
            "question": "取消问",
            "answer": "取消答",
            "status": "cancelled",
            "corpus_fingerprint": "fp-new",
        },
        {
            "type": "turn",
            "turn_id": "t3",
            "question": "出错问",
            "answer": "部分答",
            "status": "error",
            "error": "boom",
            "corpus_fingerprint": "fp-new",
        },
        {
            "type": "turn",
            "turn_id": "t4",
            "question": "失败问",
            "answer": "失败答",
            "status": "failed",
            "corpus_fingerprint": "fp-new",
        },
        {
            "type": "turn",
            "turn_id": "t5",
            "question": "新问",
            "answer": "新答",
            "status": "ok",
            "citations": [],
            "corpus_fingerprint": "fp-new",
        },
    ]
    log_path.write_text(
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in records),
        encoding="utf-8",
    )
    meta = {
        "id": "s2",
        "title": "",
        "created_at": "2026-12-11T00:00:00Z",
        "corpus_fingerprint": "fp-new",
    }
    (record.sessions_dir / "s2.json").write_text(
        json.dumps(meta, ensure_ascii=False), encoding="utf-8"
    )
    return LegacySession(
        session_id="s2",
        book_id=record.id,
        meta=meta,
        records=records,
        log_path=log_path,
    )


def test_hidden_turns_keep_text_and_parity(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    legacy = make_filtered_legacy(record)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    handle = persistence.open("s2", access="read")
    try:
        events = list(handle.session.events)
        header = handle.header
    finally:
        handle.close()

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    hidden = [event for event in events if event.type == "legacy/turn"]
    assert {item.data["question"] for item in hidden} == {
        "旧问",
        "取消问",
        "出错问",
        "失败问",
    }
    cancelled = next(
        item for item in hidden if item.data["status"] == "cancelled"
    )
    assert cancelled.data["answer"] == "取消答"
    turns = [event for event in events if event.type == "turn/start"]
    assert len(turns) == 5

    out_root = tmp_path / "export"
    export_session(persistence, "s2", record, out_root / record.id / "sessions")
    exported_record = copy.copy(record)
    exported_record.bind(out_root / record.id)
    exported = read_legacy_sessions(exported_record)[0]
    by_id = {item["turn_id"]: item for item in exported.records}
    assert by_id["t1"]["answer"] == "旧答"
    assert by_id["t2"]["status"] == "cancelled"
    assert by_id["t2"]["answer"] == "取消答"
    assert by_id["t3"]["status"] == "error"
    assert by_id["t4"]["status"] == "failed"
    assert exported.meta["corpus_fingerprint"] == "fp-new"
    reimport = parity_session(exported_record, exported, events, header)
    assert reimport["pass"], reimport["diffs"]


def test_parity_detects_missing_message(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    legacy = make_filtered_legacy(record)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    handle = persistence.open("s2", access="read")
    try:
        events = list(handle.session.events)
    finally:
        handle.close()
    damaged = [
        event
        for event in events
        if not (
            event.type == "assistant/message"
            and "新答" in json.dumps(event.data, ensure_ascii=False)
        )
    ]
    parity = parity_session(record, legacy, damaged)
    assert parity["pass"] is False
    assert any("messages differ" in diff for diff in parity["diffs"])


def test_import_maps_compaction_events(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    legacy = make_legacy(record)
    legacy.records.insert(
        2,
        {
            "type": "compaction",
            "ts": "2026-12-11T00:00:01Z",
            "manual": True,
            "summary": "前两轮摘要",
            "model": "mimo-flash",
        },
    )
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    handle = persistence.open("s1", access="read")
    try:
        types = [event.type for event in handle.session.events]
    finally:
        handle.close()
    assert "compaction/start" in types
    assert "compaction/end" in types
    assert "legacy/compaction" in types
    assert "compaction/summary" not in types


def make_legacy(record: BookRecord) -> LegacySession:
    log_path = record.sessions_dir / "s1.jsonl"
    records = [
        {"type": "turn_start", "turn_id": "t1", "question": "问", "ts": "2026-12-11T00:00:00Z"},
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "问",
            "answer": "答",
            "status": "ok",
            "citations": [CITATION],
            "observed_spans": 1,
            "ts": "2026-12-11T00:00:01Z",
        },
        {"type": "turn_start", "turn_id": "t2", "question": "问2", "ts": "2026-12-11T00:00:02Z"},
        {
            "type": "turn",
            "turn_id": "t2",
            "question": "问2",
            "answer": "",
            "ask": {"question": "你读到哪了？", "options": ["开头", "结尾"]},
            "status": "ok",
            "ts": "2026-12-11T00:00:03Z",
        },
    ]
    log_path.write_text(
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in records),
        encoding="utf-8",
    )
    meta = {
        "id": "s1",
        "title": "旧会话",
        "created_at": "2026-12-11T00:00:00Z",
        "corpus_fingerprint": "fp-1",
        "pending_ask": {"question": "你读到哪了？", "options": ["开头", "结尾"]},
    }
    (record.sessions_dir / "s1.json").write_text(
        json.dumps(meta, ensure_ascii=False), encoding="utf-8"
    )
    return LegacySession(
        session_id="s1",
        book_id=record.id,
        meta=meta,
        records=records,
        log_path=log_path,
    )


def test_import_is_idempotent_and_parity_passes(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    legacy = make_legacy(record)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    assert import_session(persistence, legacy, record) is True
    assert import_session(persistence, legacy, record) is False

    handle = persistence.open("s1", access="read")
    try:
        events = list(handle.session.events)
        header = handle.header
    finally:
        handle.close()
    result = parity_session(record, legacy, events, header)
    assert result["pass"], result["diffs"]
    assert result["turns"] == 2
    assert events[0].type == "turn/start"
    assert any(event.type == "citation/attached" for event in events)
    assert any(event.type == "ask/request" for event in events)
    assert any(event.type == "turn/end" for event in events)
    assert events[-1].type == "legacy/import"


def test_export_roundtrip_reads_back_as_legacy(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    legacy = make_legacy(record)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    handle = persistence.open("s1", access="read")
    try:
        events = list(handle.session.events)
        header = handle.header
    finally:
        handle.close()

    out_root = tmp_path / "export"
    result = export_session(persistence, "s1", record, out_root / record.id / "sessions")
    assert result["turns"] == 2

    exported_record = copy.copy(record)
    exported_record.bind(out_root / record.id)
    exported = read_legacy_sessions(exported_record)
    assert [item.session_id for item in exported] == ["s1"]
    parity = parity_session(exported_record, exported[0], events, header)
    assert parity["pass"], parity["diffs"]
    meta = json.loads(
        (out_root / record.id / "sessions" / "s1.json").read_text(encoding="utf-8")
    )
    assert meta["pending_ask"]["question"] == "你读到哪了？"


def write_legacy(
    record: BookRecord,
    session_id: str,
    records: list[dict],
    *,
    meta_extra: dict | None = None,
) -> LegacySession:
    log_path = record.sessions_dir / f"{session_id}.jsonl"
    log_path.write_text(
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in records),
        encoding="utf-8",
    )
    meta = {
        "id": session_id,
        "title": "会话",
        "created_at": "2026-12-11T00:00:00Z",
        "corpus_fingerprint": "fp-1",
    }
    if meta_extra:
        meta.update(meta_extra)
    (record.sessions_dir / f"{session_id}.json").write_text(
        json.dumps(meta, ensure_ascii=False), encoding="utf-8"
    )
    return LegacySession(
        session_id=session_id,
        book_id=record.id,
        meta=meta,
        records=records,
        log_path=log_path,
    )


def open_events(
    persistence: JsonlSessionPersistence, session_id: str
) -> tuple[list, object]:
    handle = persistence.open(session_id, access="read")
    try:
        return list(handle.session.events), handle.header
    finally:
        handle.close()


def test_hidden_turn_does_not_raise_pending_ask(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "问1",
            "answer": "",
            "status": "ok",
            "ask": {"question": "追问1", "options": []},
        },
        {
            "type": "turn",
            "turn_id": "t2",
            "question": "问2",
            "answer": "",
            "status": "cancelled",
            "ask": {"question": "追问2", "options": []},
        },
    ]
    legacy = write_legacy(record, "ask-hidden", records)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "ask-hidden")

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    asks = [
        event.data["question"]
        for event in events
        if event.type == "ask/request"
    ]
    assert asks == ["追问1"]
    assert any(event.type == "ask/resolved" for event in events)


def test_snapshot_only_turn_stays_out_of_transcript(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "问1",
            "answer": "答1",
            "status": "ok",
        },
        {
            "type": "turn_start",
            "turn_id": "t2",
            "question": "问2",
            "ts": "2026-12-11T00:00:02Z",
        },
        {
            "type": "turn_snapshot",
            "turn_id": "t2",
            "text": "半截回答",
            "reasoning": "想法",
            "status": "running",
            "status_text": "生成中",
            "process": ["思考", "检索"],
            "last_event_seq": 7,
            "elapsed_ms": 1234,
        },
    ]
    legacy = write_legacy(record, "pending-only", records)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "pending-only")

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    assert parity["turns"] == 1
    assert [event.type for event in events if event.type == "turn/start"] == [
        "turn/start"
    ]
    assert not any(
        event.type == "user/message" and "问2" in json.dumps(event.data)
        for event in events
    )
    pending = next(
        event for event in events if event.type == "legacy/pending-turn"
    )
    assert pending.data["snapshot"]["text"] == "半截回答"
    assert pending.data["snapshot"]["elapsed_ms"] == 1234

    out_root = tmp_path / "export"
    export_session(
        persistence, "pending-only", record, out_root / record.id / "sessions"
    )
    exported_record = copy.copy(record)
    exported_record.bind(out_root / record.id)
    exported = read_legacy_sessions(exported_record)[0]
    types = [item["type"] for item in exported.records]
    assert types == ["turn", "turn_start", "turn_snapshot"]
    assert exported.meta["active_turn_id"] == "t2"
    snapshot = exported.records[-1]
    assert snapshot["status"] == "running"
    assert snapshot["status_text"] == "生成中"
    assert snapshot["process"] == ["思考", "检索"]
    assert snapshot["last_event_seq"] == 7
    assert snapshot["elapsed_ms"] == 1234


def test_history_replaces_transcript_and_roundtrips(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "问1",
            "answer": "答1",
            "status": "ok",
        },
        {
            "type": "turn",
            "turn_id": "t2",
            "question": "问2",
            "answer": "答2",
            "status": "ok",
            "history": [
                {"role": "system", "content": "历史摘要"},
                {"role": "developer", "content": "历史约束"},
                {"role": "user", "content": "历史问"},
                {"role": "assistant", "content": "历史答"},
            ],
        },
    ]
    legacy = write_legacy(record, "history", records)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "history")

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    assert parity["messages"] == 4
    texts = [
        block["text"]
        for event in events
        if event.type == "user/message"
        for block in event.data["content"]
    ]
    assert texts == ["历史问"]

    out_root = tmp_path / "export"
    export_session(persistence, "history", record, out_root / record.id / "sessions")
    exported_record = copy.copy(record)
    exported_record.bind(out_root / record.id)
    exported = read_legacy_sessions(exported_record)[0]
    anchor = next(item for item in exported.records if item["turn_id"] == "t2")
    assert anchor["history"] == records[1]["history"]
    reimport = parity_session(exported_record, exported, events, header)
    assert reimport["pass"], reimport["diffs"]


def test_history_tool_role_is_export_only(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    history = [
        {"role": "user", "content": "历史问"},
        {"role": "tool", "content": "工具输出"},
        {"role": "assistant", "content": "历史答"},
    ]
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "问1",
            "answer": "答1",
            "status": "ok",
            "history": history,
        },
    ]
    legacy = write_legacy(record, "history-tool", records)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, _ = open_events(persistence, "history-tool")

    stored = next(event for event in events if event.type == "legacy/history")
    assert stored.data["item"] == {"role": "tool", "content": "工具输出"}
    visible = [
        block["text"]
        for event in events
        if event.type == "user/message"
        for block in event.data["content"]
    ]
    assert "工具输出" not in visible

    out_root = tmp_path / "export"
    export_session(
        persistence, "history-tool", record, out_root / record.id / "sessions"
    )
    exported_record = copy.copy(record)
    exported_record.bind(out_root / record.id)
    exported = read_legacy_sessions(exported_record)[0]
    assert exported.records[0]["history"] == history


def test_interrupted_status_survives_import_and_export(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "中断问",
            "answer": "半截答",
            "status": "interrupted",
        }
    ]
    legacy = write_legacy(record, "interrupted", records)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "interrupted")

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    assert parity["status"] == "interrupted"
    end = next(event for event in events if event.type == "turn/end")
    assert end.data["reason"]["kind"] == "interrupted"

    out_root = tmp_path / "export"
    export_session(
        persistence, "interrupted", record, out_root / record.id / "sessions"
    )
    exported_record = copy.copy(record)
    exported_record.bind(out_root / record.id)
    exported = read_legacy_sessions(exported_record)[0]
    assert exported.records[0]["status"] == "interrupted"


def test_hidden_turn_keeps_stored_citations_for_export(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "取消问",
            "answer": "取消答",
            "status": "cancelled",
            "citations": [CITATION],
        }
    ]
    legacy = write_legacy(record, "stored-citations", records)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "stored-citations")

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    hidden = next(event for event in events if event.type == "legacy/turn")
    assert hidden.data["citations"] == []
    assert len(hidden.data["storedCitations"]) == 1

    out_root = tmp_path / "export"
    export_session(
        persistence,
        "stored-citations",
        record,
        out_root / record.id / "sessions",
    )
    exported_record = copy.copy(record)
    exported_record.bind(out_root / record.id)
    exported = read_legacy_sessions(exported_record)[0]
    assert len(exported.records[0]["citations"]) == 1
    assert exported.records[0]["citations"][0]["text"] == "原文"


def test_history_system_summary_kept_in_parity(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    history = [
        {"role": "system", "content": "[早期对话摘要] 前情"},
        {"role": "user", "content": "历史问"},
        {"role": "assistant", "content": "历史答"},
    ]
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "问1",
            "answer": "答1",
            "status": "ok",
            "history": history,
        }
    ]
    legacy = write_legacy(record, "history-system", records)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "history-system")

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    assert any(event.type == "system/message" for event in events)
    assert parity["messages"] == 3

    out_root = tmp_path / "export"
    export_session(
        persistence, "history-system", record, out_root / record.id / "sessions"
    )
    exported_record = copy.copy(record)
    exported_record.bind(out_root / record.id)
    exported = read_legacy_sessions(exported_record)[0]
    assert exported.records[0]["history"] == history
    reimport = parity_session(exported_record, exported, events, header)
    assert reimport["pass"], reimport["diffs"]


def test_compaction_anchored_history_roundtrips(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    history = [
        {"role": "system", "content": "[摘要] 前情"},
        {"role": "user", "content": "历史问"},
        {"role": "assistant", "content": "历史答"},
    ]
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "问1",
            "answer": "答1",
            "status": "ok",
        },
        {
            "type": "compaction",
            "ts": "2026-12-11T00:00:01Z",
            "manual": True,
            "summary": "摘要",
            "history": history,
        },
        {
            "type": "turn",
            "turn_id": "t2",
            "question": "问2",
            "answer": "答2",
            "status": "ok",
        },
    ]
    legacy = write_legacy(record, "compaction-history", records)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "compaction-history")

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    assert parity["messages"] == 5
    after = [
        item["content"]
        for item in _new_messages(events)
        if item["role"] == "user"
    ]
    assert after == ["历史问", "问2"]

    out_root = tmp_path / "export"
    export_session(
        persistence,
        "compaction-history",
        record,
        out_root / record.id / "sessions",
    )
    exported_record = copy.copy(record)
    exported_record.bind(out_root / record.id)
    exported = read_legacy_sessions(exported_record)[0]
    compaction = next(
        item for item in exported.records if item["type"] == "compaction"
    )
    assert compaction["history"] == history
    reimport = parity_session(exported_record, exported, events, header)
    assert reimport["pass"], reimport["diffs"]


def _new_messages(events: list) -> list[dict[str, str]]:
    from bookfriend.app.legacy import _new_transcript

    return _new_transcript(events)


def test_dangling_turn_start_clears_pending_ask(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "问1",
            "answer": "",
            "status": "ok",
            "ask": {"question": "追问A", "options": []},
        },
        {
            "type": "turn_start",
            "turn_id": "t2",
            "question": "新问",
            "ts": "2026-12-11T00:00:02Z",
        },
    ]
    legacy = write_legacy(record, "pending-ask", records)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "pending-ask")

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    assert "ask/resolved" in [event.type for event in events]
    out_root = tmp_path / "export"
    export_session(
        persistence, "pending-ask", record, out_root / record.id / "sessions"
    )
    meta = json.loads(
        (out_root / record.id / "sessions" / "pending-ask.json").read_text(
            encoding="utf-8"
        )
    )
    assert meta["pending_ask"] is None


def test_ask_and_interrupted_export_roundtrip(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "问1",
            "answer": "",
            "status": "ask",
            "ask": {"question": "追问", "options": []},
        },
        {
            "type": "turn",
            "turn_id": "t2",
            "question": "问2",
            "answer": "半截",
            "status": "interrupted",
            "error": "上一轮在服务重启时中断",
            "observed_spans": 3,
            "citations": [CITATION],
        },
    ]
    legacy = write_legacy(record, "ask-interrupted", records)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    out_root = tmp_path / "export"
    export_session(
        persistence,
        "ask-interrupted",
        record,
        out_root / record.id / "sessions",
    )
    exported_record = copy.copy(record)
    exported_record.bind(out_root / record.id)
    exported = read_legacy_sessions(exported_record)[0]
    by_id = {item["turn_id"]: item for item in exported.records}
    assert by_id["t1"]["status"] == "ask"
    assert by_id["t2"]["status"] == "interrupted"
    assert by_id["t2"]["error"] == "上一轮在服务重启时中断"
    assert by_id["t2"]["observed_spans"] == 3


def test_stale_turn_without_fingerprint_stays_stale_after_export(
    tmp_path: Path,
) -> None:
    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "无指纹问",
            "answer": "无指纹答",
            "status": "ok",
        }
    ]
    legacy = write_legacy(
        record,
        "no-fingerprint",
        records,
        meta_extra={"corpus_fingerprint": ""},
    )
    record.corpus_fingerprint = "fp-new"
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "no-fingerprint")
    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]

    out_root = tmp_path / "export"
    export_session(
        persistence,
        "no-fingerprint",
        record,
        out_root / record.id / "sessions",
    )
    exported_record = copy.copy(record)
    exported_record.bind(out_root / record.id)
    exported_record.corpus_fingerprint = "fp-new"
    exported = read_legacy_sessions(exported_record)[0]
    assert exported.records[0]["corpus_fingerprint"] == ""
    reimport = parity_session(exported_record, exported, events, header)
    assert reimport["pass"], reimport["diffs"]


def test_history_developer_role_imports_and_parity(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    history = [
        {"role": "developer", "content": "开发者指令"},
        {"role": "user", "content": "历史问"},
        {"role": "assistant", "content": "历史答"},
    ]
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "问1",
            "answer": "答1",
            "status": "ok",
            "history": history,
        }
    ]
    legacy = write_legacy(record, "history-dev", records)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "history-dev")

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    developer = next(
        event for event in events if event.type == "developer/message"
    )
    assert developer.data["role"] == "developer"
    assert developer.data["content"][0]["text"] == "开发者指令"


def test_refused_status_parity_and_export(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "敏感问",
            "answer": "拒绝回答",
            "status": "refused",
            "error": "模型触发内容过滤",
        }
    ]
    legacy = write_legacy(record, "refused", records)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "refused")

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    assert parity["status"] == "refused"
    out_root = tmp_path / "export"
    export_session(persistence, "refused", record, out_root / record.id / "sessions")
    exported_record = copy.copy(record)
    exported_record.bind(out_root / record.id)
    exported = read_legacy_sessions(exported_record)[0]
    assert exported.records[0]["status"] == "refused"
    assert exported.records[0]["error"] == "模型触发内容过滤"


def test_pending_ask_restored_when_hidden_turn_resolved_it(
    tmp_path: Path,
) -> None:
    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "问1",
            "answer": "",
            "status": "ok",
            "ask": {"question": "追问A", "options": []},
        },
        {
            "type": "turn",
            "turn_id": "t2",
            "question": "问2",
            "answer": "",
            "status": "cancelled",
            "ask": {"question": "追问A", "options": []},
        },
    ]
    legacy = write_legacy(
        record,
        "pending-restore",
        records,
        meta_extra={"pending_ask": {"question": "追问A", "options": []}},
    )
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "pending-restore")

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    pending = [e.data["question"] for e in events if e.type == "ask/request"]
    assert pending == ["追问A", "追问A"]
    out_root = tmp_path / "export"
    export_session(
        persistence,
        "pending-restore",
        record,
        out_root / record.id / "sessions",
    )
    meta = json.loads(
        (out_root / record.id / "sessions" / "pending-restore.json").read_text(
            encoding="utf-8"
        )
    )
    assert meta["pending_ask"]["question"] == "追问A"


def test_ask_turn_without_meta_pending_ask_stays_cleared(
    tmp_path: Path,
) -> None:
    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "问1",
            "answer": "",
            "status": "ask",
            "ask": {"question": "追问X", "options": []},
        }
    ]
    legacy = write_legacy(record, "ask-no-meta", records)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "ask-no-meta")

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    resolved = [
        event
        for event in events
        if event.type == "ask/resolved"
        and event.data.get("reason") == "legacy-meta-empty"
    ]
    assert len(resolved) == 1
    assert _new_messages(events) == [
        {"role": "user", "content": "问1"},
        {"role": "assistant", "content": "追问X"},
    ]
    out_root = tmp_path / "export"
    export_session(
        persistence, "ask-no-meta", record, out_root / record.id / "sessions"
    )
    meta = json.loads(
        (out_root / record.id / "sessions" / "ask-no-meta.json").read_text(
            encoding="utf-8"
        )
    )
    assert not meta["pending_ask"]


def test_legacy_header_without_fingerprint_recovers_meta(tmp_path: Path) -> None:
    from bookfriend.harness.session import SessionHeader

    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "无指纹问",
            "answer": "无指纹答",
            "status": "ok",
        }
    ]
    legacy = write_legacy(
        record,
        "old-header",
        records,
        meta_extra={"corpus_fingerprint": ""},
    )
    record.corpus_fingerprint = "fp-new"
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "old-header")

    old_header = SessionHeader(
        id=header.id,
        created_at=header.created_at,
        cwd=header.cwd,
        metadata={
            "bookId": record.id,
            "title": header.metadata.get("title") or "",
            "corpusFingerprint": "fp-new",
            "legacy": {
                "source": "old-header.jsonl",
                "sessionId": "old-header",
            },
        },
    )
    legacy_persistence = JsonlSessionPersistence(
        tmp_path / "harness-old" / "sessions"
    )
    legacy_persistence.create(old_header, seed_events=events)

    out_root = tmp_path / "export"
    export_session(
        legacy_persistence, "old-header", record, out_root / record.id / "sessions"
    )
    exported_record = copy.copy(record)
    exported_record.bind(out_root / record.id)
    exported_record.corpus_fingerprint = "fp-new"
    exported = read_legacy_sessions(exported_record)[0]
    assert exported.corpus_fingerprint == ""
    exported_events, _ = open_events(legacy_persistence, "old-header")
    parity = parity_session(exported_record, exported, exported_events, header)
    assert parity["pass"], parity["diffs"]


def test_final_ask_status_parity_and_export(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "问1",
            "answer": "",
            "status": "ask",
            "ask": {"question": "追问1", "options": []},
        }
    ]
    legacy = write_legacy(
        record,
        "ask-final",
        records,
        meta_extra={"pending_ask": {"question": "追问1", "options": []}},
    )
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "ask-final")

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    assert parity["status"] == "completed"
    out_root = tmp_path / "export"
    export_session(
        persistence, "ask-final", record, out_root / record.id / "sessions"
    )
    exported_record = copy.copy(record)
    exported_record.bind(out_root / record.id)
    exported = read_legacy_sessions(exported_record)[0]
    assert exported.records[0]["status"] == "ask"


def test_final_failed_status_parity_and_export(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "问1",
            "answer": "失败答",
            "status": "failed",
            "error": "boom",
        }
    ]
    legacy = write_legacy(record, "failed-final", records)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "failed-final")

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    assert parity["status"] == "completed"
    out_root = tmp_path / "export"
    export_session(
        persistence, "failed-final", record, out_root / record.id / "sessions"
    )
    exported_record = copy.copy(record)
    exported_record.bind(out_root / record.id)
    exported = read_legacy_sessions(exported_record)[0]
    assert exported.records[0]["status"] == "failed"
    assert exported.records[0]["error"] == "boom"


def test_visible_observed_spans_survive_export_without_citations(
    tmp_path: Path,
) -> None:
    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "问1",
            "answer": "答1",
            "status": "ok",
            "observed_spans": 5,
        }
    ]
    legacy = write_legacy(record, "spans-only", records)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "spans-only")

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    out_root = tmp_path / "export"
    export_session(
        persistence, "spans-only", record, out_root / record.id / "sessions"
    )
    exported_record = copy.copy(record)
    exported_record.bind(out_root / record.id)
    exported = read_legacy_sessions(exported_record)[0]
    assert exported.records[0]["observed_spans"] == 5


def test_session_list_status_matches_old_semantics(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "敏感问",
            "answer": "拒绝回答",
            "status": "refused",
        }
    ]
    legacy = write_legacy(record, "list-refused", records)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "list-refused")

    projection = SessionListProjection()
    state = projection.init(header, 0)
    for event in events:
        state = projection.apply(state, event)
    assert projection.view(state)["status"] == "refused"


def _transcript_messages(events, header) -> list[dict]:
    projection = TranscriptProjection()
    state = projection.init(header, 0)
    for event in events:
        state = projection.apply(state, event)
    return projection.view(state)["messages"]


def test_two_current_history_records_last_wins(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "问1",
            "answer": "答1",
            "status": "ok",
            "history": [
                {"role": "user", "content": "历史问1"},
                {"role": "assistant", "content": "历史答1"},
            ],
        },
        {
            "type": "turn",
            "turn_id": "t2",
            "question": "问2",
            "answer": "答2",
            "status": "ok",
            "history": [
                {"role": "user", "content": "历史问2"},
                {"role": "assistant", "content": "历史答2"},
            ],
        },
    ]
    legacy = write_legacy(record, "history-last-wins", records)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "history-last-wins")

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    texts = [
        block.get("text", "")
        for event in events
        if event.type == "user/message"
        for block in event.data.get("content") or []
        if isinstance(block, dict)
    ]
    assert "历史问2" in texts
    assert "历史问1" not in texts


def test_imported_citations_keep_raw_shape_without_end(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    raw_citation = {
        "chapter": 1,
        "title": "第一回",
        "line": 2,
        "text": "原文",
        "kind": "quoted",
        "quote_hash": "hash",
    }
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "问1",
            "answer": "答1",
            "status": "ok",
            "citations": [raw_citation],
        }
    ]
    legacy = write_legacy(record, "raw-citation", records)
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "raw-citation")

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    messages = _transcript_messages(events, header)
    assistant = next(
        item for item in messages if item["type"] == "assistant/message"
    )
    citations = assistant["message"]["citations"]
    assert citations == [raw_citation]
    assert "end" not in citations[0]

    out_root = tmp_path / "export"
    export_session(
        persistence, "raw-citation", record, out_root / record.id / "sessions"
    )
    exported_record = copy.copy(record)
    exported_record.bind(out_root / record.id)
    exported = read_legacy_sessions(exported_record)[0]
    assert exported.records[0]["citations"] == [raw_citation]


def test_transcript_turn_status_for_imported_reasons(tmp_path: Path) -> None:
    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "问1",
            "answer": "",
            "status": "ask",
            "ask": {"question": "追问1", "options": []},
        },
        {
            "type": "turn",
            "turn_id": "t2",
            "question": "问2",
            "answer": "失败答",
            "status": "failed",
        },
        {
            "type": "turn",
            "turn_id": "t3",
            "question": "问3",
            "answer": "拒绝答",
            "status": "refused",
        },
    ]
    legacy = write_legacy(
        record,
        "turn-statuses",
        records,
        meta_extra={"pending_ask": {"question": "追问1", "options": []}},
    )
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    events, header = open_events(persistence, "turn-statuses")

    parity = parity_session(record, legacy, events, header)
    assert parity["pass"], parity["diffs"]
    messages = _transcript_messages(events, header)
    statuses = {
        entry["turn"]: entry.get("turnStatus")
        for entry in messages
        if entry.get("turn") is not None
    }
    assert statuses == {1: "ask", 2: "failed", 3: "refused"}


def test_export_stamps_post_import_turns_with_current_fingerprint(
    tmp_path: Path,
) -> None:
    from bookfriend.app.legacy import _legacy_messages

    record = make_record(tmp_path)
    record.corpus_fingerprint = "fp-new"
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "旧问",
            "answer": "旧答",
            "status": "ok",
        }
    ]
    legacy = write_legacy(
        record,
        "stale-then-native",
        records,
        meta_extra={"corpus_fingerprint": ""},
    )
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    handle = persistence.open("stale-then-native", access="write")
    try:
        handle.session.append("turn/start", {"turn": 2, "turn_id": "t2"})
        handle.session.append(
            "legacy/turn-meta",
            {"turn": 2, "corpus_fingerprint": "fp-new"},
            ignorable=True,
        )
        handle.session.append(
            "user/message",
            {
                "id": "u2",
                "role": "user",
                "content": [{"type": "text", "text": "新问"}],
            },
        )
        handle.session.append(
            "assistant/message",
            {
                "turn": 2,
                "step": 1,
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "新答"}],
                },
                "stream": [{"kind": "text", "text": "新答", "time": 1}],
            },
        )
        handle.session.append(
            "turn/end", {"turn": 2, "reason": {"kind": "completed"}}
        )
        handle.session.flush()
    finally:
        handle.close()

    out_root = tmp_path / "export"
    export_session(
        persistence,
        "stale-then-native",
        record,
        out_root / record.id / "sessions",
    )
    exported_record = copy.copy(record)
    exported_record.bind(out_root / record.id)
    exported = read_legacy_sessions(exported_record)[0]
    assert _legacy_messages(exported_record, exported) == [
        {"role": "user", "content": "新问"},
        {"role": "assistant", "content": "新答"},
    ]


def test_export_preserves_legacy_answered_count_baseline(
    tmp_path: Path,
) -> None:
    record = make_record(tmp_path)
    records = [
        {
            "type": "turn",
            "turn_id": "t1",
            "question": "取消问",
            "answer": "取消答",
            "status": "cancelled",
        }
    ]
    legacy = write_legacy(
        record,
        "answered-baseline",
        records,
        meta_extra={"answered_count": 1},
    )
    persistence = JsonlSessionPersistence(tmp_path / "harness" / "sessions")
    import_session(persistence, legacy, record)
    out_root = tmp_path / "export"
    export_session(
        persistence,
        "answered-baseline",
        record,
        out_root / record.id / "sessions",
    )
    meta = json.loads(
        (
            out_root / record.id / "sessions" / "answered-baseline.json"
        ).read_text(encoding="utf-8")
    )
    assert meta["answered_count"] == 1


def test_unreadable_legacy_lines_are_logged(tmp_path: Path, caplog) -> None:
    import logging

    from bookfriend.app.legacy import _read_records

    log = tmp_path / "s1.jsonl"
    log.write_text(
        '{"turn": 1}\n{broken\n[1, 2]\n{"turn": 2}\n', encoding="utf-8"
    )
    with caplog.at_level(logging.WARNING):
        records = _read_records(log)
    assert [record["turn"] for record in records] == [1, 2]
    assert any(
        "skipped 2 unreadable line(s)" in record.getMessage()
        for record in caplog.records
    )
