
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Mapping

from ..llm.cancel import CancelReason, CancelToken
from ..llm.types import TextBlock, ToolCallBlock
from ..standards import DEFAULT_TOOL_POLICY
from .approval import (
    ApprovalAudit,
    ApprovalProvider,
    ApprovalRequest,
    PostToolDecision,
    PreToolDecision,
)
from .errors import (
    APPROVAL_CANCELLED,
    APPROVAL_REJECTED,
    APPROVAL_UNAVAILABLE,
    INVALID_ARGS,
    INVALID_TOOL_OUTPUT,
    TOOL_ABORTED,
    TOOL_ABORTED_BEFORE_DISPATCH,
    TOOL_DENIED,
    TOOL_ERROR,
    TOOL_TIMEOUT,
    UNKNOWN_TOOL,
)
from .output import ToolOutputPolicy, bound_tool_output
from .presentation import (
    DiffCallView,
    DiffResultView,
    GenericCallView,
    GenericResultView,
    ReadResultView,
    SearchMatchesResultView,
    SearchPathsResultView,
    TerminalCallView,
    TerminalResultView,
    WebResultView,
)
from .registry import ToolRegistry
from .schema import (
    freeze_json,
    parse_tool_arguments,
    snapshot_json,
    validate_schema_value,
)
from .types import (
    ToolDefinition,
    ToolExecution,
    ToolResult,
    ToolRunContext,
    bind_tool_context,
    exception_failure,
    failure_result,
    reset_tool_context,
)

_CALL_VIEWS = (GenericCallView, TerminalCallView, DiffCallView)
_RESULT_VIEWS = (
    GenericResultView,
    TerminalResultView,
    DiffResultView,
    SearchMatchesResultView,
    SearchPathsResultView,
    ReadResultView,
    WebResultView,
)

_BODY_DRAIN_GRACE_S = DEFAULT_TOOL_POLICY.body_drain_grace_s


class _BodyTimeout(Exception):
    pass


class _BodyAborted(Exception):
    def __init__(self, invoked: bool) -> None:
        super().__init__("tool body aborted")
        self.invoked = invoked


class _AbortTracker:

    def __init__(
        self,
        caller: CancelToken | None,
        deadline: CancelToken | None,
    ) -> None:
        self.caller = caller
        self.deadline = deadline
        self._first: str | None = None
        self._lock = threading.Lock()
        self._removers: list[Callable[[], None]] = []
        if caller is not None:
            self._removers.append(caller.add_callback(lambda: self._mark("caller")))
        if deadline is not None:
            self._removers.append(
                deadline.add_callback(lambda: self._mark("timeout"))
            )
        self.combined = _combine(caller, deadline)

    @property
    def first(self) -> str | None:
        with self._lock:
            return self._first

    @property
    def timeout_won(self) -> bool:
        first = self.first
        if first == "timeout":
            return True
        if first == "caller":
            return False
        return (
            self.deadline is not None
            and self.deadline.cancelled
            and (self.caller is None or not self.caller.cancelled)
        )

    @property
    def caller_won(self) -> bool:
        first = self.first
        if first == "caller":
            return True
        if first == "timeout":
            return False
        return (
            self.caller is not None
            and self.caller.cancelled
            and not self.timeout_won
        )

    def _mark(self, cause: str) -> None:
        with self._lock:
            if self._first is None:
                self._first = cause

    def close(self) -> None:
        for remove in self._removers:
            remove()
        self._removers.clear()


@dataclass(frozen=True)
class PreparedToolCall:
    execution: ToolExecution
    call_view: Any | None = None
    _settled: Any | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _settle_lock: Any | None = field(
        default_factory=threading.Lock, init=False, repr=False, compare=False
    )


class ToolPipeline:
    def __init__(
        self,
        registry: ToolRegistry,
        *,
        approval: ApprovalProvider | None = None,
        pre_execute: Callable[[ToolExecution], PreToolDecision] | None = None,
        post_execute: Callable[[ToolExecution, ToolResult], PostToolDecision | None]
        | None = None,
        approval_audit: ApprovalAudit | None = None,
        source_registry: ToolRegistry | None = None,
        checkpoint: Callable[[], None] | None = None,
        agent: Any | None = None,
        output_policy: ToolOutputPolicy | None = None,
        default_timeout_s: float | None = None,
    ) -> None:
        self.registry = registry
        self.approval = approval
        self.pre_execute = pre_execute
        self.post_execute = post_execute
        self.approval_audit = approval_audit
        self.source_registry = source_registry
        self.checkpoint = checkpoint
        self.agent = agent
        self.output_policy = output_policy
        self.default_timeout_s = default_timeout_s

    def prepare(
        self,
        call: ToolCallBlock,
        cancel: CancelToken | None = None,
    ) -> PreparedToolCall | ToolResult:
        if not isinstance(call, ToolCallBlock):
            raise TypeError("pipeline calls must be ToolCallBlock values")
        try:
            definition = self.registry.get(call.name)
        except Exception as error:
            failure = exception_failure(error)
            return failure_result(
                call,
                failure.code or TOOL_ERROR,
                failure.message,
                name=failure.name,
            )
        if definition is None:
            return failure_result(
                call,
                UNKNOWN_TOOL,
                f'unknown tool "{call.name}"',
                name="ToolNotFoundError",
            )
        try:
            parsed = parse_tool_arguments(call.arguments)
            arguments = freeze_json(snapshot_json(parsed))
        except Exception as error:
            return failure_result(
                call,
                INVALID_ARGS,
                f'invalid arguments for tool "{call.name}": '
                f"{_safe_message(error)}",
                name="ToolArgsError",
            )
        try:
            violations = validate_schema_value(definition.parameters, parsed)
        except Exception as error:
            return failure_result(
                call,
                INVALID_ARGS,
                f'invalid arguments for tool "{call.name}": '
                f"{_safe_message(error)}",
                name="ToolArgsError",
            )
        if violations:
            return failure_result(
                call,
                INVALID_ARGS,
                f'invalid arguments for tool "{call.name}": '
                + "; ".join(violations),
                name="ToolArgsError",
            )
        execution = ToolExecution(call=call, definition=definition, arguments=arguments)

        if cancel is not None and cancel.cancelled:
            return self.abort_before_dispatch(call)
        decision = self._pre_execute(execution)
        if isinstance(decision, ToolResult):
            return decision
        if decision.kind == "cancel":
            return self.abort_before_dispatch(call)
        if decision.kind == "deny":
            return failure_result(
                call,
                decision.code or TOOL_DENIED,
                decision.reason or f'tool "{call.name}" was denied',
                name="ToolDeniedError",
            )
        if decision.kind == "ask":
            resolution = self._resolve_approval(execution, decision, cancel)
            if isinstance(resolution, ToolResult):
                return resolution
        if cancel is not None and cancel.cancelled:
            return self.abort_before_dispatch(call)
        return PreparedToolCall(
            execution=execution,
            call_view=self._present_call(definition, arguments),
        )

    def execution_mode(self, prepared: PreparedToolCall) -> str:
        definition = prepared.execution.definition
        classifier = definition.concurrency_safe
        if classifier is None:
            return "exclusive"
        try:
            return "parallel" if classifier(prepared.execution.arguments) is True else "exclusive"
        except Exception:
            return "exclusive"

    def execution_mode_for(self, call: ToolCallBlock) -> str:

        try:
            definition = self.registry.get(call.name)
        except Exception:
            return "exclusive"
        if definition is None:
            return "exclusive"
        classifier = definition.concurrency_safe
        if classifier is None:
            return "exclusive"
        try:
            parsed = parse_tool_arguments(call.arguments)
            arguments = freeze_json(snapshot_json(parsed))
            return "parallel" if classifier(arguments) is True else "exclusive"
        except Exception:
            return "exclusive"

    def dispatch(
        self,
        prepared: PreparedToolCall,
        cancel: CancelToken | None = None,
    ) -> ToolResult:
        if cancel is not None and cancel.cancelled:
            return self.abort_before_dispatch(prepared.execution.call)
        resolved = self._dispatch_definition(prepared)
        if isinstance(resolved, ToolResult):
            return resolved
        definition = resolved
        timeout_s = (
            definition.timeout_s
            if definition.timeout_s is not None
            else self.default_timeout_s
        )
        deadline = (
            CancelToken.deadline(timeout_s, CancelReason.DEADLINE)
            if timeout_s is not None
            else None
        )
        tracker = _AbortTracker(cancel, deadline)
        context = ToolRunContext(
            call_id=prepared.execution.call.id,
            tool_name=definition.name,
            arguments=prepared.execution.arguments,
            cancel=tracker.combined,
            agent=self.agent,
            timeout_s=timeout_s,
            read_only=definition.read_only,
            idempotent=definition.idempotent,
            destructive=definition.destructive,
            open_world=definition.open_world,
        )
        try:
            if tracker.caller_won:
                return self.abort_before_dispatch(prepared.execution.call)
            if tracker.timeout_won:
                return self._finish(
                    prepared,
                    _timeout_result(prepared, timeout_s),
                )
            try:
                context_token = bind_tool_context(context)
                try:
                    if timeout_s is None:
                        value = definition.execute(
                            prepared.execution.arguments, context
                        )
                    else:
                        value = _run_with_timeout(
                            definition,
                            prepared.execution.arguments,
                            context,
                            timeout_s,
                            tracker,
                        )
                finally:
                    reset_tool_context(context_token)
            except _BodyAborted as signal:
                if signal.invoked:
                    return self._finish(prepared, _aborted_result(prepared))
                return self.abort_before_dispatch(prepared.execution.call)
            except _BodyTimeout:
                return self._finish(
                    prepared,
                    _timeout_result(prepared, timeout_s),
                )
            except Exception as error:
                if tracker.timeout_won:
                    return self._finish(
                        prepared,
                        _timeout_result(prepared, timeout_s),
                    )
                if tracker.caller_won:
                    return self._finish(prepared, _aborted_result(prepared))
                failure = exception_failure(error)
                return self._finish(
                    prepared,
                    _failure(
                        prepared.execution.call,
                        failure.code or TOOL_ERROR,
                        failure.message,
                        name=failure.name,
                    ),
                )
            if tracker.timeout_won:
                return self._finish(
                    prepared,
                    _timeout_result(prepared, timeout_s),
                )
            if tracker.caller_won:
                return self._finish(
                    prepared,
                    _aborted_result(prepared),
                )
            return self._finalize_tool_output(
                prepared, definition, tracker, timeout_s, value
            )
        finally:
            tracker.close()
            if deadline is not None:
                deadline.dispose()

    def abort_before_dispatch(self, call: ToolCallBlock) -> ToolResult:
        return failure_result(
            call,
            TOOL_ABORTED_BEFORE_DISPATCH,
            "tool call aborted before dispatch",
            name="AbortError",
        )

    def aborted_result(self, prepared: PreparedToolCall) -> ToolResult:
        return self._finish(prepared, _aborted_result(prepared))

    def internal_failure(self, call: ToolCallBlock, error: BaseException) -> ToolResult:
        failure = exception_failure(error)
        return failure_result(
            call,
            failure.code or TOOL_ERROR,
            failure.message,
            name=failure.name,
        )

    def _pre_execute(self, execution: ToolExecution) -> PreToolDecision | ToolResult:
        if self.pre_execute is None:
            return PreToolDecision("allow")
        try:
            decision = self.pre_execute(execution)
        except Exception as error:
            return failure_result(
                execution.call,
                TOOL_DENIED,
                f'tool "{execution.definition.name}" pre-execute failed: '
                f"{_safe_message(error)}",
                name=type(error).__name__,
            )
        if not isinstance(decision, PreToolDecision):
            return failure_result(
                execution.call,
                TOOL_DENIED,
                f'tool "{execution.definition.name}" pre-execute returned an '
                "invalid decision",
                name="ToolDeniedError",
            )
        if type(decision.kind) is not str or decision.kind not in {
            "allow",
            "deny",
            "ask",
            "cancel",
        }:
            return failure_result(
                execution.call,
                TOOL_DENIED,
                f'tool "{execution.definition.name}" pre-execute returned an '
                "unknown decision",
                name="ToolDeniedError",
            )
        return decision

    def _resolve_approval(
        self,
        execution: ToolExecution,
        decision: PreToolDecision,
        cancel: CancelToken | None,
    ) -> None | ToolResult:
        name = execution.definition.name
        if self.approval is None:
            return failure_result(
                execution.call,
                APPROVAL_UNAVAILABLE,
                f'tool "{name}" requires approval but no approval provider is '
                "configured",
                name="ApprovalError",
            )
        request = ApprovalRequest(
            tool_name=name,
            call_id=execution.call.id,
            arguments=execution.arguments,
            reason=decision.reason,
            cancel=cancel,
            session_id=getattr(self.agent, "id", None),
            side_effects={
                "readOnly": execution.definition.read_only,
                "idempotent": execution.definition.idempotent,
                "destructive": execution.definition.destructive,
                "openWorld": execution.definition.open_world,
                "requiresApproval": execution.definition.requires_approval,
            },
        )
        audit_id: str | None = None
        if self.approval_audit is not None:
            try:
                audit_id = _approval_id(self.approval_audit, request)
            except Exception:
                return failure_result(
                    execution.call,
                    APPROVAL_UNAVAILABLE,
                    f'tool "{name}" approval audit could not be recorded',
                    name="ApprovalError",
                )
        try:
            outcome = self.approval.request(request)
        except Exception:
            outcome = "unavailable"
        if type(outcome) is not str or outcome not in {
            "allow_once",
            "rejected",
            "cancelled",
            "unavailable",
        }:
            outcome = "unavailable"
        if audit_id is not None:
            try:
                self.approval_audit.decided(
                    audit_id, _audit_outcome(outcome)
                )
            except Exception:
                return failure_result(
                    execution.call,
                    APPROVAL_UNAVAILABLE,
                    f'tool "{name}" approval decision could not be recorded',
                    name="ApprovalError",
                )
        if outcome == "allow_once":
            return None
        if outcome == "cancelled" and cancel is not None and cancel.cancelled:
            return self.abort_before_dispatch(execution.call)
        if outcome == "rejected":
            code = APPROVAL_REJECTED
            message = f'tool "{name}" approval was rejected'
        elif outcome == "cancelled":
            code = APPROVAL_CANCELLED
            message = f'tool "{name}" approval was cancelled'
        else:
            code = APPROVAL_UNAVAILABLE
            message = f'tool "{name}" requires approval but none is available'
        return failure_result(
            execution.call,
            code,
            message,
            name="ApprovalError",
            reason=decision.reason,
        )

    def _output_failure(
        self,
        prepared: PreparedToolCall,
        tracker: _AbortTracker,
        timeout_s: float | None,
        message: str,
    ) -> ToolResult:
        if tracker.timeout_won:
            return self._finish(prepared, _timeout_result(prepared, timeout_s))
        return self._finish(
            prepared,
            _failure(
                prepared.execution.call,
                INVALID_TOOL_OUTPUT,
                message,
                name="ToolOutputError",
            ),
        )

    def _late_outcome(
        self,
        prepared: PreparedToolCall,
        result: ToolResult,
    ) -> ToolResult:

        return replace(result, call_view=prepared.call_view)

    def _dispatch_definition(self, prepared: PreparedToolCall) -> ToolResult | ToolDefinition:
        definition = prepared.execution.definition
        if self.source_registry is not None:
            try:
                current = self.source_registry.get(definition.name)
            except Exception:
                current = None
            if current is not definition:
                return failure_result(
                    prepared.execution.call,
                    UNKNOWN_TOOL,
                    f'unknown tool "{definition.name}"',
                    name="ToolNotFoundError",
                )
        if self.checkpoint is not None:
            try:
                self.checkpoint()
            except Exception as error:
                return failure_result(
                    prepared.execution.call,
                    TOOL_ERROR,
                    f'tool "{definition.name}" checkpoint failed: '
                    f"{_safe_message(error)}",
                    name="ToolCheckpointError",
                )
        return definition

    def _finalize_tool_output(
        self,
        prepared: PreparedToolCall,
        definition: ToolDefinition,
        tracker: _AbortTracker,
        timeout_s: float | None,
        value: Any,
    ) -> ToolResult:
        try:
            detached = snapshot_json(value, path="tool output")
        except Exception as error:
            return self._output_failure(
                prepared,
                tracker,
                timeout_s,
                f'tool "{definition.name}" returned non-JSON output: '
                f"{_safe_message(error)}",
            )
        try:
            violations = validate_schema_value(
                definition.output.schema, detached
            )
        except Exception as error:
            return self._output_failure(
                prepared,
                tracker,
                timeout_s,
                f'tool "{definition.name}" returned invalid output: '
                f"{_safe_message(error)}",
            )
        if violations:
            return self._output_failure(
                prepared,
                tracker,
                timeout_s,
                f'tool "{definition.name}" returned invalid output: '
                + "; ".join(violations),
            )
        try:
            frozen_value = freeze_json(detached)
        except Exception as error:
            return self._output_failure(
                prepared,
                tracker,
                timeout_s,
                f'tool "{definition.name}" returned invalid output: '
                f"{_safe_message(error)}",
            )
        try:
            rendered = tuple(definition.output.render(prepared.execution.arguments, frozen_value))
        except Exception as error:
            return self._output_failure(
                prepared,
                tracker,
                timeout_s,
                f'tool "{definition.name}" render failed: '
                f"{_safe_message(error)}",
            )
        if any(not isinstance(block, TextBlock) for block in rendered):
            return self._output_failure(
                prepared,
                tracker,
                timeout_s,
                f'tool "{definition.name}" render must return text blocks',
            )
        meta = None
        if definition.output.presentation_meta is not None:
            try:
                meta = freeze_json(
                    snapshot_json(
                        definition.output.presentation_meta(
                            prepared.execution.arguments, frozen_value
                        ),
                        path="tool presentation meta",
                    )
                )
            except Exception as error:
                return self._output_failure(
                    prepared,
                    tracker,
                    timeout_s,
                    f'tool "{definition.name}" presentation_meta failed: '
                    f"{_safe_message(error)}",
                )
        if tracker.timeout_won:
            return self._finish(
                prepared,
                _timeout_result(prepared, timeout_s),
            )
        if tracker.caller_won:
            return self._finish(
                prepared,
                _aborted_result(prepared),
            )
        result = ToolResult(
            call=prepared.execution.call,
            is_error=False,
            content=rendered,
            value=frozen_value,
            meta=meta,
            call_view=prepared.call_view,
        )
        finished = self._finish(prepared, result)
        if tracker.timeout_won:
            return self._late_outcome(
                prepared, _timeout_result(prepared, timeout_s)
            )
        if tracker.caller_won:
            return self._late_outcome(prepared, _aborted_result(prepared))
        return finished


    def _finish(
        self,
        prepared: PreparedToolCall,
        result: ToolResult,
    ) -> ToolResult:
        with prepared._settle_lock:
            settled = prepared._settled
            if settled is not None:
                return settled
            definition = prepared.execution.definition
            result = self._bound_result(result)
            contexts: tuple[dict[str, Any], ...] = ()
            concludes = False
            if self.post_execute is not None:
                try:
                    decision = self.post_execute(prepared.execution, result)
                except Exception:
                    decision = None
                if isinstance(decision, PostToolDecision):
                    contexts = tuple(decision.additional_contexts)
                    concludes = decision.concludes_turn and not result.is_error
            if definition.present_result is None:
                final = replace(
                    result,
                    call_view=prepared.call_view,
                    additional_contexts=contexts,
                    concludes_turn=concludes,
                )
            else:
                try:
                    view = definition.present_result(
                        prepared.execution.arguments,
                        result,
                    )
                except Exception:
                    view = None
                try:
                    valid_view = view is not None and isinstance(view, _RESULT_VIEWS)
                except Exception:
                    valid_view = False
                if not valid_view:
                    view = None
                final = replace(
                    result,
                    call_view=prepared.call_view,
                    result_view=view,
                    additional_contexts=contexts,
                    concludes_turn=concludes,
                )
            object.__setattr__(prepared, "_settled", final)
            return final

    def _bound_result(self, result: ToolResult) -> ToolResult:
        policy = self.output_policy
        if policy is None or policy.max_tokens is None:
            return result
        text = "\n".join(block.text for block in result.content)
        if not text:
            return result
        bounded = bound_tool_output(
            text,
            policy,
            call_id=result.call.id,
            tool_name=result.call.name,
            session_id=getattr(self.agent, "id", None),
        )
        if bounded is None:
            return result
        return replace(
            result,
            content=(TextBlock(text=bounded.text),),
            truncated=True,
            original_tokens=bounded.original_tokens,
            omitted_chars=bounded.omitted_chars,
            spill_path=bounded.spill_path,
        )

    @staticmethod
    def _present_call(definition: ToolDefinition, arguments: Mapping[str, Any]):
        if definition.present_call is None:
            return None
        try:
            view = definition.present_call(arguments)
        except Exception:
            return None
        try:
            return view if isinstance(view, _CALL_VIEWS) else None
        except Exception:
            return None


def _combine(cancel: CancelToken | None, deadline: CancelToken | None) -> CancelToken:
    tokens = [token for token in (cancel, deadline) if token is not None]
    if not tokens:
        return CancelToken()
    if len(tokens) == 1:
        return tokens[0]
    return CancelToken.combine(*tokens)


def _run_with_timeout(
    definition: ToolDefinition,
    arguments: Mapping[str, Any],
    context: ToolRunContext,
    timeout_s: float,
    tracker: _AbortTracker,
) -> Any:
    if tracker.caller_won:
        raise _BodyAborted(False)
    if tracker.timeout_won:
        raise _BodyTimeout
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="harness-tool")

    def run_body() -> Any:
        token = bind_tool_context(context)
        try:
            return definition.execute(arguments, context)
        finally:
            reset_tool_context(token)

    future = executor.submit(run_body)
    wake = threading.Event()
    future.add_done_callback(lambda _future: wake.set())
    remove_cancel = tracker.combined.add_callback(wake.set)
    drained = False
    try:
        while not future.done():
            if tracker.combined.cancelled:
                break
            wake.wait()
            wake.clear()
        remove_cancel()
        if future.done():
            drained = True
            return future.result()
        if tracker.deadline is not None:
            tracker.deadline.cancel(CancelReason.DEADLINE)
        context.cancel.cancel(CancelReason.DEADLINE)
        body_error: BaseException | None = None
        try:
            future.result(timeout=_BODY_DRAIN_GRACE_S)
            drained = True
        except (FutureTimeoutError, TimeoutError):
            drained = False
        except Exception as error:
            drained = True
            body_error = error
        if tracker.caller_won:
            if body_error is not None:
                raise body_error
            raise _BodyAborted(True)
        raise _BodyTimeout
    finally:
        executor.shutdown(wait=drained, cancel_futures=not drained)


def _failure(
    call: ToolCallBlock,
    code: str,
    message: str,
    *,
    name: str | None = None,
) -> ToolResult:
    return failure_result(call, code, message, name=name)


def _timeout_result(
    prepared: PreparedToolCall,
    timeout_s: float | None,
) -> ToolResult:
    name = prepared.execution.definition.name
    return _failure(
        prepared.execution.call,
        TOOL_TIMEOUT,
        f'tool "{name}" timed out after {timeout_s or 0:g}s',
        name="ToolTimeoutError",
    )


def _aborted_result(prepared: PreparedToolCall) -> ToolResult:
    name = prepared.execution.definition.name
    return _failure(
        prepared.execution.call,
        TOOL_ABORTED,
        f'tool "{name}" was aborted',
        name="AbortError",
    )


def _safe_message(error: BaseException) -> str:
    try:
        text = str(error)
    except Exception:
        return type(error).__name__
    if type(text) is str:
        return text or type(error).__name__
    if isinstance(text, str):
        return str.__str__(text) or type(error).__name__
    return type(error).__name__


def _approval_id(audit: ApprovalAudit, request: ApprovalRequest) -> str:
    request_id = audit.asked(request.tool_name, request.call_id, request.reason)
    if not isinstance(request_id, str) or not request_id:
        raise ValueError("approval audit returned an invalid id")
    return request_id


def _audit_outcome(outcome: str) -> str:
    return "allowed-once" if outcome == "allow_once" else outcome


__all__ = ["PreparedToolCall", "ToolPipeline"]
