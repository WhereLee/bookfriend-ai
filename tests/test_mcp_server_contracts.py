"""独立验收契约：只读 MCP stdio server（bookfriend.mcp_server）。

走真实子进程与 stdio JSON-RPC：握手、未知方法与解析错误、工具白名单（只读、不含写入/管理员工具）、
原著与记忆读取（真实临时小说库 + SQLite 记忆库）、--book-id 作用域、记忆关闭时不暴露记忆工具、
工具执行错误以 isError 返回。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

NOVEL_TOOLS = ["list_books", "list_chapters", "read_chapter", "search_text"]
MEMORY_TOOLS = [
    "read_wiki_page",
    "search_conversation",
    "search_wiki",
    "search_memory_points",
]
ALL_TOOLS = NOVEL_TOOLS + MEMORY_TOOLS


def _run_server(
    data_dir: Path,
    messages: list[dict],
    *,
    extra_args: tuple[str, ...] = (),
    env_extra: dict[str, str] | None = None,
) -> tuple[dict[object, dict], subprocess.CompletedProcess[str]]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["BOOKFRIEND_MEMORY_ENABLED"] = "true"
    env.pop("BOOKFRIEND_MEMORY_DB_PATH", None)
    env.pop("HARNESS_DATA_DIR", None)
    if env_extra:
        env.update(env_extra)
    cmd = [
        sys.executable,
        "-m",
        "bookfriend.mcp_server",
        "--data-dir",
        str(data_dir),
        *extra_args,
    ]
    stdin = (
        "\n".join(
            m if isinstance(m, str) else json.dumps(m, ensure_ascii=False)
            for m in messages
        )
        + "\n"
    )
    proc = subprocess.run(
        cmd,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=str(data_dir.parent),
        timeout=60,
    )
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    responses = [
        json.loads(line) for line in proc.stdout.splitlines() if line.strip()
    ]
    by_id = {
        item.get("id"): item for item in responses if item.get("id") is not None
    }
    return by_id, proc


def _initialize(request_id: int = 1) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "contract-test", "version": "1.0"},
        },
    }


def _call(request_id: int, name: str, arguments: dict | None = None) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    }


def _text(response: dict) -> str:
    result = response["result"]
    return "\n".join(item["text"] for item in result["content"])


def _seed_data(data_dir: Path) -> dict[str, str]:
    from bookfriend.novel.service import NovelLibrary
    from bookfriend.novel_app.memory.config import MemorySettings
    from bookfriend.novel_app.memory.db import db_connection, ensure_schema
    from bookfriend.novel_app.memory.repo import (
        DialogueMessageInput,
        MemoryOperationInput,
        MemoryPointOperationInput,
    )
    from bookfriend.novel_app.memory.sqlite_repo import SqliteMemoryRepo

    text = (
        "第一章 初遇\n"
        "郭靖与黄蓉在张家口相遇。\n"
        "第二章 重逢\n"
        "周伯通被囚桃花岛十五年。\n"
    )
    library = NovelLibrary(data_dir)
    book = library.import_upload(
        text.encode("utf-8"), "mcp-sample.txt", title="MCP 测试书", author="测试作者"
    )["book"]
    book_id = book["id"]

    settings = MemorySettings.from_mapping(
        {
            "BOOKFRIEND_MEMORY_ENABLED": "true",
            "BOOKFRIEND_MEMORY_DB_PATH": str(data_dir / "memory.sqlite3"),
        }
    )
    with db_connection(settings) as conn:
        ensure_schema(conn)
    repo = SqliteMemoryRepo(settings)
    rows = [
        DialogueMessageInput(
            "sess-mcp", 0, book_id, 1, "user", "user", "我读武侠最看重人物前后自洽。", 1000
        ),
        DialogueMessageInput(
            "sess-mcp", 1, book_id, 1, "assistant", "reply", "记住了这个偏好。", 1100
        ),
    ]
    repo.commit_ingest_batch(
        session_id="sess-mcp",
        book_id=book_id,
        rows=rows,
        next_last_seq=1,
        byte_offset=0,
        turn_counter=1,
        now_ms=1000,
    )
    messages = repo.fetch_unprocessed_batch(
        book_id=book_id,
        max_messages=10,
        max_dialogue_chars=10000,
        context_per_message_chars=6000,
    )
    user_message = next(m for m in messages if m.role == "user")
    pages = repo.apply_extraction_result(
        operations=[
            MemoryOperationInput(
                action="create",
                scope="book",
                book_id=book_id,
                title="对郭靖的看法",
                summary="憨厚但不蠢",
                body_markdown="郭靖不是不聪明，而是不肯用聪明绕开该不该负人。",
                reason="读者原话",
                evidence_message_ids=(user_message.id,),
                importance=4,
            )
        ],
        expected_versions={},
        message_ids_to_mark=[m.id for m in messages],
        prompt_version="test",
        now_ms=2000,
        point_operations=[
            MemoryPointOperationInput(
                action="create",
                scope="book",
                book_id=book_id,
                content="读武侠最看重人物动机前后自洽",
                reason="读者原话",
                evidence_message_ids=(user_message.id,),
                importance=4,
            )
        ],
        expected_point_versions={},
    )
    page = pages[0]
    point = repo.list_active_points(scope="book", book_id=book_id)[0]
    return {
        "book_id": book_id,
        "page_id": page.id,
        "point_id": point.id,
        "body": "郭靖不是不聪明，而是不肯用聪明绕开该不该负人。",
    }


def test_mcp_handshake_and_tool_list_is_readonly_reads_only(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    by_id, proc = _run_server(
        data_dir,
        [
            _initialize(1),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        ],
    )
    init = by_id[1]["result"]
    assert init["protocolVersion"] == "2025-06-18"
    assert init["capabilities"]["tools"]["listChanged"] is False
    assert init["serverInfo"]["name"] == "bookfriend-mcp"
    assert isinstance(init["serverInfo"]["version"], str) and init["serverInfo"]["version"]
    assert by_id[2]["result"] == {}

    tools = by_id[3]["result"]["tools"]
    assert [tool["name"] for tool in tools] == ALL_TOOLS
    for tool in tools:
        assert isinstance(tool["description"], str) and tool["description"]
        assert tool["inputSchema"]["type"] == "object"
    schemas = {tool["name"]: tool["inputSchema"] for tool in tools}
    assert set(schemas["search_wiki"]["properties"]) == {
        "scope",
        "status",
        "cursor",
        "limit",
    }
    assert "query" not in schemas["search_wiki"]["properties"]
    assert set(schemas["search_memory_points"]["properties"]) == {
        "scope",
        "status",
        "cursor",
        "limit",
    }

    forbidden = {
        "save_memory",
        "list_memory_pages",
        "read_memory_page",
        "update_memory_page",
        "merge_memory_pages",
        "retire_memory_page",
        "restore_memory_page",
        "revert_memory_page",
    }
    assert not (forbidden & {tool["name"] for tool in tools})
    # 只有带 id 的请求会产生响应；notifications/initialized 不产生响应行。
    assert len(proc.stdout.splitlines()) == 3


def test_mcp_reads_novel_and_memory_with_bound_book(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    seed = _seed_data(data_dir)
    book_id = seed["book_id"]

    by_id, _ = _run_server(
        data_dir,
        [
            _initialize(1),
            _call(2, "list_books"),
            _call(3, "list_chapters"),
            _call(4, "read_chapter", {"seq": 1}),
            _call(5, "search_text", {"query": "周伯通"}),
            _call(6, "search_wiki"),
            _call(7, "read_wiki_page", {"page_id": seed["page_id"]}),
            _call(8, "search_memory_points"),
            _call(9, "search_conversation", {"scope": "book"}),
        ],
        extra_args=("--book-id", book_id),
    )
    books = _text(by_id[2])
    assert "《MCP 测试书》" in books and "测试作者" in books
    assert book_id in books and "（当前绑定）" in books

    chapters = _text(by_id[3])
    assert "第一章 初遇" in chapters and "共 2 章" in chapters

    chapter = _text(by_id[4])
    assert "郭靖与黄蓉在张家口相遇。" in chapter

    search = _text(by_id[5])
    assert "周伯通被囚桃花岛十五年。" in search

    wiki = _text(by_id[6])
    assert "对郭靖的看法" in wiki
    assert "本页 1 条 / 共 1 条" in wiki

    page = _text(by_id[7])
    assert seed["body"] in page
    assert str(by_id[7]["result"]["isError"]).lower() == "false"

    points = _text(by_id[8])
    assert "读武侠最看重人物动机前后自洽" in points

    conversation = _text(by_id[9])
    assert "我读武侠最看重人物前后自洽。" in conversation


def test_mcp_book_id_binding_and_clear_tool_errors(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    seed = _seed_data(data_dir)
    book_id = seed["book_id"]

    by_id, _ = _run_server(
        data_dir,
        [
            _initialize(1),
            _call(2, "read_chapter", {"seq": 1}),
            _call(3, "search_wiki"),
            _call(4, "read_chapter", {"seq": 1, "book_id": book_id}),
            _call(5, "read_chapter", {"seq": "not-int", "book_id": book_id}),
            _call(6, "no_such_tool"),
            {"jsonrpc": "2.0", "id": 7, "method": "no/such_method"},
        ],
    )
    unbound = by_id[2]["result"]
    assert unbound["isError"] is True
    assert "BOOK_NOT_SPECIFIED" in _text(by_id[2])

    wiki_list = _text(by_id[3])
    assert "对郭靖的看法" not in wiki_list

    explicit = by_id[4]["result"]
    assert explicit["isError"] is False
    assert "郭靖与黄蓉在张家口相遇。" in _text(by_id[4])

    invalid = by_id[5]["result"]
    assert invalid["isError"] is True
    assert "INVALID_ARGS" in _text(by_id[5])

    unknown_tool = by_id[6]["error"]
    assert unknown_tool["code"] == -32602
    unknown_method = by_id[7]["error"]
    assert unknown_method["code"] == -32601

    by_id, proc = _run_server(
        data_dir,
        [
            "{not json",
            _initialize(2),
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        ],
    )
    assert by_id[3]["result"]["tools"]
    parsed = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    assert parsed[0] == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32700, "message": "Parse error"},
    }
    assert [item.get("id") for item in parsed] == [None, 2, 3]


def test_mcp_hides_memory_tools_when_memory_disabled(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    by_id, proc = _run_server(
        data_dir,
        [_initialize(1), {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}],
        env_extra={"BOOKFRIEND_MEMORY_ENABLED": "false"},
    )
    tools = [tool["name"] for tool in by_id[2]["result"]["tools"]]
    assert tools == NOVEL_TOOLS
    assert "BOOKFRIEND_MEMORY_ENABLED=false" in proc.stderr
    assert not (data_dir / "memory.sqlite3").exists()
