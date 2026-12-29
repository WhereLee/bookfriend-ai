"""只读 MCP（Model Context Protocol）stdio server。

把书友已有的只读工具通过 MCP 暴露给外部 Agent 客户端（如 Claude Desktop、Cursor）：
原著 4 个只读工具 + 记忆 4 个只读工具；不暴露写入工具与管理员工具，不需要 LLM 配置。

启动：``python -m bookfriend.mcp_server --data-dir data [--book-id <id>]``
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from types import SimpleNamespace
from typing import Any, TextIO

from . import __version__
from .harness.tools import ToolDefinition, ToolRuntimeError
from .novel.service import NovelLibrary
from .novel_app.domain import create_novel_domain
from .novel_app.memory.config import MemorySettings, check_runtime_ready
from .novel_app.memory.db import db_connection, ensure_schema
from .novel_app.memory.lifecycle import MemoryRuntimeBox
from .novel_app.memory.read_service import MemoryReadService
from .novel_app.memory.retrieval import ConversationRecallEngine
from .novel_app.memory.sqlite_repo import SqliteMemoryRepo
from .novel_app.memory.tools import build_memory_tools
from .novel_app.memory.wiki_search import WikiBrowseEngine
from .novel_app.shared_contracts import BOOK_ID_METADATA_KEY

log = logging.getLogger(__name__)

SERVER_NAME = "bookfriend-mcp"
MCP_PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)

_NOVEL_TOOL_NAMES = ("list_books", "list_chapters", "read_chapter", "search_text")
_MEMORY_READ_TOOL_NAMES = (
    "read_wiki_page",
    "search_conversation",
    "search_wiki",
    "search_memory_points",
)

_JSONRPC_PARSE_ERROR = -32700
_JSONRPC_INVALID_REQUEST = -32600
_JSONRPC_METHOD_NOT_FOUND = -32601
_JSONRPC_INVALID_PARAMS = -32602


def _tool_context(book_id: str | None) -> Any:
    metadata: dict[str, Any] = {}
    if book_id:
        metadata[BOOK_ID_METADATA_KEY] = book_id
    header = SimpleNamespace(metadata=metadata, origin=None)
    session = SimpleNamespace(id=None, header=header)
    return SimpleNamespace(agent=SimpleNamespace(session=session))


def _novel_read_tools(data_dir: str) -> dict[str, ToolDefinition]:
    domain = create_novel_domain(NovelLibrary(data_dir))
    available = {tool.name: tool for tool in domain.tools}
    return {name: available[name] for name in _NOVEL_TOOL_NAMES}


def _memory_read_tools(
    data_dir: str, memory_settings: MemorySettings
) -> dict[str, ToolDefinition]:
    resolved = memory_settings.with_data_dir(data_dir)
    check_runtime_ready(resolved)
    with db_connection(resolved) as conn:
        ensure_schema(conn)
    box = MemoryRuntimeBox(settings=resolved)
    built = {tool.name: tool for tool in build_memory_tools(box)}
    repo = SqliteMemoryRepo(resolved)
    box.service = MemoryReadService(
        repo=repo,
        search_engine=ConversationRecallEngine(repo),
        wiki_search_engine=WikiBrowseEngine(repo),
    )
    return {name: built[name] for name in _MEMORY_READ_TOOL_NAMES}


def build_readonly_tools(
    *,
    data_dir: str,
    memory_settings: MemorySettings | None = None,
) -> dict[str, ToolDefinition]:
    """构造只读工具表；记忆被显式关闭时不暴露记忆工具（并在 stderr 说明）。"""
    settings = memory_settings or MemorySettings.from_mapping(os.environ)
    tools = _novel_read_tools(data_dir)
    if settings.enabled is False:
        print(
            "bookfriend-mcp: BOOKFRIEND_MEMORY_ENABLED=false，"
            "不暴露记忆只读工具（仅原著工具可用）",
            file=sys.stderr,
        )
        return tools
    tools.update(_memory_read_tools(data_dir, settings))
    return tools


class McpServer:
    """最小 MCP 服务端：initialize / ping / tools/list / tools/call。"""

    def __init__(
        self,
        tools: Mapping[str, ToolDefinition],
        *,
        book_id: str | None = None,
    ) -> None:
        self._tools = dict(tools)
        self._context = _tool_context(book_id)

    def _tool_list(self) -> list[dict[str, Any]]:
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "inputSchema": dict(tool.parameters),
            }
            for tool in self._tools.values()
        ]

    def _call_tool(self, name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        tool = self._tools[name]
        try:
            value = tool.execute(arguments, self._context)
            rendered = tool.output.render(arguments, value)
            text = "\n".join(block.text for block in rendered)
        except ToolRuntimeError as exc:
            log.warning("mcp tool %s failed: %s", name, exc.code)
            return {
                "content": [{"type": "text", "text": f"{exc.code}: {exc}"}],
                "isError": True,
            }
        except Exception as exc:
            log.exception("mcp tool %s raised unexpectedly", name)
            return {
                "content": [
                    {
                        "type": "text",
                        "text": f"INTERNAL_ERROR: {type(exc).__name__}: {exc}",
                    }
                ],
                "isError": True,
            }
        return {"content": [{"type": "text", "text": text}], "isError": False}

    def handle(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, Mapping):
            return _error_response(None, _JSONRPC_INVALID_REQUEST, "Invalid Request")
        method = message.get("method")
        request_id = message.get("id")
        is_notification = "id" not in message
        if not isinstance(method, str) or not method:
            if is_notification:
                return None
            return _error_response(
                request_id, _JSONRPC_INVALID_REQUEST, "Invalid Request"
            )
        if is_notification:
            return None
        if method == "initialize":
            params = message.get("params")
            requested = (
                params.get("protocolVersion")
                if isinstance(params, Mapping)
                else None
            )
            version = (
                requested
                if requested in SUPPORTED_PROTOCOL_VERSIONS
                else MCP_PROTOCOL_VERSION
            )
            return _result_response(
                request_id,
                {
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": __version__},
                },
            )
        if method == "ping":
            return _result_response(request_id, {})
        if method == "tools/list":
            return _result_response(request_id, {"tools": self._tool_list()})
        if method == "tools/call":
            params = message.get("params")
            if not isinstance(params, Mapping):
                return _error_response(
                    request_id,
                    _JSONRPC_INVALID_PARAMS,
                    "tools/call params must be an object",
                )
            name = params.get("name")
            if not isinstance(name, str) or name not in self._tools:
                return _error_response(
                    request_id,
                    _JSONRPC_INVALID_PARAMS,
                    f"Unknown tool: {name!r}",
                )
            arguments = params.get("arguments", {})
            if arguments is None:
                arguments = {}
            if not isinstance(arguments, Mapping):
                return _error_response(
                    request_id,
                    _JSONRPC_INVALID_PARAMS,
                    "tools/call arguments must be an object",
                )
            return _result_response(
                request_id, self._call_tool(name, arguments)
            )
        return _error_response(
            request_id,
            _JSONRPC_METHOD_NOT_FOUND,
            f"Method not found: {method}",
        )


def _result_response(request_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error_response(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


def serve_stdio(
    server: McpServer,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    reader = stdin if stdin is not None else sys.stdin
    writer = stdout if stdout is not None else sys.stdout
    for raw_line in reader:
        line = raw_line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            response: dict[str, Any] | None = _error_response(
                None, _JSONRPC_PARSE_ERROR, "Parse error"
            )
        else:
            response = server.handle(message)
        if response is not None:
            writer.write(
                json.dumps(response, ensure_ascii=False, separators=(",", ":"))
                + "\n"
            )
            writer.flush()
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=SERVER_NAME,
        description=(
            "只读 MCP stdio server：把书友的原著与记忆只读工具暴露给 MCP 客户端；"
            "不写数据、不需要 LLM 配置。"
        ),
    )
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("BOOKFRIEND_MCP_DATA_DIR")
        or os.environ.get("HARNESS_DATA_DIR")
        or "data",
        help="书友数据目录（默认 HARNESS_DATA_DIR 或 data）",
    )
    parser.add_argument(
        "--book-id",
        default=os.environ.get("BOOKFRIEND_MCP_BOOK_ID"),
        help="可选：绑定到某本书，使省略 book_id 的原著工具与记忆工具默认作用于它",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdin, sys.stdout):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", newline="\n")
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = _build_parser()
    args = parser.parse_args(argv)
    book_id = args.book_id.strip() if isinstance(args.book_id, str) else None
    if args.book_id is not None and not book_id:
        parser.error("--book-id 不能为空字符串")
    tools = build_readonly_tools(data_dir=args.data_dir)
    server = McpServer(tools, book_id=book_id or None)
    return serve_stdio(server)


if __name__ == "__main__":
    raise SystemExit(main())
