from __future__ import annotations

from pathlib import Path

from support.loopback import Action, Provider

from bookfriend.local.config import ModelEndpoint
from bookfriend.novel_app.memory.config import MemorySettings
from bookfriend.novel_app.memory.extractor import (
    InMemoryCooldownStore,
    MemoryExtractor,
)
from bookfriend.novel_app.memory.repo import (
    DialogueMessageInput,
    InMemoryMemoryRepo,
)
from bookfriend.novel_app.memory.wiki_store import WikiStore


def _message(
    session_id: str,
    seq: int,
    role: str,
    kind: str,
    content: str,
) -> DialogueMessageInput:
    return DialogueMessageInput(
        session_id=session_id,
        seq=seq,
        book_id="book-A",
        turn_index=1,
        role=role,
        kind=kind,
        content=content,
        created_at_ms=1_000,
    )


def test_extractor_real_llm_path_mirrors_prepared_config_and_parses_output(
    tmp_path: Path,
) -> None:
    provider = Provider([Action.text('{"schema_version":1,"operations":[]}')])
    endpoint = ModelEndpoint(
        provider="p",
        model="m",
        protocol="chat_completions",
        base_url=provider.url,
        api_key="p-key",
        context_window=200_000,
        max_output_tokens=65_536,
        request_timeout_s=5.0,
        stream_idle_timeout_s=5.0,
        max_retries=0,
        timeout_max_retries=0,
    )
    from support.loopback import loopback_runtime

    runtime = loopback_runtime(tmp_path, endpoint)
    try:
        settings = MemorySettings.from_mapping(
            {
                "BOOKFRIEND_MEMORY_ENABLED": "true",
                "BOOKFRIEND_MEMORY_PG_PASSWORD": "pw",
                "BOOKFRIEND_MEMORY_TURN_THRESHOLD": "1",
            }
        )
        repo = InMemoryMemoryRepo()
        repo.insert_messages_and_advance_cursor(
            session_id="s1",
            book_id="book-A",
            rows=[_message("s1", 0, "user", "user", "我喜欢人物动机扎实的故事")],
            next_last_seq=0,
            now_ms=1_000,
        )
        extractor = MemoryExtractor(
            repo,
            WikiStore(repo),
            llm=runtime.llm,
            route_plan=runtime.route_plan,
            settings=settings,
            cooldown_store=InMemoryCooldownStore(),
            clock_ms=lambda: 2_000,
        )
        report = extractor.run_once(manual=True)
        assert report.status == "ok"
        assert report.book_id == "book-A"
        assert report.message_count == 1
        assert report.applied_operations == 0
        assert len(provider.requests) == 1
        assert repo.stats_snapshot()["unprocessed_messages"] == 0
    finally:
        runtime.close()
        provider.close()


def test_stats_snapshot_unembedded_excludes_progress_rows() -> None:
    repo = InMemoryMemoryRepo()
    repo.insert_messages_and_advance_cursor(
        session_id="s1",
        book_id="book-A",
        rows=[
            _message("s1", 0, "user", "user", "问"),
            _message("s1", 1, "assistant", "progress", "播报"),
            _message("s1", 2, "assistant", "reply", "答"),
        ],
        next_last_seq=2,
        now_ms=1_000,
    )
    messages = repo.fetch_unprocessed_batch(
        book_id="book-A",
        max_messages=10,
        max_dialogue_chars=10_000,
        context_per_message_chars=6_000,
    )
    by_kind = {message.kind: message for message in messages}
    assert repo.stats_snapshot()["unembedded_messages"] == 2
    repo.save_embeddings(
        items=[
            (by_kind["user"].id, [1.0] + [0.0] * 1791),
            (by_kind["reply"].id, [1.0] + [0.0] * 1791),
        ]
    )
    assert repo.stats_snapshot()["unembedded_messages"] == 0
