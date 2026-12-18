
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Sequence

from ..llm.cancel import CancelToken
from ..llm.types import ToolCallBlock
from ..standards import DEFAULT_TOOL_POLICY
from .pipeline import PreparedToolCall, ToolPipeline
from .types import ToolResult

_BATCH_CANCEL_GRACE_S = DEFAULT_TOOL_POLICY.batch_cancel_grace_s
_BATCH_POLL_S = DEFAULT_TOOL_POLICY.batch_poll_s


@dataclass(frozen=True)
class ToolBatchResult:
    results: tuple[ToolResult, ...]
    aborted: bool = False
    additional_contexts: tuple[dict, ...] = ()
    concluded: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "results", tuple(self.results))
        object.__setattr__(
            self, "additional_contexts", tuple(self.additional_contexts)
        )


def execute_tool_batch(
    calls: Sequence[ToolCallBlock],
    pipeline: ToolPipeline,
    *,
    cancel: CancelToken | None = None,
    max_parallel: int = DEFAULT_TOOL_POLICY.max_parallel,
    on_start: Callable[[ToolCallBlock], None] | None = None,
    on_settle: Callable[[ToolResult], None] | None = None,
    before_dispatch: Callable[[], None] | None = None,
) -> ToolBatchResult:
    if type(max_parallel) is not int or max_parallel <= 0:
        raise ValueError("max_parallel must be a positive integer")
    results: list[ToolResult] = []
    aborted = False
    index = 0
    pending: PreparedToolCall | None = None

    def start(call: ToolCallBlock) -> None:
        if on_start is not None:
            on_start(call)

    def settle(result: ToolResult) -> None:
        if on_settle is not None:
            on_settle(result)
        results.append(result)

    def checkpoint_failure(call: ToolCallBlock, error: BaseException) -> ToolResult:
        return pipeline.internal_failure(call, error)

    while index < len(calls):
        if cancel is not None and cancel.cancelled:
            for offset, call in enumerate(calls[index:]):
                if not (offset == 0 and pending is not None):
                    start(call)
                settle(pipeline.abort_before_dispatch(call))
            pending = None
            aborted = True
            break
        if pending is not None:
            first = pending
            pending = None
        else:
            start(calls[index])
            first = None
        if first is None:
            try:
                first = pipeline.prepare(calls[index], cancel)
            except Exception as error:
                settle(pipeline.internal_failure(calls[index], error))
                index += 1
                continue
        if isinstance(first, ToolResult):
            settle(first)
            index += 1
            continue
        if pipeline.execution_mode(first) == "exclusive":
            if before_dispatch is not None:
                try:
                    before_dispatch()
                except Exception as error:
                    settle(
                        checkpoint_failure(first.execution.call, error)
                    )
                    index += 1
                    continue
            try:
                result = pipeline.dispatch(first, cancel)
            except Exception as error:
                result = pipeline.internal_failure(first.execution.call, error)
            settle(result)
            index += 1
            continue

        slots: list[PreparedToolCall | ToolResult | None] = [first]
        next_index = index + 1
        while next_index < len(calls) and len(slots) < max_parallel:
            if cancel is not None and cancel.cancelled:
                break
            if pipeline.execution_mode_for(calls[next_index]) != "parallel":
                break
            start(calls[next_index])
            try:
                candidate = pipeline.prepare(calls[next_index], cancel)
            except Exception as error:
                slots.append(pipeline.internal_failure(calls[next_index], error))
                next_index += 1
                continue
            if isinstance(candidate, ToolResult):
                slots.append(candidate)
                next_index += 1
                continue
            if pipeline.execution_mode(candidate) != "parallel":
                pending = candidate
                break
            slots.append(candidate)
            next_index += 1

        dispatched: list[tuple[int, PreparedToolCall]] = []
        for position, slot in enumerate(slots):
            if not isinstance(slot, PreparedToolCall):
                continue
            if before_dispatch is not None:
                try:
                    before_dispatch()
                except Exception as error:
                    slots[position] = checkpoint_failure(
                        slot.execution.call, error
                    )
                    continue
            dispatched.append((position, slot))
        settled: dict[int, ToolResult] = {}
        if dispatched:
            executor = ThreadPoolExecutor(
                max_workers=len(dispatched),
                thread_name_prefix="harness-tool-batch",
            )
            wake = threading.Event()

            def on_complete(_future: object) -> None:
                wake.set()

            futures = {
                position: executor.submit(pipeline.dispatch, slot, cancel)
                for position, slot in dispatched
            }
            for future in futures.values():
                future.add_done_callback(on_complete)
            remove_cancel = (
                cancel.add_callback(wake.set) if cancel is not None else None
            )
            inflight = dict(futures)
            cancel_deadline: float | None = None
            try:
                while inflight:
                    for position in list(inflight):
                        future = inflight[position]
                        if not future.done():
                            continue
                        inflight.pop(position)
                        slot = slots[position]
                        try:
                            settled[position] = future.result()
                        except Exception as error:
                            if not isinstance(slot, PreparedToolCall):
                                raise TypeError(
                                    "dispatched tool batch slot is not prepared"
                                ) from error
                            settled[position] = pipeline.internal_failure(
                                slot.execution.call,
                                error,
                            )
                    if not inflight:
                        break
                    if cancel is not None and cancel.cancelled:
                        if cancel_deadline is None:
                            cancel_deadline = time.monotonic() + _BATCH_CANCEL_GRACE_S
                        if time.monotonic() >= cancel_deadline:
                            break
                    wake.wait(_BATCH_POLL_S)
                    wake.clear()
                for position in list(inflight):
                    slot = slots[position]
                    if not isinstance(slot, PreparedToolCall):
                        raise TypeError(
                            "dispatched tool batch slot is not prepared"
                        )
                    future = inflight[position]
                    if future.done():
                        try:
                            settled[position] = future.result()
                        except Exception as error:
                            settled[position] = pipeline.internal_failure(
                                slot.execution.call,
                                error,
                            )
                    elif cancel is not None and cancel.cancelled:
                        settled[position] = pipeline.aborted_result(slot)
                    else:
                        settled[position] = pipeline.internal_failure(
                            slot.execution.call,
                            TimeoutError(
                                "tool batch timed out waiting for tool result"
                            ),
                        )
            finally:
                if remove_cancel is not None:
                    remove_cancel()
                executor.shutdown(
                    wait=not inflight, cancel_futures=bool(inflight)
                )
        for position, slot in enumerate(slots):
            if isinstance(slot, ToolResult):
                settle(slot)
            elif isinstance(slot, PreparedToolCall):
                settle(settled[position])
            else:
                raise TypeError(
                    f"tool batch slot {position} has unexpected type "
                    f"{type(slot).__name__}"
                )
        index = next_index

    aborted = aborted or (cancel is not None and cancel.cancelled)
    contexts: list[dict] = []
    for result in results:
        contexts.extend(result.additional_contexts)
    concluded = any(result.concludes_turn for result in results)
    return ToolBatchResult(
        tuple(results),
        aborted=aborted,
        additional_contexts=tuple(contexts),
        concluded=concluded,
    )


__all__ = ["ToolBatchResult", "execute_tool_batch"]
