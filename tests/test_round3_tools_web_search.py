from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

from bookfriend.domains.novel.pack import (
    NOVEL_TOOL_SPECS,
    book_tool_schemas,
    build_novel_pack,
    web_search_enabled,
)
from bookfriend.domains.web import WebSearcher
from bookfriend.harness.llm.cancel import CancelToken
from bookfriend.harness.llm.types import ToolCallBlock
from bookfriend.harness.tools import (
    TOOL_ABORTED,
    TOOL_DENIED,
    TOOL_TIMEOUT,
    ToolInputError,
    ToolPipeline,
    ToolRuntimeError,
    execute_tool_batch,
)
from bookfriend.tools import BookTools

from quota_helpers import make_runtime


class StubBook:
    title = "测试书"

    def describe(self, *, start: int = 1, limit: int = 80):
        return {
            "book": self.title,
            "chapters": [],
            "total_chapters": 0,
            "start": start,
            "returned": 0,
            "truncated": False,
        }

    def search(self, pattern: str, max_hits: int = 60, chapter=None):
        return {
            "pattern": pattern,
            "total": 0,
            "hits": [],
            "truncated": False,
            "order": "relevance",
        }

    def read(self, seq: int, **kwargs):
        return {
            "chapter": seq,
            "title": "开端",
            "start": 1,
            "end": 1,
            "requested_end": None,
            "total_lines": 1,
            "truncated": False,
            "text": "",
        }

    def stats(self, pattern: str):
        return {"pattern": pattern, "total": 0, "by_chapter": []}


class StubUsage:
    def __init__(self) -> None:
        self.web_calls = 0
        self.calls: list[object] = []

    def add(self, item) -> None:
        self.calls.append(item)


class StubWeb:
    def __init__(self, result: dict | None = None) -> None:
        self.queries: list[str] = []
        self.calls: list[dict] = []
        self.result = result or {
            "query": "",
            "brief": "brief",
            "sources": [],
            "web_usage": {},
        }

    def search(self, query: str, **kwargs):
        self.queries.append(query)
        self.calls.append(dict(kwargs))
        return {**self.result, "query": query}


class FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._offset = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, *args) -> bytes:
        if args:
            chunk = self._payload[self._offset : self._offset + args[0]]
        else:
            chunk = self._payload[self._offset :]
        self._offset += len(chunk)
        return chunk

    def close(self) -> None:
        return None


def provider(name: str = "mimo", timeout: float = 5.0) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        base_url="https://example.test/v1",
        api_key="test-key",
        timeout=timeout,
        stream_timeout=None,
        max_output_tokens=128,
    )


def stub_host(web=None, usage=None):
    return SimpleNamespace(
        book=StubBook(),
        web=web or StubWeb(),
        usage=usage or StubUsage(),
        memory=None,
        book_map=None,
        knowledge=None,
        research_runner=None,
        profile_update=None,
        search_max_hits=24,
        search_hit_cap=200,
        read_max_lines=1000,
        read_max_chars=60000,
    )


def web_tool(tools: BookTools):
    return tools.tool_registry.get("web_search")


def context(events=None, timeout_s=None):
    agent = None
    if events is not None:
        agent = SimpleNamespace(session=SimpleNamespace(events=events))
    return SimpleNamespace(
        call_id="call-1",
        tool_name="web_search",
        arguments={},
        cancel=CancelToken(),
        agent=agent,
        timeout_s=timeout_s,
    )


def test_web_search_defaults_off_and_enables_with_timeout_and_limits(monkeypatch) -> None:
    monkeypatch.delenv("BOOKFRIEND_ENABLE_WEB_SEARCH", raising=False)
    assert web_search_enabled() is False
    assert "web_search" in [spec.name for spec in NOVEL_TOOL_SPECS]
    assert "web_search" not in [
        tool.name for tool in build_novel_pack(stub_host()).tools
    ]
    assert "web_search" not in [
        spec["function"]["name"] for spec in book_tool_schemas()
    ]
    offline = BookTools(StubBook(), StubWeb(), StubUsage())
    assert web_tool(offline) is None
    assert "error" in offline.execute("web_search", {"query": "x"})

    monkeypatch.setenv("BOOKFRIEND_ENABLE_WEB_SEARCH", "maybe-invalid")
    assert web_search_enabled() is False

    monkeypatch.setenv("BOOKFRIEND_ENABLE_WEB_SEARCH", "on")
    assert web_search_enabled() is True
    host = stub_host()
    pack = build_novel_pack(host)
    names = [tool.name for tool in pack.tools]
    assert "web_search" in names
    definition = next(tool for tool in pack.tools if tool.name == "web_search")
    assert definition.timeout_s == 90.0
    assert "web_search" in [spec["function"]["name"] for spec in book_tool_schemas()]

    web = StubWeb(
        {
            "query": "",
            "brief": "x" * 6001,
            "sources": [{"url": f"https://e.test/{i}"} for i in range(20)],
            "web_usage": {},
        }
    )
    tools = BookTools(StubBook(), web, StubUsage())
    tool = web_tool(tools)
    assert tool is not None
    assert tool.timeout_s == 90.0
    result = tools.execute("web_search", {"query": "  金庸   生平  "})
    assert web.queries == ["金庸 生平"]
    assert len(result["brief"]) <= 6000
    assert result["truncated"] is True
    assert len(result["sources"]) <= 8


def test_web_search_env_limits_query_output_and_normalizes(monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_ENABLE_WEB_SEARCH", "on")
    monkeypatch.setenv("BOOKFRIEND_WEB_SEARCH_MAX_QUERY_CHARS", "10")
    monkeypatch.setenv("BOOKFRIEND_WEB_SEARCH_MAX_OUTPUT_CHARS", "20")
    monkeypatch.setenv("BOOKFRIEND_WEB_SEARCH_MAX_CALLS_PER_TURN", "5")
    web = StubWeb(
        {
            "query": "",
            "brief": "y" * 50,
            "sources": [],
            "web_usage": {},
        }
    )
    tools = BookTools(StubBook(), web, StubUsage())
    tool = web_tool(tools)
    assert tool is not None
    with pytest.raises(ToolInputError):
        tool.execute({"query": "x" * 11}, context())
    with pytest.raises(ToolInputError):
        tool.execute({"query": "sk-abcdefghijklmnopqrstuvwxyz"}, context())
    with pytest.raises(ToolInputError):
        tool.execute({"query": "   "}, context())
    result = tool.execute({"query": "  a   b  "}, context())
    assert web.queries == ["a b"]
    assert result["brief"] == "y" * 19 + "…"
    assert len(result["brief"]) == 20
    assert result["truncated"] is True


def test_web_search_off_hides_from_table_and_refuses_execution(monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_ENABLE_WEB_SEARCH", "off")
    assert web_search_enabled() is False
    web = StubWeb()
    tools = BookTools(StubBook(), web, StubUsage())
    assert web_tool(tools) is None
    assert "web_search" not in [
        tool.name for tool in build_novel_pack(stub_host(web=web)).tools
    ]
    assert "web_search" not in [
        spec["function"]["name"] for spec in book_tool_schemas()
    ]
    refused = tools.execute("web_search", {"query": "x"})
    assert "error" in refused
    assert web.queries == []
    assert tools.usage.web_calls == 0

    monkeypatch.setenv("BOOKFRIEND_ENABLE_WEB_SEARCH", "on")
    stale_tools = BookTools(StubBook(), web, StubUsage())
    stale = web_tool(stale_tools)
    assert stale is not None
    monkeypatch.setenv("BOOKFRIEND_ENABLE_WEB_SEARCH", "off")
    with pytest.raises(ToolRuntimeError) as excinfo:
        stale.execute({"query": "x"}, context())
    assert excinfo.value.code == TOOL_DENIED
    assert excinfo.value.name == "WebSearchDisabledError"
    refused = stale_tools.execute("web_search", {"query": "x"})
    assert "disabled" in refused["error"]
    assert web.queries == []
    pipeline = ToolPipeline(stale_tools.tool_registry)
    batch = execute_tool_batch(
        [
            ToolCallBlock(
                "call-1",
                "web_search",
                json.dumps({"query": "x"}),
            )
        ],
        pipeline,
    )
    assert batch.results[0].error is not None
    assert batch.results[0].error.code == TOOL_DENIED
    assert web.queries == []


def test_web_search_per_turn_call_limit_and_turn_reset(monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_ENABLE_WEB_SEARCH", "on")
    web = StubWeb()
    usage = StubUsage()
    tools = BookTools(StubBook(), web, usage)
    tool = web_tool(tools)
    assert tool is not None
    events: list[SimpleNamespace] = [SimpleNamespace(type="turn/start", data={})]

    def run_once() -> None:
        events.append(SimpleNamespace(type="tool/call", data={"name": "web_search"}))
        tool.execute({"query": "q"}, context(events=events))

    run_once()
    run_once()
    events.append(SimpleNamespace(type="tool/call", data={"name": "web_search"}))
    with pytest.raises(ToolRuntimeError) as excinfo:
        tool.execute({"query": "q"}, context(events=events))
    assert excinfo.value.code == TOOL_DENIED
    assert excinfo.value.name == "WebSearchLimitError"
    assert usage.web_calls == 2

    events.append(SimpleNamespace(type="turn/start", data={}))
    events.append(SimpleNamespace(type="tool/call", data={"name": "web_search"}))
    tool.execute({"query": "q"}, context(events=events))
    assert usage.web_calls == 3


def test_web_search_call_limit_env_override(monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_ENABLE_WEB_SEARCH", "on")
    monkeypatch.setenv("BOOKFRIEND_WEB_SEARCH_MAX_CALLS_PER_TURN", "3")
    web = StubWeb()
    usage = StubUsage()
    tools = BookTools(StubBook(), web, usage)
    tool = web_tool(tools)
    assert tool is not None
    events: list[SimpleNamespace] = [SimpleNamespace(type="turn/start", data={})]
    for _ in range(3):
        events.append(SimpleNamespace(type="tool/call", data={"name": "web_search"}))
        tool.execute({"query": "q"}, context(events=events))
    events.append(SimpleNamespace(type="tool/call", data={"name": "web_search"}))
    with pytest.raises(ToolRuntimeError) as excinfo:
        tool.execute({"query": "q"}, context(events=events))
    assert excinfo.value.code == TOOL_DENIED
    assert excinfo.value.name == "WebSearchLimitError"
    assert usage.web_calls == 3


def test_tool_web_search_forwards_cancel_timeout_and_runs_through_pipeline(
    monkeypatch,
) -> None:
    monkeypatch.setenv("BOOKFRIEND_ENABLE_WEB_SEARCH", "on")
    captured: dict = {}

    def fake_urlopen(request, timeout):
        captured["timeout"] = timeout
        captured["body"] = json.loads(request.data.decode("utf-8"))
        return FakeResponse(
            {
                "choices": [{"message": {"content": "金庸生平"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 2},
            }
        )

    monkeypatch.setattr(
        "bookfriend.domains.web.urllib.request.urlopen", fake_urlopen
    )
    usage = StubUsage()
    searcher = WebSearcher(provider(), SimpleNamespace(model="m"), usage)
    tools = BookTools(StubBook(), searcher, usage)
    tool = web_tool(tools)
    assert tool is not None
    assert tool.timeout_s == 90.0
    pipeline = ToolPipeline(tools.tool_registry)
    batch = execute_tool_batch(
        [
            ToolCallBlock(
                "call-1",
                "web_search",
                json.dumps({"query": "金庸"}),
            )
        ],
        pipeline,
    )
    result = batch.results[0]
    assert not result.is_error, result.error
    assert result.value["brief"] == "金庸生平"
    assert captured["timeout"] == 5.0
    assert captured["body"]["tools"][0]["type"] == "web_search"
    assert usage.web_calls == 1


def test_web_search_cancel_interrupts_blocked_connect(monkeypatch) -> None:
    started = threading.Event()
    release = threading.Event()

    def fake_urlopen(request, timeout):
        started.set()
        release.wait(10)
        return FakeResponse({"choices": [{"message": {"content": "late"}}]})

    monkeypatch.setattr(
        "bookfriend.domains.web.urllib.request.urlopen", fake_urlopen
    )
    searcher = WebSearcher(provider(), SimpleNamespace(model="m"), StubUsage())
    cancel = CancelToken()
    outcome: dict[str, object] = {}

    def run() -> None:
        try:
            searcher.search("q", cancel=cancel, timeout_s=5)
        except BaseException as error:  # noqa: BLE001
            outcome["error"] = error

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    assert started.wait(5)
    at = time.monotonic()
    cancel.cancel()
    worker.join(timeout=2)
    elapsed = time.monotonic() - at
    release.set()
    assert not worker.is_alive()
    assert elapsed < 1.5
    error = outcome.get("error")
    assert isinstance(error, ToolRuntimeError)
    assert error.code == TOOL_ABORTED


def test_web_search_cancel_closes_blocked_read(monkeypatch) -> None:
    read_started = threading.Event()

    class BlockingResponse:
        def __init__(self) -> None:
            self.closed = threading.Event()

        def read(self, size=-1):
            read_started.set()
            self.closed.wait(10)
            raise OSError("closed")

        def close(self) -> None:
            self.closed.set()

    raw = BlockingResponse()
    monkeypatch.setattr(
        "bookfriend.domains.web.urllib.request.urlopen",
        lambda request, timeout: raw,
    )
    searcher = WebSearcher(provider(), SimpleNamespace(model="m"), StubUsage())
    cancel = CancelToken()
    outcome: dict[str, object] = {}

    def run() -> None:
        try:
            searcher.search("q", cancel=cancel, timeout_s=5)
        except BaseException as error:  # noqa: BLE001
            outcome["error"] = error

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    assert read_started.wait(5)
    at = time.monotonic()
    cancel.cancel()
    worker.join(timeout=2)
    elapsed = time.monotonic() - at
    assert not worker.is_alive()
    assert elapsed < 1.5
    assert raw.closed.is_set()
    error = outcome.get("error")
    assert isinstance(error, ToolRuntimeError)
    assert error.code == TOOL_ABORTED


def test_web_search_timeout_and_response_size_bounds(monkeypatch) -> None:
    release = threading.Event()

    def slow_urlopen(request, timeout):
        release.wait(10)
        return FakeResponse({"choices": [{"message": {"content": "late"}}]})

    monkeypatch.setattr(
        "bookfriend.domains.web.urllib.request.urlopen", slow_urlopen
    )
    searcher = WebSearcher(provider(timeout=5), SimpleNamespace(model="m"), StubUsage())
    at = time.monotonic()
    try:
        with pytest.raises(RuntimeError) as excinfo:
            searcher.search("q", timeout_s=0.05)
    finally:
        release.set()
    assert time.monotonic() - at < 2.0
    assert "超时" in str(excinfo.value)

    huge = json.dumps(
        {"choices": [{"message": {"content": "x" * 2000}}]}
    ).encode("utf-8")
    monkeypatch.setattr(
        "bookfriend.domains.web.urllib.request.urlopen",
        lambda request, timeout: FakeResponse(json.loads(huge)),
    )
    with pytest.raises(RuntimeError) as excinfo:
        searcher.search("q", timeout_s=5, max_response_bytes=100)
    assert "过大" in str(excinfo.value)


def test_web_search_tool_timeout_returns_tool_timeout(monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_ENABLE_WEB_SEARCH", "on")
    monkeypatch.setenv("BOOKFRIEND_WEB_SEARCH_TIMEOUT_S", "0.15")
    release = threading.Event()

    def slow_urlopen(request, timeout):
        release.wait(10)
        return FakeResponse({"choices": [{"message": {"content": "late"}}]})

    monkeypatch.setattr(
        "bookfriend.domains.web.urllib.request.urlopen", slow_urlopen
    )
    usage = StubUsage()
    searcher = WebSearcher(provider(timeout=5), SimpleNamespace(model="m"), usage)
    tools = BookTools(StubBook(), searcher, usage)
    pipeline = ToolPipeline(tools.tool_registry)
    at = time.monotonic()
    try:
        batch = execute_tool_batch(
            [
                ToolCallBlock(
                    "call-1",
                    "web_search",
                    json.dumps({"query": "q"}),
                )
            ],
            pipeline,
        )
    finally:
        release.set()
    assert time.monotonic() - at < 2.5
    result = batch.results[0]
    assert result.error is not None
    assert result.error.code == TOOL_TIMEOUT


def test_web_search_tool_cancel_returns_aborted(monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_ENABLE_WEB_SEARCH", "on")
    monkeypatch.setenv("BOOKFRIEND_WEB_SEARCH_TIMEOUT_S", "5")
    started = threading.Event()
    release = threading.Event()

    def slow_urlopen(request, timeout):
        started.set()
        release.wait(10)
        return FakeResponse({"choices": [{"message": {"content": "late"}}]})

    monkeypatch.setattr(
        "bookfriend.domains.web.urllib.request.urlopen", slow_urlopen
    )
    usage = StubUsage()
    searcher = WebSearcher(provider(timeout=5), SimpleNamespace(model="m"), usage)
    tools = BookTools(StubBook(), searcher, usage)
    pipeline = ToolPipeline(tools.tool_registry)
    cancel = CancelToken()

    def trigger() -> None:
        assert started.wait(5)
        cancel.cancel()

    thread = threading.Thread(target=trigger, daemon=True)
    thread.start()
    at = time.monotonic()
    try:
        batch = execute_tool_batch(
            [
                ToolCallBlock(
                    "call-1",
                    "web_search",
                    json.dumps({"query": "q"}),
                )
            ],
            pipeline,
            cancel=cancel,
        )
    finally:
        release.set()
        thread.join(timeout=2)
    assert time.monotonic() - at < 2.5
    result = batch.results[0]
    assert result.error is not None
    assert result.error.code == TOOL_ABORTED
    assert usage.web_calls == 1


def test_runtime_tool_table_respects_web_search_and_research_flags(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("BOOKFRIEND_ENABLE_WEB_SEARCH", "off")
    monkeypatch.delenv("BOOKFRIEND_ENABLE_RESEARCH", raising=False)
    harness, _record, _adapter = make_runtime(tmp_path / "off", [], None)
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        names = [tool.name for tool in runtime.tools.get_all()]
        assert "web_search" not in names
        assert "research" in names
        options = runtime._options()
        assert options.tool_filter is not None
        assert "web_search" not in options.tool_filter
        assert "research" not in options.tool_filter
    finally:
        harness.close()

    monkeypatch.setenv("BOOKFRIEND_ENABLE_WEB_SEARCH", "on")
    monkeypatch.setenv("BOOKFRIEND_ENABLE_RESEARCH", "on")
    harness, _record, _adapter = make_runtime(tmp_path / "on", [], None)
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        names = [tool.name for tool in runtime.tools.get_all()]
        assert "web_search" in names
        assert "research" in names
        assert runtime._options().tool_filter is None
    finally:
        harness.close()
