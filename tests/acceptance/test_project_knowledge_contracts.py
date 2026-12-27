"""独立黑盒验收：项目认知系统（docs/project/README.md §2–§8）。

契约锚点：
- README §2 分层结构：事实层生成物、意图层注册表、查询/编译层、保障层。
- README §3 产物与数据模型：index.json 结构/输入范围/指纹/换行归一、manifest、
  repo-map；只读敏感数据与相对路径。
- README §4 注册表格式：contracts/decisions/benchmark-cases 的字段、锚点、模式
  命中、取代关系与基准期望。
- README §5 与 §5.1：CLI 命令、退出码、overview/find/module/symbol/contract/
  decision/benchmark/impact/update 的最小 JSON 约定、context L0–L3、--output。
- README §6 更新纪律：update 重建并全量校验、失败不覆盖旧生成物、check 只读。
- README §7 校验、CI 与基准：注册表/锚点/链接/新鲜度/基准校验与错误码分类。
- README §8 已知边界：静态索引范围、不索引生成物/依赖/数据、fixture_server 边界。

测试只通过公开 CLI（`python -m tools.project_knowledge`）与落盘产物观察行为，
不 import `tools.project_knowledge` 内部实现，也不读取其源码。期望值均为按 README
独立写出的字面量或独立推导。真实仓库用例只读（check/查询/基准/context）；
`update` 仅在 tmp_path 夹具上运行；夹具通过 `--repo` 指定、从真实仓库根以
PYTHONPATH 调 CLI，查询前后对夹具做全量哈希确认只读。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
GENERATED_REL = Path("docs/project/generated")
GENERATED_NAMES = ("index.json", "repo-map.md", "manifest.json")
CLI_TIMEOUT_S = 180

REQUIRED_CONTRACT_IDS = {
    "ARCH-LAYERS",
    "ARCH-EVENTS",
    "ARCH-SSE",
    "HARNESS-INSTRUCTIONS",
    "NOVEL-PATHS",
    "NOVEL-SEARCH-CACHE",
    "NOVEL-EVAL",
    "NOVEL-API",
    "UI-APPROVAL",
    "UI-EXPORT",
    "UI-BOOKSHELF",
    "UI-CITATION",
    "STD-NUMBERS",
    "KNOWLEDGE-INDEX",
    "KNOWLEDGE-UPDATE",
}
CHECK_ERROR_CODES = {
    "registry",
    "links",
    "freshness",
    "benchmark",
    "index",
    "query",
    "usage",
}
SECRET_PATTERNS = (
    r"sk-[A-Za-z0-9_-]{20,}",
    r"AKIA[0-9A-Z]{16}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"(?i)Bearer\s+[A-Za-z0-9._-]{20,}",
    r"(?i)(?:api[_-]?key|secret|password)\s*[:=]\s*['\"]?[A-Za-z0-9_-]{16,}",
)

# 夹具中只应被指纹计数、绝不能被索引/泄漏的敏感文件标记。
FIXTURE_ENV_SECRET = "FIXTURE_ENV_SECRET_MARKER_9f3a"
FIXTURE_DATA_SECRET = "FIXTURE_DATA_SECRET_MARKER_7c21"
FIXTURE_LOG_SECRET = "FIXTURE_LOG_SECRET_MARKER_4b88"
FIXTURE_NODE_MODULES_SECRET = "FIXTURE_NODE_MODULES_SECRET_MARKER_2d67"
FIXTURE_E2E_SERVER_MARKER = "FIXTURE_E2E_SERVER_MARKER_5e90"

FIXTURE_DEMO_HEADING = "1. 演示契约"
FIXTURE_ROUTE_HEADING = "2. 另一个契约"


# ---------------------------------------------------------------------------
# CLI / JSON / 通用断言辅助
# ---------------------------------------------------------------------------


def _build_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    python_path = str(REPO_ROOT)
    if env.get("PYTHONPATH"):
        python_path = python_path + os.pathsep + env["PYTHONPATH"]
    env["PYTHONPATH"] = python_path
    return env


def _run_cli(
    *args: str,
    repo: Path | None = None,
    cwd: Path | None = None,
    timeout: int = CLI_TIMEOUT_S,
) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, "-m", "tools.project_knowledge"]
    if repo is not None:
        cmd.extend(["--repo", str(repo)])
    cmd.extend(args)
    return subprocess.run(
        cmd,
        cwd=str(cwd if cwd is not None else REPO_ROOT),
        env=_build_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _run_cli_bytes(
    *args: str,
    repo: Path | None = None,
    cwd: Path | None = None,
    timeout: int = CLI_TIMEOUT_S,
) -> subprocess.CompletedProcess[bytes]:
    cmd = [sys.executable, "-m", "tools.project_knowledge"]
    if repo is not None:
        cmd.extend(["--repo", str(repo)])
    cmd.extend(args)
    return subprocess.run(
        cmd,
        cwd=str(cwd if cwd is not None else REPO_ROOT),
        env=_build_env(),
        capture_output=True,
        timeout=timeout,
    )


def _assert_exit(
    result: subprocess.CompletedProcess[str], expected: int, *, label: str = ""
) -> None:
    if result.returncode != expected:
        prefix = f"{label}: " if label else ""
        raise AssertionError(
            f"{prefix}expected exit code {expected}, got {result.returncode}\n"
            f"cmd: {result.args}\n"
            f"stdout:\n{result.stdout}\n"
            f"stderr:\n{result.stderr}"
        )


def _stdout_json(result: subprocess.CompletedProcess[str]) -> Any:
    text = result.stdout.strip()
    assert text, f"expected JSON on stdout, got empty; stderr:\n{result.stderr}"
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise AssertionError(
            f"stdout is not pure JSON ({exc}):\n{result.stdout[:4000]}\n"
            f"stderr:\n{result.stderr[:2000]}"
        ) from exc


def _no_traceback(result: subprocess.CompletedProcess[str]) -> None:
    combined = result.stdout + "\n" + result.stderr
    assert "Traceback (most recent call last)" not in combined, combined


def _json_text(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False)


def _walk(obj: Any):
    yield obj
    if isinstance(obj, dict):
        for value in obj.values():
            yield from _walk(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _walk(item)


def _all_strings(obj: Any) -> list[str]:
    return [node for node in _walk(obj) if isinstance(node, str)]


def _assert_failure_envelope(
    data: Any, *, expected_code: str | None = None
) -> list[dict[str, str]]:
    """README §5：所有 --json 失败统一信封。"""
    assert isinstance(data, dict), f"--json failure must be an object: {type(data)!r}"
    assert data.get("schemaVersion") == 1, f"failure envelope schemaVersion: {data!r}"
    assert data.get("ok") is False, f"expected ok=false, got: {data!r}"
    errors = data.get("errors")
    assert isinstance(errors, list) and errors, f"expected non-empty errors: {data!r}"
    for err in errors:
        assert isinstance(err, dict), err
        assert isinstance(err.get("code"), str) and err["code"], err
        assert isinstance(err.get("message"), str) and err["message"].strip(), err
        assert err["code"] in CHECK_ERROR_CODES, f"undocumented error code: {err!r}"
    if expected_code is not None:
        assert any(err["code"] == expected_code for err in errors), (
            f"expected error code {expected_code!r}, got: {errors}"
        )
    return errors


def _assert_check_error_envelope(data: Any) -> list[dict[str, str]]:
    errors = _assert_failure_envelope(data)
    assert "summary" in data, f"check JSON must include summary: {sorted(data)}"
    assert "freshness" in data, f"check JSON must include freshness: {sorted(data)}"
    return errors


def _assert_freshness_shape(freshness: Any) -> None:
    assert isinstance(freshness, dict), f"freshness must be an object: {freshness!r}"
    assert isinstance(freshness.get("indexFresh"), bool), freshness
    assert isinstance(freshness.get("generatedFresh"), bool), freshness
    warnings = freshness.get("warnings")
    assert isinstance(warnings, list), freshness
    assert all(isinstance(item, str) for item in warnings), freshness


def _assert_fresh_freshness(freshness: Any) -> None:
    _assert_freshness_shape(freshness)
    assert freshness["indexFresh"] is True, freshness
    assert freshness["generatedFresh"] is True, freshness
    assert freshness["warnings"] == [], freshness


def _assert_stale_warning_text(text: str, context: str) -> None:
    lowered = text.lower()
    assert "update" in lowered or "check" in lowered, (
        f"{context}: stale warning must point to update/check: {text!r}"
    )
    stale_markers = (
        "stale",
        "out of date",
        "fresh",
        "过期",
        "过时",
        "旧",
        "不一致",
        "变化",
        "重新生成",
        "missing",
        "缺少",
        "缺失",
    )
    assert any(marker in lowered for marker in stale_markers), (
        f"{context}: warning does not signal stale/missing state: {text!r}"
    )


def _assert_top_warning(markdown: str) -> None:
    head = markdown[:1200].lower()
    assert "update" in head or "check" in head, (
        f"stale warning not at top of Markdown:\n{markdown[:1200]}"
    )
    markers = (
        "warning",
        "警告",
        "⚠",
        "过期",
        "过时",
        "stale",
        "out of date",
        "新鲜",
    )
    assert any(marker in head for marker in markers), markdown[:1200]


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _dump_json(path: Path, data: Any) -> None:
    path.write_bytes((json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def _edit_json(path: Path, mutate: Callable[[Any], None]) -> None:
    data = _load_json(path)
    mutate(data)
    _dump_json(path, data)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    assert result.returncode == 0, (
        f"git {' '.join(args)} failed ({result.returncode}):\n"
        f"{result.stdout}\n{result.stderr}"
    )
    return result


# ---------------------------------------------------------------------------
# 独立契约校验辅助（不依赖工具实现的字面规则）
# ---------------------------------------------------------------------------


def _glob_regex(pattern: str) -> re.Pattern[str]:
    """README §4：`*` 不跨 `/`，`**` 跨目录，`?` 单字符。"""
    out: list[str] = ["^"]
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "*":
            if index + 1 < len(pattern) and pattern[index + 1] == "*":
                index += 2
                if index < len(pattern) and pattern[index] == "/":
                    out.append("(?:.*/)?")
                    index += 1
                else:
                    out.append(".*")
                continue
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(char))
        index += 1
    out.append("$")
    return re.compile("".join(out))


def _match_glob(pattern: str, rel_path: str) -> bool:
    return _glob_regex(pattern).match(rel_path) is not None


_EXCLUDED_DIR_NAMES = {
    ".git",
    ".venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
}
_EXCLUDED_TOP_DIRS = {"data", "logs", ".workbuddy", ".dsh"}


def _repo_files(repo: Path) -> list[str]:
    result: list[str] = []
    for root, dirs, files in os.walk(repo):
        root_path = Path(root)
        rel_root = root_path.relative_to(repo)
        kept: list[str] = []
        for name in sorted(dirs):
            if name in _EXCLUDED_DIR_NAMES:
                continue
            if rel_root == Path(".") and name in _EXCLUDED_TOP_DIRS:
                continue
            kept.append(name)
        dirs[:] = kept
        for name in sorted(files):
            result.append((root_path / name).relative_to(repo).as_posix())
    return sorted(result)


_INPUT_GLOBS = (
    "src/bookfriend/**/*.py",
    "frontend/src/**/*.ts",
    "frontend/src/**/*.tsx",
    "tests/**/*.py",
    "frontend/tests/**/*.ts",
    "frontend/tests/**/*.tsx",
    "frontend/e2e/**/*.ts",
    "frontend/e2e/**/*.tsx",
    "frontend/e2e/**/*.py",
)
_INPUT_REGISTRIES = (
    "docs/project/contracts.json",
    "docs/project/decisions.json",
    "docs/project/benchmark-cases.json",
)


def _expected_input_files(repo: Path) -> list[str]:
    files = _repo_files(repo)
    matched = {
        rel for rel in files if any(_match_glob(glob, rel) for glob in _INPUT_GLOBS)
    }
    for rel in _INPUT_REGISTRIES:
        if (repo / rel).is_file():
            matched.add(rel)
    return sorted(matched)


def _is_test_path(rel: str) -> bool:
    if rel.startswith("tests/"):
        name = rel.rsplit("/", 1)[-1]
        return name.startswith("test_") and rel.endswith(".py")
    return rel.startswith("frontend/tests/") or rel.startswith("frontend/e2e/")


def _markdown_headings(text: str) -> list[str]:
    headings: list[str] = []
    in_fence = False
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence or not stripped.startswith("#"):
            continue
        heading = stripped.lstrip("#").strip()
        if heading:
            headings.append(heading)
    return headings


def _validate_registries(
    repo: Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """按 README §4 独立校验注册表自洽性（不复用工具 check 的结论）。"""
    contracts_doc = _load_json(repo / "docs/project/contracts.json")
    decisions_doc = _load_json(repo / "docs/project/decisions.json")
    benchmark_doc = _load_json(repo / "docs/project/benchmark-cases.json")

    repo_files = set(_repo_files(repo))
    test_files = {rel for rel in repo_files if _is_test_path(rel)}

    assert contracts_doc.get("schemaVersion") == 1, "contracts.json schemaVersion must be 1"
    contracts = contracts_doc.get("contracts")
    assert isinstance(contracts, list) and contracts, "contracts must be a non-empty list"
    contract_by_id: dict[str, dict[str, Any]] = {}
    for item in contracts:
        assert isinstance(item, dict), item
        for key in ("id", "title", "owner", "doc", "heading"):
            assert isinstance(item.get(key), str) and item[key].strip(), (
                f"contract {item.get('id')!r} missing/empty {key}"
            )
        assert re.fullmatch(r"[A-Z0-9-]+", item["id"]), f"bad contract id: {item['id']!r}"
        assert item["id"] not in contract_by_id, f"duplicate contract id: {item['id']}"
        tags = item.get("tags")
        assert isinstance(tags, list), f"contract {item['id']}: tags must be a list"
        assert all(isinstance(entry, str) and entry for entry in tags), (
            f"contract {item['id']}: tags entries must be non-empty strings"
        )
        for key in ("code", "tests"):
            value = item.get(key)
            assert isinstance(value, list) and value, (
                f"contract {item['id']}: {key} must be a non-empty list"
            )
            assert all(isinstance(entry, str) and entry for entry in value), (
                f"contract {item['id']}: {key} entries must be non-empty strings"
            )
        doc_path = repo / item["doc"]
        assert doc_path.is_file(), f"contract {item['id']}: missing doc {item['doc']}"
        headings = _markdown_headings(doc_path.read_text(encoding="utf-8"))
        assert headings.count(item["heading"]) == 1, (
            f"contract {item['id']}: heading {item['heading']!r} must match exactly one "
            f"heading in {item['doc']}; got {headings.count(item['heading'])}"
        )
        for pattern in item["code"]:
            assert any(_match_glob(pattern, rel) for rel in repo_files), (
                f"contract {item['id']}: code pattern {pattern!r} matches no file"
            )
        for pattern in item["tests"]:
            hits = [rel for rel in test_files if _match_glob(pattern, rel)]
            assert hits, (
                f"contract {item['id']}: tests pattern {pattern!r} matches no test file"
            )
        contract_by_id[item["id"]] = item

    assert decisions_doc.get("schemaVersion") == 1, "decisions.json schemaVersion must be 1"
    decisions = decisions_doc.get("decisions")
    assert isinstance(decisions, list) and decisions, "decisions must be a non-empty list"
    decision_by_id: dict[str, dict[str, Any]] = {}
    for item in decisions:
        assert isinstance(item, dict), item
        for key in ("id", "title", "status", "recordedOn", "context", "decision"):
            assert isinstance(item.get(key), str) and item[key].strip(), (
                f"decision {item.get('id')!r} missing/empty {key}"
            )
        for key in ("consequences", "contracts", "code", "tests", "tags", "supersedes"):
            value = item.get(key)
            assert isinstance(value, list), f"decision {item['id']}: {key} must be a list"
            assert all(isinstance(entry, str) and entry for entry in value), (
                f"decision {item['id']}: {key} entries must be non-empty strings"
            )
        assert item["id"] not in decision_by_id, f"duplicate decision id: {item['id']}"
        assert item["status"] in {"accepted", "superseded"}, (
            f"decision {item['id']}: bad status {item['status']!r}"
        )
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", item["recordedOn"]), (
            f"decision {item['id']}: bad recordedOn {item['recordedOn']!r}"
        )
        for contract_id in item["contracts"]:
            assert contract_id in contract_by_id, (
                f"decision {item['id']}: unknown contract {contract_id!r}"
            )
        for pattern in item["code"]:
            assert any(_match_glob(pattern, rel) for rel in repo_files), (
                f"decision {item['id']}: code pattern {pattern!r} matches no file"
            )
        for pattern in item["tests"]:
            hits = [rel for rel in test_files if _match_glob(pattern, rel)]
            assert hits, (
                f"decision {item['id']}: tests pattern {pattern!r} matches no test file"
            )
        decision_by_id[item["id"]] = item

    for item in decisions:
        superseded_by = item.get("supersededBy")
        if item["status"] == "accepted":
            assert superseded_by is None, (
                f"accepted decision {item['id']} must have supersededBy=null"
            )
        else:
            assert isinstance(superseded_by, str) and superseded_by in decision_by_id, (
                f"superseded decision {item['id']} must point to an existing supersededBy"
            )
            assert item["id"] in decision_by_id[superseded_by]["supersedes"], (
                f"{superseded_by}.supersedes must reference {item['id']} (reciprocal)"
            )
        for target in item["supersedes"]:
            assert target in decision_by_id, (
                f"decision {item['id']}: supersedes unknown id {target!r}"
            )
            assert decision_by_id[target]["supersededBy"] == item["id"], (
                f"decision {item['id']} supersedes {target} but {target}.supersededBy is "
                f"{decision_by_id[target].get('supersededBy')!r}"
            )
    for start in decision_by_id:
        seen: set[str] = set()
        cursor: str | None = start
        while cursor is not None:
            assert cursor not in seen, f"decision supersession cycle via {cursor}"
            seen.add(cursor)
            cursor = decision_by_id[cursor].get("supersededBy")

    assert benchmark_doc.get("schemaVersion") == 1, "benchmark-cases.json schemaVersion must be 1"
    benchmark = benchmark_doc.get("cases")
    assert isinstance(benchmark, list) and benchmark, "benchmark cases must be non-empty"
    benchmark_ids: set[str] = set()
    for case in benchmark:
        assert isinstance(case, dict), case
        assert isinstance(case.get("id"), str) and case["id"].strip(), case
        assert case["id"] not in benchmark_ids, f"duplicate benchmark id: {case['id']}"
        benchmark_ids.add(case["id"])
        assert isinstance(case.get("task"), str) and case["task"].strip(), case
        expect = case.get("expect")
        assert isinstance(expect, dict), f"{case['id']}: expect must be an object"
        for key in ("contracts", "decisions", "files", "tests"):
            value = expect.get(key)
            assert isinstance(value, list), f"{case['id']}: expect.{key} must be a list"
            assert all(isinstance(entry, str) and entry for entry in value), (
                f"{case['id']}: expect.{key} entries must be non-empty strings"
            )
        assert any(expect[key] for key in ("contracts", "decisions", "files", "tests")), (
            f"{case['id']}: expect must not be completely empty"
        )
        for contract_id in expect["contracts"]:
            assert contract_id in contract_by_id, (
                f"benchmark {case['id']}: unknown contract {contract_id!r}"
            )
        for decision_id in expect["decisions"]:
            assert decision_id in decision_by_id, (
                f"benchmark {case['id']}: unknown decision {decision_id!r}"
            )
        for path in expect["files"]:
            assert path in repo_files, (
                f"benchmark {case['id']}: expected file does not exist: {path!r}"
            )
        for path in expect["tests"]:
            assert path in test_files, (
                f"benchmark {case['id']}: expected test file does not exist: {path!r}"
            )

    return contracts, decisions, benchmark


# ---------------------------------------------------------------------------
# 最小 fixture 仓库（tmp_path；仅 fixture 才 update）
# ---------------------------------------------------------------------------


def _fixture_contracts() -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "contracts": [
            {
                "id": "DEMO-CORE",
                "title": "演示核心契约",
                "owner": "演示",
                "doc": "docs/demo.md",
                "heading": FIXTURE_DEMO_HEADING,
                "tags": [
                    "core",
                    "demo",
                    "engine",
                    "render",
                    "演示",
                    "引擎",
                    "渲染",
                    "标签",
                ],
                "code": [
                    "src/bookfriend/demo/core.py",
                    "src/bookfriend/demo/util.py",
                ],
                "tests": ["tests/test_demo_core.py"],
            },
            {
                "id": "DEMO-ROUTE",
                "title": "演示路由契约",
                "owner": "演示",
                "doc": "docs/demo.md",
                "heading": FIXTURE_ROUTE_HEADING,
                "tags": [
                    "demo",
                    "route",
                    "http",
                    "api",
                    "演示",
                    "路由",
                    "接口",
                ],
                "code": ["src/bookfriend/demo/app.py"],
                "tests": ["tests/acceptance/test_demo_flow.py"],
            },
        ],
    }


def _fixture_decisions() -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "decisions": [
            {
                "id": "DEC-DEMO-001",
                "title": "演示引擎统一通过 util.render 渲染标签",
                "status": "accepted",
                "recordedOn": "2026-12-27",
                "context": "补录：项目认知系统验收夹具的演示决策。",
                "decision": "引擎渲染统一调用 util.render，不直接拼接字符串。",
                "consequences": ["渲染行为集中在一处"],
                "contracts": ["DEMO-CORE"],
                "code": ["src/bookfriend/demo/core.py"],
                "tests": ["tests/test_demo_core.py"],
                "tags": ["demo", "engine", "render", "演示", "引擎", "渲染"],
                "supersedes": [],
                "supersededBy": None,
            },
            {
                "id": "DEC-DEMO-002",
                "title": "演示路由使用 FastAPI 风格装饰器声明",
                "status": "accepted",
                "recordedOn": "2026-12-27",
                "context": "补录：项目认知系统验收夹具的演示决策。",
                "decision": "路由以 @app.get / @app.post 装饰器声明，扫描器据此提取。",
                "consequences": ["路由清单可静态提取"],
                "contracts": ["DEMO-ROUTE"],
                "code": ["src/bookfriend/demo/app.py"],
                "tests": ["tests/acceptance/test_demo_flow.py"],
                "tags": ["demo", "route", "http", "api", "演示", "路由", "接口"],
                "supersedes": [],
                "supersededBy": None,
            },
        ],
    }


def _fixture_benchmark() -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "cases": [
            {
                "id": "BENCH-DEMO-ENGINE",
                "task": "修复演示引擎渲染标签 core render 的问题",
                "expect": {
                    "contracts": ["DEMO-CORE"],
                    "decisions": ["DEC-DEMO-001"],
                    "files": ["src/bookfriend/demo/core.py"],
                    "tests": ["tests/test_demo_core.py"],
                },
            },
            {
                "id": "BENCH-DEMO-ROUTE",
                "task": "检查演示 HTTP 路由接口 route 声明",
                "expect": {
                    "contracts": ["DEMO-ROUTE"],
                    "decisions": ["DEC-DEMO-002"],
                    "files": ["src/bookfriend/demo/app.py"],
                    "tests": ["tests/acceptance/test_demo_flow.py"],
                },
            },
        ],
    }


def _fixture_files() -> dict[str, str]:
    contracts_json = json.dumps(_fixture_contracts(), ensure_ascii=False, indent=2) + "\n"
    decisions_json = json.dumps(_fixture_decisions(), ensure_ascii=False, indent=2) + "\n"
    benchmark_json = json.dumps(_fixture_benchmark(), ensure_ascii=False, indent=2) + "\n"
    return {
        ".gitignore": "\n".join(
            [
                ".env",
                "data/",
                "logs/",
                "__pycache__/",
                "*.pyc",
                "frontend/node_modules/",
                "",
            ]
        ),
        ".env": (
            f"DEMO_API_KEY=sk-fixture-{FIXTURE_ENV_SECRET}\n"
            f"DEMO_SECOND_SECRET={FIXTURE_ENV_SECRET}\n"
        ),
        "data/secret.txt": FIXTURE_DATA_SECRET + "\n",
        "logs/app.log": FIXTURE_LOG_SECRET + "\n",
        "frontend/node_modules/sample/index.ts": (
            f'export const secret = "{FIXTURE_NODE_MODULES_SECRET}";\n'
        ),
        "frontend/e2e/fixture_server.py": (
            f'def fixture_hook():\n    return "{FIXTURE_E2E_SERVER_MARKER}"\n'
        ),
        "src/bookfriend/demo/util.py": (
            "def render(value):\n"
            '    return "[" + value + "]"\n'
            "\n"
            "\n"
            "def render_label(value):\n"
            '    return "label:" + value\n'
        ),
        "src/bookfriend/extra/util.py": (
            "def render(value):\n"
            '    return "<" + value + ">"\n'
        ),
        "src/bookfriend/demo/core.py": (
            "from . import util\n"
            "from .util import render\n"
            "\n"
            "\n"
            "class Engine:\n"
            "    def run(self):\n"
            '        return util.render("engine")\n'
            "\n"
            "    def stop(self):\n"
            "        return None\n"
            "\n"
            "\n"
            "def helper():\n"
            '    return render("helper")\n'
            "\n"
            "\n"
            "def build_engine():\n"
            "    return Engine()\n"
        ),
        "src/bookfriend/demo/service.py": (
            "from .core import Engine, helper\n"
            "\n"
            "\n"
            "def run_service():\n"
            "    engine = Engine()\n"
            "    return engine.run() + helper()\n"
        ),
        "src/bookfriend/demo/tools.py": (
            "class ToolDefinition:\n"
            '    def __init__(self, name, description=""):\n'
            "        self.name = name\n"
            "        self.description = description\n"
        ),
        "src/bookfriend/demo/app.py": (
            "from fastapi import FastAPI\n"
            "\n"
            "from .core import helper\n"
            "from .service import run_service\n"
            "from .tools import ToolDefinition\n"
            "\n"
            "app = FastAPI()\n"
            'DEMO_TOOL = ToolDefinition(name="demo_search", description="search demo")\n'
            "\n"
            "\n"
            '@app.get("/api/demo")\n'
            "def demo_route():\n"
            "    return helper()\n"
            "\n"
            "\n"
            '@app.post("/api/demo/items")\n'
            "def demo_item_route():\n"
            "    return run_service()\n"
        ),
        "src/bookfriend/demo/kinds.py": (
            'BASE_SOURCE_KINDS = {"human", "system"}\n'
            'EXTRA_SOURCE_KINDS = frozenset({"tool-jobs", "time-context"})\n'
            "INTERNAL_USER_SOURCE_KINDS = BASE_SOURCE_KINDS | EXTRA_SOURCE_KINDS\n"
        ),
        "tests/test_demo_core.py": (
            "from bookfriend.demo.core import Engine, build_engine, helper\n"
            "from bookfriend.demo.util import render, render_label\n"
            "\n"
            "\n"
            "def test_engine_run_returns_rendered_value():\n"
            '    assert Engine().run() == "[engine]"\n'
            "\n"
            "\n"
            "def test_helper_and_build_engine_exist():\n"
            '    assert helper() == "[helper]"\n'
            "    assert isinstance(build_engine(), Engine)\n"
            "\n"
            "\n"
            "def test_render_label_prefix():\n"
            '    assert render_label("x") == "label:x"\n'
        ),
        "tests/acceptance/test_demo_flow.py": (
            "from bookfriend.demo.app import demo_route\n"
            "from bookfriend.demo.service import run_service\n"
            "\n"
            "\n"
            "def test_demo_route_returns_helper_value():\n"
            '    assert demo_route() == "[helper]"\n'
            "\n"
            "\n"
            "def test_run_service_combines_engine_and_helper():\n"
            '    assert run_service() == "[engine][helper]"\n'
        ),
        "frontend/src/util.ts": (
            "export function renderLabel(value: string): string {\n"
            '  return "[" + value + "]";\n'
            "}\n"
        ),
        "frontend/src/features/Panel.tsx": (
            'import { renderLabel } from "../util";\n'
            "\n"
            "export interface PanelProps {\n"
            "  label: string;\n"
            "}\n"
            "\n"
            "export function Panel({ label }: PanelProps) {\n"
            "  return <section data-label={label}>{renderLabel(label)}</section>;\n"
            "}\n"
        ),
        "frontend/src/App.tsx": (
            'import { Panel } from "@/features/Panel";\n'
            'import { renderLabel } from "./util";\n'
            "\n"
            "export function App() {\n"
            '  return <Panel label={renderLabel("demo")} />;\n'
            "}\n"
        ),
        "frontend/tests/App.test.tsx": (
            'import { App } from "@/App";\n'
            "\n"
            'it("renders the demo app", () => {\n'
            "  expect(App).toBeTruthy();\n"
            "});\n"
        ),
        "frontend/e2e/demo.spec.ts": (
            'import { test } from "@playwright/test";\n'
            "\n"
            'test("demo flow opens the panel", async () => {\n'
            "  // fixture only: static index, not executed\n"
            "});\n"
        ),
        "docs/demo.md": (
            "# 演示文档\n"
            "\n"
            "本文件是项目认知系统最小验收夹具的说明文档。\n"
            "\n"
            f"## {FIXTURE_DEMO_HEADING}\n"
            "\n"
            "引擎通过 `util.render` 渲染标签，核心模块 `core.py` 负责编排。\n"
            "\n"
            "[指南](guide.md)\n"
            "[指南锚点](guide.md#指南)\n"
            "[页内锚点](#1-演示契约)\n"
            "[外部链接](https://example.com/demo-missing)\n"
            "\n"
            "行内代码示例：`[不应检查](missing-inline.md)`\n"
            "\n"
            "```markdown\n"
            "[不应检查](missing-fenced.md)\n"
            "```\n"
            "\n"
            f"## {FIXTURE_ROUTE_HEADING}\n"
            "\n"
            "路由 `/api/demo` 与 `/api/demo/items` 以及工具 `demo_search` 由 `app.py` 暴露。\n"
        ),
        "docs/guide.md": (
            "# 指南\n"
            "\n"
            "返回 [演示文档](demo.md)。\n"
        ),
        "docs/project/contracts.json": contracts_json,
        "docs/project/decisions.json": decisions_json,
        "docs/project/benchmark-cases.json": benchmark_json,
    }


def _make_fixture(
    root: Path,
    *,
    git: bool = False,
    update: bool = True,
) -> Path:
    repo = root / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    for rel, content in _fixture_files().items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))
    if update:
        result = _run_cli("update", "--json", repo=repo)
        _assert_exit(result, 0, label="fixture initial update")
        payload = _stdout_json(result)
        assert payload["ok"] is True, payload
    if git:
        _git(repo, "init", "-q")
        _git(repo, "config", "user.email", "fixture@example.invalid")
        _git(repo, "config", "user.name", "Fixture Bot")
        _git(repo, "config", "core.autocrlf", "false")
        _git(repo, "config", "core.safecrlf", "false")
        _git(repo, "config", "commit.gpgsign", "false")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "fixture baseline")
        status = _git(repo, "status", "--porcelain")
        assert status.stdout.strip() == "", f"fixture git baseline is dirty: {status.stdout!r}"
    return repo


def _snapshot_tree(repo: Path) -> dict[str, str]:
    snapshot: dict[str, str] = {}
    for path in sorted(repo.rglob("*")):
        if path.is_file():
            rel = path.relative_to(repo).as_posix()
            snapshot[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return snapshot


def _index_paths(index: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    for module in index.get("modules", []):
        paths.append(module.get("path"))
    for symbol in index.get("symbols", []):
        paths.append(symbol.get("path"))
    for route in index.get("routes", []):
        paths.append(route.get("file"))
    for tool in index.get("tools", []):
        paths.append(tool.get("file"))
    for kind in index.get("sourceKinds", []):
        paths.append(kind.get("path"))
    for test in index.get("tests", []):
        paths.append(test.get("path"))
    for target in index.get("testTargets", []):
        paths.append(target.get("test"))
    return paths


def _assert_manifest_hashes(manifest: Any, generated_dir: Path) -> None:
    hexes = {s for s in _all_strings(manifest) if re.fullmatch(r"[0-9a-f]{64}", s)}
    for name in ("index.json", "repo-map.md"):
        digest = hashlib.sha256((generated_dir / name).read_bytes()).hexdigest()
        assert digest in hexes, f"manifest.json must contain SHA-256 of {name}"


def _non_test_paths(index: dict[str, Any]) -> None:
    """README §3/§8：索引只覆盖源码/测试，不包含敏感/生成物/依赖路径。"""
    for rel in _index_paths(index):
        assert isinstance(rel, str) and rel, f"index path must be non-empty string: {rel!r}"
        assert "\\" not in rel, f"index path must be POSIX relative: {rel!r}"
        assert not re.match(r"^[A-Za-z]:", rel), f"index path must be relative: {rel!r}"
        assert not rel.startswith(("/", "./", "../")), f"index path must be relative: {rel!r}"
        for forbidden in (
            ".env",
            "data/",
            "logs/",
            "node_modules/",
            "src/bookfriend/local/web/",
            "docs/project/generated/",
        ):
            assert not rel.startswith(forbidden), f"index path is sensitive/forbidden: {rel!r}"
        assert rel.startswith(
            (
                "src/bookfriend/",
                "frontend/src/",
                "tests/",
                "frontend/tests/",
                "frontend/e2e/",
            )
        ), f"unexpected index path: {rel!r}"
    for module in index["modules"]:
        assert module["path"].startswith(("src/bookfriend/", "frontend/src/")), module
        assert "local/web/" not in module["path"], f"build artifact indexed: {module}"
        assert not module["path"].endswith("fixture_server.py"), (
            f"e2e fixture server must not be indexed as module: {module}"
        )
    for test in index["tests"]:
        path = test["path"]
        assert path.startswith(("tests/", "frontend/tests/", "frontend/e2e/")), test
        if path.startswith("tests/"):
            assert test["language"] == "python", test
            assert test["kind"] in {"unit", "acceptance"}, test
        elif path.startswith("frontend/tests/"):
            assert test["language"] == "typescript", test
            assert test["kind"] == "unit", test
        else:
            # frontend/e2e/** 包括 .spec.ts 与 fixture_server.py（README §8：
            # 后者作为测试文件存在于测试清单，不进入模块符号）。
            expected_language = "python" if path.endswith(".py") else "typescript"
            assert test["language"] == expected_language, test
            assert test["kind"] == "e2e", test


# ---------------------------------------------------------------------------
# E. CLI 基础行为（--help / 用法错误 / --repo 全局位置）
# ---------------------------------------------------------------------------


def test_cli_help_lists_documented_commands_and_options() -> None:
    result = _run_cli("--help")
    _assert_exit(result, 0, label="--help")
    _no_traceback(result)
    output = result.stdout.lower()
    for command in (
        "update",
        "check",
        "overview",
        "find",
        "module",
        "symbol",
        "impact",
        "contract",
        "decision",
        "context",
        "benchmark",
    ):
        assert command in output, f"--help must list command {command!r}:\n{result.stdout}"
    assert "--repo" in result.stdout
    context_help = _run_cli("context", "--help")
    _assert_exit(context_help, 0, label="context --help")
    for option in ("--task", "--file", "--contract", "--json", "--output"):
        assert option in context_help.stdout, (
            f"context --help must list {option}:\n{context_help.stdout}"
        )


@pytest.mark.parametrize(
    "args",
    [
        ("module",),
        ("symbol",),
        ("contract",),
        ("decision",),
        ("find",),
        ("context",),
        ("impact",),
        ("--repo",),
    ],
)
def test_cli_missing_required_arguments_exit_2(
    args: tuple[str, ...], tmp_path: Path
) -> None:
    result = _run_cli(*args, cwd=tmp_path)
    _assert_exit(result, 2, label=f"missing args {args}")
    _no_traceback(result)
    assert (result.stdout + result.stderr).strip(), "usage error must explain the problem"


@pytest.mark.parametrize(
    "args",
    [
        ("no-such-command",),
        ("overview", "--no-such-option"),
        ("find", "DEMO", "--kind", "not-a-kind"),
    ],
)
def test_cli_invalid_usage_exits_2(args: tuple[str, ...], tmp_path: Path) -> None:
    result = _run_cli(*args, cwd=tmp_path)
    _assert_exit(result, 2, label=f"invalid usage {args}")
    _no_traceback(result)


def test_cli_repo_option_before_subcommand_works_from_any_cwd(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path / "fixture")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    result = _run_cli("overview", "--json", repo=repo, cwd=elsewhere)
    _assert_exit(result, 0, label="--repo before subcommand")
    data = _stdout_json(result)
    assert data["stats"]["modules"] == 10, data["stats"]
    contract = _run_cli("contract", "DEMO-CORE", "--json", repo=repo, cwd=elsewhere)
    _assert_exit(contract, 0)
    assert _stdout_json(contract)["contract"]["id"] == "DEMO-CORE"
    # 证明 --repo 指向夹具而非真实仓库（真实仓库没有 DEMO-CORE）。
    missing = _run_cli("contract", "DEMO-CORE", "--json", cwd=elsewhere)
    _assert_exit(missing, 1, label="default repo is the real repository")


def test_cli_exit_code_semantics_zero_one_two(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    _assert_exit(_run_cli("check", "--json", repo=repo), 0, label="success=0")
    _assert_exit(
        _run_cli("contract", "NO-SUCH-CONTRACT", "--json", repo=repo),
        1,
        label="query failure=1",
    )
    _assert_exit(_run_cli("module", repo=repo), 2, label="usage failure=2")


# ---------------------------------------------------------------------------
# A. 真实仓库只读验收
# ---------------------------------------------------------------------------


def test_real_repo_check_passes_and_generated_artifacts_are_fresh() -> None:
    generated_dir = REPO_ROOT / GENERATED_REL
    for name in GENERATED_NAMES:
        assert (generated_dir / name).is_file(), (
            f"missing generated artifact: {GENERATED_REL / name}"
        )

    human = _run_cli("check")
    _assert_exit(human, 0, label="real repo check")
    _no_traceback(human)
    assert human.stdout.strip(), "human check output must not be empty"

    result = _run_cli("check", "--json")
    _assert_exit(result, 0, label="real repo check --json")
    data = _stdout_json(result)
    assert data["ok"] is True, data
    assert data["errors"] == [], data["errors"]
    assert isinstance(data["summary"], dict), data.get("summary")
    _assert_freshness_shape(data["freshness"])
    assert data["freshness"]["indexFresh"] is True, data["freshness"]
    assert data["freshness"]["generatedFresh"] is True, data["freshness"]
    assert isinstance(data["freshness"]["warnings"], list)

    index = _load_json(generated_dir / "index.json")
    manifest = _load_json(generated_dir / "manifest.json")
    assert index["schemaVersion"] == 1
    assert index["generator"] == {"name": "project-knowledge", "version": 1}
    fingerprint = index["sourceFingerprint"]
    assert re.fullmatch(r"[0-9a-f]{64}", fingerprint), fingerprint
    assert manifest["sourceFingerprint"] == fingerprint
    _assert_manifest_hashes(manifest, generated_dir)
    assert isinstance(index["inputs"]["count"], int)
    assert not isinstance(index["inputs"]["count"], bool)
    assert index["inputs"]["count"] == len(_expected_input_files(REPO_ROOT))


def test_real_repo_index_stats_and_model_are_internally_consistent() -> None:
    index = _load_json(REPO_ROOT / GENERATED_REL / "index.json")
    stats = index["stats"]
    modules = index["modules"]
    symbols = index["symbols"]
    calls = index["calls"]
    routes = index["routes"]
    tools = index["tools"]
    tests = index["tests"]
    contracts, decisions, benchmark = _validate_registries(REPO_ROOT)

    expected_stats_keys = {
        "pythonModules",
        "frontendModules",
        "modules",
        "symbols",
        "calls",
        "routes",
        "tools",
        "tests",
        "testCases",
        "contracts",
        "decisions",
        "benchmarkCases",
    }
    assert set(stats) >= expected_stats_keys, expected_stats_keys - set(stats)
    assert stats["modules"] == len(modules)
    assert stats["pythonModules"] == sum(1 for m in modules if m["language"] == "python")
    assert stats["frontendModules"] == sum(
        1 for m in modules if m["language"] == "typescript"
    )
    assert stats["pythonModules"] + stats["frontendModules"] == stats["modules"]
    assert stats["symbols"] == len(symbols)
    assert stats["calls"] == len(calls)
    assert stats["routes"] == len(routes)
    assert stats["tools"] == len(tools)
    assert stats["tests"] == len(tests)
    assert stats["testCases"] == sum(len(t["cases"]) for t in tests)
    assert stats["contracts"] == len(contracts)
    assert stats["decisions"] == len(decisions)
    assert stats["benchmarkCases"] == len(benchmark)


def test_real_repo_registries_have_required_ids_and_consistent_references() -> None:
    contracts, decisions, benchmark = _validate_registries(REPO_ROOT)
    contract_ids = {item["id"] for item in contracts}
    assert REQUIRED_CONTRACT_IDS <= contract_ids, REQUIRED_CONTRACT_IDS - contract_ids
    assert len(decisions) >= 9, f"expected >= 9 decisions, got {len(decisions)}"
    assert len(benchmark) >= 7, f"expected >= 7 benchmark cases, got {len(benchmark)}"
    assert any("core" in item["tags"] for item in contracts), (
        "at least one contract must be tagged core for L0"
    )


def test_real_repo_index_extracts_routes_tools_and_source_kinds() -> None:
    index = _load_json(REPO_ROOT / GENERATED_REL / "index.json")

    routes = {(r["method"], r["path"]): r for r in index["routes"]}
    health = routes.get(("GET", "/api/health"))
    assert health is not None, f"missing GET /api/health route: {sorted(routes)}"
    assert health["handler"] == "health", health
    assert health["file"] == "src/bookfriend/local/server.py", health
    assert isinstance(health["line"], int) and health["line"] > 0, health

    messages = routes.get(("GET", "/api/sessions/{session_id}/messages"))
    assert messages is not None, f"missing messages route: {sorted(routes)}"
    assert messages["handler"] == "get_session_messages", messages
    assert messages["file"] == "src/bookfriend/local/server.py", messages
    assert isinstance(messages["line"], int) and messages["line"] > 0, messages

    tools_by_name = {tool["name"]: tool for tool in index["tools"]}
    for name in ("list_books", "list_chapters", "read_chapter", "search_text"):
        assert name in tools_by_name, f"missing tool {name!r}: {sorted(tools_by_name)}"
        tool = tools_by_name[name]
        assert tool["module"] == "bookfriend.novel_app.domain", tool
        assert tool["file"] == "src/bookfriend/novel_app/domain.py", tool
        assert isinstance(tool["line"], int) and tool["line"] > 0, tool

    kinds_by_constant = {item["constant"]: item for item in index["sourceKinds"]}
    for constant in ("CONTEXT_SOURCE_KINDS", "INTERNAL_USER_SOURCE_KINDS"):
        assert constant in kinds_by_constant, (
            f"missing source kind constant {constant!r}: {sorted(kinds_by_constant)}"
        )
    context_kinds = {
        "runtime-context",
        "compact-checkpoint",
        "system-prompt",
        "agent-instructions",
        "time-context",
        "session-reference",
    }
    internal_kinds = context_kinds | {
        "agent-message",
        "subagent-settled",
        "tool-jobs",
    }
    internal = kinds_by_constant["INTERNAL_USER_SOURCE_KINDS"]
    assert internal["module"] == "bookfriend.harness.session.events", internal
    assert internal["path"] == "src/bookfriend/harness/session/events.py", internal
    assert isinstance(internal["line"], int) and internal["line"] > 0, internal
    assert len(internal["values"]) == 9, internal
    assert set(internal["values"]) == internal_kinds, internal
    assert "tool-jobs" in internal["values"], internal
    context = kinds_by_constant["CONTEXT_SOURCE_KINDS"]
    assert context["module"] == "bookfriend.harness.session.events", context
    assert len(context["values"]) == 6, context
    assert set(context["values"]) == context_kinds, context


def test_real_repo_index_extracts_imports_test_mappings_and_symbols() -> None:
    index = _load_json(REPO_ROOT / GENERATED_REL / "index.json")
    modules = {m["id"]: m for m in index["modules"]}

    server = modules.get("py:bookfriend.local.server")
    assert server is not None, "missing Python module py:bookfriend.local.server"
    assert server["language"] == "python"
    assert server["path"] == "src/bookfriend/local/server.py"
    assert "py:bookfriend.local.runtime" in server["imports"], server["imports"]

    app_module = modules.get("ts:frontend/src/App.tsx")
    assert app_module is not None, "missing TS module ts:frontend/src/App.tsx"
    assert app_module["language"] == "typescript"
    assert app_module["path"] == "frontend/src/App.tsx"
    assert "ts:frontend/src/features/novel/NovelApp.tsx" in app_module["imports"], (
        app_module["imports"]
    )

    target_pairs = {(t["test"], t["module"]) for t in index["testTargets"]}
    assert ("tests/test_local_http_sse.py", "py:bookfriend.local.server") in target_pairs, (
        "tests/test_local_http_sse.py must map to py:bookfriend.local.server"
    )
    assert (
        "frontend/tests/features/ThreadConnection.test.tsx",
        "ts:frontend/src/api/client.ts",
    ) in target_pairs, (
        "ThreadConnection.test.tsx must map to ts:frontend/src/api/client.ts"
    )

    tests_by_path = {t["path"]: t for t in index["tests"]}
    sse_test = tests_by_path.get("tests/test_local_http_sse.py")
    assert sse_test is not None, "missing tests/test_local_http_sse.py in tests"
    assert sse_test["language"] == "python"
    assert sse_test["kind"] == "unit"
    assert {
        "test_real_sse_streams_snapshot_seq_and_reconnect",
        "test_real_sse_overflow_emits_canonical_frame",
        "test_web_approval_allow_once_duplicate_and_cancel_cleanup",
    } <= set(sse_test["cases"]), sse_test["cases"]

    thread_connection = tests_by_path.get(
        "frontend/tests/features/ThreadConnection.test.tsx"
    )
    assert thread_connection is not None, "missing ThreadConnection.test.tsx in tests"
    assert thread_connection["language"] == "typescript"
    assert thread_connection["kind"] == "unit"
    assert any("SSE_OVERFLOW" in case for case in thread_connection["cases"]), (
        thread_connection["cases"]
    )

    integrity = tests_by_path.get("frontend/e2e/integrity.spec.ts")
    assert integrity is not None, "missing frontend/e2e/integrity.spec.ts in tests"
    assert integrity["language"] == "typescript"
    assert integrity["kind"] == "e2e"
    assert integrity["cases"], "e2e spec cases must be extracted"

    def find_symbol(module_id: str, qualified: str) -> dict[str, Any]:
        hits = [
            s
            for s in index["symbols"]
            if s["module"] == module_id
            and (s.get("qualified") == qualified or s.get("name") == qualified)
        ]
        assert len(hits) == 1, (
            f"expected one symbol {module_id}::{qualified}, got {len(hits)}: {hits}"
        )
        return hits[0]

    submit = find_symbol("py:bookfriend.local.runtime", "LocalRuntime.submit")
    assert submit["kind"] == "method", submit
    assert submit["path"] == "src/bookfriend/local/runtime.py", submit
    assert submit["id"] == "py:bookfriend.local.runtime:LocalRuntime.submit", submit
    assert isinstance(submit["line"], int) and submit["line"] > 0, submit
    assert isinstance(submit["endLine"], int) and submit["endLine"] >= submit["line"], submit

    novel_search = find_symbol("py:bookfriend.novel.service", "NovelLibrary.search")
    assert novel_search["kind"] == "method", novel_search
    assert novel_search["path"] == "src/bookfriend/novel/service.py", novel_search
    assert novel_search["id"] == "py:bookfriend.novel.service:NovelLibrary.search", novel_search

    app_symbol = find_symbol("ts:frontend/src/App.tsx", "App")
    assert app_symbol["name"] == "App", app_symbol
    assert app_symbol["kind"] == "function", app_symbol
    assert app_symbol["path"] == "frontend/src/App.tsx", app_symbol
    assert isinstance(app_symbol["line"], int) and app_symbol["line"] > 0, app_symbol
    assert isinstance(app_symbol["endLine"], int) and app_symbol["endLine"] >= app_symbol["line"]

    use_thread = find_symbol("ts:frontend/src/features/thread/useThread.ts", "useThread")
    assert use_thread["name"] == "useThread", use_thread
    assert use_thread["kind"] == "function", use_thread
    assert use_thread["path"] == "frontend/src/features/thread/useThread.ts", use_thread


def test_real_repo_overview_json_matches_index_stats() -> None:
    index = _load_json(REPO_ROOT / GENERATED_REL / "index.json")
    result = _run_cli("overview", "--json")
    _assert_exit(result, 0, label="real repo overview --json")
    data = _stdout_json(result)
    assert data["schemaVersion"] == 1
    assert data["stats"] == index["stats"], {
        key: (data["stats"].get(key), index["stats"].get(key))
        for key in index["stats"]
        if data["stats"].get(key) != index["stats"].get(key)
    }
    _assert_freshness_shape(data["freshness"])
    assert isinstance(data["warnings"], list)

    human = _run_cli("overview")
    _assert_exit(human, 0, label="real repo overview")
    _no_traceback(human)
    assert human.stdout.strip(), "human overview output must not be empty"


def test_real_repo_generated_artifacts_are_relative_and_secret_free() -> None:
    index = _load_json(REPO_ROOT / GENERATED_REL / "index.json")
    _non_test_paths(index)
    for name in GENERATED_NAMES:
        path = REPO_ROOT / GENERATED_REL / name
        text = path.read_text(encoding="utf-8")
        assert "\r\n" not in text, f"{name} must use LF line endings"
        assert str(REPO_ROOT) not in text, f"{name} leaks absolute repo path"
        assert REPO_ROOT.as_posix() not in text, f"{name} leaks absolute repo path"
        for pattern in SECRET_PATTERNS:
            assert not re.search(pattern, text), (
                f"{name} contains secret-like pattern {pattern!r}"
            )


def test_real_repo_repo_map_is_a_readable_project_map() -> None:
    text = (REPO_ROOT / GENERATED_REL / "repo-map.md").read_text(encoding="utf-8")
    assert text.strip(), "repo-map.md must not be empty"
    for contract_id in ("ARCH-LAYERS", "KNOWLEDGE-INDEX", "KNOWLEDGE-UPDATE"):
        assert contract_id in text, f"repo-map.md must index contract {contract_id}"
    assert "DEC-001" in text or "DEC-008" in text, "repo-map.md must index decisions"
    assert (
        "/api/health" in text
        or "py:bookfriend.local.server" in text
        or "src/bookfriend/local/server.py" in text
    ), "repo-map.md must expose entry points"
    assert "update" in text and "check" in text, "repo-map.md must document update protocol"


def test_real_repo_benchmark_all_cases_pass() -> None:
    benchmark_doc = _load_json(REPO_ROOT / "docs/project/benchmark-cases.json")
    expected_ids = [case["id"] for case in benchmark_doc["cases"]]
    result = _run_cli("benchmark", "--json")
    _assert_exit(result, 0, label="real repo benchmark --json")
    _no_traceback(result)
    data = _stdout_json(result)
    assert data["schemaVersion"] == 1
    assert data["ok"] is True, data
    assert data["total"] == len(expected_ids)
    assert data["passed"] == len(expected_ids)
    cases = data["cases"]
    assert {case["id"] for case in cases} == set(expected_ids)
    assert len(cases) == len(expected_ids)
    for case in cases:
        assert case["passed"] is True, case
        assert case["missing"] == {
            "contracts": [],
            "decisions": [],
            "files": [],
            "tests": [],
        }, case


def test_real_repo_benchmark_expectations_are_recalled_by_context() -> None:
    benchmark_doc = _load_json(REPO_ROOT / "docs/project/benchmark-cases.json")
    cases = benchmark_doc["cases"]

    def task_text(case: dict[str, Any]) -> str:
        return (case["id"] + " " + case["task"]).lower()

    def contract_ids(case: dict[str, Any]) -> list[str]:
        return case["expect"]["contracts"]

    selectors: dict[str, Callable[[dict[str, Any]], bool]] = {
        "eval": lambda c: (
            "NOVEL-EVAL" in contract_ids(c)
            or "run_case" in task_text(c)
            or "eval" in task_text(c)
        ),
        "junction": lambda c: (
            "NOVEL-PATHS" in contract_ids(c)
            or any(token in task_text(c) for token in ("junction", "越界", "路径", "path"))
        ),
        "sse": lambda c: (
            any(cid in {"ARCH-SSE", "UI-SSE"} for cid in contract_ids(c))
            or "sse" in task_text(c)
        ),
        "approval": lambda c: (
            "UI-APPROVAL" in contract_ids(c)
            or any(token in task_text(c) for token in ("approval", "审批", "拒绝"))
        ),
        "knowledge": lambda c: (
            any(cid.startswith("KNOWLEDGE-") for cid in contract_ids(c))
            or any(
                token in task_text(c)
                for token in ("knowledge", "项目认知", "知识", "认知", "索引", "repo-map", "更新纪律")
            )
        ),
    }

    cache: dict[str, dict[str, Any]] = {}

    def context_for(task: str) -> dict[str, Any]:
        if task not in cache:
            result = _run_cli("context", "--task", task, "--json")
            _assert_exit(result, 0, label=f"context for benchmark task: {task}")
            cache[task] = _stdout_json(result)
        return cache[task]

    sampled = 0
    for label, select in selectors.items():
        matches = [case for case in cases if select(case)]
        assert matches, f"benchmark-cases.json has no case covering {label}"
        case = matches[0]
        data = context_for(case["task"])
        assert data["schemaVersion"] == 1
        assert data["task"] == case["task"]
        l1 = data["l1"]
        l2 = data["l2"]
        l1_contracts = {item["id"] for item in l1["contracts"]}
        l1_decisions = {item["id"] for item in l1["decisions"]}
        l2_files = {item["path"] for item in l2["files"]}
        l2_tests = {item["path"] for item in l2["tests"]}
        expect = case["expect"]
        for contract_id in expect["contracts"]:
            assert contract_id in l1_contracts, (
                f"{label} case {case['id']}: expected contract {contract_id} in L1; "
                f"got {sorted(l1_contracts)}"
            )
        for decision_id in expect["decisions"]:
            assert decision_id in l1_decisions, (
                f"{label} case {case['id']}: expected decision {decision_id} in L1; "
                f"got {sorted(l1_decisions)}"
            )
        for path in expect["files"]:
            assert path in l2_files, (
                f"{label} case {case['id']}: expected file {path} in L2; "
                f"got {sorted(l2_files)}"
            )
        for path in expect["tests"]:
            assert path in l2_tests, (
                f"{label} case {case['id']}: expected test {path} in L2; "
                f"got {sorted(l2_tests)}"
            )
        sampled += 1
    assert sampled == len(selectors)


# ---------------------------------------------------------------------------
# B. 夹具完整生命周期：update / check / 新鲜度 / 注册表 / 链接 / 只读
# ---------------------------------------------------------------------------


def test_fixture_update_generates_artifacts_and_is_idempotent(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path, update=False)
    generated_dir = repo / GENERATED_REL
    assert not generated_dir.exists(), "fixture must start without generated artifacts"

    first = _run_cli("update", "--json", repo=repo)
    _assert_exit(first, 0, label="fixture first update")
    payload = _stdout_json(first)
    assert payload["schemaVersion"] == 1
    assert payload["ok"] is True, payload
    assert payload["errors"] == [], payload
    expected_rel = {f"docs/project/generated/{name}" for name in GENERATED_NAMES}
    assert set(payload["written"]) == expected_rel, payload
    assert payload["unchanged"] == [], payload
    for name in GENERATED_NAMES:
        assert (generated_dir / name).is_file(), f"update must create {name}"
        assert (generated_dir / name).stat().st_size > 0
    baseline = {name: (generated_dir / name).read_bytes() for name in GENERATED_NAMES}

    check = _run_cli("check", "--json", repo=repo)
    _assert_exit(check, 0, label="fixture check after update")
    cdata = _stdout_json(check)
    assert cdata["ok"] is True, cdata
    assert cdata["errors"] == [], cdata
    _assert_freshness_shape(cdata["freshness"])

    again = _run_cli("update", "--json", repo=repo)
    _assert_exit(again, 0, label="fixture second update")
    again_payload = _stdout_json(again)
    assert again_payload["ok"] is True, again_payload
    assert again_payload["errors"] == [], again_payload
    assert again_payload["written"] == [], again_payload
    assert set(again_payload["unchanged"]) == expected_rel, again_payload
    for name in GENERATED_NAMES:
        assert (generated_dir / name).read_bytes() == baseline[name], (
            f"second update changed {name}"
        )


def test_fixture_update_is_deterministic_across_repos_and_path_free(tmp_path: Path) -> None:
    repo_a = _make_fixture(tmp_path / "copy-a")
    repo_b = _make_fixture(tmp_path / "copy-b")
    for name in GENERATED_NAMES:
        bytes_a = (repo_a / GENERATED_REL / name).read_bytes()
        bytes_b = (repo_b / GENERATED_REL / name).read_bytes()
        assert bytes_a == bytes_b, (
            f"{name} differs across identical repos (timestamp/path/git leak?)"
        )
        text = bytes_a.decode("utf-8")
        assert "\r\n" not in text, f"{name} must normalize newlines to LF"
        for leaked in (
            str(repo_a),
            repo_a.as_posix(),
            str(repo_b),
            repo_b.as_posix(),
            str(tmp_path),
            tmp_path.as_posix(),
        ):
            assert leaked not in text, f"{name} leaks absolute path {leaked!r}"


def test_fixture_repo_map_is_a_readable_project_map(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    text = (repo / GENERATED_REL / "repo-map.md").read_text(encoding="utf-8")
    assert text.strip(), "repo-map.md must not be empty"
    for contract_id in ("DEMO-CORE", "DEMO-ROUTE"):
        assert contract_id in text, f"repo-map.md must index contract {contract_id}"
    for decision_id in ("DEC-DEMO-001", "DEC-DEMO-002"):
        assert decision_id in text, f"repo-map.md must index decision {decision_id}"
    assert (
        "py:bookfriend.demo.core" in text
        or "src/bookfriend/demo/core.py" in text
    ), "repo-map.md must describe modules/layers"
    assert any(
        token in text
        for token in (
            "/api/demo",
            "demo_search",
            "demo_route",
            "src/bookfriend/demo/app.py",
            "py:bookfriend.demo.app",
        )
    ), "repo-map.md must expose entry points"
    assert "update" in text and "check" in text, "repo-map.md must document update protocol"


def test_fixture_index_extracts_all_documented_fact_kinds(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    index = _load_json(repo / GENERATED_REL / "index.json")
    manifest = _load_json(repo / GENERATED_REL / "manifest.json")
    assert index["schemaVersion"] == 1
    assert index["generator"] == {"name": "project-knowledge", "version": 1}
    fingerprint = index["sourceFingerprint"]
    assert re.fullmatch(r"[0-9a-f]{64}", fingerprint), fingerprint
    assert manifest["sourceFingerprint"] == fingerprint
    _assert_manifest_hashes(manifest, repo / GENERATED_REL)
    assert index["inputs"]["count"] == len(_expected_input_files(repo)) == 18

    modules = index["modules"]
    symbols = index["symbols"]
    calls = index["calls"]
    routes = index["routes"]
    tools = index["tools"]
    source_kinds = index["sourceKinds"]
    tests = index["tests"]
    targets = index["testTargets"]
    stats = index["stats"]

    assert len(modules) == 10, [m["id"] for m in modules]
    assert stats["pythonModules"] == 7
    assert stats["frontendModules"] == 3
    assert stats["modules"] == 10
    assert stats["symbols"] == len(symbols)
    assert stats["calls"] == len(calls)
    assert stats["routes"] == 2
    assert stats["tools"] == 1
    assert stats["tests"] == 5
    assert stats["testCases"] == 7
    assert stats["contracts"] == 2
    assert stats["decisions"] == 2
    assert stats["benchmarkCases"] == 2

    modules_by_id = {m["id"]: m for m in modules}
    expected_python = {
        "py:bookfriend.demo.app": "src/bookfriend/demo/app.py",
        "py:bookfriend.demo.core": "src/bookfriend/demo/core.py",
        "py:bookfriend.demo.kinds": "src/bookfriend/demo/kinds.py",
        "py:bookfriend.demo.service": "src/bookfriend/demo/service.py",
        "py:bookfriend.demo.tools": "src/bookfriend/demo/tools.py",
        "py:bookfriend.demo.util": "src/bookfriend/demo/util.py",
        "py:bookfriend.extra.util": "src/bookfriend/extra/util.py",
    }
    for module_id, path in expected_python.items():
        assert module_id in modules_by_id, f"missing Python module {module_id}"
        module = modules_by_id[module_id]
        assert module["language"] == "python", module
        assert module["path"] == path, module
        assert module["name"] == module_id[3:], module
        assert isinstance(module["lineCount"], int) and module["lineCount"] > 0, module

    expected_ts = {
        "ts:frontend/src/App.tsx": "frontend/src/App.tsx",
        "ts:frontend/src/util.ts": "frontend/src/util.ts",
        "ts:frontend/src/features/Panel.tsx": "frontend/src/features/Panel.tsx",
    }
    for module_id, path in expected_ts.items():
        assert module_id in modules_by_id, f"missing TS module {module_id}"
        module = modules_by_id[module_id]
        assert module["language"] == "typescript", module
        assert module["path"] == path, module
        assert isinstance(module["lineCount"], int) and module["lineCount"] > 0, module

    assert set(modules_by_id["py:bookfriend.demo.core"]["imports"]) == {
        "py:bookfriend.demo.util"
    }
    assert set(modules_by_id["py:bookfriend.demo.app"]["imports"]) == {
        "py:bookfriend.demo.core",
        "py:bookfriend.demo.service",
        "py:bookfriend.demo.tools",
    }
    assert "ts:frontend/src/util.ts" in modules_by_id["ts:frontend/src/App.tsx"]["imports"]
    assert (
        "ts:frontend/src/features/Panel.tsx"
        in modules_by_id["ts:frontend/src/App.tsx"]["imports"]
    )
    assert "ts:frontend/src/util.ts" in modules_by_id["ts:frontend/src/features/Panel.tsx"][
        "imports"
    ]
    assert not any(
        "fixture_server" in m["id"] or m["path"].endswith("fixture_server.py")
        for m in modules
    ), "frontend/e2e/fixture_server.py must not be indexed as a module"

    kinds_by_constant = {item["constant"]: item for item in source_kinds}
    assert set(kinds_by_constant) == {
        "BASE_SOURCE_KINDS",
        "EXTRA_SOURCE_KINDS",
        "INTERNAL_USER_SOURCE_KINDS",
    }, sorted(kinds_by_constant)
    internal = kinds_by_constant["INTERNAL_USER_SOURCE_KINDS"]
    assert set(internal["values"]) == {"human", "system", "tool-jobs", "time-context"}
    assert len(internal["values"]) == 4
    assert internal["module"] == "bookfriend.demo.kinds"
    assert internal["path"] == "src/bookfriend/demo/kinds.py"
    assert isinstance(internal["line"], int) and internal["line"] > 0
    assert set(kinds_by_constant["BASE_SOURCE_KINDS"]["values"]) == {"human", "system"}
    assert set(kinds_by_constant["EXTRA_SOURCE_KINDS"]["values"]) == {
        "tool-jobs",
        "time-context",
    }

    route_map = {(r["method"], r["path"]): r for r in routes}
    assert set(route_map) == {("GET", "/api/demo"), ("POST", "/api/demo/items")}
    get_route = route_map[("GET", "/api/demo")]
    assert get_route["handler"] == "demo_route", get_route
    assert get_route["file"] == "src/bookfriend/demo/app.py", get_route
    assert isinstance(get_route["line"], int) and get_route["line"] > 0, get_route
    post_route = route_map[("POST", "/api/demo/items")]
    assert post_route["handler"] == "demo_item_route", post_route

    assert len(tools) == 1, tools
    assert tools[0]["name"] == "demo_search", tools
    assert tools[0]["module"] == "bookfriend.demo.app", tools
    assert tools[0]["file"] == "src/bookfriend/demo/app.py", tools
    assert isinstance(tools[0]["line"], int) and tools[0]["line"] > 0, tools

    def symbol_entry(module_id: str, name: str) -> dict[str, Any]:
        hits = [
            s for s in symbols if s["module"] == module_id and s["name"] == name
        ]
        assert len(hits) == 1, f"expected one symbol {module_id}::{name}, got {hits}"
        return hits[0]

    render = symbol_entry("py:bookfriend.demo.util", "render")
    assert render["kind"] == "function", render
    assert render["qualified"] == "render", render
    assert render["id"] == "py:bookfriend.demo.util:render", render
    assert render["path"] == "src/bookfriend/demo/util.py", render
    assert isinstance(render["line"], int) and render["line"] > 0, render
    assert isinstance(render["endLine"], int) and render["endLine"] >= render["line"]

    run = symbol_entry("py:bookfriend.demo.core", "run")
    assert run["kind"] == "method", run
    assert run["qualified"] == "Engine.run", run
    assert run["id"] == "py:bookfriend.demo.core:Engine.run", run
    assert run["path"] == "src/bookfriend/demo/core.py", run

    engine = symbol_entry("py:bookfriend.demo.core", "Engine")
    assert engine["kind"] == "class", engine
    assert engine["qualified"] == "Engine", engine

    assert symbol_entry("py:bookfriend.extra.util", "render")["id"] == (
        "py:bookfriend.extra.util:render"
    )
    ts_app = symbol_entry("ts:frontend/src/App.tsx", "App")
    assert ts_app["kind"] == "function", ts_app
    assert ts_app["path"] == "frontend/src/App.tsx", ts_app
    ts_label = symbol_entry("ts:frontend/src/util.ts", "renderLabel")
    assert ts_label["kind"] == "function", ts_label
    assert ts_label["path"] == "frontend/src/util.ts", ts_label
    props = symbol_entry("ts:frontend/src/features/Panel.tsx", "PanelProps")
    assert props["kind"] == "interface", props

    call_records = {(c["from"], c["to"], c["source"]) for c in calls}
    assert (
        "py:bookfriend.demo.core:Engine.run",
        "py:bookfriend.demo.util:render",
        "python-ast",
    ) in call_records, sorted(call_records)
    assert (
        "py:bookfriend.demo.core:helper",
        "py:bookfriend.demo.util:render",
        "python-ast",
    ) in call_records, sorted(call_records)
    assert any(
        c["source"] == "typescript-lexical"
        and "App.tsx" in c["from"]
        and "renderLabel" in c["to"]
        for c in calls
    ), calls

    tests_by_path = {t["path"]: t for t in tests}
    expected_tests = {
        "tests/test_demo_core.py": (
            "python",
            "unit",
            {
                "test_engine_run_returns_rendered_value",
                "test_helper_and_build_engine_exist",
                "test_render_label_prefix",
            },
        ),
        "tests/acceptance/test_demo_flow.py": (
            "python",
            "acceptance",
            {
                "test_demo_route_returns_helper_value",
                "test_run_service_combines_engine_and_helper",
            },
        ),
        "frontend/tests/App.test.tsx": (
            "typescript",
            "unit",
            {"renders the demo app"},
        ),
        "frontend/e2e/demo.spec.ts": (
            "typescript",
            "e2e",
            {"demo flow opens the panel"},
        ),
        "frontend/e2e/fixture_server.py": (
            "python",
            "e2e",
            set(),
        ),
    }
    for path, (language, kind, cases) in expected_tests.items():
        assert path in tests_by_path, f"missing test entry {path}: {sorted(tests_by_path)}"
        entry = tests_by_path[path]
        assert entry["language"] == language, entry
        assert entry["kind"] == kind, entry
        assert set(entry["cases"]) == cases, entry

    target_pairs = {(t["test"], t["module"]) for t in targets}
    assert ("tests/test_demo_core.py", "py:bookfriend.demo.core") in target_pairs
    assert ("tests/test_demo_core.py", "py:bookfriend.demo.util") in target_pairs
    assert ("tests/acceptance/test_demo_flow.py", "py:bookfriend.demo.app") in target_pairs
    assert ("tests/acceptance/test_demo_flow.py", "py:bookfriend.demo.service") in target_pairs
    assert ("frontend/tests/App.test.tsx", "ts:frontend/src/App.tsx") in target_pairs


def test_fixture_generated_artifacts_do_not_leak_sensitive_files(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    index = _load_json(repo / GENERATED_REL / "index.json")
    assert index["inputs"]["count"] == 18
    _non_test_paths(index)
    markers = (
        FIXTURE_ENV_SECRET,
        FIXTURE_DATA_SECRET,
        FIXTURE_LOG_SECRET,
        FIXTURE_NODE_MODULES_SECRET,
        FIXTURE_E2E_SERVER_MARKER,
    )
    for name in GENERATED_NAMES:
        text = (repo / GENERATED_REL / name).read_text(encoding="utf-8")
        for marker in markers:
            assert marker not in text, f"{name} leaked sensitive fixture marker {marker}"
        for leaked in (
            str(repo),
            repo.as_posix(),
            str(tmp_path),
            tmp_path.as_posix(),
        ):
            assert leaked not in text, f"{name} leaked absolute path {leaked!r}"


def test_fixture_registry_baseline_is_self_consistent(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    contracts, decisions, benchmark = _validate_registries(repo)
    assert {c["id"] for c in contracts} == {"DEMO-CORE", "DEMO-ROUTE"}
    assert {d["id"] for d in decisions} == {"DEC-DEMO-001", "DEC-DEMO-002"}
    assert {b["id"] for b in benchmark} == {"BENCH-DEMO-ENGINE", "BENCH-DEMO-ROUTE"}


def test_fixture_check_without_generated_artifacts_fails_and_creates_nothing(
    tmp_path: Path,
) -> None:
    repo = _make_fixture(tmp_path, update=False)
    result = _run_cli("check", "--json", repo=repo)
    _assert_exit(result, 1, label="check without generated artifacts")
    data = _stdout_json(result)
    errors = _assert_check_error_envelope(data)
    assert any(err["code"] == "freshness" for err in errors), errors
    assert any(
        any(
            token in err["message"].lower()
            for token in ("update", "missing", "缺少", "缺失", "生成")
        )
        for err in errors
    ), errors
    assert not (repo / GENERATED_REL).exists(), "check must be read-only and not create artifacts"


def test_fixture_stale_source_warns_and_update_recovers(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    index_before = _load_json(repo / GENERATED_REL / "index.json")
    baseline_fingerprint = index_before["sourceFingerprint"]
    core = repo / "src/bookfriend/demo/core.py"
    core.write_bytes(
        core.read_bytes()
        + b"\n\ndef added_after_change():\n    return helper()\n"
    )

    check = _run_cli("check", "--json", repo=repo)
    _assert_exit(check, 1, label="check after source change")
    errors = _assert_check_error_envelope(_stdout_json(check))
    assert any(
        err["code"] == "freshness" and "update" in err["message"].lower()
        for err in errors
    ), errors

    ctx = _run_cli("context", "--task", "演示引擎渲染标签", "--json", repo=repo)
    _assert_exit(ctx, 0, label="stale context --json")
    ctx_data = _stdout_json(ctx)
    assert ctx_data["freshness"]["indexFresh"] is False, ctx_data["freshness"]
    assert ctx_data["freshness"]["warnings"], ctx_data["freshness"]
    assert ctx_data["warnings"], ctx_data
    _assert_stale_warning_text(
        "\n".join(ctx_data["freshness"]["warnings"] + ctx_data["warnings"]),
        "stale context JSON",
    )
    assert "DEMO-CORE" in {item["id"] for item in ctx_data["l1"]["contracts"]}

    md = _run_cli("context", "--task", "演示引擎渲染标签", repo=repo)
    _assert_exit(md, 0, label="stale context Markdown")
    _assert_top_warning(md.stdout)
    assert "DEMO-CORE" in md.stdout

    overview = _run_cli("overview", "--json", repo=repo)
    _assert_exit(overview, 0, label="stale overview --json")
    ov_data = _stdout_json(overview)
    assert ov_data["freshness"]["warnings"], ov_data["freshness"]
    assert ov_data["warnings"], ov_data
    _assert_stale_warning_text(
        "\n".join(ov_data["freshness"]["warnings"] + ov_data["warnings"]),
        "stale overview JSON",
    )

    update = _run_cli("update", "--json", repo=repo)
    _assert_exit(update, 0, label="update after source change")
    update_payload = _stdout_json(update)
    assert update_payload["ok"] is True, update_payload

    index_after = _load_json(repo / GENERATED_REL / "index.json")
    assert index_after["sourceFingerprint"] != baseline_fingerprint
    manifest_after = _load_json(repo / GENERATED_REL / "manifest.json")
    assert manifest_after["sourceFingerprint"] == index_after["sourceFingerprint"]
    assert any(
        s["name"] == "added_after_change" and s["module"] == "py:bookfriend.demo.core"
        for s in index_after["symbols"]
    ), "update must rebuild symbols from changed source"

    check_after = _run_cli("check", "--json", repo=repo)
    _assert_exit(check_after, 0, label="check after update")
    assert _stdout_json(check_after)["ok"] is True

    ctx_after = _run_cli("context", "--task", "演示引擎渲染标签", "--json", repo=repo)
    _assert_exit(ctx_after, 0, label="fresh context after update")
    data_after = _stdout_json(ctx_after)
    _assert_fresh_freshness(data_after["freshness"])
    assert data_after["warnings"] == [], data_after["warnings"]

    ov_after = _run_cli("overview", "--json", repo=repo)
    _assert_exit(ov_after, 0, label="fresh overview after update")
    ov_after_data = _stdout_json(ov_after)
    assert ov_after_data["freshness"]["warnings"] == []
    assert ov_after_data["warnings"] == []


def test_fixture_crlf_normalization_keeps_freshness(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    baseline_fingerprint = _load_json(repo / GENERATED_REL / "index.json")[
        "sourceFingerprint"
    ]
    for name in GENERATED_NAMES:
        path = repo / GENERATED_REL / name
        raw = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        assert raw.count(b"\r\n") > 1
        path.write_bytes(raw)

    check_generated = _run_cli("check", "--json", repo=repo)
    _assert_exit(check_generated, 0, label="check with CRLF generated files")
    assert _stdout_json(check_generated)["ok"] is True

    core = repo / "src/bookfriend/demo/core.py"
    core.write_bytes(
        core.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    )
    check_source = _run_cli("check", "--json", repo=repo)
    _assert_exit(check_source, 0, label="check with CRLF source file")
    assert _stdout_json(check_source)["ok"] is True
    assert (
        _load_json(repo / GENERATED_REL / "index.json")["sourceFingerprint"]
        == baseline_fingerprint
    ), "newline-only source change must not change sourceFingerprint"


def _mutate_contract_heading(data: Any) -> None:
    for item in data["contracts"]:
        if item["id"] == "DEMO-CORE":
            item["heading"] = "9. 不存在的锚点"


def _mutate_contract_code(data: Any) -> None:
    for item in data["contracts"]:
        if item["id"] == "DEMO-CORE":
            item["code"] = ["src/bookfriend/demo/missing_*.py"]


def _mutate_contract_tests_missing(data: Any) -> None:
    for item in data["contracts"]:
        if item["id"] == "DEMO-CORE":
            item["tests"] = ["tests/test_missing_*.py"]


def _mutate_contract_tests_non_test(data: Any) -> None:
    for item in data["contracts"]:
        if item["id"] == "DEMO-CORE":
            item["tests"] = ["src/bookfriend/demo/util.py"]


def _mutate_duplicate_contract_id(data: Any) -> None:
    duplicate = json.loads(json.dumps(data["contracts"][0]))
    duplicate["heading"] = FIXTURE_ROUTE_HEADING
    data["contracts"].append(duplicate)


def _mutate_contract_bad_id(data: Any) -> None:
    data["contracts"][0]["id"] = "DEMO CORE"


def _mutate_contracts_schema_version(data: Any) -> None:
    data["schemaVersion"] = 2


@pytest.mark.parametrize(
    ("mutation", "needles"),
    [
        (_mutate_contract_heading, ("9. 不存在的锚点", "DEMO-CORE")),
        (_mutate_contract_code, ("src/bookfriend/demo/missing_*.py", "DEMO-CORE")),
        (_mutate_contract_tests_missing, ("tests/test_missing_*.py", "DEMO-CORE")),
        (_mutate_contract_tests_non_test, ("src/bookfriend/demo/util.py", "DEMO-CORE")),
        (_mutate_duplicate_contract_id, ("DEMO-CORE", "重复", "duplicate")),
        (_mutate_contract_bad_id, ("DEMO CORE", "id")),
        (_mutate_contracts_schema_version, ("schemaVersion", "schema")),
    ],
    ids=[
        "heading-mismatch",
        "code-pattern-missing",
        "tests-pattern-missing",
        "tests-pattern-not-test",
        "duplicate-contract-id",
        "bad-contract-id",
        "bad-schema-version",
    ],
)
def test_fixture_check_rejects_invalid_contract_registry(
    tmp_path: Path,
    mutation: Callable[[Any], None],
    needles: tuple[str, ...],
) -> None:
    repo = _make_fixture(tmp_path)
    _edit_json(repo / "docs/project/contracts.json", mutation)
    result = _run_cli("check", "--json", repo=repo)
    _assert_exit(result, 1, label="check invalid contracts registry")
    errors = _assert_check_error_envelope(_stdout_json(result))
    assert any(err["code"] == "registry" for err in errors), errors
    messages = [err["message"] for err in errors]
    assert any(
        any(needle.lower() in message.lower() for needle in needles)
        for message in messages
    ), f"expected one of {needles} in error messages: {messages}"


def test_fixture_check_human_output_lists_registry_errors(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    _edit_json(repo / "docs/project/contracts.json", _mutate_contract_heading)
    result = _run_cli("check", repo=repo)
    _assert_exit(result, 1, label="human check error output")
    _no_traceback(result)
    combined = result.stdout + "\n" + result.stderr
    assert "9. 不存在的锚点" in combined or "DEMO-CORE" in combined, combined


@pytest.mark.parametrize("mode", ["delete", "duplicate"])
def test_fixture_check_rejects_broken_contract_anchors_in_doc(
    tmp_path: Path, mode: str
) -> None:
    repo = _make_fixture(tmp_path)
    doc = repo / "docs/demo.md"
    text = doc.read_text(encoding="utf-8")
    heading_line = f"## {FIXTURE_ROUTE_HEADING}\n"
    assert text.count(heading_line) == 1
    if mode == "delete":
        doc.write_bytes(text.replace(heading_line, "").encode("utf-8"))
    else:
        doc.write_bytes((text + f"\n## {FIXTURE_ROUTE_HEADING}\n\n重复标题。\n").encode("utf-8"))
    result = _run_cli("check", "--json", repo=repo)
    _assert_exit(result, 1, label=f"check broken doc anchor ({mode})")
    errors = _assert_check_error_envelope(_stdout_json(result))
    assert any(
        err["code"] == "registry"
        and (FIXTURE_ROUTE_HEADING in err["message"] or "DEMO-ROUTE" in err["message"])
        for err in errors
    ), errors


def _decision_by_id(data: Any, decision_id: str) -> dict[str, Any]:
    for item in data["decisions"]:
        if item["id"] == decision_id:
            return item
    raise AssertionError(f"decision {decision_id} not found")


def _mutate_decision_supersedes_missing(data: Any) -> None:
    _decision_by_id(data, "DEC-DEMO-002")["supersedes"] = ["DEC-GHOST"]


def _mutate_decision_accepted_with_superseded_by(data: Any) -> None:
    _decision_by_id(data, "DEC-DEMO-001")["supersededBy"] = "DEC-DEMO-002"


def _mutate_decision_superseded_without_by(data: Any) -> None:
    _decision_by_id(data, "DEC-DEMO-001")["status"] = "superseded"


def _mutate_decision_non_reciprocal(data: Any) -> None:
    item = _decision_by_id(data, "DEC-DEMO-001")
    item["status"] = "superseded"
    item["supersededBy"] = "DEC-DEMO-002"


def _mutate_decision_cycle(data: Any) -> None:
    first = _decision_by_id(data, "DEC-DEMO-001")
    second = _decision_by_id(data, "DEC-DEMO-002")
    first["status"] = "superseded"
    first["supersededBy"] = "DEC-DEMO-002"
    first["supersedes"] = ["DEC-DEMO-002"]
    second["status"] = "superseded"
    second["supersededBy"] = "DEC-DEMO-001"
    second["supersedes"] = ["DEC-DEMO-001"]


def _mutate_decision_unknown_contract(data: Any) -> None:
    _decision_by_id(data, "DEC-DEMO-001")["contracts"] = ["GHOST-CONTRACT"]


@pytest.mark.parametrize(
    ("mutation", "needles"),
    [
        (_mutate_decision_supersedes_missing, ("DEC-GHOST",)),
        (
            _mutate_decision_accepted_with_superseded_by,
            ("DEC-DEMO-001", "supersededBy"),
        ),
        (
            _mutate_decision_superseded_without_by,
            ("DEC-DEMO-001", "supersededBy"),
        ),
        (
            _mutate_decision_non_reciprocal,
            ("DEC-DEMO-002", "DEC-DEMO-001", "supersedes"),
        ),
        (_mutate_decision_cycle, ("cycle", "环", "DEC-DEMO-001", "DEC-DEMO-002")),
        (_mutate_decision_unknown_contract, ("GHOST-CONTRACT",)),
    ],
    ids=[
        "supersedes-missing",
        "accepted-with-supersededBy",
        "superseded-without-supersededBy",
        "non-reciprocal",
        "cycle",
        "unknown-contract",
    ],
)
def test_fixture_check_rejects_inconsistent_decisions(
    tmp_path: Path,
    mutation: Callable[[Any], None],
    needles: tuple[str, ...],
) -> None:
    repo = _make_fixture(tmp_path)
    _edit_json(repo / "docs/project/decisions.json", mutation)
    result = _run_cli("check", "--json", repo=repo)
    _assert_exit(result, 1, label="check invalid decisions registry")
    errors = _assert_check_error_envelope(_stdout_json(result))
    assert any(err["code"] == "registry" for err in errors), errors
    messages = [err["message"] for err in errors]
    assert any(
        any(needle.lower() in message.lower() for needle in needles)
        for message in messages
    ), f"expected one of {needles} in error messages: {messages}"


@pytest.mark.parametrize(
    ("key", "ghost"),
    [
        ("contracts", "GHOST-CONTRACT"),
        ("decisions", "DEC-GHOST"),
        ("files", "src/bookfriend/demo/ghost.py"),
        ("tests", "tests/test_ghost.py"),
    ],
)
def test_fixture_check_rejects_unknown_benchmark_expectations(
    tmp_path: Path, key: str, ghost: str
) -> None:
    repo = _make_fixture(tmp_path)
    bench_path = repo / "docs/project/benchmark-cases.json"

    def mutate(data: Any) -> None:
        data["cases"][0]["expect"][key].append(ghost)

    _edit_json(bench_path, mutate)
    result = _run_cli("check", "--json", repo=repo)
    _assert_exit(result, 1, label=f"check benchmark unknown {key}")
    errors = _assert_check_error_envelope(_stdout_json(result))
    assert any(err["code"] == "registry" for err in errors), errors
    assert any(ghost in err["message"] for err in errors), errors


def test_fixture_check_rejects_broken_local_markdown_link(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    doc = repo / "docs/guide.md"
    doc.write_bytes(
        doc.read_bytes()
        + "\n\n[缺失文档](missing-target.md)\n".encode("utf-8")
    )
    result = _run_cli("check", "--json", repo=repo)
    _assert_exit(result, 1, label="check broken local markdown link")
    errors = _assert_check_error_envelope(_stdout_json(result))
    assert any(
        err["code"] == "links" and "missing-target.md" in err["message"]
        for err in errors
    ), errors


def test_fixture_check_ignores_links_in_code_fences_and_inline_code(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    result = _run_cli("check", "--json", repo=repo)
    _assert_exit(result, 0, label="baseline links with ignored examples")
    assert _stdout_json(result)["ok"] is True

    doc = repo / "docs/guide.md"
    text = doc.read_text(encoding="utf-8")
    doc.write_bytes(
        (
            text
            + "\n\n更多示例：`[行内缺失](missing-inline-2.md)`\n"
            + "\n```markdown\n[围栏缺失](missing-fenced-2.md)\n```\n"
            + "\n[外部](https://example.com/not-local)\n[页内](#指南)\n"
        ).encode("utf-8")
    )
    still_ok = _run_cli("check", "--json", repo=repo)
    _assert_exit(still_ok, 0, label="check ignored non-local/markdown-code links")
    assert _stdout_json(still_ok)["ok"] is True


def test_fixture_failed_update_preserves_previous_artifacts(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    generated_dir = repo / GENERATED_REL
    before = {name: (generated_dir / name).read_bytes() for name in GENERATED_NAMES}
    _edit_json(repo / "docs/project/contracts.json", _mutate_contract_heading)

    result = _run_cli("update", "--json", repo=repo)
    _assert_exit(result, 1, label="failed update")
    payload = _stdout_json(result)
    _assert_failure_envelope(payload, expected_code="registry")
    assert payload["written"] == [], payload
    for name in GENERATED_NAMES:
        assert (generated_dir / name).read_bytes() == before[name], (
            f"failed update must not overwrite {name}"
        )

    check = _run_cli("check", "--json", repo=repo)
    _assert_exit(check, 1, label="check after failed update")


def test_fixture_read_only_queries_do_not_modify_repository(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    before = _snapshot_tree(repo)
    out_md = tmp_path / "readonly-context.md"
    out_json = tmp_path / "readonly-context.json"
    calls: list[tuple[str, ...]] = [
        ("check",),
        ("check", "--json"),
        ("overview",),
        ("overview", "--json"),
        ("find", "DEMO-CORE", "--json"),
        ("find", "renderLabel"),
        ("module", "src/bookfriend/demo/core.py", "--json"),
        ("symbol", "Engine.run", "--json"),
        ("contract", "DEMO-CORE", "--json"),
        ("decision", "DEC-DEMO-001", "--json"),
        ("contracts", "--json"),
        ("decisions", "--json"),
        ("impact", "src/bookfriend/demo/util.py", "--json"),
        ("context", "--task", "演示引擎渲染标签", "--json"),
        ("context", "--task", "演示引擎渲染标签", "--output", str(out_md)),
        ("context", "--task", "演示引擎渲染标签", "--json", "--output", str(out_json)),
        ("benchmark", "--json"),
    ]
    for args in calls:
        result = _run_cli(*args, repo=repo)
        _assert_exit(result, 0, label=f"read-only command {args}")
    after = _snapshot_tree(repo)
    assert after == before, (
        "read-only queries changed fixture files: "
        f"added/removed={sorted(set(before) ^ set(after))}, "
        f"changed={sorted(k for k in before.keys() & after.keys() if before[k] != after[k])}"
    )
    assert out_md.is_file() and out_md.read_text(encoding="utf-8").strip()
    assert out_json.is_file() and _load_json(out_json)


# ---------------------------------------------------------------------------
# C. 查询与上下文编译
# ---------------------------------------------------------------------------


def test_fixture_overview_json_matches_index_and_freshness(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    index = _load_json(repo / GENERATED_REL / "index.json")
    result = _run_cli("overview", "--json", repo=repo)
    _assert_exit(result, 0, label="fixture overview --json")
    data = _stdout_json(result)
    assert data["schemaVersion"] == 1
    assert data["stats"] == index["stats"]
    _assert_fresh_freshness(data["freshness"])
    assert data["warnings"] == []
    human = _run_cli("overview", repo=repo)
    _assert_exit(human, 0, label="fixture overview")
    _no_traceback(human)
    assert human.stdout.strip()


def test_fixture_find_supports_kinds_and_returns_expected_ids(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    exact_cases = [
        ("DEMO-CORE", "contract", "DEMO-CORE"),
        ("DEC-DEMO-001", "decision", "DEC-DEMO-001"),
        ("core.py", "file", "src/bookfriend/demo/core.py"),
        ("test_demo_core", "test", "tests/test_demo_core.py"),
    ]
    for query, kind, expected_id in exact_cases:
        result = _run_cli("find", query, "--kind", kind, "--json", repo=repo)
        _assert_exit(result, 0, label=f"find {query} --kind {kind}")
        data = _stdout_json(result)
        assert data["schemaVersion"] == 1
        assert data["query"] == query
        assert data["kind"] == kind
        results = data["results"]
        assert isinstance(results, list) and results, data
        for item in results:
            assert item["kind"] in {
                "file",
                "symbol",
                "module",
                "contract",
                "decision",
                "test",
            }, item
            assert isinstance(item["id"], str) and item["id"], item
            if "path" in item:
                assert isinstance(item["path"], str), item
            if "title" in item:
                assert isinstance(item["title"], str), item
        assert expected_id in {item["id"] for item in results}, (query, kind, results)

    symbol_result = _run_cli(
        "find", "renderLabel", "--kind", "symbol", "--json", repo=repo
    )
    _assert_exit(symbol_result, 0, label="find symbol")
    symbol_data = _stdout_json(symbol_result)
    assert any(
        "renderLabel" in item["id"]
        and item.get("path") == "frontend/src/util.ts"
        for item in symbol_data["results"]
    ), symbol_data

    unfiltered = _run_cli("find", "DEMO-CORE", "--json", repo=repo)
    _assert_exit(unfiltered, 0, label="find without kind")
    unfiltered_data = _stdout_json(unfiltered)
    assert unfiltered_data["schemaVersion"] == 1
    assert unfiltered_data["query"] == "DEMO-CORE"
    assert isinstance(unfiltered_data["kind"], str)
    assert "DEMO-CORE" in {item["id"] for item in unfiltered_data["results"]}

    human = _run_cli("find", "renderLabel", repo=repo)
    _assert_exit(human, 0, label="find human output")
    _no_traceback(human)
    assert "renderLabel" in human.stdout


def test_fixture_module_query_accepts_path_name_and_id(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    for query in (
        "src/bookfriend/demo/core.py",
        "bookfriend.demo.core",
        "py:bookfriend.demo.core",
    ):
        result = _run_cli("module", query, "--json", repo=repo)
        _assert_exit(result, 0, label=f"module {query}")
        data = _stdout_json(result)
        assert data["schemaVersion"] == 1
        module = data["module"]
        assert module["id"] == "py:bookfriend.demo.core", module
        assert module["path"] == "src/bookfriend/demo/core.py", module
        assert module["language"] == "python", module
        assert set(data["importedBy"]) == {
            "py:bookfriend.demo.app",
            "py:bookfriend.demo.service",
        }, data["importedBy"]
        symbol_names = {symbol["name"] for symbol in data["symbols"]}
        assert {"Engine", "helper", "build_engine", "run", "stop"} <= symbol_names, (
            symbol_names
        )
        assert data["routes"] == [], data["routes"]
        assert data["tools"] == [], data["tools"]
        assert isinstance(data["tests"], list) and data["tests"]
        for item in data["tests"]:
            assert set(item) >= {"path", "reason"}, item
            assert item["reason"].strip(), item
        assert "tests/test_demo_core.py" in {item["path"] for item in data["tests"]}, (
            data["tests"]
        )
        assert isinstance(data["contracts"], list) and "DEMO-CORE" in data["contracts"], (
            data["contracts"]
        )
        assert isinstance(data["decisions"], list) and "DEC-DEMO-001" in data["decisions"], (
            data["decisions"]
        )
        _assert_freshness_shape(data["freshness"])

    human = _run_cli("module", "bookfriend.demo.core", repo=repo)
    _assert_exit(human, 0, label="module human output")
    _no_traceback(human)
    assert "core.py" in human.stdout or "py:bookfriend.demo.core" in human.stdout
    assert "Engine" in human.stdout


def test_fixture_symbol_query_returns_callers_callees_tests_and_contracts(
    tmp_path: Path,
) -> None:
    repo = _make_fixture(tmp_path)
    for query in ("Engine.run", "py:bookfriend.demo.core:Engine.run"):
        result = _run_cli("symbol", query, "--json", repo=repo)
        _assert_exit(result, 0, label=f"symbol {query}")
        data = _stdout_json(result)
        assert data["schemaVersion"] == 1
        symbol = data["symbol"]
        assert symbol["id"] == "py:bookfriend.demo.core:Engine.run", symbol
        assert symbol["qualified"] == "Engine.run", symbol
        assert symbol["kind"] == "method", symbol
        assert symbol["module"] == "py:bookfriend.demo.core", symbol
        assert symbol["path"] == "src/bookfriend/demo/core.py", symbol
        assert isinstance(symbol["line"], int) and symbol["line"] > 0, symbol
        for caller in data["callers"]:
            assert set(caller) >= {"id", "qualified", "path", "line"}, caller
            assert isinstance(caller["line"], int) and caller["line"] > 0, caller
        for callee in data["callees"]:
            assert set(callee) >= {"id", "qualified", "path", "line"}, callee
        assert "py:bookfriend.demo.util:render" in {
            callee["id"] for callee in data["callees"]
        }, data["callees"]
        for item in data["tests"]:
            assert set(item) >= {"path", "reason"}, item
            assert item["reason"].strip(), item
        assert "tests/test_demo_core.py" in {item["path"] for item in data["tests"]}, (
            data["tests"]
        )
        assert "DEMO-CORE" in data["contracts"], data["contracts"]
        assert "DEC-DEMO-001" in data["decisions"], data["decisions"]
        _assert_freshness_shape(data["freshness"])

    frontend = _run_cli("symbol", "App", "--json", repo=repo)
    _assert_exit(frontend, 0, label="symbol App")
    frontend_data = _stdout_json(frontend)
    app_symbol = frontend_data["symbol"]
    assert app_symbol["name"] == "App", app_symbol
    assert app_symbol["module"] == "ts:frontend/src/App.tsx", app_symbol
    assert app_symbol["path"] == "frontend/src/App.tsx", app_symbol
    assert app_symbol["kind"] == "function", app_symbol

    human = _run_cli("symbol", "Engine.run", repo=repo)
    _assert_exit(human, 0, label="symbol human output")
    _no_traceback(human)
    assert "Engine.run" in human.stdout
    assert "core.py" in human.stdout or "py:bookfriend.demo.core" in human.stdout


def test_fixture_symbol_ambiguous_query_lists_candidates_and_exits_1(
    tmp_path: Path,
) -> None:
    repo = _make_fixture(tmp_path)
    result = _run_cli("symbol", "render", "--json", repo=repo)
    _assert_exit(result, 1, label="ambiguous symbol")
    _no_traceback(result)
    data = _stdout_json(result)
    _assert_failure_envelope(data, expected_code="query")
    matches = data.get("matches")
    assert isinstance(matches, list) and len(matches) >= 2, data
    matched_modules = {item.get("module") for item in matches}
    assert {"py:bookfriend.demo.util", "py:bookfriend.extra.util"} <= matched_modules, (
        matches
    )


def test_fixture_contract_and_decision_queries_return_full_data(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)

    contracts = _run_cli("contracts", "--json", repo=repo)
    _assert_exit(contracts, 0, label="contracts --json")
    contracts_data = _stdout_json(contracts)
    assert contracts_data["schemaVersion"] == 1
    listed = contracts_data["contracts"]
    assert [item["id"] for item in listed] == ["DEMO-CORE", "DEMO-ROUTE"]
    core = listed[0]
    assert core["title"] == "演示核心契约", core
    assert core["owner"] == "演示", core
    assert core["doc"] == "docs/demo.md", core
    assert core["heading"] == FIXTURE_DEMO_HEADING, core
    assert set(core["tags"]) == {
        "core",
        "demo",
        "engine",
        "render",
        "演示",
        "引擎",
        "渲染",
        "标签",
    }
    assert set(core["code"]) == {
        "src/bookfriend/demo/core.py",
        "src/bookfriend/demo/util.py",
    }
    assert core["tests"] == ["tests/test_demo_core.py"]

    contract = _run_cli("contract", "DEMO-CORE", "--json", repo=repo)
    _assert_exit(contract, 0, label="contract DEMO-CORE --json")
    contract_data = _stdout_json(contract)
    assert contract_data["schemaVersion"] == 1
    assert contract_data["contract"]["id"] == "DEMO-CORE"
    assert contract_data["contract"]["title"] == "演示核心契约"
    section = contract_data["section"]
    assert section["doc"] == "docs/demo.md", section
    assert section["heading"] == FIXTURE_DEMO_HEADING, section
    assert isinstance(section["line"], int) and section["line"] > 0, section
    assert "util.render" in section["text"], section
    assert set(contract_data["codeFiles"]) == {
        "src/bookfriend/demo/core.py",
        "src/bookfriend/demo/util.py",
    }, contract_data["codeFiles"]
    assert contract_data["testFiles"] == ["tests/test_demo_core.py"]
    assert contract_data["decisions"] == ["DEC-DEMO-001"]

    contract_human = _run_cli("contract", "DEMO-CORE", repo=repo)
    _assert_exit(contract_human, 0, label="contract human")
    _no_traceback(contract_human)
    assert "演示核心契约" in contract_human.stdout
    assert FIXTURE_DEMO_HEADING in contract_human.stdout

    decisions = _run_cli("decisions", "--json", repo=repo)
    _assert_exit(decisions, 0, label="decisions --json")
    decisions_data = _stdout_json(decisions)
    assert decisions_data["schemaVersion"] == 1
    assert [item["id"] for item in decisions_data["decisions"]] == [
        "DEC-DEMO-001",
        "DEC-DEMO-002",
    ]
    first = decisions_data["decisions"][0]
    assert first["title"] == "演示引擎统一通过 util.render 渲染标签"
    assert first["status"] == "accepted"
    assert first["contracts"] == ["DEMO-CORE"]
    assert first["supersedes"] == []
    assert first["supersededBy"] is None

    decision = _run_cli("decision", "DEC-DEMO-001", "--json", repo=repo)
    _assert_exit(decision, 0, label="decision DEC-DEMO-001 --json")
    decision_data = _stdout_json(decision)
    assert decision_data["schemaVersion"] == 1
    entry = decision_data["decision"]
    assert entry["id"] == "DEC-DEMO-001"
    assert entry["title"] == "演示引擎统一通过 util.render 渲染标签"
    assert entry["status"] == "accepted"
    assert entry["contracts"] == ["DEMO-CORE"]
    assert entry["code"] == ["src/bookfriend/demo/core.py"]
    assert entry["tests"] == ["tests/test_demo_core.py"]
    assert entry["supersedes"] == []
    assert entry["supersededBy"] is None

    decision_human = _run_cli("decision", "DEC-DEMO-001", repo=repo)
    _assert_exit(decision_human, 0, label="decision human")
    _no_traceback(decision_human)
    assert "演示引擎统一通过 util.render 渲染标签" in decision_human.stdout


def test_fixture_missing_queries_exit_1_with_structured_json(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    missing = [
        ("module", "no.such.module"),
        ("symbol", "no_such_symbol_xyz"),
        ("contract", "NO-SUCH-CONTRACT"),
        ("decision", "DEC-NO-SUCH"),
        ("find", "zzzz-no-such-token-xyz"),
    ]
    for command, target in missing:
        result = _run_cli(command, target, "--json", repo=repo)
        _assert_exit(result, 1, label=f"missing {command} {target}")
        _no_traceback(result)
        data = _stdout_json(result)
        errors = _assert_failure_envelope(data, expected_code="query")
        text = _json_text(data)
        assert target in text, f"{command}: missing target {target!r} not echoed: {data!r}"
        assert any(target in err["message"] for err in errors), (
            f"{command}: missing target {target!r} not named in error message: {errors}"
        )


def test_fixture_impact_reports_dependents_contracts_decisions_tests_reminders(
    tmp_path: Path,
) -> None:
    repo = _make_fixture(tmp_path)
    result = _run_cli("impact", "src/bookfriend/demo/util.py", "--json", repo=repo)
    _assert_exit(result, 0, label="impact util.py")
    data = _stdout_json(result)
    required = {
        "targets",
        "changedFiles",
        "directDependents",
        "transitiveDependents",
        "affectedModules",
        "symbols",
        "contracts",
        "decisions",
        "tests",
        "routes",
        "tools",
        "freshness",
        "reminders",
    }
    assert set(data) >= required, required - set(data)
    assert isinstance(data["targets"], list) and data["targets"], data["targets"]
    assert any(
        "util.py" in target or target == "py:bookfriend.demo.util"
        for target in data["targets"]
    ), data["targets"]
    assert data["changedFiles"] == ["src/bookfriend/demo/util.py"], data["changedFiles"]
    for key in ("directDependents", "transitiveDependents", "affectedModules"):
        assert isinstance(data[key], list), (key, data[key])
        assert all(isinstance(item, str) and item.startswith("py:") for item in data[key]), (
            key,
            data[key],
        )
    assert "py:bookfriend.demo.core" in data["directDependents"], data["directDependents"]
    assert "py:bookfriend.demo.service" in data["transitiveDependents"], (
        data["transitiveDependents"]
    )
    assert "py:bookfriend.demo.app" in data["transitiveDependents"], (
        data["transitiveDependents"]
    )
    assert {
        "py:bookfriend.demo.util",
        "py:bookfriend.demo.core",
        "py:bookfriend.demo.service",
    } <= set(data["affectedModules"]), data["affectedModules"]
    assert isinstance(data["contracts"], list)
    assert all(isinstance(item, str) for item in data["contracts"]), data["contracts"]
    assert "DEMO-CORE" in data["contracts"], data["contracts"]
    assert isinstance(data["decisions"], list)
    assert all(isinstance(item, str) for item in data["decisions"]), data["decisions"]
    assert "DEC-DEMO-001" in data["decisions"], data["decisions"]
    assert isinstance(data["tests"], list) and data["tests"]
    for item in data["tests"]:
        assert set(item) >= {"path", "reason"}, item
        assert isinstance(item["path"], str) and item["path"], item
        assert isinstance(item["reason"], str) and item["reason"].strip(), item
    assert "tests/test_demo_core.py" in {item["path"] for item in data["tests"]}, data["tests"]
    assert isinstance(data["symbols"], list), data["symbols"]
    for symbol in data["symbols"]:
        assert isinstance(symbol, dict), symbol
        assert isinstance(symbol.get("id"), str) and symbol["id"], symbol
    assert isinstance(data["routes"], list), data["routes"]
    assert isinstance(data["tools"], list), data["tools"]
    _assert_fresh_freshness(data["freshness"])

    reminders = data["reminders"]
    assert isinstance(reminders, list) and reminders, reminders
    assert all(isinstance(item, str) and item.strip() for item in reminders), reminders
    reminder_text = "\n".join(reminders).lower()
    assert "update" in reminder_text and "check" in reminder_text, reminders
    assert any(token in reminder_text for token in ("契约", "contract")), reminders
    assert any(token in reminder_text for token in ("决策", "decision")), reminders
    assert any(token in reminder_text for token in ("测试", "test")), reminders
    assert any(token in reminder_text for token in ("验证", "verification")), reminders


def test_fixture_impact_accepts_symbol_target(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    result = _run_cli("impact", "Engine.run", "--json", repo=repo)
    _assert_exit(result, 0, label="impact Engine.run")
    data = _stdout_json(result)
    assert isinstance(data["targets"], list) and data["targets"], data["targets"]
    assert any(
        "Engine.run" in target or target == "py:bookfriend.demo.core"
        for target in data["targets"]
    ), data["targets"]
    assert "py:bookfriend.demo.core" in data["affectedModules"], data["affectedModules"]
    assert "DEMO-CORE" in data["contracts"], data["contracts"]
    assert "tests/test_demo_core.py" in {item["path"] for item in data["tests"]}, data["tests"]


def test_fixture_impact_accepts_multiple_targets(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    result = _run_cli(
        "impact",
        "src/bookfriend/demo/util.py",
        "src/bookfriend/demo/core.py",
        "--json",
        repo=repo,
    )
    _assert_exit(result, 0, label="impact multiple targets")
    data = _stdout_json(result)
    targets = data["targets"]
    assert isinstance(targets, list) and len(targets) >= 2, targets
    assert any("util.py" in target or target == "py:bookfriend.demo.util" for target in targets), (
        targets
    )
    assert any("core.py" in target or target == "py:bookfriend.demo.core" for target in targets), (
        targets
    )
    assert set(data["changedFiles"]) == {
        "src/bookfriend/demo/util.py",
        "src/bookfriend/demo/core.py",
    }, data["changedFiles"]
    assert {"py:bookfriend.demo.util", "py:bookfriend.demo.core"} <= set(
        data["affectedModules"]
    ), data["affectedModules"]
    assert "DEMO-CORE" in data["contracts"], data["contracts"]
    assert "tests/test_demo_core.py" in {item["path"] for item in data["tests"]}, data["tests"]


def test_fixture_impact_changed_uses_git_diff_and_untracked_files(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path, git=True)

    clean = _run_cli("impact", "--changed", "--json", repo=repo)
    _assert_exit(clean, 0, label="impact --changed clean tree")
    clean_data = _stdout_json(clean)
    assert clean_data["changedFiles"] == [], clean_data["changedFiles"]
    assert isinstance(clean_data["targets"], list)
    assert isinstance(clean_data["affectedModules"], list)

    util = repo / "src/bookfriend/demo/util.py"
    util.write_bytes(
        util.read_bytes() + b"\n\ndef changed_helper():\n    return 'changed'\n"
    )
    service = repo / "src/bookfriend/demo/service.py"
    service.write_bytes(service.read_bytes() + b"\n# staged change\n")
    _git(repo, "add", "src/bookfriend/demo/service.py")
    newmod = repo / "src/bookfriend/demo/newmod.py"
    newmod.write_bytes(
        b"from .util import render\n\n\ndef new_entry():\n    return render('new')\n"
    )
    env_file = repo / ".env"
    env_file.write_bytes(env_file.read_bytes() + b"\nIGNORED_SECRET=changed-env\n")
    data_file = repo / "data/secret.txt"
    data_file.write_bytes(data_file.read_bytes() + b"\nchanged-data\n")

    result = _run_cli("impact", "--changed", "--json", repo=repo)
    _assert_exit(result, 0, label="impact --changed after edits")
    data = _stdout_json(result)
    assert data["changedFiles"] == [
        "src/bookfriend/demo/newmod.py",
        "src/bookfriend/demo/service.py",
        "src/bookfriend/demo/util.py",
    ], data["changedFiles"]
    assert isinstance(data["targets"], list) and data["targets"], data["targets"]
    for key in ("directDependents", "transitiveDependents", "affectedModules"):
        assert isinstance(data[key], list), (key, data[key])
        assert all(isinstance(item, str) and item.startswith("py:") for item in data[key]), (
            key,
            data[key],
        )
    assert {
        "py:bookfriend.demo.util",
        "py:bookfriend.demo.core",
        "py:bookfriend.demo.service",
    } <= set(data["affectedModules"]), data["affectedModules"]
    assert "DEMO-CORE" in data["contracts"], data["contracts"]
    assert "DEC-DEMO-001" in data["decisions"], data["decisions"]
    assert "tests/test_demo_core.py" in {item["path"] for item in data["tests"]}, data["tests"]
    assert isinstance(data["reminders"], list) and data["reminders"]
    reminder_text = "\n".join(data["reminders"]).lower()
    assert "update" in reminder_text and "check" in reminder_text
    _assert_freshness_shape(data["freshness"])


def test_fixture_context_compiles_l0_l1_l2_l3(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    task = "修复演示引擎渲染标签 core render 的问题"
    result = _run_cli("context", "--task", task, "--json", repo=repo)
    _assert_exit(result, 0, label="context --json")
    data = _stdout_json(result)
    assert data["schemaVersion"] == 1
    assert data["task"] == task
    _assert_fresh_freshness(data["freshness"])
    assert data["warnings"] == []

    l0 = data["l0"]
    assert set(l0) >= {"contracts", "rules"}, sorted(l0)
    l0_contracts = {item["id"]: item for item in l0["contracts"]}
    assert set(l0_contracts) == {"DEMO-CORE"}, l0_contracts
    l0_core = l0_contracts["DEMO-CORE"]
    assert l0_core["title"] == "演示核心契约"
    assert l0_core["doc"] == "docs/demo.md"
    assert l0_core["heading"] == FIXTURE_DEMO_HEADING
    rules = l0["rules"]
    assert isinstance(rules, list) and rules, rules
    assert all(isinstance(rule, str) and rule.strip() for rule in rules), rules
    rules_text = "\n".join(rules).lower()
    assert "update" in rules_text and "check" in rules_text, rules
    assert ".env" in rules_text and "data" in rules_text, rules
    assert "llm" in rules_text or "模型" in rules_text, rules

    l1 = data["l1"]
    assert set(l1) >= {"contracts", "decisions", "modules"}, sorted(l1)
    l1_contracts = {item["id"]: item for item in l1["contracts"]}
    assert "DEMO-CORE" in l1_contracts, sorted(l1_contracts)
    core_entry = l1_contracts["DEMO-CORE"]
    assert core_entry["title"] == "演示核心契约"
    assert core_entry["doc"] == "docs/demo.md"
    assert core_entry["heading"] == FIXTURE_DEMO_HEADING
    assert isinstance(core_entry["reason"], str) and core_entry["reason"].strip()
    l1_decisions = {item["id"]: item for item in l1["decisions"]}
    assert "DEC-DEMO-001" in l1_decisions, sorted(l1_decisions)
    decision_entry = l1_decisions["DEC-DEMO-001"]
    assert decision_entry["title"] == "演示引擎统一通过 util.render 渲染标签"
    assert decision_entry["status"] == "accepted"
    assert isinstance(decision_entry["reason"], str) and decision_entry["reason"].strip()
    for module_entry in l1["modules"]:
        assert set(module_entry) >= {"id", "reason"}, module_entry
        assert isinstance(module_entry["id"], str) and module_entry["id"]
        assert isinstance(module_entry["reason"], str) and module_entry["reason"].strip()

    l2 = data["l2"]
    assert set(l2) >= {"files", "symbols", "tests", "commands"}, sorted(l2)
    l2_files = {item["path"]: item for item in l2["files"]}
    for path in ("src/bookfriend/demo/core.py", "src/bookfriend/demo/util.py"):
        assert path in l2_files, (path, sorted(l2_files))
        assert isinstance(l2_files[path]["reason"], str)
        assert l2_files[path]["reason"].strip()
    l2_tests = {item["path"]: item for item in l2["tests"]}
    assert "tests/test_demo_core.py" in l2_tests, sorted(l2_tests)
    assert isinstance(l2_tests["tests/test_demo_core.py"]["reason"], str)
    assert l2_tests["tests/test_demo_core.py"]["reason"].strip()
    assert isinstance(l2["symbols"], list), l2["symbols"]
    for symbol in l2["symbols"]:
        assert set(symbol) >= {"id", "qualified", "path", "line", "reason"}, symbol
        assert isinstance(symbol["line"], int) and symbol["line"] > 0, symbol
        assert symbol["reason"].strip(), symbol
    assert any(
        "render" in symbol["qualified"].lower() for symbol in l2["symbols"]
    ), l2["symbols"]
    commands = l2["commands"]
    assert isinstance(commands, list) and commands, commands
    assert all(isinstance(command, str) and command.strip() for command in commands)
    commands_text = "\n".join(commands).lower()
    assert "update" in commands_text and "check" in commands_text, commands
    assert "pytest" in commands_text, commands

    l3 = data["l3"]
    assert isinstance(l3.get("links"), list) and l3["links"], l3
    for link in l3["links"]:
        assert isinstance(link.get("label"), str) and link["label"].strip(), link
        assert isinstance(link.get("target"), str) and link["target"].strip(), link
    link_targets = [link["target"] for link in l3["links"]]
    assert any("repo-map.md" in target for target in link_targets), link_targets
    assert any("index.json" in target for target in link_targets), link_targets


def test_fixture_context_force_contract_and_file_inclusion(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    forced_contract = _run_cli(
        "context",
        "--task",
        "演示引擎渲染标签",
        "--contract",
        "DEMO-ROUTE",
        "--json",
        repo=repo,
    )
    _assert_exit(forced_contract, 0, label="context --contract")
    data = _stdout_json(forced_contract)
    assert "DEMO-ROUTE" in {item["id"] for item in data["l1"]["contracts"]}, data["l1"]
    assert "src/bookfriend/demo/app.py" in {
        item["path"] for item in data["l2"]["files"]
    }, data["l2"]["files"]
    assert "tests/acceptance/test_demo_flow.py" in {
        item["path"] for item in data["l2"]["tests"]
    }, data["l2"]["tests"]

    forced_file = _run_cli(
        "context",
        "--task",
        "完全无关的任务 zzz",
        "--file",
        "src/bookfriend/demo/app.py",
        "--json",
        repo=repo,
    )
    _assert_exit(forced_file, 0, label="context --file")
    file_data = _stdout_json(forced_file)
    assert "src/bookfriend/demo/app.py" in {
        item["path"] for item in file_data["l2"]["files"]
    }, file_data["l2"]["files"]
    assert "DEMO-ROUTE" in {
        item["id"] for item in file_data["l1"]["contracts"]
    }, file_data["l1"]


def test_fixture_context_without_match_warns_and_offers_entries(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    result = _run_cli(
        "context", "--task", "zzzz-completely-unmatched-xyz", "--json", repo=repo
    )
    _assert_exit(result, 0, label="context no match")
    data = _stdout_json(result)
    assert data["schemaVersion"] == 1
    assert data["freshness"]["indexFresh"] is True
    warnings = data["warnings"]
    assert isinstance(warnings, list) and warnings, data
    warning_text = "\n".join(str(item) for item in warnings).lower()
    assert any(
        token in warning_text
        for token in ("overview", "repo-map", "命中", "match", "no result", "无结果")
    ), warnings
    # 缺乏命中时不编造 L1/L2 内容，只保留 L0 宪法与兜底入口。
    assert data["l1"]["contracts"] == [], data["l1"]["contracts"]
    assert data["l1"]["decisions"] == [], data["l1"]["decisions"]
    assert data["l2"]["files"] == [], data["l2"]["files"]
    assert data["l2"]["tests"] == [], data["l2"]["tests"]
    l0_ids = {item["id"] for item in data["l0"]["contracts"]}
    assert "DEMO-CORE" in l0_ids, l0_ids
    targets = [link["target"] for link in data["l3"]["links"]]
    assert any(
        "repo-map" in target or "overview" in target or "index.json" in target
        for target in targets
    ), targets


def test_fixture_context_markdown_and_output_bytes_match_stdout(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    task = "演示引擎渲染标签"
    raw_plain = _run_cli_bytes("context", "--task", task, repo=repo)
    assert raw_plain.returncode == 0, (
        f"context markdown exit {raw_plain.returncode}:\n"
        f"{raw_plain.stdout.decode('utf-8', 'replace')}\n"
        f"{raw_plain.stderr.decode('utf-8', 'replace')}"
    )
    markdown = raw_plain.stdout.decode("utf-8")
    assert markdown.strip(), "Markdown context must not be empty"
    assert markdown.endswith("\n"), "Markdown context must end with a newline"
    for label in ("L0", "L1", "L2", "L3"):
        assert label in markdown, f"Markdown context missing section {label}"
    assert "DEMO-CORE" in markdown
    assert "DEC-DEMO-001" in markdown or "util.render" in markdown

    out_md = tmp_path / "context-out.md"
    raw_out = _run_cli_bytes(
        "context", "--task", task, "--output", str(out_md), repo=repo
    )
    assert raw_out.returncode == 0, raw_out.stderr.decode("utf-8", "replace")
    assert raw_out.stdout == raw_plain.stdout, (
        "--output must not change stdout; file bytes must equal stdout bytes"
    )
    assert out_md.read_bytes() == raw_plain.stdout, (
        "--output Markdown bytes must equal stdout bytes"
    )

    out_json = tmp_path / "context-out.json"
    raw_json = _run_cli_bytes(
        "context", "--task", task, "--json", "--output", str(out_json), repo=repo
    )
    assert raw_json.returncode == 0, raw_json.stderr.decode("utf-8", "replace")
    json_bytes = raw_json.stdout
    assert json_bytes.endswith(b"\n"), "JSON stdout must end with trailing newline"
    parsed = json.loads(json_bytes.decode("utf-8"))
    assert parsed["task"] == task
    assert out_json.read_bytes() == json_bytes, "--output JSON bytes must equal stdout bytes"
    assert _load_json(out_json) == parsed


def test_fixture_context_without_index_fails_cleanly(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path, update=False)
    result = _run_cli("context", "--task", "演示引擎渲染标签", "--json", repo=repo)
    _assert_exit(result, 1, label="context without index")
    _no_traceback(result)
    data = _stdout_json(result)
    errors = _assert_failure_envelope(data, expected_code="index")
    assert any(
        any(token in err["message"].lower() for token in ("index", "索引", "update"))
        for err in errors
    ), errors


def test_fixture_missing_index_queries_exit_1_with_index_error(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path, update=False)
    invocations: list[tuple[str, ...]] = [
        ("overview", "--json"),
        ("context", "--task", "演示引擎渲染标签", "--json"),
        ("impact", "src/bookfriend/demo/util.py", "--json"),
        ("find", "DEMO-CORE", "--json"),
        ("module", "py:bookfriend.demo.core", "--json"),
        ("symbol", "Engine.run", "--json"),
    ]
    for args in invocations:
        result = _run_cli(*args, repo=repo)
        _assert_exit(result, 1, label=f"missing index: {args}")
        _no_traceback(result)
        data = _stdout_json(result)
        errors = _assert_failure_envelope(data, expected_code="index")
        assert any(
            any(token in err["message"].lower() for token in ("index", "索引", "update"))
            for err in errors
        ), (args, errors)
    assert not (repo / GENERATED_REL).exists(), "missing-index errors must not create artifacts"


def test_fixture_benchmark_reports_all_cases_passed(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    result = _run_cli("benchmark", "--json", repo=repo)
    _assert_exit(result, 0, label="fixture benchmark --json")
    data = _stdout_json(result)
    assert data["schemaVersion"] == 1
    assert data["ok"] is True, data
    assert data["passed"] == 2, data
    assert data["total"] == 2, data
    assert {case["id"] for case in data["cases"]} == {
        "BENCH-DEMO-ENGINE",
        "BENCH-DEMO-ROUTE",
    }, data["cases"]
    for case in data["cases"]:
        assert case["passed"] is True, case
        assert case["missing"] == {
            "contracts": [],
            "decisions": [],
            "files": [],
            "tests": [],
        }, case

    human = _run_cli("benchmark", repo=repo)
    _assert_exit(human, 0, label="fixture benchmark human")
    _no_traceback(human)
    assert human.stdout.strip()


def test_fixture_benchmark_fails_and_names_missing_expectations(tmp_path: Path) -> None:
    repo = _make_fixture(tmp_path)
    bench_path = repo / "docs/project/benchmark-cases.json"

    def mutate(data: Any) -> None:
        data["cases"][0]["expect"]["files"].append("src/bookfriend/demo/kinds.py")

    _edit_json(bench_path, mutate)

    result = _run_cli("benchmark", "--json", repo=repo)
    _assert_exit(result, 1, label="fixture benchmark with missing expectation")
    _no_traceback(result)
    data = _stdout_json(result)
    _assert_failure_envelope(data, expected_code="benchmark")
    assert data["total"] == 2, data
    assert data["passed"] == 1, data
    by_id = {case["id"]: case for case in data["cases"]}
    failed = by_id["BENCH-DEMO-ENGINE"]
    assert failed["passed"] is False, failed
    assert failed["missing"] == {
        "contracts": [],
        "decisions": [],
        "files": ["src/bookfriend/demo/kinds.py"],
        "tests": [],
    }, failed
    assert by_id["BENCH-DEMO-ROUTE"]["passed"] is True, by_id["BENCH-DEMO-ROUTE"]

    check = _run_cli("check", "--json", repo=repo)
    _assert_exit(check, 1, label="check includes benchmark failure")
    errors = _assert_check_error_envelope(_stdout_json(check))
    assert any(err["code"] == "benchmark" for err in errors), errors
