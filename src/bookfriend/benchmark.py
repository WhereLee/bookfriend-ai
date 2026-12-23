from __future__ import annotations

import argparse
import ctypes
import json
import platform
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Sequence

from .harness.session import JsonlSessionPersistence, SessionHeader
from .local.config import LocalSettings
from .local.runtime import LocalRuntime
from .novel.service import NovelLibrary

DEFAULT_EVENTS = 20_000
DEFAULT_EXTRA_SESSIONS = 8
DEFAULT_EXTRA_SESSION_EVENTS = 200
SEARCH_PAGE_SIZE = 20
MAX_SEARCH_PAGES = 10
MAX_MESSAGE_PAGES = 30
DEFAULT_ARTIFACT_FILES = 40
DEFAULT_ARTIFACT_SIZE = 4096


def peak_rss_bytes() -> int | None:
    if sys.platform == "win32":
        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_uint32),
                ("PageFaultCount", ctypes.c_uint32),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        psapi.GetProcessMemoryInfo(
            ctypes.c_void_p(kernel32.GetCurrentProcess()),
            ctypes.byref(counters),
            counters.cb,
        )
        return int(counters.WorkingSetSize)
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except OSError:
        pass
    return None


def _timed(fn: Any) -> tuple[Any, float]:
    started = time.perf_counter()
    value = fn()
    return value, round(time.perf_counter() - started, 4)


def _synthetic_session(
    persistence: JsonlSessionPersistence,
    session_id: str,
    event_target: int,
) -> dict[str, Any]:
    started = time.perf_counter()
    handle = persistence.create(SessionHeader(id=session_id, created_at=1))
    session = handle.session
    turn = 0
    while session.seq < event_target:
        turn += 1
        session.append("turn/start", {"turn": turn})
        session.append("step/start", {"turn": turn, "step": 1})
        session.append(
            "user/message",
            {
                "id": f"u-{session_id}-{turn}",
                "role": "user",
                "content": [{"type": "text", "text": f"第 {turn} 个问题：请继续推进剧情。"}],
            },
        )
        session.append(
            "assistant/stream",
            {"turn": turn, "step": 1, "kind": "text", "delta": "正在整理线索"},
        )
        session.append(
            "assistant/message",
            {
                "turn": turn,
                "step": 1,
                "attemptId": f"a-{session_id}-{turn}",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "text",
                            "text": f"第 {turn} 个回答：" + "这是一段用于基准测试的合成回复内容。" * 4,
                        }
                    ],
                },
                "stream": [],
                "usage": {
                    "inputTokens": 20,
                    "outputTokens": 10,
                    "totalTokens": 30,
                    "cacheReadTokens": 0,
                    "cacheWriteTokens": 0,
                    "reasoningTokens": 0,
                },
            },
        )
        session.append("step/end", {"turn": turn, "step": 1})
        session.append("turn/end", {"turn": turn, "reason": {"kind": "completed"}})
    handle.close()
    return {
        "sessionId": session_id,
        "events": session.seq,
        "seconds": round(time.perf_counter() - started, 4),
        "bytes": persistence.path(session_id).stat().st_size,
    }


def benchmark_book(
    book_file: str | None,
    data_dir: Path,
    queries: Sequence[str],
) -> dict[str, Any]:
    library = NovelLibrary(data_dir)
    report: dict[str, Any] = {}
    if book_file:
        source = Path(book_file)
        raw = source.read_bytes()
        started = time.perf_counter()
        imported = library.import_upload(raw, source.name, title=source.stem)
        report["import"] = {
            "seconds": round(time.perf_counter() - started, 4),
            "bookId": imported["book"]["id"],
            "chapterCount": imported["book"]["chapterCount"],
            "charCount": imported["book"]["charCount"],
            "sourceBytes": len(raw),
            "rssBytes": peak_rss_bytes(),
        }
        book_id = imported["book"]["id"]
    else:
        text = (
            "第一章 初遇\n"
            "甲" * 200 + "\n"
            "第二章 重逢\n"
            "乙" * 200 + "\n"
        ).encode("utf-8")
        imported = library.import_upload(text, "synthetic.txt", title="合成基准书")
        book_id = imported["book"]["id"]
        report["import"] = {"bookId": book_id, "chapterCount": 2, "charCount": 412}
    book, seconds = _timed(lambda: library.book_meta(book_id))
    report["book_meta"] = {"seconds": seconds, "chapterCount": book["chapterCount"]}
    chapters_payload, seconds = _timed(lambda: library.chapters_payload(book_id))
    report["chapters_payload"] = {
        "seconds": seconds,
        "chapters": len(chapters_payload["chapters"]),
    }
    read_result, seconds = _timed(lambda: library.read(book_id, 1))
    report["read_chapter"] = {
        "seconds": seconds,
        "lines": len(read_result["lines"]),
        "chars": sum(len(line["text"]) for line in read_result["lines"]),
    }
    if queries:
        query = queries[0]
        cold, seconds = _timed(
            lambda: library.search(book_id, query, offset=0, limit=SEARCH_PAGE_SIZE)
        )
        report["search_cold"] = {
            "seconds": seconds,
            "query": query,
            "totalMatches": cold["totalMatches"],
            "matches": len(cold["matches"]),
        }
        page_seconds: list[float] = []
        page_end = SEARCH_PAGE_SIZE * (MAX_SEARCH_PAGES + 1)
        for offset in range(
            SEARCH_PAGE_SIZE,
            min(cold["totalMatches"], page_end),
            SEARCH_PAGE_SIZE,
        ):
            _, page_time = _timed(
                lambda offset=offset: library.search(
                    book_id, query, offset=offset, limit=SEARCH_PAGE_SIZE
                )
            )
            page_seconds.append(page_time)
        report["search_pages"] = {
            "pages": len(page_seconds),
            "seconds": page_seconds,
            "totalSeconds": round(sum(page_seconds), 4),
        }
        _, seconds = _timed(lambda: library.search(book_id, query, case_sensitive=True))
        report["search_case_sensitive"] = {"seconds": seconds}
        for extra_query in list(queries[1:4]):
            result, seconds = _timed(
                lambda extra_query=extra_query: library.search(
                    book_id, extra_query, offset=0, limit=SEARCH_PAGE_SIZE
                )
            )
            report.setdefault("search_other_queries", []).append(
                {
                    "query": extra_query,
                    "seconds": seconds,
                    "totalMatches": result["totalMatches"],
                }
            )
        _, seconds = _timed(
            lambda: library.search(book_id, query, offset=0, limit=SEARCH_PAGE_SIZE)
        )
        report["search_warm"] = {"seconds": seconds, "query": query}
    return report


def benchmark_sessions(
    data_dir: Path,
    *,
    events: int,
    extra_sessions: int,
) -> dict[str, Any]:
    sessions_dir = data_dir / "sessions"
    persistence = JsonlSessionPersistence(sessions_dir)
    large = _synthetic_session(persistence, "bench-large", events)
    extras = [
        _synthetic_session(
            persistence, f"bench-{index}", DEFAULT_EXTRA_SESSION_EVENTS
        )
        for index in range(1, extra_sessions + 1)
    ]
    report: dict[str, Any] = {
        "generated": [large, *extras],
        "rssBefore": peak_rss_bytes(),
    }
    settings = LocalSettings(
        data_dir=data_dir,
        instructions_files=(),
        instructions="",
        instructions_loaded=(),
        jobs_enabled=False,
        subagents_enabled=False,
        compact_enabled=False,
    )
    runtime, seconds = _timed(lambda: LocalRuntime(settings))
    report["startup_repair"] = {"seconds": seconds}
    try:
        view, seconds = _timed(
            lambda: runtime.get_session("bench-large", )
        )
        report["open_large_session"] = {
            "seconds": seconds,
            "eventCount": view["eventCount"],
            "messagesTotal": view["messagesTotal"],
        }
        repeated, seconds = _timed(lambda: runtime.get_session("bench-large"))
        report["repeat_view"] = {"seconds": seconds, "eventCount": repeated["eventCount"]}
        page_times: list[float] = []
        cursor = view.get("nextBefore")
        while cursor is not None and len(page_times) < MAX_MESSAGE_PAGES:
            page, page_time = _timed(
                lambda cursor=cursor: runtime.get_session_messages(
                    "bench-large", before=cursor
                )
            )
            page_times.append(page_time)
            cursor = page.get("nextBefore") if page.get("hasEarlierMessages") else None
        report["messages_paging"] = {
            "pages": len(page_times),
            "seconds": page_times,
            "totalSeconds": round(sum(page_times), 4),
        }
        listed, seconds = _timed(lambda: runtime.list_sessions())
        report["list_sessions_cold"] = {"seconds": seconds, "count": len(listed)}
        listed2, seconds = _timed(lambda: runtime.list_sessions())
        report["list_sessions_warm"] = {"seconds": seconds, "count": len(listed2)}
        report["rssAfterLoad"] = peak_rss_bytes()
    finally:
        runtime.close()
    # Re-open to measure index-hit listing without loading bodies.
    runtime2, seconds = _timed(lambda: LocalRuntime(settings))
    try:
        listed3, list_seconds = _timed(lambda: runtime2.list_sessions())
        report["reopen_and_list"] = {
            "seconds": round(seconds + list_seconds, 4),
            "repairSeconds": seconds,
            "listSeconds": list_seconds,
            "count": len(listed3),
        }
    finally:
        runtime2.close()
    return report


def benchmark_artifacts(
    data_dir: Path,
    count: int = DEFAULT_ARTIFACT_FILES,
    size: int = DEFAULT_ARTIFACT_SIZE,
) -> dict[str, Any]:
    from .harness.tools import ArtifactStore

    store = ArtifactStore(data_dir / "artifacts", max_total_bytes=count * size // 2)
    started = time.perf_counter()
    for index in range(count):
        store.write(
            "bench-session",
            call_id=f"call-{index}",
            tool_name="bench",
            text="x" * size,
        )
    write_seconds = round(time.perf_counter() - started, 4)
    total = store.total_bytes
    started = time.perf_counter()
    store.delete_session("bench-session")
    delete_seconds = round(time.perf_counter() - started, 4)
    return {
        "filesWritten": count,
        "sizePerFile": size,
        "writeSeconds": write_seconds,
        "totalBytesAfterCap": total,
        "deleteSeconds": delete_seconds,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m bookfriend.benchmark",
        description="Local-only performance benchmark using synthetic sessions and an optional TXT book.",
    )
    parser.add_argument(
        "--book-file",
        default=None,
        help="external TXT file to import into the temporary benchmark data dir (read-only)",
    )
    parser.add_argument(
        "--search-query",
        action="append",
        default=[],
        help="query for book search benchmark (repeatable)",
    )
    parser.add_argument("--events", type=int, default=DEFAULT_EVENTS)
    parser.add_argument("--extra-sessions", type=int, default=DEFAULT_EXTRA_SESSIONS)
    parser.add_argument("--work-dir", default=None)
    parser.add_argument("--keep-data", action="store_true")
    parser.add_argument("--skip-books", action="store_true")
    parser.add_argument("--skip-sessions", action="store_true")
    parser.add_argument("--skip-artifacts", action="store_true")
    parser.add_argument("--output", default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.events <= 0 or args.extra_sessions < 0:
        print("events must be positive and extra-sessions non-negative", file=sys.stderr)
        return 2
    work_dir = (
        Path(args.work_dir)
        if args.work_dir
        else Path(tempfile.mkdtemp(prefix="bookfriend-bench-"))
    )
    work_dir.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "workDir": str(work_dir),
        "peakRssBytes": peak_rss_bytes(),
    }
    try:
        if not args.skip_books:
            report["books"] = benchmark_book(
                args.book_file,
                work_dir / "book-data",
                args.search_query,
            )
        if not args.skip_sessions:
            report["sessions"] = benchmark_sessions(
                work_dir / "session-data",
                events=args.events,
                extra_sessions=args.extra_sessions,
            )
        if not args.skip_artifacts:
            report["artifacts"] = benchmark_artifacts(work_dir / "artifact-data")
        report["peakRssBytesEnd"] = peak_rss_bytes()
        text = json.dumps(report, ensure_ascii=False, indent=2)
        print(text)
        if args.output:
            output = Path(args.output)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(text + "\n", encoding="utf-8")
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"benchmark error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        if not args.keep_data:
            shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "benchmark_artifacts",
    "benchmark_book",
    "benchmark_sessions",
    "main",
    "peak_rss_bytes",
]
