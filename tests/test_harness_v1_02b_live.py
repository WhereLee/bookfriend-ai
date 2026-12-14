from __future__ import annotations

import json
import os

import pytest

from bookfriend.harness.llm import (
    AssistantMessage,
    BlockAssembler,
    FinishChunk,
    GenerateOptions,
    ModelMessageSource,
    ReasoningBlock,
    Stop,
    TextBlock,
    ToolCallBlock,
    ToolCalls,
    ToolResultMessage,
    ToolSchema,
    UserMessage,
)
from bookfriend.harness.llm.adapters import (
    AnthropicMessagesAdapter,
    AnthropicMessagesConfig,
)
from bookfriend.harness.llm.config import LlmModelConfig
from bookfriend.harness.llm.types import ReasoningEffort

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_LIVE_LLM") != "1",
    reason="set RUN_LIVE_LLM=1 to run real provider smoke tests",
)

ROUTES = (
    (
        "deepseek-messages",
        "deepseek-flash",
        "DEEPSEEK_MESSAGES_BASE_URL",
        "https://api.deepseek.com/anthropic",
        "DEEPSEEK_API_KEY",
        True,
    ),
    (
        "mimo-messages",
        "mimo-v2.6-flash",
        "MIMO_MESSAGES_BASE_URL",
        "https://api.xiaomimimo.com/anthropic",
        "MIMO_API_KEY",
        False,
    ),
)

EFFORTS = tuple(
    ReasoningEffort(effort, effort.title()) for effort in ("off", "low", "high", "max")
)


def _load_env() -> None:
    from novel_harness.config import load_env

    load_env()


def _adapter(
    provider: str,
    model: str,
    base_env: str,
    default_base: str,
    key_env: str,
    effort: bool,
) -> AnthropicMessagesAdapter:
    _load_env()
    api_key = os.environ.get(key_env, "")
    if not api_key:
        pytest.skip(f"{key_env} is not configured")
    config = AnthropicMessagesConfig(
        provider=provider,
        display_name=provider,
        messages_base_url=os.environ.get(base_env, default_base),
        api_key=api_key,
        max_output_tokens=256,
        supports_output_effort=effort,
        models=(
            LlmModelConfig(
                model,
                model,
                reasoning_efforts=EFFORTS,
            ),
        ),
    )
    return AnthropicMessagesAdapter(config)


def _options(
    provider: str,
    model: str,
    prompt: str,
    *,
    tools: tuple[ToolSchema, ...] = (),
    messages=None,
) -> GenerateOptions:
    return GenerateOptions(
        provider=provider,
        model=model,
        messages=messages
        or (UserMessage((TextBlock(prompt),)),),
        max_tokens=128,
        reasoning_effort="high",
        tools=tools or None,
        temperature=0.0,
    )


def _run(adapter: AnthropicMessagesAdapter, options: GenerateOptions):
    assembler = BlockAssembler()
    finish = None
    for chunk in adapter.stream(options):
        if isinstance(chunk, FinishChunk):
            finish = chunk
            break
        assembler.push(chunk)
    return assembler, finish


def _text(blocks) -> str:
    return "".join(block.text for block in blocks if isinstance(block, TextBlock))


@pytest.mark.parametrize(
    ("provider", "model", "base_env", "default_base", "key_env", "effort"),
    ROUTES,
)
def test_live_messages_text_thinking_and_usage(
    provider: str,
    model: str,
    base_env: str,
    default_base: str,
    key_env: str,
    effort: bool,
) -> None:
    adapter = _adapter(provider, model, base_env, default_base, key_env, effort)
    assembler, finish = _run(
        adapter,
        _options(
            provider,
            model,
            "Think briefly, then reply exactly ok.",
        ),
    )
    assert finish is not None
    assert finish.reason == Stop()
    assert any(isinstance(block, ReasoningBlock) for block in assembler.blocks())
    assert "ok" in _text(assembler.blocks()).lower()
    usage = assembler.usage
    assert usage is not None
    assert usage.input_tokens > 0
    assert usage.output_tokens > 0
    assert usage.total_tokens is not None
    assert usage.total_tokens >= usage.input_tokens + usage.output_tokens


@pytest.mark.parametrize(
    ("provider", "model", "base_env", "default_base", "key_env", "effort"),
    ROUTES,
)
def test_live_messages_tool_call_and_replay(
    provider: str,
    model: str,
    base_env: str,
    default_base: str,
    key_env: str,
    effort: bool,
) -> None:
    adapter = _adapter(provider, model, base_env, default_base, key_env, effort)
    tools = (
        ToolSchema(
            "echo",
            "Echo text back.",
            {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
        ),
    )
    prompt = "Call the echo tool with text ok."
    first_assembler, first_finish = _run(
        adapter,
        _options(provider, model, prompt, tools=tools),
    )
    assert first_finish is not None
    assert first_finish.reason == ToolCalls()
    assert first_finish.replay_state is not None
    assert any(isinstance(block, ReasoningBlock) for block in first_assembler.blocks())
    calls = [
        block
        for block in first_assembler.blocks()
        if isinstance(block, ToolCallBlock)
    ]
    assert calls
    arguments = json.loads(calls[0].arguments)
    assert isinstance(arguments, dict)
    assert calls[0].name == "echo"
    assert isinstance(arguments.get("text"), str)

    assistant = AssistantMessage(
        content=first_assembler.blocks(),
        source=ModelMessageSource(
            provider,
            model,
            replay_state=first_finish.replay_state.to_record(),
        ),
    )
    second_assembler, second_finish = _run(
        adapter,
        _options(
            provider,
            model,
            prompt,
            tools=tools,
            messages=(
                UserMessage((TextBlock(prompt),)),
                assistant,
                ToolResultMessage(calls[0].id, (TextBlock("ok"),)),
                UserMessage((TextBlock("Now reply exactly done."),)),
            ),
        ),
    )
    assert second_finish is not None
    assert second_finish.reason == Stop()
    assert _text(second_assembler.blocks()).strip()
