"""State-changing / verification operations: update, check, benchmark, context."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .artifacts import (
    DIRTY_WARNING,
    build_artifacts,
    compare_artifacts,
    dumps_json,
    freshness_from_status,
    freshness_unavailable,
    git_dirty,
    load_disk_index,
    write_generated,
)
from .common import (
    SCHEMA_VERSION,
    CommandOutput,
    KnowledgeError,
    MultiError,
    error,
)
from .context import compile_context, render_context_markdown, run_benchmark
from .indexer import build_index
from .links import check_links
from .paths import to_repo_rel, walk_repo
from .queries import compute_freshness, module_matches
from .registries import validate_registries


def _errors_text(errors: list[dict[str, str]]) -> str:
    return "\n".join(f"- [{item['code']}] {item['message']}" for item in errors)


def _update_failure(errors: list[dict[str, str]]) -> CommandOutput:
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "ok": False,
        "written": [],
        "unchanged": [],
        "errors": errors,
    }
    text = "更新失败，未写入任何生成物（既有生成物保持不变）：\n" + _errors_text(errors)
    return CommandOutput(payload=payload, text=text.rstrip("\n") + "\n", exit_code=1)


def command_update(repo: Path) -> CommandOutput:
    """Validate everything, rebuild artifacts, write only when fully green."""
    listing = walk_repo(repo)
    errors: list[dict[str, str]] = []
    registries, registry_errors = validate_registries(repo, listing)
    errors.extend(registry_errors)
    errors.extend(check_links(repo, listing))

    index_result = None
    benchmark_payload: dict[str, Any] | None = None
    if registries is not None:
        try:
            index_result = build_index(repo, registries, listing)
        except KnowledgeError as exc:
            errors.append(error(exc.code, exc.message))
        if index_result is not None:
            benchmark_payload = run_benchmark(
                index_result.index, registries, list(listing.files)
            )
            if not benchmark_payload["ok"]:
                errors.extend(benchmark_payload.get("errors", []))
    if errors or registries is None or index_result is None:
        return _update_failure(errors)

    generated = build_artifacts(index_result.index, registries)
    written, unchanged = write_generated(repo, generated)
    stats = index_result.index["stats"]
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "ok": True,
        "written": written,
        "unchanged": unchanged,
        "errors": [],
    }
    lines = [
        "更新完成：" + (f"写入 {len(written)}，未变 {len(unchanged)}" if written else "生成物已是最新（未写入）"),
    ]
    for rel in written:
        lines.append(f"- 写入：{rel}")
    for rel in unchanged:
        lines.append(f"- 未变：{rel}")
    lines.extend(
        [
            "",
            f"来源指纹：{index_result.index['sourceFingerprint']}（输入 {index_result.fingerprint.inputs} 个文件）",
            f"规模：{stats['modules']} 模块 / {stats['symbols']} 符号 / {stats['calls']} 调用候选；"
            f"{stats['routes']} 路由 / {stats['tools']} 工具 / {stats['tests']} 测试文件 / {stats['testCases']} 用例",
            f"注册表：{stats['contracts']} 契约 / {stats['decisions']} 决策 / "
            f"{stats['benchmarkCases']} 基准 case（全部通过）",
            "",
            "已通过：注册表/锚点/模式、文档本地链接、生成物新鲜度与基准校验。",
        ]
    )
    return CommandOutput(payload=payload, text="\n".join(lines) + "\n")


def command_check(repo: Path) -> CommandOutput:
    """Read-only full validation; returns errors + summary + freshness."""
    listing = walk_repo(repo)
    errors: list[dict[str, str]] = []
    registries, registry_errors = validate_registries(repo, listing)
    errors.extend(registry_errors)
    errors.extend(check_links(repo, listing))

    stats: dict[str, Any] = {
        "modules": 0,
        "symbols": 0,
        "tests": 0,
        "testCases": 0,
        "contracts": 0,
        "decisions": 0,
        "benchmarkCases": 0,
    }
    benchmark_passed = 0
    benchmark_total = 0
    freshness: dict[str, Any] = {
        "indexFresh": False,
        "generatedFresh": False,
        "warnings": [],
    }
    if registries is None:
        freshness["warnings"].append("注册表校验失败，跳过生成物新鲜度与基准校验")
        if git_dirty(repo):
            freshness["warnings"].append(DIRTY_WARNING)
    else:
        try:
            index_result = build_index(repo, registries, listing)
        except KnowledgeError as exc:
            errors.append(error(exc.code, exc.message))
            freshness = freshness_unavailable(repo, exc.message)
        else:
            stats = {
                key: index_result.index["stats"][key]
                for key in (
                    "modules",
                    "symbols",
                    "tests",
                    "testCases",
                    "contracts",
                    "decisions",
                    "benchmarkCases",
                )
            }
            benchmark_payload = run_benchmark(
                index_result.index, registries, list(listing.files)
            )
            benchmark_passed = benchmark_payload["passed"]
            benchmark_total = benchmark_payload["total"]
            if not benchmark_payload["ok"]:
                errors.extend(benchmark_payload.get("errors", []))
            generated = build_artifacts(index_result.index, registries)
            status, fresh_errors, fresh_warnings = compare_artifacts(repo, generated)
            errors.extend(fresh_errors)
            warnings = list(fresh_warnings)
            if git_dirty(repo):
                warnings.append(DIRTY_WARNING)
            freshness = freshness_from_status(status, warnings)

    errors_by_code: dict[str, int] = {}
    for item in errors:
        errors_by_code[item["code"]] = errors_by_code.get(item["code"], 0) + 1
    summary = {
        "errors": len(errors),
        "errorsByCode": dict(sorted(errors_by_code.items())),
        "modules": stats["modules"],
        "symbols": stats["symbols"],
        "tests": stats["tests"],
        "testCases": stats["testCases"],
        "contracts": stats["contracts"],
        "decisions": stats["decisions"],
        "benchmarkCases": stats["benchmarkCases"],
        "benchmarkPassed": benchmark_passed,
        "benchmarkTotal": benchmark_total,
    }
    ok = not errors
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "ok": ok,
        "errors": errors,
        "summary": summary,
        "freshness": freshness,
    }
    lines: list[str] = []
    if ok:
        lines.append(
            "check 通过：0 错误；"
            f"{summary['contracts']} 契约 / {summary['decisions']} 决策 / "
            f"{summary['benchmarkPassed']}/{summary['benchmarkTotal']} 基准 case / "
            f"{summary['modules']} 模块 / {summary['tests']} 测试文件"
        )
    else:
        lines.append(f"check 失败：{len(errors)} 项错误")
        lines.append(_errors_text(errors))
        lines.append("")
        lines.append(
            f"汇总：{summary['contracts']} 契约 / {summary['decisions']} 决策 / "
            f"{summary['benchmarkPassed']}/{summary['benchmarkTotal']} 基准 case / "
            f"{summary['modules']} 模块 / {summary['tests']} 测试文件"
        )
    lines.append(
        "新鲜度：indexFresh="
        + str(freshness["indexFresh"]).lower()
        + "，generatedFresh="
        + str(freshness["generatedFresh"]).lower()
    )
    for warning in freshness.get("warnings", []):
        lines.append(f"- 提示：{warning}")
    return CommandOutput(
        payload=payload, text="\n".join(lines) + "\n", exit_code=0 if ok else 1
    )


def command_benchmark(repo: Path) -> CommandOutput:
    listing = walk_repo(repo)
    registries, registry_errors = validate_registries(repo, listing)
    if registries is None:
        payload = {
            "schemaVersion": SCHEMA_VERSION,
            "ok": False,
            "passed": 0,
            "total": 0,
            "cases": [],
            "errors": registry_errors,
        }
        return CommandOutput(
            payload=payload,
            text="benchmark 无法运行：注册表校验失败\n"
            + _errors_text(registry_errors)
            + "\n",
            exit_code=1,
        )
    try:
        index_result = build_index(repo, registries, listing)
    except KnowledgeError as exc:
        payload = {
            "schemaVersion": SCHEMA_VERSION,
            "ok": False,
            "passed": 0,
            "total": 0,
            "cases": [],
            "errors": [error(exc.code, exc.message)],
        }
        return CommandOutput(
            payload=payload,
            text=f"benchmark 无法运行：{exc.message}\n",
            exit_code=1,
        )
    payload = run_benchmark(index_result.index, registries, list(listing.files))
    lines = [
        f"benchmark：{payload['passed']}/{payload['total']} 通过"
        + ("" if payload["ok"] else "（未全部通过）")
    ]
    for case in payload["cases"]:
        if case["passed"]:
            lines.append(f"- PASS {case['id']}")
        else:
            missing = case["missing"]
            details = []
            for key in ("contracts", "decisions", "files", "tests"):
                if missing.get(key):
                    details.append(f"{key}: {', '.join(missing[key])}")
            lines.append(f"- FAIL {case['id']} — " + "；".join(details))
    return CommandOutput(
        payload=payload,
        text="\n".join(lines) + "\n",
        exit_code=0 if payload["ok"] else 1,
    )


def _resolve_context_inputs(
    repo: Path,
    listing,
    index: dict[str, Any],
    registries,
    files: list[str],
    contracts: list[str],
) -> tuple[list[str], list[str]]:
    contract_ids: list[str] = []
    for raw in contracts:
        text = raw.strip()
        if not text:
            raise KnowledgeError("query", "--contract 不能为空")
        if text not in registries.contract_by_id:
            raise KnowledgeError("query", f"未知契约：{text}")
        if text not in contract_ids:
            contract_ids.append(text)
    resolved_files: list[str] = []
    for raw in files:
        text = raw.strip()
        if not text:
            raise KnowledgeError("query", "--file 不能为空")
        rel = to_repo_rel(repo, text)
        if rel is None:
            raise KnowledgeError(
                "query", "--file 必须是仓库内的相对文件路径（不能是仓库外绝对路径或 .. 越界）"
            )
        if not rel:
            raise KnowledgeError("query", "--file 需要文件路径，不能是仓库根目录")
        if rel in listing.file_set:
            if rel not in resolved_files:
                resolved_files.append(rel)
            continue
        module_hits = module_matches(index, repo, text)
        if len(module_hits) == 1:
            path = module_hits[0]["path"]
            if path not in resolved_files:
                resolved_files.append(path)
            continue
        raise KnowledgeError("query", f"--file 未找到仓库内文件：{rel}")
    return sorted(resolved_files), contract_ids


def command_context(
    repo: Path,
    task: str,
    files: list[str],
    contracts: list[str],
    output_path: str | None,
    as_json: bool,
) -> CommandOutput:
    listing = walk_repo(repo)
    index = load_disk_index(repo)
    registries, registry_errors = validate_registries(repo, listing)
    if registry_errors:
        raise MultiError(registry_errors)
    resolved_files, contract_ids = _resolve_context_inputs(
        repo, listing, index, registries, files, contracts
    )
    freshness = compute_freshness(repo, listing, registries)
    package = compile_context(
        task=task,
        files=resolved_files,
        explicit_contracts=contract_ids,
        index=index,
        registries=registries,
        repo_files=list(listing.files),
        freshness=freshness,
    )
    if as_json:
        rendered = dumps_json(package)
    else:
        rendered = render_context_markdown(package)

    if output_path is not None:
        try:
            target = Path(output_path).expanduser()
            if not target.is_absolute():
                target = Path.cwd() / target
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(rendered.encode("utf-8"))
        except OSError as exc:
            raise KnowledgeError(
                "query", "无法写入 --output 文件（请检查路径与权限）"
            ) from exc

    extra: dict[str, Any] = {}
    if as_json:
        extra["json_text"] = rendered
    return CommandOutput(payload=package, text=rendered, extra=extra)
