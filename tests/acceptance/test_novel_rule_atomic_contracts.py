"""独立验收：remove_rule 两阶段一致性与错误码/原子性契约（verifier-novel）。

契约锚点：
- docs/novel.md §4 用户样例学习与全局规则库（第 80 行“两阶段一致性
  （禁止静默跳过坏书/半套删除）”条目）：
  * 独占写锁内先全量预检（不写任何文件），逐个经 `_book_target` 与
    `_read_book_payload` 严格路径包含与元数据校验；任何一本书校验失败、
    路径越界/链接不安全或 IO 读取失败，立即整体中止抛对应 `NovelError`
    （`INVALID_BOOK_ID` / `BOOK_CORRUPT` / `STORAGE_ERROR`），绝不 `continue`
    静默跳过留下悬空 `rulesUsed` 引用；
  * 失败时 `rules.json` 与所有 `book.json` 字节保持原样（先全量预检后写入，
    健康且引用该规则的书也不得被提前改写）；
  * 预检通过后先写所有需更新的 `book.json`、最后原子写 `rules.json`。
- docs/novel.md §1 路径包含校验与错误码矩阵：
  * `library/<book_id>` 目录链接/junction 越界 → `INVALID_BOOK_ID`；
  * 书内 `book.json` 链接越界 → `BOOK_CORRUPT`。
- docs/novel.md §2 错误码表 + 第 80 行 HTTP 映射：
  * `BOOK_CORRUPT` → HTTP 500，`retryable=false`，对外中文通用文案，
    不泄露路径/外部文件名/JSON 堆栈；
  * `INVALID_BOOK_ID` → HTTP 400，`retryable=false`；
  * 统一信封 `{"detail", "error": {code, message, retryable}}`，
    `detail == error.message`。

硬纪律：期望值全部使用独立字面量或文件原始字节快照，不 import 生产常量
（如 SCHEMA_VERSION / NOVEL_ERROR_STATUS / BOOK_ID_RE）作为 expected。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from bookfriend.local.server import create_app
from bookfriend.novel.errors import NovelError
from bookfriend.novel.service import NovelLibrary
from bookfriend.novel_app.feature import build_novel_feature
from support.local import local_settings

BASE_URL = "http://127.0.0.1:8000"

CUSTOM_TARGET_TEXT = (
    "【第一话】初遇\n初遇正文一\n【第二话】重逢\n重逢正文二\n【第三话】离别\n离别正文三\n"
)
CUSTOM_TARGET_SAMPLE = "【第一话】初遇"

CUSTOM_KEEP_TEXT = (
    "◆ 第1章 · 风起\n风起正文一\n◆ 第2章 · 云涌\n云涌正文二\n◆ 第3章 · 雨落\n雨落正文三\n"
)
CUSTOM_KEEP_SAMPLE = "◆ 第1章 · 风起"

BUILTIN_BOOK_TEXT = (
    "第一章 初遇\n正文甲\n正文乙\n第二章 重逢\n正文丙\n正文丁\n第三章 归途\n正文戊\n"
)

FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def _is_link_or_junction(path: Path) -> bool:
    if os.path.islink(path):
        return True
    try:
        attrs = os.lstat(path).st_file_attributes
    except AttributeError:
        return False
    except FileNotFoundError:
        return False
    return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT)


def _make_dir_link(link: Path, target: Path) -> str:
    """优先尝试真实 symlink；Windows 无权限（winerror 1314）回退 junction。

    返回实际使用的链接类型（"symlink" 或 "junction"）。
    """
    try:
        os.symlink(target, link, target_is_directory=True)
        return "symlink"
    except OSError:
        if os.name != "nt":
            raise
    completed = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
    )
    detail = (completed.stderr or completed.stdout).decode(
        "utf-8", errors="replace"
    )
    assert completed.returncode == 0, detail
    return "junction"


def _make_file_link_or_junction_fallback(
    link_file: Path, target_file: Path, fallback_target_dir: Path
) -> str:
    """书内 book.json 越界链接：先试文件 symlink，无权限则用 junction 目录越界。

    junction 挂在 book.json 路径上指向书外目录，同样属于书内链接越界（BOOK_CORRUPT）。
    """
    try:
        os.symlink(target_file, link_file)
        return "symlink"
    except OSError:
        if os.name != "nt":
            raise
    fallback_target_dir.mkdir()
    shutil.copy2(target_file, fallback_target_dir / "outside.json")
    _make_dir_link(link_file, fallback_target_dir)
    return "junction"


def _remove_link_safely(link: Path) -> None:
    """只移除链接/junction 本身，绝不跟随链接删除外部目标目录。"""
    if not _is_link_or_junction(link):
        return
    if os.name == "nt" and link.is_dir():
        completed = subprocess.run(
            ["cmd", "/c", "rmdir", str(link)],
            capture_output=True,
        )
        detail = (completed.stderr or completed.stdout).decode(
            "utf-8", errors="replace"
        )
        assert completed.returncode == 0, detail
    else:
        link.unlink()


def _book_json_path(data_dir: Path, book_id: str) -> Path:
    return data_dir / "novel" / "library" / book_id / "book.json"


def _read_book_json(data_dir: Path, book_id: str) -> dict[str, Any]:
    return json.loads(_book_json_path(data_dir, book_id).read_text(encoding="utf-8"))


def _seed_library(data_dir: Path) -> dict[str, Any]:
    """构造健康书库：B1 引用 rule_target，B_keep 引用 rule_keep，B2 仅内置规则。"""
    library = NovelLibrary(data_dir)
    b1_result = library.import_upload(
        CUSTOM_TARGET_TEXT.encode("utf-8"),
        "target-book.txt",
        title="b1-target",
        samples=[CUSTOM_TARGET_SAMPLE],
    )
    b_keep_result = library.import_upload(
        CUSTOM_KEEP_TEXT.encode("utf-8"),
        "keep-book.txt",
        title="b-keep",
        samples=[CUSTOM_KEEP_SAMPLE],
    )
    b2_result = library.import_upload(
        BUILTIN_BOOK_TEXT.encode("utf-8"),
        "builtin-book.txt",
        title="b2-builtin",
    )
    rule_target = b1_result["learnedRule"]["id"]
    rule_keep = b_keep_result["learnedRule"]["id"]
    assert isinstance(rule_target, str) and isinstance(rule_keep, str)
    assert rule_target != rule_keep

    b1_id = b1_result["book"]["id"]
    b_keep_id = b_keep_result["book"]["id"]
    b2_id = b2_result["book"]["id"]

    # 前置自检：夹具本身满足题设（B1 引用 rule_target，B2 不含 rule_target）。
    assert rule_target in _read_book_json(data_dir, b1_id)["rulesUsed"]
    assert rule_keep in _read_book_json(data_dir, b_keep_id)["rulesUsed"]
    assert rule_target not in _read_book_json(data_dir, b2_id)["rulesUsed"]

    rules_path = data_dir / "novel" / "rules.json"
    stored_rule_ids = [
        item["id"] for item in json.loads(rules_path.read_text(encoding="utf-8"))["rules"]
    ]
    assert rule_target in stored_rule_ids and rule_keep in stored_rule_ids

    return {
        "rule_target": rule_target,
        "rule_keep": rule_keep,
        "b1_id": b1_id,
        "b_keep_id": b_keep_id,
        "b2_id": b2_id,
    }


def _snapshot_book_files(
    data_dir: Path, book_ids: tuple[str, ...]
) -> dict[str, bytes | None]:
    """按原始字节快照各书 book.json；不存在记为 None，链接不跟随读取字节。"""
    snapshot: dict[str, bytes | None] = {}
    for book_id in book_ids:
        path = _book_json_path(data_dir, book_id)
        if _is_link_or_junction(path):
            continue
        if not path.exists():
            snapshot[book_id] = None
        else:
            assert path.is_file(), f"预期普通 book.json 文件：{path}"
            snapshot[book_id] = path.read_bytes()
    return snapshot


def _assert_book_files_unchanged(
    data_dir: Path, snapshot: dict[str, bytes | None]
) -> None:
    for book_id, expected_bytes in snapshot.items():
        path = _book_json_path(data_dir, book_id)
        assert not _is_link_or_junction(path), f"book.json 链接状态被改变：{path}"
        if expected_bytes is None:
            assert not os.path.lexists(path), f"原本缺失的 book.json 被创建：{path}"
        else:
            assert path.is_file(), f"原本存在的 book.json 消失或变目录：{path}"
            assert path.read_bytes() == expected_bytes, f"book.json 字节被改动：{path}"


def _http_client(data_dir: Path) -> tuple[TestClient, Any]:
    settings = local_settings(data_dir)
    app = create_app(
        settings=settings, features=(build_novel_feature(settings),)
    )
    client = TestClient(app, base_url=BASE_URL)
    client.__enter__()
    return client, app


def _close_http_client(client: TestClient, app: Any) -> None:
    try:
        client.__exit__(None, None, None)
    finally:
        client.close()


def _assert_error_envelope(
    response: Any,
    *,
    expected_status: int,
    expected_code: str,
    expected_retryable: bool,
    forbidden_tokens: tuple[str, ...],
) -> None:
    assert response.status_code == expected_status, (
        response.status_code,
        response.content[:300],
    )
    assert response.headers["content-type"].startswith("application/json")
    text = response.text
    body = response.json()
    assert isinstance(body, dict)
    assert "detail" in body and "error" in body
    error = body["error"]
    assert isinstance(error, dict)
    assert error["code"] == expected_code, error
    assert isinstance(error["retryable"], bool)
    assert error["retryable"] is expected_retryable
    message = error["message"]
    assert isinstance(message, str) and message
    assert body["detail"] == message
    # 中文对外文案，不含堆栈与路径泄露
    assert any("\u4e00" <= ch <= "\u9fff" for ch in message), message
    assert "Traceback" not in text and "JSONDecodeError" not in text
    for token in forbidden_tokens:
        assert token not in text, f"响应泄露了禁止出现的片段 {token!r}：{text}"


def _assert_rule_still_listed(data_dir: Path, rule_id: str, rule_keep: str) -> None:
    listed = NovelLibrary(data_dir).list_rules()
    ids = [item["id"] for item in listed]
    assert rule_id in ids
    assert rule_keep in ids
    assert "builtin:zh-chapter" in ids


# ---------------------------------------------------------------------------
# 场景 1：正常两阶段删除一致性（基线，应绿）
# 契约锚点：docs/novel.md §4 remove_rule 清理所有书籍 rulesUsed、保留其他规则，
# 以及先写 book.json 后写 rules.json 的正常提交流程；§6 DELETE 返回 {"removed": ...}。
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("entry_point", ["library_api", "http_api"])
def test_remove_rule_normal_two_phase_baseline(
    tmp_path: Path, entry_point: str
) -> None:
    data_dir = tmp_path / "data"
    seeded = _seed_library(data_dir)
    rule_id = seeded["rule_target"]
    rule_keep = seeded["rule_keep"]
    b1_id = seeded["b1_id"]
    b_keep_id = seeded["b_keep_id"]
    b2_id = seeded["b2_id"]
    all_ids = (b1_id, b_keep_id, b2_id)

    rules_used_before = {
        bid: _read_book_json(data_dir, bid)["rulesUsed"] for bid in all_ids
    }

    if entry_point == "library_api":
        removed = NovelLibrary(data_dir).remove_rule(rule_id)
        assert removed["id"] == rule_id
        assert removed["source"] == "user"
    else:
        client, app = _http_client(data_dir)
        try:
            response = client.delete(f"/api/novel/rules/{rule_id}")
            assert response.status_code == 200, response.content[:300]
            body = response.json()
            assert body["removed"]["id"] == rule_id
            assert body["removed"]["source"] == "user"
        finally:
            _close_http_client(client, app)

    listed = NovelLibrary(data_dir).list_rules()
    listed_ids = [item["id"] for item in listed]
    assert rule_id not in listed_ids
    assert rule_keep in listed_ids
    assert "builtin:zh-chapter" in listed_ids
    user_ids = [item["id"] for item in listed if item["source"] == "user"]
    assert user_ids == [rule_keep]

    for bid in all_ids:
        raw_bytes = _book_json_path(data_dir, bid).read_bytes()
        meta = json.loads(raw_bytes.decode("utf-8"))
        used = meta["rulesUsed"]
        assert isinstance(used, list)
        assert rule_id not in used
        assert set(used) == set(rules_used_before[bid]) - {rule_id}

    # 显式确认 rule_keep 与内置规则引用未被误删
    assert _read_book_json(data_dir, b_keep_id)["rulesUsed"] == [rule_keep]
    assert _read_book_json(data_dir, b2_id)["rulesUsed"] == ["builtin:zh-chapter"]


# ---------------------------------------------------------------------------
# 场景 2 / 场景 3：坏书存在（包括不含目标规则引用的坏书）时整体中止、零文件改动
# 契约锚点：docs/novel.md §4 第 80 行“两阶段一致性”+ §1 路径包含矩阵 + §2 错误码表。
# 说明：B2 本身不引用 rule_target，因此场景 2 全部参数天然覆盖“坏书本身不包含该
# 规则引用也不得静默跳过（continue）”的场景 3 契约；另设独立命名用例强化锚点。
# ---------------------------------------------------------------------------


BAD_BOOK_CASES = (
    "invalid_json",
    "rules_used_not_list",
    "schema_version_unsupported",
    "book_json_link_outside",
    "missing_book_json",
    "book_dir_link_outside",
)


def _corrupt_book(
    data_dir: Path, tmp_path: Path, book_id: str, case: str
) -> dict[str, Any]:
    """对 B2 制造指定坏法，返回越界链接/外部文件元信息供断言与 finally 清理。"""
    book_dir = data_dir / "novel" / "library" / book_id
    book_file = book_dir / "book.json"
    info: dict[str, Any] = {
        "link": None,
        "link_target": None,
        "outside_files": {},
    }

    if case == "invalid_json":
        book_file.write_bytes(b"{not-json")
    elif case == "rules_used_not_list":
        payload = _read_book_json(data_dir, book_id)
        payload["rulesUsed"] = "oops"
        book_file.write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
    elif case == "schema_version_unsupported":
        payload = _read_book_json(data_dir, book_id)
        payload["schemaVersion"] = 999
        book_file.write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
    elif case == "missing_book_json":
        book_file.unlink()
    elif case == "book_json_link_outside":
        original = book_file.read_bytes()
        outside_file = tmp_path / "outside.json"
        outside_file.write_bytes(original)
        book_file.unlink()
        try:
            kind = _make_file_link_or_junction_fallback(
                book_file, outside_file, tmp_path / "outside-json-junction-target"
            )
            info["link"] = book_file
            if kind == "symlink":
                info["link_target"] = outside_file
                info["outside_files"][outside_file] = outside_file.read_bytes()
            else:
                info["link_target"] = tmp_path / "outside-json-junction-target"
                junction_file = info["link_target"] / "outside.json"
                info["outside_files"][junction_file] = junction_file.read_bytes()
            # 保留原始字节以便未损坏基线记录（book.json 现为链接，不纳入普通文件快照）
            info["original_bytes"] = original
        except BaseException:
            book_file.write_bytes(original)
            raise
    elif case == "book_dir_link_outside":
        outside_book_dir = tmp_path / "outside-book-target"
        shutil.copytree(book_dir, outside_book_dir)
        real_book_dir = tmp_path / "real-book-dir-moved"
        book_dir.rename(real_book_dir)
        _make_dir_link(book_dir, outside_book_dir)
        info["link"] = book_dir
        info["link_target"] = outside_book_dir
        for file_path in outside_book_dir.rglob("*"):
            if file_path.is_file() and not _is_link_or_junction(file_path):
                info["outside_files"][file_path] = file_path.read_bytes()
    else:
        raise ValueError(f"未知坏书用例：{case}")

    return info


def _cleanup_corruption(
    data_dir: Path, tmp_path: Path, book_id: str, info: dict[str, Any]
) -> None:
    book_dir = data_dir / "novel" / "library" / book_id
    link = info.get("link")
    if link is not None:
        _remove_link_safely(link)
    real_moved = tmp_path / "real-book-dir-moved"
    if link == book_dir and real_moved.is_dir():
        if not os.path.lexists(book_dir):
            real_moved.rename(book_dir)


@pytest.mark.parametrize("bad_case", BAD_BOOK_CASES)
def test_remove_rule_aborts_atomically_on_corrupt_or_unsafe_book(
    tmp_path: Path, bad_case: str
) -> None:
    data_dir = tmp_path / "data"
    seeded = _seed_library(data_dir)
    rule_id = seeded["rule_target"]
    rule_keep = seeded["rule_keep"]
    b1_id = seeded["b1_id"]
    b_keep_id = seeded["b_keep_id"]
    b2_id = seeded["b2_id"]
    all_ids = (b1_id, b_keep_id, b2_id)

    # 独立字面量期望码表（不 import 生产错误码/状态常量）
    if bad_case == "book_dir_link_outside":
        expected_code = "INVALID_BOOK_ID"
        expected_http_status = 400
    else:
        expected_code = "BOOK_CORRUPT"
        expected_http_status = 500
    expected_retryable = False

    info = _corrupt_book(data_dir, tmp_path, b2_id, bad_case)
    rules_path = data_dir / "novel" / "rules.json"
    rules_bytes_before = rules_path.read_bytes()
    book_snapshots = _snapshot_book_files(data_dir, all_ids)
    assert book_snapshots[b1_id] is not None  # B1 健康且引用 rule_target

    forbidden_tokens = (str(tmp_path), "outside.json")
    if info.get("link_target") is not None:
        forbidden_tokens = (
            str(tmp_path),
            "outside.json",
            str(info["link_target"]),
        )

    try:
        # 1) API 层：精确 NovelError 类型 + 精确 code 字面量
        with pytest.raises(NovelError) as excinfo:
            NovelLibrary(data_dir).remove_rule(rule_id)
        assert excinfo.value.code == expected_code, (
            excinfo.value.code,
            excinfo.value.message,
        )

        # API 失败后零副作用铁证（尤其 B1 未被提前改写、rules.json 原封未动）
        assert rules_path.read_bytes() == rules_bytes_before
        _assert_book_files_unchanged(data_dir, book_snapshots)
        for path, content in info["outside_files"].items():
            assert path.read_bytes() == content
        link = info.get("link")
        if link is not None:
            assert _is_link_or_junction(link)
            assert link.resolve() == info["link_target"].resolve()
        _assert_rule_still_listed(data_dir, rule_id, rule_keep)

        # 2) HTTP 层：同一坏目录直接发真实请求，断言信封与零副作用
        client, app = _http_client(data_dir)
        try:
            response = client.delete(f"/api/novel/rules/{rule_id}")
            _assert_error_envelope(
                response,
                expected_status=expected_http_status,
                expected_code=expected_code,
                expected_retryable=expected_retryable,
                forbidden_tokens=forbidden_tokens,
            )
        finally:
            _close_http_client(client, app)

        assert rules_path.read_bytes() == rules_bytes_before
        _assert_book_files_unchanged(data_dir, book_snapshots)
        for path, content in info["outside_files"].items():
            assert path.read_bytes() == content
        if link is not None:
            assert _is_link_or_junction(link)
            assert link.resolve() == info["link_target"].resolve()
        _assert_rule_still_listed(data_dir, rule_id, rule_keep)
    finally:
        _cleanup_corruption(data_dir, tmp_path, b2_id, info)


def test_remove_rule_does_not_silently_skip_corrupt_unreferenced_book(
    tmp_path: Path,
) -> None:
    """场景 3 独立锚点：坏书 B2 的 rulesUsed 本就不含 rule_target 且 book.json 不可解析。

    契约锚点：docs/novel.md §4 第 80 行“绝不 continue 静默跳过留下悬空 rulesUsed 引用”。
    """
    data_dir = tmp_path / "data"
    seeded = _seed_library(data_dir)
    rule_id = seeded["rule_target"]
    rule_keep = seeded["rule_keep"]
    b1_id = seeded["b1_id"]
    b_keep_id = seeded["b_keep_id"]
    b2_id = seeded["b2_id"]

    # 前置确认：B2 原本不含 rule_target，损坏后更无法确认引用关系
    b2_file = _book_json_path(data_dir, b2_id)
    b2_file.write_bytes(b'{"broken": ')

    rules_bytes_before = (data_dir / "novel" / "rules.json").read_bytes()
    snapshots = _snapshot_book_files(data_dir, (b1_id, b_keep_id, b2_id))

    with pytest.raises(NovelError) as excinfo:
        NovelLibrary(data_dir).remove_rule(rule_id)
    assert excinfo.value.code == "BOOK_CORRUPT"

    assert (data_dir / "novel" / "rules.json").read_bytes() == rules_bytes_before
    _assert_book_files_unchanged(data_dir, snapshots)
    _assert_rule_still_listed(data_dir, rule_id, rule_keep)
