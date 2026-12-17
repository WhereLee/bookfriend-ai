from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from novel_harness.book import Book

from bookfriend.book_map import BookMap
from bookfriend.domains.novel.pack import build_novel_pack
from bookfriend.domains.web import WebSearcher
from bookfriend.harness.context import SystemPrompt
from bookfriend.harness.domain import DomainPackRegistry
from bookfriend.harness.tools import ToolRegistry
from bookfriend.knowledge import KnowledgeStore
from bookfriend.library import BookRecord
from bookfriend.memory import BookMemory
from bookfriend.tools import BookTools
from bookfriend.usage import Usage


@dataclass(frozen=True, slots=True)
class BookDomainAssembly:
    book: Book
    knowledge: KnowledgeStore
    web: WebSearcher
    host: BookTools
    registry: DomainPackRegistry
    tools: ToolRegistry
    prompt: SystemPrompt
    unmount: Callable[[], None]


def mount_book_domain(
    *,
    record: BookRecord,
    library_root: Path,
    provider: Any,
    model: Any,
    usage: Usage,
    research_runner: Any | None = None,
    profile_update: Callable[..., Any] | None = None,
    book: Book | None = None,
    knowledge: KnowledgeStore | None = None,
) -> BookDomainAssembly:
    resolved_book = book if book is not None else record.book(library_root)
    resolved_knowledge = (
        knowledge if knowledge is not None else KnowledgeStore(record.knowledge_root)
    )
    web = WebSearcher(provider, model, usage)
    host = BookTools(
        resolved_book,
        web,
        usage,
        memory=BookMemory(record.memory_root),
        book_map=BookMap(record.root, record.memory_root),
        knowledge=resolved_knowledge,
        research_runner=research_runner,
        profile_update=profile_update,
    )
    registry = DomainPackRegistry()
    registry.register(build_novel_pack(host))
    tools = ToolRegistry()
    prompt = SystemPrompt()
    unmount = registry.mount(tools=tools, prompt=prompt)
    return BookDomainAssembly(
        book=resolved_book,
        knowledge=resolved_knowledge,
        web=web,
        host=host,
        registry=registry,
        tools=tools,
        prompt=prompt,
        unmount=unmount,
    )


__all__ = ["BookDomainAssembly", "mount_book_domain"]
