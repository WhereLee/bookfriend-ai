"""独立验收契约：事件驱动摄入 + 偏移游标 + Schema v5（T1-1，先红）。

覆盖：
- Schema v5 新游标列、v4→v5 事务迁移保数据、未知版本守卫、常量表（删除 5 秒轮询常量）；
- Projector 增量 seek（跳过已处理区间的损坏字节证明不从头重扫）、turn_index 跨增量连续、
  未闭合不落库、崩溃重放幂等、截断回退全量重扫且游标收敛；
- Worker 启动只 catch-up 一次（无周期轮询）、notify 即时投影、异常可观测不死线程、close 干净；
- Lifecycle 注册 session 事件监听器（仅 turn/end 入队）、close 注销。
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any


def _settings(tmp_path: Path, *, turn_threshold: int = 10):
    from bookfriend.novel_app.memory.config import MemorySettings

    return MemorySettings.from_mapping(
        {
            "BOOKFRIEND_MEMORY_ENABLED": "true",
            "BOOKFRIEND_MEMORY_DB_PATH": str(tmp_path / "memory.sqlite3"),
            "BOOKFRIEND_MEMORY_TURN_THRESHOLD": str(turn_threshold),
        }
    )


def _repo(settings: Any):
    from bookfriend.novel_app.memory.db import db_connection, ensure_schema
    from bookfriend.novel_app.memory.sqlite_repo import SqliteMemoryRepo

    with db_connection(settings) as conn:
        ensure_schema(conn)
    return SqliteMemoryRepo(settings)


def _header(
    session_id: str,
    *,
    book_id: str | None = "book-A",
    origin: str | None = None,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    if book_id is not None:
        metadata["bookId"] = book_id
    header: dict[str, Any] = {
        "version": 1,
        "id": session_id,
        "createdAt": 1_700_000_000_000,
        "metadata": metadata,
    }
    if origin is not None:
        header["origin"] = origin
    return {"type": "session/header", "header": header}


def _ev(seq: int, type_: str, data: dict[str, Any]) -> dict[str, Any]:
    return {"seq": seq, "type": type_, "data": data, "time": 1_700_000_000_000 + seq}


def _user(seq: int, text: str) -> dict[str, Any]:
    return _ev(seq, "user/message", {"role": "user", "content": [{"type": "text", "text": text}]})


def _assistant(seq: int, text: str, *, tool_call: bool = False) -> dict[str, Any]:
    blocks: list[dict[str, Any]] = [{"type": "text", "text": text}]
    if tool_call:
        blocks.append({"type": "tool-call", "id": "call-1", "name": "search_text", "arguments": "{}"})
    return _ev(seq, "assistant/message", {"turn": 1, "step": 1, "message": {"role": "assistant", "content": blocks}})


def _turn(start_seq: int, question: str, answer: str) -> list[dict[str, Any]]:
    return [
        _ev(start_seq, "turn/start", {"turn": 1}),
        _user(start_seq + 1, question),
        _assistant(start_seq + 2, answer),
        _ev(start_seq + 3, "turn/end", {"turn": 1, "reason": "stop"}),
    ]


def _write_lines(path: Path, records: list[dict[str, Any]], *, raw_lines: list[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if raw_lines is not None:
        path.write_bytes(("\n".join(raw_lines) + "\n").encode("utf-8"))
        return
    text = "\n".join(json.dumps(r, ensure_ascii=False) for r in records)
    path.write_bytes((text + "\n").encode("utf-8"))


def _projector(repo: Any, paths: dict[str, Path]):
    from bookfriend.novel_app.memory.ingest import ConversationProjector

    return ConversationProjector(
        repo,
        list_session_ids=lambda: list(paths.keys()),
        session_file_path=lambda sid: paths[sid],
        clock_ms=lambda: 1_700_000_000_000,
    )


def _all_messages(settings: Any, session_id: str):
    from bookfriend.novel_app.memory.db import db_connection

    with db_connection(settings) as conn:
        rows = conn.execute(
            "SELECT seq, turn_index, role, kind, content FROM memory_conversations "
            "WHERE session_id = ? ORDER BY seq ASC",
            (session_id,),
        ).fetchall()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Schema / 常量
# ---------------------------------------------------------------------------


def test_schema_v6_cursor_columns_and_constants(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory import constants
    from bookfriend.novel_app.memory.db import db_connection

    settings = _settings(tmp_path)
    _repo(settings)
    with db_connection(settings) as conn:
        version = conn.execute(
            "SELECT value FROM memory_meta WHERE key = 'schema_version'"
        ).fetchone()["value"]
        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(memory_ingest_cursors)").fetchall()
        }
    assert version == "8"
    assert {"byte_offset", "turn_counter"} <= columns
    assert constants.MEMORY_SCHEMA_VERSION == 8
    assert not hasattr(constants, "MEMORY_INGEST_INTERVAL_S")


def test_ensure_schema_migrates_v4_cursor_table_preserving_data(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.db import db_connection, ensure_schema
    from bookfriend.novel_app.memory.repo import MemoryConfigError

    db_path = tmp_path / "legacy.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE memory_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("INSERT INTO memory_meta (key, value) VALUES ('schema_version', '4')")
    conn.execute(
        "CREATE TABLE memory_ingest_cursors ("
        "session_id TEXT PRIMARY KEY, last_seq INTEGER NOT NULL DEFAULT -1, "
        "book_id TEXT, updated_at_ms INTEGER NOT NULL)"
    )
    conn.execute(
        "INSERT INTO memory_ingest_cursors (session_id, last_seq, book_id, updated_at_ms) "
        "VALUES ('s-old', 7, 'book-A', 123)"
    )
    conn.commit()
    conn.close()

    with db_connection(type("S", (), {"db_path": str(db_path)})()) as handle:
        ensure_schema(handle)
        ensure_schema(handle)
        assert (
            handle.execute(
                "SELECT value FROM memory_meta WHERE key = 'schema_version'"
            ).fetchone()["value"]
            == "8"
        )
        columns = {
            row["name"]
            for row in handle.execute("PRAGMA table_info(memory_ingest_cursors)").fetchall()
        }
        assert {"byte_offset", "turn_counter"} <= columns
        row = handle.execute(
            "SELECT last_seq, book_id, byte_offset, turn_counter "
            "FROM memory_ingest_cursors WHERE session_id = 's-old'"
        ).fetchone()
        assert tuple(row) == (7, "book-A", 0, 0)
        handle.execute("UPDATE memory_meta SET value = '99' WHERE key = 'schema_version'")
    with db_connection(type("S", (), {"db_path": str(db_path)})()) as handle:
        try:
            ensure_schema(handle)
        except MemoryConfigError:
            pass
        else:
            raise AssertionError("unknown schema version must fail fast")


# ---------------------------------------------------------------------------
# Projector 增量与恢复
# ---------------------------------------------------------------------------


def test_projector_incremental_seek_skips_processed_prefix_and_keeps_turn_index(
    tmp_path: Path,
) -> None:
    from bookfriend.novel_app.memory.repo import IngestCursorState

    settings = _settings(tmp_path)
    repo = _repo(settings)
    path = tmp_path / "sess.jsonl"
    records = [_header("sess-1")] + _turn(0, "你怎么看待周伯通。", "周伯通“纯”得近乎赤子。")
    _write_lines(path, records)
    projector = _projector(repo, {"sess-1": path})

    first = projector.reconcile_all()
    assert first == {"sess-1": 2}
    state = repo.get_ingest_cursor_state("sess-1")
    assert state == IngestCursorState(
        last_seq=3,
        byte_offset=path.stat().st_size,
        turn_counter=1,
        book_id="book-A",
    )

    # 把已处理前缀里的旧行改成非法 JSON（不改字节长度），若从头重扫必然失败。
    raw_lines = path.read_bytes().split(b"\n")
    raw_lines[2] = b"x" * len(raw_lines[2])
    path.write_bytes(b"\n".join(raw_lines))
    assert path.stat().st_size == state.byte_offset

    # 追加第二个回合。
    with path.open("ab") as handle:
        for record in _turn(4, "王重阳为什么去大理？", "为给段皇爷传先天功以制欧阳锋。"):
            handle.write((json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))

    second = projector.reconcile_all()
    assert second == {"sess-1": 2}
    rows = _all_messages(settings, "sess-1")
    assert [(r["seq"], r["turn_index"], r["content"]) for r in rows] == [
        (1, 1, "你怎么看待周伯通。"),
        (2, 1, "周伯通“纯”得近乎赤子。"),
        (5, 2, "王重阳为什么去大理？"),
        (6, 2, "为给段皇爷传先天功以制欧阳锋。"),
    ]
    state2 = repo.get_ingest_cursor_state("sess-1")
    assert state2 == IngestCursorState(
        last_seq=7,
        byte_offset=path.stat().st_size,
        turn_counter=2,
        book_id="book-A",
    )

    third = projector.reconcile_all()
    assert third == {"sess-1": 0}
    assert len(_all_messages(settings, "sess-1")) == 4


def test_projector_unclosed_turn_not_persisted_until_turn_end_and_stops_at_last_commit(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    repo = _repo(settings)
    path = tmp_path / "sess.jsonl"
    base = [_header("sess-2")] + _turn(0, "第一问", "第一答")
    _write_lines(path, base)
    projector = _projector(repo, {"sess-2": path})
    assert projector.reconcile_all() == {"sess-2": 2}
    committed = repo.get_ingest_cursor_state("sess-2")

    # 追加未闭合的第二回合（只有 turn/start + user，没有 turn/end）。
    extra = [
        _ev(4, "turn/start", {"turn": 2}),
        _user(5, "未闭合的问题"),
    ]
    with path.open("ab") as handle:
        for record in extra:
            handle.write((json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
    assert projector.reconcile_all() == {"sess-2": 0}
    assert repo.get_ingest_cursor_state("sess-2") == committed
    assert len(_all_messages(settings, "sess-2")) == 2

    # 补上 assistant + turn/end 后再投影落库，turn_index 接续为 2。
    with path.open("ab") as handle:
        for record in [
            _assistant(6, "第二答"),
            _ev(7, "turn/end", {"turn": 2, "reason": "stop"}),
        ]:
            handle.write((json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
    assert projector.reconcile_all() == {"sess-2": 2}
    rows = _all_messages(settings, "sess-2")
    assert [(r["seq"], r["turn_index"]) for r in rows] == [(1, 1), (2, 1), (5, 2), (6, 2)]
    state = repo.get_ingest_cursor_state("sess-2")
    assert state.last_seq == 7
    assert state.turn_counter == 2
    assert state.byte_offset == path.stat().st_size


def test_projector_truncated_file_falls_back_to_full_rescan_and_cursor_converges(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    repo = _repo(settings)
    path = tmp_path / "sess.jsonl"
    long_answer = "很长的第一回合回答" * 80
    _write_lines(path, [_header("sess-3")] + _turn(0, "第一问", long_answer))
    projector = _projector(repo, {"sess-3": path})
    assert projector.reconcile_all() == {"sess-3": 2}
    old_state = repo.get_ingest_cursor_state("sess-3")

    # 文件被截断重写为更短内容（同一会话，同一批 seq），大小 < 旧 byte_offset。
    _write_lines(path, [_header("sess-3")] + _turn(0, "第一问", "短答"))
    assert path.stat().st_size < old_state.byte_offset
    assert projector.reconcile_all() == {"sess-3": 0}
    rows = _all_messages(settings, "sess-3")
    assert len(rows) == 2
    assert rows[1]["content"] == long_answer  # 已落库的 (session_id, seq) 不被覆盖
    state = repo.get_ingest_cursor_state("sess-3")
    assert state.byte_offset == path.stat().st_size
    assert state.last_seq == 3

    # 重建后再次追加新回合：turn 计数接续，且不重复旧消息。
    with path.open("ab") as handle:
        for record in _turn(4, "重建后的新问题", "重建后的新回答"):
            handle.write((json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
    assert projector.reconcile_all() == {"sess-3": 2}
    rows = _all_messages(settings, "sess-3")
    assert [(r["seq"], r["turn_index"]) for r in rows] == [(1, 1), (2, 1), (5, 2), (6, 2)]


def test_projector_skips_subagent_and_admin_sessions_and_records_ingest_errors(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    repo = _repo(settings)
    sub_path = tmp_path / "sub.jsonl"
    admin_path = tmp_path / "admin.jsonl"
    bad_path = tmp_path / "bad.jsonl"
    _write_lines(sub_path, [_header("sub-1", origin="subagent")] + _turn(0, "子代理问", "子代理答"))
    admin_header = _header("admin-1")
    admin_header["header"]["metadata"]["agentKind"] = "memory_admin"
    _write_lines(admin_path, [admin_header] + _turn(0, "管理员问", "管理员答"))
    good = [_header("bad-1")] + _turn(0, "好的问题", "好的回答")
    raw_lines = [json.dumps(r, ensure_ascii=False) for r in good]
    raw_lines.append("{broken json line")
    raw_lines.append(json.dumps(_ev(9, "turn/end", {"turn": 2, "reason": "stop"}), ensure_ascii=False))
    _write_lines(bad_path, [], raw_lines=raw_lines)

    paths = {"sub-1": sub_path, "admin-1": admin_path, "bad-1": bad_path}
    projector = _projector(repo, paths)
    result = projector.reconcile_all()
    assert result["sub-1"] == 0
    assert result["admin-1"] == 0
    assert result["bad-1"] == 0  # 本次对账因损坏未完成，返回值按 0 记
    assert repo.get_ingest_cursor_state("sub-1").last_seq == -1
    assert repo.get_ingest_cursor_state("admin-1").last_seq == -1
    # 坏行之前的完整回合已提交；游标停在最后一个提交点（第一回合 turn/end seq=3）。
    assert len(_all_messages(settings, "bad-1")) == 2
    assert repo.get_ingest_cursor_state("bad-1").last_seq == 3
    errors = projector.last_errors()
    assert errors == [
        {
            "sessionId": "bad-1",
            "code": "INGEST_CORRUPT",
            "message": "会话记录损坏，已停止读取该会话",
        }
    ]


# ---------------------------------------------------------------------------
# Worker 事件驱动
# ---------------------------------------------------------------------------


class _NoWorkCooldown:
    def get(self):
        return None


class _NoWorkExtractor:
    def __init__(self) -> None:
        self.cooldown_store = _NoWorkCooldown()
        self.calls: list[bool] = []

    def run_once(self, *, manual: bool = False, book_id=None, trigger="threshold"):
        from bookfriend.novel_app.memory.extractor import ExtractRunReport

        self.calls.append(bool(manual))
        return ExtractRunReport(status="no_work")


def _wait_until(predicate, timeout_s: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def test_worker_startup_catchup_once_and_notify_projects_without_polling(
    tmp_path: Path,
) -> None:
    from bookfriend.novel_app.memory.worker import MemoryWorker

    settings = _settings(tmp_path)
    repo = _repo(settings)
    path = tmp_path / "sess-worker.jsonl"
    _write_lines(path, [_header("sess-w")] + _turn(0, "启动前已有第一问", "第一答"))
    projector = _projector(repo, {"sess-w": path})
    worker = MemoryWorker(projector, _NoWorkExtractor(), repo, settings)
    try:
        worker.start()
        assert _wait_until(lambda: len(_all_messages(settings, "sess-w")) == 2)
        assert worker.status_snapshot()["lastWorkerError"] is None

        with path.open("ab") as handle:
            for record in _turn(4, "notify 触发的新问题", "新回答"):
                handle.write((json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
        started = time.monotonic()
        worker.notify_session("sess-w")
        assert _wait_until(lambda: len(_all_messages(settings, "sess-w")) == 4, timeout_s=1.5)
        assert time.monotonic() - started < 1.5
        assert worker.status_snapshot()["alive"] is True
    finally:
        worker.close(timeout_s=2.0)
    assert worker.status_snapshot()["alive"] is False


class _CapturingProjector:
    def __init__(self, *, fail: bool = False) -> None:
        self.reconcile_calls = 0
        self.projected: list[str] = []
        self.fail = fail

    def reconcile_all(self):
        self.reconcile_calls += 1
        if self.fail:
            raise RuntimeError("catchup boom")
        return {}

    def project_session(self, session_id: str):
        self.projected.append(session_id)
        return 0


def test_worker_notify_dedupes_and_records_projection_errors(tmp_path: Path) -> None:
    from bookfriend.novel_app.memory.worker import MemoryWorker

    settings = _settings(tmp_path)
    repo = _repo(settings)
    projector = _CapturingProjector()
    worker = MemoryWorker(projector, _NoWorkExtractor(), repo, settings)
    try:
        worker.start()
        assert _wait_until(lambda: projector.reconcile_calls == 1)
        for _ in range(3):
            worker.notify_session("sess-x")
        worker.notify_session("  ")
        worker.notify_session("sess-x")
        assert _wait_until(lambda: projector.projected == ["sess-x"])
        worker.notify_session("sess-z")
        assert _wait_until(lambda: projector.projected[-1:] == ["sess-z"])
        assert projector.projected == ["sess-x", "sess-z"]
        assert worker.status_snapshot()["lastWorkerError"] is None
    finally:
        worker.close(timeout_s=2.0)

    failing_projector = _CapturingProjector(fail=True)
    failing_worker = MemoryWorker(
        failing_projector, _NoWorkExtractor(), repo, settings
    )
    try:
        failing_worker.start()
        assert _wait_until(
            lambda: failing_worker.status_snapshot()["lastWorkerError"] is not None
        )
        assert failing_worker.status_snapshot()["alive"] is True
    finally:
        failing_worker.close(timeout_s=2.0)


# ---------------------------------------------------------------------------
# Lifecycle 事件监听接线
# ---------------------------------------------------------------------------


class _FakePersistence:
    def __init__(self, paths: dict[str, Path]) -> None:
        self._paths = paths

    def list_ids(self) -> list[str]:
        return list(self._paths.keys())

    def path(self, session_id: str) -> Path:
        return self._paths[session_id]

    def register(self, session_id: str, path: Path) -> None:
        self._paths[session_id] = path

    def read_header(self, session_id: str) -> dict[str, Any]:
        return {
            "version": 1,
            "id": session_id,
            "metadata": {"bookId": "book-A"},
        }


class _FakeRuntime:
    def __init__(self, persistence: Any) -> None:
        self.llm = object()
        self.route_plan = object()
        self.persistence = persistence
        self.listeners: list[Any] = []
        self.disposed: list[bool] = []

    def add_session_event_listener(self, listener: Any):
        self.listeners.append(listener)

        def dispose() -> None:
            self.disposed.append(True)

        return dispose


def test_lifecycle_registers_turn_end_listener_and_disposes_on_close(
    tmp_path: Path,
) -> None:
    from bookfriend.novel_app.memory import build_memory_components
    from bookfriend.novel_app.memory.config import MemorySettings

    settings = MemorySettings.from_mapping(
        {
            "BOOKFRIEND_MEMORY_ENABLED": "true",
            "BOOKFRIEND_MEMORY_TURN_THRESHOLD": "10",
        }
    )
    path = tmp_path / "sess-life.jsonl"
    _write_lines(path, [_header("sess-life")] + _turn(0, "监听器测试第一问", "第一答"))
    persistence = _FakePersistence({"sess-life": path})
    runtime = _FakeRuntime(persistence)
    components = build_memory_components(settings, library=None, data_dir=tmp_path)
    try:
        components.lifecycle.attach(runtime)
        assert len(runtime.listeners) == 1
        assert _wait_until(lambda: len(_all_messages(components.box.settings, "sess-life")) == 2)
        listener = runtime.listeners[0]

        # 追加第二回合；非 turn/end 事件不入队投影。
        with path.open("ab") as handle:
            for record in _turn(4, "监听器测试第二问", "第二答"):
                handle.write((json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
        gate_path = tmp_path / "sess-gate.jsonl"
        _write_lines(
            gate_path, [_header("sess-gate")] + _turn(0, "闸门问题", "闸门回答")
        )
        persistence.register("sess-gate", gate_path)
        listener("sess-life", (SimpleNamespace(type="assistant/message"),))
        # 用同一队列的哨兵会话逼出一次投影：若上面的非 turn/end 事件被误入队，
        # worker 会按 FIFO 先投影 sess-life，随后断言即失败。
        listener("sess-gate", (SimpleNamespace(type="turn/end"),))
        assert _wait_until(
            lambda: len(_all_messages(components.box.settings, "sess-gate")) == 2
        )
        assert len(_all_messages(components.box.settings, "sess-life")) == 2
        listener("sess-life", (SimpleNamespace(type="turn/end"),))
        assert _wait_until(lambda: len(_all_messages(components.box.settings, "sess-life")) == 4)
    finally:
        components.lifecycle.close()
    assert runtime.disposed == [True]
