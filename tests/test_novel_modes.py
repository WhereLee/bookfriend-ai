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
from bookfriend.novel_app.domain import (
    NOVEL_BASE_GUIDANCE,
    NOVEL_BRIEF_DELEGATION_GUIDANCE,
    NOVEL_ORCHESTRATION_GUIDANCE,
    NOVEL_REGULAR_GUIDANCE,
    NOVEL_RESEARCH_MODE_INTRO,
)
from bookfriend.novel_app.mode import (
    DEFAULT_NOVEL_MODE,
    LEGACY_NOVEL_MODE,
    NOVEL_MODE_REGULAR,
    NOVEL_MODE_RESEARCH,
    normalize_novel_mode,
    session_novel_mode,
)
from bookfriend.local.server import create_app

from support.local import assistant_texts, make_novel_runtime, wait_view
from support.scripted import text_script

BASE = "http://127.0.0.1:8000"
SAMPLE_BOOK = "第一回 初遇\n郭靖在草原长大。\n第二回 重逢\n郭靖遇见黄蓉。\n"
HIDDEN_TOOLS = {
    "subagent",
    "send_message",
    "list_agents",
    "interrupt_agent",
    "wait_agent",
    "job_output",
    "job_list",
    "job_kill",
}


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


def test_novel_base_guidance_uses_structured_citation_links() -> None:
    assert "[显示文本](cite:章序号:行号)" in NOVEL_BASE_GUIDANCE
    assert "cite:章序号:起始行-结束行" in NOVEL_BASE_GUIDANCE
    assert "正文中不要直接写" in NOVEL_BASE_GUIDANCE


def test_novel_mode_normalization_and_legacy_defaults() -> None:
    assert normalize_novel_mode(" Regular ") == NOVEL_MODE_REGULAR
    assert normalize_novel_mode("research") == NOVEL_MODE_RESEARCH
    assert normalize_novel_mode("deep") is None
    assert normalize_novel_mode(None) is None
    assert DEFAULT_NOVEL_MODE == NOVEL_MODE_REGULAR
    assert LEGACY_NOVEL_MODE == NOVEL_MODE_RESEARCH
    assert session_novel_mode(SessionHeader(id="s", created_at=0)) == LEGACY_NOVEL_MODE
    assert (
        session_novel_mode(
            SessionHeader(id="s", created_at=0, metadata={"mode": "invalid"})
        )
        == LEGACY_NOVEL_MODE
    )
    assert (
        session_novel_mode(
            SessionHeader(id="s", created_at=0, metadata={"mode": "regular"})
        )
        == NOVEL_MODE_REGULAR
    )


def test_session_api_mode_default_research_invalid_and_persistence(tmp_path: Path) -> None:
    runtime, _adapter, feature = make_novel_runtime(tmp_path, [])
    try:
        with TestClient(
            create_app(runtime, features=(feature,)), base_url=BASE
        ) as client:
            default = client.post("/api/sessions", json={"title": "default"})
            assert default.status_code == 201
            default_body = default.json()
            assert default_body["mode"] == "regular"

            research = client.post(
                "/api/sessions", json={"title": "research", "mode": "research"}
            )
            assert research.status_code == 201
            assert research.json()["mode"] == "research"

            invalid = client.post(
                "/api/sessions", json={"title": "bad", "mode": "deep"}
            )
            assert invalid.status_code == 400
            assert invalid.json()["error"]["code"] == "INVALID_REQUEST"
            assert "mode" in invalid.json()["error"]["message"]

            listed = {
                item["title"]: item["mode"]
                for item in client.get("/api/sessions").json()["sessions"]
            }
            assert listed == {"default": "regular", "research": "research"}
            assert client.get(f"/api/sessions/{default_body['id']}").json()["mode"] == "regular"
    finally:
        runtime.close()

    persistence = JsonlSessionPersistence(tmp_path / "sessions")
    legacy = persistence.create(
        SessionHeader(id="legacy-mode-session", created_at=1, metadata={"title": "legacy"})
    )
    legacy.close()

    reopened, _adapter, feature = make_novel_runtime(tmp_path, [])
    try:
        with TestClient(create_app(reopened, features=(feature,)), base_url=BASE) as client:
            listed = {
                item["title"]: item["mode"]
                for item in client.get("/api/sessions").json()["sessions"]
            }
            assert listed["default"] == "regular"
            assert listed["research"] == "research"
            assert listed["legacy"] == "research"
            legacy_view = client.get("/api/sessions/legacy-mode-session").json()
            assert legacy_view["mode"] == "research"
            assert legacy_view["bookId"] is None
    finally:
        reopened.close()


def test_prompt_and_tool_surface_follow_novel_mode(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    runtime, adapter, feature = make_novel_runtime(
        data_dir,
        [text_script("regular answer"), text_script("research answer"), text_script("legacy answer")],
        jobs_enabled=True,
        subagents_enabled=True,
    )
    library = feature.session_policy.library
    library.import_upload(SAMPLE_BOOK.encode("utf-8"), "sample.txt")
    try:
        persistence = JsonlSessionPersistence(data_dir / "sessions")
        handle = persistence.create(
            SessionHeader(
                id="legacy-prompt-session",
                created_at=1,
                metadata={"title": "legacy"},
            )
        )
        handle.close()

        regular_id = runtime.create_session(metadata={"mode": "regular"})["id"]
        runtime.submit(regular_id, "regular question")
        wait_view(
            runtime,
            regular_id,
            lambda item: item["status"] == "idle"
            and "regular answer" in assistant_texts(item),
        )

        research_id = runtime.create_session(metadata={"mode": "research"})["id"]
        runtime.submit(research_id, "research question")
        wait_view(
            runtime,
            research_id,
            lambda item: item["status"] == "idle"
            and "research answer" in assistant_texts(item),
        )

        legacy_id = runtime.get_session("legacy-prompt-session")["id"]
        runtime.submit(legacy_id, "legacy question")
        wait_view(
            runtime,
            legacy_id,
            lambda item: item["status"] == "idle"
            and "legacy answer" in assistant_texts(item),
        )

        def prompt_text(options) -> str:
            parts = [options.system or ""]
            for message in options.messages:
                for block in getattr(message, "content", ()):
                    text = getattr(block, "text", None)
                    if isinstance(text, str):
                        parts.append(text)
            return "\n".join(parts)

        regular_call, research_call, legacy_call = adapter.calls
        regular_system = prompt_text(regular_call)
        research_system = prompt_text(research_call)
        legacy_system = prompt_text(legacy_call)

        assert NOVEL_BASE_GUIDANCE in regular_system
        assert NOVEL_REGULAR_GUIDANCE in regular_system
        assert NOVEL_ORCHESTRATION_GUIDANCE not in regular_system
        assert NOVEL_BRIEF_DELEGATION_GUIDANCE not in regular_system
        assert "字以内" not in NOVEL_REGULAR_GUIDANCE

        assert NOVEL_BASE_GUIDANCE in research_system
        assert NOVEL_RESEARCH_MODE_INTRO in research_system
        assert NOVEL_ORCHESTRATION_GUIDANCE in research_system
        assert NOVEL_BRIEF_DELEGATION_GUIDANCE in research_system
        assert NOVEL_REGULAR_GUIDANCE not in research_system

        assert NOVEL_BASE_GUIDANCE in legacy_system
        assert NOVEL_ORCHESTRATION_GUIDANCE in legacy_system
        assert NOVEL_REGULAR_GUIDANCE not in legacy_system

        regular_tools = {tool.name for tool in (regular_call.tools or ())}
        research_tools = {tool.name for tool in (research_call.tools or ())}
        assert regular_tools.isdisjoint(HIDDEN_TOOLS)
        assert {
            "list_books",
            "list_chapters",
            "read_chapter",
            "search_text",
        } <= regular_tools
        assert HIDDEN_TOOLS <= research_tools
        assert runtime._states[regular_id].agent.options.tool_filter is not None
        assert runtime._states[research_id].agent.options.tool_filter is None
    finally:
        runtime.close()


def test_regular_mode_streams_interleaved_prose_and_direct_tools(tmp_path: Path) -> None:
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
            metadata={"mode": "regular", "bookId": book["id"]}
        )["id"]
        runtime.submit(session_id, "郭靖在书里是什么样的人？")
        view = wait_view(
            runtime,
            session_id,
            lambda item: item["status"] == "idle"
            and item["mode"] == "regular"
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
        assert view["mode"] == "regular"
        assert view["subagents"]["subagents"] == []
        events = runtime._states[session_id].handle.session.events
        assert not any(event.type == "subagent/catalog" for event in events)
        tool_names = [
            event.data.get("name")
            for event in events
            if event.type == "tool/call"
        ]
        assert tool_names == ["search_text", "read_chapter"]
        assistant_texts = [
            "\n".join(
                str(block.get("text") or "")
                for block in event.data.get("message", {}).get("content", [])
                if block.get("type") == "text"
            ).strip()
            for event in events
            if event.type == "assistant/message"
        ]
        assert "我先核对原文里郭靖的线索。" in assistant_texts
        assert "找到线索了，再读初遇这一章确认上下文。" in assistant_texts
        assert "综合原文看，这是边说边查后的结论。" in assistant_texts
        assert len(adapter.calls) == 3
    finally:
        runtime.close()
