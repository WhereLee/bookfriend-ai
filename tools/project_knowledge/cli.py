"""Command line entry point for ``python -m tools.project_knowledge``."""

from __future__ import annotations

import argparse
import sys
from typing import Any, Sequence

from .artifacts import dumps_json
from .common import (
    SCHEMA_VERSION,
    CommandOutput,
    KnowledgeError,
    MultiError,
    error,
)
from .operations import (
    command_benchmark,
    command_check,
    command_context,
    command_update,
)
from .paths import resolve_repo
from .queries import (
    command_contract,
    command_contracts,
    command_decision,
    command_decisions,
    command_find,
    command_impact,
    command_module,
    command_overview,
    command_symbol,
)


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace", newline="\n")
        except (AttributeError, ValueError, OSError):
            pass


def _add_json(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.project_knowledge",
        description=(
            "项目认知工具：确定性事实索引、注册表/链接/基准校验、"
            "L0-L3 任务上下文与影响分析。零第三方依赖，纯 Python 标准库。"
        ),
    )
    parser.add_argument(
        "--repo",
        metavar="PATH",
        default=None,
        help="仓库根目录（默认使用本工具所在仓库；放在子命令前）",
    )
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    p_update = sub.add_parser("update", help="重建生成物并全量校验（失败不写入）")
    _add_json(p_update)

    p_check = sub.add_parser("check", help="只读校验：注册表/链接/基准/生成物新鲜度")
    _add_json(p_check)

    p_overview = sub.add_parser("overview", help="规模、模块层次、入口、契约/决策概览、新鲜度")
    _add_json(p_overview)

    p_find = sub.add_parser("find", help="按词面检索文件/符号/契约/决策/测试/模块")
    p_find.add_argument("query", help="查询词（ASCII 词或中文）")
    p_find.add_argument(
        "--kind",
        choices=["file", "symbol", "contract", "decision", "test", "module"],
        default=None,
        help="只返回某类结果",
    )
    _add_json(p_find)

    p_module = sub.add_parser("module", help="按路径/模块名/ID 查看模块详情")
    p_module.add_argument("target", help="模块路径、模块名、目录或模块 ID")
    _add_json(p_module)

    p_symbol = sub.add_parser("symbol", help="按符号 ID/qualified/名称查看符号与调用关系")
    p_symbol.add_argument("query", help="符号 ID、qualified 名、名称或子串")
    _add_json(p_symbol)

    p_impact = sub.add_parser("impact", help="影响分析：模块依赖、符号、契约、决策、测试")
    p_impact.add_argument("targets", nargs="*", help="路径、模块名或符号查询（可多个）")
    p_impact.add_argument(
        "--changed",
        action="store_true",
        help="以 git diff HEAD + 未跟踪未忽略文件为变更集",
    )
    _add_json(p_impact)

    p_contracts = sub.add_parser("contracts", help="列出契约")
    _add_json(p_contracts)

    p_contract = sub.add_parser("contract", help="查看契约原条目、文档节与展开的代码/测试")
    p_contract.add_argument("query", help="契约 ID 或标题")
    _add_json(p_contract)

    p_decisions = sub.add_parser("decisions", help="列出决策")
    _add_json(p_decisions)

    p_decision = sub.add_parser("decision", help="查看决策原条目与关联")
    p_decision.add_argument("query", help="决策 ID 或标题")
    _add_json(p_decision)

    p_context = sub.add_parser("context", help="编译 L0-L3 任务上下文包")
    p_context.add_argument("--task", required=True, help="自然语言任务描述（必填）")
    p_context.add_argument(
        "--file", action="append", default=[], metavar="PATH", help="额外纳入的文件（可重复）"
    )
    p_context.add_argument(
        "--contract", action="append", default=[], metavar="ID", help="显式纳入的契约 ID（可重复）"
    )
    p_context.add_argument("--output", metavar="PATH", help="同时把渲染结果写入该路径（仍打印 stdout）")
    _add_json(p_context)

    p_benchmark = sub.add_parser("benchmark", help="运行理解基准（context --task 检索覆盖）")
    _add_json(p_benchmark)
    return parser


def _write(stream: Any, text: str) -> None:
    if not text.endswith("\n"):
        text += "\n"
    stream.write(text)
    try:
        stream.flush()
    except (AttributeError, OSError):
        pass


def _emit_failure(errors: list[dict[str, str]], json_mode: bool) -> int:
    lines = [f"[{item['code']}] {item['message']}" for item in errors]
    if json_mode:
        payload = {"schemaVersion": SCHEMA_VERSION, "ok": False, "errors": errors}
        _write(sys.stdout, dumps_json(payload))
    else:
        _write(sys.stdout, "\n".join(lines))
    return 1


def _usage_error(message: str) -> int:
    _write(sys.stderr, f"python -m tools.project_knowledge: error: {message}")
    return 2


def _guard_usage(args: argparse.Namespace) -> str | None:
    command = args.command
    if command in {"find", "module", "symbol", "contract", "decision"}:
        value = getattr(args, "query", None) or getattr(args, "target", None) or ""
        if not str(value).strip():
            return f"{command} 需要非空的目标/查询词"
    if command == "context" and not args.task.strip():
        return "context 需要非空的 --task"
    if command == "impact":
        if args.changed and args.targets:
            return "impact 不能同时使用 --changed 与位置目标"
        if not args.changed and not args.targets:
            return "impact 需要至少一个目标，或使用 --changed"
    return None


def _dispatch(args: argparse.Namespace, repo) -> CommandOutput:
    command = args.command
    if command == "update":
        return command_update(repo)
    if command == "check":
        return command_check(repo)
    if command == "benchmark":
        return command_benchmark(repo)
    if command == "overview":
        return command_overview(repo)
    if command == "find":
        return command_find(repo, args.query, args.kind)
    if command == "module":
        return command_module(repo, args.target)
    if command == "symbol":
        return command_symbol(repo, args.query)
    if command == "impact":
        return command_impact(repo, list(args.targets), bool(args.changed))
    if command == "contracts":
        return command_contracts(repo)
    if command == "contract":
        return command_contract(repo, args.query)
    if command == "decisions":
        return command_decisions(repo)
    if command == "decision":
        return command_decision(repo, args.query)
    if command == "context":
        return command_context(
            repo,
            task=args.task,
            files=list(args.file),
            contracts=list(args.contract),
            output_path=args.output,
            as_json=bool(args.json),
        )
    raise KnowledgeError("usage", f"未知命令：{command}")


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI; returns the process exit code (0/1/2)."""
    _configure_stdio()
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return code if isinstance(code, int) else 2

    if args.command is None:
        parser.print_help()
        return 2
    json_mode = bool(getattr(args, "json", False))
    usage_problem = _guard_usage(args)
    if usage_problem is not None:
        return _usage_error(usage_problem)
    try:
        repo = resolve_repo(args.repo)
    except KnowledgeError as exc:
        if exc.code == "usage":
            return _usage_error(exc.message)
        return _emit_failure([error(exc.code, exc.message)], json_mode)

    try:
        output = _dispatch(args, repo)
    except MultiError as exc:
        return _emit_failure(exc.errors, json_mode)
    except KnowledgeError as exc:
        if exc.code == "usage":
            return _usage_error(exc.message)
        return _emit_failure([error(exc.code, exc.message)], json_mode)
    except Exception as exc:  # pragma: no cover - defensive CLI boundary
        message = f"内部错误：{type(exc).__name__}: {exc}"
        if args.repo is not None:
            message = message.replace(str(repo), "<repo>")
        return _emit_failure([error("index", message)], json_mode)

    if json_mode:
        text = output.extra.get("json_text") or dumps_json(output.payload)
    else:
        text = output.text
    _write(sys.stdout, text)
    return int(output.exit_code)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
