from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bookfriend.app.runtime import ProductionHarness
from bookfriend.harness.session import SessionHeader
from bookfriend.harness.session.jsonl import HEADER_TYPE
from bookfriend.harness.session.types import SessionEvent, SurfaceOp
from bookfriend.library import BookRecord

FIXED_MS = 1_700_000_000_000
FIXED_ISO = "2023-11-14T22:13:20Z"


class StubLibrary:
    def __init__(self, *records: BookRecord) -> None:
        self.records = {record.id: record for record in records}
        self.root = records[0].root.parent if records else Path(".")

    def list(self) -> list[BookRecord]:
        return list(self.records.values())

    def get(self, book_id: str) -> BookRecord | None:
        return self.records.get(book_id)


def make_record(
    tmp_path: Path,
    *,
    book_id: str = "book-1",
    title: str = "测试书",
    fingerprint: str = "fp-1",
) -> BookRecord:
    record = BookRecord(
        id=book_id,
        title=title,
        corpus_fingerprint=fingerprint,
    ).bind(tmp_path / "library" / book_id)
    raw = record.root / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    text = "第一章 开端\n一灯大师用一阳指替黄蓉疗伤。\n第二章 其他\n郭靖离开了桃花岛。\n"
    (raw / "001_第一章.txt").write_text(text, encoding="utf-8")
    (raw / "manifest.json").write_text(
        json.dumps(
            {
                "sections": [
                    {
                        "seq": 1,
                        "kind": "chapter",
                        "title": "第一章",
                        "file": "001_第一章.txt",
                        "chars": len(text),
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    record.sessions_dir.mkdir(parents=True, exist_ok=True)
    return record


def make_harness(tmp_path: Path, *records: BookRecord) -> ProductionHarness:
    if not records:
        records = (make_record(tmp_path),)
    return ProductionHarness(
        StubLibrary(*records),
        data_root=tmp_path / "data",
    )


def make_data_env(
    tmp_path: Path,
    *,
    fingerprint: str = "fp-1",
    book_id: str = "book-1",
) -> tuple[BookRecord, ProductionHarness]:
    data_root = tmp_path / "data"
    record = make_record(
        data_root,
        book_id=book_id,
        fingerprint=fingerprint,
    )
    harness = ProductionHarness(
        StubLibrary(record),
        data_root=data_root,
    )
    return record, harness


def create_session(
    harness: ProductionHarness,
    record: BookRecord,
    session_id: str,
    *,
    created_at: int = FIXED_MS,
    metadata: dict[str, Any] | None = None,
    parent_session: str | None = None,
    origin: str | None = None,
):
    payload: dict[str, Any] = {
        "bookId": record.id,
        "title": "标题",
        "corpusFingerprint": record.corpus_fingerprint,
    }
    if metadata:
        payload.update(metadata)
    header = SessionHeader(
        id=session_id,
        created_at=created_at,
        cwd=str(record.root),
        metadata=payload,
        parent_session=parent_session,
        origin=origin,
    )
    return harness.persistence.create(header)


def citation(
    chapter: int,
    line: int,
    text: str,
    *,
    kind: str = "read",
    title: str | None = None,
    quote_hash: str = "qh",
) -> dict[str, Any]:
    return {
        "chapter": chapter,
        "title": title if title is not None else f"第{chapter}章",
        "line": line,
        "end": line + 1,
        "text": text,
        "kind": kind,
        "quote_hash": quote_hash,
    }


def user_message(text: str, message_id: str) -> dict[str, Any]:
    return {
        "id": message_id,
        "role": "user",
        "content": [{"type": "text", "text": text}],
    }


def assistant_message(text: str, turn: int) -> dict[str, Any]:
    return {
        "turn": turn,
        "step": 1,
        "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": text}],
        },
        "stream": [{"kind": "text", "text": text, "time": 1}],
    }


def seed_turn(
    handle: Any,
    *,
    turn: int,
    question: str = "",
    answer: str = "",
    tools: tuple[str, ...] = (),
    citations: tuple[dict[str, Any], ...] = (),
    runtime_context: bool = False,
    fp_meta: str | None = None,
    legacy: dict[str, Any] | None = None,
    legacy_tool: dict[str, Any] | None = None,
    end_reason: dict[str, Any] | None = None,
    base_ms: int = FIXED_MS,
) -> None:
    session = handle.session
    stamp = base_ms + turn * 100_000
    if fp_meta is not None:
        session.append(
            "legacy/turn-meta",
            {"turn": turn, "corpus_fingerprint": fp_meta},
            ignorable=True,
            time=stamp,
        )
        stamp += 10
    session.append("turn/start", {"turn": turn, "turn_id": f"t{turn}"}, time=stamp)
    stamp += 10
    if runtime_context:
        session.append(
            "user/message",
            {
                "id": f"ctx-{turn}",
                "role": "user",
                "content": [{"type": "text", "text": "运行时上下文"}],
                "source": {
                    "kind": "runtime-context",
                    "form": "snapshot",
                    "sections": [{"name": "context", "text": "上下文"}],
                },
            },
            time=stamp,
        )
        stamp += 10
    if question:
        session.append(
            "user/message",
            user_message(question, f"u-{turn}"),
            time=stamp,
        )
        stamp += 10
    for index, name in enumerate(tools):
        session.append(
            "tool/call",
            {
                "turn": turn,
                "step": 1,
                "callId": f"c{turn}-{index}",
                "name": name,
                "arguments": "{}",
            },
            time=stamp,
        )
        stamp += 10
    if answer:
        message = session.append(
            "assistant/message",
            assistant_message(answer, turn),
            time=stamp,
        )
        stamp += 10
        if citations:
            session.append(
                "citation/attached",
                {
                    "turn": turn,
                    "messageSeq": message.seq,
                    "observedSpans": len(citations),
                    "citations": [dict(item) for item in citations],
                },
                time=stamp,
            )
            stamp += 10
    if legacy is not None:
        session.append(
            "legacy/turn",
            {"turn": turn, **legacy},
            ignorable=True,
            time=stamp,
        )
        stamp += 10
    if legacy_tool is not None:
        session.append("legacy/tool", {"turn": turn, **legacy_tool}, ignorable=True, time=stamp)
        stamp += 10
    session.append(
        "turn/end",
        {"turn": turn, "reason": end_reason or {"kind": "completed"}},
        time=stamp,
    )


def write_legacy_session(
    record: BookRecord,
    session_id: str,
    records: list[dict[str, Any]],
    *,
    fingerprint: str = "fp-1",
) -> None:
    (record.sessions_dir / f"{session_id}.jsonl").write_text(
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in records),
        encoding="utf-8",
    )
    (record.sessions_dir / f"{session_id}.json").write_text(
        json.dumps(
            {
                "id": session_id,
                "title": "旧会话",
                "created_at": FIXED_ISO,
                "corpus_fingerprint": fingerprint,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def completed_turn_events(
    start_seq: int,
    turn: int,
    *,
    question: str = "",
    answer: str = "",
    citations: tuple[dict[str, Any], ...] = (),
    fp_meta: str | None = None,
    base_ms: int = FIXED_MS,
) -> list[SessionEvent]:
    events: list[SessionEvent] = []
    seq = start_seq
    stamp = base_ms + turn * 1000

    def add(
        event_type: str,
        data: dict[str, Any],
        *,
        surface: bool = False,
        ignorable: bool = False,
    ) -> None:
        nonlocal seq, stamp
        events.append(
            SessionEvent(
                seq=seq,
                time=stamp,
                type=event_type,
                data=data,
                surface_op=SurfaceOp("append") if surface else None,
                ignorable=ignorable,
            )
        )
        seq += 1
        stamp += 1

    if fp_meta is not None:
        add(
            "legacy/turn-meta",
            {"turn": turn, "corpus_fingerprint": fp_meta},
            ignorable=True,
        )
    add("turn/start", {"turn": turn, "turn_id": f"t{turn}"})
    if question:
        add("user/message", user_message(question, f"u-{turn}"), surface=True)
    if answer:
        add(
            "assistant/message",
            assistant_message(answer, turn),
            surface=True,
        )
        if citations:
            add(
                "citation/attached",
                {
                    "turn": turn,
                    "messageSeq": seq - 1,
                    "observedSpans": len(citations),
                    "citations": [dict(item) for item in citations],
                },
            )
    add("turn/end", {"turn": turn, "reason": {"kind": "completed"}})
    return events


def write_raw_session(
    harness: ProductionHarness,
    record: BookRecord,
    session_id: str,
    events: list[SessionEvent],
    *,
    created_at: int = FIXED_MS,
    metadata: dict[str, Any] | None = None,
    parent_session: str | None = None,
    origin: str | None = None,
) -> None:
    payload: dict[str, Any] = {
        "bookId": record.id,
        "title": "标题",
        "corpusFingerprint": record.corpus_fingerprint,
    }
    if metadata:
        payload.update(metadata)
    header = SessionHeader(
        id=session_id,
        created_at=created_at,
        cwd=str(record.root),
        metadata=payload,
        parent_session=parent_session,
        origin=origin,
    )
    lines = [
        json.dumps(
            {
                "type": HEADER_TYPE,
                "header": header.to_record(),
                "inheritedEventCount": 0,
            },
            ensure_ascii=False,
        )
        + "\n"
    ]
    lines.extend(
        json.dumps(
            event.to_record(),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        + "\n"
        for event in events
    )
    path = harness.persistence.path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(lines), encoding="utf-8")


def append_raw_events(
    harness: ProductionHarness,
    session_id: str,
    events: list[SessionEvent],
) -> bytes:
    payload = "".join(
        json.dumps(
            event.to_record(),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        + "\n"
        for event in events
    ).encode("utf-8")
    with harness.persistence.path(session_id).open("ab") as handle:
        handle.write(payload)
    return payload


def append_seeded_turn(harness: ProductionHarness, session_id: str, **kwargs: Any) -> None:
    handle = harness.persistence.open(session_id, access="write")
    try:
        seed_turn(handle, **kwargs)
        handle.session.flush()
    finally:
        handle.close()


def attach_scripted(
    harness: ProductionHarness,
    scripts: list[Any],
) -> Any:
    from types import SimpleNamespace

    from bookfriend.harness.llm import LlmRuntime, Route, RoutePlan
    from v1_04_helpers import ScriptedAdapter

    adapter = ScriptedAdapter(scripts)
    harness.llm = LlmRuntime()
    harness.llm.register_adapter(["scripted"], adapter)
    harness.route_plan = RoutePlan(
        routes=(Route(provider="scripted", model="scripted-model"),)
    )
    harness.model = SimpleNamespace(
        model="scripted-model", provider="scripted"
    )
    harness.provider = SimpleNamespace(
        name="scripted",
        api_key="test-key",
        base_url="http://127.0.0.1:1",
        timeout=5,
        stream_timeout=None,
        max_output_tokens=None,
    )
    return adapter


def make_cli_environment(
    tmp_path: Path,
) -> tuple[Path, Any, BookRecord, ProductionHarness]:
    from bookfriend.ingest import ingest_bytes
    from bookfriend.library import Library

    data_root = tmp_path / "data"
    library = Library(data_root / "library")
    record = ingest_bytes(
        library,
        data=(
            "第一章 开端\n"
            "一灯大师用一阳指替黄蓉疗伤。\n"
            "第二章 其他\n"
            "郭靖离开了桃花岛。\n"
        ).encode("utf-8"),
        title="测试书",
        author="某人",
    )
    harness = ProductionHarness(library, data_root=data_root)
    return data_root, library, record, harness


def build_golden(root: Path) -> dict[str, Any]:
    golden: dict[str, Any] = {}

    rich_dir = root / "rich"
    record = make_record(rich_dir, fingerprint="fp-1")
    harness = make_harness(rich_dir, record)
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
                    citation(1, 5, "一阳指是王重阳的绝学。", kind="quoted", quote_hash="q-1"),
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
        golden["rich"] = harness.journal_entries("sess-rich")
    finally:
        harness.close()

    outcomes_dir = root / "outcomes"
    record = make_record(outcomes_dir, fingerprint="fp-1")
    harness = make_harness(outcomes_dir, record)
    try:
        handle = create_session(harness, record, "sess-outcomes")
        try:
            seed_turn(
                handle,
                turn=1,
                question="正常问",
                answer="正常答",
                citations=(citation(1, 2, "一灯大师用一阳指替黄蓉疗伤。"),),
            )
            seed_turn(
                handle,
                turn=2,
                question="取消问",
                answer="取消了一半",
                end_reason={"kind": "aborted", "reason": {"kind": "user"}},
            )
            seed_turn(
                handle,
                turn=3,
                question="报错问",
                answer="报错前的半截",
                end_reason={
                    "kind": "error",
                    "message": "模型错误",
                    "error": {"code": "SERVER"},
                },
            )
            seed_turn(
                handle,
                turn=4,
                question="旧失败问",
                answer="旧半截",
                end_reason={"kind": "completed"},
                legacy={
                    "status": "failed",
                    "question": "旧失败问",
                    "answer": "旧半截",
                    "error": "legacy boom",
                },
            )
            seed_turn(
                handle,
                turn=5,
                question="旧取消问",
                answer="旧取消答",
                end_reason={
                    "kind": "aborted",
                    "reason": {"kind": "user"},
                    "message": "reason 消息",
                },
                legacy={
                    "status": "cancelled",
                    "question": "旧取消问",
                    "answer": "旧取消答",
                    "error": "legacy cancel",
                },
                legacy_tool={"tool_trace": [{"tool": "search_text"}, {"name": "stats"}]},
            )
        finally:
            handle.close()
        golden["outcomes"] = harness.journal_entries("sess-outcomes")
    finally:
        harness.close()

    legacy_dir = root / "legacy"
    record = make_record(legacy_dir, fingerprint="fp-1")
    write_legacy_session(
        record,
        "sess-legacy",
        [
            {
                "type": "turn",
                "turn_id": "l1",
                "question": "旧问一",
                "answer": "旧答一",
                "status": "ok",
                "tool_trace": [{"tool": "read_chapter"}, {"tool": "search_text"}],
                "citations": [
                    {
                        "chapter": 1,
                        "line": 2,
                        "end": 2,
                        "title": "第一章",
                        "text": "一灯大师用一阳指替黄蓉疗伤。",
                        "kind": "quoted",
                        "quote_hash": "lq-1",
                    }
                ],
                "ts": FIXED_ISO,
            },
            {
                "type": "turn",
                "turn_id": "l2",
                "question": "旧取消",
                "answer": "旧取消答",
                "status": "cancelled",
                "ts": "2023-11-14T22:13:21Z",
            },
            {
                "type": "turn",
                "turn_id": "l3",
                "question": "旧失败",
                "answer": "",
                "status": "failed",
                "error": "旧错误",
                "ts": "2023-11-14T22:13:22Z",
            },
        ],
    )
    harness = make_harness(legacy_dir, record)
    try:
        assert harness.bootstrap()["imported"] == 1
        golden["legacy"] = harness.journal_entries("sess-legacy")
    finally:
        harness.close()

    fp_dir = root / "fingerprint"
    record = make_record(fp_dir, fingerprint="fp-1")
    harness = make_harness(fp_dir, record)
    try:
        handle = create_session(harness, record, "sess-fp")
        try:
            seed_turn(
                handle,
                turn=1,
                question="旧语料问",
                answer="旧答",
                fp_meta="fp-old",
                citations=(citation(1, 2, "一灯大师用一阳指替黄蓉疗伤。"),),
            )
            seed_turn(
                handle,
                turn=2,
                question="新语料问",
                answer="新答",
                fp_meta="fp-2",
                citations=(citation(2, 4, "郭靖离开了桃花岛。"),),
            )
        finally:
            handle.close()
        golden["fingerprint_fp1"] = harness.journal_entries("sess-fp")
        record.corpus_fingerprint = "fp-2"
        golden["fingerprint_fp2"] = harness.journal_entries("sess-fp")
        record.corpus_fingerprint = "fp-3"
        golden["fingerprint_stale"] = harness.journal_entries("sess-fp")
    finally:
        harness.close()

    digest_dir = root / "digest"
    record = make_record(digest_dir, fingerprint="fp-1")
    harness = make_harness(digest_dir, record)
    try:
        handle = create_session(harness, record, "sess-digest")
        try:
            seed_turn(
                handle,
                turn=1,
                question="问一",
                answer="答一",
                citations=(
                    citation(10, 5, "第一处", kind="quoted"),
                    citation(3, 7, "第二处"),
                    citation(10, 5, "重复处", kind="read"),
                ),
            )
            seed_turn(
                handle,
                turn=2,
                question="问二",
                answer="答二",
                citations=(
                    citation(1, 1, "甲"),
                    citation(1, 2, "乙"),
                    citation(1, 3, "丙"),
                    citation(1, 4, "丁"),
                    citation(1, 5, "戊"),
                    citation(1, 6, "己"),
                    citation(1, 7, "庚"),
                    citation(1, 8, "辛"),
                ),
            )
            seed_turn(
                handle,
                turn=3,
                question="取消问",
                answer="取消答",
                citations=(citation(99, 99, "不应进 digest"),),
                end_reason={"kind": "aborted", "reason": {"kind": "user"}},
            )
        finally:
            handle.close()
        golden["digest"] = harness.journal_entries("sess-digest")
    finally:
        harness.close()

    return golden
