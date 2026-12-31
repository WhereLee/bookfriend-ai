from __future__ import annotations

import dataclasses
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
from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.server import LocalServer, create_app
from bookfriend.novel_app.feature import build_novel_feature
from bookfriend.novel_app.memory.repo import MemoryPageNotFoundError, WikiPage
from bookfriend.novel_app.memory.review import ReviewReport
from bookfriend.novel_app.memory.wiki_search import WikiBrowseOutcome
from types import SimpleNamespace

PROVIDER = "fixture"
MODEL = "fixture-markdown"
ALT_PROVIDER = "fixture-alt"
ALT_MODEL = "fixture-backup"
FAIL_FIRST_SEND = "请模拟发送失败"
ERROR_TRIGGER = "请触发运行错误"
SLOW_TRIGGER = "请慢一点"
TOOL_TRIGGER = "保存一条笔记"
TOOL_PROGRESS_TRIGGER = "请慢速查证原文"
WIKI_SEARCH_TRIGGER = "请检索长期记忆"
SAVE_MEMORY_TRIGGER = "请记住我的偏好"
MEMORY_ADMIN_LIST_TRIGGER = "请看看你记得我什么"
MEMORY_ADMIN_UPDATE_TRIGGER = "请改掉那条偏好"
REASONING_TRIGGER = "请展示思考过程"
TOOL_JOBS_NOTICE_TEXT = "E2E_TOOL_JOBS_NOTICE：后台任务已完成，此通知仅供内部上下文使用。"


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



class _FakeMemoryService:
    """E2E fixture-only memory facade backed by fixed in-memory data (no PG/ONNX)."""

    def __init__(self) -> None:
        page = WikiPage(
            id="mem_fixture_001",
            scope="user",
            book_id=None,
            title="阅读偏好",
            summary="读武侠最看重人物动机自洽",
            body_markdown="读武侠最看重人物前后自洽。",
            origin="explicit",
            status="active",
            version=1,
            created_at_ms=1700000000000,
            updated_at_ms=1700000000000,
            importance=3,
            access_count=0,
            last_accessed_at_ms=None,
        )
        self.pages: dict[str, WikiPage] = {page.id: page}
        self.admin_history: dict[str, dict[int, tuple[str, str, str]]] = {
            page.id: {page.version: (page.title, page.summary, page.body_markdown)}
        }

    def _record_history(self, page: WikiPage) -> None:
        versions = self.admin_history.setdefault(page.id, {})
        versions[page.version] = (page.title, page.summary, page.body_markdown)

    def _admin_page(self, page_id: str, *, bound_book_id: str | None) -> WikiPage:
        page = self.pages.get(page_id)
        if page is None:
            raise MemoryPageNotFoundError("未找到该记忆页")
        visible = page.scope == "user" or (
            page.scope == "book" and bound_book_id is not None and page.book_id == bound_book_id
        )
        if not visible:
            raise MemoryPageNotFoundError("未找到该记忆页")
        return page

    def admin_list_pages(
        self,
        *,
        bound_book_id=None,
        scope="context",
        status="all",
        query=None,
        limit=20,
        offset=0,
    ):
        pages = [
            page
            for page in self.pages.values()
            if page.scope == "user"
            or (
                page.scope == "book"
                and bound_book_id is not None
                and page.book_id == bound_book_id
            )
        ]
        if scope == "user":
            pages = [page for page in pages if page.scope == "user"]
        elif scope == "book":
            pages = [
                page
                for page in pages
                if page.scope == "book" and page.book_id == bound_book_id
            ]
        if status != "all":
            pages = [page for page in pages if page.status == status]
        if query:
            needle = query.casefold()
            pages = [
                page
                for page in pages
                if needle
                in f"{page.title} {page.summary} {page.body_markdown}".casefold()
            ]
        pages.sort(key=lambda page: (-page.updated_at_ms, page.id))
        total = len(pages)
        return pages[offset : offset + limit], total

    def admin_read_page(self, *, bound_book_id=None, page_id):
        page = self._admin_page(page_id, bound_book_id=bound_book_id)
        return page, [], []

    def admin_update_page(
        self,
        *,
        bound_book_id=None,
        page_id,
        base_version=None,
        title=None,
        summary=None,
        body_markdown=None,
        importance=None,
        scope=None,
        book_id=None,
        reason="",
    ):
        page = self._admin_page(page_id, bound_book_id=bound_book_id)
        self._record_history(page)
        next_scope = scope if scope is not None else page.scope
        if next_scope == "user":
            next_book_id = None
        elif scope == "book":
            next_book_id = book_id if book_id is not None else bound_book_id
        else:
            next_book_id = page.book_id
        updated = dataclasses.replace(
            page,
            title=title if title is not None else page.title,
            summary=summary if summary is not None else page.summary,
            body_markdown=(
                body_markdown if body_markdown is not None else page.body_markdown
            ),
            importance=importance if importance is not None else page.importance,
            scope=next_scope,
            book_id=next_book_id,
            version=page.version + 1,
            updated_at_ms=page.updated_at_ms + 1000,
        )
        self.pages[updated.id] = updated
        self._record_history(updated)
        return updated

    def admin_merge_pages(
        self,
        *,
        bound_book_id=None,
        target_page_id,
        page_ids=(),
        versions=(),
        title,
        summary,
        body_markdown,
        importance=None,
        reason="",
    ):
        target = self._admin_page(target_page_id, bound_book_id=bound_book_id)
        self._record_history(target)
        merged_target = dataclasses.replace(
            target,
            title=title,
            summary=summary,
            body_markdown=body_markdown,
            importance=importance if importance is not None else target.importance,
            version=target.version + 1,
            updated_at_ms=target.updated_at_ms + 1000,
        )
        self.pages[merged_target.id] = merged_target
        self._record_history(merged_target)
        retired: list[WikiPage] = []
        for page_id in page_ids:
            if page_id == target_page_id:
                continue
            source = self._admin_page(page_id, bound_book_id=bound_book_id)
            self._record_history(source)
            source_retired = dataclasses.replace(
                source,
                status="retired",
                version=source.version + 1,
                updated_at_ms=source.updated_at_ms + 1000,
            )
            self.pages[source_retired.id] = source_retired
            self._record_history(source_retired)
            retired.append(source_retired)
        return merged_target, retired

    def admin_retire_page(self, *, bound_book_id=None, page_id, base_version=None, reason=""):
        page = self._admin_page(page_id, bound_book_id=bound_book_id)
        self._record_history(page)
        retired = dataclasses.replace(
            page,
            status="retired",
            version=page.version + 1,
            updated_at_ms=page.updated_at_ms + 1000,
        )
        self.pages[retired.id] = retired
        self._record_history(retired)
        return retired

    def admin_restore_page(self, *, bound_book_id=None, page_id, base_version=None, reason=""):
        page = self._admin_page(page_id, bound_book_id=bound_book_id)
        self._record_history(page)
        restored = dataclasses.replace(
            page,
            status="active",
            version=page.version + 1,
            updated_at_ms=page.updated_at_ms + 1000,
        )
        self.pages[restored.id] = restored
        self._record_history(restored)
        return restored

    def admin_revert_page(
        self,
        *,
        bound_book_id=None,
        page_id,
        base_version=None,
        target_version=None,
        reason="",
    ):
        page = self._admin_page(page_id, bound_book_id=bound_book_id)
        self._record_history(page)
        history = self.admin_history.get(page.id, {})
        snapshot = history.get(target_version)
        if snapshot is None:
            snapshot = (page.title, page.summary, page.body_markdown)
        title, summary, body_markdown = snapshot
        reverted = dataclasses.replace(
            page,
            title=title,
            summary=summary,
            body_markdown=body_markdown,
            version=page.version + 1,
            updated_at_ms=page.updated_at_ms + 1000,
        )
        self.pages[reverted.id] = reverted
        self._record_history(reverted)
        return reverted

    def search_wiki(
        self,
        *,
        current_book_id,
        scope="context",
        status="active",
        cursor=None,
        limit=5,
    ):
        del cursor
        hits = [
            {
                "pageId": "mem_fixture_001",
                "scope": "book",
                "bookId": current_book_id or "book-fixture",
                "title": "对郭靖的看法",
                "summary": "从太木转向最早想明白侠",
                "updatedAtMs": 1700000000000,
                "importance": 4,
                "status": "active",
                "version": 3,
            },
            {
                "pageId": "mem_fixture_user",
                "scope": "user",
                "bookId": None,
                "title": "阅读偏好",
                "summary": "人物动机自洽",
                "updatedAtMs": 1700000001000,
                "importance": 5,
                "status": "active",
                "version": 1,
            },
        ]
        if scope == "user":
            hits = [hit for hit in hits if hit["scope"] == "user"]
        hits = [hit for hit in hits if hit["status"] == status]
        return WikiBrowseOutcome(
            hits=hits[:limit],
            total=len(hits),
            next_cursor=None,
        )

    def explicit_save(
        self,
        *,
        scope,
        book_id,
        title,
        summary,
        body_markdown,
        target_page_id=None,
    ):
        page = WikiPage(
            id="mem_fixture_saved",
            scope=scope,
            book_id=book_id,
            title=title,
            summary=summary,
            body_markdown=body_markdown,
            origin="explicit",
            status="active",
            version=1,
            created_at_ms=1700000002000,
            updated_at_ms=1700000002000,
            importance=3,
            access_count=0,
            last_accessed_at_ms=None,
        )
        self.pages[page.id] = page
        return page, True

    def read_page(self, page_id, *, current_book_id):
        page = self.pages.get(page_id)
        if page is None:
            raise MemoryPageNotFoundError("未找到该记忆页")
        return page

    def read_page_evidence(self, page_id, *, version=None):
        return []

    def search_conversation(self, *, query, current_book_id, scope="book", limit=5):
        return SimpleNamespace(hits=[])

    def render_index(self, current_book_id, book_title=None):
        return ""

    def trigger_review(self):
        return ReviewReport(0, (), 0, 0)

    def trigger_extract(self, book_id=None):
        return None

    def status_payload(self):
        return {"enabled": True}

    def pages_payload(self, *, scope=None, status=None, limit=50, offset=0):
        return {"pages": [], "total": 0, "limit": limit, "offset": offset}

    def page_payload(self, page_id):
        raise MemoryPageNotFoundError("未找到该记忆页")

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

    def _last_user_text(self, options: GenerateOptions) -> str:
        last_user = ""
        for message in options.messages:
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
        return last_user

    def _last_text(self, options: GenerateOptions) -> tuple[str, bool, bool]:
        messages = list(options.messages)
        if not messages:
            return "", False, False
        last = messages[-1]
        if getattr(last, "role", "") == "tool":
            return "", True, bool(getattr(last, "is_error", False))
        return self._last_user_text(options), False, False

    def stream(self, options: GenerateOptions) -> Iterator[object]:
        text, after_tool, tool_error = self._last_text(options)
        if after_tool:
            user_text = self._last_user_text(options)
            if WIKI_SEARCH_TRIGGER in user_text:
                yield from _text_script("已检索长期记忆。")
            elif SAVE_MEMORY_TRIGGER in user_text:
                yield from _text_script("已记住。")
            elif MEMORY_ADMIN_LIST_TRIGGER in user_text:
                yield from _text_script("这是我现在记得的内容。")
            elif MEMORY_ADMIN_UPDATE_TRIGGER in user_text:
                yield from _text_script("已更新那条记忆。")
            else:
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
        if MEMORY_ADMIN_LIST_TRIGGER in text:
            call_id = f"call-{uuid.uuid4().hex[:10]}"
            yield BlockStart(index=0, block_type="tool-call")
            yield ToolCallDelta(
                index=0,
                id=call_id,
                name="list_memory_pages",
                arguments_delta="{}",
            )
            yield FinishChunk(ToolCalls())
            return
        if MEMORY_ADMIN_UPDATE_TRIGGER in text:
            call_id = f"call-{uuid.uuid4().hex[:10]}"
            payload = (
                '{"page_id":"mem_fixture_001","base_version":1,'
                '"title":"阅读偏好（修订）",'
                '"summary":"读武侠最看重人物动机前后自洽",'
                '"reason":"读者说这条记偏了"}'
            )
            yield BlockStart(index=0, block_type="tool-call")
            chunk_size = 24
            chunks = [
                payload[start : start + chunk_size]
                for start in range(0, len(payload), chunk_size)
            ]
            for chunk in chunks:
                time.sleep(0.12)
                yield ToolCallDelta(
                    index=0,
                    id=call_id,
                    name="update_memory_page",
                    arguments_delta=chunk,
                )
            yield BlockEnd(
                index=0,
                block=ToolCallBlock(
                    id=call_id,
                    name="update_memory_page",
                    arguments=payload,
                ),
            )
            yield FinishChunk(ToolCalls())
            return
        if WIKI_SEARCH_TRIGGER in text:
            call_id = f"call-{uuid.uuid4().hex[:10]}"
            yield BlockStart(index=0, block_type="tool-call")
            for chunk in (
                '{"scop',
                'e":"context","status":"active"',
                ',"limit":5}',
            ):
                time.sleep(0.35)
                yield ToolCallDelta(
                    index=0,
                    id=call_id,
                    name="search_wiki",
                    arguments_delta=chunk,
                )
            yield BlockEnd(
                index=0,
                block=ToolCallBlock(
                    id=call_id,
                    name="search_wiki",
                    arguments='{"scope":"context","status":"active","limit":5}',
                ),
            )
            yield FinishChunk(ToolCalls())
            return
        if SAVE_MEMORY_TRIGGER in text:
            call_id = f"call-{uuid.uuid4().hex[:10]}"
            yield BlockStart(index=0, block_type="tool-call")
            yield ToolCallDelta(
                index=0,
                id=call_id,
                name="save_memory",
                arguments_delta='{"content":"我读武侠最看重人物动机自洽","scope":"user","title":"读武侠偏好"}',
            )
            yield FinishChunk(ToolCalls())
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
        cloud_base_url=os.environ.get("E2E_CLOUD_BASE_URL", ""),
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


def build_runtime(data_dir: Path) -> tuple[LocalRuntime, object]:
    settings = build_feature_settings(data_dir)
    feature = build_novel_feature(settings)
    memory_box = getattr(getattr(feature, "lifecycle", None), "_box", None)
    if memory_box is not None:
        memory_box.settings = dataclasses.replace(memory_box.settings, enabled=True)
        memory_box.service = _FakeMemoryService()
        memory_box.lifecycle_attached = True
        feature = dataclasses.replace(feature, lifecycle=None)
    fixture_domain = DomainPack(id="fixture-notes", tools=(_save_note_tool(),))
    llm = LlmRuntime()
    llm.register_adapter([PROVIDER, ALT_PROVIDER], FixtureAdapter())
    runtime = LocalRuntime(
        settings,
        llm=llm,
        route_plan=RoutePlan(
            routes=(Route(PROVIDER, MODEL), Route(ALT_PROVIDER, ALT_MODEL))
        ),
        domains=(*feature.domains, fixture_domain),
        session_policy=feature.session_policy,
    )
    return runtime, feature


def install_test_hooks(app: object, runtime: LocalRuntime) -> None:
    """E2E-only hooks: append real protocol events without touching product code."""

    @app.post("/__e2e/sessions/{session_id}/tool-jobs-notice")  # type: ignore[attr-defined]
    def inject_tool_jobs_notice(session_id: str) -> dict[str, object]:
        message = {
            "id": f"e2e-tool-jobs-{uuid.uuid4().hex}",
            "role": "user",
            "content": [{"type": "text", "text": TOOL_JOBS_NOTICE_TEXT}],
            "source": {
                "kind": "tool-jobs",
                "form": "notice",
                "summary": "E2E 后台任务完成通知",
            },
        }
        with runtime._registry.lease(session_id) as slot:
            event = slot.handle.session.append("user/message", message)
        return {"appended": True, "seq": event.seq, "text": TOOL_JOBS_NOTICE_TEXT}


def install_cloud_hooks(app: object, stub: object) -> None:
    """E2E-only hook: approve the pending device code on the loopback gateway stub."""

    @app.post("/__e2e/cloud/approve")  # type: ignore[attr-defined]
    def approve_cloud_device() -> dict[str, object]:
        stub.approve_device()  # type: ignore[attr-defined]
        return {"approved": True}

    @app.post("/__e2e/cloud/pay-order/{order_no}")  # type: ignore[attr-defined]
    def pay_cloud_order(order_no: str) -> dict[str, object]:
        stub.pay_order(order_no)  # type: ignore[attr-defined]
        return {"paid": True}


def main() -> None:
    port = int(os.environ.get("E2E_PORT", "8231"))
    configured = os.environ.get("E2E_DATA_DIR")
    data_dir = Path(configured) if configured else Path(tempfile.mkdtemp(prefix="bookfriend-e2e-"))
    owned = data_dir.name.startswith("bookfriend-e2e-")
    if owned:
        if configured:
            shutil.rmtree(data_dir, ignore_errors=True)
        data_dir.mkdir(parents=True, exist_ok=True)
    cloud_stub = None
    if os.environ.get("E2E_CLOUD") == "1":
        if str(ROOT / "tests") not in sys.path:
            sys.path.insert(0, str(ROOT / "tests"))
        from support.cloud_stub import CloudGatewayStub

        cloud_stub = CloudGatewayStub()
        os.environ["E2E_CLOUD_BASE_URL"] = cloud_stub.base_url
    runtime, feature = build_runtime(data_dir)
    app = FailFirstSend(create_app(runtime, features=(feature,)))
    install_test_hooks(app.app, runtime)
    if cloud_stub is not None:
        install_cloud_hooks(app.app, cloud_stub)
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
        if cloud_stub is not None:
            cloud_stub.close()
        if owned:
            shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
