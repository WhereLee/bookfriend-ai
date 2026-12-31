
from __future__ import annotations

from .errors import MALFORMED_RESPONSE, LlmError
from .types import (
    AssistantMessage,
    BlockEnd,
    BlockStart,
    ContentBlock,
    FinishChunk,
    FinishReason,
    ModelMessageSource,
    ReasoningBlock,
    ReasoningDelta,
    ReplayEnvelope,
    Stop,
    StreamChunk,
    TextBlock,
    TextDelta,
    TokenUsage,
    ToolCallBlock,
    ToolCallDelta,
    UsageChunk,
)


class _PartialBlock:
    __slots__ = ("block_type", "text", "tool_call_id", "tool_call_name", "tool_call_arguments", "block")

    def __init__(self, block_type: str):
        self.block_type = block_type
        self.text = ""
        self.tool_call_id: str | None = None
        self.tool_call_name: str | None = None
        self.tool_call_arguments = ""
        self.block: ContentBlock | None = None


class BlockAssembler:

    def __init__(self) -> None:
        self._partials: dict[int, _PartialBlock] = {}
        self._order: list[int] = []
        self._usage: TokenUsage | None = None
        self._finish: FinishReason | None = None
        self._replay_state: ReplayEnvelope | None = None
        self._request_id: str | None = None
        self._terminated = False

    def push(self, chunk: StreamChunk) -> None:
        if self._terminated:
            raise LlmError.create(
                "stream produced a chunk after its terminal finish",
                MALFORMED_RESPONSE,
            )
        if isinstance(chunk, FinishChunk):
            self._finish = chunk.reason
            self._replay_state = chunk.replay_state
            self._request_id = chunk.request_id
            self._terminated = True
            return
        if isinstance(chunk, UsageChunk):
            self._usage = chunk.usage
            return
        if isinstance(chunk, BlockStart):
            self._ensure(chunk.index, chunk.block_type)
            return
        if isinstance(chunk, TextDelta):
            partial = self._ensure(chunk.index, "text")
            if partial.block is not None:
                return
            if partial.block_type != "text":
                raise LlmError.create(
                    "text delta arrived for a non-text block",
                    MALFORMED_RESPONSE,
                )
            partial.text += chunk.text
            return
        if isinstance(chunk, ReasoningDelta):
            partial = self._ensure(chunk.index, "reasoning")
            if partial.block is not None:
                return
            if partial.block_type != "reasoning":
                raise LlmError.create(
                    "reasoning delta arrived for a non-reasoning block",
                    MALFORMED_RESPONSE,
                )
            partial.text += chunk.text
            return
        if isinstance(chunk, ToolCallDelta):
            partial = self._ensure(chunk.index, "tool-call")
            if partial.block is not None:
                return
            if partial.block_type != "tool-call":
                raise LlmError.create(
                    "tool-call delta arrived for a non-tool block",
                    MALFORMED_RESPONSE,
                )
            if chunk.id:
                partial.tool_call_id = chunk.id
            if chunk.name:
                partial.tool_call_name = chunk.name
            partial.tool_call_arguments += chunk.arguments_delta
            return
        if isinstance(chunk, BlockEnd):
            partial = self._ensure(chunk.index, chunk.block.type)
            if partial.block is not None:
                return
            partial.block = chunk.block
            return
        raise TypeError(f"unsupported stream chunk: {chunk!r}")

    def _ensure(self, index: int, block_type: str) -> _PartialBlock:
        partial = self._partials.get(index)
        if partial is None:
            partial = _PartialBlock(block_type)
            self._partials[index] = partial
            self._order.append(index)
        return partial

    def _assemble(self, partial: _PartialBlock, index: int) -> ContentBlock:
        if partial.block is not None:
            return partial.block
        if partial.block_type == "text":
            return TextBlock(text=partial.text)
        if partial.block_type == "reasoning":
            return ReasoningBlock(text=partial.text)
        if partial.block_type == "tool-call":
            return ToolCallBlock(
                id=partial.tool_call_id or f"call-{index}",
                name=partial.tool_call_name or "",
                arguments=partial.tool_call_arguments,
            )
        raise LlmError.create(
            f"cannot assemble incomplete block type {partial.block_type!r}",
            MALFORMED_RESPONSE,
        )

    def _assembled(self) -> tuple[tuple[ContentBlock, ...], ReplayEnvelope | None]:
        all_blocks = [self._assemble(self._partials[index], index) for index in self._order]
        kept = (
            [block.type != "tool-call" for block in all_blocks]
            if self.finish.kind == "max-tokens"
            else None
        )
        blocks = (
            tuple(all_blocks)
            if kept is None
            else tuple(block for block, keep in zip(all_blocks, kept) if keep)
        )
        envelope = self._replay_state
        if envelope is None or envelope.blocks is None:
            return blocks, envelope
        if len(envelope.blocks) != len(all_blocks):
            return blocks, None
        if kept is None or len(blocks) == len(all_blocks):
            return blocks, envelope
        return blocks, ReplayEnvelope(
            response=envelope.response,
            blocks=tuple(
                block for block, keep in zip(envelope.blocks, kept) if keep
            ),
        )

    def blocks(self) -> tuple[ContentBlock, ...]:
        return self._assembled()[0]

    def interrupted_blocks(self) -> tuple[ContentBlock, ...]:
        kept: list[ContentBlock] = []
        for index in self._order:
            partial = self._partials[index]
            block_type = partial.block.type if partial.block is not None else partial.block_type
            if block_type not in {"text", "reasoning"}:
                continue
            block = self._assemble(partial, index)
            if block.text.strip() != "":
                kept.append(block)
        return tuple(kept)

    @property
    def usage(self) -> TokenUsage | None:
        return self._usage

    @property
    def finish(self) -> FinishReason:
        return self._finish or Stop()

    @property
    def request_id(self) -> str | None:
        return self._request_id

    @property
    def replay_state(self) -> ReplayEnvelope | None:
        return self._assembled()[1]

    def message(self, source: ModelMessageSource) -> AssistantMessage:
        return AssistantMessage(content=self.blocks(), source=source)


__all__ = ["BlockAssembler"]
