
from __future__ import annotations

import json
from typing import Any

from ..llm.assembler import BlockAssembler
from ..llm.cancel import CancelToken
from ..llm.errors import LlmError
from ..llm.runtime import LlmRuntime
from ..llm.types import (
    GenerateOptions,
    LlmCallConfig,
    SystemMessage,
    TextBlock,
    UserMessage,
)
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
        max_tokens: int | None = 2048,
    ) -> None:
        self.llm = llm
        self.provider = provider
        self.model = model
        self.max_tokens = max_tokens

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
        messages.append(UserMessage(content=(TextBlock(text=INSTRUCTION),)))
        config = LlmCallConfig(
            provider=provider,
            model=model,
            max_tokens=max_tokens,
        )
        prepared = self.llm.prepare_call(config, signal)
        options = GenerateOptions(
            provider=provider,
            model=model,
            messages=tuple(messages),
            max_tokens=max_tokens,
            cancel=signal,
            purpose="compaction",
        )
        assembler = BlockAssembler()
        try:
            for chunk in prepared.stream(options):
                if signal is not None:
                    signal.raise_if_cancelled()
                assembler.push(chunk)
        except LlmError as error:
            if signal is not None and signal.cancelled:
                raise CompactionError(
                    "compaction cancelled", code="cancelled"
                ) from error
            raise CompactionError(str(error), code="summary") from error
        finish = assembler.finish
        if finish.kind in {"error", "aborted", "max-tokens"}:
            raise CompactionError(
                f"summarizer finished with {finish.kind}", code="summary"
            )
        raw_blocks = tuple(
            block.to_record() for block in assembler.blocks()
        )
        blocks = tuple(
            block for block in raw_blocks if block.get("type") == "text"
        )
        if not blocks:
            raise CompactionError("summarizer produced no text", code="summary")
        usage = assembler.usage
        return SummaryOutput(
            blocks=blocks,
            provider=provider,
            model=model,
            max_tokens=max_tokens,
            usage=usage.to_record() if usage is not None else None,
            raw_output=raw_blocks,
            llm_stream_call=True,
        )


__all__ = ["INSTRUCTION", "LlmSummarizer"]
