from __future__ import annotations

import json
import os
import time
from pathlib import Path

from bookfriend.harness.session import JsonlSessionPersistence, SessionHeader
from bookfriend.harness.tools import ArtifactStore
from bookfriend.local.config import LocalSettings
from bookfriend.local.session_index import (
    SessionIndexEntry,
    SessionIndexStore,
    file_signature,
)
from support.local import make_runtime


def test_artifact_store_layout_quota_delete_and_orphans(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "artifacts", max_total_bytes=20)
    first, error = store.write("session-a", call_id="c1", tool_name="tool", text="a" * 12)
    assert error is None and first is not None
    first_path = Path(first)
    assert first_path.parent == tmp_path / "artifacts" / "session-a"
    assert first_path.read_text(encoding="utf-8") == "a" * 12
    time.sleep(0.01)
    second, error = store.write("session-b", call_id="c2", tool_name="tool", text="b" * 12)
    assert error is None and second is not None
    second_path = Path(second)
    assert not first_path.exists() and second_path.exists()
    assert store.total_bytes == 12
    time.sleep(0.01)
    third, error = store.write("session-c", call_id="c3", tool_name="tool", text="c" * 12)
    assert error is None and third is not None
    third_path = Path(third)
    assert third_path.exists() and not second_path.exists()
    assert store.total_bytes <= 20
    legacy = tmp_path / "artifacts" / "legacy.txt"
    legacy.write_text("legacy", encoding="utf-8")
    unknown_dir = tmp_path / "artifacts" / "unknown-session"
    unknown_dir.mkdir()
    (unknown_dir / "old.txt").write_text("x", encoding="utf-8")
    removed = store.cleanup_orphans({"session-b", "session-c"})
    assert removed == 2
    assert not unknown_dir.exists()
    assert not (tmp_path / "artifacts" / "session-a").exists()
    assert legacy.exists()
    assert store.delete_session("session-c") >= 1
    assert not (tmp_path / "artifacts" / "session-c").exists()
    assert store.delete_session("session-c") == 0
    assert store.delete_session("../escape") == 0


def test_runtime_delete_removes_owned_artifacts(tmp_path: Path) -> None:
    runtime, _adapter = make_runtime(tmp_path)
    try:
        session_id = runtime.create_session()["id"]
        path, error = runtime.artifacts.write(
            session_id, call_id="call-1", tool_name="read_chapter", text="content"
        )
        assert error is None and path is not None
        artifact = Path(path)
        assert artifact.exists()
        assert runtime.delete_session(session_id) is True
        assert not artifact.exists()
        assert not (tmp_path / "artifacts" / session_id).exists()
    finally:
        runtime.close()


def test_index_store_version_and_tail_signature_detection(tmp_path: Path) -> None:
    store = SessionIndexStore(tmp_path / "index")
    session = tmp_path / "session.jsonl"
    session.write_text('{"a":1}\n', encoding="utf-8")
    signature = file_signature(session)
    assert signature is not None
    entry = SessionIndexEntry(
        title="T", needs_resume=False, event_count=3, updated_at=10
    )
    store.write("sid", signature, entry)
    assert store.read("sid", signature) == entry
    assert store.read("sid", (signature[0], signature[1], "other")) is None
    legacy = dict(
        version=1,
        signature=[signature[0], signature[1]],
        title="T",
        needsResume=False,
        eventCount=3,
        updatedAt=10,
    )
    store.path("legacy").write_text(json.dumps(legacy), encoding="utf-8")
    assert store.read("legacy", signature) is None
    stat = session.stat()
    session.write_text('{"b":1}\n', encoding="utf-8")
    os.utime(session, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    changed = file_signature(session)
    assert changed is not None
    assert changed[:2] == (signature[0], signature[1])
    assert changed[2] != signature[2]
    assert store.read("sid", changed) is None
    store.remove("sid")
    assert not store.path("sid").exists()


def test_unloaded_listing_uses_versioned_index_without_full_open(tmp_path: Path) -> None:
    runtime, _adapter = make_runtime(
        tmp_path, session_max_loaded=1, session_idle_unload_s=0.0
    )
    try:
        first_id = runtime.create_session()["id"]
        runtime.create_session()
        assert first_id not in runtime._states
        index_path = tmp_path / "session-index" / f"{first_id}.json"
        assert index_path.is_file()
        payload = json.loads(index_path.read_text(encoding="utf-8"))
        assert payload["version"] == 2
        assert len(payload["signature"]) == 3
        opened: list[str] = []
        original_open = runtime.persistence.open

        def spy_open(session_id: str, *args, **kwargs):
            opened.append(session_id)
            return original_open(session_id, *args, **kwargs)

        runtime.persistence.open = spy_open
        sessions = runtime.list_sessions()
        assert any(item["id"] == first_id for item in sessions)
        assert first_id not in opened
        index_path.write_text("{}", encoding="utf-8")
        runtime._list_cache_version = -1
        sessions = runtime.list_sessions()
        assert first_id in opened
        assert json.loads(index_path.read_text(encoding="utf-8"))["version"] == 2
    finally:
        runtime.close()


def test_tail_repair_fast_path_and_full_fallback(tmp_path: Path) -> None:
    persistence = JsonlSessionPersistence(tmp_path / "sessions")
    closed = persistence.create(SessionHeader(id="closed", created_at=0))
    closed.session.append("turn/start", {"turn": 1})
    closed.session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "hi"}]},
    )
    closed.session.append("turn/end", {"turn": 1, "reason": {"kind": "completed"}})
    closed.close()
    opened = persistence.create(SessionHeader(id="opened", created_at=0))
    opened.session.append("turn/start", {"turn": 1})
    opened.session.append("step/start", {"turn": 1, "step": 1})
    opened.close()
    calls: list[str] = []
    original_read = persistence._read_file

    def spy_read(path, expected_id):
        calls.append(expected_id)
        return original_read(path, expected_id)

    persistence._read_file = spy_read
    repairs = {item.session_id: item for item in persistence.repair_all_open_turns()}
    assert repairs["closed"].status == "clean"
    assert repairs["opened"].status == "repaired"
    assert calls == ["opened"]
    assert not any(
        item.closers for item in persistence.repair_all_open_turns()
    )
    torn = persistence.create(SessionHeader(id="torn", created_at=0))
    torn.session.append("turn/start", {"turn": 1})
    torn.session.append("turn/end", {"turn": 1, "reason": {"kind": "completed"}})
    torn.close()
    path = persistence.path("torn")
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"seq":2,"time":1,"type":"user/message"')
    calls.clear()
    repair = persistence.repair_open_turns("torn")
    assert repair.status == "torn"
    assert calls == ["torn"]


def test_artifact_settings_validate() -> None:
    settings = LocalSettings.from_env({})
    assert settings.artifacts_max_bytes == 512 * 1024 * 1024
    assert LocalSettings.from_env({"HARNESS_ARTIFACTS_MAX_BYTES": "0"}).artifacts_max_bytes == 0
    for bad in ("-1", "abc"):
        try:
            LocalSettings.from_env({"HARNESS_ARTIFACTS_MAX_BYTES": bad})
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid artifact budget accepted: {bad}")
    example = (Path(__file__).resolve().parents[1] / ".env.example").read_text(
        encoding="utf-8"
    )
    assert "HARNESS_ARTIFACTS_MAX_BYTES=536870912" in example
    assert "HARNESS_SESSION_MESSAGE_WINDOW=200" in example
