from __future__ import annotations

import pytest

from bookfriend.harness.llm import (
    AssistantMessage,
    BlockStart,
    FinishChunk,
    GenerateOptions,
    LlmAdapter,
    LlmCallConfig,
    LlmError,
    LlmProviderInfo,
    LlmResolvedModelInfo,
    LlmRuntime,
    ModelMessageSource,
    ReasoningDelta,
    RetryPolicy,
    Stop,
    TextBlock,
    TextDelta,
    ToolCallDelta,
    UserMessage,
)
from bookfriend.harness.llm.adapter import PreparedAdapterCall
from bookfriend.harness.llm.errors import ABORTED, NO_ADAPTER
from bookfriend.harness.llm.types import ReasoningEffort, TokenUsage, UsageChunk


class FakeAdapter(LlmAdapter):
    def __init__(
        self,
        provider: str = "p",
        name: str = "Fake",
        *,
        model: LlmResolvedModelInfo | None = None,
        chunks: list[object] | None = None,
        error: BaseException | None = None,
        policy: RetryPolicy | None = None,
    ):
        self.provider = provider
        self.name = name
        self.model = model or LlmResolvedModelInfo(
            provider=provider,
            id="m",
            name="M",
        )
        self.chunks = chunks or [
            BlockStart(index=0, block_type="text"),
            TextDelta(index=0, text="ok"),
            FinishChunk(Stop()),
        ]
        self.error = error
        self.policy = policy
        self.seen: list[GenerateOptions] = []
        self.closed = False

    def provider_info(self, provider: str) -> LlmProviderInfo:
        return LlmProviderInfo(id=provider, name=self.name)

    def provider_retry_policy(self, provider: str):
        return self.policy

    def resolve_model(self, provider: str, model: str, cancel=None):
        return self.model

    def prepare_call(self, provider: str, model: str, cancel=None):
        return PreparedAdapterCall(model=self.model, stream=self.stream)

    def stream(self, options: GenerateOptions):
        self.seen.append(options)
        try:
            if self.error is not None:
                raise self.error
            yield from self.chunks
        finally:
            self.closed = True


def options(provider: str = "p", model: str = "m") -> GenerateOptions:
    return GenerateOptions(
        provider=provider,
        model=model,
        messages=(UserMessage((TextBlock("hi"),)),),
    )


def test_register_replace_and_dispose() -> None:
    runtime = LlmRuntime()
    adapter = FakeAdapter()
    handle = runtime.register_adapter(["p"], adapter)
    assert runtime.list_providers() == (LlmProviderInfo("p", "Fake"),)
    handle.replace(["p", "q"])
    assert {item.id for item in runtime.list_providers()} == {"p", "q"}
    handle.replace([])
    assert runtime.list_providers() == ()
    handle.dispose()
    assert runtime.list_providers() == ()


def test_duplicate_provider_is_rejected() -> None:
    runtime = LlmRuntime()
    runtime.register_adapter(["p"], FakeAdapter())
    with pytest.raises(LlmError):
        runtime.register_adapter(["p"], FakeAdapter("p", "Other"))
    with pytest.raises(LlmError):
        runtime.register_adapter([], FakeAdapter("q", "Other"))


def test_configure_callback_cannot_change_route() -> None:
    runtime = LlmRuntime()
    runtime.register_adapter(["p"], FakeAdapter())
    with pytest.raises(LlmError):
        runtime.prepare_call(
            LlmCallConfig("p", "m"),
            configure=lambda config, model: LlmCallConfig("other", "m"),
        )


def test_prepare_call_materializes_defaults_and_validates_effort() -> None:
    model = LlmResolvedModelInfo(
        provider="p",
        id="m",
        name="M",
        default_max_tokens=99,
        reasoning_efforts=(ReasoningEffort("low", "Low"),),
        default_reasoning_effort="low",
    )
    runtime = LlmRuntime()
    runtime.register_adapter(["p"], FakeAdapter(model=model))
    prepared = runtime.prepare_call(LlmCallConfig("p", "m"))
    assert prepared.config.max_tokens == 99
    assert prepared.config.reasoning_effort == "low"
    assert prepared.adapter_defaults.max_tokens
    assert prepared.adapter_defaults.reasoning_effort
    with pytest.raises(LlmError):
        runtime.prepare_call(LlmCallConfig("p", "m", reasoning_effort="high"))


def test_prepared_call_dispatches_once_and_checks_config() -> None:
    runtime = LlmRuntime()
    runtime.register_adapter(["p"], FakeAdapter())
    prepared = runtime.prepare_call(LlmCallConfig("p", "m"))
    stream = prepared.stream(
        GenerateOptions(
            provider="p",
            model="m",
            messages=(UserMessage((TextBlock("hi"),)),),
            max_tokens=prepared.config.max_tokens,
        )
    )
    assert [type(item).__name__ for item in stream] == [
        "BlockStart",
        "TextDelta",
        "FinishChunk",
    ]
    with pytest.raises(LlmError):
        prepared.stream(options())

    second = runtime.prepare_call(LlmCallConfig("p", "m"))
    with pytest.raises(LlmError):
        second.stream(
            GenerateOptions(
                provider="p",
                model="m",
                messages=(UserMessage((TextBlock("hi"),)),),
                max_tokens=7,
            )
        )


def test_missing_adapter_is_terminal_finish() -> None:
    runtime = LlmRuntime()
    chunks = list(runtime.stream(options("missing")))
    assert len(chunks) == 1
    finish = chunks[0]
    assert isinstance(finish, FinishChunk)
    assert finish.reason.kind == "error"
    assert finish.reason.failure.code == NO_ADAPTER


def test_adapter_throw_is_normalized() -> None:
    runtime = LlmRuntime()
    runtime.register_adapter(["p"], FakeAdapter(error=RuntimeError("boom")))
    finish = list(runtime.stream(options()))[-1]
    assert isinstance(finish, FinishChunk)
    assert finish.reason.kind == "error"
    assert finish.reason.failure.code == "UNKNOWN"


def test_cancelled_adapter_throw_is_aborted() -> None:
    runtime = LlmRuntime()
    runtime.register_adapter(["p"], FakeAdapter(error=LlmError.create("x", ABORTED)))
    finish = list(runtime.stream(options()))[-1]
    assert isinstance(finish, FinishChunk)
    assert finish.reason.kind == "aborted"


def test_for_adapter_strips_foreign_replay_state() -> None:
    runtime = LlmRuntime()
    first = FakeAdapter("p1", "One")
    second = FakeAdapter("p2", "Two")
    runtime.register_adapter(["p1"], first)
    runtime.register_adapter(["p2"], second)
    message = AssistantMessage(
        content=(TextBlock("old"),),
        source=ModelMessageSource("p1", "m", replay_state={"secret": 1}),
    )
    request = GenerateOptions(
        provider="p2",
        model="m",
        messages=(message, UserMessage((TextBlock("hi"),))),
    )
    list(runtime.prepare_call(LlmCallConfig("p2", "m")).stream(request))
    assert second.seen[0].messages[0].source.replay_state is None


def test_consumer_early_close_closes_adapter_iterator() -> None:
    runtime = LlmRuntime()
    adapter = FakeAdapter()
    runtime.register_adapter(["p"], adapter)
    stream = runtime.stream(options())
    next(stream)
    stream.close()
    assert adapter.closed


def test_fake_messages_like_adapter_uses_runtime_unchanged() -> None:
    runtime = LlmRuntime()
    adapter = FakeAdapter(
        chunks=[
            BlockStart(index=0, block_type="reasoning"),
            ReasoningDelta(index=0, text="think"),
            BlockStart(index=1, block_type="tool-call"),
            ToolCallDelta(index=1, id="call-1", name="search", arguments_delta="{}"),
            UsageChunk(TokenUsage(1, 2)),
            FinishChunk(Stop()),
        ]
    )
    runtime.register_adapter(["p"], adapter)
    chunks = list(runtime.stream(options()))
    assert [type(item).__name__ for item in chunks] == [
        "BlockStart",
        "ReasoningDelta",
        "BlockStart",
        "ToolCallDelta",
        "UsageChunk",
        "FinishChunk",
    ]
