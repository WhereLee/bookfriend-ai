"""生产默认路径集成契约（先红独立验收）。

目的：默认生产适配器（真实 SQLite、默认冷却存储、真实 Extractor/Worker）必须被直接测试，
禁止只用 InMemory / Fake 冷却存储验证而让生产默认路径损坏。

覆盖 T0-1：
- 默认 MemoryExtractor 冷却存储必须是真实 SQLite 实现，get/set/clear 在临时 SQLite 库上可用；
- 默认路径的失败冷却（持久化、跨实例生效、窗口内跳过、过期重试成功并清除冷却）；
- 损坏的冷却 payload 显式报错，不得伪装为无冷却；
- worker.status_snapshot 在冷却存储故障时显式暴露 cooldownError，不得静默吞为 None。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest


def _settings(
    tmp_path: Path,
    *,
    turn_threshold: int = 1,
):
    from bookfriend.novel_app.memory.config import MemorySettings

    return MemorySettings.from_mapping(
        {
            "BOOKFRIEND_MEMORY_ENABLED": "true",
            "BOOKFRIEND_MEMORY_DB_PATH": str(tmp_path / "memory.sqlite3"),
            "BOOKFRIEND_MEMORY_TURN_THRESHOLD": str(turn_threshold),
        }
    )


def _sqlite_repo(settings: Any):
    from bookfriend.novel_app.memory.db import db_connection, ensure_schema
    from bookfriend.novel_app.memory.sqlite_repo import SqliteMemoryRepo

    with db_connection(settings) as conn:
        ensure_schema(conn)
    return SqliteMemoryRepo(settings)


def _seed_one_turn(repo: Any) -> None:
    from bookfriend.novel_app.memory.repo import DialogueMessageInput

    row = DialogueMessageInput(
        session_id="sess-real",
        seq=4,
        book_id="book-A",
        turn_index=1,
        role="user",
        kind="user",
        content="你怎么看待周伯通。",
        created_at_ms=1_000,
    )
    repo.commit_ingest_batch(
        session_id="sess-real",
        book_id="book-A",
        rows=[row],
        next_last_seq=4,
        byte_offset=0,
        turn_counter=0,
        now_ms=1_000,
    )


def _extractor(settings: Any, repo: Any, llm_runner: Any, *, clock_ms: Any):
    from bookfriend.novel_app.memory.extractor import MemoryExtractor
    from bookfriend.novel_app.memory.wiki_store import WikiStore

    return MemoryExtractor(
        repo,
        WikiStore(repo),
        settings=settings,
        llm_runner=llm_runner,
        clock_ms=clock_ms,
    )


class _ScriptedRunner:
    def __init__(self, outputs: list[str]) -> None:
        self._outputs = list(outputs)
        self.calls: list[tuple[str, str]] = []

    def __call__(self, system_prompt: str, user_prompt: str) -> str:
        self.calls.append((system_prompt, user_prompt))
        if not self._outputs:
            return '{"schema_version": 1, "operations": []}'
        return self._outputs.pop(0)


def test_default_extractor_cooldown_store_is_sqlite_and_persists_backoff(
    tmp_path: Path,
) -> None:
    from bookfriend.novel_app.memory.extractor import SqliteCooldownStore

    settings = _settings(tmp_path)
    repo = _sqlite_repo(settings)
    _seed_one_turn(repo)

    failing = _ScriptedRunner(["not-json", "still-not-json"])
    first = _extractor(settings, repo, failing, clock_ms=lambda: 1_000_000)
    assert type(first.cooldown_store) is SqliteCooldownStore

    report = first.run_once(manual=False)
    assert report.status == "cooldown_started"
    assert isinstance(report.error, str)
    assert report.error.strip() != ""
    assert len(failing.calls) == 2

    stored = first.cooldown_store.get()
    assert isinstance(stored, dict)
    assert stored["until_ms"] == 1_300_000
    assert isinstance(stored["last_error"], str)
    assert stored["last_error"].strip() != ""

    # 冷却跨实例持久化：新实例在窗口内跳过，不调用 LLM。
    blocked_runner = _ScriptedRunner([])
    second = _extractor(settings, repo, blocked_runner, clock_ms=lambda: 1_100_000)
    blocked = second.run_once(manual=False)
    assert blocked.status == "cooldown"
    assert blocked_runner.calls == []
    remaining = repo.fetch_unprocessed_batch(
        book_id="book-A",
        max_messages=10,
        max_dialogue_chars=10_000,
        context_per_message_chars=6_000,
    )
    assert len(remaining) == 1

    # 冷却过期后重试成功并清除冷却。
    ok_runner = _ScriptedRunner(['{"schema_version": 1, "operations": []}'])
    third = _extractor(settings, repo, ok_runner, clock_ms=lambda: 1_300_001)
    ok = third.run_once(manual=False)
    assert ok.status == "ok"
    assert ok.applied_operations == 0
    assert len(ok_runner.calls) == 1
    assert third.cooldown_store.get() is None
    assert (
        repo.fetch_unprocessed_batch(
            book_id="book-A",
            max_messages=10,
            max_dialogue_chars=10_000,
            context_per_message_chars=6_000,
        )
        == []
    )


def test_default_cooldown_store_rejects_corrupt_payload_explicitly(
    tmp_path: Path,
) -> None:
    from bookfriend.novel_app.memory.db import db_transaction
    from bookfriend.novel_app.memory.extractor import SqliteCooldownStore
    from bookfriend.novel_app.memory.repo import MemoryConfigError

    settings = _settings(tmp_path)
    _sqlite_repo(settings)
    store = SqliteCooldownStore(settings)

    for payload in (
        "not-json",
        "[1, 2]",
        '{"until_ms": "oops", "last_error": "x"}',
        '{"until_ms": 5}',
    ):
        with db_transaction(settings) as conn:
            conn.execute(
                "INSERT INTO memory_batches_state (state_key, payload, updated_at_ms) "
                "VALUES (?, ?, ?) ON CONFLICT(state_key) DO UPDATE SET "
                "payload = excluded.payload, updated_at_ms = excluded.updated_at_ms",
                ("cooldown", payload, 1),
            )
        with pytest.raises(MemoryConfigError):
            store.get()

    with db_transaction(settings) as conn:
        conn.execute(
            "DELETE FROM memory_batches_state WHERE state_key = ?", ("cooldown",)
        )
    assert store.get() is None
    store.set(9_999_000, "上一次失败原因", 1_000)
    assert store.get() == {"until_ms": 9_999_000, "last_error": "上一次失败原因"}
    store.clear()
    assert store.get() is None


class _FakeProjector:
    def reconcile_all(self):
        return {}


class _FakeExtractorWithStore:
    def __init__(self, store: Any) -> None:
        self.cooldown_store = store


class _BrokenCooldownStore:
    def get(self):
        from bookfriend.novel_app.memory.repo import MemoryConfigError

        raise MemoryConfigError("记忆冷却状态损坏")


def test_worker_status_snapshot_exposes_cooldown_error_without_swallowing(
    tmp_path: Path,
) -> None:
    from bookfriend.novel_app.memory.extractor import SqliteCooldownStore
    from bookfriend.novel_app.memory.worker import MemoryWorker

    settings = _settings(tmp_path)
    repo = _sqlite_repo(settings)
    worker_ok = MemoryWorker(
        _FakeProjector(),
        _FakeExtractorWithStore(SqliteCooldownStore(settings)),
        repo,
        settings,
    )
    snap_ok = worker_ok.status_snapshot()
    assert snap_ok["cooldown"] is None
    assert snap_ok["cooldownError"] is None

    worker_bad = MemoryWorker(
        _FakeProjector(),
        _FakeExtractorWithStore(_BrokenCooldownStore()),
        repo,
        settings,
    )
    snap_bad = worker_bad.status_snapshot()
    assert snap_bad["cooldown"] is None
    assert isinstance(snap_bad["cooldownError"], str)
    assert "记忆冷却状态损坏" in snap_bad["cooldownError"]


def _loopback_endpoint(provider: Any):
    from bookfriend.local.config import ModelEndpoint

    return ModelEndpoint(
        provider="p",
        model="m",
        protocol="chat_completions",
        base_url=provider.url,
        api_key="p-key",
        context_window=200_000,
        max_output_tokens=65_536,
        request_timeout_s=5.0,
        stream_idle_timeout_s=5.0,
        max_retries=0,
        timeout_max_retries=0,
    )


class _FakePersistence:
    def __init__(self, paths: dict[str, Path]) -> None:
        self._paths = paths

    def list_ids(self) -> list[str]:
        return list(self._paths.keys())

    def path(self, session_id: str) -> Path:
        return self._paths[session_id]

    def read_header(self, session_id: str) -> dict[str, Any]:
        return {"version": 1, "id": session_id, "metadata": {"bookId": "book-A"}}


class _EventCapturingRuntime:
    def __init__(self, llm: Any, route_plan: Any, persistence: Any) -> None:
        self.llm = llm
        self.route_plan = route_plan
        self.persistence = persistence
        self.listeners: list[Any] = []

    def add_session_event_listener(self, listener: Any):
        self.listeners.append(listener)
        return lambda: None


def _write_session(path: Path, *, session_id: str) -> None:
    header = {
        "type": "session/header",
        "header": {
            "version": 1,
            "id": session_id,
            "createdAt": 1_700_000_000_000,
            "metadata": {"bookId": "book-A"},
        },
    }
    records = [
        header,
        {"seq": 0, "type": "turn/start", "data": {"turn": 1}, "time": 1_700_000_000_000},
        {
            "seq": 1,
            "type": "user/message",
            "data": {
                "role": "user",
                "content": [{"type": "text", "text": "你怎么看待周伯通。"}],
            },
            "time": 1_700_000_000_001,
        },
        {
            "seq": 2,
            "type": "assistant/message",
            "data": {
                "turn": 1,
                "step": 1,
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "周伯通“纯”得近乎赤子。"}],
                },
            },
            "time": 1_700_000_000_002,
        },
        {"seq": 3, "type": "turn/end", "data": {"turn": 1, "reason": "stop"}, "time": 1_700_000_000_003},
    ]
    path.write_bytes(
        ("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n").encode("utf-8")
    )


def test_default_lifecycle_end_to_end_event_ingest_threshold_extract_and_wiki_write(
    tmp_path: Path,
) -> None:
    from support.loopback import Action, Provider, loopback_runtime

    from bookfriend.novel_app.memory import build_memory_components
    from bookfriend.novel_app.memory.config import MemorySettings
    from bookfriend.novel_app.memory.db import db_connection

    output = json.dumps(
        {
            "schema_version": 1,
            "operations": [
                {
                    "action": "create",
                    "target_page_id": None,
                    "scope": "book",
                    "book_id": "book-A",
                    "title": "对周伯通的整体态度",
                    "summary": "读者觉得周伯通“纯”得近乎赤子",
                    "body_markdown": "对周伯通的态度：觉得他“纯”得近乎赤子。",
                    "reason": "读者原话",
                    "evidence_message_ids": [1],
                    "importance": 4,
                }
            ],
        },
        ensure_ascii=False,
    )
    provider = Provider([Action.text(output)])
    runtime = loopback_runtime(tmp_path, _loopback_endpoint(provider))
    session_path = tmp_path / "sess-e2e.jsonl"
    _write_session(session_path, session_id="sess-e2e")
    settings = MemorySettings.from_mapping(
        {
            "BOOKFRIEND_MEMORY_ENABLED": "true",
            "BOOKFRIEND_MEMORY_DB_PATH": str(tmp_path / "memory.sqlite3"),
            "BOOKFRIEND_MEMORY_TURN_THRESHOLD": "1",
        }
    )
    persistence = _FakePersistence({"sess-e2e": session_path})
    fake_runtime = _EventCapturingRuntime(runtime.llm, runtime.route_plan, persistence)
    components = build_memory_components(settings, library=None, data_dir=tmp_path)
    try:
        components.lifecycle.attach(fake_runtime)
        assert len(fake_runtime.listeners) == 1

        def _wiki_titles() -> list[str]:
            with db_connection(components.box.settings) as conn:
                rows = conn.execute(
                    "SELECT title FROM memory_wiki_pages ORDER BY title"
                ).fetchall()
            return [str(row["title"]) for row in rows]

        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline and not _wiki_titles():
            time.sleep(0.02)
        assert _wiki_titles() == ["对周伯通的整体态度"]
        with db_connection(components.box.settings) as conn:
            processed = conn.execute(
                "SELECT COUNT(*) AS c FROM memory_conversations "
                "WHERE session_id = 'sess-e2e' AND memory_processed = 1"
            ).fetchone()["c"]
            quote = conn.execute(
                "SELECT quote FROM memory_wiki_evidence LIMIT 1"
            ).fetchone()["quote"]
        assert processed == 2
        assert quote == "你怎么看待周伯通。"
        assert len(provider.requests) == 1
        status = components.box.service.status_payload()
        assert status["cooldownError"] is None
        assert status["lastWorkerError"] is None
    finally:
        components.lifecycle.close()
        runtime.close()
        provider.close()

