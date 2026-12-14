from __future__ import annotations

import threading
import time

from bookfriend.harness.llm import ToolCallBlock
from bookfriend.harness.llm.cancel import CancelToken
from bookfriend.harness.tools import (
    INVALID_ARGS,
    TOOL_ABORTED,
    TOOL_ABORTED_BEFORE_DISPATCH,
    PreToolDecision,
    ToolBatchResult,
    ToolPipeline,
    ToolRegistry,
    execute_tool_batch,
)

from v1_03_helpers import make_tool


def registry(*tools) -> ToolRegistry:
    result = ToolRegistry()
    for tool in tools:
        result.register(tool)
    return result


def call(name: str, text: str = "x", call_id: str | None = None) -> ToolCallBlock:
    return ToolCallBlock(call_id or f"call-{name}", name, f'{{"text":"{text}"}}')


def test_parallel_tools_actually_overlap() -> None:
    barrier = threading.Barrier(2)

    def execute(_args, _ctx):
        barrier.wait(timeout=1)
        return {"text": "ok"}

    pipeline = ToolPipeline(
        registry(
            make_tool("a", execute, concurrency_safe=lambda _args: True),
            make_tool("b", execute, concurrency_safe=lambda _args: True),
        )
    )
    batch = execute_tool_batch(
        [call("a"), call("b")],
        pipeline,
        max_parallel=2,
    )
    assert isinstance(batch, ToolBatchResult)
    assert [result.is_error for result in batch.results] == [False, False]


def test_results_keep_model_order_when_completion_order_differs() -> None:
    def slow(_args, _ctx):
        time.sleep(0.05)
        return {"text": "slow"}

    pipeline = ToolPipeline(
        registry(
            make_tool("slow", slow, concurrency_safe=lambda _args: True),
            make_tool("fast", concurrency_safe=lambda _args: True),
        )
    )
    batch = execute_tool_batch([call("slow"), call("fast")], pipeline)
    assert [result.call.name for result in batch.results] == ["slow", "fast"]
    assert [dict(result.value)["text"] for result in batch.results] == ["slow", "x"]


def test_exclusive_call_forms_a_barrier() -> None:
    events: list[str] = []
    lock = threading.Lock()

    def make_execute(name: str):
        def execute(_args, _ctx):
            with lock:
                events.append(f"{name}-start")
            time.sleep(0.02)
            with lock:
                events.append(f"{name}-end")
            return {"text": name}

        return execute

    pipeline = ToolPipeline(
        registry(
            make_tool(
                "a",
                make_execute("a"),
                concurrency_safe=lambda _args: True,
            ),
            make_tool(
                "b",
                make_execute("b"),
                concurrency_safe=lambda _args: False,
            ),
            make_tool(
                "c",
                make_execute("c"),
                concurrency_safe=lambda _args: True,
            ),
        )
    )
    batch = execute_tool_batch([call("a"), call("b"), call("c")], pipeline)
    assert not batch.aborted
    assert events == [
        "a-start",
        "a-end",
        "b-start",
        "b-end",
        "c-start",
        "c-end",
    ]


def test_max_parallel_limits_in_flight_calls() -> None:
    lock = threading.Lock()
    active = 0
    peak = 0

    def execute(_args, _ctx):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.03)
        with lock:
            active -= 1
        return {"text": "ok"}

    pipeline = ToolPipeline(
        registry(
            make_tool("a", execute, concurrency_safe=lambda _args: True),
            make_tool("b", execute, concurrency_safe=lambda _args: True),
            make_tool("c", execute, concurrency_safe=lambda _args: True),
        )
    )
    execute_tool_batch(
        [call("a"), call("b"), call("c")],
        pipeline,
        max_parallel=2,
    )
    assert peak == 2


def test_abort_before_batch_creates_ordered_synthetic_results() -> None:
    executed: list[str] = []

    def execute(_args, _ctx):
        executed.append("called")
        return {"text": "ok"}

    pipeline = ToolPipeline(registry(make_tool("a", execute)))
    cancel = CancelToken()
    cancel.cancel()
    batch = execute_tool_batch(
        [call("a"), call("b")],
        pipeline,
        cancel=cancel,
    )
    assert batch.aborted
    assert [result.error.code for result in batch.results] == [
        TOOL_ABORTED_BEFORE_DISPATCH,
        TOOL_ABORTED_BEFORE_DISPATCH,
    ]
    assert executed == []


def test_abort_during_batch_drains_started_and_skips_remaining() -> None:
    cancel = CancelToken()

    def slow(_args, ctx):
        ctx.cancel.wait(0.1)
        return {"text": "late"}

    timer = threading.Timer(0.02, cancel.cancel)
    timer.start()
    try:
        pipeline = ToolPipeline(
            registry(
                make_tool("a", slow, concurrency_safe=lambda _args: True),
                make_tool("b"),
            )
        )
        batch = execute_tool_batch(
            [call("a"), call("b")],
            pipeline,
            cancel=cancel,
        )
    finally:
        timer.cancel()
    assert batch.aborted
    assert [result.error.code for result in batch.results] == [
        TOOL_ABORTED,
        TOOL_ABORTED_BEFORE_DISPATCH,
    ]


def test_abort_during_a_single_call_marks_batch_aborted() -> None:
    cancel = CancelToken()

    def slow(_args, ctx):
        ctx.cancel.wait(0.1)
        return {"text": "late"}

    timer = threading.Timer(0.02, cancel.cancel)
    timer.start()
    try:
        pipeline = ToolPipeline(
            registry(make_tool("a", slow, concurrency_safe=lambda _args: True))
        )
        batch = execute_tool_batch([call("a")], pipeline, cancel=cancel)
    finally:
        timer.cancel()
    assert batch.aborted
    assert batch.results[0].error is not None
    assert batch.results[0].error.code == TOOL_ABORTED


def test_exclusive_dispatch_failure_is_contained() -> None:
    class BadMapping(dict):
        def items(self):
            raise RuntimeError("bad items")

    pipeline = ToolPipeline(
        registry(make_tool("a", execute=lambda _args, _ctx: BadMapping()))
    )
    batch = execute_tool_batch([call("a")], pipeline)
    assert batch.results[0].error is not None
    assert batch.results[0].error.code == "INVALID_TOOL_OUTPUT"


def test_parallel_dispatch_exception_is_contained_without_asserts() -> None:
    pipeline = ToolPipeline(
        registry(
            make_tool("a", concurrency_safe=lambda _args: True),
            make_tool("b", concurrency_safe=lambda _args: True),
        )
    )
    original = pipeline.dispatch

    def flaky(slot, cancel=None):
        if slot.execution.call.name == "b":
            raise RuntimeError("dispatch exploded")
        return original(slot, cancel)

    pipeline.dispatch = flaky
    batch = execute_tool_batch([call("a"), call("b")], pipeline, max_parallel=2)
    assert [result.is_error for result in batch.results] == [False, True]
    assert batch.results[1].error is not None
    assert batch.results[1].error.code == "TOOL_ERROR"
    assert batch.results[1].error.message == "dispatch exploded"


def test_composition_errors_become_structured_results() -> None:
    left = ToolRegistry("left")
    right = ToolRegistry("right")
    left.register(make_tool("echo"))
    right.register(make_tool("echo"))
    root = ToolRegistry("root")
    root.include(left)
    root.include(right)
    batch = execute_tool_batch([call("echo")], ToolPipeline(root))
    assert batch.results[0].error is not None
    assert batch.results[0].error.code == "TOOL_COMPOSITION_ERROR"


def test_max_parallel_must_be_a_positive_integer() -> None:
    pipeline = ToolPipeline(registry(make_tool("echo")))
    for value in (0, -1, 1.5, True):
        try:
            execute_tool_batch([call("echo")], pipeline, max_parallel=value)
        except ValueError:
            pass
        else:
            raise AssertionError(f"max_parallel={value!r} must fail")


def test_prepare_failure_keeps_its_order() -> None:
    pipeline = ToolPipeline(registry(make_tool("echo")))
    batch = execute_tool_batch(
        [
            ToolCallBlock("call-1", "echo", "{}"),
            ToolCallBlock("call-2", "echo", '{"text":"ok"}'),
        ],
        pipeline,
    )
    assert batch.results[0].error is not None
    assert batch.results[0].error.code == INVALID_ARGS
    assert not batch.results[1].is_error


def test_exclusive_candidate_is_prepared_only_once() -> None:
    prepared: list[str] = []

    def pre_execute(execution):
        prepared.append(execution.call.name)
        return PreToolDecision("allow")

    pipeline = ToolPipeline(
        registry(
            make_tool("a", concurrency_safe=lambda _args: True),
            make_tool("b", concurrency_safe=lambda _args: False),
            make_tool("c", concurrency_safe=lambda _args: True),
        ),
        pre_execute=pre_execute,
    )
    execute_tool_batch([call("a"), call("b"), call("c")], pipeline)
    assert prepared == ["a", "b", "c"]
