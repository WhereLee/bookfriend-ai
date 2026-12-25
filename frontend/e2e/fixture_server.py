from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Iterator

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

import uvicorn
from fastapi.responses import JSONResponse

from bookfriend.harness.domain import DomainPack
from bookfriend.harness.llm import (
    BlockEnd,
    BlockStart,
    Error,
    FinishChunk,
    GenerateOptions,
    LlmAdapter,
    LlmFailure,
    LlmProviderInfo,
    LlmResolvedModelInfo,
    LlmRuntime,
    ReasoningDelta,
    RetryPolicy,
    Route,
    RoutePlan,
    Stop,
    TextBlock,
    TextDelta,
    TokenUsage,
    ToolCallBlock,
    ToolCallDelta,
    ToolCalls,
    UsageChunk,
)
from bookfriend.harness.tools import (
    GenericCallView,
    GenericResultView,
    ToolDefinition,
    ToolOutput,
)
from bookfriend.local.config import (
    DEFAULT_SHUTDOWN_GRACE_S,
    LocalSettings,
    ModelEndpoint,
)
from bookfriend.harness.memory import InMemoryMemoryStore
from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.server import LocalServer, create_app
from bookfriend.novel_app.feature import build_novel_feature
from bookfriend.novel_app.memory.config import MemoryConfig
from bookfriend.novel_app.memory.feature import build_memory_feature
from bookfriend.novel_app.memory.runtime import MemoryRuntime

PROVIDER = "fixture"
MODEL = "fixture-markdown"
ALT_PROVIDER = "fixture-alt"
ALT_MODEL = "fixture-backup"
FAIL_FIRST_SEND = "请模拟发送失败"
ERROR_TRIGGER = "请触发运行错误"
SLOW_TRIGGER = "请慢一点"
TOOL_TRIGGER = "保存一条笔记"
TOOL_PROGRESS_TRIGGER = "请慢速查证原文"
REASONING_TRIGGER = "请展示思考过程"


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


def _usage() -> TokenUsage:
    return TokenUsage(input_tokens=42, output_tokens=24)


def _text_script(text: str) -> Iterator[object]:
    yield BlockStart(index=0, block_type="text")
    third = max(1, len(text) // 3)
    for chunk in (text[:third], text[third : third * 2], text[third * 2 :]):
        yield TextDelta(index=0, text=chunk)
        if chunk:
            time.sleep(0.03)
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
        if getattr(last, "role", "") == "tool":
            return "", True, bool(getattr(last, "is_error", False))
        last_user = ""
        for message in messages:
            if getattr(message, "role", "") != "user":
                continue
            text = "\n".join(
                str(getattr(block, "text", ""))
                for block in getattr(message, "content", ())
                if getattr(block, "text", "")
            )
            if text.lstrip().startswith("<system-reminder>"):
                continue
            last_user = text
        return last_user, False, False

    def stream(self, options: GenerateOptions) -> Iterator[object]:
        text, after_tool, tool_error = self._last_text(options)
        if after_tool:
            yield from _text_script("已拒绝保存。" if tool_error else "已保存。")
            return
        lowered = text.lower()
        if REASONING_TRIGGER in text:
            yield BlockStart(index=0, block_type="reasoning")
            yield ReasoningDelta(index=0, text="先核对书目与章节线索，再给出结论。")
            time.sleep(1.2)
            yield BlockStart(index=1, block_type="text")
            yield TextDelta(index=1, text="思考完成后的回复。")
            yield UsageChunk(_usage())
            yield FinishChunk(Stop())
            return
        if ERROR_TRIGGER in text or "error" in lowered:
            yield FinishChunk(Error(LlmFailure(message="fixture 模拟服务错误", code="SERVER")))
            return
        if SLOW_TRIGGER in text or "slow" in lowered:
            yield BlockStart(index=0, block_type="text")
            yield TextDelta(index=0, text="正在慢慢起草一段回复，等待用户停止")
            if options.cancel is not None:
                options.cancel.wait(15.0)
            return
        if TOOL_PROGRESS_TRIGGER in text:
            call_id = f"call-{uuid.uuid4().hex[:10]}"
            yield BlockStart(index=0, block_type="text")
            yield TextDelta(index=0, text="这个问题需要回到原文，我先查证")
            time.sleep(0.2)
            yield BlockStart(index=1, block_type="tool-call")
            yield ToolCallDelta(
                index=1,
                id=call_id,
                name="search_text",
                arguments_delta="",
            )
            for chunk in ('{"que', 'ry":"郭靖', '得到', '"}'):
                time.sleep(0.45)
                yield ToolCallDelta(
                    index=1,
                    id=call_id,
                    name="search_text",
                    arguments_delta=chunk,
                )
            time.sleep(0.25)
            yield BlockEnd(
                index=1,
                block=ToolCallBlock(
                    id=call_id,
                    name="search_text",
                    arguments='{"query":"郭靖得到"}',
                ),
            )
            yield FinishChunk(ToolCalls())
            return
        if TOOL_TRIGGER in text or "tool" in lowered:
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
        return GenericResultView(title="已保存", content=(TextBlock(f"saved: {value['text']}"),))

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


class FailFirstSend:
    """Reject the first scripted send once so the browser draft/retry path is exercised."""

    def __init__(self, app: object) -> None:
        self.app = app
        self.failed = False

    async def __call__(self, scope, receive, send) -> None:
        if (
            scope.get("type") == "http"
            and scope.get("method") == "POST"
            and scope.get("path", "").endswith("/messages")
        ):
            body = b""
            while True:
                message = await receive()
                body += message.get("body", b"")
                if not message.get("more_body", False):
                    break
            if not self.failed and FAIL_FIRST_SEND in body.decode("utf-8", "ignore"):
                self.failed = True
                response = JSONResponse(
                    {
                        "error": {
                            "code": "E2E_SEND_FAILED",
                            "message": "fixture 模拟发送错误",
                            "retryable": True,
                        }
                    },
                    status_code=500,
                )
                await response(scope, receive, send)
                return
            sent = False

            async def replay():
                nonlocal sent
                if sent:
                    return {"type": "http.disconnect"}
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}

            await self.app(scope, replay, send)
            return
        await self.app(scope, receive, send)


def build_feature_settings(data_dir: Path) -> LocalSettings:
    return LocalSettings(
        data_dir=data_dir,
        compact_enabled=False,
        jobs_enabled=False,
        subagents_enabled=True,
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
        fallback=ModelEndpoint(
            provider=ALT_PROVIDER,
            model=ALT_MODEL,
            base_url="http://127.0.0.1:9/v1",
            api_key="fixture-alt-key",
            context_window=128_000,
            max_output_tokens=4096,
            max_retries=0,
            timeout_max_retries=0,
        ),
    )


class _FixtureMemoryEmbedder:
    def embed(self, texts, *, timeout=None):
        return [[0.1, 0.2, 0.3, 0.4] for _ in texts]

    def rerank(self, query, documents, *, top_n=None, timeout=None):
        return [(index, 0.9 - index * 0.05) for index in range(len(documents))]


class _FixtureMemoryChat:
    def complete(self, system, user, *, max_tokens, timeout, purpose):
        return "{}"


def build_runtime(data_dir: Path) -> tuple[LocalRuntime, object, object]:
    settings = build_feature_settings(data_dir)
    feature = build_novel_feature(settings)
    memory_config = MemoryConfig(
        enabled=True,
        pg_dsn="fixture-memory",
        embedding_dim=4,
        auto_recall=True,
    )
    memory_runtime = MemoryRuntime(
        memory_config,
        store=InMemoryMemoryStore(),
        embedder=_FixtureMemoryEmbedder(),
        chat_client=_FixtureMemoryChat(),
    )
    memory_feature = build_memory_feature(
        settings, config=memory_config, runtime=memory_runtime
    )
    fixture_domain = DomainPack(id="fixture-notes", tools=(_save_note_tool(),))
    llm = LlmRuntime()
    llm.register_adapter([PROVIDER, ALT_PROVIDER], FixtureAdapter())
    runtime = LocalRuntime(
        settings,
        llm=llm,
        route_plan=RoutePlan(
            routes=(Route(PROVIDER, MODEL), Route(ALT_PROVIDER, ALT_MODEL))
        ),
        domains=(*feature.domains, *memory_feature.domains, fixture_domain),
        session_policy=feature.session_policy,
    )
    return runtime, feature, memory_feature


def main() -> None:
    port = int(os.environ.get("E2E_PORT", "8231"))
    configured = os.environ.get("E2E_DATA_DIR")
    data_dir = Path(configured) if configured else Path(tempfile.mkdtemp(prefix="bookfriend-e2e-"))
    owned = data_dir.name.startswith("bookfriend-e2e-")
    if owned:
        if configured:
            shutil.rmtree(data_dir, ignore_errors=True)
        data_dir.mkdir(parents=True, exist_ok=True)
    runtime, feature, memory_feature = build_runtime(data_dir)
    app = FailFirstSend(create_app(runtime, features=(feature, memory_feature)))
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
        timeout_graceful_shutdown=DEFAULT_SHUTDOWN_GRACE_S,
    )
    try:
        LocalServer(config).run()
    except KeyboardInterrupt:
        pass
    finally:
        runtime.close()
        if owned:
            shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
