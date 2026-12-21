from __future__ import annotations
import ast
import sys
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
HARNESS = SRC / "bookfriend" / "harness"

def _imports(path: Path) -> list[tuple[int, str, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    parts = path.relative_to(SRC).with_suffix("").parts
    found: list[tuple[int, str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, "import", alias.name))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = list(parts[: -node.level])
                if node.module:
                    targets = [".".join([*base, *node.module.split(".")])]
                else:
                    targets = [
                        ".".join([*base, alias.name]) for alias in node.names
                    ]
                for target in targets:
                    found.append((node.lineno, "relative", target))
            else:
                found.append((node.lineno, "from", node.module or ""))
                for alias in node.names:
                    found.append(
                        (node.lineno, "from-name", f"{node.module}.{alias.name}")
                    )
    return found

def test_harness_imports_are_stdlib_or_harness_only() -> None:
    allowed_prefixes = ("bookfriend.harness", "bookfriend.harness.")
    stdlib = set(sys.stdlib_module_names)
    violations: list[str] = []
    files = sorted(HARNESS.rglob("*.py"))
    assert files, "harness package has no Python files"
    for path in files:
        for lineno, kind, name in _imports(path):
            top = name.split(".")[0]
            if top == "bookfriend":
                if name != "bookfriend.harness" and not name.startswith(allowed_prefixes):
                    violations.append(f"{path.relative_to(REPO)}:{lineno}: {kind} {name}")
            elif top not in stdlib:
                violations.append(f"{path.relative_to(REPO)}:{lineno}: {kind} {name}")
    assert not violations, "harness boundary violations: " + "; ".join(violations[:12])
