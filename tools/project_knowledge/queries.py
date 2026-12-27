"""Read-only query and impact commands."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .artifacts import (
    DIRTY_WARNING,
    build_artifacts,
    compare_artifacts,
    freshness_from_status,
    freshness_unavailable,
    git_changed_files,
    git_dirty,
    load_disk_index,
)
from .common import SCHEMA_VERSION, CommandOutput, KnowledgeError, MultiError, error
from .indexer import build_index
from .layers import layer_summary
from .paths import (
    RepoFiles,
    glob_match,
    is_test_file,
    to_repo_rel,
    walk_repo,
)
from .registries import Registries, contract_anchor, validate_registries
from .textmatch import tokenize

IMPACT_REMINDERS = [
    "行为/接口/边界变化：更新对应 owner 文档与 docs/project/contracts.json（新增/调整锚点、代码与测试模式）。",
    "取舍变化：在 docs/project/decisions.json 追加新决策并标记被取代条目（旧条 superseded 并反向引用）。",
    "测试/验证变化：更新测试用例与 docs/verification.md §0，确认契约 tests 锚点真实存在。",
    "刷新事实层并校验：python -m tools.project_knowledge update && python -m tools.project_knowledge check。",
    "提交前确认生成物 docs/project/generated/** 已纳入变更，且没有 .env、data/、日志或临时上下文包。",
]

_FIND_RANK = {
    "contract": 0,
    "decision": 1,
    "module": 2,
    "symbol": 3,
    "test": 4,
    "file": 5,
}


def _failure(
    code: str,
    messages: list[str],
    *,
    extra: dict[str, Any] | None = None,
    text: str | None = None,
) -> CommandOutput:
    payload: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "ok": False,
        "errors": [error(code, message) for message in messages],
    }
    if extra:
        payload.update(extra)
    if text is None:
        text = "\n".join(f"[{code}] {message}" for message in messages)
    return CommandOutput(payload=payload, text=text.rstrip("\n") + "\n", exit_code=1)


def _fmt_freshness(freshness: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for warning in freshness.get("warnings", []):
        lines.append(f"  - {warning}")
    return lines


def compute_freshness(
    repo: Path, listing: RepoFiles, registries: Registries
) -> dict[str, Any]:
    """Regenerate in memory and compare with generated files on disk."""
    try:
        result = build_index(repo, registries, listing)
        generated = build_artifacts(result.index, registries)
    except KnowledgeError as exc:
        return freshness_unavailable(repo, exc.message)
    status, _errors, warnings = compare_artifacts(repo, generated)
    if git_dirty(repo):
        warnings.append(DIRTY_WARNING)
    return freshness_from_status(status, warnings)


def _prepare(
    repo: Path,
) -> tuple[RepoFiles, dict[str, Any], Registries, dict[str, Any]]:
    listing = walk_repo(repo)
    index = load_disk_index(repo)
    registries, registry_errors = validate_registries(repo, listing)
    if registry_errors:
        raise MultiError(registry_errors)
    freshness = compute_freshness(repo, listing, registries)
    return listing, index, registries, freshness


def _prepare_registries(repo: Path) -> tuple[RepoFiles, Registries]:
    listing = walk_repo(repo)
    registries, registry_errors = validate_registries(repo, listing)
    if registry_errors:
        raise MultiError(registry_errors)
    return listing, registries


# ---------------------------------------------------------------------------
# Target resolution helpers


def module_matches(index: dict[str, Any], repo: Path, target: str) -> list[dict[str, Any]]:
    """Resolve a module by ID, repo path (or suffix/directory), or module name."""
    text = target.strip()
    if not text:
        return []
    modules = index["modules"]
    hits = [item for item in modules if item["id"] == text]
    if hits:
        return hits
    hits = [item for item in modules if item["id"].lower() == text.lower()]
    if hits:
        return hits
    rel = to_repo_rel(repo, text)
    if rel is not None:
        hits = [item for item in modules if item["path"] == rel]
        if hits:
            return hits
        if rel:
            prefix = rel.rstrip("/") + "/"
            under = [item for item in modules if item["path"].startswith(prefix)]
            if under:
                return under
    hits = [item for item in modules if item["name"] == text]
    if hits:
        return hits
    if rel is not None and rel:
        hits = [item for item in modules if item["path"].endswith("/" + rel)]
        if hits:
            return hits
    hits = [
        item
        for item in modules
        if item["name"].endswith("." + text) or item["name"].endswith("/" + text)
    ]
    if hits:
        return hits
    lowered = text.lower()
    return [
        item
        for item in modules
        if lowered in item["path"].lower() or lowered in item["name"].lower()
    ]


def symbol_matches(index: dict[str, Any], target: str) -> list[dict[str, Any]]:
    """Resolve a symbol by ID, qualified name, name or substring."""
    text = target.strip()
    if not text:
        return []
    symbols = index["symbols"]
    for predicate in (
        lambda item: item["id"] == text,
        lambda item: item["id"].lower() == text.lower(),
        lambda item: item["qualified"] == text,
        lambda item: item["qualified"].lower() == text.lower(),
        lambda item: item["name"] == text,
        lambda item: item["name"].lower() == text.lower(),
    ):
        hits = [item for item in symbols if predicate(item)]
        if hits:
            return hits
    lowered = text.lower()
    return [
        item
        for item in symbols
        if lowered in item["qualified"].lower() or lowered in item["id"].lower()
    ]


def _symbol_brief(item: dict[str, Any], call_line: int | None = None) -> dict[str, Any]:
    record: dict[str, Any] = {
        "id": item["id"],
        "qualified": item["qualified"],
        "path": item["path"],
        "line": item["line"],
    }
    if call_line is not None:
        record["callLine"] = call_line
    return record


def _contract_record(contract: dict[str, Any]) -> dict[str, Any]:
    return {
        key: contract[key]
        for key in ("id", "title", "owner", "doc", "heading", "tags", "code", "tests")
    }


def contracts_for_paths(
    registries: Registries, paths: list[str], *, include_tests: bool = True
) -> list[dict[str, Any]]:
    matched: list[dict[str, Any]] = []
    for contract in registries.contracts:
        patterns = list(contract.get("code", []))
        if include_tests:
            patterns += list(contract.get("tests", []))
        if any(glob_match(pattern, path) for pattern in patterns for path in paths):
            matched.append(contract)
    return matched


def decisions_for_paths(
    registries: Registries,
    paths: list[str],
    contract_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    wanted = set(contract_ids or [])
    matched: list[dict[str, Any]] = []
    for decision in registries.decisions:
        if wanted & set(decision.get("contracts", []) or []):
            matched.append(decision)
            continue
        patterns = list(decision.get("code", []) or []) + list(
            decision.get("tests", []) or []
        )
        if any(glob_match(pattern, path) for pattern in patterns for path in paths):
            matched.append(decision)
    return matched


def _tests_for_module(
    index: dict[str, Any],
    registries: Registries,
    listing: RepoFiles,
    module_path: str,
    module_id: str | None,
) -> list[dict[str, str]]:
    tests: dict[str, str] = {}

    def add(path: str, reason: str) -> None:
        if path in tests:
            if reason not in tests[path].split("；"):
                tests[path] += "；" + reason
        else:
            tests[path] = reason

    if module_id is not None:
        for target in index["testTargets"]:
            if target["module"] == module_id:
                add(target["test"], "直接导入该模块（testTargets）")
    test_files = [path for path in listing.files if is_test_file(path)]
    for contract in contracts_for_paths(registries, [module_path], include_tests=False):
        for pattern in contract.get("tests", []):
            for path in test_files:
                if glob_match(pattern, path):
                    add(path, f"契约 {contract['id']} 的 tests 锚点")
    return [{"path": path, "reason": reason} for path, reason in sorted(tests.items())]


# ---------------------------------------------------------------------------
# overview


def command_overview(repo: Path) -> CommandOutput:
    _listing, index, registries, freshness = _prepare(repo)
    stats = index["stats"]
    layers = layer_summary(index)
    payload: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "ok": True,
        "stats": stats,
        "freshness": freshness,
        "warnings": list(freshness.get("warnings", [])),
        "modulesByLayer": {
            "python": layers["python"],
            "typescript": layers["typescript"],
        },
        "layerEdges": layers["edges"],
        "entrypoints": {
            "routes": index["routes"],
            "tools": index["tools"],
            "sourceKinds": index["sourceKinds"],
        },
        "contracts": [
            {
                "id": contract["id"],
                "title": contract["title"],
                "owner": contract["owner"],
                "doc": contract["doc"],
                "heading": contract["heading"],
                "tags": contract["tags"],
                "core": "core" in contract.get("tags", []),
            }
            for contract in registries.contracts
        ],
        "decisions": [
            {
                "id": decision["id"],
                "title": decision["title"],
                "status": decision["status"],
                "recordedOn": decision["recordedOn"],
            }
            for decision in registries.decisions
        ],
        "benchmarkCases": [
            {"id": case["id"], "task": case["task"]}
            for case in registries.benchmark_cases
        ],
    }
    lines = [
        "项目认知概览（overview）",
        "",
        f"- 规模：{stats['pythonModules']} Python 模块 / {stats['frontendModules']} 前端模块；"
        f"{stats['symbols']} 符号；{stats['calls']} 调用/引用候选边",
        f"- 入口：{stats['routes']} 路由；{stats['tools']} 工具；"
        f"{len(index['sourceKinds'])} 事件来源常量",
        f"- 测试：{stats['tests']} 文件 / {stats['testCases']} 用例",
        f"- 意图层：{stats['contracts']} 契约；{stats['decisions']} 决策；"
        f"{stats['benchmarkCases']} 基准 case",
        "",
        "模块层次：",
    ]
    for language, title in (("python", "Python"), ("typescript", "前端")):
        parts = [
            f"{item['name']} {item['modules']} 模块/{item['symbols']} 符号"
            for item in layers[language]
        ]
        lines.append(f"- {title}：" + ("；".join(parts) if parts else "（无）"))
    lines.extend(["", "契约："] + [
        f"- {contract['id']}（{'core' if contract['core'] else 'L1'}）：{contract['title']}"
        for contract in payload["contracts"]
    ] if payload["contracts"] else ["- （无）"])
    lines.extend(["", "决策："] + [
        f"- {decision['id']}（{decision['status']}）：{decision['title']}"
        for decision in payload["decisions"]
    ] if payload["decisions"] else ["- （无）"])
    lines.append("")
    lines.append(
        "新鲜度：indexFresh="
        + str(freshness["indexFresh"]).lower()
        + "，generatedFresh="
        + str(freshness["generatedFresh"]).lower()
    )
    lines.extend(_fmt_freshness(freshness))
    return CommandOutput(payload=payload, text="\n".join(lines) + "\n")


# ---------------------------------------------------------------------------
# find


def _find_score(
    q_lower: str, q_tokens: list[str], fields: list[str], primary: list[str]
) -> float:
    text = " ".join(fields).lower()
    tokens = set(tokenize(" ".join(fields)))
    matched = [token for token in q_tokens if token in tokens]
    if q_lower not in text and not matched:
        return 0.0
    score = 0.0
    if q_tokens:
        score += 50.0 * (len(matched) / len(q_tokens)) + 5.0 * len(matched)
    if q_lower in text:
        score += 80.0
    if any(q_lower == item.lower() for item in primary):
        score += 120.0
    return score


def command_find(repo: Path, query: str, kind: str | None) -> CommandOutput:
    _listing, index, registries, freshness = _prepare(repo)
    text = query.strip()
    if not text:
        return _failure("query", ["find 查询词不能为空"])
    kind = kind or "all"
    q_lower = text.lower()
    q_tokens = tokenize(text)
    module_paths = {module["path"] for module in index["modules"]}
    test_paths = {item["path"] for item in index["tests"]}
    candidates: list[tuple[float, dict[str, Any]]] = []

    def add(score: float, result: dict[str, Any]) -> None:
        if score > 0:
            candidates.append((score, result))

    if kind in {"all", "file"}:
        for path in _listing.files:
            if kind == "all" and (path in module_paths or path in test_paths):
                continue
            score = _find_score(q_lower, q_tokens, [path], [path, path.rsplit("/", 1)[-1]])
            add(score, {"kind": "file", "id": path, "path": path})
    if kind in {"all", "module"}:
        for module in index["modules"]:
            fields = [module["id"], module["name"], module["path"]]
            primary = [module["name"], module["id"], module["path"].rsplit("/", 1)[-1]]
            score = _find_score(q_lower, q_tokens, fields, primary)
            add(
                score,
                {
                    "kind": "module",
                    "id": module["id"],
                    "path": module["path"],
                    "title": module["name"],
                },
            )
    if kind in {"all", "symbol"}:
        for symbol in index["symbols"]:
            fields = [
                symbol["id"],
                symbol["name"],
                symbol["qualified"],
                symbol["module"],
                symbol["path"],
                symbol["kind"],
            ]
            primary = [symbol["name"], symbol["qualified"], symbol["id"]]
            score = _find_score(q_lower, q_tokens, fields, primary)
            add(
                score,
                {
                    "kind": "symbol",
                    "id": symbol["id"],
                    "path": symbol["path"],
                    "title": symbol["qualified"],
                },
            )
    if kind in {"all", "contract"}:
        for contract in registries.contracts:
            fields = [
                contract["id"],
                contract["title"],
                contract["owner"],
                contract["doc"],
                contract["heading"],
                " ".join(contract.get("tags", [])),
                " ".join(contract.get("code", [])),
                " ".join(contract.get("tests", [])),
            ]
            primary = [contract["id"], contract["title"]]
            score = _find_score(q_lower, q_tokens, fields, primary)
            add(
                score,
                {
                    "kind": "contract",
                    "id": contract["id"],
                    "title": contract["title"],
                },
            )
    if kind in {"all", "decision"}:
        for decision in registries.decisions:
            fields = [
                decision["id"],
                decision["title"],
                decision["status"],
                decision.get("context", ""),
                decision.get("decision", ""),
                " ".join(decision.get("consequences", []) or []),
                " ".join(decision.get("tags", []) or []),
                " ".join(decision.get("contracts", []) or []),
                " ".join(decision.get("code", []) or []),
                " ".join(decision.get("tests", []) or []),
            ]
            primary = [decision["id"], decision["title"]]
            score = _find_score(q_lower, q_tokens, fields, primary)
            add(
                score,
                {
                    "kind": "decision",
                    "id": decision["id"],
                    "title": decision["title"],
                },
            )
    if kind in {"all", "test"}:
        for test in index["tests"]:
            fields = [test["path"], " ".join(test["cases"])]
            primary = [test["path"], test["path"].rsplit("/", 1)[-1]]
            score = _find_score(q_lower, q_tokens, fields, primary)
            add(score, {"kind": "test", "id": test["path"], "path": test["path"]})

    candidates.sort(key=lambda item: (-item[0], _FIND_RANK.get(item[1]["kind"], 9), item[1]["id"]))
    total = len(candidates)
    results = [item[1] for item in candidates[:100]]
    if not results:
        return _failure(
            "query",
            [f"find 未找到匹配：{text}（kind={kind}）"],
            extra={
                "query": text,
                "kind": kind,
                "results": [],
                "total": 0,
                "freshness": freshness,
            },
        )
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "ok": True,
        "query": text,
        "kind": kind,
        "results": results,
        "total": total,
        "freshness": freshness,
    }
    lines = [f"find {text!r}（kind={kind}）：{total} 条结果" + ("，仅显示前 100 条" if total > 100 else "")]
    for result in results:
        detail = result.get("title") or result.get("path") or ""
        suffix = f" — {detail}" if detail else ""
        lines.append(f"- [{result['kind']}] {result['id']}{suffix}")
    lines.append("")
    lines.extend(_fmt_freshness(freshness))
    return CommandOutput(payload=payload, text="\n".join(lines).rstrip() + "\n")


# ---------------------------------------------------------------------------
# module


def command_module(repo: Path, target: str) -> CommandOutput:
    _listing, index, registries, freshness = _prepare(repo)
    matches = module_matches(index, repo, target)
    if not matches:
        return _failure(
            "query",
            [f"未找到模块：{target.strip()}（可用路径、模块名或模块 ID）"],
            extra={"matches": [], "freshness": freshness},
        )
    if len(matches) > 1:
        records = [
            {
                "id": item["id"],
                "language": item["language"],
                "path": item["path"],
                "name": item["name"],
            }
            for item in matches
        ]
        lines = [f"模块查询不唯一：{target.strip()}（{len(records)} 个候选）"]
        for item in records:
            lines.append(f"- {item['id']} — {item['path']}")
        lines.append("请使用路径、模块 ID 或更精确的模块名重试。")
        return _failure(
            "query",
            [f"模块查询不唯一：{target.strip()}（{len(records)} 个候选）"],
            extra={"matches": records, "freshness": freshness},
            text="\n".join(lines),
        )
    module = matches[0]
    module_id = module["id"]
    symbols = [
        item for item in index["symbols"] if item["module"] == module_id
    ]
    routes = [item for item in index["routes"] if item["file"] == module["path"]]
    tools = [item for item in index["tools"] if item["file"] == module["path"]]
    imported_by = sorted(
        item["id"]
        for item in index["modules"]
        if module_id in item["imports"]
    )
    contracts = [
        contract["id"]
        for contract in contracts_for_paths(registries, [module["path"]], include_tests=False)
    ]
    decisions = [
        decision["id"]
        for decision in decisions_for_paths(registries, [module["path"]], contracts)
    ]
    tests = _tests_for_module(index, registries, _listing, module["path"], module_id)
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "ok": True,
        "module": module,
        "importedBy": imported_by,
        "symbols": symbols,
        "routes": routes,
        "tools": tools,
        "tests": tests,
        "contracts": contracts,
        "decisions": decisions,
        "freshness": freshness,
    }
    lines = [
        f"模块 {module['id']}（{module['language']}）",
        f"- 路径：{module['path']}",
        f"- 名称：{module['name']}",
        f"- 行数：{module['lineCount']}；符号：{len(symbols)}",
        "- 索引内依赖：" + (", ".join(module["imports"]) if module["imports"] else "（无）"),
        "- 被依赖（importedBy）：" + (", ".join(imported_by) if imported_by else "（无）"),
        "",
    ]
    if symbols:
        lines.append("符号：")
        for symbol in symbols:
            lines.append(
                f"- [{symbol['kind']}] {symbol['qualified']}（{symbol['path']}:{symbol['line']}-{symbol['endLine']}）"
            )
        lines.append("")
    if routes:
        lines.append("路由：")
        for route in routes:
            lines.append(
                f"- {route['method']} {route['path']} → {route['handler']}（{route['file']}:{route['line']}）"
            )
        lines.append("")
    if tools:
        lines.append("工具：")
        for tool in tools:
            lines.append(f"- {tool['name']}（{tool['file']}:{tool['line']}）")
        lines.append("")
    if tests:
        lines.append("测试：")
        for test in tests:
            lines.append(f"- {test['path']} — {test['reason']}")
        lines.append("")
    lines.append("契约：" + (", ".join(contracts) if contracts else "（无）"))
    lines.append("决策：" + (", ".join(decisions) if decisions else "（无）"))
    lines.append("")
    lines.append(
        "新鲜度：indexFresh="
        + str(freshness["indexFresh"]).lower()
        + "，generatedFresh="
        + str(freshness["generatedFresh"]).lower()
    )
    lines.extend(_fmt_freshness(freshness))
    return CommandOutput(payload=payload, text="\n".join(lines).rstrip() + "\n")


# ---------------------------------------------------------------------------
# symbol


def command_symbol(repo: Path, query: str) -> CommandOutput:
    _listing, index, registries, freshness = _prepare(repo)
    text = query.strip()
    matches = symbol_matches(index, text)
    if not matches:
        return _failure(
            "query",
            [f"未找到符号：{text}（可用符号 ID、qualified 名或名称）"],
            extra={"matches": [], "freshness": freshness},
        )
    if len(matches) > 1:
        lines = [f"符号查询不唯一：{text}（{len(matches)} 个候选）"]
        for item in matches:
            lines.append(
                f"- {item['id']} — {item['path']}:{item['line']}（{item['kind']}）"
            )
        lines.append("请使用更精确的 qualified 名或符号 ID 重试。")
        return _failure(
            "query",
            [f"符号查询不唯一：{text}（{len(matches)} 个候选）"],
            extra={"matches": matches, "freshness": freshness},
            text="\n".join(lines),
        )
    symbol = matches[0]
    symbol_id = symbol["id"]
    symbol_by_id = {item["id"]: item for item in index["symbols"]}
    caller_lines: dict[str, int] = {}
    callee_lines: dict[str, int] = {}
    for call in index["calls"]:
        if call["to"] == symbol_id and call["from"] in symbol_by_id:
            current = caller_lines.get(call["from"])
            if current is None or call["line"] < current:
                caller_lines[call["from"]] = call["line"]
        if call["from"] == symbol_id and call["to"] in symbol_by_id:
            current = callee_lines.get(call["to"])
            if current is None or call["line"] < current:
                callee_lines[call["to"]] = call["line"]
    callers = sorted(
        (
            _symbol_brief(symbol_by_id[item], call_line)
            for item, call_line in caller_lines.items()
        ),
        key=lambda item: (item["path"], item["line"], item["id"]),
    )
    callees = sorted(
        (
            _symbol_brief(symbol_by_id[item], call_line)
            for item, call_line in callee_lines.items()
        ),
        key=lambda item: (item["path"], item["line"], item["id"]),
    )
    contracts = [
        contract["id"]
        for contract in contracts_for_paths(registries, [symbol["path"]], include_tests=False)
    ]
    decisions = [
        decision["id"]
        for decision in decisions_for_paths(registries, [symbol["path"]], contracts)
    ]
    tests = _tests_for_module(
        index, registries, _listing, symbol["path"], symbol["module"]
    )
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "ok": True,
        "symbol": symbol,
        "callers": callers,
        "callees": callees,
        "tests": tests,
        "contracts": contracts,
        "decisions": decisions,
        "freshness": freshness,
    }
    lines = [
        f"符号 {symbol['qualified']}（{symbol['kind']}）",
        f"- ID：{symbol['id']}",
        f"- 位置：{symbol['path']}:{symbol['line']}-{symbol['endLine']}",
        f"- 模块：{symbol['module']}",
        "",
        f"调用方（callers，{len(callers)}）：",
    ]
    if callers:
        for item in callers:
            lines.append(
                f"- {item['qualified']}（{item['path']}:{item['line']}，调用行 {item['callLine']}）"
            )
    else:
        lines.append("（无静态候选）")
    lines.append("")
    lines.append(f"被调用（callees，{len(callees)}）：")
    if callees:
        for item in callees:
            lines.append(
                f"- {item['qualified']}（{item['path']}:{item['line']}，调用行 {item['callLine']}）"
            )
    else:
        lines.append("（无静态候选）")
    lines.append("")
    lines.append("测试：")
    if tests:
        for test in tests:
            lines.append(f"- {test['path']} — {test['reason']}")
    else:
        lines.append("（无直接映射）")
    lines.append("")
    lines.append("契约：" + (", ".join(contracts) if contracts else "（无）"))
    lines.append("决策：" + (", ".join(decisions) if decisions else "（无）"))
    lines.append("")
    lines.append(
        "新鲜度：indexFresh="
        + str(freshness["indexFresh"]).lower()
        + "，generatedFresh="
        + str(freshness["generatedFresh"]).lower()
    )
    lines.extend(_fmt_freshness(freshness))
    return CommandOutput(payload=payload, text="\n".join(lines).rstrip() + "\n")


# ---------------------------------------------------------------------------
# contracts / contract / decisions / decision


def command_contracts(repo: Path) -> CommandOutput:
    _listing, registries = _prepare_registries(repo)
    contracts = [_contract_record(contract) for contract in registries.contracts]
    payload = {"schemaVersion": SCHEMA_VERSION, "ok": True, "contracts": contracts}
    lines = [f"契约（{len(contracts)}）"]
    for contract in contracts:
        lines.append(
            f"- {contract['id']}：{contract['title']} — {contract['doc']} § {contract['heading']}"
        )
    if not contracts:
        lines.append("（无契约）")
    return CommandOutput(payload=payload, text="\n".join(lines) + "\n")


def _match_id_or_title(
    items: list[dict[str, Any]], text: str, label: str
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    lowered = text.lower()
    for predicate in (
        lambda item: item["id"] == text,
        lambda item: item["id"].lower() == lowered,
        lambda item: item["title"] == text,
        lambda item: item["title"].lower() == lowered,
    ):
        hits = [item for item in items if predicate(item)]
        if len(hits) == 1:
            return hits[0], []
        if len(hits) > 1:
            return None, hits
    fuzzy = [
        item
        for item in items
        if lowered in item["id"].lower() or lowered in item["title"].lower()
    ]
    if len(fuzzy) == 1:
        return fuzzy[0], []
    if len(fuzzy) > 1:
        return None, fuzzy
    return None, []


def command_contract(repo: Path, query: str) -> CommandOutput:
    listing, registries = _prepare_registries(repo)
    text = query.strip()
    contract, ambiguous = _match_id_or_title(registries.contracts, text, "契约")
    if contract is None:
        if ambiguous:
            records = [
                {"id": item["id"], "title": item["title"]} for item in ambiguous
            ]
            lines = [f"契约查询不唯一：{text}（{len(records)} 个候选）"]
            lines.extend(f"- {item['id']}：{item['title']}" for item in records)
            return _failure(
                "query",
                [f"契约查询不唯一：{text}（{len(records)} 个候选）"],
                extra={"matches": records},
                text="\n".join(lines),
            )
        return _failure("query", [f"未知契约：{text}"])
    anchor = contract_anchor(registries, contract)
    if anchor is None:
        return _failure(
            "registry",
            [f"契约 {contract['id']} 的文档锚点无法解析（请先运行 check 定位）"],
        )
    test_files = [path for path in listing.files if is_test_file(path)]
    code_files = sorted(
        {
            path
            for pattern in contract["code"]
            for path in listing.files
            if glob_match(pattern, path)
        }
    )
    tests_expanded = sorted(
        {
            path
            for pattern in contract["tests"]
            for path in test_files
            if glob_match(pattern, path)
        }
    )
    decisions = [
        decision["id"]
        for decision in registries.decisions
        if contract["id"] in (decision.get("contracts", []) or [])
    ]
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "ok": True,
        "contract": contract,
        "section": {
            "doc": anchor.doc,
            "heading": anchor.heading,
            "line": anchor.line,
            "text": anchor.text,
        },
        "codeFiles": code_files,
        "testFiles": tests_expanded,
        "decisions": decisions,
    }
    lines = [
        f"契约 {contract['id']}：{contract['title']}",
        f"- 职责：{contract['owner']}",
        f"- 标签：{', '.join(contract['tags']) or '（无）'}",
        f"- 锚点：{anchor.doc} § {anchor.heading}（第 {anchor.line} 行）",
        f"- 关联决策：{', '.join(decisions) if decisions else '（无）'}",
        "",
        "## 文档节",
        "",
        anchor.text or "（该标题下没有正文）",
        "",
        "## 代码文件",
        "",
    ]
    lines.extend(f"- {path}" for path in code_files) if code_files else lines.append("（无）")
    lines.extend(["", "## 测试文件", ""])
    lines.extend(f"- {path}" for path in tests_expanded) if tests_expanded else lines.append("（无）")
    return CommandOutput(payload=payload, text="\n".join(lines).rstrip() + "\n")


def command_decisions(repo: Path) -> CommandOutput:
    _listing, registries = _prepare_registries(repo)
    decisions = list(registries.decisions)
    payload = {"schemaVersion": SCHEMA_VERSION, "ok": True, "decisions": decisions}
    lines = [f"决策（{len(decisions)}）"]
    for decision in decisions:
        lines.append(
            f"- {decision['id']}（{decision['status']}，{decision['recordedOn']}）：{decision['title']}"
        )
    if not decisions:
        lines.append("（无决策）")
    return CommandOutput(payload=payload, text="\n".join(lines) + "\n")


def command_decision(repo: Path, query: str) -> CommandOutput:
    listing, registries = _prepare_registries(repo)
    text = query.strip()
    decision, ambiguous = _match_id_or_title(registries.decisions, text, "决策")
    if decision is None:
        if ambiguous:
            records = [
                {"id": item["id"], "title": item["title"]} for item in ambiguous
            ]
            lines = [f"决策查询不唯一：{text}（{len(records)} 个候选）"]
            lines.extend(f"- {item['id']}：{item['title']}" for item in records)
            return _failure(
                "query",
                [f"决策查询不唯一：{text}（{len(records)} 个候选）"],
                extra={"matches": records},
                text="\n".join(lines),
            )
        return _failure("query", [f"未知决策：{text}"])
    test_files = [path for path in listing.files if is_test_file(path)]
    code_files = sorted(
        {
            path
            for pattern in decision.get("code", []) or []
            for path in listing.files
            if glob_match(pattern, path)
        }
    )
    tests_expanded = sorted(
        {
            path
            for pattern in decision.get("tests", []) or []
            for path in test_files
            if glob_match(pattern, path)
        }
    )
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "ok": True,
        "decision": decision,
        "contracts": list(decision.get("contracts", []) or []),
        "codeFiles": code_files,
        "testFiles": tests_expanded,
    }
    lines = [
        f"决策 {decision['id']}：{decision['title']}",
        f"- 状态：{decision['status']}（记录日 {decision['recordedOn']}）",
        f"- 标签：{', '.join(decision.get('tags', []) or []) or '（无）'}",
        f"- 关联契约：{', '.join(decision.get('contracts', []) or []) or '（无）'}",
        f"- 取代：{', '.join(decision.get('supersedes', []) or []) or '（无）'}；"
        f"被取代：{decision.get('supersededBy') or '（无）'}",
        "",
        "## 背景",
        "",
        decision["context"],
        "",
        "## 决定",
        "",
        decision["decision"],
        "",
        "## 后果",
        "",
    ]
    lines.extend(
        f"- {item}" for item in decision.get("consequences", []) or []
    ) if decision.get("consequences") else lines.append("（无）")
    lines.extend(["", "## 代码文件", ""])
    lines.extend(f"- {path}" for path in code_files) if code_files else lines.append("（无）")
    lines.extend(["", "## 测试文件", ""])
    lines.extend(f"- {path}" for path in tests_expanded) if tests_expanded else lines.append("（无）")
    return CommandOutput(payload=payload, text="\n".join(lines).rstrip() + "\n")


# ---------------------------------------------------------------------------
# impact


def _impact_text(payload: dict[str, Any]) -> str:
    lines = ["影响分析（impact）", ""]
    lines.append("目标：" + (", ".join(payload["targets"]) if payload["targets"] else "（无）"))
    lines.append(
        "变更文件："
        + (", ".join(payload["changedFiles"]) if payload["changedFiles"] else "（无）")
    )
    lines.append("")
    lines.append(
        "直接依赖方（directDependents）："
        + (", ".join(payload["directDependents"]) if payload["directDependents"] else "（无）")
    )
    lines.append(
        "传递依赖方（transitiveDependents）："
        + (", ".join(payload["transitiveDependents"]) if payload["transitiveDependents"] else "（无）")
    )
    lines.append(
        "受影响模块（affectedModules）："
        + (", ".join(payload["affectedModules"]) if payload["affectedModules"] else "（无）")
    )
    lines.append("")
    lines.append(
        "契约：" + (", ".join(payload["contracts"]) if payload["contracts"] else "（无）")
    )
    lines.append(
        "决策：" + (", ".join(payload["decisions"]) if payload["decisions"] else "（无）")
    )
    lines.append("")
    lines.append("相关符号：")
    if payload["symbols"]:
        for symbol in payload["symbols"]:
            lines.append(
                f"- {symbol['qualified']}（{symbol['path']}:{symbol['line']}）— {symbol.get('reason', '')}"
            )
    else:
        lines.append("（无）")
    lines.append("")
    lines.append("测试：")
    if payload["tests"]:
        for test in payload["tests"]:
            lines.append(f"- {test['path']} — {test['reason']}")
    else:
        lines.append("（无）")
    lines.append("")
    lines.append("路由：" + (f"{len(payload['routes'])} 条" if payload["routes"] else "（无）"))
    for route in payload["routes"]:
        lines.append(
            f"- {route['method']} {route['path']} → {route['handler']}（{route['file']}:{route['line']}）"
        )
    lines.append("工具：" + (f"{len(payload['tools'])} 个" if payload["tools"] else "（无）"))
    for tool in payload["tools"]:
        lines.append(f"- {tool['name']}（{tool['file']}:{tool['line']}）")
    lines.append("")
    lines.append("固定提醒：")
    for reminder in payload["reminders"]:
        lines.append(f"- {reminder}")
    lines.append("")
    lines.append(
        "新鲜度：indexFresh="
        + str(payload["freshness"]["indexFresh"]).lower()
        + "，generatedFresh="
        + str(payload["freshness"]["generatedFresh"]).lower()
    )
    lines.extend(_fmt_freshness(payload["freshness"]))
    return "\n".join(lines).rstrip() + "\n"


def command_impact(repo: Path, targets: list[str], changed: bool) -> CommandOutput:
    listing, index, registries, freshness = _prepare(repo)
    modules_by_id = {module["id"]: module for module in index["modules"]}
    module_by_path = {module["path"]: module for module in index["modules"]}
    # ``changedFiles`` covers both explicit target files/modules/symbols and
    # the git change set (``--changed``); all of them are searched for
    # contract/decision/test impact.
    changed_files: set[str] = set()
    targets_out: set[str] = set()
    seed_modules: set[str] = set()
    target_symbol_ids: set[str] = set()

    if changed:
        git_files = git_changed_files(repo)
        for rel in git_files:
            changed_files.add(rel)
            targets_out.add(rel)
            module = module_by_path.get(rel)
            if module is not None:
                seed_modules.add(module["id"])
    else:
        if not targets:
            raise KnowledgeError("usage", "impact 需要至少一个目标，或使用 --changed")
        for raw in targets:
            text = raw.strip()
            if not text:
                raise KnowledgeError("query", "impact 目标不能为空")
            rel = to_repo_rel(repo, text)
            if rel is not None and rel in listing.file_set:
                changed_files.add(rel)
                targets_out.add(rel)
                module = module_by_path.get(rel)
                if module is not None:
                    seed_modules.add(module["id"])
                continue
            if rel is not None and rel in listing.dir_set:
                prefix = rel + "/" if rel else ""
                under = (
                    [path for path in listing.files if path.startswith(prefix)]
                    if prefix
                    else list(listing.files)
                )
                if not under:
                    return _failure(
                        "query",
                        [f"impact 目录下没有文件：{rel}"],
                        extra={"freshness": freshness},
                    )
                for path in under:
                    changed_files.add(path)
                    module = module_by_path.get(path)
                    if module is not None:
                        seed_modules.add(module["id"])
                targets_out.add(rel or ".")
                continue
            module_hits = module_matches(index, repo, text)
            if len(module_hits) == 1:
                module = module_hits[0]
                changed_files.add(module["path"])
                targets_out.add(module["id"])
                seed_modules.add(module["id"])
                continue
            if len(module_hits) > 1:
                return _failure(
                    "query",
                    [f"impact 模块目标不唯一：{text}（{len(module_hits)} 个候选）"],
                    extra={"matches": module_hits, "freshness": freshness},
                )
            symbol_hits = symbol_matches(index, text)
            if len(symbol_hits) == 1:
                symbol = symbol_hits[0]
                changed_files.add(symbol["path"])
                targets_out.add(symbol["id"])
                seed_modules.add(symbol["module"])
                target_symbol_ids.add(symbol["id"])
                continue
            if len(symbol_hits) > 1:
                return _failure(
                    "query",
                    [f"impact 符号目标不唯一：{text}（{len(symbol_hits)} 个候选）"],
                    extra={"matches": symbol_hits, "freshness": freshness},
                )
            return _failure(
                "query",
                [f"impact 目标不存在或无法解析：{text}"],
                extra={"freshness": freshness},
            )

    reverse: dict[str, set[str]] = {}
    for module in index["modules"]:
        for dependency in module["imports"]:
            reverse.setdefault(dependency, set()).add(module["id"])
    direct = set()
    for seed in seed_modules:
        direct |= reverse.get(seed, set())
    direct -= seed_modules
    transitive: set[str] = set()
    frontier = set(direct)
    while frontier:
        next_frontier: set[str] = set()
        for module_id in frontier:
            for dependent in reverse.get(module_id, set()):
                if dependent in seed_modules or dependent in direct or dependent in transitive:
                    continue
                next_frontier.add(dependent)
        transitive |= next_frontier
        frontier = next_frontier
    affected = seed_modules | direct | transitive

    affected_paths = {
        modules_by_id[module_id]["path"]
        for module_id in affected
        if module_id in modules_by_id
    }
    search_paths = changed_files | affected_paths
    matched_contracts = contracts_for_paths(
        registries, sorted(search_paths), include_tests=True
    )
    contract_ids = [contract["id"] for contract in matched_contracts]
    matched_decisions = decisions_for_paths(
        registries, sorted(search_paths), contract_ids
    )
    decision_ids = [decision["id"] for decision in matched_decisions]

    test_files = [path for path in listing.files if is_test_file(path)]
    tests: dict[str, str] = {}

    def add_test(path: str, reason: str) -> None:
        if path in tests:
            if reason not in tests[path].split("；"):
                tests[path] += "；" + reason
        else:
            tests[path] = reason

    for contract in matched_contracts:
        for pattern in contract.get("tests", []):
            for path in test_files:
                if glob_match(pattern, path):
                    add_test(path, f"契约 {contract['id']} 的 tests 锚点")
    for target in index["testTargets"]:
        if target["module"] in affected:
            add_test(target["test"], f"直接导入受影响模块 {target['module']}")

    symbol_by_id = {item["id"]: item for item in index["symbols"]}
    relevant_symbols: dict[str, str] = {}

    def add_symbol(symbol_id: str, reason: str) -> None:
        symbol = symbol_by_id.get(symbol_id)
        if symbol is None:
            return
        if symbol_id in relevant_symbols:
            if reason not in relevant_symbols[symbol_id].split("；"):
                relevant_symbols[symbol_id] += "；" + reason
        else:
            relevant_symbols[symbol_id] = reason

    for symbol_id in sorted(target_symbol_ids):
        add_symbol(symbol_id, "目标符号")
    for module_id in sorted(seed_modules):
        for symbol in index["symbols"]:
            if symbol["module"] == module_id:
                add_symbol(symbol["id"], f"目标/变更模块内符号（{module_id}）")
    for target_symbol in target_symbol_ids:
        for call in index["calls"]:
            if call["to"] == target_symbol and call["from"] in symbol_by_id:
                add_symbol(call["from"], f"直接调用目标符号 {target_symbol}")
    symbols_out = []
    for symbol_id, reason in relevant_symbols.items():
        record = dict(symbol_by_id[symbol_id])
        record["reason"] = reason
        symbols_out.append(record)
    symbols_out.sort(key=lambda item: (item["path"], item["line"], item["id"]))

    routes = [
        route for route in index["routes"] if route["file"] in affected_paths
    ]
    tools = [tool for tool in index["tools"] if tool["file"] in affected_paths]
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "ok": True,
        "targets": sorted(targets_out),
        "changedFiles": sorted(changed_files),
        "directDependents": sorted(direct),
        "transitiveDependents": sorted(transitive),
        "affectedModules": sorted(affected),
        "symbols": symbols_out,
        "contracts": contract_ids,
        "decisions": decision_ids,
        "tests": [{"path": path, "reason": reason} for path, reason in sorted(tests.items())],
        "routes": routes,
        "tools": tools,
        "freshness": freshness,
        "reminders": list(IMPACT_REMINDERS),
    }
    return CommandOutput(payload=payload, text=_impact_text(payload))
