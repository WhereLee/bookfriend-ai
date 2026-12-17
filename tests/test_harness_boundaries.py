from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src" / "bookfriend"
HARNESS = ROOT / "harness"
FORBIDDEN = (
    "bookfriend.local",
    "bookfriend.app",
    "bookfriend.domains",
    "bookfriend.quota",
    "novel_harness",
)


def test_harness_does_not_import_local_or_legacy_layers() -> None:
    violations: list[str] = []
    for path in sorted(HARNESS.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        relative = path.relative_to(ROOT).with_suffix("")
        package = ".".join(relative.parts)
        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.level:
                    base = package.split(".")[:-1]
                    keep = len(base) - (node.level - 1)
                    targets.append(".".join(base[:keep] + [node.module]))
                else:
                    targets.append(node.module)
            elif isinstance(node, ast.Import):
                targets.extend(alias.name for alias in node.names)
            for target in targets:
                if any(
                    target == item or target.startswith(item + ".")
                    for item in FORBIDDEN
                ):
                    violations.append(f"{relative}: {target}")
    assert violations == []


def test_harness_has_no_bookfriend_specific_env_names() -> None:
    hits: list[str] = []
    for path in sorted(HARNESS.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        if "BOOKFRIEND_" in text:
            hits.append(str(path.relative_to(ROOT)))
    assert hits == []
