from __future__ import annotations

from pathlib import Path

from bookfriend.architecture import ACCEPTED_BASELINE, scan, summarize


def test_no_new_layering_violations() -> None:
    root = Path(__file__).resolve().parents[1] / "src"
    report = summarize(scan(root))
    assert report["new_violations"] == [], report["new_violations"]


def test_baseline_debt_is_exact() -> None:
    root = Path(__file__).resolve().parents[1] / "src"
    report = summarize(scan(root))
    assert set(report["violations"]) == set(ACCEPTED_BASELINE)


def test_audit_covers_core_layers() -> None:
    root = Path(__file__).resolve().parents[1] / "src"
    report = summarize(scan(root))
    nodes = set(report["nodes"])
    assert {"bookfriend.app", "bookfriend.harness"} <= nodes


def test_harness_does_not_import_business_or_app_layers() -> None:
    root = Path(__file__).resolve().parents[1] / "src"
    edges = scan(root)
    assert [edge for edge in edges if edge.source == "bookfriend.harness"] == []


def test_package_init_relative_imports_resolve_within_package(tmp_path: Path) -> None:
    package = tmp_path / "bookfriend" / "harness" / "domain"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        "from ..tools.errors import DomainCompositionError\n"
        "from .registry import Registry\n",
        encoding="utf-8",
    )
    (tmp_path / "bookfriend" / "harness" / "tools").mkdir(parents=True)
    (tmp_path / "bookfriend" / "harness" / "tools" / "__init__.py").write_text(
        "", encoding="utf-8"
    )
    edges = scan(tmp_path)
    assert edges == []
