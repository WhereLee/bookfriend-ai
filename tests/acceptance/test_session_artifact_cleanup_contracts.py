"""Independent acceptance contracts for ArtifactStore ownership & session deletion safety.

Contract anchors:
- docs/harness-standards.md §4「ArtifactStore 归属目录命名与删除安全契约」
- docs/harness-standards.md §4「delete_session 两阶段预检与可重试提交契约」
- docs/harness-standards.md §4 本地错误码表（SESSION_DELETE_FAILED / SESSION_CORRUPT /
  SESSION_VERSION_UNSUPPORTED / SUBAGENT_SESSION_READ_ONLY / SESSION_NOT_FOUND）
- docs/architecture.md §5 delete_session 段与 ArtifactStore 补充句
- docs/architecture.md §9 第 12 条不变量补充句（删除预检失败拒绝删除、artifacts 归属目录
  不做有损名称映射、回收失败显式可重试且保留父日志）
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from bookfriend.harness.session import SessionHeader
from bookfriend.harness.tools.artifacts import ArtifactStore
from bookfriend.local.errors import ERROR_CATALOG
from bookfriend.local.server import create_app
from support.local import make_runtime

BASE = "http://127.0.0.1:8000"


def _catalog_data(child_id: str, name: str = "researcher") -> dict[str, Any]:
    # 独立字面量构造，字段依据契约文档 subagent/catalog v3 结构。
    return {
        "version": 3,
        "childId": child_id,
        "childCreatedAt": 1700000000123,
        "mode": "continuable",
        "label": "验收测试子代理",
        "name": name,
    }


def _seed_parent_child_on_disk(
    tmp_path: Path,
    parent_id: str,
    child_id: str,
    *,
    extra_child_catalog_id: str | None = None,
) -> None:
    """创建父/子 .jsonl（子 header origin=subagent）与父 catalog 事件，随后彻底关闭 runtime。"""
    runtime, _ = make_runtime(tmp_path)
    try:
        parent = runtime.persistence.create(
            SessionHeader(id=parent_id, created_at=1700000000000)
        )
        try:
            parent.session.append("subagent/catalog", _catalog_data(child_id))
            if extra_child_catalog_id is not None:
                parent.session.append(
                    "subagent/catalog", _catalog_data(extra_child_catalog_id)
                )
        finally:
            parent.close()

        child = runtime.persistence.create(
            SessionHeader(
                id=child_id,
                created_at=1700000000500,
                origin="subagent",
                parent_session=parent_id,
            )
        )
        child.close()
    finally:
        runtime.close()


def _put_artifact_file(root: Path, owner_dir_name: str, filename: str, text: str) -> Path:
    directory = root / owner_dir_name
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / filename
    target.write_text(text, encoding="utf-8")
    return target


# ---------------------------------------------------------------------------
# A. ArtifactStore 归属目录命名与删除安全契约
# ---------------------------------------------------------------------------


def test_artifact_store_long_ids_use_full_name_and_isolated_deletion(
    tmp_path: Path,
) -> None:
    """锚点：harness-standards §4 ArtifactStore 契约；architecture §9 第 12 条（目录名=完整 ID 原串，不截断 80）。"""
    artifacts_root = tmp_path / "artifacts"
    store = ArtifactStore(artifacts_root)
    sid_one = "s" * 90 + "a" * 10
    sid_two = "s" * 90 + "b" * 10
    assert len(sid_one) == 100 and len(sid_two) == 100
    assert sid_one[:80] == sid_two[:80] and sid_one != sid_two

    path_one_raw, err_one = store.write(
        sid_one, call_id="call-1", tool_name="read_chapter", text="正文甲"
    )
    path_two_raw, err_two = store.write(
        sid_two, call_id="call-2", tool_name="read_chapter", text="正文乙"
    )
    assert err_one is None and isinstance(path_one_raw, str)
    assert err_two is None and isinstance(path_two_raw, str)
    path_one = Path(path_one_raw)
    path_two = Path(path_two_raw)
    assert path_one != path_two
    assert path_one.parent == artifacts_root / sid_one
    assert path_two.parent == artifacts_root / sid_two
    assert path_one.parent.name == sid_one and len(path_one.parent.name) == 100
    assert path_two.parent.name == sid_two and len(path_two.parent.name) == 100
    assert (artifacts_root / sid_one).is_dir()
    assert (artifacts_root / sid_two).is_dir()
    assert path_one.read_text(encoding="utf-8") == "正文甲"
    assert path_two.read_text(encoding="utf-8") == "正文乙"

    removed = store.delete_session(sid_one)
    assert removed >= 1
    assert not (artifacts_root / sid_one).exists()
    assert (artifacts_root / sid_two).is_dir()
    assert path_two.is_file()
    assert path_two.read_text(encoding="utf-8") == "正文乙"


def test_artifact_store_delete_invalid_owner_never_touches_any_directory(
    tmp_path: Path,
) -> None:
    """锚点：harness-standards §4 ArtifactStore 契约（非法 ID delete_session 一律返回 0，绝不清洗后跨会话误删）。"""
    artifacts_root = tmp_path / "artifacts"
    sentinel_files = []
    for owner_name in ("session-b", "escape", "unowned"):
        sentinel_files.append(
            _put_artifact_file(
                artifacts_root, owner_name, f"keep-{owner_name}.txt", f"keep:{owner_name}"
            )
        )
    store = ArtifactStore(artifacts_root)

    for bad_owner in ("../session-b", "../escape", "a/b", "", "..", None):
        assert store.delete_session(bad_owner) == 0
        for owner_name in ("session-b", "escape", "unowned"):
            directory = artifacts_root / owner_name
            assert directory.is_dir(), f"{bad_owner!r} touched dir {owner_name}"
        for target in sentinel_files:
            assert target.is_file()
        for owner_name in ("session-b", "escape", "unowned"):
            target = artifacts_root / owner_name / f"keep-{owner_name}.txt"
            assert target.read_text(encoding="utf-8") == f"keep:{owner_name}"


def test_artifact_store_write_invalid_session_id_returns_error_without_spilling(
    tmp_path: Path,
) -> None:
    """锚点：harness-standards §4 ArtifactStore 契约（非 None 非法 session_id 返回 (None, 非空错误) 且不落盘）。"""
    artifacts_root = tmp_path / "artifacts"
    store = ArtifactStore(artifacts_root)

    bad_path, bad_err = store.write(
        "../session-b", call_id="call-bad", tool_name="read_chapter", text="越界内容"
    )
    assert bad_path is None
    assert isinstance(bad_err, str) and bad_err.strip() != ""
    assert not (artifacts_root / "session-b").exists()
    assert not (tmp_path / "session-b").exists()

    good_path_raw, good_err = store.write(
        "valid-session_01", call_id="call-ok", tool_name="read_chapter", text="正常内容"
    )
    assert good_err is None and isinstance(good_path_raw, str)
    good_path = Path(good_path_raw)
    assert good_path.parent == artifacts_root / "valid-session_01"
    assert good_path.parent.name == "valid-session_01"
    assert good_path.is_file() and good_path.read_text(encoding="utf-8") == "正常内容"


def test_artifact_store_delete_rmtree_oserror_is_not_swallowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """锚点：harness-standards §4 ArtifactStore 契约；architecture §5（目录删除 OSError 直接上抛不吞）。"""
    artifacts_root = tmp_path / "artifacts"
    target_dir = artifacts_root / "session-a"
    target_file = _put_artifact_file(artifacts_root, "session-a", "out.txt", "payload")
    store = ArtifactStore(artifacts_root)
    real_rmtree = shutil.rmtree

    def raise_permission_error(path: Any, *args: Any, **kwargs: Any) -> None:
        raise PermissionError(f"injected rmtree denied at {path}")

    monkeypatch.setattr(shutil, "rmtree", raise_permission_error)
    with pytest.raises(OSError) as exc_info:
        store.delete_session("session-a")
    assert exc_info.type is PermissionError
    assert target_dir.is_dir()
    assert target_file.is_file()
    assert target_file.read_text(encoding="utf-8") == "payload"

    monkeypatch.setattr(shutil, "rmtree", real_rmtree)
    assert store.delete_session("session-a") >= 1
    assert not target_dir.exists()
    assert store.delete_session("session-a") == 0


# ---------------------------------------------------------------------------
# B. delete_session 两阶段预检与可重试提交契约（真实 HTTP create_app + TestClient）
# ---------------------------------------------------------------------------


def test_delete_session_unloaded_parent_cleans_child_artifacts_keeps_child_log(
    tmp_path: Path,
) -> None:
    """锚点：harness-standards §4 delete_session 契约③；architecture §5（删父连带回收主/子 artifacts，子 .jsonl 保留且字节不变）。"""
    parent_id = "parentcascade01"
    child_id = "childcascade01"
    _seed_parent_child_on_disk(tmp_path, parent_id, child_id)

    runtime, _ = make_runtime(tmp_path)
    try:
        parent_log = tmp_path / "sessions" / f"{parent_id}.jsonl"
        child_log = tmp_path / "sessions" / f"{child_id}.jsonl"
        assert parent_log.is_file() and child_log.is_file()

        p_spill, p_err = runtime.artifacts.write(
            parent_id, call_id="pc1", tool_name="read_chapter", text="parent artifact"
        )
        c_spill, c_err = runtime.artifacts.write(
            child_id, call_id="cc1", tool_name="read_chapter", text="child artifact"
        )
        assert p_err is None and isinstance(p_spill, str)
        assert c_err is None and isinstance(c_spill, str)
        parent_art_dir = tmp_path / "artifacts" / parent_id
        child_art_dir = tmp_path / "artifacts" / child_id
        assert parent_art_dir.is_dir() and child_art_dir.is_dir()

        # runtime 刚重开且从未 get_session(parent_id)，父会话不在内存加载。
        child_before = child_log.read_bytes()
        assert len(child_before) > 0

        with TestClient(create_app(runtime), base_url=BASE) as client:
            resp = client.delete(f"/api/sessions/{parent_id}")
            assert resp.status_code == 204

        assert not parent_log.exists()
        assert not parent_art_dir.exists()
        assert not child_art_dir.exists()
        assert child_log.is_file()
        assert child_log.read_bytes() == child_before
    finally:
        runtime.close()


@pytest.mark.parametrize("damage_kind", ["corrupt_body", "unsupported_version"])
def test_delete_session_precheck_422_zero_side_effects(
    tmp_path: Path, damage_kind: str
) -> None:
    """锚点：harness-standards §4 delete_session 契约①；architecture §9 第 12 条（正文损坏/版本不支持预检 422 且零副作用）。"""
    parent_id = f"parentprecheck{damage_kind[:4]}"
    child_id = f"childprecheck{damage_kind[:4]}"
    _seed_parent_child_on_disk(
        tmp_path, parent_id, child_id, extra_child_catalog_id=f"{child_id}extra"
    )

    runtime, _ = make_runtime(tmp_path)
    try:
        parent_log = tmp_path / "sessions" / f"{parent_id}.jsonl"
        child_log = tmp_path / "sessions" / f"{child_id}.jsonl"
        parent_art_dir = tmp_path / "artifacts" / parent_id
        child_art_dir = tmp_path / "artifacts" / child_id
        p_file = _put_artifact_file(
            tmp_path / "artifacts", parent_id, "parent.txt", "parent-spill"
        )
        c_file = _put_artifact_file(
            tmp_path / "artifacts", child_id, "child.txt", "child-spill"
        )
        child_before = child_log.read_bytes()

        # 运行时已在干净状态下启动；现在于磁盘制造损坏，P 始终未在内存加载。
        lines = parent_log.read_text(encoding="utf-8").splitlines()
        assert len(lines) >= 3  # header + >=2 行事件，插入后非末行损坏且末行仍合法
        if damage_kind == "corrupt_body":
            # 在 header 与事件之后的中段插入非法 JSON 行，最后一行仍是合法事件。
            lines.insert(2, "{broken-json")
            parent_log.write_text("\n".join(lines) + "\n", encoding="utf-8")
            expected_code = "SESSION_CORRUPT"
        else:
            header_record = json.loads(lines[0])
            header_record["header"]["version"] = 999
            lines[0] = json.dumps(header_record)
            parent_log.write_text("\n".join(lines) + "\n", encoding="utf-8")
            expected_code = "SESSION_VERSION_UNSUPPORTED"

        parent_damaged_bytes = parent_log.read_bytes()

        with TestClient(create_app(runtime), base_url=BASE) as client:
            resp = client.delete(f"/api/sessions/{parent_id}")
            assert resp.status_code == 422
            assert str(tmp_path) not in resp.text
            body = resp.json()
            assert isinstance(body.get("detail"), str) and body["detail"] != ""
            assert str(tmp_path) not in body["detail"]
            error = body.get("error")
            assert isinstance(error, dict)
            assert error.get("code") == expected_code
            assert error.get("retryable") is False

        assert parent_log.is_file()
        assert parent_log.read_bytes() == parent_damaged_bytes
        assert parent_art_dir.is_dir() and p_file.is_file()
        assert p_file.read_text(encoding="utf-8") == "parent-spill"
        assert child_art_dir.is_dir() and c_file.is_file()
        assert c_file.read_text(encoding="utf-8") == "child-spill"
        assert child_log.is_file() and child_log.read_bytes() == child_before
    finally:
        runtime.close()


def test_delete_session_invalid_catalog_child_id_rejected_without_deleting(
    tmp_path: Path,
) -> None:
    """锚点：harness-standards §4 delete_session 契约①（catalog childId 非合法会话 ID -> 422 SESSION_CORRUPT 且不删父/不误删他人目录）。"""
    parent_id = "parentbadchild1"
    runtime, _ = make_runtime(tmp_path)
    try:
        parent = runtime.persistence.create(
            SessionHeader(id=parent_id, created_at=1700000000000)
        )
        try:
            # 已验证当前 validate_event_data 对 childId 仅校验字符串类型，此写入可通过 append 校验。
            parent.session.append(
                "subagent/catalog", _catalog_data("../session-b")
            )
        finally:
            parent.close()
        runtime.close()

        # 重启 runtime，确保父会话未加载在内存。
        runtime2, _ = make_runtime(tmp_path)
        runtime = runtime2
        # 在重启之后放置目标目录，避免启动 cleanup_orphans 按现存会话预清理。
        victim_file = _put_artifact_file(
            tmp_path / "artifacts", "session-b", "victim.txt", "victim-data"
        )
        own_file = _put_artifact_file(
            tmp_path / "artifacts", parent_id, "own.txt", "own-data"
        )
        parent_log = tmp_path / "sessions" / f"{parent_id}.jsonl"
        parent_before = parent_log.read_bytes()

        with TestClient(create_app(runtime), base_url=BASE) as client:
            resp = client.delete(f"/api/sessions/{parent_id}")
            assert resp.status_code == 422
            assert str(tmp_path) not in resp.text
            body = resp.json()
            assert isinstance(body.get("detail"), str) and body["detail"] != ""
            assert str(tmp_path) not in body["detail"]
            assert body["error"]["code"] == "SESSION_CORRUPT"
            assert body["error"]["retryable"] is False

        assert victim_file.is_file()
        assert victim_file.read_text(encoding="utf-8") == "victim-data"
        assert own_file.is_file()
        assert own_file.read_text(encoding="utf-8") == "own-data"
        assert parent_log.is_file() and parent_log.read_bytes() == parent_before
    finally:
        runtime.close()


def test_delete_session_artifact_removal_io_failure_500_retryable_then_converges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """锚点：harness-standards §4 delete_session 契约②与错误码表；architecture §9 第 12 条（回收失败 500 retryable 且保留父日志，重试幂等收敛）。"""
    parent_id = "parentiofail001"
    runtime, _ = make_runtime(tmp_path)
    try:
        handle = runtime.persistence.create(
            SessionHeader(id=parent_id, created_at=1700000000000)
        )
        handle.close()
        parent_log = tmp_path / "sessions" / f"{parent_id}.jsonl"
        target_dir = tmp_path / "artifacts" / parent_id
        spill_file = _put_artifact_file(
            tmp_path / "artifacts", parent_id, "big.txt", "spill-bytes"
        )
        parent_before = parent_log.read_bytes()
        real_rmtree = shutil.rmtree
        injected_message_fragment = "injected permission denied at "

        def fail_rmtree(path: Any, *args: Any, **kwargs: Any) -> Any:
            if Path(path) == target_dir:
                raise PermissionError(
                    injected_message_fragment + str(target_dir)
                )
            return real_rmtree(path, *args, **kwargs)

        monkeypatch.setattr(shutil, "rmtree", fail_rmtree)
        with TestClient(create_app(runtime), base_url=BASE) as client:
            failed = client.delete(f"/api/sessions/{parent_id}")
            assert failed.status_code == 500
            assert "application/json" in failed.headers.get("content-type", "")
            assert str(tmp_path) not in failed.text
            body = failed.json()
            error = body.get("error")
            assert isinstance(error, dict)
            assert error.get("code") == "SESSION_DELETE_FAILED"
            assert error.get("retryable") is True
            message = error.get("message")
            assert isinstance(message, str) and message.strip() != ""
            assert body.get("detail") == message
            assert injected_message_fragment not in message
            assert str(target_dir) not in message and str(tmp_path) not in message
            assert "PermissionError" not in message

            # 父 .jsonl 保留未删，artifact 文件仍在。
            assert parent_log.is_file()
            assert parent_log.read_bytes() == parent_before
            assert target_dir.is_dir() and spill_file.is_file()

            # 撤销故障注入后重试 DELETE 幂等收敛。
            monkeypatch.setattr(shutil, "rmtree", real_rmtree)
            retried = client.delete(f"/api/sessions/{parent_id}")
            assert retried.status_code == 204

        assert not parent_log.exists()
        assert not target_dir.exists()
    finally:
        monkeypatch.setattr(shutil, "rmtree", real_rmtree)
        runtime.close()


def test_delete_session_subagent_read_only_and_missing_regression(
    tmp_path: Path,
) -> None:
    """锚点：harness-standards §4 delete_session 契约①③与错误码表（子会话 409 只读、不存在 404）。"""
    parent_id = "parentguard001"
    child_id = "childguard001"
    _seed_parent_child_on_disk(tmp_path, parent_id, child_id)

    runtime, _ = make_runtime(tmp_path)
    try:
        child_log = tmp_path / "sessions" / f"{child_id}.jsonl"
        child_before = child_log.read_bytes()
        with TestClient(create_app(runtime), base_url=BASE) as client:
            child_del = client.delete(f"/api/sessions/{child_id}")
            assert child_del.status_code == 409
            cbody = child_del.json()
            assert isinstance(cbody.get("detail"), str) and cbody["detail"] != ""
            assert cbody["error"]["code"] == "SUBAGENT_SESSION_READ_ONLY"
            assert cbody["error"]["retryable"] is False

            missing_del = client.delete("/api/sessions/nonexistent-sid-404")
            assert missing_del.status_code == 404
            mbody = missing_del.json()
            assert isinstance(mbody.get("detail"), str) and mbody["detail"] != ""
            assert mbody["error"]["code"] == "SESSION_NOT_FOUND"
            assert mbody["error"]["retryable"] is False

        assert child_log.is_file() and child_log.read_bytes() == child_before
    finally:
        runtime.close()


def test_error_catalog_registers_session_delete_and_precheck_codes() -> None:
    """锚点：harness-standards §4 本地错误码表（SESSION_DELETE_FAILED 500 retryable=true；SESSION_CORRUPT / SESSION_VERSION_UNSUPPORTED 422）。"""
    assert "SESSION_DELETE_FAILED" in ERROR_CATALOG
    assert ERROR_CATALOG["SESSION_DELETE_FAILED"].http_status == 500
    assert ERROR_CATALOG["SESSION_DELETE_FAILED"].retryable is True
    assert "SESSION_CORRUPT" in ERROR_CATALOG
    assert ERROR_CATALOG["SESSION_CORRUPT"].http_status == 422
    assert ERROR_CATALOG["SESSION_CORRUPT"].retryable is False
    assert "SESSION_VERSION_UNSUPPORTED" in ERROR_CATALOG
    assert ERROR_CATALOG["SESSION_VERSION_UNSUPPORTED"].http_status == 422
    assert ERROR_CATALOG["SESSION_VERSION_UNSUPPORTED"].retryable is False
