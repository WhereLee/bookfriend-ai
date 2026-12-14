from __future__ import annotations

import inspect
import json
import os
from typing import Any, Callable

from novel_harness.book import Book

from .book_map import BookMap
from .domains.novel.pack import (
    book_tool_schemas,
    build_novel_pack,
)
from .domains.web import WebSearcher
from .harness.llm.cancel import CancelToken
from .harness.tools import ToolInputError, ToolRegistry, ToolRunContext
from .knowledge import KnowledgeStore
from .memory import BookMemory
from .usage import Usage

BOOK_TOOL_SCHEMAS: list[dict[str, Any]] = book_tool_schemas()


def _accepts_context(runner: Callable[..., Any]) -> bool:
    try:
        parameters = inspect.signature(runner).parameters.values()
    except (TypeError, ValueError):
        return False
    positional = [
        item
        for item in parameters
        if item.kind
        in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        )
    ]
    has_varargs = any(
        item.kind == inspect.Parameter.VAR_POSITIONAL for item in parameters
    )
    return has_varargs or len(positional) >= 3


class BookTools:

    def __init__(
        self,
        book: Book,
        web: WebSearcher,
        usage: Usage,
        memory: BookMemory | None = None,
        book_map: BookMap | None = None,
        knowledge: KnowledgeStore | None = None,
        research_runner: Any | None = None,
        profile_update: Callable[[str, str, str], dict[str, Any]] | None = None,
    ):
        self.book = book
        self.web = web
        self.usage = usage
        self.memory = memory
        self.book_map = book_map
        self.knowledge = knowledge
        self.research_runner = research_runner
        self._research_takes_context = (
            research_runner is not None and _accepts_context(research_runner)
        )
        self.profile_update = profile_update
        self.search_max_hits = int(
            os.environ.get("BOOKFRIEND_SEARCH_MAX_HITS", "24")
        )
        self.search_hit_cap = max(
            1,
            int(os.environ.get("BOOKFRIEND_SEARCH_HIT_CAP", "200")),
        )
        self.read_max_lines = int(
            os.environ.get("BOOKFRIEND_READ_MAX_LINES", "1000")
        )
        self.read_max_chars = int(
            os.environ.get("BOOKFRIEND_READ_MAX_CHARS", "60000")
        )
        self.tool_registry = ToolRegistry("novel tools")
        for tool in build_novel_pack(self).tools:
            self.tool_registry.register(tool)

    def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        tool = self.tool_registry.get(name)
        if tool is None:
            return {"error": f"未知工具：{name}"}
        context = ToolRunContext(
            call_id="",
            tool_name=name,
            arguments=args,
            cancel=CancelToken(),
        )
        try:
            return tool.execute(args, context)
        except ToolInputError as exc:
            return {"error": str(exc)}
        except (TypeError, ValueError) as exc:
            return {"error": f"参数错误：{exc}"}
        except Exception as exc:
            return {"error": f"{type(exc).__name__}: {exc}"}

    def research_with_context(
        self,
        question: str,
        focus: str,
        context: Any,
    ) -> dict[str, Any]:
        if self.research_runner is None:
            return {
                "available": False,
                "note": "当前层级不能派研究子 Agent；请自己用 search_text/read_chapter。",
            }
        if self._research_takes_context:
            return self.research_runner(question, focus, context)
        return self.research_runner(question, focus)


def parse_tool_arguments(raw: str) -> dict[str, Any]:
    try:
        data = json.loads(raw or "{}")
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}
