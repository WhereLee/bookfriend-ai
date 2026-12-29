from __future__ import annotations

import ast
import os
import subprocess
import sys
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
    admin_dir = NOVEL_APP / "memory_admin"
    assert admin_dir.is_dir(), "novel_app/memory_admin must exist under memory-admin contract"
    for root in (LOCAL, HARNESS, NOVEL):
        for path in sorted(root.rglob("*.py")):
            for lineno, name in _module_imports(path):
                if _matches(name, "bookfriend.novel_app.memory"):
                    raise AssertionError(
                        f"{path.relative_to(SRC)}:{lineno}: inner layer imports memory: {name}"
                    )
                if _matches(name, "bookfriend.novel_app.memory_admin"):
                    raise AssertionError(
                        f"{path.relative_to(SRC)}:{lineno}: inner layer imports memory_admin: {name}"
                    )
    approved_memory_deps = {"jieba"}
    removed_memory_deps = {"psycopg", "onnxruntime", "tokenizers", "rank_bm25"}
    for path in sorted(admin_dir.rglob("*.py")):
        for lineno, name in _module_imports(path):
            for dep in approved_memory_deps:
                if _matches(name, dep):
                    raise AssertionError(
                        f"{path.relative_to(SRC)}:{lineno}: memory_admin imports "
                        f"memory-only dependency: {name}"
                    )
    for path in sorted(SRC.rglob("*.py")):
        for lineno, name in _module_imports(path):
            for dep in removed_memory_deps:
                if _matches(name, dep):
                    raise AssertionError(
                        f"{path.relative_to(SRC)}:{lineno}: imports removed memory dependency: {name}"
                    )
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


def test_pythonic_module_boundaries_and_lazy_package_entries() -> None:
    shared = NOVEL_APP / "shared_contracts.py"
    assert shared.is_file(), "novel_app/shared_contracts.py must exist as a leaf contract"
    shared_imports = _module_imports(shared)
    violations = [
        f"shared_contracts.py:{lineno}: {name}"
        for lineno, name in shared_imports
        if name.startswith("bookfriend")
    ]
    assert not violations, f"shared_contracts must stay a stdlib-only leaf: {violations}"

    memory_dir = NOVEL_APP / "memory"
    memory_forbidden = (
        "bookfriend.novel_app.memory_admin",
        "bookfriend.novel_app.policy",
        "bookfriend.novel_app.domain",
    )
    for path in sorted(memory_dir.rglob("*.py")):
        for lineno, name in _module_imports(path):
            for forbidden in memory_forbidden:
                if _matches(name, forbidden):
                    raise AssertionError(
                        f"{path.relative_to(SRC)}:{lineno}: memory core must not import "
                        f"{forbidden}: {name}"
                    )

    admin_dir = NOVEL_APP / "memory_admin"
    admin_forbidden = (
        "bookfriend.novel_app.policy",
        "bookfriend.novel_app.domain",
        "bookfriend.novel_app.feature",
        "bookfriend.novel_app.memory.lifecycle",
        "bookfriend.novel_app.memory.facade",
    )
    for path in sorted(admin_dir.rglob("*.py")):
        for lineno, name in _module_imports(path):
            for forbidden in admin_forbidden:
                if _matches(name, forbidden):
                    raise AssertionError(
                        f"{path.relative_to(SRC)}:{lineno}: memory_admin must use ports, "
                        f"not {forbidden}: {name}"
                    )

    helper_modules = (
        NOVEL_APP / "policy.py",
        NOVEL_APP / "domain.py",
    )
    for path in helper_modules:
        for lineno, name in _module_imports(path):
            if _matches(name, "bookfriend.novel_app.memory") or _matches(
                name, "bookfriend.novel_app.memory_admin"
            ):
                raise AssertionError(
                    f"{path.relative_to(SRC)}:{lineno}: policy/domain must use "
                    f"shared_contracts instead of memory contexts: {name}"
                )
    domain_policy = _module_imports(NOVEL_APP / "domain.py")
    assert not any(_matches(name, "bookfriend.novel_app.policy") for _, name in domain_policy)

    tools_imports = _module_imports(admin_dir / "tools.py")
    assert any(
        _matches(name, "bookfriend.novel_app.memory_admin.ports")
        for _, name in tools_imports
    ), "memory_admin tools must depend on the MemoryAdminService port module"

    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(
            [str(SRC), os.environ.get("PYTHONPATH", "")]
        ).strip(os.pathsep),
        "BOOKFRIEND_MEMORY_ENABLED": "false",
    }
    lazy_cases = {
        "policy": (
            "import sys, bookfriend.novel_app.policy; "
            "assert 'bookfriend.novel_app.memory' not in sys.modules; "
            "assert 'bookfriend.novel_app.memory_admin' not in sys.modules; "
            "assert 'bookfriend.novel_app.feature' not in sys.modules"
        ),
        "memory_context": (
            "import sys, bookfriend.novel_app.memory.context; "
            "assert 'bookfriend.novel_app.memory.lifecycle' not in sys.modules; "
            "assert 'bookfriend.novel_app.memory.facade' not in sys.modules; "
            "assert 'bookfriend.novel_app.memory_admin' not in sys.modules"
        ),
        "memory_facade": (
            "import sys, bookfriend.novel_app.memory.facade; "
            "assert 'bookfriend.novel_app.memory.lifecycle' not in sys.modules; "
            "assert 'bookfriend.novel_app.memory_admin' not in sys.modules"
        ),
        "memory_admin_constants": (
            "import sys, bookfriend.novel_app.memory_admin.constants; "
            "assert 'bookfriend.novel_app.memory_admin.tools' not in sys.modules; "
            "assert 'bookfriend.novel_app.memory' not in sys.modules"
        ),
        "memory_package": (
            "import sys, bookfriend.novel_app.memory as m; "
            "assert 'bookfriend.novel_app.memory.lifecycle' not in sys.modules; "
            "from bookfriend.novel_app.memory import build_memory_components; "
            "from bookfriend.novel_app.memory.lifecycle import build_memory_components as impl; "
            "assert build_memory_components is impl"
        ),
    }
    for label, script in lazy_cases.items():
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=REPO,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, (
            f"lazy/import boundary failed ({label}): {result.stderr.strip()}"
        )
