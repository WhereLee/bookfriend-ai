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
