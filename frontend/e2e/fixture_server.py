from __future__ import annotations

import os
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Iterator

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

import uvicorn

from bookfriend.harness.domain import DomainPack
from bookfriend.harness.llm import (
    BlockStart,
    Error,
    FinishChunk,
    GenerateOptions,
    LlmAdapter,
    LlmFailure,
    LlmProviderInfo,
    LlmResolvedModelInfo,
    LlmRuntime,
    RetryPolicy,
    Route,
    RoutePlan,
    Stop,
    TextDelta,
    TokenUsage,
    ToolCallDelta,
    ToolCalls,
    UsageChunk,
)
from bookfriend.harness.llm import TextBlock
from bookfriend.harness.tools import (
    GenericCallView,
    GenericResultView,
    ToolDefinition,
    ToolOutput,
)
from bookfriend.local.config import LocalSettings, ModelEndpoint
from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.server import create_app

PROVIDER = "fixture"
MODEL = "fixture-markdown"


def _markdown_reply(user_text: str) -> str:
    excerpt = " ".join(user_text.split())[:80]
    return f"""## 已收到

你刚才说的是：`{excerpt}`。

这是一段**本地工作台示例回复**，用于展示流式渲染、Markdown、代码块与工具调用界面。

- 支持 GFM 列表、表格与引用
- 代码块带语言标签和复制按钮
- 工具调用需要人工审批

```python
def greet(name: str) -> str:
    return f"你好，{{name}}"

print(greet("Local Harness"))
```

| 能力 | 状态 |
| --- | --- |
| Markdown | 已渲染 |
| 工具审批 | 可测试 |

> 以上内容由本地示例模型生成，仅用于界面验收。
"""


def _usage(prompt: int = 42, completion: int = 24) -> TokenUsage:
    return TokenUsage(input_tokens=prompt, output_tokens=completion)


def _text_script(text: str) -> Iterator[object]:
    yield BlockStart(index=0, block_type="text")
    midpoint = max(1, len(text) // 3)
    yield TextDelta(index=0, text=text[:midpoint])
    time.sleep(0.04)
    yield TextDelta(index=0, text=text[midpoint : midpoint * 2])
    time.sleep(0.04)
    yield TextDelta(index=0, text=text[midpoint * 2 :])
    yield UsageChunk(_usage())
    yield FinishChunk(Stop())


class FixtureAdapter(LlmAdapter):
    def provider_info(self, provider: str) -> LlmProviderInfo:
        return LlmProviderInfo(id=provider, name="Fixture")

    def resolve_model(self, provider: str, model: str, cancel=None):
        return LlmResolvedModelInfo(
            provider=provider,
            id=model,
            name=model,
            context_window=128_000,
            default_max_tokens=4096,
        )

    def provider_retry_policy(self, provider: str) -> RetryPolicy:
        return RetryPolicy(max_retries=0, timeout_max_retries=0)

    def _last_text(self, options: GenerateOptions) -> tuple[str, bool, bool]:
        messages = list(options.messages)
        if not messages:
            return "", False, False
        last = messages[-1]
        role = getattr(last, "role", "")
        if role == "tool":
            return "", True, bool(getattr(last, "is_error", False))
        for message in reversed(messages):
            if getattr(message, "role", "") != "user":
                continue
            parts = [
                str(getattr(block, "text", ""))
                for block in getattr(message, "content", ())
                if getattr(block, "text", "")
            ]
            return "\n".join(parts), False, False
        return "", False, False

    def stream(self, options: GenerateOptions) -> Iterator[object]:
        text, after_tool, tool_error = self._last_text(options)
        if after_tool:
            yield from _text_script("已拒绝保存。" if tool_error else "已保存。")
            return
        lowered = text.lower()
        if "错误" in text or "error" in lowered:
            yield FinishChunk(Error(LlmFailure(message="fixture 模拟服务错误", code="SERVER")))
            return
        if "慢" in text or "slow" in lowered:
            yield BlockStart(index=0, block_type="text")
            yield TextDelta(index=0, text="正在慢慢起草一段回复，等待用户停止")
            if options.cancel is not None:
                options.cancel.wait(15.0)
            return
        if "保存" in text or "笔记" in text or "tool" in lowered:
            call_id = f"call-{uuid.uuid4().hex[:10]}"
            yield BlockStart(index=0, block_type="tool-call")
            yield ToolCallDelta(
                index=0,
                id=call_id,
                name="save_note",
                arguments_delta='{"text":"E2E 笔记"}',
            )
            yield FinishChunk(ToolCalls())
            return
        yield from _text_script(_markdown_reply(text))


def _save_note_tool() -> ToolDefinition:
    def execute(args, _context):
        return {"text": str(args.get("text", ""))}

    def render(_args, value):
        return (TextBlock(f"saved: {value['text']}"),)

    def present_call(args):
        return GenericCallView(title="保存笔记", kind="edit", raw_input=args)

    def present_result(_args, value):
        return GenericResultView(
            title="已保存",
            content=(TextBlock(f"saved: {value['text']}"),),
        )

    return ToolDefinition(
        name="save_note",
        description="保存一条本地笔记（E2E fixture）。",
        parameters={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        },
        output=ToolOutput(
            schema={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
                "additionalProperties": False,
            },
            render=render,
            presentation_meta=lambda _args, _value: {"fixture": True},
        ),
        execute=execute,
        read_only=False,
        idempotent=True,
        present_call=present_call,
        present_result=present_result,
    )


def build_runtime(data_dir: Path) -> LocalRuntime:
    settings = LocalSettings(
        data_dir=data_dir,
        compact_enabled=False,
        jobs_enabled=False,
        subagents_enabled=False,
        primary=ModelEndpoint(
            provider=PROVIDER,
            model=MODEL,
            base_url="http://127.0.0.1:9/v1",
            api_key="fixture-key",
            context_window=128_000,
            max_output_tokens=4096,
            max_retries=0,
            timeout_max_retries=0,
        ),
    )
    adapter = FixtureAdapter()
    llm = LlmRuntime()
    llm.register_adapter([PROVIDER], adapter)
    return LocalRuntime(
        settings,
        llm=llm,
        route_plan=RoutePlan(routes=(Route(PROVIDER, MODEL),)),
        domains=(DomainPack(id="fixture-notes", tools=(_save_note_tool(),)),),
    )


def main() -> None:
    port = int(os.environ.get("E2E_PORT", "8123"))
    data_dir = Path(
        os.environ.get("E2E_DATA_DIR")
        or tempfile.mkdtemp(prefix="bookfriend-e2e-")
    )
    runtime = build_runtime(data_dir)
    app = create_app(runtime)
    try:
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    finally:
        runtime.close()


if __name__ == "__main__":
    main()
