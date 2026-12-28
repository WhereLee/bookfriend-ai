"""Independent acceptance contracts for memory P1.1 foundation.

Contract anchors:
- docs/memory-coding-spec.md §4.2 常量登记表（V3 同步为 72 个常量）
- docs/memory-architecture-v3.md §7 常量登记总表（变更 schema/prompt 版本 + 22 个新增常量）
- docs/memory-coding-spec.md §5.1 异常类层级
- docs/memory-coding-spec.md §6.1–§6.3 数据类、仓储接口与 InMemoryMemoryRepo
- docs/memory-architecture-v3.md §3.1 数据类新增字段与 MemoryEvidence
- docs/memory-coding-spec.md §7 干净对话增量对账（ConversationProjector）
- docs/memory-coding-spec.md §11.2 from_mapping/from_env/check_runtime_ready
- docs/memory-coding-spec.md §13.2 配置与 DDL（P1.1）/ 对账（P1.1）锚点
- docs/memory-development-plan.md §4 M0 第 10 点与 P1.1
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

_EMBEDDING_DIM_LITERAL = 1792

_ENV_KEYS = (
    "BOOKFRIEND_MEMORY_ENABLED",
    "BOOKFRIEND_MEMORY_PG_HOST",
    "BOOKFRIEND_MEMORY_PG_PORT",
    "BOOKFRIEND_MEMORY_PG_DB",
    "BOOKFRIEND_MEMORY_PG_USER",
    "BOOKFRIEND_MEMORY_PG_PASSWORD",
    "BOOKFRIEND_MEMORY_TURN_THRESHOLD",
)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _clear_memory_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def _row(
    session_id: str,
    seq: int,
    turn_index: int,
    role: str,
    kind: str,
    content: str,
    *,
    book_id: str | None = None,
    created_at_ms: int = 1_000,
):
    from bookfriend.novel_app.memory.repo import DialogueMessageInput

    return DialogueMessageInput(
        session_id=session_id,
        seq=seq,
        book_id=book_id,
        turn_index=turn_index,
        role=role,
        kind=kind,
        content=content,
        created_at_ms=created_at_ms,
    )


def _insert(
    repo: Any,
    *,
    session_id: str,
    book_id: str | None,
    rows: list[Any],
    next_last_seq: int,
    now_ms: int = 1_000,
) -> int:
    return repo.insert_messages_and_advance_cursor(
        session_id=session_id,
        book_id=book_id,
        rows=rows,
        next_last_seq=next_last_seq,
        now_ms=now_ms,
    )


def _fetch_all(repo: Any, book_id: str | None) -> list[Any]:
    return repo.fetch_unprocessed_batch(
        book_id=book_id,
        max_messages=1_000,
        max_dialogue_chars=10_000_000,
        context_per_message_chars=6_000,
    )


def _op(
    action: str,
    *,
    scope: str,
    book_id: str | None = None,
    target_page_id: str | None = None,
    title: str | None = None,
    summary: str | None = None,
    body_markdown: str | None = None,
    reason: str | None = None,
):
    from bookfriend.novel_app.memory.repo import MemoryOperationInput

    return MemoryOperationInput(
        action=action,
        scope=scope,
        book_id=book_id,
        target_page_id=target_page_id,
        title=title,
        summary=summary,
        body_markdown=body_markdown,
        reason=reason,
    )


def _apply(
    repo: Any,
    operations: list[Any],
    *,
    expected_versions: dict[str, int] | None = None,
    message_ids_to_mark: list[int] | None = None,
    now_ms: int = 5_000,
    prompt_version: str = "memory-b-v0.1",
) -> list[Any]:
    return repo.apply_extraction_result(
        operations=operations,
        expected_versions=expected_versions or {},
        message_ids_to_mark=message_ids_to_mark or [],
        prompt_version=prompt_version,
        now_ms=now_ms,
    )


def _sparse_vector(values: dict[int, float]) -> list[float]:
    vector = [0.0] * _EMBEDDING_DIM_LITERAL
    for index, value in values.items():
        vector[index] = value
    return vector


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(json.dumps(record, ensure_ascii=False) for record in records)
    path.write_text(text + "\n", encoding="utf-8")


def _header(
    session_id: str,
    *,
    book_id: str | None = "book-A",
    origin: str | None = None,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    if book_id is not None:
        metadata["bookId"] = book_id
    header: dict[str, Any] = {
        "version": 1,
        "id": session_id,
        "createdAt": 1_700_000_000_000,
        "metadata": metadata,
    }
    if origin is not None:
        header["origin"] = origin
    return {"type": "session/header", "header": header}


def _ev(
    seq: int,
    type_: str,
    data: dict[str, Any],
    *,
    time_ms: Any = 1_700_000_000_000,
    include_time: bool = True,
) -> dict[str, Any]:
    record: dict[str, Any] = {"seq": seq, "type": type_, "data": data}
    if include_time:
        record["time"] = time_ms
    return record


def _user_data(
    text: str,
    *,
    source: Any = None,
    content_as_string: bool = False,
) -> dict[str, Any]:
    content: Any = text if content_as_string else [{"type": "text", "text": text}]
    data: dict[str, Any] = {"role": "user", "content": content}
    if source is not None:
        data["source"] = source
    return data


def _assistant_data(blocks: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "turn": 1,
        "step": 1,
        "message": {"role": "assistant", "content": blocks},
    }


def _text_block(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def _tool_call_block(call_id: str = "call-1") -> dict[str, Any]:
    return {
        "type": "tool-call",
        "id": call_id,
        "name": "search_text",
        "arguments": "{\"query\": \"周伯通\"}",
    }


def _reasoning_block(text: str = "内部推理不应入库") -> dict[str, Any]:
    return {"type": "reasoning", "text": text}


def _projector(
    repo: Any,
    paths: dict[str, Path],
    *,
    clock: Any = None,
):
    from bookfriend.novel_app.memory.ingest import ConversationProjector

    kwargs: dict[str, Any] = {
        "list_session_ids": lambda: list(paths.keys()),
        "session_file_path": lambda sid: paths[sid],
    }
    if clock is not None:
        kwargs["clock_ms"] = clock
    return ConversationProjector(repo, **kwargs)


def _messages_by_content(messages: list[Any]) -> dict[str, Any]:
    return {message.content: message for message in messages}


# ---------------------------------------------------------------------------
# A. constants.py（§4.2 常量登记表）
# ---------------------------------------------------------------------------


def test_constants_table_matches_spec_literals_exactly() -> None:
    """锚点：memory-coding-spec §4.2 + V3 §7 常量登记总表（72 个常量为独立字面量、类型逐一核对）。"""
    from bookfriend.novel_app.memory import constants

    expected: dict[str, Any] = {
        "MEMORY_SCHEMA_VERSION": 3,
        "MEMORY_DEFAULT_PG_HOST": "127.0.0.1",
        "MEMORY_DEFAULT_PG_PORT": 5432,
        "MEMORY_DEFAULT_PG_DB": "bookfriend_memory",
        "MEMORY_DEFAULT_PG_USER": "postgres",
        "MEMORY_PG_CONNECT_TIMEOUT_S": 5,
        "MEMORY_PG_STATEMENT_TIMEOUT_MS": 15000,
        "MEMORY_DEFAULT_TURN_THRESHOLD": 10,
        "MEMORY_DEFAULT_ENABLED": True,
        "B_BATCH_MAX_MESSAGES": 80,
        "B_BATCH_USER_PROMPT_MAX_CHARS": 48000,
        "B_SINGLE_MESSAGE_PROMPT_CHARS": 6000,
        "B_RETIRE_REASON_MAX_CHARS": 300,
        "B_MIN_CANDIDATE_FILL": 3,
        "MEMORY_INGEST_INTERVAL_S": 5.0,
        "SAVE_MEMORY_AUTO_TITLE_CHARS": 24,
        "B_MAX_CANDIDATE_PAGES": 12,
        "B_CANDIDATE_FULL_MAX_CHARS": 24000,
        "B_SUMMARY_MAX_CHARS": 120,
        "B_BODY_MAX_CHARS": 6000,
        "B_TITLE_MAX_CHARS": 40,
        "B_LLM_MAX_TOKENS": 32768,
        "B_LLM_TIMEOUT_BUDGET_S": 120.0,
        "B_MAX_ATTEMPTS_PER_RUN": 2,
        "B_FAILURE_COOLDOWN_S": 300.0,
        "B_REQUEST_TIMEOUT_S": 60.0,
        "B_STREAM_IDLE_TIMEOUT_S": 30.0,
        "MEMORY_PROMPT_VERSION": "memory-b-v0.2",
        "WIKI_INDEX_MAX_USER_ITEMS": 20,
        "WIKI_INDEX_MAX_BOOK_ITEMS": 30,
        "WIKI_INDEX_MAX_CHARS": 6000,
        "EMBEDDING_DIM": 1792,
        "EMBEDDING_MAX_TOKENS": 512,
        "EMBEDDING_BATCH_SIZE": 16,
        "EMBEDDING_POLL_INTERVAL_S": 2.0,
        "RERANK_MAX_TOKENS": 512,
        "RERANK_BATCH_SIZE": 16,
        "RAG_VECTOR_TOP_K": 20,
        "RAG_BM25_TOP_K": 20,
        "RAG_BM25_MIN_SCORE": 0.0,
        "RAG_RRF_K": 60,
        "RAG_RERANK_TOP_N": 30,
        "RAG_FINAL_LIMIT_DEFAULT": 5,
        "RAG_FINAL_LIMIT_MAX": 10,
        "RAG_ITEM_MAX_CHARS": 1200,
        "RAG_TOOL_TIMEOUT_S": 30.0,
        "MEMORY_HTTP_LIST_DEFAULT_LIMIT": 50,
        "MEMORY_HTTP_LIST_MAX_LIMIT": 200,
        "EMBEDDING_MODEL_DIR_DEFAULT": r"D:\Models\onnx-int8\ritrieve-zh-v1-onnx-int8",
        "RERANK_MODEL_DIR_DEFAULT": r"D:\Models\onnx-int8\bge-reranker-v2-m3-onnx-int8",
    }
    assert len(expected) == 50
    missing = sorted(name for name in expected if not hasattr(constants, name))
    assert missing == []
    for name, value in expected.items():
        actual = getattr(constants, name)
        assert actual == value, f"{name}: {actual!r} != {value!r}"
        assert type(actual) is type(value), (
            f"{name}: expected type {type(value).__name__}, got {type(actual).__name__}"
        )
    assert "\\" in constants.EMBEDDING_MODEL_DIR_DEFAULT
    assert "\\" in constants.RERANK_MODEL_DIR_DEFAULT


def test_candidate_stopwords_is_frozen_set_with_common_chinese_stopwords() -> None:
    """锚点：memory-coding-spec §6.4 / 开发文档 P1.1（CANDIDATE_STOPWORDS 冻结停用词集合）。"""
    from bookfriend.novel_app.memory import constants

    stopwords = constants.CANDIDATE_STOPWORDS
    assert isinstance(stopwords, frozenset)
    assert len(stopwords) > 0
    common_zh = {
        "的",
        "了",
        "是",
        "我",
        "你",
        "他",
        "她",
        "它",
        "这",
        "那",
        "在",
        "和",
        "与",
        "就",
        "也",
        "都",
        "而",
        "及",
        "着",
        "吗",
        "呢",
        "吧",
        "啊",
        "不",
        "有",
        "之",
        "我们",
        "你们",
        "他们",
        "这个",
        "那个",
        "然后",
        "因为",
        "所以",
        "但是",
        "如果",
        "就是",
        "还是",
        "只是",
        "一个",
        "一些",
        "什么",
        "怎么",
        "可以",
        "没有",
    }
    hits = sorted(common_zh & set(stopwords))
    assert len(hits) >= 3, f"expected common Chinese stopwords, got {sorted(stopwords)[:20]}"


# ---------------------------------------------------------------------------
# B. config.py（§11.2 / §13.2 配置锚点）
# ---------------------------------------------------------------------------


def test_memory_settings_defaults_and_frozen_dataclass() -> None:
    """锚点：memory-coding-spec §11.2 MemorySettings 默认值 + frozen dataclass。"""
    from bookfriend.novel_app.memory.config import MemorySettings

    assert dataclasses.is_dataclass(MemorySettings)
    settings = MemorySettings.from_mapping({})
    assert settings.enabled is True
    assert settings.turn_threshold == 10
    assert settings.pg_host == "127.0.0.1"
    assert settings.pg_port == 5432
    assert settings.pg_db == "bookfriend_memory"
    assert settings.pg_user == "postgres"
    assert settings.pg_password == ""
    with pytest.raises(dataclasses.FrozenInstanceError):
        settings.enabled = False  # type: ignore[misc]


def test_memory_settings_from_mapping_reads_supported_env_keys() -> None:
    """锚点：memory-coding-spec §11.2 from_mapping 纯字典解析（不读全局环境）。"""
    from bookfriend.novel_app.memory.config import MemorySettings

    settings = MemorySettings.from_mapping(
        {
            "BOOKFRIEND_MEMORY_ENABLED": "YES",
            "BOOKFRIEND_MEMORY_PG_HOST": "db.internal",
            "BOOKFRIEND_MEMORY_PG_PORT": "6543",
            "BOOKFRIEND_MEMORY_PG_DB": "mem_db",
            "BOOKFRIEND_MEMORY_PG_USER": "mem_user",
            "BOOKFRIEND_MEMORY_PG_PASSWORD": "secret-x",
            "BOOKFRIEND_MEMORY_TURN_THRESHOLD": "7",
        }
    )
    assert settings.enabled is True
    assert settings.pg_host == "db.internal"
    assert settings.pg_port == 6543
    assert settings.pg_db == "mem_db"
    assert settings.pg_user == "mem_user"
    assert settings.pg_password == "secret-x"
    assert settings.turn_threshold == 7

    empty_password = MemorySettings.from_mapping(
        {"BOOKFRIEND_MEMORY_ENABLED": "true", "BOOKFRIEND_MEMORY_PG_PASSWORD": ""}
    )
    assert empty_password.pg_password == ""


@pytest.mark.parametrize("raw", ["true", "TRUE", "True", "1", "yes", "YES", "Yes"])
def test_from_mapping_enabled_accepts_true_literals_case_insensitive(raw: str) -> None:
    """锚点：memory-coding-spec §11.2 from_mapping 布尔解析（true/1/yes 大小写不敏感）。"""
    from bookfriend.novel_app.memory.config import MemorySettings

    assert MemorySettings.from_mapping({"BOOKFRIEND_MEMORY_ENABLED": raw}).enabled is True


@pytest.mark.parametrize("raw", ["false", "FALSE", "False", "0", "no", "NO", "No"])
def test_from_mapping_enabled_accepts_false_literals_case_insensitive(raw: str) -> None:
    """锚点：memory-coding-spec §11.2 from_mapping 布尔解析（false/0/no 大小写不敏感）。"""
    from bookfriend.novel_app.memory.config import MemorySettings

    assert MemorySettings.from_mapping({"BOOKFRIEND_MEMORY_ENABLED": raw}).enabled is False


@pytest.mark.parametrize(
    ("field", "raw"),
    [
        ("BOOKFRIEND_MEMORY_ENABLED", "maybe"),
        ("BOOKFRIEND_MEMORY_PG_PORT", "abc"),
        ("BOOKFRIEND_MEMORY_PG_PORT", "0"),
        ("BOOKFRIEND_MEMORY_PG_PORT", "-1"),
        ("BOOKFRIEND_MEMORY_TURN_THRESHOLD", "0"),
        ("BOOKFRIEND_MEMORY_TURN_THRESHOLD", "-3"),
        ("BOOKFRIEND_MEMORY_TURN_THRESHOLD", "abc"),
    ],
)
def test_from_mapping_rejects_invalid_values_with_value_error(field: str, raw: str) -> None:
    """锚点：memory-coding-spec §13.2 配置锚点（非法布尔/端口/阈值抛 ValueError，不静默回默认）。"""
    from bookfriend.novel_app.memory.config import MemorySettings

    with pytest.raises(ValueError):
        MemorySettings.from_mapping({field: raw})


def test_check_runtime_ready_requires_password_and_positive_threshold() -> None:
    """锚点：memory-coding-spec §11.2 / §13.2（check_runtime_ready 空密码与 turn_threshold<=0 抛 MemoryConfigError）。"""
    from bookfriend.novel_app.memory.config import MemorySettings, check_runtime_ready
    from bookfriend.novel_app.memory.repo import MemoryConfigError

    valid = MemorySettings.from_mapping({"BOOKFRIEND_MEMORY_PG_PASSWORD": "pw"})
    assert check_runtime_ready(valid) is None

    with pytest.raises(MemoryConfigError):
        check_runtime_ready(dataclasses.replace(valid, pg_password=""))
    with pytest.raises(MemoryConfigError):
        check_runtime_ready(dataclasses.replace(valid, turn_threshold=0))
    with pytest.raises(MemoryConfigError):
        check_runtime_ready(dataclasses.replace(valid, turn_threshold=-5))

    parsed_empty = MemorySettings.from_mapping(
        {"BOOKFRIEND_MEMORY_ENABLED": "true", "BOOKFRIEND_MEMORY_PG_PASSWORD": ""}
    )
    with pytest.raises(MemoryConfigError):
        check_runtime_ready(parsed_empty)


def test_from_env_enabled_requires_password_but_disabled_does_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """锚点：memory-coding-spec §13.2 配置锚点（enabled=true 缺密码 from_env 抛 MemoryConfigError；enabled=false 不要求密码）。"""
    from bookfriend.novel_app.memory.config import MemorySettings
    from bookfriend.novel_app.memory.repo import MemoryConfigError

    _clear_memory_env(monkeypatch)
    monkeypatch.setenv("BOOKFRIEND_MEMORY_ENABLED", "true")
    with pytest.raises(MemoryConfigError):
        MemorySettings.from_env()

    _clear_memory_env(monkeypatch)
    monkeypatch.setenv("BOOKFRIEND_MEMORY_ENABLED", "false")
    disabled = MemorySettings.from_env()
    assert disabled.enabled is False
    assert disabled.pg_password == ""

    _clear_memory_env(monkeypatch)
    monkeypatch.setenv("BOOKFRIEND_MEMORY_ENABLED", "true")
    monkeypatch.setenv("BOOKFRIEND_MEMORY_PG_PASSWORD", "pw")
    monkeypatch.setenv("BOOKFRIEND_MEMORY_PG_PORT", "6000")
    monkeypatch.setenv("BOOKFRIEND_MEMORY_TURN_THRESHOLD", "3")
    enabled = MemorySettings.from_env()
    assert enabled.enabled is True
    assert enabled.pg_password == "pw"
    assert enabled.pg_port == 6000
    assert enabled.turn_threshold == 3


# ---------------------------------------------------------------------------
# C. repo.py 异常族与数据类
# ---------------------------------------------------------------------------


def test_repo_exception_hierarchy_and_codes() -> None:
    """锚点：memory-coding-spec §5.1 异常类层级（基类与 6 个子类 code / 继承关系 / reasons）。"""
    from bookfriend.novel_app.memory.repo import (
        MemoryConfigError,
        MemoryInvalidInputError,
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
        MemoryRepoProtectedError,
        MemoryServiceError,
        MemoryValidationError,
    )

    assert issubclass(MemoryServiceError, Exception)
    assert MemoryServiceError.code == "MEMORY_UNAVAILABLE"
    base_error = MemoryServiceError()
    assert isinstance(base_error.message, str) and base_error.message.strip() != ""
    assert str(base_error) == base_error.message
    custom = MemoryServiceError("自定义说明")
    assert custom.message == "自定义说明"
    assert str(custom) == "自定义说明"

    assert issubclass(MemoryRepoConflictError, MemoryServiceError)
    assert MemoryRepoConflictError.code == "MEMORY_CONFLICT"
    assert issubclass(MemoryRepoProtectedError, MemoryRepoConflictError)
    assert MemoryRepoProtectedError.code == "MEMORY_CONFLICT"
    assert issubclass(MemoryPageNotFoundError, MemoryServiceError)
    assert MemoryPageNotFoundError.code == "MEMORY_PAGE_NOT_FOUND"
    assert issubclass(MemoryInvalidInputError, MemoryServiceError)
    assert MemoryInvalidInputError.code == "MEMORY_INVALID_INPUT"
    assert issubclass(MemoryConfigError, MemoryServiceError)
    assert MemoryConfigError.code == "MEMORY_CONFIG_INVALID"
    assert issubclass(MemoryValidationError, MemoryServiceError)
    assert MemoryValidationError.code == "MEMORY_VALIDATION_FAILED"

    validation_error = MemoryValidationError(["错误一", "错误二"])
    assert validation_error.reasons == ["错误一", "错误二"]
    assert isinstance(validation_error, MemoryServiceError)
    message = str(validation_error)
    assert "错误一" in message and "错误二" in message

    for exc_type in (
        MemoryServiceError,
        MemoryRepoConflictError,
        MemoryRepoProtectedError,
        MemoryPageNotFoundError,
        MemoryInvalidInputError,
        MemoryConfigError,
    ):
        instance = exc_type()
        assert instance.message == exc_type.default_message


def test_repo_dataclass_fields_and_frozen_contract() -> None:
    """锚点：memory-coding-spec §6.1 + V3 §3.1 数据类（新增 WikiPage/MemoryOperationInput 字段与 MemoryEvidence）。"""
    from bookfriend.novel_app.memory.repo import (
        ConversationHit,
        DialogueMessage,
        DialogueMessageInput,
        MemoryEvidence,
        MemoryOperationInput,
        WikiPage,
        WikiRevision,
    )

    expected_fields = {
        DialogueMessageInput: {
            "session_id",
            "seq",
            "book_id",
            "turn_index",
            "role",
            "kind",
            "content",
            "created_at_ms",
        },
        DialogueMessage: {
            "id",
            "session_id",
            "seq",
            "book_id",
            "turn_index",
            "role",
            "kind",
            "content",
            "created_at_ms",
            "memory_processed",
        },
        WikiPage: {
            "id",
            "scope",
            "book_id",
            "title",
            "summary",
            "body_markdown",
            "origin",
            "status",
            "version",
            "created_at_ms",
            "updated_at_ms",
            "importance",
            "access_count",
            "last_accessed_at_ms",
        },
        WikiRevision: {
            "page_id",
            "version",
            "action",
            "actor",
            "snapshot_title",
            "snapshot_summary",
            "snapshot_body",
            "reason",
            "created_at_ms",
        },
        ConversationHit: {"message", "similarity", "bm25_score", "rrf_score", "rerank_score"},
        MemoryOperationInput: {
            "action",
            "scope",
            "book_id",
            "target_page_id",
            "title",
            "summary",
            "body_markdown",
            "reason",
            "evidence_message_ids",
            "importance",
        },
        MemoryEvidence: {
            "page_id",
            "version",
            "message_id",
            "quote",
            "created_at_ms",
        },
    }
    for cls, expected in expected_fields.items():
        assert dataclasses.is_dataclass(cls)
        names = {field.name for field in dataclasses.fields(cls)}
        assert names == expected, f"{cls.__name__} fields mismatch: {names ^ expected}"

    message = DialogueMessage(
        id=1,
        session_id="s1",
        seq=0,
        book_id="book-A",
        turn_index=1,
        role="user",
        kind="user",
        content="原话",
        created_at_ms=1000,
        memory_processed=0,
    )
    hit = ConversationHit(message=message)
    assert hit.message is message
    assert hit.similarity is None
    assert hit.bm25_score is None
    assert hit.rrf_score == 0.0
    assert hit.rerank_score is None

    page = WikiPage(
        id="p1",
        scope="user",
        book_id=None,
        title="t",
        summary="s",
        body_markdown="b",
        origin="auto",
        status="active",
        version=1,
        created_at_ms=1,
        updated_at_ms=1,
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        page.version = 2  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        message.content = "改"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        hit.rrf_score = 1.0  # type: ignore[misc]

    # V3 §3.1 新字段默认值（兼容旧构造）
    assert page.importance == 3
    assert page.access_count == 0
    assert page.last_accessed_at_ms is None
    op = MemoryOperationInput(action="create", scope="user", book_id=None)
    assert op.evidence_message_ids == ()
    assert op.importance is None
    evidence = MemoryEvidence(
        page_id="p1",
        version=1,
        message_id=7,
        quote="原话",
        created_at_ms=1000,
    )
    assert evidence.page_id == "p1"
    assert evidence.version == 1
    assert evidence.message_id == 7
    assert evidence.quote == "原话"
    assert evidence.created_at_ms == 1000
    with pytest.raises(dataclasses.FrozenInstanceError):
        evidence.quote = "改"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# D. InMemoryMemoryRepo：游标、组批与统计
# ---------------------------------------------------------------------------


def test_ingest_cursor_initial_value_idempotent_inserts_and_corpus_version() -> None:
    """锚点：memory-coding-spec §6.2 1 对账与游标（初始 -1；重复 (session_id, seq) 忽略；游标只增不减；corpus_version 仅新增时递增）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    assert repo.get_ingest_cursor("s1") == -1
    assert repo.get_corpus_version() == 0

    inserted = _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[
            _row("s1", 0, 1, "user", "user", "问一", book_id="book-A"),
            _row("s1", 1, 1, "assistant", "reply", "答一", book_id="book-A"),
        ],
        next_last_seq=5,
        now_ms=1000,
    )
    assert inserted == 2
    assert repo.get_ingest_cursor("s1") == 5
    assert repo.get_corpus_version() == 1

    duplicate = _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[
            _row("s1", 1, 1, "assistant", "reply", "答一重复", book_id="book-A"),
            _row("s1", 2, 2, "user", "user", "问二", book_id="book-A"),
        ],
        next_last_seq=9,
        now_ms=2000,
    )
    assert duplicate == 1
    assert repo.get_ingest_cursor("s1") == 9
    assert repo.get_corpus_version() == 2

    no_new_rows = _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[_row("s1", 2, 2, "user", "user", "问二重复", book_id="book-A")],
        next_last_seq=20,
        now_ms=3000,
    )
    assert no_new_rows == 0
    assert repo.get_corpus_version() == 2

    older_cursor = _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[_row("s1", 3, 3, "user", "user", "问三", book_id="book-A")],
        next_last_seq=2,
        now_ms=4000,
    )
    assert older_cursor == 1
    assert repo.get_ingest_cursor("s1") == 9
    assert repo.get_corpus_version() == 3

    messages = _fetch_all(repo, "book-A")
    assert len(messages) == 4
    assert [m.seq for m in messages] == [0, 1, 2, 3]
    assert messages[1].content == "答一"
    assert repo.get_ingest_cursor("other-session") == -1


def test_count_unprocessed_closed_turns_groups_by_book_distinct_turns_and_kind() -> None:
    """锚点：memory-coding-spec §6.2 2（按 book_id 统计 DISTINCT (session_id, turn_index)，只算 user/reply；仅 progress 回合不计）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    # book-A: s1 两个回合，s2 一个回合 -> 3
    _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[
            _row("s1", 0, 1, "user", "user", "a1", book_id="book-A"),
            _row("s1", 1, 1, "assistant", "reply", "a2", book_id="book-A"),
            _row("s1", 2, 2, "user", "user", "a3", book_id="book-A"),
            _row("s1", 3, 2, "assistant", "reply", "a4", book_id="book-A"),
            _row("s1", 4, 3, "assistant", "progress", "只有过程播报", book_id="book-A"),
        ],
        next_last_seq=4,
    )
    _insert(
        repo,
        session_id="s2",
        book_id="book-A",
        rows=[
            _row("s2", 0, 1, "user", "user", "b1", book_id="book-A"),
            _row("s2", 1, 1, "assistant", "reply", "b2", book_id="book-A"),
        ],
        next_last_seq=1,
    )
    # book-B: 只有一条 user 也算一个闭合回合 -> 1
    _insert(
        repo,
        session_id="s-book-b",
        book_id="book-B",
        rows=[_row("s-book-b", 0, 1, "user", "user", "c1", book_id="book-B")],
        next_last_seq=0,
    )
    # 未绑定书（None）: s3 两个回合 -> 2
    _insert(
        repo,
        session_id="s3",
        book_id=None,
        rows=[
            _row("s3", 0, 1, "user", "user", "d1"),
            _row("s3", 1, 1, "assistant", "reply", "d2"),
            _row("s3", 2, 2, "assistant", "reply", "d3"),
        ],
        next_last_seq=2,
    )

    counts = repo.count_unprocessed_closed_turns()
    assert counts.get("book-A") == 3
    assert counts.get("book-B") == 1
    assert counts.get(None) == 2
    assert counts.get("book-C", 0) == 0

    book_a_messages = _fetch_all(repo, "book-A")
    first_turn_ids = [m.id for m in book_a_messages if m.turn_index == 1 and m.session_id == "s1"]
    _apply(repo, [], message_ids_to_mark=first_turn_ids, now_ms=5000)
    counts_after = repo.count_unprocessed_closed_turns()
    assert counts_after.get("book-A") == 2
    assert counts_after.get("book-B") == 1
    assert counts_after.get(None) == 2


def test_fetch_unprocessed_batch_orders_by_turn_session_seq_and_isolates_book() -> None:
    """锚点：memory-coding-spec §6.2 2 fetch_unprocessed_batch（(turn_index, session_id, seq) 排序；不跨 book_id，None 只匹配 NULL）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    sa = "sa"
    sb = "sb"
    _insert(
        repo,
        session_id=sb,
        book_id="book-A",
        rows=[
            _row(sb, 0, 1, "user", "user", "sb-t1-u", book_id="book-A"),
            _row(sb, 1, 1, "assistant", "reply", "sb-t1-r", book_id="book-A"),
            _row(sb, 2, 2, "user", "user", "sb-t2-u", book_id="book-A"),
        ],
        next_last_seq=10,
    )
    _insert(
        repo,
        session_id=sa,
        book_id="book-A",
        rows=[
            _row(sa, 0, 1, "user", "user", "sa-t1-u", book_id="book-A"),
            _row(sa, 1, 1, "assistant", "reply", "sa-t1-r", book_id="book-A"),
            _row(sa, 2, 2, "user", "user", "sa-t2-u", book_id="book-A"),
        ],
        next_last_seq=7,
    )
    _insert(
        repo,
        session_id="s-other",
        book_id="book-B",
        rows=[_row("s-other", 0, 1, "user", "user", "book-b-u", book_id="book-B")],
        next_last_seq=3,
    )
    _insert(
        repo,
        session_id="s-none",
        book_id=None,
        rows=[_row("s-none", 0, 1, "user", "user", "none-book-u")],
        next_last_seq=4,
    )

    batch = _fetch_all(repo, "book-A")
    assert [(m.session_id, m.turn_index, m.seq, m.content) for m in batch] == [
        (sa, 1, 0, "sa-t1-u"),
        (sa, 1, 1, "sa-t1-r"),
        (sb, 1, 0, "sb-t1-u"),
        (sb, 1, 1, "sb-t1-r"),
        (sa, 2, 2, "sa-t2-u"),
        (sb, 2, 2, "sb-t2-u"),
    ]

    book_b = _fetch_all(repo, "book-B")
    assert [m.content for m in book_b] == ["book-b-u"]
    assert all(m.book_id == "book-B" for m in book_b)

    none_book = _fetch_all(repo, None)
    assert [m.content for m in none_book] == ["none-book-u"]
    assert none_book[0].book_id is None

    assert repo.get_ingest_cursor(sa) == 7
    assert repo.get_ingest_cursor(sb) == 10
    assert repo.get_ingest_cursor("s-other") == 3


def test_fetch_unprocessed_batch_keeps_whole_turn_groups_and_enforces_limits() -> None:
    """锚点：memory-coding-spec §6.2 2 fetch_unprocessed_batch（整回合组批不拆回合、max_messages/max_dialogue_chars 截断、首回合超限单独成批）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[
            _row("s1", 0, 1, "user", "user", "a" * 10, book_id="book-A"),
            _row("s1", 1, 1, "assistant", "progress", "p", book_id="book-A"),
            _row("s1", 2, 1, "assistant", "reply", "b" * 10, book_id="book-A"),
            _row("s1", 3, 2, "user", "user", "c" * 10, book_id="book-A"),
            _row("s1", 4, 2, "assistant", "reply", "d" * 10, book_id="book-A"),
        ],
        next_last_seq=4,
    )

    def fetch(max_messages: int, max_dialogue_chars: int) -> list[Any]:
        return repo.fetch_unprocessed_batch(
            book_id="book-A",
            max_messages=max_messages,
            max_dialogue_chars=max_dialogue_chars,
            context_per_message_chars=6000,
        )

    by_messages_limit = fetch(4, 1_000)
    assert [m.content for m in by_messages_limit] == ["a" * 10, "p", "b" * 10]
    assert {m.turn_index for m in by_messages_limit} == {1}

    fits_both_turns = fetch(5, 1_000)
    assert len(fits_both_turns) == 5
    assert [m.turn_index for m in fits_both_turns] == [1, 1, 1, 2, 2]

    oversized_first_turn = fetch(2, 1_000)
    assert [m.content for m in oversized_first_turn] == ["a" * 10, "p", "b" * 10]

    by_chars_limit = fetch(100, 30)
    assert [m.content for m in by_chars_limit] == ["a" * 10, "p", "b" * 10]

    fits_chars = fetch(100, 45)
    assert len(fits_chars) == 5

    first_turn_over_char_budget = fetch(100, 5)
    assert [m.content for m in first_turn_over_char_budget] == ["a" * 10, "p", "b" * 10]


def test_fetch_unprocessed_batch_includes_progress_and_returns_only_unprocessed() -> None:
    """锚点：memory-coding-spec §6.2 2（同回合 progress 一并返回并计入批次；只返回 memory_processed=0）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[
            _row("s1", 0, 1, "user", "user", "问题一", book_id="book-A"),
            _row("s1", 1, 1, "assistant", "progress", "先翻两处", book_id="book-A"),
            _row("s1", 2, 1, "assistant", "reply", "正式回复一", book_id="book-A"),
            _row("s1", 3, 2, "user", "user", "问题二", book_id="book-A"),
            _row("s1", 4, 2, "assistant", "reply", "正式回复二", book_id="book-A"),
        ],
        next_last_seq=4,
    )

    batch = _fetch_all(repo, "book-A")
    assert [(m.seq, m.role, m.kind, m.content) for m in batch] == [
        (0, "user", "user", "问题一"),
        (1, "assistant", "progress", "先翻两处"),
        (2, "assistant", "reply", "正式回复一"),
        (3, "user", "user", "问题二"),
        (4, "assistant", "reply", "正式回复二"),
    ]
    assert all(m.memory_processed == 0 for m in batch)

    turn_one_user = batch[0].id
    _apply(repo, [], message_ids_to_mark=[turn_one_user], now_ms=6000)
    remaining = _fetch_all(repo, "book-A")
    assert [m.content for m in remaining] == ["先翻两处", "正式回复一", "问题二", "正式回复二"]
    processed = repo.get_conversations_by_ids([turn_one_user])
    assert len(processed) == 1 and processed[0].memory_processed == 1


# ---------------------------------------------------------------------------
# E. InMemoryMemoryRepo：apply_extraction_result 原子事务与保护
# ---------------------------------------------------------------------------


def test_apply_extraction_result_create_marks_given_messages_and_records_revision() -> None:
    """锚点：memory-coding-spec §6.2 2 apply_extraction_result create 分支（version=1/auto/active、b_auto/create 修订、只翻传入 id、progress 一起翻、返回页列表）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo, WikiPage

    repo = InMemoryMemoryRepo()
    _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[
            _row("s1", 0, 1, "user", "user", "我喜欢对照分析", book_id="book-A"),
            _row("s1", 1, 1, "assistant", "progress", "先翻两处", book_id="book-A"),
            _row("s1", 2, 1, "assistant", "reply", "我们来对照", book_id="book-A"),
            _row("s1", 3, 2, "user", "user", "第二问", book_id="book-A"),
            _row("s1", 4, 2, "assistant", "reply", "第二答", book_id="book-A"),
        ],
        next_last_seq=4,
    )
    seeded = _fetch_all(repo, "book-A")
    turn_one_ids = [m.id for m in seeded if m.turn_index == 1]
    turn_two_ids = [m.id for m in seeded if m.turn_index == 2]
    assert len(turn_one_ids) == 3 and len(turn_two_ids) == 2

    body = "## 读者看法\n- 喜欢对照式分析\n- 对周伯通有微词"
    pages = _apply(
        repo,
        [
            _op(
                "create",
                scope="book",
                book_id="book-A",
                title="周伯通的理解",
                summary="读者对周伯通有微词，喜欢对照分析",
                body_markdown=body,
            )
        ],
        message_ids_to_mark=turn_one_ids,
        now_ms=7000,
    )
    assert len(pages) == 1
    page = pages[0]
    assert isinstance(page, WikiPage)
    assert isinstance(page.id, str) and page.id != ""
    assert page.scope == "book"
    assert page.book_id == "book-A"
    assert page.title == "周伯通的理解"
    assert page.summary == "读者对周伯通有微词，喜欢对照分析"
    assert page.body_markdown == body
    assert page.origin == "auto"
    assert page.status == "active"
    assert page.version == 1
    assert page.created_at_ms == 7000
    assert page.updated_at_ms == 7000

    revisions = repo.list_recent_revisions(page_id=page.id, limit=10)
    assert len(revisions) == 1
    revision = revisions[0]
    assert revision.page_id == page.id
    assert revision.version == 1
    assert revision.action == "create"
    assert revision.actor == "b_auto"
    assert revision.snapshot_title == "周伯通的理解"
    assert revision.snapshot_summary == page.summary
    assert revision.snapshot_body == body
    assert revision.created_at_ms == 7000

    marked = repo.get_conversations_by_ids(turn_one_ids)
    assert len(marked) == 3
    assert all(m.memory_processed == 1 for m in marked)
    unmarked = repo.get_conversations_by_ids(turn_two_ids)
    assert len(unmarked) == 2
    assert all(m.memory_processed == 0 for m in unmarked)
    assert repo.count_unprocessed_closed_turns().get("book-A") == 1

    second = _apply(
        repo,
        [
            _op(
                "create",
                scope="user",
                book_id=None,
                title="跨书阅读偏好",
                summary="喜欢对照分析",
                body_markdown="读者偏好对照式分析。",
            )
        ],
        message_ids_to_mark=[],
        now_ms=8000,
    )
    assert len(second) == 1
    user_page = second[0]
    assert user_page.id != page.id
    assert user_page.scope == "user"
    assert user_page.book_id is None
    assert user_page.origin == "auto"
    assert user_page.status == "active"
    assert user_page.version == 1
    assert user_page.updated_at_ms == 8000
    assert [m.memory_processed for m in repo.get_conversations_by_ids(turn_two_ids)] == [0, 0]


def test_apply_extraction_result_empty_operations_still_marks_messages() -> None:
    """锚点：memory-coding-spec §6.2 2（operations=[] 合法成功：不建页、仍把指定消息翻 1）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[
            _row("s1", 0, 1, "user", "user", "问题", book_id="book-A"),
            _row("s1", 1, 1, "assistant", "reply", "回复", book_id="book-A"),
        ],
        next_last_seq=1,
    )
    ids = [m.id for m in _fetch_all(repo, "book-A")]
    result = _apply(repo, [], message_ids_to_mark=ids, now_ms=9000)
    assert result == []
    marked = repo.get_conversations_by_ids(ids)
    assert [m.memory_processed for m in marked] == [1, 1]
    assert repo.count_unprocessed_closed_turns().get("book-A", 0) == 0
    pages, total = repo.list_wiki_pages(scope=None, status=None, limit=100, offset=0)
    assert pages == [] and total == 0


def test_apply_extraction_result_explicit_pages_are_protected_and_batch_rolls_back() -> None:
    """锚点：memory-coding-spec §6.2 2a/§13.2 事务与 wiki（update/retire explicit 抛保护异常，整批合法 create 回滚、消息仍为 0）。"""
    from bookfriend.novel_app.memory.repo import (
        InMemoryMemoryRepo,
        MemoryRepoProtectedError,
    )

    repo = InMemoryMemoryRepo()
    _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[
            _row("s1", 0, 1, "user", "user", "请记住我喜欢对照式分析", book_id="book-A"),
            _row("s1", 1, 1, "assistant", "reply", "好的，我记住了", book_id="book-A"),
        ],
        next_last_seq=1,
    )
    message_ids = [m.id for m in _fetch_all(repo, "book-A")]

    explicit_page, created = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="用户明确约定",
        summary="对照式分析",
        body_markdown="读者明确要求记住：喜欢对照式分析。",
        now_ms=1000,
    )
    assert created is True
    assert explicit_page.origin == "explicit"

    update_ops = [
        _op(
            "create",
            scope="book",
            book_id="book-A",
            title="同批合法新建页",
            summary="不应写入",
            body_markdown="不应写入",
        ),
        _op(
            "update",
            scope="book",
            book_id="book-A",
            target_page_id=explicit_page.id,
            title="篡改标题",
            summary="篡改摘要",
            body_markdown="篡改正文",
        ),
    ]
    with pytest.raises(MemoryRepoProtectedError):
        _apply(
            repo,
            update_ops,
            expected_versions={explicit_page.id: explicit_page.version},
            message_ids_to_mark=message_ids,
            now_ms=2000,
        )

    pages, total = repo.list_wiki_pages(scope=None, status=None, limit=100, offset=0)
    assert total == 1
    assert [p.id for p in pages] == [explicit_page.id]
    current = repo.get_page(explicit_page.id, current_book_id="book-A")
    assert current.version == 1
    assert current.origin == "explicit"
    assert current.body_markdown == "读者明确要求记住：喜欢对照式分析。"
    still_unprocessed = repo.get_conversations_by_ids(message_ids)
    assert [m.memory_processed for m in still_unprocessed] == [0, 0]
    assert repo.count_unprocessed_closed_turns().get("book-A") == 1

    retire_ops = [
        _op(
            "create",
            scope="user",
            book_id=None,
            title="另一条合法新建页",
            summary="不应写入",
            body_markdown="不应写入",
        ),
        _op(
            "retire",
            scope="book",
            book_id="book-A",
            target_page_id=explicit_page.id,
            reason="试图废止显式页",
        ),
    ]
    with pytest.raises(MemoryRepoProtectedError):
        _apply(
            repo,
            retire_ops,
            expected_versions={explicit_page.id: explicit_page.version},
            message_ids_to_mark=message_ids,
            now_ms=3000,
        )

    pages_after, total_after = repo.list_wiki_pages(scope=None, status=None, limit=100, offset=0)
    assert total_after == 1
    assert [p.id for p in pages_after] == [explicit_page.id]
    assert repo.get_page(explicit_page.id, current_book_id="book-A").status == "active"
    assert [m.memory_processed for m in repo.get_conversations_by_ids(message_ids)] == [0, 0]
    assert repo.count_unprocessed_closed_turns().get("book-A") == 1


def test_apply_extraction_result_stale_expected_version_conflict_rolls_back() -> None:
    """锚点：memory-coding-spec §6.2 2a / §13.2（expected_versions 过期抛 MemoryRepoConflictError，整批 create 与消息翻转回滚）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo, MemoryRepoConflictError

    repo = InMemoryMemoryRepo()
    _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[
            _row("s1", 0, 1, "user", "user", "第一回合问", book_id="book-A"),
            _row("s1", 1, 1, "assistant", "reply", "第一回合答", book_id="book-A"),
            _row("s1", 2, 2, "user", "user", "第二回合问", book_id="book-A"),
            _row("s1", 3, 2, "assistant", "reply", "第二回合答", book_id="book-A"),
        ],
        next_last_seq=3,
    )
    seeded = _fetch_all(repo, "book-A")
    first_ids = [m.id for m in seeded if m.turn_index == 1]
    second_ids = [m.id for m in seeded if m.turn_index == 2]

    created = _apply(
        repo,
        [
            _op(
                "create",
                scope="book",
                book_id="book-A",
                title="原始页",
                summary="原始摘要",
                body_markdown="原始正文",
            )
        ],
        message_ids_to_mark=first_ids,
        now_ms=5000,
    )[0]

    with pytest.raises(MemoryRepoConflictError):
        _apply(
            repo,
            [
                _op(
                    "create",
                    scope="book",
                    book_id="book-A",
                    title="过期冲突时不应存在",
                    summary="不该写入",
                    body_markdown="不该写入",
                ),
                _op(
                    "update",
                    scope="book",
                    book_id="book-A",
                    target_page_id=created.id,
                    title="更新标题",
                    summary="更新摘要",
                    body_markdown="更新正文",
                ),
            ],
            expected_versions={created.id: created.version - 1},
            message_ids_to_mark=second_ids,
            now_ms=6000,
        )

    pages, total = repo.list_wiki_pages(scope=None, status=None, limit=100, offset=0)
    assert total == 1
    assert [p.id for p in pages] == [created.id]
    current = repo.get_page(created.id, current_book_id="book-A")
    assert current.version == 1
    assert current.title == "原始页"
    assert current.body_markdown == "原始正文"
    assert [m.memory_processed for m in repo.get_conversations_by_ids(second_ids)] == [0, 0]
    assert [m.memory_processed for m in repo.get_conversations_by_ids(first_ids)] == [1, 1]


def test_apply_extraction_result_conflicts_on_missing_retired_or_scope_mismatch() -> None:
    """锚点：memory-coding-spec §6.2 2a/2c（目标不存在/已 retired/scope-book_id 不一致抛 MemoryRepoConflictError，整批回滚）。"""
    from bookfriend.novel_app.memory.repo import (
        InMemoryMemoryRepo,
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
    )

    repo = InMemoryMemoryRepo()
    _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[_row("s1", 0, 1, "user", "user", "给目标页留消息", book_id="book-A")],
        next_last_seq=0,
    )
    seed_message = _fetch_all(repo, "book-A")[0]

    book_page = _apply(
        repo,
        [
            _op(
                "create",
                scope="book",
                book_id="book-A",
                title="本书页",
                summary="摘要",
                body_markdown="正文",
            )
        ],
        message_ids_to_mark=[seed_message.id],
        now_ms=5000,
    )[0]

    with pytest.raises(MemoryRepoConflictError):
        _apply(
            repo,
            [
                _op(
                    "update",
                    scope="book",
                    book_id="book-A",
                    target_page_id="no-such-page-id",
                    title="改",
                    summary="改",
                    body_markdown="改",
                )
            ],
            expected_versions={"no-such-page-id": 1},
            now_ms=6000,
        )

    with pytest.raises(MemoryRepoConflictError):
        _apply(
            repo,
            [
                _op(
                    "retire",
                    scope="book",
                    book_id="book-A",
                    target_page_id="no-such-page-id",
                    reason="不存在",
                )
            ],
            expected_versions={"no-such-page-id": 1},
            now_ms=6000,
        )

    mismatch_scope = [
        _op(
            "create",
            scope="book",
            book_id="book-A",
            title="作用域不一致时的合法新建页",
            summary="不应存在",
            body_markdown="不应存在",
        ),
        _op(
            "update",
            scope="user",
            book_id=None,
            target_page_id=book_page.id,
            title="试图改成 user 页",
            summary="改",
            body_markdown="改",
        ),
    ]
    with pytest.raises(MemoryRepoConflictError):
        _apply(
            repo,
            mismatch_scope,
            expected_versions={book_page.id: 1},
            now_ms=7000,
        )

    mismatch_book = [
        _op(
            "update",
            scope="book",
            book_id="book-B",
            target_page_id=book_page.id,
            title="试图换书",
            summary="改",
            body_markdown="改",
        )
    ]
    with pytest.raises(MemoryRepoConflictError):
        _apply(repo, mismatch_book, expected_versions={book_page.id: 1}, now_ms=8000)

    mismatch_retire = [
        _op(
            "retire",
            scope="book",
            book_id="book-B",
            target_page_id=book_page.id,
            reason="试图跨书废止",
        )
    ]
    with pytest.raises(MemoryRepoConflictError):
        _apply(repo, mismatch_retire, expected_versions={book_page.id: 1}, now_ms=8000)

    pages, total = repo.list_wiki_pages(scope=None, status=None, limit=100, offset=0)
    assert total == 1
    current = repo.get_page(book_page.id, current_book_id="book-A")
    assert current.version == 1
    assert current.title == "本书页"
    assert current.scope == "book" and current.book_id == "book-A"
    assert current.status == "active"

    _apply(
        repo,
        [
            _op(
                "retire",
                scope="book",
                book_id="book-A",
                target_page_id=book_page.id,
                reason="正常废止",
            )
        ],
        expected_versions={book_page.id: 1},
        now_ms=9000,
    )
    with pytest.raises(MemoryPageNotFoundError):
        repo.get_page(book_page.id, current_book_id="book-A")

    for ops, versions in (
        (
            [
                _op(
                    "update",
                    scope="book",
                    book_id="book-A",
                    target_page_id=book_page.id,
                    title="已废止不可更新",
                    summary="改",
                    body_markdown="改",
                )
            ],
            {book_page.id: 2},
        ),
        (
            [
                _op(
                    "retire",
                    scope="book",
                    book_id="book-A",
                    target_page_id=book_page.id,
                    reason="已废止不可重复废止",
                )
            ],
            {book_page.id: 2},
        ),
    ):
        with pytest.raises(MemoryRepoConflictError):
            _apply(repo, ops, expected_versions=versions, now_ms=10000)

    still_retired = repo.list_wiki_pages(scope="book", status="retired", limit=10, offset=0)
    assert still_retired[1] == 1
    assert still_retired[0][0].version == 2


def test_apply_extraction_result_update_and_retire_versions_and_revisions() -> None:
    """锚点：memory-coding-spec §6.2 2c/2d（update version+1、retire 软废止 version+1 并记录 reason，修订留档）。"""
    from bookfriend.novel_app.memory.repo import (
        InMemoryMemoryRepo,
        MemoryPageNotFoundError,
    )

    repo = InMemoryMemoryRepo()
    _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[
            _row("s1", 0, 1, "user", "user", "先建页", book_id="book-A"),
            _row("s1", 1, 1, "assistant", "reply", "好", book_id="book-A"),
        ],
        next_last_seq=1,
    )
    ids = [m.id for m in _fetch_all(repo, "book-A")]
    created = _apply(
        repo,
        [
            _op(
                "create",
                scope="book",
                book_id="book-A",
                title="初始标题",
                summary="初始摘要",
                body_markdown="初始正文",
            )
        ],
        message_ids_to_mark=ids,
        now_ms=5000,
    )[0]

    updated_pages = _apply(
        repo,
        [
            _op(
                "update",
                scope="book",
                book_id="book-A",
                target_page_id=created.id,
                title="更新后标题",
                summary="更新后摘要",
                body_markdown="更新后正文",
            )
        ],
        expected_versions={created.id: 1},
        message_ids_to_mark=[],
        now_ms=7000,
    )
    assert len(updated_pages) == 1
    updated = updated_pages[0]
    assert updated.id == created.id
    assert updated.version == 2
    assert updated.title == "更新后标题"
    assert updated.summary == "更新后摘要"
    assert updated.body_markdown == "更新后正文"
    assert updated.origin == "auto"
    assert updated.status == "active"
    assert updated.created_at_ms == 5000
    assert updated.updated_at_ms == 7000

    revisions = repo.list_recent_revisions(page_id=created.id, limit=10)
    assert len(revisions) == 2
    create_revs = [r for r in revisions if r.action == "create"]
    update_revs = [r for r in revisions if r.action == "update"]
    assert len(create_revs) == 1 and len(update_revs) == 1
    assert create_revs[0].version == 1
    assert create_revs[0].actor == "b_auto"
    assert create_revs[0].snapshot_title == "初始标题"
    assert create_revs[0].snapshot_body == "初始正文"
    assert update_revs[0].version == 2
    assert update_revs[0].actor == "b_auto"
    assert update_revs[0].snapshot_title == "更新后标题"
    assert update_revs[0].snapshot_summary == "更新后摘要"
    assert update_revs[0].snapshot_body == "更新后正文"
    assert update_revs[0].created_at_ms == 7000

    _apply(
        repo,
        [
            _op(
                "retire",
                scope="book",
                book_id="book-A",
                target_page_id=created.id,
                reason="读者已否定旧看法",
            )
        ],
        expected_versions={created.id: 2},
        message_ids_to_mark=[],
        now_ms=9000,
    )
    with pytest.raises(MemoryPageNotFoundError):
        repo.get_page(created.id, current_book_id="book-A")
    assert repo.list_active_pages(scope="book", book_id="book-A") == []

    retired_pages, retired_total = repo.list_wiki_pages(
        scope="book", status="retired", limit=10, offset=0
    )
    assert retired_total == 1
    retired = retired_pages[0]
    assert retired.id == created.id
    assert retired.status == "retired"
    assert retired.version == 3
    assert retired.updated_at_ms == 9000

    all_revisions = repo.list_recent_revisions(page_id=created.id, limit=10)
    assert len(all_revisions) == 3
    retire_revs = [r for r in all_revisions if r.action == "retire"]
    assert len(retire_revs) == 1
    assert retire_revs[0].version == 3
    assert retire_revs[0].actor == "b_auto"
    assert retire_revs[0].reason == "读者已否定旧看法"
    assert retire_revs[0].snapshot_body == "更新后正文"
    assert retire_revs[0].created_at_ms == 9000


def test_apply_extraction_result_unknown_message_id_conflicts_and_duplicates_are_deduped() -> None:
    """锚点：memory-coding-spec §6.2 2e（message_ids_to_mark 含不存在 id 抛冲突并回滚；重复 id 去重后成功）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo, MemoryRepoConflictError

    repo = InMemoryMemoryRepo()
    _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[
            _row("s1", 0, 1, "user", "user", "问题", book_id="book-A"),
            _row("s1", 1, 1, "assistant", "reply", "回复", book_id="book-A"),
        ],
        next_last_seq=1,
    )
    ids = [m.id for m in _fetch_all(repo, "book-A")]

    with pytest.raises(MemoryRepoConflictError):
        _apply(
            repo,
            [
                _op(
                    "create",
                    scope="book",
                    book_id="book-A",
                    title="不应存在的页",
                    summary="摘要",
                    body_markdown="正文",
                )
            ],
            message_ids_to_mark=[ids[0], 987654321],
            now_ms=5000,
        )

    pages, total = repo.list_wiki_pages(scope=None, status=None, limit=100, offset=0)
    assert total == 0 and pages == []
    assert [m.memory_processed for m in repo.get_conversations_by_ids(ids)] == [0, 0]

    created = _apply(
        repo,
        [
            _op(
                "create",
                scope="book",
                book_id="book-A",
                title="去重后合法页",
                summary="摘要",
                body_markdown="正文",
            )
        ],
        message_ids_to_mark=[ids[0], ids[1], ids[0]],
        now_ms=6000,
    )
    assert len(created) == 1
    assert [m.memory_processed for m in repo.get_conversations_by_ids(ids)] == [1, 1]


# ---------------------------------------------------------------------------
# F. InMemoryMemoryRepo：explicit_upsert 与读接口
# ---------------------------------------------------------------------------


def test_explicit_upsert_creates_then_merges_same_scope_book_title() -> None:
    """锚点：memory-coding-spec §6.2 3 / §13.2（同名同作用域自动合并：同 id、created=False、origin=explicit、version=2、explicit_tool 修订）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo, WikiPage

    repo = InMemoryMemoryRepo()
    page, created = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="读者口味",
        summary="喜欢对照分析",
        body_markdown="正文一",
        now_ms=1000,
    )
    assert created is True
    assert isinstance(page, WikiPage)
    assert isinstance(page.id, str) and page.id != ""
    assert page.scope == "book"
    assert page.book_id == "book-A"
    assert page.origin == "explicit"
    assert page.status == "active"
    assert page.version == 1
    assert page.title == "读者口味"
    assert page.summary == "喜欢对照分析"
    assert page.body_markdown == "正文一"
    assert page.created_at_ms == 1000
    assert page.updated_at_ms == 1000

    revisions = repo.list_recent_revisions(page_id=page.id, limit=10)
    assert len(revisions) == 1
    assert revisions[0].actor == "explicit_tool"
    assert revisions[0].action == "create"
    assert revisions[0].version == 1
    assert revisions[0].snapshot_body == "正文一"
    assert revisions[0].created_at_ms == 1000

    merged, created_again = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="读者口味",
        summary="更新后的摘要",
        body_markdown="正文二",
        now_ms=2000,
    )
    assert created_again is False
    assert merged.id == page.id
    assert merged.version == 2
    assert merged.origin == "explicit"
    assert merged.status == "active"
    assert merged.title == "读者口味"
    assert merged.summary == "更新后的摘要"
    assert merged.body_markdown == "正文二"
    assert merged.created_at_ms == 1000
    assert merged.updated_at_ms == 2000

    merged_revisions = repo.list_recent_revisions(page_id=page.id, limit=10)
    assert len(merged_revisions) == 2
    update_revs = [r for r in merged_revisions if r.action == "update"]
    assert len(update_revs) == 1
    assert update_revs[0].actor == "explicit_tool"
    assert update_revs[0].version == 2
    assert update_revs[0].snapshot_body == "正文二"
    assert update_revs[0].created_at_ms == 2000

    other_book, created_other_book = repo.explicit_upsert(
        scope="book",
        book_id="book-B",
        target_page_id=None,
        title="读者口味",
        summary="s",
        body_markdown="b",
        now_ms=3000,
    )
    assert created_other_book is True
    assert other_book.id != page.id
    assert other_book.version == 1
    assert other_book.book_id == "book-B"

    user_page, created_user = repo.explicit_upsert(
        scope="user",
        book_id=None,
        target_page_id=None,
        title="读者口味",
        summary="s",
        body_markdown="b",
        now_ms=3000,
    )
    assert created_user is True
    assert user_page.id != page.id
    assert user_page.scope == "user"
    assert user_page.book_id is None
    assert user_page.version == 1


def test_explicit_upsert_target_page_upgrades_auto_to_explicit_and_protects_it() -> None:
    """锚点：memory-coding-spec §6.2 3 / §10.3（target_page_id 更新自动页升级 explicit；升级后 B 不可修改/废止）。"""
    from bookfriend.novel_app.memory.repo import (
        InMemoryMemoryRepo,
        MemoryRepoProtectedError,
    )

    repo = InMemoryMemoryRepo()
    auto_by_title = _apply(
        repo,
        [
            _op(
                "create",
                scope="book",
                book_id="book-A",
                title="自动页标题",
                summary="自动摘要",
                body_markdown="自动正文",
            )
        ],
        now_ms=1000,
    )[0]
    merged, created = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="自动页标题",
        summary="显式摘要",
        body_markdown="显式正文",
        now_ms=2000,
    )
    assert created is False
    assert merged.id == auto_by_title.id
    assert merged.version == 2
    assert merged.origin == "explicit"
    assert merged.body_markdown == "显式正文"

    auto_by_id = _apply(
        repo,
        [
            _op(
                "create",
                scope="book",
                book_id="book-A",
                title="自动页二",
                summary="自动摘要二",
                body_markdown="自动正文二",
            )
        ],
        now_ms=3000,
    )[0]
    updated, created_by_id = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=auto_by_id.id,
        title="显式改名",
        summary="显式摘要二",
        body_markdown="显式正文二",
        now_ms=4000,
    )
    assert created_by_id is False
    assert updated.id == auto_by_id.id
    assert updated.version == 2
    assert updated.origin == "explicit"
    assert updated.title == "显式改名"
    assert updated.body_markdown == "显式正文二"

    with pytest.raises(MemoryRepoProtectedError):
        _apply(
            repo,
            [
                _op(
                    "retire",
                    scope="book",
                    book_id="book-A",
                    target_page_id=updated.id,
                    reason="升级 explicit 后不可废止",
                )
            ],
            expected_versions={updated.id: updated.version},
            now_ms=5000,
        )
    current = repo.get_page(updated.id, current_book_id="book-A")
    assert current.status == "active"
    assert current.version == 2


def test_explicit_upsert_rejects_missing_retired_and_scope_mismatched_targets() -> None:
    """锚点：memory-coding-spec §6.2 3（target 不存在/已废止抛 MemoryPageNotFoundError；scope/book_id 不一致抛 MemoryRepoConflictError）。"""
    from bookfriend.novel_app.memory.repo import (
        InMemoryMemoryRepo,
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
    )

    repo = InMemoryMemoryRepo()
    with pytest.raises(MemoryPageNotFoundError):
        repo.explicit_upsert(
            scope="book",
            book_id="book-A",
            target_page_id="missing-page-id",
            title="t",
            summary="s",
            body_markdown="b",
            now_ms=1000,
        )

    retired_source = _apply(
        repo,
        [
            _op(
                "create",
                scope="book",
                book_id="book-A",
                title="将被废止",
                summary="s",
                body_markdown="b",
            )
        ],
        now_ms=1000,
    )[0]
    _apply(
        repo,
        [
            _op(
                "retire",
                scope="book",
                book_id="book-A",
                target_page_id=retired_source.id,
                reason="废止",
            )
        ],
        expected_versions={retired_source.id: 1},
        now_ms=2000,
    )
    with pytest.raises(MemoryPageNotFoundError):
        repo.explicit_upsert(
            scope="book",
            book_id="book-A",
            target_page_id=retired_source.id,
            title="t",
            summary="s",
            body_markdown="b",
            now_ms=3000,
        )

    same_title_new, created_new = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="将被废止",
        summary="新页",
        body_markdown="新正文",
        now_ms=3500,
    )
    assert created_new is True
    assert same_title_new.id != retired_source.id

    user_page, _ = repo.explicit_upsert(
        scope="user",
        book_id=None,
        target_page_id=None,
        title="用户页",
        summary="s",
        body_markdown="b",
        now_ms=4000,
    )
    book_page, _ = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="本书页",
        summary="s",
        body_markdown="b",
        now_ms=4000,
    )

    mismatches = [
        dict(scope="book", book_id="book-A", target_page_id=user_page.id),
        dict(scope="user", book_id=None, target_page_id=book_page.id),
        dict(scope="book", book_id="book-B", target_page_id=book_page.id),
    ]
    for mismatch in mismatches:
        with pytest.raises(MemoryRepoConflictError):
            repo.explicit_upsert(
                title="改",
                summary="改",
                body_markdown="改",
                now_ms=5000,
                **mismatch,
            )

    unchanged_book = repo.get_page(book_page.id, current_book_id="book-A")
    assert unchanged_book.version == 1
    assert unchanged_book.title == "本书页"
    unchanged_user = repo.get_page(user_page.id, current_book_id=None)
    assert unchanged_user.version == 1
    assert unchanged_user.title == "用户页"


def test_get_page_enforces_scope_status_and_book_boundary() -> None:
    """锚点：memory-coding-spec §6.2 2 get_page（不存在/已 retired 抛 MemoryPageNotFoundError；book 页跨书或 current_book_id=None 不可读；user 页任意 current_book_id 可读）。"""
    from bookfriend.novel_app.memory.repo import (
        InMemoryMemoryRepo,
        MemoryPageNotFoundError,
    )

    repo = InMemoryMemoryRepo()
    user_page, _ = repo.explicit_upsert(
        scope="user",
        book_id=None,
        target_page_id=None,
        title="跨书偏好",
        summary="s",
        body_markdown="b",
        now_ms=1000,
    )
    book_page, _ = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="本书页",
        summary="s",
        body_markdown="b",
        now_ms=1000,
    )
    assert repo.get_page(user_page.id, current_book_id=None).id == user_page.id
    assert repo.get_page(user_page.id, current_book_id="book-A").id == user_page.id
    assert repo.get_page(user_page.id, current_book_id="book-B").id == user_page.id
    assert repo.get_page(book_page.id, current_book_id="book-A").id == book_page.id

    with pytest.raises(MemoryPageNotFoundError):
        repo.get_page(book_page.id, current_book_id=None)
    with pytest.raises(MemoryPageNotFoundError):
        repo.get_page(book_page.id, current_book_id="book-B")
    with pytest.raises(MemoryPageNotFoundError):
        repo.get_page("missing-page-id", current_book_id="book-A")

    auto_retired = _apply(
        repo,
        [
            _op(
                "create",
                scope="book",
                book_id="book-A",
                title="自动废止页",
                summary="s",
                body_markdown="b",
            )
        ],
        now_ms=2000,
    )[0]
    _apply(
        repo,
        [
            _op(
                "retire",
                scope="book",
                book_id="book-A",
                target_page_id=auto_retired.id,
                reason="废止",
            )
        ],
        expected_versions={auto_retired.id: 1},
        now_ms=3000,
    )
    with pytest.raises(MemoryPageNotFoundError):
        repo.get_page(auto_retired.id, current_book_id="book-A")


def test_list_active_pages_and_pages_for_index_order_and_limits() -> None:
    """锚点：memory-coding-spec §6.2 2 list_active_pages/list_pages_for_index（status=active、scope/book 过滤、updated_at_ms DESC, id ASC、max_user/max_book、current_book_id=None 时 book 组为空）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo, WikiPage

    repo = InMemoryMemoryRepo()

    def make(scope: str, book_id: str | None, title: str, now_ms: int) -> WikiPage:
        page, _ = repo.explicit_upsert(
            scope=scope,
            book_id=book_id,
            target_page_id=None,
            title=title,
            summary="s",
            body_markdown="b",
            now_ms=now_ms,
        )
        return page

    user_one = make("user", None, "u1", 1000)
    user_two = make("user", None, "u2", 3000)
    user_three = make("user", None, "u3", 3000)
    book_a_one = make("book", "book-A", "ba1", 2000)
    book_a_two = make("book", "book-A", "ba2", 2000)
    book_b_one = make("book", "book-B", "bb1", 5000)

    auto_retired = _apply(
        repo,
        [
            _op(
                "create",
                scope="book",
                book_id="book-A",
                title="已废止页",
                summary="s",
                body_markdown="b",
            )
        ],
        now_ms=9000,
    )[0]
    _apply(
        repo,
        [
            _op(
                "retire",
                scope="book",
                book_id="book-A",
                target_page_id=auto_retired.id,
                reason="废止",
            )
        ],
        expected_versions={auto_retired.id: 1},
        now_ms=9500,
    )

    def ordered(pages: list[WikiPage]) -> list[str]:
        return [p.id for p in sorted(pages, key=lambda p: (-p.updated_at_ms, p.id))]

    user_active = repo.list_active_pages(scope="user", book_id=None)
    assert all(isinstance(p, WikiPage) for p in user_active)
    assert {p.id for p in user_active} == {user_one.id, user_two.id, user_three.id}
    assert [p.id for p in user_active] == ordered([user_one, user_two, user_three])
    assert user_two.updated_at_ms == user_three.updated_at_ms

    book_a_active = repo.list_active_pages(scope="book", book_id="book-A")
    assert [p.id for p in book_a_active] == ordered([book_a_one, book_a_two])
    assert all(p.scope == "book" and p.book_id == "book-A" for p in book_a_active)
    assert auto_retired.id not in {p.id for p in book_a_active}

    book_b_active = repo.list_active_pages(scope="book", book_id="book-B")
    assert [p.id for p in book_b_active] == [book_b_one.id]

    index_user, index_book = repo.list_pages_for_index(
        current_book_id="book-A", max_user=20, max_book=30
    )
    assert [p.id for p in index_user] == ordered([user_one, user_two, user_three])
    assert [p.id for p in index_book] == ordered([book_a_one, book_a_two])

    limited_user, limited_book = repo.list_pages_for_index(
        current_book_id="book-A", max_user=2, max_book=1
    )
    assert [p.id for p in limited_user] == ordered([user_one, user_two, user_three])[:2]
    assert [p.id for p in limited_book] == ordered([book_a_one, book_a_two])[:1]

    none_user, none_book = repo.list_pages_for_index(
        current_book_id=None, max_user=20, max_book=30
    )
    assert [p.id for p in none_user] == ordered([user_one, user_two, user_three])
    assert none_book == []


def test_list_wiki_pages_filters_totals_and_pagination() -> None:
    """锚点：memory-coding-spec §6.2 5 list_wiki_pages（scope/status 过滤、total 精确、limit/offset 分页无重无漏）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()

    def make(scope: str, book_id: str | None, title: str, now_ms: int):
        page, _ = repo.explicit_upsert(
            scope=scope,
            book_id=book_id,
            target_page_id=None,
            title=title,
            summary="s",
            body_markdown="b",
            now_ms=now_ms,
        )
        return page

    user_active_one = make("user", None, "ua1", 1000)
    user_active_two = make("user", None, "ua2", 2000)
    book_a_one = make("book", "book-A", "ba1", 3000)
    book_a_two = make("book", "book-A", "ba2", 4000)
    book_b_one = make("book", "book-B", "bb1", 5000)

    auto_retired = _apply(
        repo,
        [
            _op(
                "create",
                scope="user",
                book_id=None,
                title="ur1",
                summary="s",
                body_markdown="b",
            )
        ],
        now_ms=6000,
    )[0]
    _apply(
        repo,
        [
            _op(
                "retire",
                scope="user",
                book_id=None,
                target_page_id=auto_retired.id,
                reason="废止",
            )
        ],
        expected_versions={auto_retired.id: 1},
        now_ms=7000,
    )

    all_ids = {
        user_active_one.id,
        user_active_two.id,
        book_a_one.id,
        book_a_two.id,
        book_b_one.id,
        auto_retired.id,
    }

    pages, total = repo.list_wiki_pages(scope=None, status=None, limit=100, offset=0)
    assert total == 6
    assert {p.id for p in pages} == all_ids

    user_pages, user_total = repo.list_wiki_pages(scope="user", status=None, limit=100, offset=0)
    assert user_total == 3
    assert {p.id for p in user_pages} == {
        user_active_one.id,
        user_active_two.id,
        auto_retired.id,
    }
    assert all(p.scope == "user" for p in user_pages)

    active_pages, active_total = repo.list_wiki_pages(
        scope=None, status="active", limit=100, offset=0
    )
    assert active_total == 5
    assert {p.id for p in active_pages} == all_ids - {auto_retired.id}
    assert all(p.status == "active" for p in active_pages)

    book_active_pages, book_active_total = repo.list_wiki_pages(
        scope="book", status="active", limit=100, offset=0
    )
    assert book_active_total == 3
    assert {p.id for p in book_active_pages} == {
        book_a_one.id,
        book_a_two.id,
        book_b_one.id,
    }

    retired_pages, retired_total = repo.list_wiki_pages(
        scope="user", status="retired", limit=100, offset=0
    )
    assert retired_total == 1
    assert [p.id for p in retired_pages] == [auto_retired.id]

    collected: list[str] = []
    for offset in (0, 2, 4):
        chunk, chunk_total = repo.list_wiki_pages(
            scope=None, status=None, limit=2, offset=offset
        )
        assert chunk_total == 6
        assert len(chunk) == 2
        collected.extend(p.id for p in chunk)
    assert len(set(collected)) == 6
    assert set(collected) == all_ids

    empty_chunk, empty_total = repo.list_wiki_pages(
        scope=None, status=None, limit=2, offset=10
    )
    assert empty_chunk == []
    assert empty_total == 6


def test_list_recent_revisions_filters_by_page_and_limit() -> None:
    """锚点：memory-coding-spec §6.2 5 list_recent_revisions（page_id 过滤与 limit 截断）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo, WikiRevision

    repo = InMemoryMemoryRepo()
    page_p = _apply(
        repo,
        [
            _op(
                "create",
                scope="book",
                book_id="book-A",
                title="修订页P",
                summary="s1",
                body_markdown="b1",
            )
        ],
        now_ms=1000,
    )[0]
    _apply(
        repo,
        [
            _op(
                "update",
                scope="book",
                book_id="book-A",
                target_page_id=page_p.id,
                title="修订页P2",
                summary="s2",
                body_markdown="b2",
            )
        ],
        expected_versions={page_p.id: 1},
        now_ms=2000,
    )
    _apply(
        repo,
        [
            _op(
                "retire",
                scope="book",
                book_id="book-A",
                target_page_id=page_p.id,
                reason="r",
            )
        ],
        expected_versions={page_p.id: 2},
        now_ms=3000,
    )
    page_q = _apply(
        repo,
        [
            _op(
                "create",
                scope="user",
                book_id=None,
                title="修订页Q",
                summary="sq",
                body_markdown="bq",
            )
        ],
        now_ms=4000,
    )[0]

    page_p_revisions = repo.list_recent_revisions(page_id=page_p.id, limit=10)
    assert len(page_p_revisions) == 3
    assert all(isinstance(r, WikiRevision) for r in page_p_revisions)
    assert {r.page_id for r in page_p_revisions} == {page_p.id}
    assert {r.version for r in page_p_revisions} == {1, 2, 3}
    assert {r.action for r in page_p_revisions} == {"create", "update", "retire"}

    limited = repo.list_recent_revisions(page_id=page_p.id, limit=2)
    assert len(limited) == 2
    assert {r.page_id for r in limited} == {page_p.id}

    page_q_revisions = repo.list_recent_revisions(page_id=page_q.id, limit=10)
    assert len(page_q_revisions) == 1
    assert page_q_revisions[0].page_id == page_q.id
    assert page_q_revisions[0].action == "create"

    all_recent = repo.list_recent_revisions(page_id=None, limit=100)
    assert len(all_recent) == 4
    assert {r.page_id for r in all_recent} == {page_p.id, page_q.id}


# ---------------------------------------------------------------------------
# G. InMemoryMemoryRepo：第三层向量与批量读取
# ---------------------------------------------------------------------------


def test_save_embeddings_rejects_wrong_dimension_without_writing() -> None:
    """锚点：memory-coding-spec §6.2 4 save_embeddings（向量长度 != 1792 抛 ValueError 且不写库）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[_row("s1", 0, 1, "user", "user", "原话", book_id="book-A")],
        next_last_seq=0,
    )
    message = _fetch_all(repo, "book-A")[0]

    with pytest.raises(ValueError):
        repo.save_embeddings(items=[(message.id, [0.1] * 1791)])
    with pytest.raises(ValueError):
        repo.save_embeddings(items=[(message.id, [0.1] * 1793)])

    assert repo.fetch_pending_embeddings(limit=10) == [(message.id, "原话")]
    results = repo.search_vector_conversations(
        query_vector=_sparse_vector({0: 1.0}),
        book_id_filter="book-A",
        restrict_to_book=True,
        limit=5,
    )
    assert results == []


def test_fetch_pending_embeddings_only_user_and_reply_ordered_by_id() -> None:
    """锚点：memory-coding-spec §6.2 4 fetch_pending_embeddings（仅 embedding IS NULL 且 kind IN ('user','reply')，按 id 升序 limit）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[
            _row("s1", 0, 1, "user", "user", "用户原话甲", book_id="book-A"),
            _row("s1", 1, 1, "assistant", "reply", "书友回复乙", book_id="book-A"),
            _row("s1", 2, 1, "assistant", "progress", "过程播报丙", book_id="book-A"),
            _row("s1", 3, 2, "user", "user", "用户原话丁", book_id="book-A"),
        ],
        next_last_seq=3,
    )
    by_content = _messages_by_content(_fetch_all(repo, "book-A"))
    expected = [
        (by_content["用户原话甲"].id, "用户原话甲"),
        (by_content["书友回复乙"].id, "书友回复乙"),
        (by_content["用户原话丁"].id, "用户原话丁"),
    ]
    assert expected == sorted(expected, key=lambda item: item[0])
    assert repo.fetch_pending_embeddings(limit=10) == expected
    assert repo.fetch_pending_embeddings(limit=2) == expected[:2]

    reply_id = by_content["书友回复乙"].id
    saved = repo.save_embeddings(
        items=[(reply_id, _sparse_vector({0: 1.0}))]
    )
    assert saved == 1
    assert repo.fetch_pending_embeddings(limit=10) == [expected[0], expected[2]]

    for message_id, _ in expected:
        repo.save_embeddings(items=[(message_id, _sparse_vector({0: 1.0}))])
    assert repo.fetch_pending_embeddings(limit=10) == []


def test_save_embeddings_is_idempotent_and_never_overwrites_existing() -> None:
    """锚点：memory-coding-spec §6.2 4 save_embeddings（返回更新行数；二次写同一 id 幂等不覆盖）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[
            _row("s1", 0, 1, "user", "user", "甲", book_id="book-A"),
            _row("s1", 1, 1, "user", "user", "乙", book_id="book-A"),
        ],
        next_last_seq=1,
    )
    by_content = _messages_by_content(_fetch_all(repo, "book-A"))
    first_id = by_content["甲"].id
    second_id = by_content["乙"].id

    origin_vectors = {0: 1.0}
    saved = repo.save_embeddings(
        items=[
            (first_id, _sparse_vector(origin_vectors)),
            (second_id, _sparse_vector({1: 1.0})),
        ]
    )
    assert saved == 2

    saved_again = repo.save_embeddings(
        items=[
            (first_id, _sparse_vector(origin_vectors)),
            (second_id, _sparse_vector({1: 1.0})),
        ]
    )
    assert saved_again == 0

    overwrite_attempt = repo.save_embeddings(
        items=[(first_id, _sparse_vector({1: 1.0}))]
    )
    assert overwrite_attempt == 0

    results = repo.search_vector_conversations(
        query_vector=_sparse_vector({0: 1.0}),
        book_id_filter="book-A",
        restrict_to_book=True,
        limit=5,
    )
    assert len(results) == 2
    assert results[0][0].id == first_id
    assert results[0][1] == pytest.approx(1.0, abs=1e-6)
    assert results[1][0].id == second_id
    assert results[1][1] == pytest.approx(0.0, abs=1e-6)

    assert repo.save_embeddings(items=[(987654, _sparse_vector({0: 1.0}))]) == 0


def test_search_vector_conversations_orders_by_cosine_then_id() -> None:
    """锚点：memory-coding-spec §6.2 4 / §6.3（余弦相似度降序、同分 id ASC、仅 user/reply、返回 (DialogueMessage, float)）。"""
    from bookfriend.novel_app.memory.repo import DialogueMessage, InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[
            _row("s1", 0, 1, "user", "user", "甲", book_id="book-A"),
            _row("s1", 1, 1, "assistant", "reply", "乙", book_id="book-A"),
            _row("s1", 2, 1, "user", "user", "丙", book_id="book-A"),
            _row("s1", 3, 1, "user", "user", "丁", book_id="book-A"),
            _row("s1", 4, 1, "assistant", "progress", "播报", book_id="book-A"),
        ],
        next_last_seq=4,
    )
    by_content = _messages_by_content(_fetch_all(repo, "book-A"))
    vectors = {
        "甲": _sparse_vector({0: 1.0}),
        "乙": _sparse_vector({0: 0.6, 1: 0.8}),
        "丙": _sparse_vector({0: 0.8, 1: 0.6}),
        "丁": _sparse_vector({0: 1.0}),
        "播报": _sparse_vector({0: 1.0}),
    }
    items = [(by_content[content].id, vector) for content, vector in vectors.items()]
    saved = repo.save_embeddings(items=items)
    assert saved == 5

    results = repo.search_vector_conversations(
        query_vector=_sparse_vector({0: 1.0}),
        book_id_filter="book-A",
        restrict_to_book=True,
        limit=10,
    )
    expected_contents = ["甲", "丁", "丙", "乙"]
    expected_similarities = [1.0, 1.0, 0.8, 0.6]
    assert len(results) == 4
    assert [hit[0].content for hit in results] == expected_contents
    assert [hit[0].id for hit in results] == [
        by_content[content].id for content in expected_contents
    ]
    assert all(isinstance(hit[0], DialogueMessage) for hit in results)
    assert all(isinstance(hit[1], float) for hit in results)
    for (message, similarity), expected in zip(results, expected_similarities):
        assert similarity == pytest.approx(expected, abs=1e-6)
        assert message.kind in ("user", "reply")

    top_two = repo.search_vector_conversations(
        query_vector=_sparse_vector({0: 1.0}),
        book_id_filter="book-A",
        restrict_to_book=True,
        limit=2,
    )
    assert [hit[0].content for hit in top_two] == ["甲", "丁"]


def test_search_vector_conversations_book_restriction_and_kind_filter() -> None:
    """锚点：memory-coding-spec §6.2 4 search_vector_conversations（restrict_to_book=True 按 book_id 或 IS NULL 过滤；False 不过滤；progress 永不返回）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    _insert(
        repo,
        session_id="sa",
        book_id="book-A",
        rows=[
            _row("sa", 0, 1, "user", "user", "A用户", book_id="book-A"),
            _row("sa", 1, 1, "assistant", "reply", "A回复", book_id="book-A"),
            _row("sa", 2, 1, "assistant", "progress", "A播报", book_id="book-A"),
        ],
        next_last_seq=2,
    )
    _insert(
        repo,
        session_id="sb",
        book_id="book-B",
        rows=[_row("sb", 0, 1, "user", "user", "B用户", book_id="book-B")],
        next_last_seq=0,
    )
    _insert(
        repo,
        session_id="sn",
        book_id=None,
        rows=[_row("sn", 0, 1, "user", "user", "N用户")],
        next_last_seq=0,
    )
    all_messages = _fetch_all(repo, "book-A") + _fetch_all(repo, "book-B") + _fetch_all(repo, None)
    by_content = {m.content: m for m in all_messages}
    repo.save_embeddings(
        items=[
            (by_content[content].id, _sparse_vector({0: 1.0}))
            for content in ("A用户", "A回复", "A播报", "B用户", "N用户")
        ]
    )

    def search(*, filter_book: str | None, restrict: bool) -> list[str]:
        hits = repo.search_vector_conversations(
            query_vector=_sparse_vector({0: 1.0}),
            book_id_filter=filter_book,
            restrict_to_book=restrict,
            limit=10,
        )
        return sorted(hit[0].content for hit in hits)

    assert search(filter_book="book-A", restrict=True) == ["A回复", "A用户"]
    assert search(filter_book="book-B", restrict=True) == ["B用户"]
    assert search(filter_book=None, restrict=True) == ["N用户"]
    assert search(filter_book=None, restrict=False) == ["A回复", "A用户", "B用户", "N用户"]
    assert search(filter_book="book-A", restrict=False) == ["A回复", "A用户", "B用户", "N用户"]


def test_get_conversations_by_ids_preserves_first_seen_order_and_skips_missing() -> None:
    """锚点：memory-coding-spec §6.2 4 get_conversations_by_ids（按首次出现顺序、缺失跳过、空列表返回 []）。"""
    from bookfriend.novel_app.memory.repo import DialogueMessage, InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[
            _row("s1", 0, 1, "user", "user", "一", book_id="book-A"),
            _row("s1", 1, 1, "assistant", "reply", "二", book_id="book-A"),
            _row("s1", 2, 1, "user", "user", "三", book_id="book-A"),
            _row("s1", 3, 1, "assistant", "reply", "四", book_id="book-A"),
            _row("s1", 4, 1, "assistant", "progress", "五", book_id="book-A"),
        ],
        next_last_seq=4,
    )
    by_content = _messages_by_content(_fetch_all(repo, "book-A"))
    requested = [
        by_content["四"].id,
        by_content["二"].id,
        987654321,
        by_content["一"].id,
    ]
    fetched = repo.get_conversations_by_ids(requested)
    assert [m.content for m in fetched] == ["四", "二", "一"]
    assert [m.id for m in fetched] == [
        by_content["四"].id,
        by_content["二"].id,
        by_content["一"].id,
    ]
    assert all(isinstance(m, DialogueMessage) for m in fetched)
    assert all(m.session_id == "s1" and m.book_id == "book-A" for m in fetched)
    assert fetched[0].seq == 3 and fetched[0].kind == "reply" and fetched[0].role == "assistant"
    assert repo.get_conversations_by_ids([]) == []
    assert repo.get_conversations_by_ids([123456789]) == []


def test_stats_snapshot_returns_exact_counts_for_all_seven_keys() -> None:
    """锚点：memory-coding-spec §6.2 5 stats_snapshot（7 个键精确计数）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    _insert(
        repo,
        session_id="s1",
        book_id="book-A",
        rows=[
            _row("s1", 0, 1, "user", "user", "甲", book_id="book-A"),
            _row("s1", 1, 1, "assistant", "reply", "乙", book_id="book-A"),
        ],
        next_last_seq=1,
    )
    _insert(
        repo,
        session_id="s2",
        book_id="book-B",
        rows=[
            _row("s2", 0, 1, "user", "user", "丙", book_id="book-B"),
            _row("s2", 1, 1, "assistant", "reply", "丁", book_id="book-B"),
        ],
        next_last_seq=1,
    )
    _insert(
        repo,
        session_id="s3",
        book_id=None,
        rows=[_row("s3", 0, 1, "user", "user", "戊")],
        next_last_seq=0,
    )
    messages = _fetch_all(repo, "book-A") + _fetch_all(repo, "book-B") + _fetch_all(repo, None)
    by_content = _messages_by_content(messages)
    expected_keys = {
        "total_conversations",
        "unprocessed_messages",
        "unembedded_messages",
        "active_wiki_pages",
        "user_wiki_pages",
        "book_wiki_pages",
        "explicit_wiki_pages",
    }

    initial = repo.stats_snapshot()
    assert set(initial.keys()) == expected_keys
    assert all(type(value) is int for value in initial.values())
    assert initial["total_conversations"] == 5
    assert initial["unprocessed_messages"] == 5
    assert initial["unembedded_messages"] == 5
    assert initial["active_wiki_pages"] == 0
    assert initial["user_wiki_pages"] == 0
    assert initial["book_wiki_pages"] == 0
    assert initial["explicit_wiki_pages"] == 0

    assert repo.save_embeddings(
        items=[(by_content["甲"].id, _sparse_vector({0: 1.0}))]
    ) == 1

    repo.explicit_upsert(
        scope="user",
        book_id=None,
        target_page_id=None,
        title="显式通用页",
        summary="s",
        body_markdown="b",
        now_ms=1000,
    )
    repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="显式本书页",
        summary="s",
        body_markdown="b",
        now_ms=1000,
    )
    _apply(
        repo,
        [
            _op(
                "create",
                scope="user",
                book_id=None,
                title="自动通用页",
                summary="s",
                body_markdown="b",
            ),
            _op(
                "create",
                scope="book",
                book_id="book-A",
                title="自动本书页",
                summary="s",
                body_markdown="b",
            ),
        ],
        message_ids_to_mark=[by_content["甲"].id, by_content["乙"].id],
        now_ms=5000,
    )

    after = repo.stats_snapshot()
    assert set(after.keys()) == expected_keys
    assert after["total_conversations"] == 5
    assert after["unprocessed_messages"] == 3
    assert after["unembedded_messages"] == 4
    assert after["active_wiki_pages"] == 4
    assert after["user_wiki_pages"] == 2
    assert after["book_wiki_pages"] == 2
    assert after["explicit_wiki_pages"] == 2


# ---------------------------------------------------------------------------
# H. ingest.py ConversationProjector（§7 / §13.2 对账锚点）
# ---------------------------------------------------------------------------


def test_ingest_filters_roles_sources_and_keeps_only_clean_dialogue(
    tmp_path: Path,
) -> None:
    """锚点：memory-coding-spec §7.1 / §13.2 对账锚点（内部注入/非真人来源过滤；user/message 两种 content 形态；assistant/message 取 data.message.content；tool-call+text 为 progress，纯 tool-call 跳过；正式回复为 reply）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    session_path = tmp_path / "sessions" / "s-rich.jsonl"
    _write_jsonl(
        session_path,
        [
            _header("s-rich", book_id="book-A"),
            _ev(1, "turn/start", {"turn": 1}, time_ms=1_700_000_100_001),
            _ev(
                2,
                "user/message",
                _user_data("你怎么看周伯通？"),
                time_ms=1_700_000_100_002,
            ),
            _ev(
                3,
                "user/message",
                _user_data(
                    "<system-reminder>内部提示</system-reminder>",
                    source={
                        "kind": "runtime-context",
                        "form": "snapshot",
                        "sections": [{"name": "novel-domain", "text": "内部"}],
                    },
                ),
                time_ms=1_700_000_100_003,
            ),
            _ev(
                4,
                "user/message",
                _user_data(
                    "我更喜欢对照式分析",
                    content_as_string=True,
                ),
                time_ms=1_700_000_100_004,
            ),
            _ev(
                5,
                "user/message",
                _user_data("   \n  "),
                time_ms=1_700_000_100_005,
            ),
            _ev(
                6,
                "user/message",
                _user_data(
                    "带内部来源标记的另一条",
                    source={"kind": "agent-message"},
                ),
                time_ms=1_700_000_100_006,
            ),
            _ev(
                7,
                "user/message",
                _user_data(
                    "带自定义来源标记的消息",
                    source={"kind": "some-custom-kind"},
                ),
                time_ms=1_700_000_100_007,
            ),
            _ev(
                8,
                "assistant/message",
                _assistant_data([_reasoning_block(), _tool_call_block("call-1")]),
                time_ms=1_700_000_100_008,
            ),
            _ev(
                9,
                "assistant/message",
                _assistant_data(
                    [
                        _reasoning_block(),
                        _text_block("我先翻两处原文"),
                        _tool_call_block("call-2"),
                    ]
                ),
                time_ms=1_700_000_100_009,
            ),
            _ev(
                10,
                "tool/result",
                {"callId": "call-2", "output": "小说原文工具结果"},
                time_ms=1_700_000_100_010,
            ),
            _ev(
                11,
                "assistant/message",
                _assistant_data(
                    [_reasoning_block("推理内容不该入库"), _text_block("书友正式回复正文")]
                ),
                time_ms=1_700_000_100_011,
            ),
            _ev(
                12,
                "assistant/stream",
                {"turn": 1, "delta": "流式增量不该入库"},
                time_ms=1_700_000_100_012,
            ),
            _ev(13, "turn/end", {"turn": 1, "reason": {"kind": "completed"}}),
        ],
    )
    projector = _projector(repo, {"s-rich": session_path})
    assert projector.last_errors() == []

    result = projector.reconcile_all()
    assert result.get("s-rich") == 4
    assert projector.last_errors() == []
    assert repo.get_ingest_cursor("s-rich") == 13

    messages = _fetch_all(repo, "book-A")
    assert [
        (m.session_id, m.turn_index, m.role, m.kind, m.content, m.created_at_ms)
        for m in messages
    ] == [
        ("s-rich", 1, "user", "user", "你怎么看周伯通？", 1_700_000_100_002),
        ("s-rich", 1, "user", "user", "我更喜欢对照式分析", 1_700_000_100_004),
        ("s-rich", 1, "assistant", "progress", "我先翻两处原文", 1_700_000_100_009),
        ("s-rich", 1, "assistant", "reply", "书友正式回复正文", 1_700_000_100_011),
    ]
    assert all(m.book_id == "book-A" and m.memory_processed == 0 for m in messages)
    stored_texts = " ".join(m.content for m in messages)
    assert "内部提示" not in stored_texts
    assert "推理内容不该入库" not in stored_texts
    assert "小说原文工具结果" not in stored_texts
    assert "流式增量不该入库" not in stored_texts

    second = projector.reconcile_all()
    assert second.get("s-rich") == 0
    assert projector.last_errors() == []
    assert repo.get_ingest_cursor("s-rich") == 13
    assert len(_fetch_all(repo, "book-A")) == 4


def test_ingest_keeps_full_content_without_truncation(tmp_path: Path) -> None:
    """锚点：memory-coding-spec §2.1（入库 content 始终完整原文，不因 prompt 展示上限 6000 截断）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    long_user = "长" * 6500 + "用户尾标记"
    long_reply = "答" * 6600 + "回复尾标记"
    session_path = tmp_path / "sessions" / "s-long.jsonl"
    _write_jsonl(
        session_path,
        [
            _header("s-long", book_id="book-A"),
            _ev(1, "turn/start", {"turn": 1}),
            _ev(2, "user/message", _user_data(long_user)),
            _ev(
                3,
                "assistant/message",
                _assistant_data([_text_block(long_reply)]),
            ),
            _ev(4, "turn/end", {"turn": 1, "reason": {"kind": "completed"}}),
        ],
    )
    projector = _projector(repo, {"s-long": session_path})
    result = projector.reconcile_all()
    assert result.get("s-long") == 2

    messages = _fetch_all(repo, "book-A")
    assert len(messages) == 2
    assert messages[0].content == long_user
    assert len(messages[0].content) == len(long_user) == 6505
    assert messages[1].content == long_reply
    assert len(messages[1].content) == len(long_reply) == 6605
    assert projector.last_errors() == []


def test_ingest_unclosed_tail_turn_is_deferred_and_cursor_stays_at_last_turn_end(
    tmp_path: Path,
) -> None:
    """锚点：memory-coding-spec §6.2 2 / §7.1 / §13.2（未见到 turn/end 的尾部回合不落库、游标不越过最后闭合 turn/end；闭合后补落）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    session_path = tmp_path / "sessions" / "s-tail.jsonl"
    lines = [
        _header("s-tail", book_id="book-A"),
        _ev(1, "turn/start", {"turn": 1}),
        _ev(2, "user/message", _user_data("已闭合问题")),
        _ev(3, "assistant/message", _assistant_data([_text_block("已闭合回答")])),
        _ev(4, "turn/end", {"turn": 1, "reason": {"kind": "completed"}}),
        _ev(5, "turn/start", {"turn": 2}),
        _ev(6, "user/message", _user_data("未闭合问题")),
        _ev(7, "assistant/message", _assistant_data([_text_block("未闭合回答")])),
    ]
    _write_jsonl(session_path, lines)
    projector = _projector(repo, {"s-tail": session_path})

    first = projector.reconcile_all()
    assert first.get("s-tail") == 2
    assert repo.get_ingest_cursor("s-tail") == 4
    first_messages = _fetch_all(repo, "book-A")
    assert [m.content for m in first_messages] == ["已闭合问题", "已闭合回答"]
    assert {m.turn_index for m in first_messages} == {1}

    second = projector.reconcile_all()
    assert second.get("s-tail") == 0
    assert repo.get_ingest_cursor("s-tail") == 4
    assert [m.content for m in _fetch_all(repo, "book-A")] == ["已闭合问题", "已闭合回答"]

    _write_jsonl(
        session_path,
        lines + [_ev(8, "turn/end", {"turn": 2, "reason": {"kind": "completed"}})],
    )
    third = projector.reconcile_all()
    assert third.get("s-tail") == 2
    assert repo.get_ingest_cursor("s-tail") == 8
    all_messages = _fetch_all(repo, "book-A")
    assert [m.content for m in all_messages] == [
        "已闭合问题",
        "已闭合回答",
        "未闭合问题",
        "未闭合回答",
    ]
    assert [m.turn_index for m in all_messages] == [1, 1, 2, 2]
    assert [m.created_at_ms for m in all_messages] == [
        1_700_000_000_000,
        1_700_000_000_000,
        1_700_000_000_000,
        1_700_000_000_000,
    ]
    assert projector.last_errors() == []


def test_ingest_next_turn_start_closes_pending_buffer_and_resumes_turn_numbering(
    tmp_path: Path,
) -> None:
    """锚点：memory-coding-spec §7.1（遇下一 turn/start 先闭合未闭合缓冲并推进游标到该回合最后扫描事件 seq；续读后回合序号仍单调递增）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    session_path = tmp_path / "sessions" / "s-close.jsonl"
    lines = [
        _header("s-close", book_id="book-A"),
        _ev(1, "turn/start", {"turn": 1}),
        _ev(2, "user/message", _user_data("第一回合问题")),
        _ev(3, "assistant/message", _assistant_data([_text_block("第一回合回答")])),
        _ev(4, "turn/start", {"turn": 2}),
        _ev(5, "user/message", _user_data("第二回合问题")),
    ]
    _write_jsonl(session_path, lines)
    projector = _projector(repo, {"s-close": session_path})

    first = projector.reconcile_all()
    assert first.get("s-close") == 2
    assert repo.get_ingest_cursor("s-close") == 3
    first_messages = _fetch_all(repo, "book-A")
    assert [m.content for m in first_messages] == ["第一回合问题", "第一回合回答"]
    assert [m.turn_index for m in first_messages] == [1, 1]

    second = projector.reconcile_all()
    assert second.get("s-close") == 0
    assert repo.get_ingest_cursor("s-close") == 3
    assert len(_fetch_all(repo, "book-A")) == 2

    _write_jsonl(
        session_path,
        lines
        + [
            _ev(6, "assistant/message", _assistant_data([_text_block("第二回合回答")])),
            _ev(7, "turn/end", {"turn": 2, "reason": {"kind": "completed"}}),
        ],
    )
    third = projector.reconcile_all()
    assert third.get("s-close") == 2
    assert repo.get_ingest_cursor("s-close") == 7
    all_messages = _fetch_all(repo, "book-A")
    assert [m.content for m in all_messages] == [
        "第一回合问题",
        "第一回合回答",
        "第二回合问题",
        "第二回合回答",
    ]
    assert [m.turn_index for m in all_messages] == [1, 1, 2, 2]
    assert projector.last_errors() == []


def test_ingest_created_at_ms_uses_event_time_and_falls_back_to_clock(
    tmp_path: Path,
) -> None:
    """锚点：memory-coding-spec §7.1（created_at_ms 取事件行顶层 int time；缺失或非 int 时回退注入 clock_ms）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    session_path = tmp_path / "sessions" / "s-time.jsonl"
    _write_jsonl(
        session_path,
        [
            _header("s-time", book_id="book-A"),
            _ev(1, "turn/start", {"turn": 1}),
            _ev(2, "user/message", _user_data("有时间"), time_ms=1_700_000_012_345),
            _ev(
                3,
                "assistant/message",
                _assistant_data([_text_block("回复有时间")]),
                time_ms=1_700_000_012_346,
            ),
            _ev(4, "user/message", _user_data("没有时间键"), include_time=False),
            _ev(5, "user/message", _user_data("时间不是整数"), time_ms="1700000012347"),
            _ev(
                6,
                "assistant/message",
                _assistant_data([_text_block("最后回复")]),
                time_ms=1_700_000_012_348,
            ),
            _ev(7, "turn/end", {"turn": 1, "reason": {"kind": "completed"}}),
        ],
    )
    projector = _projector(
        repo, {"s-time": session_path}, clock=lambda: 1_800_000_000_999
    )
    result = projector.reconcile_all()
    assert result.get("s-time") == 5
    assert repo.get_ingest_cursor("s-time") == 7

    by_content = _messages_by_content(_fetch_all(repo, "book-A"))
    assert set(by_content) == {"有时间", "回复有时间", "没有时间键", "时间不是整数", "最后回复"}
    assert by_content["有时间"].created_at_ms == 1_700_000_012_345
    assert by_content["回复有时间"].created_at_ms == 1_700_000_012_346
    assert by_content["没有时间键"].created_at_ms == 1_800_000_000_999
    assert by_content["时间不是整数"].created_at_ms == 1_800_000_000_999
    assert by_content["最后回复"].created_at_ms == 1_700_000_012_348
    assert projector.last_errors() == []


def test_ingest_subagent_session_file_is_skipped_entirely(tmp_path: Path) -> None:
    """锚点：memory-coding-spec §7.1 / §13.2（origin==subagent 整个文件跳过：不落库、不建游标行、不计错误）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    session_path = tmp_path / "sessions" / "s-sub.jsonl"
    _write_jsonl(
        session_path,
        [
            _header("s-sub", book_id="book-A", origin="subagent"),
            _ev(1, "turn/start", {"turn": 1}),
            _ev(2, "user/message", _user_data("子代理会话消息不应入库")),
            _ev(
                3,
                "assistant/message",
                _assistant_data([_text_block("子代理回复不应入库")]),
            ),
            _ev(4, "turn/end", {"turn": 1, "reason": {"kind": "completed"}}),
        ],
    )
    projector = _projector(repo, {"s-sub": session_path})
    result = projector.reconcile_all()
    assert result.get("s-sub", 0) == 0
    assert projector.last_errors() == []
    assert repo.get_ingest_cursor("s-sub") == -1
    assert _fetch_all(repo, "book-A") == []
    assert repo.count_unprocessed_closed_turns().get("book-A", 0) == 0
    assert repo.stats_snapshot()["total_conversations"] == 0


def test_ingest_reconcile_all_handles_multiple_sessions_and_book_isolation(
    tmp_path: Path,
) -> None:
    """锚点：memory-coding-spec §7.1（多 session 对账返回 {sid: inserted}；第二次对账全 0 幂等；book_id 隔离；session_id 来自 list_session_ids/session_file_path）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    path_a = tmp_path / "sessions" / "sid-a.jsonl"
    path_b = tmp_path / "sessions" / "sid-b.jsonl"
    path_c = tmp_path / "sessions" / "sid-c.jsonl"
    _write_jsonl(
        path_a,
        [
            _header("sid-a", book_id="book-A"),
            _ev(1, "turn/start", {"turn": 1}),
            _ev(2, "user/message", _user_data("A书问题一")),
            _ev(3, "assistant/message", _assistant_data([_text_block("A书回答一")])),
            _ev(4, "turn/end", {"turn": 1, "reason": {"kind": "completed"}}),
            _ev(5, "turn/start", {"turn": 2}),
            _ev(6, "user/message", _user_data("A书问题二")),
            _ev(7, "assistant/message", _assistant_data([_text_block("A书回答二")])),
            _ev(8, "turn/end", {"turn": 2, "reason": {"kind": "completed"}}),
        ],
    )
    _write_jsonl(
        path_b,
        [
            _header("sid-b", book_id="book-B"),
            _ev(1, "turn/start", {"turn": 1}),
            _ev(2, "user/message", _user_data("B书问题")),
            _ev(
                3,
                "assistant/message",
                _assistant_data([_text_block("B书播报"), _tool_call_block()]),
            ),
            _ev(4, "assistant/message", _assistant_data([_text_block("B书回答")])),
            _ev(5, "turn/end", {"turn": 1, "reason": {"kind": "completed"}}),
        ],
    )
    _write_jsonl(
        path_c,
        [
            _header("sid-c", book_id="book-A"),
            _ev(1, "turn/start", {"turn": 1}),
            _ev(2, "user/message", _user_data("C书问题")),
            _ev(3, "turn/end", {"turn": 1, "reason": {"kind": "completed"}}),
        ],
    )
    paths = {"sid-a": path_a, "sid-b": path_b, "sid-c": path_c}
    projector = _projector(repo, paths)

    first = projector.reconcile_all()
    assert first.get("sid-a") == 4
    assert first.get("sid-b") == 3
    assert first.get("sid-c") == 1
    assert projector.last_errors() == []
    assert repo.get_ingest_cursor("sid-a") == 8
    assert repo.get_ingest_cursor("sid-b") == 5
    assert repo.get_ingest_cursor("sid-c") == 3

    book_a = _fetch_all(repo, "book-A")
    book_b = _fetch_all(repo, "book-B")
    assert [(m.session_id, m.content) for m in book_a] == [
        ("sid-a", "A书问题一"),
        ("sid-a", "A书回答一"),
        ("sid-c", "C书问题"),
        ("sid-a", "A书问题二"),
        ("sid-a", "A书回答二"),
    ]
    assert [(m.session_id, m.kind, m.content) for m in book_b] == [
        ("sid-b", "user", "B书问题"),
        ("sid-b", "progress", "B书播报"),
        ("sid-b", "reply", "B书回答"),
    ]
    assert all(m.book_id == "book-A" for m in book_a)
    assert all(m.book_id == "book-B" for m in book_b)
    assert repo.count_unprocessed_closed_turns().get("book-A") == 3
    assert repo.count_unprocessed_closed_turns().get("book-B") == 1

    second = projector.reconcile_all()
    assert second.get("sid-a") == 0
    assert second.get("sid-b") == 0
    assert second.get("sid-c") == 0
    assert repo.stats_snapshot()["total_conversations"] == 8
    assert len(_fetch_all(repo, "book-A")) == 5
    assert len(_fetch_all(repo, "book-B")) == 3
    assert projector.last_errors() == []


def test_ingest_header_without_book_id_ingests_into_none_book(tmp_path: Path) -> None:
    """锚点：memory-coding-spec §6.2 2 / §7.1（header metadata 无 bookId 时会话归入 book_id=None；book_id=None 只匹配 NULL 行）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    session_path = tmp_path / "sessions" / "s-nobook.jsonl"
    _write_jsonl(
        session_path,
        [
            _header("s-nobook", book_id=None),
            _ev(1, "turn/start", {"turn": 1}),
            _ev(2, "user/message", _user_data("没有绑定书的问题")),
            _ev(3, "assistant/message", _assistant_data([_text_block("好的")])),
            _ev(4, "turn/end", {"turn": 1, "reason": {"kind": "completed"}}),
        ],
    )
    projector = _projector(repo, {"s-nobook": session_path})
    result = projector.reconcile_all()
    assert result.get("s-nobook") == 2
    none_book = _fetch_all(repo, None)
    assert [m.content for m in none_book] == ["没有绑定书的问题", "好的"]
    assert all(m.book_id is None for m in none_book)
    assert _fetch_all(repo, "book-A") == []
    assert repo.count_unprocessed_closed_turns().get(None) == 1


def test_ingest_trailing_incomplete_line_is_ignored_until_complete(tmp_path: Path) -> None:
    """锚点：memory-coding-spec §7.1（文件最后一行无换行且 JSON 不完整时忽略半行：不抛错、不推进游标、不记错误；补全后正常续读）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    session_path = tmp_path / "sessions" / "s-partial.jsonl"
    complete_records = [
        _header("s-partial", book_id="book-A"),
        _ev(1, "turn/start", {"turn": 1}),
        _ev(2, "user/message", _user_data("完整回合问题")),
        _ev(3, "assistant/message", _assistant_data([_text_block("完整回合回答")])),
        _ev(4, "turn/end", {"turn": 1, "reason": {"kind": "completed"}}),
    ]
    complete_text = "\n".join(
        json.dumps(record, ensure_ascii=False) for record in complete_records
    )
    partial_line = '{"seq": 5, "time": 1700000000005, "type": "turn/st'
    session_path.parent.mkdir(parents=True, exist_ok=True)
    session_path.write_text(complete_text + "\n" + partial_line, encoding="utf-8")

    projector = _projector(repo, {"s-partial": session_path})
    first = projector.reconcile_all()
    assert first.get("s-partial") == 2
    assert projector.last_errors() == []
    assert repo.get_ingest_cursor("s-partial") == 4
    assert [m.content for m in _fetch_all(repo, "book-A")] == ["完整回合问题", "完整回合回答"]

    _write_jsonl(
        session_path,
        complete_records
        + [
            _ev(5, "turn/start", {"turn": 2}),
            _ev(6, "user/message", _user_data("第二回合问题")),
            _ev(7, "assistant/message", _assistant_data([_text_block("第二回合回答")])),
            _ev(8, "turn/end", {"turn": 2, "reason": {"kind": "completed"}}),
        ],
    )
    second = projector.reconcile_all()
    assert second.get("s-partial") == 2
    assert projector.last_errors() == []
    assert repo.get_ingest_cursor("s-partial") == 8
    assert [m.content for m in _fetch_all(repo, "book-A")] == [
        "完整回合问题",
        "完整回合回答",
        "第二回合问题",
        "第二回合回答",
    ]


def test_ingest_corrupt_middle_line_is_reported_sanitized_without_advancing_past_error(
    tmp_path: Path,
) -> None:
    """锚点：memory-coding-spec §7.1（非末行坏 JSON 捕获到 last_errors：code=INGEST_CORRUPT，message 不含绝对路径/异常原文；游标不越过出错位置；不影响其他会话对账）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    corrupt_path = tmp_path / "sessions" / "s-corrupt.jsonl"
    healthy_path = tmp_path / "sessions" / "s-ok.jsonl"
    corrupt_lines = [
        json.dumps(_header("s-corrupt", book_id="book-A"), ensure_ascii=False),
        json.dumps(_ev(1, "turn/start", {"turn": 1}), ensure_ascii=False),
        json.dumps(_ev(2, "user/message", _user_data("错误前第一回合")), ensure_ascii=False),
    ]
    corrupt_lines.extend(
        json.dumps(record, ensure_ascii=False)
        for record in [
            _ev(3, "assistant/message", _assistant_data([_text_block("错误前回复")])),
            _ev(4, "turn/end", {"turn": 1, "reason": {"kind": "completed"}}),
        ]
    )
    corrupt_lines.append("{broken json !!")
    corrupt_lines.append(json.dumps(_ev(6, "turn/start", {"turn": 2}), ensure_ascii=False))
    corrupt_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_path.write_text("\n".join(corrupt_lines) + "\n", encoding="utf-8")

    _write_jsonl(
        healthy_path,
        [
            _header("s-ok", book_id="book-B"),
            _ev(1, "turn/start", {"turn": 1}),
            _ev(2, "user/message", _user_data("健康会话问题")),
            _ev(3, "assistant/message", _assistant_data([_text_block("健康会话回答")])),
            _ev(4, "turn/end", {"turn": 1, "reason": {"kind": "completed"}}),
        ],
    )

    projector = _projector(
        repo, {"s-corrupt": corrupt_path, "s-ok": healthy_path}
    )
    result = projector.reconcile_all()
    assert result.get("s-ok") == 2
    errors = projector.last_errors()
    assert len(errors) == 1
    entry = errors[0]
    assert set(entry.keys()) == {"sessionId", "code", "message"}
    assert entry["sessionId"] == "s-corrupt"
    assert entry["code"] == "INGEST_CORRUPT"
    message = entry["message"]
    assert isinstance(message, str) and message.strip() != ""
    assert str(tmp_path) not in message
    assert ".jsonl" not in message
    assert "Expecting" not in message
    assert "Traceback" not in message
    assert "line 1" not in message
    assert "{" not in message
    assert repo.get_ingest_cursor("s-corrupt") <= 4
    assert repo.get_ingest_cursor("s-corrupt") != 6
    assert repo.get_ingest_cursor("s-ok") == 4
    assert [m.content for m in _fetch_all(repo, "book-B")] == ["健康会话问题", "健康会话回答"]


def test_ingest_corrupt_header_line_reports_ingest_corrupt(tmp_path: Path) -> None:
    """锚点：memory-coding-spec §7.1（首行 header 非法/损坏 JSON 记 INGEST_CORRUPT，不落库不建游标，message 消毒）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    session_path = tmp_path / "sessions" / "s-badheader.jsonl"
    session_path.parent.mkdir(parents=True, exist_ok=True)
    session_path.write_text(
        "{not-valid-json\n"
        + json.dumps(_ev(1, "turn/start", {"turn": 1}), ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    projector = _projector(repo, {"s-badheader": session_path})
    result = projector.reconcile_all()
    assert result.get("s-badheader", 0) == 0
    errors = projector.last_errors()
    assert len(errors) == 1
    entry = errors[0]
    assert set(entry.keys()) == {"sessionId", "code", "message"}
    assert entry["sessionId"] == "s-badheader"
    assert entry["code"] == "INGEST_CORRUPT"
    assert isinstance(entry["message"], str) and entry["message"].strip() != ""
    assert str(tmp_path) not in entry["message"]
    assert ".jsonl" not in entry["message"]
    assert "Expecting" not in entry["message"]
    assert repo.get_ingest_cursor("s-badheader") == -1
    assert repo.stats_snapshot()["total_conversations"] == 0


def test_ingest_missing_file_reports_ingest_failed_with_sanitized_message(
    tmp_path: Path,
) -> None:
    """锚点：memory-coding-spec §7.1（读取/IO 失败记 INGEST_FAILED，message 不含绝对路径/异常原文；其他会话对账不受影响）。"""
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    repo = InMemoryMemoryRepo()
    missing_path = tmp_path / "sessions" / "ghost.jsonl"
    healthy_path = tmp_path / "sessions" / "s-good.jsonl"
    _write_jsonl(
        healthy_path,
        [
            _header("s-good", book_id="book-A"),
            _ev(1, "turn/start", {"turn": 1}),
            _ev(2, "user/message", _user_data("正常会话问题")),
            _ev(3, "assistant/message", _assistant_data([_text_block("正常会话回答")])),
            _ev(4, "turn/end", {"turn": 1, "reason": {"kind": "completed"}}),
        ],
    )
    projector = _projector(
        repo, {"s-missing": missing_path, "s-good": healthy_path}
    )
    result = projector.reconcile_all()
    assert result.get("s-missing", 0) == 0
    assert result.get("s-good") == 2
    errors = projector.last_errors()
    assert len(errors) == 1
    entry = errors[0]
    assert set(entry.keys()) == {"sessionId", "code", "message"}
    assert entry["sessionId"] == "s-missing"
    assert entry["code"] == "INGEST_FAILED"
    message = entry["message"]
    assert isinstance(message, str) and message.strip() != ""
    assert str(tmp_path) not in message
    assert "ghost.jsonl" not in message
    assert "FileNotFoundError" not in message
    assert "No such file" not in message
    assert repo.get_ingest_cursor("s-missing") == -1
    assert [m.content for m in _fetch_all(repo, "book-A")] == ["正常会话问题", "正常会话回答"]
