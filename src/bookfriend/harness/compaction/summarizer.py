
from __future__ import annotations

import json
import logging
from dataclasses import replace
from typing import Any, Callable, Mapping

from ..llm.attempt_plan import (
    attempt_allowance,
    attempt_timeouts,
    build_attempt_run,
    prepare_attempt_call,
    remaining_budget_s,
    route_positions,
)
from ..llm.attempts import (
    AbortedOutcome,
    AttemptEnd,
    AttemptRun,
    FailureOutcome,
    SuccessOutcome,
)
from ..llm.cancel import CancelToken
from ..llm.circuit import ProviderCircuitBreaker
from ..llm.errors import LlmError
from ..llm.fallback import FallbackExecutor, Route, RoutePlan
from ..llm.messages import request_messages
from ..llm.retry import RetryPolicy, RetryState
from ..llm.runtime import LlmRuntime
from ..llm.types import (
    GenerateOptions,
    SystemMessage,
    TextBlock,
    TokenUsage,
    UserMessage,
)
from ..meter.estimate import estimate_block
from ..standards import DEFAULT_TOKEN_POLICY
from .types import CompactionError, SummaryInput, SummaryOutput

log = logging.getLogger(__name__)

INSTRUCTION = (
    "Summarize the conversation above for another assistant that will continue "
    "the work. Preserve user goals, decisions, unresolved questions, file paths, "
    "tool calls (tool name, call id, key arguments) and their outcomes or errors, "
    "exact identifiers, and any facts later steps depend on. Never omit a tool "
    "result that changed the plan. Return plain text only; do not call tools."
)


def _text_of(blocks: Any) -> str:
    parts: list[str] = []
    if not isinstance(blocks, (list, tuple)):
        return ""
    for block in blocks:
        if not isinstance(block, dict) or block.get("type") != "text":
            continue
        text = block.get("text")
        if isinstance(text, str) and text:
            parts.append(text)
    return "\n".join(parts)


def _tool_calls_of(message: dict[str, Any]) -> list[dict[str, str]]:
    calls: list[dict[str, str]] = []
    content = message.get("content")
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool-call":
                continue
            calls.append(
                {
                    "id": str(block.get("id") or ""),
                    "name": str(block.get("name") or ""),
                    "arguments": str(block.get("arguments") or ""),
                }
            )
    raw_calls = message.get("tool_calls")
    if isinstance(raw_calls, list):
        for call in raw_calls:
            if not isinstance(call, dict):
                continue
            function = call.get("function")
            if not isinstance(function, dict):
                continue
            name = function.get("name")
            if not isinstance(name, str) or not name:
                continue
            arguments = function.get("arguments")
            if not isinstance(arguments, str):
                arguments = (
                    ""
                    if arguments is None
                    else json.dumps(arguments, ensure_ascii=False)
                )
            calls.append(
                {
                    "id": str(call.get("id") or ""),
                    "name": name,
                    "arguments": arguments,
                }
            )
    return calls


def _render_message(message: Any) -> tuple[str, str] | None:
    if not isinstance(message, dict):
        return None
    role = str(message.get("role") or "")
    if role == "system":
        text = _text_of(message.get("content"))
        return ("system", text) if text.strip() else None
    if role in {"user", "developer"}:
        text = _text_of(message.get("content"))
        return (role, text) if text.strip() else None
    if role == "assistant":
        parts: list[str] = []
        text = _text_of(message.get("content"))
        if text:
            parts.append(text)
        for call in _tool_calls_of(message):
            label = f"[tool-call id={call['id']} name={call['name']}]"
            if call["arguments"]:
                label += f" arguments={call['arguments']}"
            parts.append(label)
        if not parts:
            return None
        return ("assistant", "\n".join(parts))
    if role == "tool":
        call_id = message.get("toolCallId") or message.get("tool_call_id") or ""
        is_error = bool(message.get("isError") or message.get("is_error"))
        header = (
            f"[tool result id={call_id} error="
            f"{'true' if is_error else 'false'}]"
        )
        text = _text_of(message.get("content"))
        return ("tool", f"{header}\n{text}" if text else header)
    return None


class LlmSummarizer:

    def __init__(
        self,
        llm: LlmRuntime,
        *,
        provider: str | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
        warm_prefix: bool = True,
        max_input_tokens: int | None = None,
        route_plan: RoutePlan | None = None,
        circuit_breaker: ProviderCircuitBreaker | None = None,
    ) -> None:
        self.llm = llm
        self.provider = provider
        self.model = model
        self.max_tokens = max_tokens
        if max_input_tokens is not None and max_input_tokens <= 0:
            raise ValueError("max_input_tokens must be positive or None")
        self.warm_prefix = bool(warm_prefix)
        self.max_input_tokens = max_input_tokens
        self.route_plan = route_plan
        self.circuit_breaker = circuit_breaker

    def _plan(
        self,
        primary_provider: str,
        primary_model: str,
    ) -> RoutePlan:
        routes: list[Route] = []
        if self.route_plan is not None:
            configured = list(self.route_plan.routes)
            first = configured[0]
            if (first.provider, first.model) == (
                primary_provider,
                primary_model,
            ):
                routes = configured
            else:
                routes = [Route(primary_provider, primary_model)]
                routes.extend(
                    route
                    for route in configured
                    if (route.provider, route.model)
                    != (primary_provider, primary_model)
                )
        else:
            routes = [Route(primary_provider, primary_model)]
        normalized: list[Route] = []
        seen: set[tuple[str, str]] = set()
        for route in routes:
            key = (route.provider, route.model)
            if key in seen:
                continue
            seen.add(key)
            policy = route.retry_policy
            if policy is None:
                try:
                    policy = self.llm.provider_retry_policy(route.provider)
                except Exception:
                    policy = None
            normalized.append(replace(route, retry_policy=policy))
        return RoutePlan(routes=tuple(normalized))

    def _estimate_request_input_tokens(
        self, messages: tuple[Any, ...]
    ) -> int:
        overhead = DEFAULT_TOKEN_POLICY.block_overhead_tokens
        total = 0
        for message in messages:
            blocks = getattr(message, "content", ()) or ()
            total += overhead + sum(
                estimate_block(block.to_record()) for block in blocks
            )
        return total

    def _estimate_usage(
        self,
        messages: tuple[Any, ...],
        blocks: list[dict[str, Any]],
    ) -> TokenUsage:
        prompt = max(1, self._estimate_request_input_tokens(messages))
        output = sum(estimate_block(block) for block in blocks)
        return TokenUsage(
            input_tokens=prompt,
            output_tokens=output,
            total_tokens=prompt + output,
            cache_read_tokens=0,
        )

    def _build_request_messages(
        self, input_: SummaryInput
    ) -> tuple[Any, ...]:
        instruction_message = UserMessage(
            content=(TextBlock(text=INSTRUCTION),)
        )
        if self.warm_prefix:
            if not input_.messages:
                raise CompactionError(
                    "compaction span has no text to summarize", code="summary"
                )
            raw = request_messages(list(input_.messages))
            if len(raw) != len(input_.messages):
                log.warning(
                    "compaction warm prefix cannot replay all span messages (%d of %d)",
                    len(raw),
                    len(input_.messages),
                )
                raise CompactionError(
                    "compaction span contains messages that cannot be "
                    "replayed as structured requests",
                    code="summary",
                )
            message_tuple = (*raw, instruction_message)
            if self.max_input_tokens is not None:
                warm_input_tokens = self._estimate_request_input_tokens(
                    message_tuple
                )
                if warm_input_tokens > self.max_input_tokens:
                    log.warning(
                        "compaction warm prefix exceeds input budget (%d > %d)",
                        warm_input_tokens,
                        self.max_input_tokens,
                    )
                    raise CompactionError(
                        "summarizer warm prefix input exceeds model input budget",
                        code="summary",
                    )
            return message_tuple

        messages: list[Any] = []
        for message in input_.messages:
            rendered = _render_message(message)
            if rendered is None:
                continue
            role, text = rendered
            if role == "system":
                messages.append(
                    SystemMessage(content=(TextBlock(text=text),))
                )
            else:
                messages.append(
                    UserMessage(
                        content=(TextBlock(text=f"[{role}]\n{text}"),)
                    )
                )
        if not messages:
            raise CompactionError(
                "compaction span has no text to summarize", code="summary"
            )
        messages.append(instruction_message)
        return tuple(messages)

    def __call__(
        self,
        input_: SummaryInput,
        *,
        signal: CancelToken | None = None,
    ) -> SummaryOutput:
        provider = input_.provider or self.provider
        model = input_.model or self.model
        if not provider or not model:
            raise CompactionError(
                "no summarizer provider/model is configured", code="summary"
            )
        max_tokens = (
            input_.max_tokens if input_.max_tokens is not None else self.max_tokens
        )
        message_tuple = self._build_request_messages(input_)
        selected_tools: tuple[Any, ...] | None = None
        plan = self._plan(provider, model)
        default_policy = (
            plan.routes[0].retry_policy or RetryPolicy()
        )
        cancel = signal or CancelToken()
        positions = route_positions(plan)

        attempt_factory = self._build_attempt_factory(
            plan,
            positions,
            default_policy,
            message_tuple=message_tuple,
            selected_tools=selected_tools,
            max_tokens=max_tokens,
            cancel=cancel,
            deadline=input_.deadline,
        )
        outcome = None
        stream = FallbackExecutor().stream(
            plan,
            attempt_factory,
            default_policy,
            lambda _route, _policy: RetryState(),
            cancel,
            circuit=self.circuit_breaker,
        )
        try:
            for frame in stream:
                if cancel.cancelled:
                    break
                if isinstance(frame, AttemptEnd):
                    outcome = frame.outcome
        except LlmError as error:
            if cancel.cancelled:
                raise CompactionError(
                    "compaction cancelled", code="cancelled"
                ) from error
            raise CompactionError(str(error), code="summary") from error
        finally:
            close = getattr(stream, "close", None)
            if callable(close):
                try:
                    close()
                except Exception as exc:
                    log.warning("summarizer stream close failed: %s", type(exc).__name__, exc_info=True)
        if cancel.cancelled or isinstance(outcome, AbortedOutcome):
            raise CompactionError("compaction cancelled", code="cancelled")
        if isinstance(outcome, FailureOutcome):
            raise CompactionError(
                outcome.failure.message or "summarizer failed",
                code="summary",
            )
        if not isinstance(outcome, SuccessOutcome):
            raise CompactionError("summarizer produced no output", code="summary")
        if outcome.finish.kind in {"error", "aborted", "max-tokens"}:
            raise CompactionError(
                f"summarizer finished with {outcome.finish.kind}",
                code="summary",
            )
        raw_blocks = tuple(
            block.to_record() for block in outcome.message.content
        )
        blocks = tuple(
            block for block in raw_blocks if block.get("type") == "text"
        )
        if not blocks:
            raise CompactionError("summarizer produced no text", code="summary")
        usage = outcome.usage
        if usage is not None:
            usage_record = usage.to_record()
            usage_estimated = False
        else:
            usage_record = self._estimate_usage(
                message_tuple, list(raw_blocks)
            ).to_record()
            usage_estimated = True
        source = outcome.message.source
        return SummaryOutput(
            blocks=blocks,
            provider=source.provider or provider,
            model=source.model or model,
            max_tokens=max_tokens,
            usage=usage_record,
            usage_estimated=usage_estimated,
            raw_output=raw_blocks,
            llm_stream_call=True,
        )

    def _build_attempt_factory(
        self,
        plan: RoutePlan,
        positions: Mapping[tuple[str, str], int],
        default_policy: RetryPolicy,
        *,
        message_tuple: tuple[Any, ...],
        selected_tools: tuple[Any, ...] | None,
        max_tokens: int,
        cancel: CancelToken,
        deadline: float | None,
    ) -> Callable[[Route], Callable[[RetryState], AttemptRun]]:
        def attempt_factory(route: Route):
            route_index = positions.get((route.provider, route.model), 0)
            policy = route.retry_policy or default_policy

            def make(state: RetryState) -> AttemptRun:
                prepared = prepare_attempt_call(
                    self.llm,
                    route,
                    cancel,
                    max_tokens=max_tokens,
                )
                attempts_left = attempt_allowance(policy, state.retry)
                timeouts = attempt_timeouts(
                    prepared,
                    remaining_budget_s(deadline),
                    route_index=route_index,
                    route_count=len(plan.routes),
                    attempts_left=attempts_left,
                    timeout_max_retries=policy.timeout_max_retries,
                )
                request_timeout_s = (
                    None if timeouts is None else timeouts.request_timeout_s
                )
                stream_idle_timeout_s = (
                    None if timeouts is None else timeouts.stream_idle_timeout_s
                )
                options = GenerateOptions(
                    provider=route.provider,
                    model=route.model,
                    messages=message_tuple,
                    tools=selected_tools,
                    max_tokens=prepared.config.max_tokens,
                    cancel=cancel,
                    purpose="compaction",
                    request_timeout_s=request_timeout_s,
                    stream_idle_timeout_s=stream_idle_timeout_s,
                )
                return build_attempt_run(route, prepared, options)

            return make
        return attempt_factory



__all__ = ["INSTRUCTION", "LlmSummarizer"]
