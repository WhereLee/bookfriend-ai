from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from quota_helpers import write_book_fixture

from bookfriend.app.domain_assembly import mount_book_domain
from bookfriend.usage import Usage


def _provider() -> SimpleNamespace:
    return SimpleNamespace(
        name="scripted",
        api_key="test-key",
        base_url="http://127.0.0.1:1",
        timeout=5,
        stream_timeout=None,
        max_output_tokens=None,
    )


def test_mount_book_domain_wires_tools_prompt_and_disposes(tmp_path: Path) -> None:
    record = write_book_fixture(tmp_path)
    usage = Usage()
    domain = mount_book_domain(
        record=record,
        library_root=tmp_path / "library",
        provider=_provider(),
        model=SimpleNamespace(provider="scripted", model="scripted-model"),
        usage=usage,
    )

    tool_names = {tool.name for tool in domain.tools.get_all()}
    assert {"search_text", "read_chapter", "stats", "book_memory"} <= tool_names
    assert domain.book.title == record.title
    assert domain.knowledge is not None
    assert domain.prompt.section_names()
    assert domain.registry.packs()

    domain.unmount()
    assert domain.tools.get_all() == ()
    assert domain.prompt.section_names() == ()


def test_mount_book_domain_reuses_injected_book_and_knowledge(tmp_path: Path) -> None:
    record = write_book_fixture(tmp_path)
    book = record.book(tmp_path / "library")
    from bookfriend.knowledge import KnowledgeStore

    knowledge = KnowledgeStore(record.knowledge_root)
    domain = mount_book_domain(
        record=record,
        library_root=tmp_path / "library",
        provider=_provider(),
        model=SimpleNamespace(provider="scripted", model="scripted-model"),
        usage=Usage(),
        book=book,
        knowledge=knowledge,
        research_runner=lambda *args, **kwargs: {},
        profile_update=lambda *args, **kwargs: {},
    )
    try:
        assert domain.book is book
        assert domain.knowledge is knowledge
        assert domain.host.research_runner is not None
        assert domain.host.profile_update is not None
    finally:
        domain.unmount()
