
from __future__ import annotations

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
    "the work. Preserve user goals, decisions, unresolved questions, file "
    "paths, tool outcomes, and exact identifiers needed for continuity. "
    "Return plain text only; do not call tools."
)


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
            role = message.get("role")
            blocks = message.get("content")
            content = tuple(
                TextBlock(text=str(block.get("text") or ""))
                for block in blocks or ()
                if isinstance(block, dict) and block.get("type") == "text"
            )
            if not content:
                continue
            if role == "system":
                messages.append(SystemMessage(content=content))
            elif role in {"user", "developer", "assistant"}:
                messages.append(UserMessage(content=content))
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
