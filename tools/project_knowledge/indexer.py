"""Assemble the deterministic fact index from static extraction results."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import GENERATOR, SCHEMA_VERSION
from .extract_frontend import scan_frontend
from .extract_python import scan_python
from .extract_tests import collect_tests
from .fingerprint import Fingerprint, compute_fingerprint
from .paths import RepoFiles, walk_repo
from .registries import Registries


@dataclass
class IndexResult:
    index: dict[str, Any]
    fingerprint: Fingerprint
    listing: RepoFiles


def build_index(
    repo: Path,
    registries: Registries,
    listing: RepoFiles | None = None,
    fingerprint: Fingerprint | None = None,
) -> IndexResult:
    """Build the full in-memory index (README §3)."""
    listing = listing or walk_repo(repo)
    fingerprint = fingerprint or compute_fingerprint(repo, listing)
    python_files = [
        rel
        for rel in listing.files
        if rel.startswith("src/bookfriend/") and rel.endswith(".py")
    ]
    frontend_files = [
        rel
        for rel in listing.files
        if rel.startswith("frontend/src/") and rel.endswith((".ts", ".tsx"))
    ]
    python_scan = scan_python(repo, python_files)
    frontend_scan = scan_frontend(repo, frontend_files)
    test_scan = collect_tests(
        repo,
        list(listing.files),
        {module["name"] for module in python_scan.modules},
        set(frontend_scan.source_paths),
    )

    modules = sorted(
        python_scan.modules + frontend_scan.modules, key=lambda item: item["id"]
    )
    symbols = sorted(
        python_scan.symbols + frontend_scan.symbols,
        key=lambda item: (item["path"], item["line"], item["id"]),
    )
    calls = sorted(
        python_scan.calls + frontend_scan.calls,
        key=lambda item: (item["from"], item["line"], item["to"]),
    )
    routes = sorted(
        python_scan.routes,
        key=lambda item: (item["file"], item["line"], item["path"], item["method"]),
    )
    tools = sorted(
        python_scan.tools,
        key=lambda item: (item["module"], item["line"], item["name"]),
    )
    source_kinds = sorted(
        python_scan.source_kinds,
        key=lambda item: (item["module"], item["line"], item["constant"]),
    )
    test_cases = sum(len(item["cases"]) for item in test_scan.tests)
    stats = {
        "pythonModules": len(python_scan.modules),
        "frontendModules": len(frontend_scan.modules),
        "modules": len(modules),
        "symbols": len(symbols),
        "calls": len(calls),
        "routes": len(routes),
        "tools": len(tools),
        "tests": len(test_scan.tests),
        "testCases": test_cases,
        "contracts": len(registries.contracts),
        "decisions": len(registries.decisions),
        "benchmarkCases": len(registries.benchmark_cases),
    }
    index: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "generator": dict(GENERATOR),
        "sourceFingerprint": fingerprint.value,
        "inputs": {"count": fingerprint.inputs},
        "stats": stats,
        "modules": modules,
        "symbols": symbols,
        "calls": calls,
        "routes": routes,
        "tools": tools,
        "sourceKinds": source_kinds,
        "tests": test_scan.tests,
        "testTargets": test_scan.test_targets,
    }
    return IndexResult(index=index, fingerprint=fingerprint, listing=listing)
