from __future__ import annotations

import threading
import time

from bookfriend.harness.llm.cancel import CancelToken
from bookfriend.harness.tools import (
    TOOL_ABORTED,
    TOOL_ABORTED_BEFORE_DISPATCH,
    ToolPipeline,
    ToolRegistry,
    execute_tool_batch,
)

from v1_03_helpers import call, make_tool


def registry(*tools) -> ToolRegistry:
    result = ToolRegistry()
    for tool in tools:
        result.register(tool)
    return result


def test_tool_context_exposes_timeout_budget_and_cancel() -> None:
    seen: dict[str, object] = {}

    def execute(_args, ctx):
        seen["timeout_s"] = ctx.timeout_s
        seen["cancelled"] = ctx.cancel.cancelled
        return {"text": "ok"}

    pipeline = ToolPipeline(
        registry(make_tool("a", execute, timeout_s=0.75))
    )
    prepared = pipeline.prepare(call("x", name="a"))
    result = pipeline.dispatch(prepared, CancelToken())
    assert not result.is_error
    assert seen == {"timeout_s": 0.75, "cancelled": False}


def test_tool_run_context_is_bound_inside_tool_body() -> None:
    from bookfriend.harness.tools import current_tool_context

    seen: list[bool] = []

    def execute(_args, ctx):
        seen.append(current_tool_context() is ctx)
        return {"text": "ok"}

    for timeout_s in (None, 0.5):
        pipeline = ToolPipeline(
            registry(make_tool("a", execute, timeout_s=timeout_s))
        )
        prepared = pipeline.prepare(call("x", name="a"))
        result = pipeline.dispatch(prepared, CancelToken())
        assert not result.is_error
    assert seen == [True, True]


def test_caller_cancel_interrupts_uncooperative_tool_with_long_timeout() -> None:
    release = threading.Event()

    def execute(_args, _ctx):
        release.wait(30)
        return {"text": "late"}

    pipeline = ToolPipeline(
        registry(make_tool("a", execute, timeout_s=30))
    )
    cancel = CancelToken()
    timer = threading.Timer(0.05, cancel.cancel)
    timer.start()
    started = time.monotonic()
    try:
        batch = execute_tool_batch([call("x", name="a")], pipeline, cancel=cancel)
    finally:
        timer.cancel()
        release.set()
    elapsed = time.monotonic() - started
    assert batch.aborted
    assert batch.results[0].error is not None
    assert batch.results[0].error.code == TOOL_ABORTED
    assert elapsed < 2.5


def test_exclusive_cancel_skips_remaining_calls_promptly() -> None:
    release = threading.Event()

    def execute(_args, _ctx):
        release.wait(30)
        return {"text": "late"}

    pipeline = ToolPipeline(
        registry(make_tool("a", execute, timeout_s=30))
    )
    cancel = CancelToken()
    timer = threading.Timer(0.05, cancel.cancel)
    timer.start()
    started = time.monotonic()
    try:
        batch = execute_tool_batch(
            [call("x", name="a"), call("x", name="a")],
            pipeline,
            cancel=cancel,
        )
    finally:
        timer.cancel()
        release.set()
    elapsed = time.monotonic() - started
    assert [result.error.code for result in batch.results] == [
        TOOL_ABORTED,
        TOOL_ABORTED_BEFORE_DISPATCH,
    ]
    assert elapsed < 2.5


def test_parallel_batch_cancel_does_not_wait_for_stuck_future() -> None:
    release = threading.Event()
    ok_done = threading.Event()
    stuck_started = threading.Event()

    def ok(_args, _ctx):
        ok_done.set()
        return {"text": "ok"}

    pipeline = ToolPipeline(
        registry(
            make_tool("ok", ok, concurrency_safe=lambda _args: True),
            make_tool(
                "stuck",
                execute=lambda _args, _ctx: {"text": "stuck"},
                concurrency_safe=lambda _args: True,
            ),
        )
    )
    original = pipeline.dispatch

    def blocking_dispatch(prepared, cancel=None):
        if prepared.execution.call.name == "stuck":
            stuck_started.set()
            release.wait(30)
        return original(prepared, cancel)

    pipeline.dispatch = blocking_dispatch
    cancel = CancelToken()

    def trigger() -> None:
        assert ok_done.wait(5)
        assert stuck_started.wait(5)
        cancel.cancel()

    trigger_thread = threading.Thread(target=trigger, daemon=True)
    trigger_thread.start()
    started = time.monotonic()
    try:
        batch = execute_tool_batch(
            [call("x", name="ok"), call("x", name="stuck")],
            pipeline,
            cancel=cancel,
            max_parallel=2,
        )
    finally:
        release.set()
        trigger_thread.join(timeout=2)
    elapsed = time.monotonic() - started
    assert elapsed < 2.5
    assert batch.aborted
    assert [result.call.name for result in batch.results] == ["ok", "stuck"]
    assert not batch.results[0].is_error
    assert batch.results[1].error is not None
    assert batch.results[1].error.code == TOOL_ABORTED


def test_cancelled_batch_settles_late_dispatch_only_once() -> None:
    release = threading.Event()
    started = threading.Event()
    finished = threading.Event()
    post_calls: list[str] = []

    def execute(_args, _ctx):
        release.wait(10)
        return {"text": "late"}

    pipeline = ToolPipeline(
        registry(
            make_tool(
                "a",
                execute,
                timeout_s=30,
                concurrency_safe=lambda _args: True,
            )
        ),
        post_execute=lambda _execution, _result: post_calls.append("post"),
    )
    original = pipeline.dispatch

    def blocking_dispatch(prepared, cancel=None):
        started.set()
        release.wait(30)
        try:
            return original(prepared, cancel)
        finally:
            finished.set()

    pipeline.dispatch = blocking_dispatch
    cancel = CancelToken()
    timer = threading.Timer(0.05, cancel.cancel)
    timer.start()
    try:
        batch = execute_tool_batch(
            [call("x", name="a")],
            pipeline,
            cancel=cancel,
            max_parallel=2,
        )
    finally:
        timer.cancel()
        release.set()
    assert batch.results[0].error is not None
    assert batch.results[0].error.code == TOOL_ABORTED
    assert finished.wait(5)
    assert post_calls == ["post"]


def test_production_io_tools_declare_explicit_timeouts(monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_ENABLE_WEB_SEARCH", "on")
    from types import SimpleNamespace

    from bookfriend.domains.novel.pack import build_novel_pack
    from bookfriend.harness.jobs import JobRegistry
    from bookfriend.harness.jobs.controls import register_job_tools
    from bookfriend.harness.subagent.control import register_subagent_tools

    class StubBook:
        title = "书"

    host = SimpleNamespace(
        book=StubBook(),
        web=object(),
        usage=object(),
        memory=None,
        book_map=None,
        knowledge=None,
        research_runner=None,
        profile_update=None,
        search_max_hits=24,
        search_hit_cap=200,
        read_max_lines=1000,
        read_max_chars=60000,
    )
    novel = {tool.name: tool for tool in build_novel_pack(host).tools}
    assert set(novel) == {
        "list_chapters",
        "search_text",
        "read_chapter",
        "stats",
        "book_memory",
        "wiki_search",
        "wiki_get",
        "update_reading_profile",
        "ask_user",
        "research",
        "web_search",
    }
    assert all(tool.timeout_s and tool.timeout_s > 0 for tool in novel.values())

    control_registry = ToolRegistry()
    register_subagent_tools(control_registry, SimpleNamespace())
    control = {tool.name: tool for tool in control_registry.get_all()}
    assert {
        "subagent",
        "send_message",
        "interrupt_agent",
        "list_agents",
        "wait_agent",
    } <= set(control)
    assert all(tool.timeout_s and tool.timeout_s > 0 for tool in control.values())

    job_tools = ToolRegistry()
    register_job_tools(
        JobRegistry(),
        job_tools,
        notifier=SimpleNamespace(note_model_kill=lambda *_: None),
    )
    jobs = {tool.name: tool for tool in job_tools.get_all()}
    assert set(jobs) == {"job_output", "job_list", "job_kill"}
    assert all(tool.timeout_s and tool.timeout_s > 0 for tool in jobs.values())
