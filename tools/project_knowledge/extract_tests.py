"""Test inventory and direct-import test targets (Python + frontend)."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .common import KnowledgeError
from .extract_frontend import (
    import_specifiers,
    mask_javascript,
    resolve_specifier,
)
from .extract_python import module_name_for_path
from .paths import read_repo_text

_TEST_CALL_RE = re.compile(
    r"(?<![\w$.])(?:it|test)"
    r"((?:\s*\.\s*[A-Za-z]+(?:\s*\([^)]*\))?)*)\s*"
    r"\(\s*(['\"`])((?:\\.|(?!\2)[\s\S])*?)\2",
    re.DOTALL,
)
_DISALLOWED_CHAIN = re.compile(
    r"\.\s*(describe|beforeEach|afterEach|beforeAll|afterAll|use|expect)\b"
)


@dataclass
class TestScan:
    tests: list[dict[str, Any]] = field(default_factory=list)
    test_targets: list[dict[str, str]] = field(default_factory=list)


def _python_test_cases(tree: ast.Module) -> list[str]:
    cases: list[str] = []

    def add_function(node: ast.AST) -> None:
        name = getattr(node, "name", "")
        if name.startswith("test_"):
            cases.append(name)

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            add_function(node)
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    add_function(child)
    return cases


def _python_imported_modules(
    tree: ast.Module,
    module_names: set[str],
) -> list[str]:
    imports: set[str] = set()

    def add_module(name: str) -> None:
        if name in module_names:
            imports.add(name)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                if name == "bookfriend" or name.startswith("bookfriend."):
                    add_module(name)
        elif isinstance(node, ast.ImportFrom):
            if node.level != 0:
                continue
            base = node.module or ""
            if not (base == "bookfriend" or base.startswith("bookfriend.")):
                continue
            add_module(base)
            for alias in node.names:
                if alias.name != "*":
                    add_module(f"{base}.{alias.name}")
    return sorted(imports)


def _extract_js_titles(text: str) -> list[str]:
    code = mask_javascript(text, keep_strings=True)
    titles: list[str] = []
    for match in _TEST_CALL_RE.finditer(code):
        chain = match.group(1) or ""
        if _DISALLOWED_CHAIN.search(chain):
            continue
        title = match.group(3)
        titles.append(title.replace("\\\n", "\n"))
    return titles


def collect_tests(
    repo: Path,
    listing_files: list[str],
    python_module_names: set[str],
    frontend_src_paths: set[str],
) -> TestScan:
    """Collect tests/cases and direct test -> indexed module mappings."""
    tests: list[dict[str, Any]] = []
    targets: set[tuple[str, str]] = set()
    module_id_by_name = {name: f"py:{name}" for name in python_module_names}
    ts_module_ids = {f"ts:{path}" for path in frontend_src_paths}

    python_test_paths: list[str] = []
    ts_test_paths: list[str] = []
    for rel in listing_files:
        name = rel.rsplit("/", 1)[-1]
        if rel.startswith("tests/") and name.startswith("test_") and name.endswith(".py"):
            python_test_paths.append(rel)
        elif rel == "frontend/e2e/fixture_server.py":
            python_test_paths.append(rel)
        elif rel.startswith("frontend/tests/") and name.endswith((".test.ts", ".test.tsx")):
            ts_test_paths.append(rel)
        elif rel.startswith("frontend/e2e/") and name.endswith(".spec.ts"):
            ts_test_paths.append(rel)

    for rel in sorted(python_test_paths):
        text = read_repo_text(repo, rel)
        try:
            tree = ast.parse(text, filename=rel)
        except SyntaxError as exc:
            line = exc.lineno or 1
            raise KnowledgeError(
                "index", f"Python 语法错误：{rel}:{line}（{exc.msg}）"
            ) from exc
        if rel.startswith("tests/acceptance/"):
            kind = "acceptance"
        elif rel == "frontend/e2e/fixture_server.py":
            kind = "e2e"
        else:
            kind = "unit"
        cases = _python_test_cases(tree) if kind != "e2e" else []
        tests.append(
            {"path": rel, "language": "python", "kind": kind, "cases": cases}
        )
        for module_name in _python_imported_modules(tree, python_module_names):
            targets.add((rel, module_id_by_name[module_name]))

    for rel in sorted(ts_test_paths):
        text = read_repo_text(repo, rel)
        if rel.startswith("frontend/tests/"):
            kind = "unit"
        else:
            kind = "e2e"
        cases = _extract_js_titles(text)
        tests.append(
            {"path": rel, "language": "typescript", "kind": kind, "cases": cases}
        )
        for spec in import_specifiers(text):
            resolved = resolve_specifier(rel, spec, frontend_src_paths)
            if resolved is not None and f"ts:{resolved}" in ts_module_ids:
                targets.add((rel, f"ts:{resolved}"))

    tests.sort(key=lambda item: item["path"])
    target_list = [
        {"test": test, "module": module} for test, module in sorted(targets)
    ]
    return TestScan(tests=tests, test_targets=target_list)


def module_names_from_paths(python_paths: list[str]) -> set[str]:
    return {module_name_for_path(path) for path in python_paths}
