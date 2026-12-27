"""Loading and validating the human-maintained knowledge registries."""

from __future__ import annotations

import datetime as _dt
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .common import KnowledgeError, error
from .markdown import Heading, parse_headings
from .paths import (
    REGISTRY_FILES,
    RepoFiles,
    glob_match,
    is_safe_repo_pattern,
    is_sensitive,
    is_test_file,
    read_repo_text,
    walk_repo,
)

CONTRACTS_FILE = REGISTRY_FILES[0]
DECISIONS_FILE = REGISTRY_FILES[1]
BENCHMARKS_FILE = REGISTRY_FILES[2]

_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]*$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DOC_META = re.compile(r"[*?\[\]]")


@dataclass
class Registries:
    contracts: list[dict[str, Any]]
    decisions: list[dict[str, Any]]
    benchmark_cases: list[dict[str, Any]]
    contract_by_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    decision_by_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    docs: dict[str, str] = field(default_factory=dict)
    headings: dict[str, list[Heading]] = field(default_factory=dict)


@dataclass
class ContractAnchor:
    doc: str
    heading: str
    line: int
    level: int
    text: str


def _valid_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_ID_RE.match(value))


def _nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _str_list(value: Any, *, allow_empty_items: bool = False) -> bool:
    if not isinstance(value, list):
        return False
    for item in value:
        if not isinstance(item, str):
            return False
        if not allow_empty_items and not item.strip():
            return False
    return True


def _load_json(repo: Path, rel: str) -> tuple[Any | None, str | None]:
    path = repo / rel
    if not path.is_file():
        return None, f"缺少注册表 {rel}"
    try:
        text = read_repo_text(repo, rel)
    except KnowledgeError as exc:
        return None, f"{rel} 无法读取：{exc.message}"
    try:
        return json.loads(text), None
    except json.JSONDecodeError as exc:
        return None, f"{rel} 不是合法 JSON（第 {exc.lineno} 行第 {exc.colno} 列）"


def _validate_patterns(
    rel: str,
    where: str,
    field_name: str,
    values: Any,
    *,
    universe: list[str],
    require_nonempty: bool,
) -> tuple[list[str] | None, list[dict[str, str]]]:
    errors: list[dict[str, str]] = []
    if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
        errors.append(error("registry", f"{rel}: {where}.{field_name} 必须是字符串列表"))
        return None, errors
    if require_nonempty and not values:
        errors.append(
            error("registry", f"{rel}: {where}.{field_name} 不能为空（至少一个模式）")
        )
    for item in values:
        if not _nonempty_str(item):
            errors.append(
                error("registry", f"{rel}: {where}.{field_name} 含空模式")
            )
            continue
        if not is_safe_repo_pattern(item):
            errors.append(
                error(
                    "registry",
                    f"{rel}: {where}.{field_name} 模式不安全或非仓库相对 POSIX 路径：{item}",
                )
            )
            continue
        if not any(glob_match(item, path) for path in universe):
            kind = "测试文件" if field_name == "tests" else "文件"
            errors.append(
                error(
                    "registry",
                    f"{rel}: {where}.{field_name} 模式 {item!r} 未命中任何{kind}",
                )
            )
    return values, errors


def _validate_contracts(
    repo: Path,
    rel: str,
    data: Any,
    listing: RepoFiles,
    cache: dict[str, tuple[str, list[Heading]] | None],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, str]]]:
    errors: list[dict[str, str]] = []
    contracts: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    if not isinstance(data, dict):
        return contracts, by_id, [error("registry", f"{rel} 顶层必须是 JSON 对象")]
    version = data.get("schemaVersion")
    if not isinstance(version, int) or isinstance(version, bool) or version != 1:
        errors.append(error("registry", f"{rel}: schemaVersion 必须为 1"))
    raw = data.get("contracts")
    if not isinstance(raw, list):
        errors.append(error("registry", f"{rel}: contracts 必须是数组"))
        return contracts, by_id, errors
    seen: set[str] = set()
    for index, item in enumerate(raw):
        where = f"contracts[{index}]"
        if not isinstance(item, dict):
            errors.append(error("registry", f"{rel}: {where} 必须是对象"))
            continue
        contracts.append(item)
        contract_id = item.get("id")
        if not _valid_id(contract_id):
            errors.append(
                error(
                    "registry",
                    f"{rel}: {where}.id 必须是大写字母/数字/连字符且以字母或数字开头",
                )
            )
            label = f"<{where}>"
        else:
            label = contract_id
            if contract_id in seen:
                errors.append(error("registry", f"{rel}: 契约 ID 重复：{contract_id}"))
            else:
                seen.add(contract_id)
                by_id.setdefault(contract_id, item)
        for key in ("title", "owner", "doc", "heading"):
            if not _nonempty_str(item.get(key)):
                errors.append(
                    error("registry", f"{rel}: 契约 {label} 的 {key} 必须是非空字符串")
                )
        tags = item.get("tags")
        if not isinstance(tags, list) or not all(_nonempty_str(tag) for tag in tags):
            errors.append(
                error("registry", f"{rel}: 契约 {label} 的 tags 必须是字符串列表")
            )

        doc = item.get("doc")
        heading = item.get("heading")
        if _nonempty_str(doc):
            if doc.startswith("/") or "\\" in doc or _DOC_META.search(doc):
                errors.append(
                    error(
                        "registry",
                        f"{rel}: 契约 {label} 的 doc 必须是无通配符的仓库相对 POSIX 路径",
                    )
                )
            elif doc not in listing.file_set:
                errors.append(
                    error("registry", f"{rel}: 契约 {label} 的 doc 不存在：{doc}")
                )
            elif is_sensitive(doc):
                errors.append(
                    error("registry", f"{rel}: 契约 {label} 的 doc 指向敏感路径，已拒绝读取")
                )
            elif _nonempty_str(heading):
                if doc not in cache:
                    try:
                        text = read_repo_text(repo, doc)
                        cache[doc] = (text, parse_headings(text))
                    except KnowledgeError:
                        cache[doc] = None
                cached = cache.get(doc)
                if cached is None:
                    errors.append(
                        error("registry", f"{rel}: 契约 {label} 的 doc 无法读取：{doc}")
                    )
                else:
                    _, headings = cached
                    wanted = heading.strip()
                    matches = [h for h in headings if h.text == wanted]
                    if not matches:
                        errors.append(
                            error(
                                "registry",
                                f"{rel}: 契约 {label} 的 heading 在 {doc} 中未找到：{wanted!r}",
                            )
                        )
                    elif len(matches) > 1:
                        lines = ", ".join(str(h.line) for h in matches)
                        errors.append(
                            error(
                                "registry",
                                f"{rel}: 契约 {label} 的 heading 在 {doc} 中不唯一（行 {lines}）：{wanted!r}",
                            )
                        )

        _, code_errors = _validate_patterns(
            rel,
            where,
            "code",
            item.get("code"),
            universe=list(listing.files),
            require_nonempty=True,
        )
        errors.extend(code_errors)
        _, test_errors = _validate_patterns(
            rel,
            where,
            "tests",
            item.get("tests"),
            universe=[path for path in listing.files if is_test_file(path)],
            require_nonempty=True,
        )
        errors.extend(test_errors)
    return contracts, by_id, errors


def _validate_decisions(
    rel: str,
    data: Any,
    listing: RepoFiles,
    contract_ids: set[str],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, str]]]:
    errors: list[dict[str, str]] = []
    decisions: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    if not isinstance(data, dict):
        return decisions, by_id, [error("registry", f"{rel} 顶层必须是 JSON 对象")]
    version = data.get("schemaVersion")
    if not isinstance(version, int) or isinstance(version, bool) or version != 1:
        errors.append(error("registry", f"{rel}: schemaVersion 必须为 1"))
    raw = data.get("decisions")
    if not isinstance(raw, list):
        errors.append(error("registry", f"{rel}: decisions 必须是数组"))
        return decisions, by_id, errors
    seen: set[str] = set()
    for index, item in enumerate(raw):
        where = f"decisions[{index}]"
        if not isinstance(item, dict):
            errors.append(error("registry", f"{rel}: {where} 必须是对象"))
            continue
        decisions.append(item)
        decision_id = item.get("id")
        if not _valid_id(decision_id):
            errors.append(
                error(
                    "registry",
                    f"{rel}: {where}.id 必须是大写字母/数字/连字符且以字母或数字开头",
                )
            )
            label = f"<{where}>"
        else:
            label = decision_id
            if decision_id in seen:
                errors.append(error("registry", f"{rel}: 决策 ID 重复：{decision_id}"))
            else:
                seen.add(decision_id)
                by_id.setdefault(decision_id, item)
        for key in ("title", "context", "decision"):
            if not _nonempty_str(item.get(key)):
                errors.append(
                    error("registry", f"{rel}: 决策 {label} 的 {key} 必须是非空字符串")
                )
        status = item.get("status")
        if status not in {"accepted", "superseded"}:
            errors.append(
                error(
                    "registry",
                    f"{rel}: 决策 {label} 的 status 必须为 accepted 或 superseded",
                )
            )
        recorded = item.get("recordedOn")
        if not isinstance(recorded, str) or not _DATE_RE.match(recorded):
            errors.append(
                error("registry", f"{rel}: 决策 {label} 的 recordedOn 必须为 YYYY-MM-DD")
            )
        else:
            try:
                _dt.date.fromisoformat(recorded)
            except ValueError:
                errors.append(
                    error(
                        "registry",
                        f"{rel}: 决策 {label} 的 recordedOn 不是合法日期：{recorded}",
                    )
                )
        consequences = item.get("consequences")
        if not isinstance(consequences, list) or not all(
            _nonempty_str(value) for value in consequences
        ):
            errors.append(
                error(
                    "registry",
                    f"{rel}: 决策 {label} 的 consequences 必须是字符串列表",
                )
            )
        tags = item.get("tags", [])
        if not _str_list(tags, allow_empty_items=True):
            errors.append(error("registry", f"{rel}: 决策 {label} 的 tags 必须是字符串列表"))
        contracts = item.get("contracts", [])
        if not _str_list(contracts):
            errors.append(
                error("registry", f"{rel}: 决策 {label} 的 contracts 必须是字符串列表")
            )
        else:
            for contract_id in contracts:
                if contract_id not in contract_ids:
                    errors.append(
                        error(
                            "registry",
                            f"{rel}: 决策 {label} 引用了不存在的契约：{contract_id}",
                        )
                    )
        supersedes = item.get("supersedes", [])
        if not _str_list(supersedes):
            errors.append(
                error("registry", f"{rel}: 决策 {label} 的 supersedes 必须是字符串列表")
            )
        superseded_by = item.get("supersededBy", None)
        if superseded_by is not None and not _nonempty_str(superseded_by):
            errors.append(
                error(
                    "registry",
                    f"{rel}: 决策 {label} 的 supersededBy 必须为 null 或非空字符串",
                )
            )
        code = item.get("code", [])
        _, code_errors = _validate_patterns(
            rel,
            f"decisions[{index}]",
            "code",
            code,
            universe=list(listing.files),
            require_nonempty=False,
        )
        errors.extend(code_errors)
        tests = item.get("tests", [])
        _, test_errors = _validate_patterns(
            rel,
            f"decisions[{index}]",
            "tests",
            tests,
            universe=[path for path in listing.files if is_test_file(path)],
            require_nonempty=False,
        )
        errors.extend(test_errors)

    errors.extend(_validate_supersession(rel, decisions))
    return decisions, by_id, errors


def _validate_supersession(rel: str, decisions: list[dict[str, Any]]) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []
    by_id = {
        item["id"]: item
        for item in decisions
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    graph: dict[str, str | None] = {}
    for decision_id, item in by_id.items():
        if not isinstance(item, dict):
            continue
        sup_by = item.get("supersededBy", None)
        status = item.get("status")
        if status == "accepted" and sup_by is not None:
            errors.append(
                error(
                    "registry",
                    f"{rel}: 决策 {decision_id} 状态为 accepted 时 supersededBy 必须为 null",
                )
            )
        if status == "superseded" and not _nonempty_str(sup_by):
            errors.append(
                error(
                    "registry",
                    f"{rel}: 决策 {decision_id} 状态为 superseded 时必须设置 supersededBy",
                )
            )
        if isinstance(sup_by, str) and sup_by:
            if sup_by == decision_id:
                errors.append(
                    error("registry", f"{rel}: 决策 {decision_id} 不能取代自己")
                )
                graph[decision_id] = None
                continue
            if sup_by not in by_id:
                errors.append(
                    error(
                        "registry",
                        f"{rel}: 决策 {decision_id}.supersededBy 指向不存在的决策 {sup_by}",
                    )
                )
                graph[decision_id] = None
                continue
            target = by_id[sup_by]
            target_supersedes = target.get("supersedes", [])
            if not isinstance(target_supersedes, list) or decision_id not in target_supersedes:
                errors.append(
                    error(
                        "registry",
                        f"{rel}: 决策 {superseded_by_label(decision_id, sup_by)} 缺少反向引用："
                        f"{sup_by}.supersedes 未包含 {decision_id}",
                    )
                )
            graph[decision_id] = sup_by
        else:
            graph[decision_id] = None

        supersedes = item.get("supersedes", [])
        if not isinstance(supersedes, list):
            continue
        for old_id in supersedes:
            if not isinstance(old_id, str) or not old_id:
                continue
            if old_id == decision_id:
                errors.append(
                    error("registry", f"{rel}: 决策 {decision_id} 的 supersedes 不能包含自己")
                )
                continue
            old = by_id.get(old_id)
            if old is None:
                errors.append(
                    error(
                        "registry",
                        f"{rel}: 决策 {decision_id}.supersedes 指向不存在的决策 {old_id}",
                    )
                )
                continue
            if old.get("supersededBy") != decision_id:
                errors.append(
                    error(
                        "registry",
                        f"{rel}: 决策 {decision_id}.supersedes 包含 {old_id}，"
                        f"但 {old_id}.supersededBy 不为 {decision_id}",
                    )
                )
            if old.get("status") != "superseded":
                errors.append(
                    error(
                        "registry",
                        f"{rel}: 决策 {old_id} 被 {decision_id} 取代，status 必须为 superseded",
                    )
                )

    reported: set[tuple[str, ...]] = set()
    for start in sorted(graph):
        path: list[str] = []
        positions: dict[str, int] = {}
        current: str | None = start
        while current is not None and current in graph:
            if current in positions:
                cycle = path[positions[current] :] + [current]
                key = tuple(sorted(set(cycle)))
                if key not in reported:
                    reported.add(key)
                    errors.append(
                        error(
                            "registry",
                            f"{rel}: 决策取代关系成环：{' -> '.join(cycle)}",
                        )
                    )
                break
            positions[current] = len(path)
            path.append(current)
            current = graph[current]
    return errors


def superseded_by_label(old_id: str, new_id: str) -> str:
    return f"{old_id}.supersededBy={new_id}"


def _validate_benchmarks(
    rel: str,
    data: Any,
    listing: RepoFiles,
    contract_ids: set[str],
    decision_ids: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    errors: list[dict[str, str]] = []
    cases: list[dict[str, Any]] = []
    if not isinstance(data, dict):
        return cases, [error("registry", f"{rel} 顶层必须是 JSON 对象")]
    version = data.get("schemaVersion")
    if not isinstance(version, int) or isinstance(version, bool) or version != 1:
        errors.append(error("registry", f"{rel}: schemaVersion 必须为 1"))
    raw = data.get("cases")
    if not isinstance(raw, list):
        errors.append(error("registry", f"{rel}: cases 必须是数组"))
        return cases, errors
    test_files = {path for path in listing.files if is_test_file(path)}
    seen: set[str] = set()
    for index, item in enumerate(raw):
        where = f"cases[{index}]"
        if not isinstance(item, dict):
            errors.append(error("registry", f"{rel}: {where} 必须是对象"))
            continue
        cases.append(item)
        case_id = item.get("id")
        if not _valid_id(case_id):
            errors.append(
                error(
                    "registry",
                    f"{rel}: {where}.id 必须是大写字母/数字/连字符且以字母或数字开头",
                )
            )
            label = f"<{where}>"
        else:
            label = case_id
            if case_id in seen:
                errors.append(error("registry", f"{rel}: 基准 case ID 重复：{case_id}"))
            else:
                seen.add(case_id)
        if not _nonempty_str(item.get("task")):
            errors.append(
                error("registry", f"{rel}: 基准 {label} 的 task 必须是非空字符串")
            )
        expect = item.get("expect")
        if not isinstance(expect, dict):
            errors.append(error("registry", f"{rel}: 基准 {label} 的 expect 必须是对象"))
            continue
        for key in ("contracts", "decisions", "files", "tests"):
            if key not in expect:
                errors.append(
                    error("registry", f"{rel}: 基准 {label} 的 expect 缺少 {key}")
                )
            elif not _str_list(expect.get(key)):
                errors.append(
                    error(
                        "registry",
                        f"{rel}: 基准 {label} 的 expect.{key} 必须是字符串列表",
                    )
                )
        contracts = expect.get("contracts")
        if isinstance(contracts, list):
            for contract_id in contracts:
                if isinstance(contract_id, str) and contract_id not in contract_ids:
                    errors.append(
                        error(
                            "registry",
                            f"{rel}: 基准 {label} 期望不存在的契约：{contract_id}",
                        )
                    )
        decisions = expect.get("decisions")
        if isinstance(decisions, list):
            for decision_id in decisions:
                if isinstance(decision_id, str) and decision_id not in decision_ids:
                    errors.append(
                        error(
                            "registry",
                            f"{rel}: 基准 {label} 期望不存在的决策：{decision_id}",
                        )
                    )
        files = expect.get("files")
        if isinstance(files, list):
            for path in files:
                if isinstance(path, str) and path not in listing.file_set:
                    errors.append(
                        error(
                            "registry",
                            f"{rel}: 基准 {label} 期望不存在的文件：{path}",
                        )
                    )
        tests = expect.get("tests")
        if isinstance(tests, list):
            for path in tests:
                if isinstance(path, str) and path not in test_files:
                    errors.append(
                        error(
                            "registry",
                            f"{rel}: 基准 {label} 期望不存在或不是测试文件：{path}",
                        )
                    )
    return cases, errors


def validate_registries(
    repo: Path, listing: RepoFiles | None = None
) -> tuple[Registries | None, list[dict[str, str]]]:
    """Validate all three registries; returns ``(None, errors)`` on failure."""
    listing = listing or walk_repo(repo)
    errors: list[dict[str, str]] = []
    contract_data, load_error = _load_json(repo, CONTRACTS_FILE)
    if load_error:
        errors.append(error("registry", load_error))
    decision_data, load_error = _load_json(repo, DECISIONS_FILE)
    if load_error:
        errors.append(error("registry", load_error))
    benchmark_data, load_error = _load_json(repo, BENCHMARKS_FILE)
    if load_error:
        errors.append(error("registry", load_error))

    cache: dict[str, tuple[str, list[Heading]] | None] = {}
    contracts: list[dict[str, Any]] = []
    contract_by_id: dict[str, dict[str, Any]] = {}
    if contract_data is not None:
        contracts, contract_by_id, contract_errors = _validate_contracts(
            repo, CONTRACTS_FILE, contract_data, listing, cache
        )
        errors.extend(contract_errors)
    declared_contracts = {
        item["id"]
        for item in contracts
        if isinstance(item.get("id"), str) and _valid_id(item.get("id"))
    }

    decisions: list[dict[str, Any]] = []
    decision_by_id: dict[str, dict[str, Any]] = {}
    if decision_data is not None:
        decisions, decision_by_id, decision_errors = _validate_decisions(
            DECISIONS_FILE, decision_data, listing, declared_contracts
        )
        errors.extend(decision_errors)
    declared_decisions = {
        item["id"]
        for item in decisions
        if isinstance(item.get("id"), str) and _valid_id(item.get("id"))
    }

    cases: list[dict[str, Any]] = []
    if benchmark_data is not None:
        cases, benchmark_errors = _validate_benchmarks(
            BENCHMARKS_FILE,
            benchmark_data,
            listing,
            declared_contracts,
            declared_decisions,
        )
        errors.extend(benchmark_errors)

    if errors:
        return None, errors
    docs = {doc: value[0] for doc, value in cache.items() if value is not None}
    headings = {doc: value[1] for doc, value in cache.items() if value is not None}
    return (
        Registries(
            contracts=contracts,
            decisions=decisions,
            benchmark_cases=cases,
            contract_by_id=contract_by_id,
            decision_by_id=decision_by_id,
            docs=docs,
            headings=headings,
        ),
        [],
    )


def contract_anchor(registries: Registries, contract: dict[str, Any]) -> ContractAnchor | None:
    """Locate the unique heading anchor for a contract."""
    doc = contract.get("doc")
    heading = contract.get("heading")
    if not isinstance(doc, str) or not isinstance(heading, str):
        return None
    text = registries.docs.get(doc)
    if text is None:
        return None
    matches = [
        item
        for item in registries.headings.get(doc, [])
        if item.text == heading.strip()
    ]
    if len(matches) != 1:
        return None
    match = matches[0]
    from .markdown import section_body

    return ContractAnchor(
        doc=doc,
        heading=match.text,
        line=match.line,
        level=match.level,
        text=section_body(text, match),
    )
