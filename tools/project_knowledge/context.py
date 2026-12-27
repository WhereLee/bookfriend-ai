"""Task context compilation (L0-L3) and deterministic retrieval benchmark."""

from __future__ import annotations

from typing import Any

from . import SCHEMA_VERSION
from .paths import glob_match, is_test_file
from .registries import Registries
from .textmatch import (
    STOP_ASCII,
    ascii_tokens,
    merge_token_weights,
    path_tokens,
    pattern_weights,
    score_token_docs,
    token_idf,
    tokenize,
)

MAX_CONTRACTS = 6
MAX_DECISIONS = 6
MAX_MODULES = 5
MAX_SYMBOLS = 8

L0_RULES = [
    "每次编码后：更新相关契约/决策/测试/验证快照，并运行 "
    "`python -m tools.project_knowledge update` 与 "
    "`python -m tools.project_knowledge check`。",
    "不提交 `.env`、`data/`、日志或临时上下文包；只读命令不得写仓库（`--output` 除外）。",
    "自动测试不调用真实付费 LLM（使用 fake/scripted/本机回环）；不联网。",
    "不手改构建产物（`src/bookfriend/local/web/`）；前端改动必须经 `pnpm build` 同步。",
    "不手改 `docs/project/generated/**`：事实层由 `update` 重建，契约/决策由人维护并带出处。",
]


def _merge_reason(existing: str, extra: str) -> str:
    if not existing:
        return extra
    if extra in existing.split("；"):
        return existing
    return f"{existing}；{extra}"


def _contract_doc_weights(contract: dict[str, Any]) -> dict[str, float]:
    fields: list[tuple[str, float]] = [
        (contract["id"], 5.0),
        (contract["title"], 3.0),
        (contract["heading"], 2.0),
        (contract.get("owner", ""), 0.8),
    ]
    for tag in contract.get("tags", []):
        fields.append((tag, 3.2))
    weights = merge_token_weights(fields)
    for pattern in contract.get("code", []):
        for token, weight in pattern_weights(pattern).items():
            if weight > weights.get(token, 0.0):
                weights[token] = weight
    return weights


def _decision_doc_weights(decision: dict[str, Any]) -> dict[str, float]:
    fields: list[tuple[str, float]] = [
        (decision["id"], 5.0),
        (decision["title"], 3.0),
        (decision.get("decision", ""), 2.5),
        (decision.get("context", ""), 1.3),
        (" ".join(decision.get("consequences", []) or []), 1.3),
        (" ".join(decision.get("tags", []) or []), 3.2),
        (" ".join(decision.get("contracts", []) or []), 3.0),
    ]
    weights = merge_token_weights(fields)
    for key in ("code", "tests"):
        for pattern in decision.get(key, []) or []:
            for token, weight in pattern_weights(pattern).items():
                scaled = weight * 0.8
                if scaled > weights.get(token, 0.0):
                    weights[token] = scaled
    return weights


def _module_doc_weights(module: dict[str, Any]) -> tuple[dict[str, float], set[str]]:
    if module["language"] == "python":
        leaf = module["name"].split(".")[-1]
        name_text = module["name"]
    else:
        leaf = module["path"].rsplit("/", 1)[-1].rsplit(".", 1)[0]
        name_text = module["name"]
    leaf_tokens = set(path_tokens(leaf))
    weights: dict[str, float] = {}
    for token in path_tokens(name_text):
        weights[token] = max(weights.get(token, 0.0), 3.0 if token in leaf_tokens else 1.5)
    for token in path_tokens(module["path"]):
        weights[token] = max(weights.get(token, 0.0), 3.0 if token in leaf_tokens else 1.2)
    return weights, leaf_tokens


def _lexical_contracts(
    task: str,
    task_tokens: list[str],
    registries: Registries,
) -> list[tuple[float, list[str], dict[str, Any]]]:
    contracts = registries.contracts
    docs = [_contract_doc_weights(item) for item in contracts]
    idf = token_idf(docs)
    scored = score_token_docs(task_tokens, docs, idf)
    task_lower = task.lower()
    ranked: list[tuple[float, list[str], dict[str, Any]]] = []
    for index, contract in enumerate(contracts):
        score, matched = scored[index]
        bonus: list[str] = []
        if contract["id"].lower() in task_lower:
            score += 10.0
            bonus.append("命中 ID")
        title = str(contract.get("title", "")).lower()
        if len(title) >= 2 and title in task_lower:
            score += 6.0
            bonus.append("命中标题")
        if score > 0:
            ranked.append((score, matched + bonus, contract))
    ranked.sort(key=lambda item: (-item[0], item[2]["id"]))
    return ranked


def _lexical_decisions(
    task: str,
    task_tokens: list[str],
    registries: Registries,
) -> list[tuple[float, list[str], dict[str, Any]]]:
    decisions = registries.decisions
    docs = [_decision_doc_weights(item) for item in decisions]
    idf = token_idf(docs)
    scored = score_token_docs(task_tokens, docs, idf)
    task_lower = task.lower()
    ranked: list[tuple[float, list[str], dict[str, Any]]] = []
    for index, decision in enumerate(decisions):
        score, matched = scored[index]
        if decision["id"].lower() in task_lower:
            score += 10.0
            matched = matched + ["命中 ID"]
        title = str(decision.get("title", "")).lower()
        if len(title) >= 2 and title in task_lower:
            score += 6.0
            matched = matched + ["命中标题"]
        if score > 0:
            ranked.append((score, matched, decision))
    ranked.sort(key=lambda item: (-item[0], item[2]["id"]))
    return ranked


def _lexical_modules(
    task_tokens: list[str], index: dict[str, Any]
) -> list[tuple[float, list[str], dict[str, Any]]]:
    modules = index["modules"]
    docs: list[dict[str, float]] = []
    leaf_sets: list[set[str]] = []
    for module in modules:
        weights, leaf = _module_doc_weights(module)
        docs.append(weights)
        leaf_sets.append(leaf)
    idf = token_idf(docs)
    usable = [
        token
        for token in task_tokens
        if token not in STOP_ASCII and len(token) >= 2 and not token.isdigit()
    ]
    scored = score_token_docs(usable, docs, idf)
    ranked: list[tuple[float, list[str], dict[str, Any]]] = []
    for position, module in enumerate(modules):
        score, matched = scored[position]
        strong = [token for token in matched if token in leaf_sets[position]]
        if score > 0 and strong:
            ranked.append((score, strong, module))
    ranked.sort(key=lambda item: (-item[0], item[2]["id"]))
    return ranked


def _match_symbols(
    task: str, task_ascii: list[str], index: dict[str, Any]
) -> list[tuple[float, list[str], dict[str, Any]]]:
    task_lower = task.lower()
    usable = [
        token
        for token in task_ascii
        if token not in STOP_ASCII and len(token) >= 2 and not token.isdigit()
    ]
    usable_set = set(usable)
    scored: list[tuple[float, list[str], dict[str, Any]]] = []
    for symbol in index["symbols"]:
        name = symbol["name"].lower()
        qualified = symbol["qualified"].lower()
        score = 0.0
        matched: list[str] = []
        if len(qualified) >= 4 and qualified in task_lower:
            score += 12.0
            matched.append(qualified)
        if name in usable_set:
            score += 6.0
            matched.append(name)
        elif len(name) >= 4:
            partial = [token for token in usable if len(token) >= 4 and token in name]
            if partial:
                score += 2.5
                matched.extend(partial)
        if score > 0:
            scored.append((score, matched, symbol))
    scored.sort(key=lambda item: (-item[0], item[2]["id"]))
    return scored


def _add_reason(store: dict[str, dict[str, Any]], key: str, factory, reason: str) -> None:
    if key in store:
        store[key]["reason"] = _merge_reason(store[key]["reason"], reason)
    else:
        entry = factory()
        entry["reason"] = reason
        store[key] = entry


def compile_context(
    task: str,
    files: list[str],
    explicit_contracts: list[str],
    index: dict[str, Any],
    registries: Registries,
    repo_files: list[str],
    freshness: dict[str, Any],
) -> dict[str, Any]:
    """Compile the deterministic L0-L3 context package for a task."""
    task_tokens = tokenize(task)
    task_ascii = ascii_tokens(task)
    modules_by_id = {module["id"]: module for module in index["modules"]}
    module_by_path = {module["path"]: module for module in index["modules"]}
    contract_by_id = registries.contract_by_id
    test_files = [path for path in repo_files if is_test_file(path)]
    test_records = {item["path"]: item for item in index["tests"]}

    # ---- L1 contracts -------------------------------------------------
    lexical_contracts = _lexical_contracts(task, task_tokens, registries)
    l1_contracts: dict[str, dict[str, Any]] = {}

    def contract_entry(contract: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": contract["id"],
            "title": contract["title"],
            "doc": contract["doc"],
            "heading": contract["heading"],
        }

    for contract_id in explicit_contracts:
        contract = contract_by_id[contract_id]
        _add_reason(l1_contracts, contract_id, lambda c=contract: contract_entry(c),
                    "显式 --contract")

    file_related_all: list[str] = []
    for rel in files:
        for contract in registries.contracts:
            matched_patterns = [
                pattern for pattern in (contract.get("code", []) + contract.get("tests", []))
                if glob_match(pattern, rel)
            ]
            if matched_patterns:
                file_related_all.append(contract["id"])
                reason = f"--file {rel} 命中契约模式 {matched_patterns[0]}"
                _add_reason(l1_contracts, contract["id"],
                            lambda c=contract: contract_entry(c), reason)

    for score, matched, contract in lexical_contracts[:MAX_CONTRACTS]:
        reason = "任务词面匹配：" + "、".join(matched[:8])
        _add_reason(l1_contracts, contract["id"],
                    lambda c=contract: contract_entry(c), reason)

    # ---- L1 decisions -------------------------------------------------
    l1_decisions: dict[str, dict[str, Any]] = {}

    def decision_entry(decision: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": decision["id"],
            "title": decision["title"],
            "status": decision["status"],
        }

    for contract_id in list(l1_contracts):
        for decision in registries.decisions:
            if decision["status"] != "accepted":
                continue
            if contract_id in (decision.get("contracts", []) or []):
                _add_reason(
                    l1_decisions,
                    decision["id"],
                    lambda d=decision: decision_entry(d),
                    f"关联契约 {contract_id} 的 accepted 决策",
                )

    for score, matched, decision in _lexical_decisions(
        task, task_tokens, registries
    )[:MAX_DECISIONS]:
        reason = "任务词面匹配：" + "、".join(matched[:8])
        _add_reason(l1_decisions, decision["id"],
                    lambda d=decision: decision_entry(d), reason)

    # ---- L1 modules (contract code range, --file, task hits) ---------
    l1_modules: dict[str, dict[str, str]] = {}

    def add_module(module_id: str, reason: str) -> None:
        if module_id not in modules_by_id:
            return
        if module_id in l1_modules:
            l1_modules[module_id]["reason"] = _merge_reason(
                l1_modules[module_id]["reason"], reason
            )
        else:
            l1_modules[module_id] = {"id": module_id, "reason": reason}

    for contract_id in list(l1_contracts):
        contract = contract_by_id[contract_id]
        matched_modules: set[str] = set()
        for pattern in contract.get("code", []):
            for rel in repo_files:
                if rel in module_by_path and glob_match(pattern, rel):
                    matched_modules.add(module_by_path[rel]["id"])
        for module_id in sorted(matched_modules):
            add_module(module_id, f"契约 {contract_id} 的 code 范围")

    for rel in files:
        module = module_by_path.get(rel)
        if module is not None:
            add_module(module["id"], "--file 指定")

    for score, matched, module in _lexical_modules(task_tokens, index)[:MAX_MODULES]:
        add_module(module["id"], "任务词面命中模块名：" + "、".join(matched[:6]))

    # ---- L2 symbols (task hits) ---------------------------------------
    symbol_hits = _match_symbols(task, task_ascii, index)[:MAX_SYMBOLS]
    l2_symbols: list[dict[str, Any]] = []
    for score, matched, symbol in symbol_hits:
        l2_symbols.append(
            {
                "id": symbol["id"],
                "qualified": symbol["qualified"],
                "path": symbol["path"],
                "line": symbol["line"],
                "reason": "任务词面命中符号名：" + "、".join(matched[:6]),
            }
        )
        add_module(symbol["module"], f"任务命中符号 {symbol['qualified']}")

    # ---- L2 files -----------------------------------------------------
    l2_files: dict[str, dict[str, str]] = {}

    def add_file(path: str, reason: str) -> None:
        if path in l2_files:
            l2_files[path]["reason"] = _merge_reason(l2_files[path]["reason"], reason)
        else:
            l2_files[path] = {"path": path, "reason": reason}

    for contract_id in list(l1_contracts):
        contract = contract_by_id[contract_id]
        for pattern in contract.get("code", []):
            for rel in repo_files:
                if glob_match(pattern, rel):
                    add_file(rel, f"契约 {contract_id} 的 code 范围")
    for rel in files:
        add_file(rel, "显式 --file")
    for symbol in l2_symbols:
        add_file(symbol["path"], f"命中符号 {symbol['qualified']}")
    for module_id, entry in l1_modules.items():
        module = modules_by_id[module_id]
        add_file(module["path"], f"相关模块 {module_id}")

    # ---- L2 tests -----------------------------------------------------
    l2_tests: dict[str, dict[str, str]] = {}

    def add_test(path: str, reason: str) -> None:
        if path in l2_tests:
            l2_tests[path]["reason"] = _merge_reason(l2_tests[path]["reason"], reason)
        else:
            l2_tests[path] = {"path": path, "reason": reason}

    for contract_id in list(l1_contracts):
        contract = contract_by_id[contract_id]
        for pattern in contract.get("tests", []):
            for rel in test_files:
                if glob_match(pattern, rel):
                    add_test(rel, f"契约 {contract_id} 的 tests 锚点")

    l2_module_ids = set(l1_modules)
    for rel in l2_files:
        module = module_by_path.get(rel)
        if module is not None:
            l2_module_ids.add(module["id"])
    for target in index["testTargets"]:
        if target["module"] in l2_module_ids:
            name = modules_by_id.get(target["module"], {}).get("name", target["module"])
            add_test(target["test"], f"直接导入相关模块 {name}")

    for rel in files:
        if is_test_file(rel):
            add_test(rel, "显式 --file")

    # ---- L2 commands --------------------------------------------------
    commands = [
        "python -m tools.project_knowledge update",
        "python -m tools.project_knowledge check",
    ]
    python_tests = sorted(
        path
        for path in l2_tests
        if test_records.get(path, {}).get("language") == "python"
    )
    if python_tests:
        commands.append("python -m pytest " + " ".join(python_tests) + " -q")
    unit_ts = sorted(
        path[len("frontend/") :]
        for path in l2_tests
        if test_records.get(path, {}).get("language") == "typescript"
        and test_records.get(path, {}).get("kind") == "unit"
    )
    if unit_ts:
        commands.append("cd frontend && pnpm exec vitest run " + " ".join(unit_ts))
    e2e_ts = sorted(
        path[len("frontend/") :]
        for path in l2_tests
        if test_records.get(path, {}).get("language") == "typescript"
        and test_records.get(path, {}).get("kind") == "e2e"
    )
    if e2e_ts:
        commands.append(
            "cd frontend && pnpm exec playwright test " + " ".join(e2e_ts)
        )

    # ---- L0 / warnings ------------------------------------------------
    freshness_warnings = list(freshness.get("warnings", []))
    warnings: list[str] = list(freshness_warnings)
    has_hits = bool(
        l1_contracts or l1_decisions or l1_modules or l2_files or l2_tests or l2_symbols
    )
    if not has_hits:
        warnings.append(
            "任务未命中任何契约/决策/模块/符号：词面检索无结果。"
            "请补充模块名、功能/行为关键词或英文标识符，或先查看 "
            "`python -m tools.project_knowledge overview` 与 "
            "`docs/project/generated/repo-map.md` 获取入口。"
        )
    rules = list(L0_RULES)
    for warning in freshness_warnings:
        rules.append(f"新鲜度提示：{warning}")
    core_contracts = [
        {
            "id": contract["id"],
            "title": contract["title"],
            "doc": contract["doc"],
            "heading": contract["heading"],
        }
        for contract in registries.contracts
        if "core" in contract.get("tags", [])
    ]

    # ---- L3 links -----------------------------------------------------
    links: list[dict[str, str]] = [
        {"label": "项目地图 repo-map.md", "target": "docs/project/generated/repo-map.md"},
        {"label": "事实索引 index.json", "target": "docs/project/generated/index.json"},
        {"label": "契约注册表 contracts.json", "target": "docs/project/contracts.json"},
        {"label": "决策记录 decisions.json", "target": "docs/project/decisions.json"},
        {"label": "理解基准 benchmark-cases.json", "target": "docs/project/benchmark-cases.json"},
        {"label": "项目认知说明 docs/project/README.md", "target": "docs/project/README.md"},
        {"label": "验证快照 docs/verification.md", "target": "docs/verification.md"},
    ]
    seen_targets = {(item["target"], item["label"]) for item in links}
    for contract in l1_contracts.values():
        target = contract["doc"]
        label = f"契约 {contract['id']}：{contract['title']}（{target} § {contract['heading']}）"
        if (target, label) not in seen_targets:
            seen_targets.add((target, label))
            links.append({"label": label, "target": target})
    for entry in sorted(l2_files.values(), key=lambda item: item["path"]):
        target = entry["path"]
        if (target, target) not in seen_targets:
            seen_targets.add((target, target))
            links.append({"label": target, "target": target})
    for entry in sorted(l2_tests.values(), key=lambda item: item["path"]):
        target = entry["path"]
        if (target, target) not in seen_targets:
            seen_targets.add((target, target))
            links.append({"label": target, "target": target})

    return {
        "schemaVersion": SCHEMA_VERSION,
        "task": task,
        "freshness": {
            "indexFresh": bool(freshness.get("indexFresh", False)),
            "generatedFresh": bool(freshness.get("generatedFresh", False)),
            "warnings": freshness_warnings,
        },
        "l0": {"contracts": core_contracts, "rules": rules},
        "l1": {
            "contracts": list(l1_contracts.values()),
            "decisions": list(l1_decisions.values()),
            "modules": list(l1_modules.values()),
        },
        "l2": {
            "files": sorted(l2_files.values(), key=lambda item: item["path"]),
            "symbols": l2_symbols,
            "tests": sorted(l2_tests.values(), key=lambda item: item["path"]),
            "commands": commands,
        },
        "l3": {"links": links},
        "warnings": warnings,
    }


def _md_line(text: Any) -> str:
    return str(text).replace("\r\n", " ").replace("\r", " ").replace("\n", " ")


def render_context_markdown(package: dict[str, Any]) -> str:
    """Render a compiled package as deterministic Markdown."""
    lines: list[str] = []
    add = lines.append
    add("# 任务上下文包（Project Knowledge Context）")
    add("")
    add(f"- 任务：{_md_line(package['task'])}")
    add(
        f"- 新鲜度：indexFresh={str(package['freshness']['indexFresh']).lower()}，"
        f"generatedFresh={str(package['freshness']['generatedFresh']).lower()}"
    )
    warnings = package.get("warnings", [])
    if warnings:
        add("")
        add("> **注意（先读）**")
        for warning in warnings:
            add(f"> - {_md_line(warning)}")
    add("")
    add("## L0 全局宪法")
    add("")
    add("### core 契约（常驻）")
    add("")
    if package["l0"]["contracts"]:
        for contract in package["l0"]["contracts"]:
            add(
                f"- **[{contract['id']}] {_md_line(contract['title'])}** — "
                f"`{contract['doc']}` § {_md_line(contract['heading'])}"
            )
    else:
        add("（无 core 契约）")
    add("")
    add("### 固定规则")
    add("")
    for rule in package["l0"]["rules"]:
        add(f"- {_md_line(rule)}")
    add("")
    add("## L1 相关子系统")
    add("")
    add("### 契约")
    add("")
    if package["l1"]["contracts"]:
        for contract in package["l1"]["contracts"]:
            add(
                f"- **[{contract['id']}] {_md_line(contract['title'])}** — "
                f"`{contract['doc']}` § {_md_line(contract['heading'])}；"
                f"{_md_line(contract['reason'])}"
            )
    else:
        add("（无命中）")
    add("")
    add("### 决策")
    add("")
    if package["l1"]["decisions"]:
        for decision in package["l1"]["decisions"]:
            add(
                f"- **[{decision['id']}] {_md_line(decision['title'])}**"
                f"（{decision['status']}）— {_md_line(decision['reason'])}"
            )
    else:
        add("（无命中）")
    add("")
    add("### 模块")
    add("")
    if package["l1"]["modules"]:
        for module in package["l1"]["modules"]:
            add(f"- `{module['id']}` — {_md_line(module['reason'])}")
    else:
        add("（无命中）")
    add("")
    add("## L2 任务切片")
    add("")
    add("### 文件")
    add("")
    if package["l2"]["files"]:
        for entry in package["l2"]["files"]:
            add(f"- `{entry['path']}` — {_md_line(entry['reason'])}")
    else:
        add("（无）")
    add("")
    add("### 符号")
    add("")
    if package["l2"]["symbols"]:
        for symbol in package["l2"]["symbols"]:
            add(
                f"- `{symbol['qualified']}`（`{symbol['path']}:{symbol['line']}`）— "
                f"{_md_line(symbol['reason'])}"
            )
    else:
        add("（无）")
    add("")
    add("### 测试")
    add("")
    if package["l2"]["tests"]:
        for entry in package["l2"]["tests"]:
            add(f"- `{entry['path']}` — {_md_line(entry['reason'])}")
    else:
        add("（无）")
    add("")
    add("### 验证与更新命令")
    add("")
    add("```bash")
    for command in package["l2"]["commands"]:
        add(command)
    add("```")
    add("")
    add("## L3 下钻入口")
    add("")
    for link in package["l3"]["links"]:
        add(f"- {_md_line(link['label'])} — `{link['target']}`")
    add("")
    if warnings:
        add("## Warnings")
        add("")
        for warning in warnings:
            add(f"- {_md_line(warning)}")
        add("")
    add("> 提示：本包是确定性词面检索的候选切片，不证明正确性或完整性；下钻链接阅读精确代码/文档并用测试验证。")
    add("")
    return "\n".join(lines)


def run_benchmark(
    index: dict[str, Any],
    registries: Registries,
    repo_files: list[str],
) -> dict[str, Any]:
    """Evaluate deterministic context coverage for every benchmark case."""
    cases_out: list[dict[str, Any]] = []
    passed = 0
    neutral_freshness = {"indexFresh": True, "generatedFresh": True, "warnings": []}
    for case in registries.benchmark_cases:
        package = compile_context(
            task=case["task"],
            files=[],
            explicit_contracts=[],
            index=index,
            registries=registries,
            repo_files=repo_files,
            freshness=neutral_freshness,
        )
        l1_contracts = {item["id"] for item in package["l1"]["contracts"]}
        l1_decisions = {item["id"] for item in package["l1"]["decisions"]}
        l2_files = {item["path"] for item in package["l2"]["files"]}
        l2_tests = {item["path"] for item in package["l2"]["tests"]}
        expect = case["expect"]
        missing = {
            "contracts": [item for item in expect.get("contracts", []) if item not in l1_contracts],
            "decisions": [item for item in expect.get("decisions", []) if item not in l1_decisions],
            "files": [item for item in expect.get("files", []) if item not in l2_files],
            "tests": [item for item in expect.get("tests", []) if item not in l2_tests],
        }
        case_passed = not any(missing.values())
        if case_passed:
            passed += 1
        cases_out.append({"id": case["id"], "passed": case_passed, "missing": missing})
    total = len(cases_out)
    payload: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "ok": passed == total,
        "passed": passed,
        "total": total,
        "cases": cases_out,
    }
    if passed != total:
        details: list[str] = []
        for case_out in cases_out:
            if case_out["passed"]:
                continue
            missing = case_out["missing"]
            parts = [
                f"{key}=[" + ", ".join(missing[key]) + "]"
                for key in ("contracts", "decisions", "files", "tests")
                if missing.get(key)
            ]
            details.append(f"{case_out['id']}（" + "；".join(parts) + "）")
        payload["errors"] = [
            {
                "code": "benchmark",
                "message": (
                    f"理解基准未全部通过：{passed}/{total}；缺失："
                    + "；".join(details)
                ),
            }
        ]
    return payload
