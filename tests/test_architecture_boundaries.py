from __future__ import annotations

import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
LOCAL = SRC / "bookfriend" / "local"
HARNESS = SRC / "bookfriend" / "harness"
NOVEL = SRC / "bookfriend" / "novel"
NOVEL_APP = SRC / "bookfriend" / "novel_app"


def _module_imports(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    relative = path.relative_to(SRC).with_suffix("").parts
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = list(relative[: -node.level])
                if node.module:
                    base.extend(node.module.split("."))
                    found.append((node.lineno, ".".join(base)))
                for alias in node.names:
                    found.append((node.lineno, ".".join([*base, alias.name])))
            elif node.module:
                found.append((node.lineno, node.module))
                found.extend(
                    (node.lineno, f"{node.module}.{alias.name}")
                    for alias in node.names
                )
    return found


def _matches(name: str, module: str) -> bool:
    return name == module or name.startswith(f"{module}.")


def test_local_package_has_no_novel_or_feature_dependencies() -> None:
    violations: list[str] = []
    for path in sorted(LOCAL.rglob("*.py")):
        for lineno, name in _module_imports(path):
            if _matches(name, "bookfriend.novel"):
                violations.append(f"{path.name}:{lineno}: {name}")
            if _matches(name, "bookfriend.novel_app"):
                violations.append(f"{path.name}:{lineno}: {name}")
            if name.startswith("bookfriend.local.novel_") or (
                path.parent == LOCAL and path.name.startswith("novel_")
            ):
                violations.append(f"{path.name}:{lineno}: {name}")
    assert not violations, (
        "generic local modules must not import novel or novel_app; move feature "
        f"wiring into the composition/feature layer: {violations[:12]}"
    )
    for removed in ("novel_api.py", "novel_domain.py", "novel_mode.py"):
        assert not (LOCAL / removed).exists(), removed


def test_local_package_has_no_novel_textual_coupling() -> None:
    violations: list[str] = []
    for path in sorted(LOCAL.rglob("*.py")):
        if "novel" in path.read_text(encoding="utf-8").lower():
            violations.append(str(path.relative_to(SRC)))
    assert not violations, (
        "generic local modules must not mention novel; declare feature-owned "
        f"prefixes/seams on LocalFeature instead: {violations}"
    )


def test_novel_app_is_not_imported_by_inner_layers() -> None:
    violations: list[str] = []
    for root in (LOCAL, HARNESS, NOVEL):
        for path in sorted(root.rglob("*.py")):
            for lineno, name in _module_imports(path):
                if _matches(name, "bookfriend.novel_app"):
                    violations.append(
                        f"{path.relative_to(SRC)}:{lineno}: {name}"
                    )
    assert not violations, (
        "novel_app must remain an outer composition layer and must not be "
        f"imported by local/harness/novel: {violations[:12]}"
    )
    assert NOVEL_APP.is_dir()


def test_memory_system_spec_v2_boundaries() -> None:
    for owner, path in (
        ("harness", HARNESS / "memory"),
        ("local", LOCAL / "memory"),
        ("novel", NOVEL / "memory"),
    ):
        assert not path.exists(), f"{owner}/memory must stay removed"
    memory_dir = NOVEL_APP / "memory"
    assert memory_dir.is_dir(), "novel_app/memory must exist under Spec v2"
    for root in (LOCAL, HARNESS, NOVEL):
        for path in sorted(root.rglob("*.py")):
            for lineno, name in _module_imports(path):
                if _matches(name, "bookfriend.novel_app.memory"):
                    raise AssertionError(
                        f"{path.relative_to(SRC)}:{lineno}: inner layer imports memory: {name}"
                    )
    for path in sorted(SRC.rglob("*.py")):
        for lineno, name in _module_imports(path):
            if (
                _matches(name, "bookfriend.harness.memory")
                or _matches(name, "bookfriend.local.memory")
                or _matches(name, "bookfriend.novel.memory")
            ):
                raise AssertionError(
                    f"{path.relative_to(SRC)}:{lineno}: imports removed memory module: {name}"
                )
        text = path.read_text(encoding="utf-8")
        if "InMemoryMemoryStore" in text:
            raise AssertionError(
                f"production code must not define/use InMemoryMemoryStore: {path.relative_to(SRC)}"
            )
