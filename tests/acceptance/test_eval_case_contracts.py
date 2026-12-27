"""独立验收：评测器 run_case / wait_for_turn 的超时与错误分支（task-12 缺口 4）。

契约锚点：
- docs/novel.md §10：`run_case` 每题新建会话；`--timeout` 为每题超时；
  `execute_cases` 记录每题失败后继续运行。
- docs/verification.md §4 验收缺口 + Lead 裁决（2026-12-27）：
  * 模型/适配器错误回合无 assistant 文本时，`run_case` 必须结束等待并返回
    `status == "error"`，`error` 同时包含 `lastTurnError.code` 与 `message`，
    不得误报 timeout 或被 cancel 吞掉；
  * 真正挂起（无输出、无错误）仍为 `status == "timeout"`；
  * `retryState.active` 期间不得提前结束；`CONTENT_REFUSED` 自动重试耗尽（无文本）
    后返回 error；
  * 缺失书等 setup 失败经 SessionPolicy 映射为 `LocalError`（非字面 `NovelError:`），
    `status == "error"` 且 error 含映射类名/消息。

期望值全部为独立字面量；不 import 生产常量作为 expected。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from bookfriend.harness.llm import BlockStart, TextDelta
from bookfriend.novel_app.eval import BookCorpus, run_case, wait_for_turn
from support.local import make_novel_runtime, wait_view
from support.scripted import error_script

SAMPLE_BOOK = (
    "第1章 初遇\n"
    "郭靖在张家口遇见黄蓉。\n"
    "黄蓉扮成小叫化。\n"
    "第2章 重逢\n"
    "郭靖送出汗血宝马。\n"
)
CASE = {
    "id": "T-01",
    "type": "clue",
    "difficulty": "easy",
    "question": "郭靖在哪里遇见黄蓉？",
    "answerPoints": ["张家口"],
    "evidence": [
        {"seq": 1, "chapter": 1, "title": "初遇", "lines": [[1, 1]], "note": "初遇"}
    ],
    "pitfalls": ["答成桃花岛"],
    "judge": "线索题：事实准确",
}


def _novel_setup(
    tmp_path: Path, scripts: list[object]
) -> tuple[Any, Any, BookCorpus, dict[str, Any]]:
    runtime, adapter, feature = make_novel_runtime(
        tmp_path / "data",
        scripts,
        compact_enabled=False,
        jobs_enabled=False,
        subagents_enabled=False,
    )
    library = feature.session_policy.library
    book = library.import_upload(
        SAMPLE_BOOK.encode("utf-8"), "sample.txt", title="样本"
    )["book"]
    return runtime, adapter, BookCorpus(library, book["id"]), book


def test_run_case_model_error_returns_error_with_code_and_message(
    tmp_path: Path,
) -> None:
    runtime, adapter, corpus, book = _novel_setup(
        tmp_path, [RuntimeError("adapter exploded")]
    )
    try:
        started = time.monotonic()
        result = run_case(
            runtime,
            corpus,
            CASE,
            book_id=book["id"],
            timeout_s=3.0,
            poll_s=0.02,
        )
        elapsed = time.monotonic() - started

        assert result["status"] == "error"
        assert result["error"] is not None
        assert "UNKNOWN" in result["error"]
        assert "adapter exploded" in result["error"]
        assert "timeout" not in result["error"].lower()
        assert result["assistantTexts"] == []
        assert result["sessionId"] is not None
        assert len(adapter.calls) == 1
        assert elapsed < 2.0, f"wait_for_turn did not stop on the error turn: {elapsed:.2f}s"

        view = runtime.get_session(result["sessionId"])
        assert view["status"] == "idle"
        assert view["lastTurnError"] == {
            "kind": "error",
            "code": "UNKNOWN",
            "message": "adapter exploded",
            "retryable": False,
        }
    finally:
        runtime.close()


def test_run_case_hanging_model_remains_timeout(tmp_path: Path) -> None:
    def hanging(options: Any):
        yield BlockStart(index=0, block_type="text")
        yield TextDelta(index=0, text="still thinking")
        options.cancel.wait(10.0)

    runtime, adapter, corpus, book = _novel_setup(tmp_path, [hanging])
    try:
        started = time.monotonic()
        result = run_case(
            runtime,
            corpus,
            CASE,
            book_id=book["id"],
            timeout_s=0.4,
            poll_s=0.02,
        )
        elapsed = time.monotonic() - started

        assert result["status"] == "timeout"
        assert result["error"] == "timeout after 0.4s"
        assert "timeout" in result["error"].lower()
        assert elapsed < 3.0
        assert len(adapter.calls) == 1

        view = runtime.get_session(result["sessionId"])
        assert view.get("lastTurnError") is None
        wait_view(runtime, result["sessionId"], lambda item: item["status"] == "idle")
    finally:
        runtime.close()


def test_run_case_content_refused_auto_retry_exhaustion_returns_error(
    tmp_path: Path,
) -> None:
    scripts = [
        error_script("CONTENT_REFUSED", "filtered"),
        error_script("CONTENT_REFUSED", "filtered"),
        error_script("CONTENT_REFUSED", "filtered"),
    ]
    runtime, adapter, corpus, book = _novel_setup(tmp_path, scripts)
    try:
        result = run_case(
            runtime,
            corpus,
            CASE,
            book_id=book["id"],
            timeout_s=5.0,
            poll_s=0.02,
        )

        assert result["status"] == "error"
        assert result["error"] is not None
        assert "CONTENT_REFUSED" in result["error"]
        assert "filtered" in result["error"]
        assert "timeout" not in result["error"].lower()
        assert result["assistantTexts"] == []
        assert len(adapter.calls) == 3, "auto retries must finish before the case completes"

        view = runtime.get_session(result["sessionId"])
        assert view["status"] == "idle"
        assert view["retryState"] == {
            "code": "CONTENT_REFUSED",
            "attempt": 2,
            "maxAttempts": 2,
            "active": False,
            "exhausted": True,
        }
        assert view["lastTurnError"]["code"] == "CONTENT_REFUSED"
    finally:
        runtime.close()


def test_run_case_missing_book_is_recorded_as_mapped_error(tmp_path: Path) -> None:
    runtime, adapter, corpus, _book = _novel_setup(tmp_path, [])
    try:
        result = run_case(
            runtime,
            corpus,
            CASE,
            book_id="book-missing-xyz",
            timeout_s=1.0,
            poll_s=0.02,
        )

        assert result["status"] == "error"
        assert result["error"] is not None
        assert "LocalError" in result["error"]
        assert "book-missing-xyz" in result["error"]
        assert "找不到书" in result["error"]
        assert result["sessionId"] is None
        assert adapter.calls == []
    finally:
        runtime.close()


class _StubRuntime:
    def __init__(self, view: dict[str, Any]) -> None:
        self.view = view
        self.calls = 0

    def get_session(self, session_id: str) -> dict[str, Any]:
        assert session_id == "stub-session"
        self.calls += 1
        return self.view


def test_wait_for_turn_returns_timed_out_true_when_view_never_finishes() -> None:
    runtime = _StubRuntime(
        {
            "status": "running",
            "busy": True,
            "eventCount": 2,
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "question"}]}
            ],
            "subagents": {"capacity": {"forSession": 0}, "subagents": []},
        }
    )
    started = time.monotonic()
    view, timed_out = wait_for_turn(
        runtime,
        "stub-session",
        before_event_count=1,
        timeout_s=0.08,
        poll_s=0.005,
    )
    elapsed = time.monotonic() - started

    assert timed_out is True
    assert view["status"] == "running"
    assert elapsed < 2.0
    assert runtime.calls >= 1


def test_wait_for_turn_does_not_finish_while_retry_state_active() -> None:
    runtime = _StubRuntime(
        {
            "status": "idle",
            "busy": False,
            "eventCount": 6,
            "messages": [],
            "lastTurnError": {
                "kind": "error",
                "code": "CONTENT_REFUSED",
                "message": "filtered",
                "retryable": True,
            },
            "retryState": {
                "code": "CONTENT_REFUSED",
                "attempt": 1,
                "maxAttempts": 2,
                "active": True,
                "exhausted": False,
            },
            "subagents": {"capacity": {"forSession": 0}, "subagents": []},
        }
    )
    view, timed_out = wait_for_turn(
        runtime,
        "stub-session",
        before_event_count=1,
        timeout_s=0.08,
        poll_s=0.005,
    )

    assert timed_out is True
    assert view["retryState"]["active"] is True
    assert runtime.calls >= 1


def test_wait_for_turn_finishes_on_terminal_error_without_assistant_text() -> None:
    runtime = _StubRuntime(
        {
            "status": "idle",
            "busy": False,
            "eventCount": 6,
            "messages": [],
            "lastTurnError": {
                "kind": "error",
                "code": "UNKNOWN",
                "message": "adapter exploded",
                "retryable": False,
            },
            "subagents": {"capacity": {"forSession": 0}, "subagents": []},
        }
    )
    view, timed_out = wait_for_turn(
        runtime,
        "stub-session",
        before_event_count=1,
        timeout_s=0.5,
        poll_s=0.005,
        quiet_s=0.001,
    )

    assert timed_out is False
    assert view["lastTurnError"]["code"] == "UNKNOWN"
    assert view["lastTurnError"]["message"] == "adapter exploded"
