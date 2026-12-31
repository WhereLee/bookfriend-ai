
from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass, replace
from typing import Any, Callable, Sequence

from ..callbacks import note_failure, run_callback
from ..llm.attempt_plan import (
    attempt_allowance,
    attempt_timeouts,
    build_attempt_run,
    prepare_attempt_call,
    remaining_budget_s,
    route_positions,
)
from ..llm.circuit import ProviderCircuitBreaker
from ..llm.attempts import (
    AbortedOutcome,
    AttemptChunk,
    AttemptEnd,
    AttemptRun,
    AttemptStart,
    FailureOutcome,
    SuccessOutcome,
)
from ..llm.cancel import CancelReason, CancelToken
from ..llm.errors import (
    CONTEXT_WINDOW_EXCEEDED,
    PROVIDER_CIRCUIT_OPEN,
    LlmError,
    normalize_failure,
)
from ..llm.fallback import (
    CircuitSkip,
    FallbackExecutor,
    FallbackSchedule,
    Route,
    RoutePlan,
)
from ..llm.retry import RetrySchedule, RetryStarted, RetryState
from ..llm.runtime import LlmRuntime
from ..llm.types import (
    GenerateOptions,
    ModelMessageSource,
    ReasoningDelta,
    TextDelta,
    TokenUsage,
    ToolCallBlock,
    ToolSchema,
)
from ..compaction.types import CompactionError
from ..context.runtime import RuntimeContextProjection, render_context_sections
from ..meter.estimate import estimate_block, estimate_messages, estimate_tools
from ..session import EventInput, Session, SurfaceOp, ToolCallRecovery, now_ms
from ..session.payloads import (
    approval_asked_data,
    approval_decided_data,
    assistant_attempt_data,
    assistant_message_data,
    assistant_stream_data,
    inbox_spliced_data,
    llm_fallback_data,
    llm_retry_data,
    llm_retry_started_data,
    request_context_data,
    request_header_data,
    step_data,
    system_message_data,
    tool_call_data,
    tool_result_data,
    tool_side_effects_data,
    turn_end_data,
    turn_start_data,
)
from ..standards import STREAM_PROGRESS_DEFAULT_MS, STREAM_PROGRESS_MIN_MS
from ..tools import (
    ApprovalAudit,
    ApprovalProvider,
    PostToolDecision,
    PreToolDecision,
    ToolPipeline,
    ToolOutputPolicy,
    ToolRegistry,
    ToolResult,
    execute_tool_batch,
)
from .errors import (
    AgentBusyError,
    AgentCancelled,
    AgentDisposed,
    AgentError,
    AgentStepRecoveryError,
    CompactionEngineMissingError,
)
from .inbox import AgentInbox
from .messages import request_messages
from .prompt import (
    PromptAssembler,
    PromptAssembly,
    StaticSystemPrompt,
    SystemUpdate,
)
from .stream import AssistantStreamAttempt
from .tool_progress import ToolProgressTracker
from .tool_step import ToolStep
from .types import (
    AgentCancelCause,
    AgentOptions,
    AgentStatus,
    IdlePhase,
    MaintenancePhase,
    Phase,
    PreStepDecision,
    RunningPhase,
    phase_status,
)

PreStepHook = Callable[[Sequence[dict], int, int, Session], PreStepDecision]
TurnStoppingHook = Callable[[Session, int], None]

log = logging.getLogger(__name__)


@dataclass
class AgentHandle:

    agent: "Agent"

    def dispose(self) -> None:
        self.agent.dispose()

    def compact_now(self) -> Any:
        return self.agent.compact_now()


class AgentLoop:

    def __init__(
        self,
        *,
        llm: LlmRuntime,
        tool_registry: ToolRegistry,
        prompt_assembler: PromptAssembler | None = None,
        system_prompt: Any | None = None,
        token_meter: Any | None = None,
        compaction: Any | None = None,
        approval: ApprovalProvider | None = None,
        pre_execute: Callable[[Any], PreToolDecision] | None = None,
        post_execute: Callable[[Any, ToolResult], PostToolDecision | None] | None = None,
        pre_step_hook: PreStepHook | None = None,
        turn_stopping_hook: TurnStoppingHook | None = None,
        request_error_hook: Callable[[LlmError, Any, int, int], bool] | None = None,
        status_listener: Callable[[AgentStatus], None] | None = None,
        error_listener: Callable[[BaseException], None] | None = None,
        warning_listener: Callable[[BaseException], None] | None = None,
        stream_listener: Callable[[dict], None] | None = None,
        live_stream_listener: Callable[[str, dict[str, Any]], None] | None = None,
        outbound_transform: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
        persist_stream_events: bool = True,
        circuit_breaker: ProviderCircuitBreaker | None = None,
        tool_output_policy: ToolOutputPolicy | None = None,
        tool_default_timeout_s: float | None = None,
    ) -> None:
        self.llm = llm
        self.tool_registry = tool_registry
        self.system_prompt = system_prompt
        if prompt_assembler is None and system_prompt is not None:
            prompt_assembler = system_prompt
        self.prompt_assembler = prompt_assembler or StaticSystemPrompt()
        self.token_meter = token_meter
        self.compaction = compaction
        self.approval = approval
        self.pre_execute = pre_execute
        self.post_execute = post_execute
        self.pre_step_hook = pre_step_hook
        self.turn_stopping_hook = turn_stopping_hook
        self.request_error_hook = request_error_hook
        self.status_listener = status_listener
        self.error_listener = error_listener
        self.warning_listener = warning_listener
        self.stream_listener = stream_listener
        self.live_stream_listener = live_stream_listener
        self.outbound_transform = outbound_transform
        self.persist_stream_events = persist_stream_events
        self.circuit_breaker = circuit_breaker
        self.tool_output_policy = tool_output_policy
        self.tool_default_timeout_s = tool_default_timeout_s

    def create(
        self,
        session: Session,
        options: AgentOptions,
        registry: ToolRegistry | None = None,
    ) -> AgentHandle:
        return AgentHandle(Agent(self, session, options, registry=registry))

    def resume(
        self,
        session: Session,
        options: AgentOptions,
        registry: ToolRegistry | None = None,
    ) -> AgentHandle:
        agent = Agent(self, session, options, registry=registry)
        agent.inbox.restore_interrupted()
        return AgentHandle(agent)


class Agent:
    def __init__(
        self,
        loop: AgentLoop,
        session: Session,
        options: AgentOptions,
        *,
        registry: ToolRegistry | None = None,
    ) -> None:
        self.loop = loop
        self.session = session
        self.options = options
        self.registry = registry or loop.tool_registry
        self.id = session.id
        self.inbox = AgentInbox(session)
        self._lock = threading.RLock()
        self._phase: Phase = IdlePhase(_last_turn(session))
        self._activity: threading.Thread | None = None
        self._maintenance_done: threading.Event | None = None
        self._blocked_turn = False
        self._disposed = False
        self._cancel_cause: AgentCancelCause | None = None
        self._committed: set[str] = set()
        self._turn_started_at: float | None = None
        self._turn_tool_calls = 0
        self._turn_prompt_estimate = 0
        self._header: dict | None = _last_request_data(session, "request/header")
        self._context: dict | None = _last_request_data(session, "request/context")
        self._header_logged = False
        self._logged_surface_generation = session.surface_generation
        self._runtime_projection = RuntimeContextProjection(session)
        self._runtime_projections: dict[str, RuntimeContextProjection] = {
            "": self._runtime_projection
        }
        self._system_record = _last_system_message(session)
        self._assistant_revision = 0
        self._attempt_counter = 0
        self._stream_text_buf: list[str] = []
        self._stream_reasoning_buf: list[str] = []
        self._tool_progress = ToolProgressTracker()
        self._stream_progress_at = 0
        try:
            self._stream_progress_ms = max(
                STREAM_PROGRESS_MIN_MS,
                float(
                    os.environ.get(
                        "HARNESS_STREAM_PROGRESS_MS",
                        str(STREAM_PROGRESS_DEFAULT_MS),
                    )
                ),
            )
        except ValueError:
            self._stream_progress_ms = float(STREAM_PROGRESS_MIN_MS)

    @property
    def status(self) -> AgentStatus:
        with self._lock:
            return phase_status(self._phase)

    @property
    def busy(self) -> bool:
        with self._lock:
            return not isinstance(self._phase, IdlePhase)

    @property
    def disposed(self) -> bool:
        return self._disposed

    def send(self, message: dict, target: str, wakeup: bool) -> None:
        with self._lock:
            if self._disposed:
                raise AgentDisposed("agent has been disposed")
            phase = self._phase
            waking_after_abort = (
                wakeup
                and isinstance(phase, RunningPhase | MaintenancePhase)
                and phase.token.cancelled
            )
            resolved = "next-turn" if waking_after_abort else target
            self.inbox.splice(resolved, _END, 0, [message], discard_removed=False)
            if wakeup:
                self._wake_driver(waking_after_abort)

    def followup(self, message: dict, *, committed: bool = False) -> None:
        message_id = message.get("id") if isinstance(message, dict) else None
        if committed and isinstance(message_id, str) and message_id:
            with self._lock:
                self._committed.add(message_id)
        try:
            self.send(message, "next-turn", True)
        except BaseException:
            if committed and isinstance(message_id, str):
                with self._lock:
                    self._committed.discard(message_id)
            raise

    def steer(self, message: dict) -> None:
        self.send(message, "next-step", True)

    def inject(self, message: dict) -> None:
        self.send(message, "next-step", False)

    def set_route_plan(self, route_plan: RoutePlan) -> None:
        if not isinstance(route_plan, RoutePlan):
            raise TypeError("route_plan must be a RoutePlan")
        route = route_plan.routes[0]
        with self._lock:
            if self.busy:
                raise AgentBusyError("agent is busy")
            self.options = replace(
                self.options,
                provider=route.provider,
                model=route.model,
                route_plan=route_plan,
            )

    def cancel(self, cause: AgentCancelCause, *, keep_inbox: bool = False) -> bool:
        with self._lock:
            phase = self._phase
            running = isinstance(phase, RunningPhase)
            if not keep_inbox and running:
                if self._committed:
                    self.inbox.clear(
                        keep_ids=frozenset(self._committed)
                    )
                else:
                    self.inbox.clear()
            self._cancel_cause = cause
            if isinstance(phase, RunningPhase | MaintenancePhase):
                if not keep_inbox and running:
                    phase.wake_requested = False
                phase.token.cancel(_cancel_reason(cause))
                return True
            return False

    def resume_pending(self) -> bool:
        with self._lock:
            if self._disposed or not isinstance(self._phase, IdlePhase):
                return False
            if not self.inbox.has_pending:
                return False
        self._wake_driver()
        return True

    def _has_committed_pending(self) -> bool:
        with self._lock:
            committed = set(self._committed)
        if not committed:
            return False
        return any(
            message.get("id") in committed
            for message in self.inbox.next_turn
        )

    def run_maintenance(self, job: Callable[[CancelToken], Any]) -> Any:
        done = threading.Event()
        with self._lock:
            if self._disposed:
                raise AgentDisposed(f'agent "{self.id}" has been disposed')
            if not isinstance(self._phase, IdlePhase):
                raise AgentBusyError(f'agent "{self.id}" already has active work')
            maintenance = MaintenancePhase(
                token=CancelToken(), last_turn=self._phase.last_turn
            )
            self._set_phase(maintenance)
            self._maintenance_done = done
        try:
            return job(maintenance.token)
        finally:
            transition = None
            wake = False
            with self._lock:
                transition = self._set_phase(
                    IdlePhase(maintenance.last_turn), notify=False
                )
                if self._maintenance_done is done:
                    self._maintenance_done = None
                if maintenance.wake_requested and self.inbox.has_pending:
                    wake = True
            done.set()
            if transition is not None:
                self._notify_status(*transition)
            if wake:
                self._wake_driver()

    def compact_now(self) -> Any:
        engine = self.loop.compaction
        if engine is None:
            raise CompactionEngineMissingError(
                f'agent "{self.id}" has no compaction engine'
            )
        return self.run_maintenance(
            lambda token: engine.compact_now(
                self.session,
                tools=ToolStep.capture(
                    self.registry, self.options.tool_filter
                ).tool_schemas(),
                signal=token,
            )
        )

    def when_idle(self) -> None:
        while True:
            with self._lock:
                activity = self._activity
                maintenance_done = self._maintenance_done
            if activity is None and maintenance_done is None:
                return
            if maintenance_done is not None:
                maintenance_done.wait()
            if activity is not None:
                activity.join()
            with self._lock:
                if self._activity is activity:
                    self._activity = None
                if activity is None and self._maintenance_done is None:
                    return

    def dispose(self, *, keep_inbox: bool = False) -> None:
        with self._lock:
            if self._disposed:
                return
            self._disposed = True
        self.cancel(AgentCancelCause("disposed"), keep_inbox=keep_inbox)
        self.when_idle()

    def _set_phase(
        self, phase: Phase, *, notify: bool = True
    ) -> tuple[AgentStatus, AgentStatus] | None:
        previous = phase_status(self._phase)
        self._phase = phase
        status = phase_status(phase)
        transition = (previous, status) if status != previous else None
        if notify and transition is not None:
            self._notify_status(*transition)
        return transition

    def _notify_status(self, previous: AgentStatus, status: AgentStatus) -> None:
        if status != previous and self.loop.status_listener is not None:
            run_callback(
                self.loop.status_listener,
                status,
                label="agent status listener",
                logger=log,
            )

    def _wake_driver(self, wake_after_abort: bool = False) -> None:
        with self._lock:
            if self._disposed:
                return
            phase = self._phase
            if not isinstance(phase, IdlePhase):
                if (
                    isinstance(phase, MaintenancePhase) or wake_after_abort
                ) and phase.token.reason != CancelReason.DISPOSED:
                    phase.wake_requested = True
                return
            running = RunningPhase(
                token=CancelToken(), turn=phase.last_turn, step=0
            )
            self._cancel_cause = None
            self._set_phase(running)
            thread = threading.Thread(
                target=self._kick,
                name=f"harness-agent-{self.id}",
                daemon=True,
            )
            self._activity = thread
            thread.start()

    def _kick(self) -> None:
        clean = False
        try:
            while self._turn():
                pass
            clean = True
        except AgentCancelled:
            pass
        except Exception as error:
            if self.loop.error_listener is not None:
                run_callback(
                    self.loop.error_listener,
                    error,
                    label="agent error listener",
                    logger=log,
                )
        finally:
            wake = False
            transition = None
            blocked = self._blocked_turn
            with self._lock:
                if isinstance(self._phase, RunningPhase):
                    wake = not blocked and (
                        self._phase.wake_requested
                        or (clean and self.inbox.has_pending)
                    )
                    transition = self._set_phase(
                        IdlePhase(self._phase.turn), notify=False
                    )
            if transition is not None:
                self._notify_status(*transition)
            with self._lock:
                if self._activity is threading.current_thread():
                    self._activity = None
            if wake and not self._disposed and self.inbox.has_pending:
                self._wake_driver()

    def _turn(self) -> bool:
        with self._lock:
            phase = self._phase
        if not isinstance(phase, RunningPhase):
            raise AgentError(f'agent "{self.id}": turn without driver reservation')
        token = phase.token
        self._blocked_turn = False
        turn = phase.turn + 1
        self.session.append("turn/start", turn_start_data(turn))
        phase.turn = turn
        self._turn_started_at = time.monotonic()
        self._turn_tool_calls = 0
        budget_timer: threading.Timer | None = None
        if self.options.turn_time_budget_s is not None:
            budget_timer = threading.Timer(
                self.options.turn_time_budget_s,
                self._expire_time_budget,
                (token,),
            )
            budget_timer.daemon = True
            budget_timer.start()
        turn_ends: dict | None = None
        target = "next-turn"
        try:
            while True:
                if token.cancelled and not self._has_committed_pending():
                    raise AgentCancelled(self._current_cause())
                if (
                    self.options.max_steps is not None
                    and phase.step >= self.options.max_steps
                ):
                    with self._lock:
                        self._cancel_cause = AgentCancelCause(
                            "hook", "turn-step-budget"
                        )
                    token.cancel(CancelReason.USER)
                    raise AgentCancelled(self._current_cause())
                step = phase.step + 1
                prepared = self._pre_step(target, turn, step, token)
                if prepared is None:
                    if token.cancelled:
                        raise AgentCancelled(self._current_cause())
                    self._blocked_turn = True
                    turn_ends = {"kind": "blocked"}
                    return False
                messages, assembly, tool_step = prepared
                if token.cancelled:
                    raise AgentCancelled(self._current_cause())
                if turn_ends is not None and not messages:
                    break
                if phase.step == 0 and not messages:
                    turn_ends = {"kind": "completed"}
                    return False
                self.session.append("step/start", step_data(turn, step))
                phase.step = step
                recovery_start = self.session.seq
                try:
                    step_end = self._step(
                        assembly, tool_step, turn, step, token
                    )
                    if turn_ends is None or turn_ends.get("kind") != "max-tokens":
                        turn_ends = step_end
                except BaseException as step_error:
                    try:
                        recovery = ToolCallRecovery()
                        for event in self.session.events[recovery_start:]:
                            recovery.observe(event)
                        for closer in recovery.results():
                            self.session.append(
                                "tool/result",
                                closer.data,
                                source_event_seqs=closer.source_event_seqs,
                                time=closer.time,
                            )
                    except Exception as recovery_error:
                        raise AgentStepRecoveryError(
                            step_error, recovery_error
                        ) from step_error
                    raise
                finally:
                    self.session.append("step/end", step_data(turn, step))
                if turn_ends is not None and not self.inbox.next_step:
                    if self.loop.turn_stopping_hook is not None:
                        self.loop.turn_stopping_hook(self.session, turn)
                        if token.cancelled:
                            raise AgentCancelled(self._current_cause())
                if turn_ends is not None and not self.inbox.next_step:
                    break
                target = "next-step"
        except AgentCancelled as error:
            turn_ends = {"kind": "aborted", "reason": error.cause.to_record()}
            self._return_claims()
            raise
        except Exception as error:
            turn_ends = {"kind": "error", "error": _error_record(error)}
            self._return_claims()
            raise
        finally:
            if budget_timer is not None:
                budget_timer.cancel()
            self.session.append(
                "turn/end",
                turn_end_data(turn, turn_ends or {"kind": "completed"}),
            )
        if not self.inbox.has_pending:
            return False
        phase.token = CancelToken()
        phase.wake_requested = False
        phase.step = 0
        return True

    def _pre_step(
        self,
        target: str,
        turn: int,
        step: int,
        token: CancelToken,
    ) -> tuple[tuple[dict, ...], PromptAssembly, ToolStep] | None:
        self._checkpoint()
        self._compact_before_step(turn, token)
        claimed = self.inbox.claim(target, turn)
        messages: tuple[dict, ...] = tuple(claimed)
        if self.loop.pre_step_hook is not None:
            decision = self.loop.pre_step_hook(claimed, turn, step, self.session)
            if decision.kind == "reject":
                if claimed:
                    self._return_claims(force=True)
                return None
            if decision.messages is not None:
                messages = tuple(decision.messages)
                if not messages and claimed:
                    self._return_claims(force=True)
                    return None
        tool_step = ToolStep.capture(self.registry, self.options.tool_filter)
        assembly = self.loop.prompt_assembler.assemble(
            session=self.session,
            turn=turn,
            step=step,
            tools=tool_step.tool_schemas(),
            known_names=tuple(tool.name for tool in self.registry.get_all()),
        )
        groups = assembly.context_groups or (
            (("", render_context_sections(assembly.contexts)),)
            if assembly.contexts
            else ()
        )
        for channel, contexts in groups:
            projection = self._runtime_projections.get(channel)
            if projection is None:
                if not contexts:
                    continue
                projection = RuntimeContextProjection(
                    self.session, channel=channel
                )
                self._runtime_projections[channel] = projection
            context = projection.project(render_context_sections(contexts))
            if context is not None:
                messages = (*messages, context)
        if messages:
            self._prepare_step_side_effects(assembly, messages, turn, step)
        return messages, assembly, tool_step

    def _prepare_step_side_effects(
        self,
        assembly: PromptAssembly,
        messages: tuple[dict, ...],
        turn: int,
        step: int,
    ) -> None:
        if assembly.system_updates is None:
            self._admit_system(assembly.system_messages, turn, step)
        else:
            self._apply_system_update(assembly.system_updates(False), turn, step)
        self._persist_user_messages(messages)

    def _persist_user_messages(self, messages: tuple[dict, ...]) -> None:
        persisted = {
            event.data.get("id")
            for event in self.session.events
            if event.type == "user/message"
        }
        inputs: list[EventInput] = []
        added: list[dict] = []
        for message in messages:
            message_id = message.get("id")
            if isinstance(message_id, str) and message_id in persisted:
                self._release_committed(message_id)
                continue
            inputs.append(
                EventInput(
                    type="user/message",
                    data=message,
                    surface_op=SurfaceOp("append"),
                )
            )
            added.append(message)
            if isinstance(message_id, str):
                persisted.add(message_id)
        added_ids = {
            message_id
            for message in added
            if isinstance((message_id := message.get("id")), str)
        }
        superseded_claims = tuple(
            message_id
            for message_id in self.inbox.pending_claim_ids()
            if message_id not in added_ids
        )
        if superseded_claims:
            inputs.append(
                EventInput(
                    type="agent/inbox/spliced",
                    data=inbox_spliced_data(
                        "next-turn",
                        0,
                        (),
                        discarded_claim_ids=superseded_claims,
                    ),
                )
            )
        if inputs:
            self.session.append_events(inputs)
        for message in added:
            message_id = message.get("id")
            if isinstance(message_id, str):
                self._release_committed(message_id)
            source = message.get("source")
            if (
                isinstance(source, dict)
                and source.get("kind") == "runtime-context"
            ):
                channel = str(source.get("channel") or "")
                projection = self._runtime_projections.get(channel)
                if projection is not None:
                    projection.commit()
        self.inbox.commit_claims(persist=not superseded_claims)

    def _release_committed(self, message_id: str) -> None:
        with self._lock:
            self._committed.discard(message_id)

    def _compact_before_step(self, turn: int, token: CancelToken) -> None:
        if token.cancelled:
            return
        engine = self.loop.compaction
        if engine is None:
            return
        route_keys = {
            (route.provider, route.model) for route in self._plan().routes
        }
        switch = self._header is not None and (
            self._header.get("provider"),
            self._header.get("model"),
        ) not in route_keys
        pending = list(self.inbox.next_step)
        if self.inbox.next_turn:
            pending.append(self.inbox.next_turn[0])
        extra_tokens = estimate_messages(pending) if pending else 0
        compact_tools = ToolStep.capture(
            self.registry, self.options.tool_filter
        ).tool_schemas()
        try:
            engine.compact_if_needed(
                self.session,
                trigger="pre-step",
                owner=turn,
                header=self._header if switch else None,
                require_below_threshold=switch,
                tools=compact_tools,
                extra_tokens=extra_tokens,
                signal=token,
                deadline=self._turn_deadline(),
            )
        except CompactionError as error:
            if token.cancelled:
                raise AgentCancelled(self._current_cause()) from error
            if switch:
                raise
            self._report_warning(error)
        except LlmError as error:
            if token.cancelled:
                raise AgentCancelled(self._current_cause()) from error
            if switch:
                raise
            self._report_warning(error)
        except Exception as error:
            if token.cancelled:
                raise AgentCancelled(self._current_cause()) from error
            if switch:
                raise
            self._report_warning(error)

    def _report_warning(self, error: BaseException | None = None) -> None:
        listener = self.loop.warning_listener or self.loop.error_listener
        if listener is None:
            return
        run_callback(
            listener,
            error or RuntimeError("compaction failed"),
            label="agent warning listener",
            logger=log,
        )

    def _step(
        self,
        assembly: PromptAssembly,
        tool_step: ToolStep,
        turn: int,
        step: int,
        token: CancelToken,
    ) -> dict | None:
        engine = self.loop.compaction
        max_overflow = (
            max(0, int(getattr(engine.spec, "max_overflow_retries", 1)))
            if engine is not None
            else 0
        )
        retries = 0
        while True:
            try:
                return self._step_attempts(
                    assembly,
                    tool_step,
                    turn,
                    step,
                    token,
                    retry=retries > 0,
                )
            except LlmError as error:
                if (
                    error.failure.code != CONTEXT_WINDOW_EXCEEDED
                    or retries >= max_overflow
                ):
                    raise
                generation = self.session.surface_generation
                hooked = False
                if self.loop.request_error_hook is not None:
                    try:
                        hooked = bool(
                            self.loop.request_error_hook(
                                error, self.session, turn, step
                            )
                        )
                    except Exception as hook_error:
                        note_failure(
                            "request error hook", hook_error, logger=log
                        )
                        hooked = False
                if not hooked:
                    try:
                        engine.compact_if_needed(
                            self.session,
                            trigger="context-overflow",
                            owner=turn,
                            tools=tool_step.tool_schemas(),
                            signal=token,
                            deadline=self._turn_deadline(),
                        )
                    except Exception as compact_error:
                        if token.cancelled:
                            raise AgentCancelled(
                                self._current_cause()
                            ) from compact_error
                        raise error
                if token.cancelled:
                    raise AgentCancelled(self._current_cause())
                if self.session.surface_generation <= generation:
                    raise
                retries += 1

    def _step_attempts(
        self,
        assembly: PromptAssembly,
        tool_step: ToolStep,
        turn: int,
        step: int,
        token: CancelToken,
        *,
        retry: bool = False,
    ) -> dict | None:
        plan = self._plan()
        policy = self.loop.llm.provider_retry_policy(self.options.provider)
        positions = route_positions(plan)
        schemas = assembly.tools or tool_step.tool_schemas()
        prompt_estimate = self._estimate_prompt_tokens(tool_step, schemas)
        last_failure = None
        attempt: AssistantStreamAttempt | None = None

        attempt_factory = self._build_attempt_factory(
            assembly,
            tool_step,
            turn,
            step,
            token,
            retry=retry,
            plan=plan,
            policy=policy,
            positions=positions,
            schemas=schemas,
        )
        executor = FallbackExecutor()
        frames = executor.stream(
            plan,
            attempt_factory,
            policy,
            lambda _route, _policy: RetryState(),
            token,
            on_scheduled=self._on_retry_scheduled(turn, step),
            on_started=self._on_retry_started(turn, step),
            clock=now_ms,
            circuit=self.loop.circuit_breaker,
        )
        for frame in frames:
            if isinstance(frame, AttemptStart):
                self._attempt_counter += 1
                self._tool_progress.reset()
                attempt = AssistantStreamAttempt(
                    self.session.id,
                    frame.attempt_id,
                    frame.provider,
                    frame.model,
                    self._next_revision,
                    turn,
                    step,
                    self.loop.stream_listener,
                )
                attempt.start()
            elif isinstance(frame, AttemptChunk):
                if attempt is None:
                    raise AgentError("attempt chunk before attempt start")
                attempt.push(frame.chunk, frame.time)
                self._buffer_stream_progress(turn, step, frame.chunk, frame.time)
                self._check_budget(token)
            elif isinstance(frame, RetrySchedule | RetryStarted):
                continue
            elif isinstance(frame, (FallbackSchedule, CircuitSkip)):
                self._record_route_switch(frame, turn=turn, step=step)
            elif isinstance(frame, AttemptEnd):
                attempt, outcome = self._settle_frame_attempt(
                    frame,
                    attempt,
                    prompt_estimate=prompt_estimate,
                    turn=turn,
                    step=step,
                    token=token,
                )
                self._check_budget(token)
                if isinstance(outcome, SuccessOutcome):
                    if token.cancelled:
                        raise AgentCancelled(self._current_cause())
                    if outcome.finish.kind == "max-tokens":
                        return {"kind": "max-tokens"}
                    calls = [
                        block
                        for block in outcome.message.content
                        if isinstance(block, ToolCallBlock)
                    ]
                    if not calls:
                        return {"kind": "completed"}
                    if (
                        self.options.max_tool_calls is not None
                        and self._turn_tool_calls + len(calls)
                        > self.options.max_tool_calls
                    ):
                        with self._lock:
                            self._cancel_cause = AgentCancelCause(
                                "hook", "turn-tool-call-budget"
                            )
                        token.cancel(CancelReason.USER)
                        raise AgentCancelled(self._current_cause())
                    self._turn_tool_calls += len(calls)
                    concluded = self._execute_tools(
                        calls, tool_step, turn, step, token
                    )
                    if concluded:
                        return {"kind": "completed"}
                    return None
                elif isinstance(outcome, FailureOutcome):
                    last_failure = outcome.failure
                    attempt = None
                elif isinstance(outcome, AbortedOutcome):
                    raise AgentCancelled(self._current_cause())
        if token.cancelled:
            raise AgentCancelled(self._current_cause())
        if last_failure is not None:
            raise LlmError.from_failure(last_failure)
        raise AgentError("LLM stream ended without an outcome")

    def _build_attempt_factory(
        self,
        assembly: PromptAssembly,
        tool_step: ToolStep,
        turn: int,
        step: int,
        token: CancelToken,
        *,
        retry: bool,
        plan: Any,
        policy: Any,
        positions: Any,
        schemas: Any,
    ) -> Any:
        first_attempt = not retry
        def attempt_factory(route: Route):
            route_index = positions.get((route.provider, route.model), 0)

            def make(_state: RetryState) -> AttemptRun:
                nonlocal first_attempt
                if assembly.system_updates is not None and not first_attempt:
                    self._apply_system_update(
                        assembly.system_updates(True), turn, step
                    )
                first_attempt = False
                prepared = prepare_attempt_call(
                    self.loop.llm,
                    route,
                    token,
                    reasoning_effort=self.options.reasoning_effort,
                    temperature=self.options.temperature,
                    max_tokens=self.options.max_tokens,
                    stop=self.options.stop,
                )
                self._log_request(
                    prepared, tool_step, turn, step, schemas=schemas
                )
                self._checkpoint()
                route_policy = route.retry_policy or policy
                attempts_left = attempt_allowance(
                    route_policy, _state.retry
                )
                timeouts = attempt_timeouts(
                    prepared,
                    self._remaining_budget_s(),
                    route_index=route_index,
                    route_count=len(plan.routes),
                    attempts_left=attempts_left,
                    timeout_max_retries=route_policy.timeout_max_retries,
                )
                request_timeout_s = (
                    None if timeouts is None else timeouts.request_timeout_s
                )
                stream_idle_timeout_s = (
                    None if timeouts is None else timeouts.stream_idle_timeout_s
                )
                options = self._generate_options(
                    prepared,
                    schemas,
                    token,
                    request_timeout_s=request_timeout_s,
                    stream_idle_timeout_s=stream_idle_timeout_s,
                )
                return build_attempt_run(route, prepared, options)

            return make
        return attempt_factory

    def _record_route_switch(self, frame: Any, *, turn: int, step: int) -> None:
        if isinstance(frame, FallbackSchedule):
            self.session.append(
                "llm/fallback",
                llm_fallback_data(
                    turn=turn,
                    step=step,
                    kind="switch",
                    from_provider=frame.from_provider,
                    from_model=frame.from_model,
                    to_provider=frame.to_provider,
                    to_model=frame.to_model,
                    failure=frame.failure.to_record(),
                ),
            )
        elif isinstance(frame, CircuitSkip):
            self.session.append(
                "llm/fallback",
                llm_fallback_data(
                    turn=turn,
                    step=step,
                    kind="circuit-skip",
                    from_provider=frame.provider,
                    from_model=frame.model,
                    to_provider=frame.next_provider,
                    to_model=frame.next_model,
                    failure={
                        "code": PROVIDER_CIRCUIT_OPEN,
                        "message": "provider circuit breaker is open",
                    },
                ),
            )

    def _settle_frame_attempt(
        self,
        frame: Any,
        attempt: AssistantStreamAttempt | None,
        *,
        prompt_estimate: int,
        turn: int,
        step: int,
        token: CancelToken,
    ) -> tuple[AssistantStreamAttempt | None, Any]:
        outcome = frame.outcome
        usage_estimated = False
        usage_estimate = None
        if isinstance(outcome, SuccessOutcome) and outcome.usage is None:
            outcome = replace(
                outcome,
                usage=self._estimate_usage(
                    prompt_estimate, outcome.message.content
                ),
            )
            usage_estimated = True
        elif isinstance(outcome, AbortedOutcome) and outcome.usage is None:
            if outcome.visible_blocks:
                outcome = replace(
                    outcome,
                    usage=self._estimate_usage(
                        prompt_estimate, outcome.visible_blocks
                    ),
                )
                usage_estimated = True
            else:
                usage_estimate = {
                    "inputTokens": prompt_estimate,
                    "outputTokens": 0,
                    "source": "cancelled_before_output",
                }
        attempt = self._settle_attempt(
            attempt,
            outcome,
            turn,
            step,
            token,
            usage_estimated=usage_estimated,
            usage_estimate=usage_estimate,
        )
        return attempt, outcome

    def _buffer_stream_progress(
        self,
        turn: int,
        step: int,
        chunk: Any,
        time_ms: int,
    ) -> None:
        if isinstance(chunk, TextDelta):
            self._stream_text_buf.append(chunk.text)
        elif isinstance(chunk, ReasoningDelta):
            self._stream_reasoning_buf.append(chunk.text)
        else:
            signal = self._tool_progress.observe(chunk)
            if signal in {"start", "ready"}:
                self._flush_stream_progress(turn, step)
            elif (
                signal is not None
                and time_ms - self._stream_progress_at >= self._stream_progress_ms
            ):
                self._flush_stream_progress(turn, step, time_ms)
            return
        if time_ms - self._stream_progress_at >= self._stream_progress_ms:
            self._flush_stream_progress(turn, step, time_ms)

    def _flush_tool_progress(self, turn: int, step: int) -> None:
        snapshots = self._tool_progress.snapshots()
        if not snapshots or self.loop.live_stream_listener is None:
            return
        for snapshot in snapshots:
            run_callback(
                self.loop.live_stream_listener,
                self.session.id,
                {"turn": turn, "step": step, **snapshot},
                label="agent live stream listener",
                logger=log,
            )

    def _clear_tool_progress(self, turn: int, step: int) -> None:
        if not self._tool_progress.active:
            return
        self._tool_progress.reset()
        if self.loop.live_stream_listener is None:
            return
        run_callback(
            self.loop.live_stream_listener,
            self.session.id,
            {"turn": turn, "step": step, "kind": "tool", "phase": "clear"},
            label="agent live stream listener",
            logger=log,
        )

    def _flush_stream_progress(
        self,
        turn: int,
        step: int,
        time_ms: int | None = None,
    ) -> None:
        for kind, buffer in (
            ("reasoning", self._stream_reasoning_buf),
            ("text", self._stream_text_buf),
        ):
            if not buffer:
                continue
            delta = "".join(buffer)
            buffer.clear()
            if delta:
                if self.loop.persist_stream_events:
                    self.session.append(
                        "assistant/stream",
                        assistant_stream_data(turn, step, kind, delta),
                    )
                if self.loop.live_stream_listener is not None:
                    run_callback(
                        self.loop.live_stream_listener,
                        self.session.id,
                        assistant_stream_data(turn, step, kind, delta),
                        label="agent live stream listener",
                        logger=log,
                    )
        self._flush_tool_progress(turn, step)
        if time_ms is not None:
            self._stream_progress_at = time_ms

    def _settle_attempt(
        self,
        attempt: AssistantStreamAttempt | None,
        outcome: Any,
        turn: int,
        step: int,
        token: CancelToken,
        *,
        usage_estimated: bool = False,
        usage_estimate: dict[str, Any] | None = None,
    ) -> None:
        self._flush_stream_progress(turn, step)
        self._clear_tool_progress(turn, step)
        if attempt is None:
            raise AgentError("attempt settled without a live attempt")
        if isinstance(outcome, SuccessOutcome):
            attempt.settle(
                "assistant/message",
                lambda: self.session.append(
                    "assistant/message",
                    assistant_message_data(
                        turn,
                        step,
                        attempt.attempt_id,
                        outcome.message.to_record(),
                        stream=list(attempt.stream),
                        usage=(
                            outcome.usage.to_record()
                            if outcome.usage
                            else None
                        ),
                        usage_estimated=usage_estimated,
                        usage_estimate=usage_estimate,
                        provider_request_id=outcome.provider_request_id,
                    ),
                ).seq,
            )
            return None
        if isinstance(outcome, FailureOutcome):
            attempt.settle(
                "assistant/attempt",
                lambda: self.session.append(
                    "assistant/attempt",
                    assistant_attempt_data(
                        turn,
                        step,
                        attempt.attempt_id,
                        attempt.provider,
                        attempt.model,
                        stream=list(attempt.stream),
                        usage=(
                            outcome.usage.to_record()
                            if outcome.usage
                            else None
                        ),
                        usage_estimated=usage_estimated,
                        usage_estimate=usage_estimate,
                    ),
                ).seq,
            )
            return None
        if not isinstance(outcome, AbortedOutcome):
            raise AgentError("unsupported attempt outcome")
        if outcome.visible_blocks:
            from ..llm.types import AssistantMessage

            replay = getattr(outcome, "replay_state", None)
            if replay is not None and hasattr(replay, "to_record"):
                replay = replay.to_record()
            message = AssistantMessage(
                content=outcome.visible_blocks,
                source=ModelMessageSource(
                    provider=attempt.provider,
                    model=attempt.model,
                    replay_state=replay,
                ),
            )
            attempt.settle(
                "assistant/message",
                lambda: self.session.append(
                    "assistant/message",
                    assistant_message_data(
                        turn,
                        step,
                        attempt.attempt_id,
                        message.to_record(),
                        stream=list(attempt.stream),
                        usage=(
                            outcome.usage.to_record()
                            if outcome.usage
                            else None
                        ),
                        usage_estimated=usage_estimated,
                        interrupted=True,
                        provider_request_id=getattr(
                            outcome, "provider_request_id", None
                        ),
                    ),
                ).seq,
            )
        else:
            attempt.settle(
                "assistant/attempt",
                lambda: self.session.append(
                    "assistant/attempt",
                    assistant_attempt_data(
                        turn,
                        step,
                        attempt.attempt_id,
                        attempt.provider,
                        attempt.model,
                        stream=list(attempt.stream),
                        usage=(
                            outcome.usage.to_record()
                            if outcome.usage
                            else None
                        ),
                        usage_estimated=usage_estimated,
                        usage_estimate=usage_estimate,
                    ),
                ).seq,
            )
        return None

    def _apply_system_update(
        self,
        update: SystemUpdate,
        turn: int,
        step: int,
    ) -> None:
        if not update.system_messages:
            return
        if update.replace_seq is None:
            for payload in update.system_messages:
                self.session.append("system/message", payload)
            return
        seq = update.replace_seq
        for payload in update.system_messages:
            self.session.append(
                "system/message",
                payload,
                surface_op=SurfaceOp("replace", seq, seq),
                source_event_seqs=(seq,),
            )

    def _admit_system(self, messages: tuple[dict, ...], turn: int, step: int) -> None:
        for message in messages:
            if message == self._system_record:
                continue
            self.session.append(
                "system/message",
                system_message_data(turn, step, message),
            )
            self._system_record = message

    def _plan(self) -> RoutePlan:
        if self.options.route_plan is not None:
            return self.options.route_plan
        return RoutePlan((Route(self.options.provider, self.options.model),))

    def _current_cause(self) -> AgentCancelCause:
        with self._lock:
            return self._cancel_cause or AgentCancelCause("user")

    def _return_claims(self, *, force: bool = False) -> None:
        try:
            self.inbox.return_claims(force=force)
        except Exception as error:
            if self.loop.error_listener is not None:
                run_callback(
                    self.loop.error_listener,
                    error,
                    label="agent error listener",
                    logger=log,
                )

    def _checkpoint(self) -> None:
        self.session.flush()

    def _check_budget(self, token: CancelToken) -> None:
        if self._turn_started_at is not None and self.options.turn_time_budget_s is not None:
            if time.monotonic() - self._turn_started_at > self.options.turn_time_budget_s:
                self._expire_time_budget(token)
                return

    def _expire_time_budget(self, token: CancelToken) -> None:
        with self._lock:
            self._cancel_cause = AgentCancelCause("hook", "turn-time-budget")
        token.cancel(CancelReason.USER)

    def _next_revision(self) -> int:
        self._assistant_revision += 1
        return self._assistant_revision

    def _log_request(
        self,
        prepared: Any,
        tool_step: ToolStep,
        turn: int,
        step: int,
        *,
        schemas: Sequence[ToolSchema] | None = None,
    ) -> None:
        config = prepared.config
        header: dict[str, Any] = {
            "provider": config.provider,
            "model": config.model,
            "providerModel": f"{config.provider}/{config.model}",
        }
        for key, value in (
            ("reasoningEffort", config.reasoning_effort),
            ("temperature", config.temperature),
            ("maxTokens", config.max_tokens),
            ("stop", list(config.stop) if config.stop is not None else None),
        ):
            if value is not None:
                header[key] = value
        tool_schemas: list[ToolSchema] = list(
            schemas if schemas is not None else tool_step.tool_schemas()
        )
        if tool_schemas:
            header["tools"] = [
                {"name": schema.name} for schema in tool_schemas
            ]
        generation = self.session.surface_generation
        series = generation != self._logged_surface_generation
        if not self._header_logged:
            reason = "initial" if self._header is None else "resume"
            self.session.append(
                "request/header", request_header_data(header, reason)
            )
            self._header_logged = True
            self._logged_surface_generation = generation
        elif header != self._header:
            self.session.append(
                "request/header", request_header_data(header, "change")
            )
            self._logged_surface_generation = generation
        elif series:
            self.session.append(
                "request/header", request_header_data(header, "series")
            )
            self._logged_surface_generation = generation
        self._header = header
        context = request_context_data(
            config.provider,
            config.model,
            prepared.context_window,
            prepared.system_prompt_update,
        )
        if context != self._context:
            self.session.append("request/context", context)
            self._context = context

    def _generate_options(
        self,
        prepared: Any,
        schemas: Sequence[ToolSchema],
        token: CancelToken,
        *,
        request_timeout_s: float | None = None,
        stream_idle_timeout_s: float | None = None,
    ) -> GenerateOptions:
        records = self.session.derive_messages()
        if self.loop.outbound_transform is not None:
            records = self.loop.outbound_transform(records)
        messages = request_messages(records)
        if not messages:
            raise AgentError("model request requires at least one message")
        config = prepared.config
        ordered_schemas = tuple(schemas)
        return GenerateOptions(
            provider=config.provider,
            model=config.model,
            messages=messages,
            tools=ordered_schemas or None,
            temperature=config.temperature,
            max_tokens=config.max_tokens,
            stop=config.stop,
            reasoning_effort=config.reasoning_effort,
            cancel=token,
            session_id=self.id,
            purpose="agent",
            request_timeout_s=request_timeout_s,
            stream_idle_timeout_s=stream_idle_timeout_s,
        )

    def _turn_deadline(self) -> float | None:
        if (
            self._turn_started_at is None
            or self.options.turn_time_budget_s is None
        ):
            return None
        return self._turn_started_at + self.options.turn_time_budget_s

    def _remaining_budget_s(self) -> float | None:
        return remaining_budget_s(self._turn_deadline())

    def _estimate_prompt_tokens(
        self,
        tool_step: ToolStep,
        schemas: Sequence[ToolSchema] | None = None,
    ) -> int:
        selected = tuple(
            schemas if schemas is not None else tool_step.tool_schemas()
        )
        meter = self.loop.token_meter
        if meter is not None:
            try:
                return max(
                    1,
                    int(meter.measure(self.session, tools=selected).total),
                )
            except Exception as exc:
                log.warning(
                    "token meter measure failed; falling back to estimate: %s",
                    type(exc).__name__,
                    exc_info=True,
                )
        records = self.session.derive_messages()
        return max(
            1, estimate_messages(records) + estimate_tools(selected)
        )

    def _estimate_usage(
        self,
        prompt_tokens: int,
        blocks: Sequence[Any],
    ) -> TokenUsage:
        output_tokens = 0
        reasoning_tokens = 0
        for block in blocks:
            record = (
                block.to_record()
                if hasattr(block, "to_record")
                else block
            )
            if not isinstance(record, dict):
                continue
            output_tokens += estimate_block(record)
            if record.get("type") == "reasoning":
                reasoning_tokens += estimate_block(record)
        prompt = max(1, int(prompt_tokens))
        reasoning = min(reasoning_tokens, output_tokens)
        return TokenUsage(
            input_tokens=prompt,
            output_tokens=output_tokens,
            total_tokens=prompt + output_tokens,
            cache_read_tokens=0,
            reasoning_tokens=reasoning if reasoning > 0 else None,
        )

    def _execute_tools(
        self,
        calls: Sequence[ToolCallBlock],
        tool_step: ToolStep,
        turn: int,
        step: int,
        token: CancelToken,
    ) -> bool:
        pipeline = ToolPipeline(
            tool_step.frozen_registry(),
            approval=self.loop.approval,
            pre_execute=self.loop.pre_execute,
            post_execute=self.loop.post_execute,
            approval_audit=_StepAudit(self, turn, step),
            source_registry=self.registry,
            agent=self,
            output_policy=self.loop.tool_output_policy,
            default_timeout_s=self.loop.tool_default_timeout_s,
        )
        call_seqs: dict[str, int] = {}

        def on_start(call: ToolCallBlock) -> None:
            definition = tool_step.definition(call.name)
            side_effects = None
            if definition is not None:
                side_effects = tool_side_effects_data(
                    read_only=definition.read_only,
                    idempotent=definition.idempotent,
                    destructive=definition.destructive,
                    open_world=definition.open_world,
                    requires_approval=definition.requires_approval,
                )
            event = self.session.append(
                "tool/call",
                tool_call_data(
                    turn,
                    step,
                    call.id,
                    call.name,
                    call.arguments,
                    side_effects=side_effects,
                ),
            )
            call_seqs[call.id] = event.seq

        def on_settle(result: ToolResult) -> None:
            message = result.to_message().to_record()
            error: dict[str, Any] | None = None
            if result.error is not None:
                error = {
                    "name": result.error.name or "ToolError",
                    "code": result.error.code or "TOOL_ERROR",
                    "message": result.error.message,
                }
                if result.error.reason is not None:
                    error["reason"] = result.error.reason
            meta = _plain_json(result.meta) if result.meta is not None else None
            data = tool_result_data(
                turn,
                step,
                message,
                error=error,
                meta=meta,
                truncated=result.truncated,
                original_tokens=result.original_tokens,
                omitted_chars=result.omitted_chars,
                spill_path=result.spill_path,
                call_view=_presentation_record(result.call_view),
                result_view=_presentation_record(result.result_view),
            )
            seq = call_seqs.get(result.call.id)
            self.session.append(
                "tool/result",
                data,

                source_event_seqs=((seq,) if seq is not None else ()),
            )

        batch = execute_tool_batch(
            calls,
            pipeline,
            cancel=token,
            max_parallel=self.options.max_parallel_tools,
            on_start=on_start,
            on_settle=on_settle,
            before_dispatch=self._checkpoint,
        )
        for context in batch.additional_contexts:
            self.inbox.append("next-step", context)
        return batch.concluded

    def _on_retry_scheduled(self, turn: int, step: int) -> Callable:
        def scheduled(schedule: RetrySchedule) -> None:
            self.session.append(
                "llm/retry",
                llm_retry_data(
                    retry_id=schedule.retry_id,
                    turn=turn,
                    step=step,
                    provider=schedule.provider,
                    max_retries=schedule.max_retries,
                    policy_key=schedule.policy_key,
                    retry=schedule.retry,
                    delay_ms=schedule.delay_ms,
                    failure=schedule.failure.to_record(),
                ),
            )

        return scheduled

    def _on_retry_started(self, turn: int, step: int) -> Callable:
        def started(schedule: RetryStarted) -> None:
            self.session.append(
                "llm/retry-started",
                llm_retry_started_data(
                    schedule.retry_id,
                    turn,
                    step,
                    schedule.retry,
                ),
            )

        return started


class _StepAudit(ApprovalAudit):

    def __init__(self, agent: Agent, turn: int, step: int) -> None:
        self._agent = agent
        self._turn = turn
        self._step = step

    def asked(self, tool_name: str, call_id: str, reason: str | None) -> str:
        request_id = uuid.uuid4().hex
        self._agent.session.append(
            "approval/asked",
            approval_asked_data(request_id, tool_name, call_id, reason),
        )
        return request_id

    def decided(self, request_id: str, outcome: str) -> None:
        self._agent.session.append(
            "approval/decided", approval_decided_data(request_id, outcome)
        )


def _last_turn(session: Session) -> int:
    last = 0
    for event in session.events:
        if event.type in {"turn/start", "turn/end"}:
            last = max(last, int(event.data.get("turn", 0)))
    return last


def _cancel_reason(cause: AgentCancelCause) -> CancelReason:
    return CancelReason.DISPOSED if cause.kind == "disposed" else CancelReason.USER


def _last_request_data(session: Session, event_type: str) -> dict | None:
    for event in reversed(session.events):
        if event.type == event_type:
            if event_type == "request/header":
                header = event.data.get("header")
                return dict(header) if isinstance(header, dict) else None
            return dict(event.data)
    return None


def _last_system_message(session: Session) -> dict | None:
    for event in reversed(session.events):
        if event.type == "system/message":
            message = event.data.get("message")
            return dict(message) if isinstance(message, dict) else None
    return None


def _error_record(error: BaseException) -> dict[str, Any]:
    if isinstance(error, LlmError):
        record = error.failure.to_record()
        record["message"] = record.get("message") or str(error)
        return record
    code = getattr(error, "code", None)
    if not isinstance(code, str) or not code:
        code = normalize_failure(error).code or "UNKNOWN"
    failure = normalize_failure(error)
    return {
        "message": str(error) or failure.message,
        "code": code,
    }


def _plain_json(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _plain_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_json(item) for item in value]
    return value


def _presentation_record(view: Any) -> dict[str, Any] | None:
    if view is None:
        return None
    return _plain_json(asdict(view))


_END = 2**62


__all__ = ["Agent", "AgentHandle", "AgentLoop", "PreStepHook", "TurnStoppingHook"]
