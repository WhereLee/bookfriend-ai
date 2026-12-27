"""Generated artifact rendering, freshness checks and atomic writes."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from . import GENERATOR, SCHEMA_VERSION
from .common import KnowledgeError
from .fingerprint import sha256_text
from .layers import layer_summary
from .paths import (
    GENERATED_DIR,
    GENERATED_FILES,
    is_sensitive,
    normalize_newlines,
    read_repo_text,
)
from .registries import Registries

INDEX_REL = GENERATED_FILES[0]
REPO_MAP_REL = GENERATED_FILES[1]
MANIFEST_REL = GENERATED_FILES[2]
OUTPUT_RELS = (INDEX_REL, REPO_MAP_REL, MANIFEST_REL)


def dumps_json(payload: Any) -> str:
    """Deterministic UTF-8 JSON text with a trailing newline."""
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _manifest(index: dict[str, Any], index_text: str, map_text: str) -> dict[str, Any]:
    return {
        "schemaVersion": SCHEMA_VERSION,
        "generator": dict(GENERATOR),
        "sourceFingerprint": index["sourceFingerprint"],
        "inputs": index["inputs"],
        "artifacts": {
            "index.json": {"sha256": sha256_text(index_text)},
            "repo-map.md": {"sha256": sha256_text(map_text)},
        },
    }


def build_artifacts(index: dict[str, Any], registries: Registries) -> dict[str, str]:
    """Return ``{repo-relative path: text}`` for the three generated files."""
    index_text = dumps_json(index)
    map_text = render_repo_map(index, registries)
    manifest_text = dumps_json(_manifest(index, index_text, map_text))
    return {
        INDEX_REL: index_text,
        REPO_MAP_REL: map_text,
        MANIFEST_REL: manifest_text,
    }


def _cell(value: Any) -> str:
    text = str(value).replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ")
    return text.replace("|", "\\|")


def _code(value: Any) -> str:
    text = _cell(value)
    if "`" in text:
        return f"`` {text} ``"
    return f"`{text}`"


def _join_ids(values: list[str]) -> str:
    return "、".join(_code(value) for value in values) if values else "—"


def _module_display_names(index: dict[str, Any]) -> dict[str, str]:
    names: dict[str, str] = {}
    for module in index["modules"]:
        if module["language"] == "python":
            names[module["id"]] = module["name"]
        else:
            names[module["id"]] = _ts_short_name(module["name"])
    return names


def _ts_short_name(name: str) -> str:
    if name.startswith("frontend/src/"):
        return name[len("frontend/src/") :]
    return name


def render_repo_map(index: dict[str, Any], registries: Registries) -> str:
    """Render the deterministic human/agent readable project map."""
    stats = index["stats"]
    lines: list[str] = []
    add = lines.append
    add("# 项目地图（Project Knowledge Repo Map）")
    add("")
    add(
        "> 自动生成，请勿手改：运行 `python -m tools.project_knowledge update` 重建。"
        " 事实层为 `index.json`，意图层为 `docs/project/contracts.json` 与 "
        "`decisions.json`，更新协议见 `docs/project/README.md` §6。"
    )
    add("")
    add(
        f"- 来源指纹：`{index['sourceFingerprint']}`（输入 {index['inputs']['count']} 个文件；"
        "换行归一、相对 POSIX 路径、无时间戳/绝对路径/提交号）"
    )
    add("- 生成物：`index.json`（机器可读事实）、`repo-map.md`（本文件）、`manifest.json`（指纹与 SHA-256）")
    add("")

    add("## 1. 规模")
    add("")
    add("| 指标 | 数量 |")
    add("|---|---:|")
    labels = [
        ("Python 模块", "pythonModules"),
        ("前端模块", "frontendModules"),
        ("模块合计", "modules"),
        ("符号（函数/类/方法/TS 声明）", "symbols"),
        ("调用/引用候选边", "calls"),
        ("HTTP 路由", "routes"),
        ("工具定义", "tools"),
        ("测试文件", "tests"),
        ("测试用例/标题", "testCases"),
        ("契约", "contracts"),
        ("决策", "decisions"),
        ("理解基准 case", "benchmarkCases"),
    ]
    for label, key in labels:
        add(f"| {label} | {stats[key]} |")
    add("")

    summary = layer_summary(index)
    symbol_counts: dict[str, int] = {}
    for symbol in index["symbols"]:
        symbol_counts[symbol["module"]] = symbol_counts.get(symbol["module"], 0) + 1
    display_names = _module_display_names(index)

    add("## 2. 层间依赖")
    add("")
    add("依赖边来自索引内模块的直接 import（外部包不计）；同层与跨层均列出。")
    add("")
    for language, title in (("python", "Python"), ("typescript", "前端")):
        layers = summary[language]
        add(f"### {title}（{sum(item['modules'] for item in layers)} 模块 / "
            f"{sum(item['symbols'] for item in layers)} 符号）")
        add("")
        if layers:
            add("| 层 | 模块数 | 符号数 |")
            add("|---|---:|---:|")
            for item in layers:
                add(f"| `{item['name']}` | {item['modules']} | {item['symbols']} |")
        else:
            add("（无）")
        add("")
        edges = summary["edges"][language]
        if edges:
            add("| 源层 | 目标层 | 模块依赖边数 |")
            add("|---|---|---:|")
            for edge in edges:
                add(f"| `{edge['from']}` | `{edge['to']}` | {edge['count']} |")
        else:
            add("（无索引内依赖边）")
        add("")

    add("## 3. 入口与对外面")
    add("")
    routes = index["routes"]
    add(f"### 3.1 HTTP 路由（{len(routes)}）")
    add("")
    if routes:
        add("| 方法 | 路径 | 处理器 | 位置 |")
        add("|---|---|---|---|")
        for route in routes:
            location = f"{route['file']}:{route['line']}"
            add(
                f"| {route['method']} | {_code(route['path'])} | `{_cell(route['handler'])}` | "
                f"{_code(location)} |"
            )
    else:
        add("（未扫描到 `@<obj>.<get|post|put|patch|delete|options|head>(\"...\")` 装饰器路由）")
    add("")
    tools = index["tools"]
    add(f"### 3.2 工具定义（{len(tools)}）")
    add("")
    if tools:
        add("| 工具名 | 模块 | 位置 |")
        add("|---|---|---|")
        for tool in tools:
            location = f"{tool['file']}:{tool['line']}"
            add(
                f"| `{_cell(tool['name'])}` | `{_cell(tool['module'])}` | "
                f"{_code(location)} |"
            )
    else:
        add("（未扫描到 `ToolDefinition(name=...)` / `ToolSpec(name=...)`）")
    add("")
    kinds = index["sourceKinds"]
    add(f"### 3.3 事件来源常量（{len(kinds)}）")
    add("")
    if kinds:
        for item in kinds:
            values = "、".join(f"`{_cell(value)}`" for value in item["values"])
            location = f"{item['path']}:{item['line']}"
            add(
                f"- `{item['constant']}`（`{item['module']}`，"
                f"{_code(location)}）：{values or '（空集合）'}"
            )
    else:
        add("（未扫描到模块级 `*_SOURCE_KINDS` 字符串集合常量）")
    add("")

    add("## 4. 模块地图")
    add("")
    add(
        "每条为 `路径`（`name`，符号数）→ 索引内直接依赖的模块名；"
        "无 `→` 表示没有索引内依赖。完整字段见 `index.json`。"
    )
    add("")
    for language, title in (("python", "Python"), ("typescript", "前端")):
        add(f"### 4.{'1' if language == 'python' else '2'} {title}模块")
        add("")
        layer_names = [item["name"] for item in summary[language]]
        for layer in layer_names:
            members = [
                module for module in index["modules"]
                if module["language"] == language
                and (
                    (
                        language == "python"
                        and _layer_of_py(module["name"], module["path"]) == layer
                    )
                    or (language == "typescript" and _layer_of_ts(module["path"]) == layer)
                )
            ]
            members.sort(key=lambda item: item["path"])
            add(f"#### `{layer}`（{len(members)} 模块）")
            add("")
            for module in members:
                imports = [
                    display_names.get(target, target) for target in module["imports"]
                ]
                suffix = " → " + ", ".join(f"`{name}`" for name in imports) if imports else ""
                add(
                    f"- `{module['path']}`（`{module['name']}`，"
                    f"{symbol_counts.get(module['id'], 0)} 符号）{suffix}"
                )
            add("")

    add("## 5. 测试概览")
    add("")
    add(
        f"共 {stats['tests']} 个测试文件、{stats['testCases']} 个用例/标题；"
        "映射仅来自测试文件直接导入的索引内模块（`index.testTargets`）与契约的 `tests` 锚点。"
    )
    add("")
    by_kind: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for test in index["tests"]:
        by_kind.setdefault((test["language"], test["kind"]), []).append(test)
    add("| 语言 | 类型 | 文件数 | 用例数 |")
    add("|---|---|---:|---:|")
    for (language, kind), items in sorted(by_kind.items()):
        add(
            f"| {language} | {kind} | {len(items)} | "
            f"{sum(len(item['cases']) for item in items)} |"
        )
    add("")
    targets_by_test: dict[str, list[str]] = {}
    for target in index["testTargets"]:
        targets_by_test.setdefault(target["test"], []).append(target["module"])
    add("| 测试文件 | 类型 | 用例数 | 直接导入的索引模块 |")
    add("|---|---|---:|---|")
    for test in index["tests"]:
        mapped = targets_by_test.get(test["path"], [])
        names = ", ".join(f"`{display_names.get(item, item)}`" for item in mapped)
        add(
            f"| {_code(test['path'])} | {test['language']} / {test['kind']} | "
            f"{len(test['cases'])} | {names or '—'} |"
        )
    add("")

    add("## 6. 契约索引")
    add("")
    contracts = registries.contracts
    if contracts:
        decisions_by_contract: dict[str, list[str]] = {}
        for decision in registries.decisions:
            for contract_id in decision.get("contracts", []) or []:
                decisions_by_contract.setdefault(contract_id, []).append(decision["id"])
        add("| ID | 标题 | 级别 | 职责 | 文档锚点 | 标签 | code/tests 模式 | 关联决策 |")
        add("|---|---|---|---|---|---|---|---|")
        for contract in contracts:
            tags = list(contract.get("tags", []))
            level = "core + L1" if "core" in tags else "L1"
            anchor = f"{contract['doc']} § {contract['heading']}"
            add(
                f"| `{contract['id']}` | {_cell(contract['title'])} | {level} | "
                f"{_cell(contract['owner'])} | {_cell(anchor)} | "
                f"{_cell(', '.join(tags))} | {len(contract['code'])} / {len(contract['tests'])} | "
                f"{_join_ids(sorted(decisions_by_contract.get(contract['id'], [])))} |"
            )
    else:
        add("（无契约）")
    add("")
    add("契约正文不复制进生成物：以 `doc` + `heading` 定位，用 `python -m tools.project_knowledge contract <id>` 查看文档节与展开后的代码/测试文件。")
    add("")

    add("## 7. 决策索引")
    add("")
    decisions = registries.decisions
    if decisions:
        add("| ID | 标题 | 状态 | 记录日 | 关联契约 | 取代关系 | code/tests 模式 | 标签 |")
        add("|---|---|---|---|---|---|---|---|")
        for decision in decisions:
            relations: list[str] = []
            if decision.get("supersedes"):
                relations.append("取代 " + ", ".join(decision["supersedes"]))
            if decision.get("supersededBy"):
                relations.append("被 " + decision["supersededBy"] + " 取代")
            add(
                f"| `{decision['id']}` | {_cell(decision['title'])} | {decision['status']} | "
                f"{decision['recordedOn']} | {_join_ids(decision.get('contracts', []) or [])} | "
                f"{_cell('；'.join(relations)) if relations else '—'} | "
                f"{len(decision.get('code', []) or [])} / {len(decision.get('tests', []) or [])} | "
                f"{_cell(', '.join(decision.get('tags', []) or [])) or '—'} |"
            )
    else:
        add("（无决策记录）")
    add("")

    add("## 8. 理解基准")
    add("")
    cases = registries.benchmark_cases
    if cases:
        add("| ID | 任务 | 期望契约 | 期望决策 | 期望文件 | 期望测试 |")
        add("|---|---|---|---|---|---|")
        for case in cases:
            expect = case["expect"]
            add(
                f"| `{case['id']}` | {_cell(case['task'])} | "
                f"{_join_ids(expect.get('contracts', []))} | "
                f"{_join_ids(expect.get('decisions', []))} | "
                f"{_join_ids(expect.get('files', []))} | "
                f"{_join_ids(expect.get('tests', []))} |"
            )
    else:
        add("（无基准 case）")
    add("")
    add("基准只衡量 `context --task` 的确定性检索覆盖（L1 契约/决策、L2 文件/测试），不代表真实模型答题质量。")
    add("")

    add("## 9. 更新协议")
    add("")
    add("每次改动代码、测试、契约、决策或影响生成物的配置后，按顺序完成：")
    add("")
    add("1. **相关更新**：行为/接口/边界变化 → 更新对应 owner 文档与 `docs/project/contracts.json`；取舍变化 → 追加 `docs/project/decisions.json`（旧条标 `superseded`）；测试/验证变化 → 更新测试与 `docs/verification.md`；重要任务 → 更新 `benchmark-cases.json`。")
    add("2. **刷新事实层**：`python -m tools.project_knowledge update`（重建本目录三个生成物并全量校验；失败不写入）。")
    add("3. **校验**：`python -m tools.project_knowledge check`，再按改动面运行相关测试（`pytest`、`pnpm test`/`pnpm lint` 等）。")
    add("4. **提交前**：`git status` 确认生成物已纳入本次变更且没有 `.env`/`data/`/日志/临时上下文包；`git diff --check`。")
    add("")
    add("- 只读校验/CI：`python -m tools.project_knowledge check [--json]`；CI `knowledge` job 运行 `check`。")
    add("- 定位与影响：`find`、`module`、`symbol`、`impact <path-or-symbol>`、`impact --changed`；任务上下文：`python -m tools.project_knowledge context --task \"<任务>\" --output <仓库外路径>`。")
    add("- 生成物不含时间戳、绝对路径或 git 提交号，Windows/Linux 输出一致（换行归一为 LF）；禁止手改，`check` 以逐字节（换行归一）比对新鲜度。")
    add("")

    add("## 10. 已知边界")
    add("")
    add("- **静态索引，不是程序分析器**：Python 调用边基于 AST 名字/导入/类方法/局部变量类型推断；前端是声明/导入/词法调用与 JSX 引用匹配（非 TS 类型检查器）。动态分派、反射、HOC、重导出链、模板字符串内的调用可能漏边。")
    add("- **契约与决策靠人维护**：`check` 能验证 schema、锚点、模式命中、引用、链接、基准与生成物新鲜度，不能判断“新行为是否应该登记契约”或测试断言是否足够。")
    add("- **测试映射基于直接导入**：辅助模块/全局 setup/动态导入不会自动关联；跨层 E2E 通过契约 `tests` 显式登记；`testTargets` 不是覆盖率证明。")
    add("- **不索引敏感或生成数据**：`.env`、`data/`、`logs/`、`node_modules`、`src/bookfriend/local/web/` 构建产物与缓存不进入事实层；`frontend/e2e/fixture_server.py` 只作为测试文件出现在指纹/测试清单，不产模块符号。")
    add("- **匹配是词面检索**：`context`/`find` 基于 ASCII 词与中文二元组，不理解同义词/隐式语义；拿到包后仍须阅读链接的精确代码/文档并用测试验证。")
    return "\n".join(lines) + "\n"


def _layer_of_py(module_name: str, rel_path: str = "") -> str:
    from .layers import python_layer

    return python_layer(module_name, rel_path)


def _layer_of_ts(rel_path: str) -> str:
    from .layers import typescript_layer

    return typescript_layer(rel_path)


def read_existing_text(path: Path) -> tuple[str | None, bool]:
    """Return ``(normalised text | None, exists)`` for a generated artifact."""
    if not path.is_file():
        return None, False
    try:
        raw = path.read_bytes()
    except OSError:
        return None, True
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None, True
    return normalize_newlines(text), True


def compare_artifacts(
    repo: Path, generated: dict[str, str]
) -> tuple[dict[str, bool], list[dict[str, str]], list[str]]:
    """Compare existing generated files with in-memory output.

    Returns ``(status_by_rel, errors, warnings)``.
    """
    status: dict[str, bool] = {}
    errors: list[dict[str, str]] = []
    warnings: list[str] = []
    for rel in OUTPUT_RELS:
        existing, exists = read_existing_text(repo / rel)
        ok = exists and existing == normalize_newlines(generated[rel])
        status[rel] = ok
        if ok:
            continue
        if not exists:
            message = f"缺少生成物 {rel}；请运行 python -m tools.project_knowledge update"
        else:
            message = (
                f"生成物已过期：{rel}（与当前源码/注册表不一致）；"
                "请运行 python -m tools.project_knowledge update"
            )
        errors.append({"code": "freshness", "message": message})
        warnings.append(message)
    return status, errors, warnings


def git_dirty(repo: Path) -> bool:
    """True when the git worktree has staged/unstaged/untracked changes."""
    if not (repo / ".git").exists():
        return False
    try:
        completed = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=normal"],
            capture_output=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if completed.returncode != 0:
        return False
    return bool(completed.stdout.strip())


def git_changed_files(repo: Path) -> list[str]:
    """Changed tracked files vs HEAD plus untracked non-ignored files.

    Uses ``git diff HEAD --name-only -z`` (staged + unstaged), falling back to
    separate worktree/index diffs when HEAD does not exist yet, then
    ``git ls-files --others --exclude-standard -z``. Sensitive paths are
    filtered out; the result is sorted and de-duplicated.
    """
    if not (repo / ".git").exists():
        raise KnowledgeError("query", "无法读取 git 变更：仓库没有 .git（不是 git 仓库）")

    def run(args: list[str]) -> subprocess.CompletedProcess[bytes] | None:
        try:
            return subprocess.run(
                ["git", "-C", str(repo), *args],
                capture_output=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None

    chunks: list[bytes] = []
    diff_ok = False
    head = run(["diff", "HEAD", "--name-only", "-z"])
    if head is not None and head.returncode == 0:
        diff_ok = True
        chunks.append(head.stdout)
    else:
        worktree = run(["diff", "--name-only", "-z"])
        staged = run(["diff", "--cached", "--name-only", "-z"])
        if worktree is not None and worktree.returncode == 0:
            diff_ok = True
            chunks.append(worktree.stdout)
        if staged is not None and staged.returncode == 0:
            diff_ok = True
            chunks.append(staged.stdout)
    others = run(["ls-files", "--others", "--exclude-standard", "-z"])
    if others is not None and others.returncode == 0:
        diff_ok = True
        chunks.append(others.stdout)
    if not diff_ok:
        raise KnowledgeError("query", "无法读取 git 变更：git 命令执行失败")

    files: set[str] = set()
    for chunk in chunks:
        for raw in chunk.split(b"\0"):
            if not raw:
                continue
            rel = raw.decode("utf-8", errors="replace").replace("\\", "/")
            while rel.startswith("./"):
                rel = rel[2:]
            if not rel or rel.startswith(".git/"):
                continue
            if is_sensitive(rel):
                continue
            files.add(rel)
    return sorted(files)


DIRTY_WARNING = (
    "工作树有未提交改动或未跟踪文件：生成物只反映当前工作树内容，"
    "提交前请运行 update 与 check 并确认生成物已纳入变更。"
)


def freshness_from_status(
    status: dict[str, bool], warnings: list[str], *, generated: bool = True
) -> dict[str, Any]:
    index_fresh = bool(status.get(INDEX_REL)) and bool(status.get(MANIFEST_REL))
    generated_fresh = bool(generated) and all(status.get(rel, False) for rel in OUTPUT_RELS)
    return {
        "indexFresh": index_fresh,
        "generatedFresh": generated_fresh,
        "warnings": list(warnings),
    }


def freshness_unavailable(repo: Path, message: str) -> dict[str, Any]:
    warnings = [f"无法重新生成/校验生成物：{message}"]
    if git_dirty(repo):
        warnings.append(DIRTY_WARNING)
    return {"indexFresh": False, "generatedFresh": False, "warnings": warnings}


def atomic_write_text(path: Path, text: str) -> None:
    """Write UTF-8 LF text atomically (temp file in the same directory)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    handle, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def write_generated(repo: Path, generated: dict[str, str]) -> tuple[list[str], list[str]]:
    """Write only changed artifacts; returns ``(written, unchanged)``."""
    written: list[str] = []
    unchanged: list[str] = []
    for rel in OUTPUT_RELS:
        existing, exists = read_existing_text(repo / rel)
        if exists and existing == normalize_newlines(generated[rel]):
            unchanged.append(rel)
            continue
        atomic_write_text(repo / rel, generated[rel])
        written.append(rel)
    return written, unchanged


def load_disk_index(repo: Path) -> dict[str, Any]:
    """Read and minimally validate ``docs/project/generated/index.json``."""
    path = repo / INDEX_REL
    if not path.is_file():
        raise KnowledgeError(
            "index",
            f"索引缺失：{INDEX_REL}；请先运行 python -m tools.project_knowledge update",
        )
    try:
        text = read_repo_text(repo, INDEX_REL)
        payload = json.loads(text)
    except (KnowledgeError, json.JSONDecodeError) as exc:
        raise KnowledgeError(
            "index", f"索引不可读或不是合法 JSON：{INDEX_REL}"
        ) from exc
    if not isinstance(payload, dict) or payload.get("schemaVersion") != SCHEMA_VERSION:
        raise KnowledgeError("index", f"索引格式不受支持：{INDEX_REL}（schemaVersion 必须为 1）")
    for key in ("modules", "symbols", "calls", "routes", "tools", "sourceKinds", "tests"):
        if not isinstance(payload.get(key), list):
            raise KnowledgeError("index", f"索引缺少或损坏字段：{key}")
    if not isinstance(payload.get("stats"), dict):
        raise KnowledgeError("index", "索引缺少或损坏字段：stats")
    return payload


def ensure_generated_dir(repo: Path) -> Path:
    path = repo / GENERATED_DIR
    path.mkdir(parents=True, exist_ok=True)
    return path
