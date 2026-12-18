
from __future__ import annotations

import json
import time
from dataclasses import replace
from typing import Any

from ..llm.attempts import (
    AbortedOutcome,
    AttemptEnd,
    AttemptRun,
    FailureOutcome,
    SuccessOutcome,
)
from ..llm.budget import attempt_timeout_budget_s, bounded_timeouts
from ..llm.cancel import CancelToken
from ..llm.circuit import ProviderCircuitBreaker
from ..llm.errors import LlmError
from ..llm.fallback import FallbackExecutor, Route, RoutePlan
from ..llm.messages import request_messages
from ..llm.retry import RetryPolicy, RetryState
from ..llm.runtime import LlmRuntime
from ..llm.types import (
    GenerateOptions,
    LlmCallConfig,
    SystemMessage,
    TextBlock,
    TokenUsage,
    UserMessage,
)
from ..meter.estimate import estimate_messages, estimate_text, estimate_tools
from .types import CompactionError, SummaryInput, SummaryOutput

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
        warm_prefix: bool = False,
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

    def _estimate_usage(
        self,
        rendered: list[str],
        blocks: list[dict[str, Any]],
    ) -> TokenUsage:
        prompt = 4 + estimate_text(INSTRUCTION)
        for text in rendered:
            prompt += 4 + estimate_text(text)
        output = 0
        for block in blocks:
            if block.get("type") == "text":
                output += 4 + estimate_text(str(block.get("text") or ""))
            elif block.get("type") == "reasoning":
                output += 4 + estimate_text(str(block.get("text") or ""))
        return TokenUsage(
            input_tokens=max(1, prompt),
            output_tokens=output,
            total_tokens=max(1, prompt) + output,
            cache_read_tokens=0,
        )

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
        messages: list[Any] = []
        rendered_texts: list[str] = []
        for message in input_.messages:
            rendered = _render_message(message)
            if rendered is None:
                continue
            role, text = rendered
            rendered_texts.append(text)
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
        messages.append(UserMessage(content=(TextBlock(text=INSTRUCTION),)))
        message_tuple = tuple(messages)
        selected_tools: tuple[Any, ...] | None = None
        if self.warm_prefix and input_.messages:
            raw = request_messages(list(input_.messages))
            tools = tuple(input_.tools)
            warm_input_tokens = (
                estimate_messages(list(input_.messages))
                + estimate_tools(tools)
                + estimate_text(INSTRUCTION)
                + 8
            )
            if len(raw) == len(input_.messages) and (
                self.max_input_tokens is None
                or warm_input_tokens <= self.max_input_tokens
            ):
                message_tuple = (
                    *raw,
                    UserMessage(content=(TextBlock(text=INSTRUCTION),)),
                )
                selected_tools = tools or None
        plan = self._plan(provider, model)
        default_policy = (
            plan.routes[0].retry_policy or RetryPolicy()
        )
        cancel = signal or CancelToken()
        route_positions = {
            (route.provider, route.model): index
            for index, route in enumerate(plan.routes)
        }

        def attempt_factory(route: Route):
            route_index = route_positions.get((route.provider, route.model), 0)
            policy = route.retry_policy or default_policy

            def make(state: RetryState) -> AttemptRun:
                config = LlmCallConfig(
                    provider=route.provider,
                    model=route.model,
                    max_tokens=max_tokens,
                )
                prepared = self.llm.prepare_call(config, cancel)
                attempts_left = (
                    max(1, policy.max_retries - state.retry + 1)
                    if policy.mode == "normal"
                    else max(1, policy.timeout_max_retries + 1)
                )
                remaining = (
                    None
                    if input_.deadline is None
                    else max(0.0, input_.deadline - time.monotonic())
                )
                budget = attempt_timeout_budget_s(
                    remaining,
                    route_index=route_index,
                    route_count=len(plan.routes),
                    attempts_left=attempts_left,
                    timeout_max_retries=policy.timeout_max_retries,
                )
                request_timeout_s: float | None = None
                stream_idle_timeout_s: float | None = None
                if budget is not None:
                    base_request = (
                        prepared.request_timeout_s
                        if prepared.request_timeout_s is not None
                        else budget
                    )
                    base_idle = (
                        prepared.stream_idle_timeout_s
                        if prepared.stream_idle_timeout_s is not None
                        else budget
                    )
                    timeouts = bounded_timeouts(
                        request_timeout_s=base_request,
                        stream_idle_timeout_s=base_idle,
                        attempt_budget_s=budget,
                    )
                    request_timeout_s = timeouts.request_timeout_s
                    stream_idle_timeout_s = timeouts.stream_idle_timeout_s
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
                return AttemptRun(
                    provider=route.provider,
                    model=route.model,
                    stream=prepared.stream(options),
                )

            return make

        outcome = None
        try:
            for frame in FallbackExecutor().stream(
                plan,
                attempt_factory,
                default_policy,
                lambda _route, _policy: RetryState(),
                cancel,
                circuit=self.circuit_breaker,
            ):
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
        usage_record = None
        if usage is not None:
            usage_record = usage.to_record()
        else:
            usage_record = self._estimate_usage(
                rendered_texts, list(raw_blocks)
            ).to_record()
        source = outcome.message.source
        return SummaryOutput(
            blocks=blocks,
            provider=source.provider or provider,
            model=source.model or model,
            max_tokens=max_tokens,
            usage=usage_record,
            raw_output=raw_blocks,
            llm_stream_call=True,
        )


__all__ = ["INSTRUCTION", "LlmSummarizer"]
