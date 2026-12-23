from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from bookfriend.harness.llm import (
    BlockEnd,
    BlockStart,
    FinishChunk,
    TextBlock,
    TextDelta,
    TokenUsage,
    ToolCallBlock,
    ToolCallDelta,
    ToolCalls,
    UsageChunk,
)
from bookfriend.harness.session import JsonlSessionPersistence, SessionHeader
from bookfriend.local.server import create_app
from bookfriend.novel_app.domain import NOVEL_BASE_GUIDANCE, NOVEL_READING_GUIDANCE
from bookfriend.novel_app.policy import (
    NOVEL_HIDDEN_TOOL_NAMES,
    NOVEL_TOOL_NAMES,
)
from support.local import assistant_texts, make_novel_runtime, wait_view
from support.scripted import text_script

BASE = "http://127.0.0.1:8000"
SAMPLE_BOOK = "第一回 初遇\n郭靖在草原长大。\n第二回 重逢\n郭靖遇见黄蓉。\n"


def _script_with_tool(text: str, call_id: str, name: str, arguments: str):
    return [
        BlockStart(index=0, block_type="text"),
        TextDelta(index=0, text=text),
        BlockEnd(index=0, block=TextBlock(text=text)),
        BlockStart(index=1, block_type="tool-call"),
        ToolCallDelta(
            index=1,
            id=call_id,
            name=name,
            arguments_delta=arguments,
        ),
        BlockEnd(
            index=1,
            block=ToolCallBlock(id=call_id, name=name, arguments=arguments),
        ),
        UsageChunk(TokenUsage(input_tokens=1, output_tokens=1)),
        FinishChunk(ToolCalls()),
    ]


def _prompt_text(options) -> str:
    parts = [options.system or ""]
    for message in options.messages:
        for block in getattr(message, "content", ()):
            text = getattr(block, "text", None)
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts)


def test_novel_base_guidance_uses_structured_citation_links() -> None:
    assert "[显示文本](cite:章序号:行号)" in NOVEL_BASE_GUIDANCE
    assert "cite:章序号:起始行-结束行" in NOVEL_BASE_GUIDANCE
    assert "正文中不要直接写" in NOVEL_BASE_GUIDANCE
    assert NOVEL_READING_GUIDANCE


def test_session_api_has_no_mode_and_strips_legacy_mode_metadata(tmp_path: Path) -> None:
    runtime, _adapter, feature = make_novel_runtime(tmp_path, [])
    library = feature.session_policy.library
    book = library.import_upload(SAMPLE_BOOK.encode("utf-8"), "sample.txt", title="测试小说")["book"]
    try:
        with TestClient(
            create_app(runtime, features=(feature,)), base_url=BASE
        ) as client:
            default = client.post(
                "/api/sessions",
                json={"title": "default", "metadata": {"bookId": book["id"]}},
            )
            assert default.status_code == 201
            default_body = default.json()
            assert default_body["bookId"] == book["id"]
            assert "mode" not in default_body

            legacy_top = client.post(
                "/api/sessions",
                json={"title": "legacy-top", "mode": "research"},
            )
            assert legacy_top.status_code == 201
            assert "mode" not in legacy_top.json()
            assert "mode" not in runtime._states[legacy_top.json()["id"]].handle.session.header.metadata

            meta = client.post(
                "/api/sessions",
                json={
                    "title": "meta",
                    "metadata": {
                        "bookId": book["id"],
                        "mode": "research",
                        "tag": "keep",
                    },
                },
            )
            assert meta.status_code == 201
            meta_body = meta.json()
            assert meta_body["bookId"] == book["id"]
            assert "mode" not in meta_body
            stored = runtime._states[meta_body["id"]].handle.session.header.metadata
            assert stored["tag"] == "keep" and "mode" not in stored

            listed = client.get("/api/sessions").json()["sessions"]
            assert listed
            assert all("mode" not in item for item in listed)
            view = client.get(f"/api/sessions/{default_body['id']}").json()
            assert "mode" not in view
    finally:
        runtime.close()

    persistence = JsonlSessionPersistence(tmp_path / "sessions")
    legacy = persistence.create(
        SessionHeader(
            id="legacy-mode-session",
            created_at=1,
            metadata={"title": "legacy", "mode": "research"},
        )
    )
    legacy.close()

    reopened, _adapter, feature = make_novel_runtime(tmp_path, [])
    try:
        with TestClient(create_app(reopened, features=(feature,)), base_url=BASE) as client:
            legacy_view = client.get("/api/sessions/legacy-mode-session").json()
            assert "mode" not in legacy_view
            assert legacy_view["bookId"] is None
            listed = client.get("/api/sessions").json()["sessions"]
            assert all("mode" not in item for item in listed)
    finally:
        reopened.close()


def test_prompt_and_tool_surface_hide_subagent_and_job_tools_but_runtime_keeps_capability(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    persistence = JsonlSessionPersistence(data_dir / "sessions")
    handle = persistence.create(
        SessionHeader(
            id="legacy-mode-prompt",
            created_at=1,
            metadata={"title": "legacy", "mode": "research"},
        )
    )
    handle.close()

    runtime, adapter, feature = make_novel_runtime(
        data_dir,
        [
            text_script("regular answer"),
            text_script("legacy metadata answer"),
            text_script("old session answer"),
        ],
        jobs_enabled=True,
        subagents_enabled=True,
    )
    library = feature.session_policy.library
    book = library.import_upload(SAMPLE_BOOK.encode("utf-8"), "sample.txt", title="测试小说")["book"]
    assert runtime.tools.get("subagent") is not None
    assert runtime.tools.get("job_list") is not None
    try:
        regular_id = runtime.create_session(metadata={"bookId": book["id"]})["id"]
        runtime.submit(regular_id, "regular question")
        wait_view(
            runtime,
            regular_id,
            lambda item: item["status"] == "idle"
            and "regular answer" in assistant_texts(item),
        )

        legacy_meta_id = runtime.create_session(
            metadata={"bookId": book["id"], "mode": "research"}
        )["id"]
        runtime.submit(legacy_meta_id, "legacy metadata question")
        wait_view(
            runtime,
            legacy_meta_id,
            lambda item: item["status"] == "idle"
            and "legacy metadata answer" in assistant_texts(item),
        )

        old_id = runtime.get_session("legacy-mode-prompt")["id"]
        runtime.submit(old_id, "old session question")
        wait_view(
            runtime,
            old_id,
            lambda item: item["status"] == "idle"
            and "old session answer" in assistant_texts(item),
        )

        regular_call, legacy_meta_call, old_call = adapter.calls
        for call in (regular_call, legacy_meta_call, old_call):
            prompt = _prompt_text(call)
            assert NOVEL_BASE_GUIDANCE in prompt
            assert NOVEL_READING_GUIDANCE in prompt
            assert "调研模式" not in prompt
            assert "subagent" not in prompt.lower()
            tools = {tool.name for tool in (call.tools or ())}
            assert tools.isdisjoint(NOVEL_HIDDEN_TOOL_NAMES)
            assert {
                "list_books",
                "list_chapters",
                "read_chapter",
                "search_text",
            } <= tools
        for session_id in (regular_id, legacy_meta_id, old_id):
            view = runtime.get_session(session_id)
            assert "mode" not in view
            tool_filter = runtime._states[session_id].agent.options.tool_filter
            assert tool_filter is not None
            assert set(tool_filter).isdisjoint(NOVEL_HIDDEN_TOOL_NAMES)
            assert set(NOVEL_TOOL_NAMES) <= set(tool_filter)
    finally:
        runtime.close()


def test_reading_flow_streams_interleaved_prose_and_direct_tools(tmp_path: Path) -> None:
    scripts = [
        _script_with_tool(
            "我先核对原文里郭靖的线索。",
            "call-search",
            "search_text",
            json.dumps({"query": "郭靖"}),
        ),
        _script_with_tool(
            "找到线索了，再读初遇这一章确认上下文。",
            "call-read",
            "read_chapter",
            json.dumps({"seq": 1}),
        ),
        text_script("综合原文看，这是边说边查后的结论。"),
    ]
    runtime, adapter, feature = make_novel_runtime(
        tmp_path / "data",
        scripts,
        jobs_enabled=False,
        subagents_enabled=True,
    )
    library = feature.session_policy.library
    book = library.import_upload(
        SAMPLE_BOOK.encode("utf-8"), "sample.txt", title="测试小说"
    )["book"]
    try:
        session_id = runtime.create_session(
            metadata={"bookId": book["id"]}
        )["id"]
        runtime.submit(session_id, "郭靖在书里是什么样的人？")
        view = wait_view(
            runtime,
            session_id,
            lambda item: item["status"] == "idle"
            and any(
                message.get("role") == "assistant"
                and any(
                    block.get("type") == "text"
                    and "边说边查后的结论" in str(block.get("text"))
                    for block in message.get("content", [])
                )
                for message in item["messages"]
            ),
            timeout=8.0,
        )
        assert "mode" not in view
        assert view["subagents"]["subagents"] == []
        events = runtime._states[session_id].handle.session.events
        assert not any(event.type == "subagent/catalog" for event in events)
        tool_names = [
            event.data.get("name")
            for event in events
            if event.type == "tool/call"
        ]
        assert tool_names == ["search_text", "read_chapter"]
        texts = [
            "\n".join(
                str(block.get("text") or "")
                for block in event.data.get("message", {}).get("content", [])
                if block.get("type") == "text"
            ).strip()
            for event in events
            if event.type == "assistant/message"
        ]
        assert "我先核对原文里郭靖的线索。" in texts
        assert "找到线索了，再读初遇这一章确认上下文。" in texts
        assert "综合原文看，这是边说边查后的结论。" in texts
        assert len(adapter.calls) == 3
    finally:
        runtime.close()
