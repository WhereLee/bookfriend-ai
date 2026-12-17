from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from novel_harness.config import PROJECT_ROOT

from .harness.session.jsonl import JsonlSessionPersistence
from .harness.session.types import SessionNotFoundError
from .journal_projector import (
    JOURNAL_PROJECTION_ENV,
    JournalProjector,
    journal_projection_enabled,
)
from .library import BookRecord, Library


class _NoSessions:
    def __init__(self, root: Path) -> None:
        self.root = root

    def list_ids(self) -> list[str]:
        return []

    def path(self, session_id: str) -> Path:
        return self.root / f"{session_id}.jsonl"

    def read_header(self, session_id: str) -> Any:
        raise SessionNotFoundError(session_id)

    def open(self, session_id: str, *, access: str = "read") -> Any:
        raise SessionNotFoundError(session_id)


def _default_library_root() -> Path:
    raw = os.environ.get("BOOKFRIEND_LIBRARY_ROOT", "").strip()
    if raw:
        return Path(raw).expanduser()
    return PROJECT_ROOT / "data" / "library"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bookfriend journal",
        description="Journal 回填/对账（只读 durable 会话事件；不调用 LLM、不联网）",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    backfill = sub.add_parser(
        "backfill",
        help="按书把 durable 会话事件投影到 knowledge/journal.jsonl",
    )
    backfill.add_argument(
        "--library-root",
        default=str(_default_library_root()),
        help="书库根目录（默认 BOOKFRIEND_LIBRARY_ROOT 或 data/library）",
    )
    backfill.add_argument(
        "--book",
        action="append",
        default=[],
        metavar="BOOK_ID",
        help="只处理指定书，可重复；默认全部书",
    )
    backfill.add_argument(
        "--dry-run",
        action="store_true",
        help="只读预演：不写 journal/状态/归档/DB，只输出将新增/归档条数",
    )
    backfill.add_argument(
        "--batch",
        type=int,
        default=50,
        metavar="N",
        help="每批处理的会话数（默认 50；每批一次批量 append + 一次状态原子写）",
    )
    backfill.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="输出 JSON 汇总",
    )
    return parser


def _totals(reports: list[dict[str, Any]]) -> dict[str, Any]:
    keys = (
        "sessions",
        "sessions_processed",
        "sessions_changed",
        "sessions_skipped",
        "entries_new",
        "entries_appended",
        "entries_existing",
        "full_projections",
        "archived_entries",
        "tombstone_entries_removed",
        "events_scanned",
        "bytes_read",
    )
    totals: dict[str, Any] = {"books": len(reports)}
    for key in keys:
        totals[key] = sum(int(report.get(key) or 0) for report in reports)
    totals["cursor_repaired"] = sum(
        1 for report in reports if report.get("cursor_repaired")
    )
    totals["warnings"] = sum(
        len(report.get("warnings") or []) for report in reports
    )
    return totals


def _print_report(
    reports: list[dict[str, Any]],
    *,
    dry_run: bool,
    enabled: bool,
    library_root: Path,
) -> None:
    mode = "dry-run" if dry_run else "apply"
    print(
        f"journal backfill ({mode}): library={library_root} "
        f"projection={'on' if enabled else 'off'}"
    )
    if not reports:
        print("没有书需要回填")
        return
    for report in reports:
        cursor = ""
        if report.get("cursor_repaired"):
            cursor = (
                f" cursor={report.get('cursor_before') or '(empty)'}->"
                f"{report.get('cursor_after') or '(empty)'}"
            )
        print(
            f"- {report['book_id']} fp={report['fingerprint'] or '(none)'} "
            f"sessions={report['sessions']} "
            f"changed={report['sessions_changed']} "
            f"skipped={report['sessions_skipped']} "
            f"new={report['entries_new']} "
            f"appended={report['entries_appended']} "
            f"existing={report['entries_existing']} "
            f"archived={report['archived_entries']} "
            f"tombstoned={report['tombstone_entries_removed']}"
            f"{cursor}"
        )
        for warning in report.get("warnings") or []:
            print(f"  warning: {warning}", file=sys.stderr)
    totals = _totals(reports)
    print(
        "totals: "
        f"books={totals['books']} sessions={totals['sessions']} "
        f"changed={totals['sessions_changed']} new={totals['entries_new']} "
        f"appended={totals['entries_appended']} "
        f"existing={totals['entries_existing']} "
        f"archived={totals['archived_entries']} "
        f"tombstoned={totals['tombstone_entries_removed']} "
        f"cursor_repaired={totals['cursor_repaired']}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command != "backfill":
        return 2
    library_root = Path(args.library_root).expanduser()
    enabled = journal_projection_enabled()
    if not args.dry_run and not enabled:
        print(
            f"{JOURNAL_PROJECTION_ENV}=off；未执行回填（不写盘）。"
            "如需回填请先设为 on 再执行。",
            file=sys.stderr,
        )
        return 2
    if not library_root.is_dir():
        if args.book:
            print(f"找不到书库：{library_root}", file=sys.stderr)
            return 2
        reports: list[dict[str, Any]] = []
        library: Library | None = None
    else:
        library = Library(library_root)
        if args.book:
            selected: list[BookRecord] = []
            for book_id in args.book:
                record = library.get(book_id)
                if record is None:
                    print(f"找不到书：{book_id}", file=sys.stderr)
                    return 2
                selected.append(record)
        else:
            selected = sorted(
                library.list(),
                key=lambda item: (item.created_at, item.id),
            )
        if not selected:
            reports = []
        else:
            sessions_root = library_root.parent / "harness" / "sessions"
            persistence: Any
            if sessions_root.is_dir():
                persistence = JsonlSessionPersistence(sessions_root)
            else:
                persistence = _NoSessions(sessions_root)
            projector = JournalProjector(persistence, library.get)
            reports = []
            try:
                for record in selected:
                    report = projector.reconcile_book(
                        record,
                        dry_run=bool(args.dry_run),
                        batch_size=max(1, int(args.batch)),
                    )
                    reports.append(report.to_dict())
            except Exception as exc:
                print(
                    f"Journal 回填失败：{type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
                return 1
    if args.as_json:
        payload = {
            "command": "backfill",
            "dry_run": bool(args.dry_run),
            "enabled": enabled,
            "library_root": str(library_root),
            "books": reports,
            "totals": _totals(reports),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_report(
            reports,
            dry_run=bool(args.dry_run),
            enabled=enabled,
            library_root=library_root,
        )
    return 0


__all__ = ["build_parser", "main"]
