"""Independent acceptance contracts for memory architecture V3（证据/检索/重要度与复习休眠）.

契约锚点（docs/memory-architecture-v3.md）：
- §2/§3 Schema v2 数据类扩展、MemoryEvidence、仓储 V3 方法
- §4 证据与重要度校验/写入规则、B 提示词与版本 v0.2
- §5 Wiki 混合检索 WikiSearchEngine、search_wiki 工具与目录上下文
- §6 重要度/访问强化/指数衰减/可逆休眠、MemoryReviewEngine、worker 与 HTTP 可观测
- §7 常量登记总表（72 个常量）
- §8 测试与验收锚点（独立先红）

本文件全部期望为独立字面量；生产模块只在测试函数/helper 内延迟 import，
保证 V3 未实现时 pytest 可完整收集并逐条 failed（不是 collection error）。
"""

from __future__ import annotations

import dataclasses
import json
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

_MISSING = object()
_MS_PER_DAY = 86_400_000
_FIRST_LINE = "以下为最新记忆目录；若上下文中存在更早的记忆目录，一律以本份为准。"

_V3_NEW_CONSTANTS: dict[str, Any] = {
    "MEMORY_EVIDENCE_QUOTE_MAX_CHARS": 200,
    "WIKI_IMPORTANCE_MIN": 1,
    "WIKI_IMPORTANCE_MAX": 5,
    "WIKI_IMPORTANCE_DEFAULT": 3,
    "MEMORY_MS_PER_DAY": 86400000,
    "MEMORY_REVIEW_HALF_LIFE_DAYS": 30.0,
    "MEMORY_REVIEW_DECAY_BASE": 0.5,
    "MEMORY_REVIEW_ACCESS_BOOST_STEP": 0.25,
    "MEMORY_REVIEW_ACCESS_BOOST_MAX_STEPS": 4,
    "MEMORY_REVIEW_MIN_AGE_DAYS": 45.0,
    "MEMORY_REVIEW_DORMANCY_THRESHOLD": 0.30,
    "MEMORY_REVIEW_EXPLICIT_STRENGTH": 1.0,
    "MEMORY_REVIEW_INTERVAL_S": 3600.0,
    "MEMORY_REVIEW_MAX_PAGES_PER_RUN": 200,
    "WIKI_RAG_VECTOR_TOP_K": 12,
    "WIKI_RAG_BM25_TOP_K": 12,
    "WIKI_RAG_RRF_K": 60,
    "WIKI_RAG_RERANK_TOP_N": 20,
    "WIKI_RAG_FINAL_LIMIT_DEFAULT": 5,
    "WIKI_RAG_FINAL_LIMIT_MAX": 10,
    "WIKI_RAG_SNIPPET_MAX_CHARS": 300,
    "WIKI_RAG_TOOL_TIMEOUT_S": 30.0,
}


# ---------------------------------------------------------------------------
# helpers（生产模块 import 全部延迟）
# ---------------------------------------------------------------------------


def _new_repo():
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    return InMemoryMemoryRepo()


def _enabled_settings():
    from bookfriend.novel_app.memory.config import MemorySettings

    return MemorySettings.from_mapping(
        {
            "BOOKFRIEND_MEMORY_ENABLED": "true",
            "BOOKFRIEND_MEMORY_PG_PASSWORD": "unit-test-placeholder",
        }
    )


def _disabled_settings():
    from bookfriend.novel_app.memory.config import MemorySettings

    return MemorySettings.from_mapping({"BOOKFRIEND_MEMORY_ENABLED": "false"})


def _row(
    session_id: str,
    seq: int,
    turn_index: int,
    role: str,
    kind: str,
    content: str,
    *,
    book_id: str | None = "book-A",
    created_at_ms: int = 1000,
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


def _insert_rows(repo, rows, *, book_id: str = "book-A") -> list[Any]:
    assert rows
    session_id = rows[0].session_id
    next_last_seq = max(row.seq for row in rows)
    inserted = repo.insert_messages_and_advance_cursor(
        session_id=session_id,
        book_id=book_id,
        rows=list(rows),
        next_last_seq=next_last_seq,
        now_ms=1000,
    )
    assert inserted == len(rows)
    return repo.fetch_unprocessed_batch(
        book_id=book_id,
        max_messages=1000,
        max_dialogue_chars=10_000_000,
        context_per_message_chars=6000,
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
    evidence_message_ids: tuple[int, ...] | list[int] = (),
    importance: int | None = None,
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
        evidence_message_ids=tuple(evidence_message_ids),
        importance=importance,
    )


def _apply(
    repo,
    operations,
    *,
    expected_versions: dict[str, int] | None = None,
    message_ids_to_mark: list[int] | None = None,
    now_ms: int = 5000,
):
    return repo.apply_extraction_result(
        operations=list(operations),
        expected_versions=expected_versions or {},
        message_ids_to_mark=message_ids_to_mark or [],
        prompt_version="memory-b-v0.2",
        now_ms=now_ms,
    )


def _create_page(
    repo,
    *,
    title: str,
    summary: str = "摘要",
    body: str = "正文",
    scope: str = "book",
    book_id: str | None = "book-A",
    now_ms: int = 1000,
    importance: int | None = None,
    evidence=(),
):
    return _apply(
        repo,
        [
            _op(
                "create",
                scope=scope,
                book_id=book_id,
                title=title,
                summary=summary,
                body_markdown=body,
                evidence_message_ids=tuple(evidence),
                importance=importance,
            )
        ],
        now_ms=now_ms,
    )[0]


def _page(
    page_id: str = "p1",
    *,
    scope: str = "book",
    book_id: str | None = "book-A",
    title: str = "标题",
    summary: str = "摘要",
    body_markdown: str = "正文",
    origin: str = "auto",
    status: str = "active",
    version: int = 1,
    created_at_ms: int = 1000,
    updated_at_ms: int = 1000,
    importance: int = 3,
    access_count: int = 0,
    last_accessed_at_ms: int | None = None,
):
    from bookfriend.novel_app.memory.repo import WikiPage

    return WikiPage(
        id=page_id,
        scope=scope,
        book_id=book_id,
        title=title,
        summary=summary,
        body_markdown=body_markdown,
        origin=origin,
        status=status,
        version=version,
        created_at_ms=created_at_ms,
        updated_at_ms=updated_at_ms,
        importance=importance,
        access_count=access_count,
        last_accessed_at_ms=last_accessed_at_ms,
    )


def _vec(values: dict[int, float] | None = None, *, dim: int = 1792) -> list[float]:
    vector = [0.0] * dim
    for index, value in values.items() if values else ():
        vector[index] = float(value)
    return vector


def _validate(raw_text: str, **overrides):
    from bookfriend.novel_app.memory.validation import validate_batch_output

    kwargs: dict[str, Any] = {
        "current_book_id": "book-A",
        "allowed_update_targets": {},
        "summary_max_chars": 120,
        "body_max_chars": 6000,
        "title_max_chars": 40,
    }
    kwargs.update(overrides)
    return validate_batch_output(raw_text, **kwargs)


def _expect_validation_error(raw_text: str, **overrides) -> list[str]:
    from bookfriend.novel_app.memory.repo import MemoryValidationError

    with pytest.raises(MemoryValidationError) as excinfo:
        _validate(raw_text, **overrides)
    reasons = excinfo.value.reasons
    assert isinstance(reasons, list)
    assert len(reasons) >= 1
    for reason in reasons:
        assert isinstance(reason, str)
        assert reason.strip() != ""
    return reasons


def _payload(operations: list[dict[str, Any]]) -> str:
    return json.dumps({"schema_version": 1, "operations": operations}, ensure_ascii=False)


def _allowed_targets() -> dict[str, Any]:
    return {
        "page-auto-1": _page(
            "page-auto-1", scope="book", book_id="book-A", origin="auto"
        ),
        "page-user-1": _page(
            "page-user-1", scope="user", book_id=None, origin="auto"
        ),
    }


def _create_op(
    *,
    evidence: Any = _MISSING,
    importance: Any = _MISSING,
    title: str = "周伯通态度",
    scope: str = "book",
    book_id: str | None = "book-A",
) -> dict[str, Any]:
    operation: dict[str, Any] = {
        "action": "create",
        "target_page_id": None,
        "scope": scope,
        "book_id": book_id,
        "title": title,
        "summary": "读者对周伯通的态度",
        "body_markdown": "读者认为周伯通并不讨喜。",
        "reason": "本批用户明确表达了态度",
    }
    if evidence is not _MISSING:
        operation["evidence_message_ids"] = evidence
    if importance is not _MISSING:
        operation["importance"] = importance
    return operation


def _update_op(
    *,
    target_page_id: str = "page-auto-1",
    evidence: Any = _MISSING,
    importance: Any = _MISSING,
) -> dict[str, Any]:
    operation: dict[str, Any] = {
        "action": "update",
        "target_page_id": target_page_id,
        "scope": "book",
        "book_id": "book-A",
        "title": "更新后的标题",
        "summary": "更新后的摘要",
        "body_markdown": "更新后的正文",
        "reason": "融合本批新认识",
    }
    if evidence is not _MISSING:
        operation["evidence_message_ids"] = evidence
    if importance is not _MISSING:
        operation["importance"] = importance
    return operation


def _retire_op(
    target_page_id: str = "page-auto-1",
    *,
    evidence: Any = _MISSING,
    importance: Any = _MISSING,
) -> dict[str, Any]:
    operation: dict[str, Any] = {
        "action": "retire",
        "target_page_id": target_page_id,
        "scope": "book",
        "book_id": "book-A",
        "reason": "读者明确改口推翻了旧结论",
    }
    if evidence is not _MISSING:
        operation["evidence_message_ids"] = evidence
    if importance is not _MISSING:
        operation["importance"] = importance
    return operation


def _tool_context(
    *,
    book_id: str | None = "book-A",
    session_id: str = "sess-main",
    origin: str | None = None,
) -> Any:
    metadata = {"bookId": book_id} if book_id is not None else {}
    header = SimpleNamespace(metadata=metadata, origin=origin)
    session = SimpleNamespace(id=session_id, header=header)
    agent = SimpleNamespace(session=session)
    return SimpleNamespace(agent=agent)


def _make_box(service: Any, *, enabled: bool = True) -> Any:
    from bookfriend.novel_app.memory.lifecycle import MemoryRuntimeBox

    settings = _enabled_settings() if enabled else _disabled_settings()
    return MemoryRuntimeBox(settings=settings, service=service)


def _tools_by_name(box: Any) -> dict[str, Any]:
    from bookfriend.novel_app.memory.tools import build_memory_tools

    return {tool.name: tool for tool in build_memory_tools(box)}


def _render_text(tool: Any, args: dict[str, Any], value: Any) -> str:
    blocks = tool.output.render(dict(args), value)
    return "\n".join(str(getattr(block, "text", "")) for block in blocks)


def _wiki_hit(
    *,
    page_id: str = "mem_page_001",
    scope: str = "book",
    book_id: str | None = "book-A",
    title: str = "周伯通态度",
    summary: str = "读者对周伯通的态度摘要",
    snippet: str = "读者认为周伯通并不讨喜。",
    updated_at_ms: int = 1700000005000,
    importance: int = 4,
    rerank_score: float = 0.8765,
    similarity: float | None = 0.8123,
) -> dict[str, Any]:
    return {
        "pageId": page_id,
        "scope": scope,
        "bookId": book_id,
        "title": title,
        "summary": summary,
        "snippet": snippet,
        "updatedAtMs": updated_at_ms,
        "importance": importance,
        "rerankScore": rerank_score,
        "similarity": similarity,
    }


class _SpyEmbedder:
    def __init__(self, vector: list[float] | None = None, *, error: Exception | None = None):
        self.vector = list(vector) if vector is not None else _vec()
        self.error = error
        self.calls: list[list[str]] = []

    def encode(self, texts):
        batch = list(texts)
        self.calls.append(batch)
        if self.error is not None:
            raise self.error
        return [list(self.vector) for _ in batch]


class _SpyReranker:
    def __init__(self, scorer=None, *, scores: list[float] | None = None):
        self.scorer = scorer
        self.scores = list(scores) if scores is not None else None
        self.calls: list[tuple[str, list[str]]] = []

    def score(self, query: str, documents):
        docs = list(documents)
        self.calls.append((query, docs))
        if self.scorer is not None:
            return [float(self.scorer(doc)) for doc in docs]
        if self.scores is not None:
            assert len(self.scores) == len(docs)
            return list(self.scores)
        return [0.5 for _ in docs]


class _NoCallRepo:
    def __init__(self) -> None:
        self.search_vector_calls = 0
        self.list_calls = 0

    def search_vector_wiki_pages(self, **kwargs):
        self.search_vector_calls += 1
        raise AssertionError("validation error must not call repo.search_vector_wiki_pages")

    def list_wiki_pages_for_scope(self, **kwargs):
        self.list_calls += 1
        raise AssertionError("validation error must not call repo.list_wiki_pages_for_scope")


def _engine(repo: Any, embedder: Any, reranker: Any):
    from bookfriend.novel_app.memory.wiki_search import WikiSearchEngine

    return WikiSearchEngine(repo, embedder, reranker)


def _wait_until(predicate, *, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def _make_facade(
    repo: Any,
    *,
    wiki_search_engine: Any = None,
    review_engine: Any = None,
    clock_ms: Any = None,
):
    from bookfriend.novel_app.memory.lifecycle import MemoryServiceFacade
    from bookfriend.novel_app.memory.wiki_store import WikiStore

    stub = SimpleNamespace()
    return MemoryServiceFacade(
        settings=_enabled_settings(),
        repo=repo,
        wiki_store=WikiStore(repo),
        extractor=stub,
        worker=stub,
        search_engine=stub,
        projector=SimpleNamespace(reconcile_all=lambda: 0, last_errors=lambda: []),
        list_session_ids=lambda: [],
        wiki_search_engine=wiki_search_engine,
        review_engine=review_engine,
        clock_ms=clock_ms,
    )


def _client_for_router(router: Any):
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient

    from bookfriend.local.errors import LocalError, http_error_envelope

    app = FastAPI()
    app.include_router(router)

    @app.exception_handler(LocalError)
    async def _local_error_handler(_request: Any, exc: LocalError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=http_error_envelope(exc.code, str(exc)),
        )

    return TestClient(app)


def _assert_error_envelope(
    response: Any, *, status: int, code: str, retryable: bool
) -> None:
    assert response.status_code == status
    body = response.json()
    assert isinstance(body, dict)
    assert set(body) == {"detail", "error"}
    detail = body.get("detail")
    error = body.get("error")
    assert isinstance(detail, str) and detail.strip() != ""
    assert isinstance(error, dict)
    assert set(error) == {"code", "message", "retryable"}
    assert error.get("code") == code
    assert error.get("message") == detail
    assert error.get("retryable") is retryable


# ---------------------------------------------------------------------------
# A. Schema / 常量 / 数据类
# ---------------------------------------------------------------------------


def test_v3_schema_version_prompt_version_and_twenty_two_new_constants() -> None:
    """锚点：memory-admin-architecture §3/§7（Schema v3：schema=3、prompt=memory-b-v0.2、22 个新增常量值与类型）。"""
    from bookfriend.novel_app.memory import constants

    assert constants.MEMORY_SCHEMA_VERSION == 3
    assert type(constants.MEMORY_SCHEMA_VERSION) is int
    assert constants.MEMORY_PROMPT_VERSION == "memory-b-v0.2"
    assert type(constants.MEMORY_PROMPT_VERSION) is str

    assert len(_V3_NEW_CONSTANTS) == 22
    for name, expected in _V3_NEW_CONSTANTS.items():
        assert hasattr(constants, name), f"missing constant {name}"
        actual = getattr(constants, name)
        assert actual == expected, f"{name}: {actual!r} != {expected!r}"
        assert type(actual) is type(expected), (
            f"{name}: expected {type(expected).__name__}, got {type(actual).__name__}"
        )


def test_v3_wiki_page_and_operation_input_new_field_defaults() -> None:
    """锚点：V3 §3.1（WikiPage importance/access_count/last_accessed_at_ms 默认值；MemoryOperationInput 新字段默认值）。"""
    from bookfriend.novel_app.memory.repo import (
        MemoryOperationInput,
        WikiPage,
    )

    page = WikiPage(
        id="p-legacy",
        scope="user",
        book_id=None,
        title="旧构造",
        summary="摘要",
        body_markdown="正文",
        origin="auto",
        status="active",
        version=1,
        created_at_ms=10,
        updated_at_ms=20,
    )
    assert page.importance == 3
    assert page.access_count == 0
    assert page.last_accessed_at_ms is None

    detailed = WikiPage(
        id="p-v3",
        scope="book",
        book_id="book-A",
        title="新构造",
        summary="摘要",
        body_markdown="正文",
        origin="auto",
        status="active",
        version=2,
        created_at_ms=10,
        updated_at_ms=20,
        importance=5,
        access_count=8,
        last_accessed_at_ms=123456,
    )
    assert detailed.importance == 5
    assert detailed.access_count == 8
    assert detailed.last_accessed_at_ms == 123456

    op = MemoryOperationInput(action="create", scope="user", book_id=None)
    assert op.evidence_message_ids == ()
    assert isinstance(op.evidence_message_ids, tuple)
    assert op.importance is None

    explicit = MemoryOperationInput(
        action="update",
        scope="book",
        book_id="book-A",
        target_page_id="p-v3",
        evidence_message_ids=(9, 3),
        importance=4,
    )
    assert explicit.evidence_message_ids == (9, 3)
    assert explicit.importance == 4


def test_v3_memory_evidence_dataclass_fields_and_frozen() -> None:
    """锚点：V3 §3.1（MemoryEvidence frozen dataclass 精确字段）。"""
    from bookfriend.novel_app.memory.repo import MemoryEvidence

    assert dataclasses.is_dataclass(MemoryEvidence)
    assert {field.name for field in dataclasses.fields(MemoryEvidence)} == {
        "page_id",
        "version",
        "message_id",
        "quote",
        "created_at_ms",
    }
    evidence = MemoryEvidence(
        page_id="p-1",
        version=3,
        message_id=42,
        quote="读者原话",
        created_at_ms=1700000000000,
    )
    assert evidence.page_id == "p-1"
    assert evidence.version == 3
    assert evidence.message_id == 42
    assert evidence.quote == "读者原话"
    assert evidence.created_at_ms == 1700000000000
    with pytest.raises(dataclasses.FrozenInstanceError):
        evidence.quote = "篡改"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# B. 证据校验与写入
# ---------------------------------------------------------------------------


def test_validate_batch_evidence_required_and_batch_membership() -> None:
    """锚点：V3 §4.2（传入 batch_message_ids 时 create/update 必须非空且全在批次内；retire 可空但非空也须在批次内）。"""
    allowed = _allowed_targets()
    batch = {11, 12, 13}

    _expect_validation_error(_payload([_create_op()]), batch_message_ids=batch)
    _expect_validation_error(
        _payload([_update_op()]),
        allowed_update_targets=allowed,
        batch_message_ids=batch,
    )
    _expect_validation_error(
        _payload([_create_op(evidence=[])]), batch_message_ids=batch
    )
    _expect_validation_error(
        _payload([_update_op(evidence=[])]),
        allowed_update_targets=allowed,
        batch_message_ids=batch,
    )
    _expect_validation_error(
        _payload([_create_op(evidence=[11, 99])]), batch_message_ids=batch
    )
    _expect_validation_error(
        _payload([_update_op(evidence=[99])]),
        allowed_update_targets=allowed,
        batch_message_ids=batch,
    )
    _expect_validation_error(
        _payload([_create_op(evidence=[99])]), batch_message_ids=batch
    )

    retire_missing = _validate(
        _payload([_retire_op()]),
        allowed_update_targets=allowed,
        batch_message_ids=batch,
    )
    assert len(retire_missing) == 1
    assert retire_missing[0].action == "retire"
    assert retire_missing[0].evidence_message_ids == ()
    assert retire_missing[0].importance is None

    retire_empty = _validate(
        _payload([_retire_op(evidence=[])]),
        allowed_update_targets=allowed,
        batch_message_ids=batch,
    )
    assert retire_empty[0].evidence_message_ids == ()

    retire_valid = _validate(
        _payload([_retire_op(evidence=[12])]),
        allowed_update_targets=allowed,
        batch_message_ids=batch,
    )
    assert retire_valid[0].evidence_message_ids == (12,)

    _expect_validation_error(
        _payload([_retire_op(evidence=[12, 99])]),
        allowed_update_targets=allowed,
        batch_message_ids=batch,
    )


@pytest.mark.parametrize(
    "evidence",
    [
        True,
        "11",
        11.0,
        None,
        [True],
        ["11"],
        [11.0],
        [None],
        [0],
        [-1],
        [11, 11],
        [12, 11, 12],
        "11",
        11,
        {"id": 11},
    ],
    ids=[
        "bool_scalar",
        "str_scalar",
        "float_scalar",
        "null_scalar",
        "bool_element",
        "str_element",
        "float_element",
        "null_element",
        "zero",
        "negative",
        "duplicate_pair",
        "duplicate_triple",
        "str_not_list",
        "int_not_list",
        "dict_not_list",
    ],
)
def test_validate_batch_rejects_invalid_evidence_shapes_and_duplicates(
    evidence: Any,
) -> None:
    """锚点：V3 §4.2（evidence_message_ids 必须 list、元素严格 int 且 >0、禁止重复、禁止 bool/str/float/None）。"""
    op = _create_op(evidence=evidence)
    _expect_validation_error(_payload([op]), batch_message_ids={11, 12})


@pytest.mark.parametrize("importance", [0, 6, -1, True, False, "3", 1.5, [3]])
def test_validate_batch_rejects_invalid_importance(importance: Any) -> None:
    """锚点：V3 §4.2（importance 存在时必须严格 int 且在 1..5；拒绝 0/6/bool/str/float）。"""
    op = _create_op(evidence=[11], importance=importance)
    _expect_validation_error(_payload([op]), batch_message_ids={11})


@pytest.mark.parametrize("importance", [1, 2, 3, 4, 5])
def test_validate_batch_accepts_importance_bounds_and_preserves_value(
    importance: int,
) -> None:
    """锚点：V3 §4.2（importance 1..5 全部允许并保留到 MemoryOperationInput）。"""
    op = _create_op(evidence=[11], importance=importance)
    result = _validate(_payload([op]), batch_message_ids={11})
    assert len(result) == 1
    assert result[0].importance == importance


def test_validate_batch_preserves_evidence_order_and_legacy_compat() -> None:
    """锚点：V3 §4.2（通过后 tuple 保序；不传 batch_message_ids 时旧 payload 仍通过但类型错误仍拒绝）。"""
    allowed = _allowed_targets()
    batch = {11, 12, 13}
    operations = [
        _create_op(evidence=[13, 11, 12], importance=4),
        _update_op(evidence=[12, 11]),
    ]
    result = _validate(
        _payload(operations),
        allowed_update_targets=allowed,
        batch_message_ids=batch,
    )
    assert len(result) == 2
    assert result[0].evidence_message_ids == (13, 11, 12)
    assert result[0].importance == 4
    assert result[1].evidence_message_ids == (12, 11)
    assert result[1].importance is None

    legacy = _validate(_payload([_create_op()]))
    assert len(legacy) == 1
    assert legacy[0].evidence_message_ids == ()
    assert legacy[0].importance is None

    _expect_validation_error(_payload([_create_op(evidence=["1"])]))
    _expect_validation_error(_payload([_create_op(evidence=[True])]))
    _expect_validation_error(_payload([_create_op(evidence=[1, 1])]))
    _expect_validation_error(_payload([_create_op(importance=0)]))
    _expect_validation_error(_payload([_create_op(importance=6)]))
    _expect_validation_error(_payload([_create_op(importance=True)]))
    _expect_validation_error(_payload([_create_op(importance="3")]))
    _expect_validation_error(_payload([_create_op(importance=1.5)]))


def test_apply_extraction_result_create_writes_evidence_quote_truncation_and_importance() -> None:
    """锚点：V3 §2.2/§3.3（create 证据入库、quote 去首尾空白并截断 200 加 …、importance 设置、排序与过滤）。"""
    from bookfriend.novel_app.memory.repo import MemoryEvidence

    repo = _new_repo()
    long_body = "  " + ("甲" * 199) + "乙" + ("后续" * 30) + "  "
    short_body = "  短句证据  "
    batch = _insert_rows(
        repo,
        [
            _row("s1", 0, 1, "user", "user", long_body, book_id="book-A"),
            _row("s1", 1, 1, "assistant", "reply", short_body, book_id="book-A"),
        ],
    )
    long_id, short_id = batch[0].id, batch[1].id
    assert long_id != short_id

    pages = _apply(
        repo,
        [
            _op(
                "create",
                scope="book",
                book_id="book-A",
                title="证据页",
                summary="摘要",
                body_markdown="正文",
                evidence_message_ids=[short_id, long_id],
                importance=5,
            )
        ],
        message_ids_to_mark=[long_id, short_id],
        now_ms=7000,
    )
    assert len(pages) == 1
    page = pages[0]
    assert page.importance == 5
    assert page.access_count == 0
    assert page.last_accessed_at_ms is None

    evidence = repo.list_page_evidence(page_id=page.id)
    assert len(evidence) == 2
    assert all(isinstance(item, MemoryEvidence) for item in evidence)
    assert [item.message_id for item in evidence] == sorted([long_id, short_id])
    assert [item.version for item in evidence] == [1, 1]
    by_message = {item.message_id: item for item in evidence}
    expected_long_quote = ("甲" * 199) + "乙" + "…"
    assert by_message[long_id].quote == expected_long_quote
    assert len(by_message[long_id].quote) == 201
    assert by_message[short_id].quote == "短句证据"
    for item in evidence:
        assert item.page_id == page.id
        assert item.created_at_ms == 7000

    assert repo.list_page_evidence(page_id=page.id, version=1) == evidence
    assert repo.list_page_evidence(page_id=page.id, version=2) == []
    assert repo.list_page_evidence(page_id="no-such-page") == []


def test_apply_extraction_result_update_retire_evidence_sorting_and_importance() -> None:
    """锚点：V3 §3.2 8 / §3.3（update 生成新版本证据；retire 带证据也入库；importance 缺省保持；排序 version DESC, message_id ASC）。"""
    repo = _new_repo()
    batch = _insert_rows(
        repo,
        [
            _row("s1", 0, 1, "user", "user", "第一次原话", book_id="book-A"),
            _row("s1", 1, 1, "assistant", "reply", "第二次原话", book_id="book-A"),
            _row("s1", 2, 2, "user", "user", "第三次原话", book_id="book-A"),
        ],
    )
    first_id, second_id, third_id = [message.id for message in batch]

    created = _apply(
        repo,
        [
            _op(
                "create",
                scope="book",
                book_id="book-A",
                title="版本页",
                summary="v1摘要",
                body_markdown="v1正文",
                evidence_message_ids=[first_id],
                importance=2,
            )
        ],
        now_ms=5000,
    )[0]
    assert created.version == 1
    assert created.importance == 2

    updated_v2 = _apply(
        repo,
        [
            _op(
                "update",
                scope="book",
                book_id="book-A",
                target_page_id=created.id,
                title="版本页v2",
                summary="v2摘要",
                body_markdown="v2正文",
                evidence_message_ids=[second_id],
                importance=4,
            )
        ],
        expected_versions={created.id: 1},
        now_ms=6000,
    )[0]
    assert updated_v2.version == 2
    assert updated_v2.importance == 4

    updated_v3 = _apply(
        repo,
        [
            _op(
                "update",
                scope="book",
                book_id="book-A",
                target_page_id=created.id,
                title="版本页v3",
                summary="v3摘要",
                body_markdown="v3正文",
                evidence_message_ids=[second_id, first_id],
                importance=None,
            )
        ],
        expected_versions={created.id: 2},
        now_ms=7000,
    )[0]
    assert updated_v3.version == 3
    assert updated_v3.importance == 4

    retired = _apply(
        repo,
        [
            _op(
                "retire",
                scope="book",
                book_id="book-A",
                target_page_id=created.id,
                reason="读者改口",
                evidence_message_ids=[third_id],
                importance=1,
            )
        ],
        expected_versions={created.id: 3},
        now_ms=8000,
    )[0]
    assert retired.status == "retired"
    assert retired.version == 4
    assert retired.importance == 4

    evidence = repo.list_page_evidence(page_id=created.id)
    assert [(item.version, item.message_id) for item in evidence] == [
        (4, third_id),
        (3, first_id),
        (3, second_id),
        (2, second_id),
        (1, first_id),
    ]
    assert [item.created_at_ms for item in evidence] == [
        8000,
        7000,
        7000,
        6000,
        5000,
    ]
    quotes_by_message = {
        first_id: "第一次原话",
        second_id: "第二次原话",
        third_id: "第三次原话",
    }
    for item in evidence:
        assert item.quote == quotes_by_message[item.message_id]
        assert item.page_id == created.id

    version_three = repo.list_page_evidence(page_id=created.id, version=3)
    assert [(item.version, item.message_id) for item in version_three] == [
        (3, first_id),
        (3, second_id),
    ]


def test_apply_extraction_result_missing_evidence_message_rolls_back_batch() -> None:
    """锚点：V3 §3.3（证据 message id 不存在抛 MemoryRepoConflictError 且整批回滚：页/修订/消息 processed 不变）。"""
    from bookfriend.novel_app.memory.repo import MemoryRepoConflictError

    repo = _new_repo()
    batch = _insert_rows(
        repo,
        [
            _row("s1", 0, 1, "user", "user", "真实原话", book_id="book-A"),
            _row("s1", 1, 1, "assistant", "reply", "回复", book_id="book-A"),
        ],
    )
    message_id = batch[0].id

    with pytest.raises(MemoryRepoConflictError):
        _apply(
            repo,
            [
                _op(
                    "create",
                    scope="book",
                    book_id="book-A",
                    title="不应存在",
                    summary="摘要",
                    body_markdown="正文",
                    evidence_message_ids=[message_id, 987654321],
                )
            ],
            message_ids_to_mark=[message_id],
            now_ms=6000,
        )
    pages, total = repo.list_wiki_pages(scope=None, status=None, limit=100, offset=0)
    assert total == 0 and pages == []
    assert [m.memory_processed for m in repo.get_conversations_by_ids([message_id])] == [0]
    assert repo.list_recent_revisions(page_id=None, limit=10) == []

    created = _apply(
        repo,
        [
            _op(
                "create",
                scope="book",
                book_id="book-A",
                title="合法页",
                summary="v1摘要",
                body_markdown="v1正文",
                evidence_message_ids=[message_id],
            )
        ],
        now_ms=7000,
    )[0]
    with pytest.raises(MemoryRepoConflictError):
        _apply(
            repo,
            [
                _op(
                    "update",
                    scope="book",
                    book_id="book-A",
                    target_page_id=created.id,
                    title="更新不应生效",
                    summary="v2摘要",
                    body_markdown="v2正文",
                    evidence_message_ids=[message_id, 987654321],
                )
            ],
            expected_versions={created.id: 1},
            message_ids_to_mark=[message_id],
            now_ms=8000,
        )
    stored = repo.get_page(created.id, current_book_id="book-A")
    assert stored.version == 1
    assert stored.title == "合法页"
    assert [m.memory_processed for m in repo.get_conversations_by_ids([message_id])] == [0]
    revisions = repo.list_recent_revisions(page_id=created.id, limit=10)
    assert len(revisions) == 1 and revisions[0].action == "create"
    assert [(item.version, item.message_id) for item in repo.list_page_evidence(page_id=created.id)] == [
        (1, message_id)
    ]


def test_explicit_upsert_and_update_do_not_write_evidence() -> None:
    """锚点：V3 §2.2（explicit_upsert 不产生证据，explicit 页 evidence=[] 合法）。"""
    repo = _new_repo()
    page, created = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="显式约定",
        summary="摘要",
        body_markdown="正文",
        now_ms=1000,
    )
    assert created is True
    assert repo.list_page_evidence(page_id=page.id) == []

    updated, created_again = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="显式约定",
        summary="新摘要",
        body_markdown="新正文",
        now_ms=2000,
    )
    assert created_again is False
    assert updated.version == 2
    assert repo.list_page_evidence(page_id=page.id) == []


# ---------------------------------------------------------------------------
# C. Wiki 检索（仓储 + WikiSearchEngine + search_wiki 工具 + 目录上下文）
# ---------------------------------------------------------------------------


def test_fetch_pending_wiki_embeddings_filters_active_stale_and_orders() -> None:
    """锚点：V3 §3.2 1（仅 active 且 embedding 为空或版本不符；updated_at DESC,id ASC；limit；文本拼接）。"""
    repo = _new_repo()
    old = _create_page(
        repo, title="旧页", summary="旧摘要", body="旧正文", now_ms=1000
    )
    mid = _create_page(
        repo, title="中页", summary="中摘要", body="中正文", now_ms=2000
    )
    new = _create_page(
        repo, title="新页", summary="新摘要", body="新正文", now_ms=3000
    )
    dormant = _create_page(
        repo, title="休眠页", summary="夏", body="冬", now_ms=4000
    )
    repo.mark_page_dormant(
        page_id=dormant.id, expected_version=1, now_ms=4500, reason="休眠"
    )
    retired = _create_page(
        repo, title="废止页", summary="秋", body="春", now_ms=5000
    )
    _apply(
        repo,
        [
            _op(
                "retire",
                scope="book",
                book_id="book-A",
                target_page_id=retired.id,
                reason="废止",
            )
        ],
        expected_versions={retired.id: 1},
        now_ms=5500,
    )

    pending = repo.fetch_pending_wiki_embeddings(limit=10)
    assert pending == [
        (new.id, 1, "新页\n新摘要\n新正文"),
        (mid.id, 1, "中页\n中摘要\n中正文"),
        (old.id, 1, "旧页\n旧摘要\n旧正文"),
    ]
    assert repo.fetch_pending_wiki_embeddings(limit=2) == pending[:2]

    assert repo.save_wiki_embeddings(
        items=[(new.id, 1, _vec({0: 1.0}))]
    ) == 1
    assert [item[0] for item in repo.fetch_pending_wiki_embeddings(limit=10)] == [
        mid.id,
        old.id,
    ]

    _apply(
        repo,
        [
            _op(
                "update",
                scope="book",
                book_id="book-A",
                target_page_id=new.id,
                title="新页二版",
                summary="新摘要二版",
                body_markdown="新正文二版",
            )
        ],
        expected_versions={new.id: 1},
        now_ms=6000,
    )
    pending_after_update = repo.fetch_pending_wiki_embeddings(limit=10)
    assert pending_after_update == [
        (new.id, 2, "新页二版\n新摘要二版\n新正文二版"),
        (mid.id, 1, "中页\n中摘要\n中正文"),
        (old.id, 1, "旧页\n旧摘要\n旧正文"),
    ]


def test_save_wiki_embeddings_validates_dimension_zero_write_and_skips_inactive_stale() -> None:
    """锚点：V3 §3.2 2（任一维度!=1792 抛 ValueError 且零写入；过期版本/休眠/废止跳过不报错；返回实际更新行数）。"""
    repo = _new_repo()
    active = _create_page(repo, title="活动页", now_ms=1000)
    other = _create_page(repo, title="另一页", now_ms=2000)
    dormant = _create_page(repo, title="休眠页", now_ms=3000)
    repo.mark_page_dormant(
        page_id=dormant.id, expected_version=1, now_ms=3500, reason="休眠"
    )
    retired = _create_page(repo, title="废止页", now_ms=4000)
    _apply(
        repo,
        [
            _op(
                "retire",
                scope="book",
                book_id="book-A",
                target_page_id=retired.id,
                reason="废止",
            )
        ],
        expected_versions={retired.id: 1},
        now_ms=4500,
    )

    with pytest.raises(ValueError):
        repo.save_wiki_embeddings(items=[(active.id, 1, [0.1] * 1791)])
    with pytest.raises(ValueError):
        repo.save_wiki_embeddings(items=[(other.id, 1, [0.1] * 1793)])
    with pytest.raises(ValueError):
        repo.save_wiki_embeddings(
            items=[
                (active.id, 1, _vec({0: 1.0})),
                (other.id, 1, [0.1] * 1791),
            ]
        )
    pending_after_invalid = repo.fetch_pending_wiki_embeddings(limit=10)
    assert [item[0] for item in pending_after_invalid] == [other.id, active.id]

    saved = repo.save_wiki_embeddings(
        items=[
            (active.id, 1, _vec({0: 1.0})),
            (other.id, 2, _vec({1: 1.0})),
            (dormant.id, 1, _vec({2: 1.0})),
            (retired.id, 1, _vec({3: 1.0})),
        ]
    )
    assert saved == 1
    assert [item[0] for item in repo.fetch_pending_wiki_embeddings(limit=10)] == [
        other.id
    ]

    assert repo.save_wiki_embeddings(items=[(other.id, 1, _vec({1: 1.0}))]) == 1
    assert repo.fetch_pending_wiki_embeddings(limit=10) == []


def test_search_vector_wiki_pages_scope_status_cosine_and_validation() -> None:
    """锚点：V3 §3.2 3（scope 过滤 user+当前书、绝不返回他书、不含 retired/无向量、dormant 开关、cosine 同分 id ASC、非法 scope/维度）。"""
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError

    repo = _new_repo()
    u1 = _create_page(
        repo, scope="user", book_id=None, title="用户活跃一", now_ms=1000
    )
    u2 = _create_page(
        repo, scope="user", book_id=None, title="用户休眠二", now_ms=2000
    )
    a1 = _create_page(repo, title="本书活跃一", now_ms=3000)
    a2 = _create_page(repo, title="本书休眠二", now_ms=4000)
    b1 = _create_page(
        repo, scope="book", book_id="book-B", title="他书活跃", now_ms=5000
    )
    retired = _create_page(repo, title="本书废止", now_ms=6000)
    no_embed = _create_page(repo, title="本书无向量", now_ms=7000)

    assert repo.save_wiki_embeddings(
        items=[
            (u1.id, 1, _vec({0: 1.0})),
            (u2.id, 1, _vec({0: 0.6, 1: 0.8})),
            (a1.id, 1, _vec({0: 0.8, 1: 0.6})),
            (a2.id, 1, _vec({0: 1.0})),
            (b1.id, 1, _vec({0: 1.0})),
            (retired.id, 1, _vec({0: 1.0})),
        ]
    ) == 6
    repo.mark_page_dormant(
        page_id=u2.id, expected_version=1, now_ms=4500, reason="休眠"
    )
    repo.mark_page_dormant(
        page_id=a2.id, expected_version=1, now_ms=4600, reason="休眠"
    )
    _apply(
        repo,
        [
            _op(
                "retire",
                scope="book",
                book_id="book-A",
                target_page_id=retired.id,
                reason="废止",
            )
        ],
        expected_versions={retired.id: 1},
        now_ms=8000,
    )

    query = _vec({0: 1.0})
    results = repo.search_vector_wiki_pages(
        query_vector=query,
        current_book_id="book-A",
        scope="context",
        include_dormant=True,
        limit=10,
    )
    expected_pairs = [(u1, 1.0), (a2, 1.0), (a1, 0.8), (u2, 0.6)]
    expected = sorted(expected_pairs, key=lambda item: (-item[1], item[0].id))
    assert [item[0].id for item in results] == [item[0].id for item in expected]
    assert all(isinstance(item[0], type(u1)) for item in results)
    for (page, similarity), (_expected_page, expected_similarity) in zip(
        results, expected
    ):
        assert similarity == pytest.approx(expected_similarity, abs=1e-9)
        assert page.id not in {b1.id, retired.id, no_embed.id}

    active_only = repo.search_vector_wiki_pages(
        query_vector=query,
        current_book_id="book-A",
        scope="context",
        include_dormant=False,
        limit=10,
    )
    assert [item[0].id for item in active_only] == [u1.id, a1.id]

    user_context_none = repo.search_vector_wiki_pages(
        query_vector=query,
        current_book_id=None,
        scope="context",
        include_dormant=True,
        limit=10,
    )
    assert [item[0].id for item in user_context_none] == [u1.id, u2.id]
    assert all(
        page.id not in {a1.id, a2.id, b1.id}
        for page in (result_item[0] for result_item in user_context_none)
    )

    user_scope = repo.search_vector_wiki_pages(
        query_vector=query,
        current_book_id="book-A",
        scope="user",
        include_dormant=True,
        limit=10,
    )
    assert {item[0].id for item in user_scope} == {u1.id, u2.id}

    user_scope_no_dormant = repo.search_vector_wiki_pages(
        query_vector=query,
        current_book_id=None,
        scope="user",
        include_dormant=False,
        limit=10,
    )
    assert [item[0].id for item in user_scope_no_dormant] == [u1.id]

    limited = repo.search_vector_wiki_pages(
        query_vector=query,
        current_book_id="book-A",
        scope="context",
        include_dormant=True,
        limit=2,
    )
    assert len(limited) == 2

    with pytest.raises(MemoryInvalidInputError):
        repo.search_vector_wiki_pages(
            query_vector=query,
            current_book_id="book-A",
            scope="book",
            limit=5,
        )
    with pytest.raises(MemoryInvalidInputError):
        repo.search_vector_wiki_pages(
            query_vector=query,
            current_book_id="book-A",
            scope="all",
            limit=5,
        )
    with pytest.raises(ValueError):
        repo.search_vector_wiki_pages(
            query_vector=[0.1] * 1791,
            current_book_id="book-A",
            scope="context",
            limit=5,
        )


def test_list_wiki_pages_for_scope_filters_status_dormant_and_orders() -> None:
    """锚点：V3 §3.2 4（同 scope/status 过滤规则；include_dormant 开关；非法 scope 抛 MemoryInvalidInputError；updated_at DESC,id ASC）。"""
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError

    repo = _new_repo()
    u_active = _create_page(
        repo, scope="user", book_id=None, title="用户活跃", now_ms=1000
    )
    u_dormant = _create_page(
        repo, scope="user", book_id=None, title="用户休眠", now_ms=2000
    )
    a_active = _create_page(repo, title="本书活跃", now_ms=3000)
    a_dormant = _create_page(repo, title="本书休眠", now_ms=4000)
    other = _create_page(
        repo, scope="book", book_id="book-B", title="他书活跃", now_ms=5000
    )
    retired = _create_page(repo, title="本书废止", now_ms=6000)
    repo.mark_page_dormant(
        page_id=u_dormant.id, expected_version=1, now_ms=4500, reason="休眠"
    )
    repo.mark_page_dormant(
        page_id=a_dormant.id, expected_version=1, now_ms=4600, reason="休眠"
    )
    _apply(
        repo,
        [
            _op(
                "retire",
                scope="book",
                book_id="book-A",
                target_page_id=retired.id,
                reason="废止",
            )
        ],
        expected_versions={retired.id: 1},
        now_ms=7000,
    )

    active_pages = repo.list_wiki_pages_for_scope(
        current_book_id="book-A", scope="context", include_dormant=False
    )
    assert [page.id for page in active_pages] == [
        page.id
        for page in sorted(
            [a_active, u_active], key=lambda p: (-p.updated_at_ms, p.id)
        )
    ]
    assert all(page.status == "active" for page in active_pages)

    with_dormant = repo.list_wiki_pages_for_scope(
        current_book_id="book-A", scope="context", include_dormant=True
    )
    # 休眠页 updated_at_ms 在 mark dormant 时更新为 4600/4500，排序按最新 updated_at DESC
    assert [page.id for page in with_dormant] == [
        a_dormant.id,
        u_dormant.id,
        a_active.id,
        u_active.id,
    ]
    ids = {page.id for page in with_dormant}
    assert other.id not in ids
    assert retired.id not in ids

    none_book = repo.list_wiki_pages_for_scope(
        current_book_id=None, scope="context", include_dormant=True
    )
    assert [page.id for page in none_book] == [u_dormant.id, u_active.id]

    user_only = repo.list_wiki_pages_for_scope(
        current_book_id="book-A", scope="user", include_dormant=True
    )
    assert [page.id for page in user_only] == [u_dormant.id, u_active.id]

    for bad_scope in ("book", "all", "", "Context"):
        with pytest.raises(MemoryInvalidInputError):
            repo.list_wiki_pages_for_scope(
                current_book_id="book-A", scope=bad_scope, include_dormant=False
            )


@pytest.mark.parametrize(
    "overrides",
    [
        {"query": ""},
        {"query": "   "},
        {"query": 123},
        {"query": None},
        {"query": ["周伯通"]},
        {"query": "周伯通", "scope": "book"},
        {"query": "周伯通", "scope": "all"},
        {"query": "周伯通", "scope": ""},
        {"query": "周伯通", "scope": None},
        {"query": "周伯通", "limit": 0},
        {"query": "周伯通", "limit": 11},
        {"query": "周伯通", "limit": -1},
        {"query": "周伯通", "limit": True},
        {"query": "周伯通", "limit": "5"},
        {"query": "周伯通", "limit": 1.5},
    ],
)
def test_wiki_search_engine_invalid_args_raise_before_any_dependency_call(
    overrides: dict[str, Any],
) -> None:
    """锚点：V3 §5.2（非法 query/scope/limit 抛 MemoryInvalidInputError 且不调 embedder/reranker/repo 搜索）。"""
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError

    repo = _NoCallRepo()
    embedder = _SpyEmbedder()
    reranker = _SpyReranker()
    engine = _engine(repo, embedder, reranker)
    kwargs: dict[str, Any] = {
        "query": "周伯通",
        "current_book_id": "book-A",
        "scope": "context",
        "limit": 5,
    }
    kwargs.update(overrides)

    with pytest.raises(MemoryInvalidInputError):
        engine.search(**kwargs)
    assert embedder.calls == []
    assert reranker.calls == []
    assert repo.search_vector_calls == 0
    assert repo.list_calls == 0


def test_wiki_search_engine_empty_channels_outcome_and_outcome_frozen() -> None:
    """锚点：V3 §5.2（两路全空返回 WikiSearchOutcome([],0,0)；query.strip 传 embedder；reranker 不调用；frozen）。"""
    from bookfriend.novel_app.memory.wiki_search import WikiSearchOutcome

    assert dataclasses.is_dataclass(WikiSearchOutcome)
    assert {field.name for field in dataclasses.fields(WikiSearchOutcome)} == {
        "hits",
        "vector_hits",
        "bm25_hits",
    }
    outcome_frozen = WikiSearchOutcome(hits=[], vector_hits=0, bm25_hits=0)
    with pytest.raises(dataclasses.FrozenInstanceError):
        outcome_frozen.vector_hits = 1  # type: ignore[misc]

    repo = _new_repo()
    embedder = _SpyEmbedder(_vec({0: 1.0}))
    reranker = _SpyReranker()
    engine = _engine(repo, embedder, reranker)
    outcome = engine.search(
        query="  周伯通  ", current_book_id="book-A", scope="context", limit=5
    )
    assert isinstance(outcome, WikiSearchOutcome)
    assert outcome.hits == []
    assert outcome.vector_hits == 0
    assert outcome.bm25_hits == 0
    assert embedder.calls == [["周伯通"]]
    assert reranker.calls == []


def test_wiki_search_engine_bm25_scopes_before_top_k_and_excludes_other_books() -> None:
    """锚点：V3 §5.2（BM25 先 scope 过滤再 score DESC,page_id ASC 取 Top12；他书高分页不挤占；vector_hits/bm25_hits 为原始召回数）。"""
    repo = _new_repo()
    book_a_pages = [
        _create_page(
            repo,
            title=f"甲书周伯通{index:02d}",
            summary="周伯通",
            body="周伯通",
            now_ms=1000 + index,
        )
        for index in range(13)
    ]
    user_page = _create_page(
        repo,
        scope="user",
        book_id=None,
        title="跨书周伯通",
        summary="周伯通",
        body="周伯通",
        now_ms=9000,
    )
    other_book_pages = [
        _create_page(
            repo,
            scope="book",
            book_id="book-B",
            title=f"乙书周伯通{index:02d}",
            summary="周伯通 周伯通 周伯通",
            body="周伯通" * 50,
            now_ms=5000 + index,
        )
        for index in range(5)
    ]

    embedder = _SpyEmbedder(_vec({0: 1.0}))
    reranker = _SpyReranker(scores=[0.5] * 12)
    engine = _engine(repo, embedder, reranker)
    outcome = engine.search(
        query="周伯通", current_book_id="book-A", scope="context", limit=10
    )
    assert outcome.vector_hits == 0
    assert outcome.bm25_hits == 12
    assert len(outcome.hits) == 10
    allowed_ids = {page.id for page in book_a_pages} | {user_page.id}
    other_ids = {page.id for page in other_book_pages}
    returned_ids = {hit["pageId"] for hit in outcome.hits}
    assert returned_ids <= allowed_ids
    assert returned_ids.isdisjoint(other_ids)
    for hit in outcome.hits:
        assert hit["bookId"] in {"book-A", None}
        assert hit["similarity"] is None


def test_wiki_search_engine_rrf_hand_checked_then_rerank_overrides() -> None:
    """锚点：V3 §5.2（RRF k=60 手算候选顺序、rerank 覆盖 RRF 顺序、hits 10 键精确、BM25-only similarity=None、4 位小数）。"""
    from bookfriend.novel_app.memory.wiki_search import WikiSearchOutcome

    repo = _new_repo()
    page_a = _create_page(
        repo,
        title="周伯通",
        summary="周伯通",
        body="周伯通",
        now_ms=1000,
    )
    page_b = _create_page(
        repo,
        title="无关散步",
        summary="天气很好",
        body="公园散步",
        now_ms=2000,
    )
    page_c = _create_page(
        repo,
        title="周伯通 周伯通",
        summary="周伯通 周伯通",
        body="周伯通 周伯通",
        now_ms=3000,
    )
    page_d = _create_page(
        repo,
        title="周伯通 大理",
        summary="周伯通 大理",
        body="周伯通 大理",
        now_ms=4000,
    )
    assert repo.save_wiki_embeddings(
        items=[
            (page_a.id, 1, _vec({0: 1.0})),
            (page_b.id, 1, _vec({0: 0.8, 1: 0.6})),
            (page_c.id, 1, _vec({1: 1.0})),
        ]
    ) == 3

    text_by_page = {
        page.id: f"{page.title}\n{page.summary}\n{page.body_markdown}"
        for page in (page_a, page_b, page_c, page_d)
    }
    rerank_scores = {
        text_by_page[page_a.id]: 0.1,
        text_by_page[page_b.id]: 0.2,
        text_by_page[page_c.id]: 0.4,
        text_by_page[page_d.id]: 0.9,
    }
    embedder = _SpyEmbedder(_vec({0: 1.0}))
    reranker = _SpyReranker(scorer=lambda doc: rerank_scores[doc])
    engine = _engine(repo, embedder, reranker)

    outcome = engine.search(
        query="周伯通 大理", current_book_id="book-A", scope="context", limit=4
    )
    assert isinstance(outcome, WikiSearchOutcome)
    assert outcome.vector_hits == 3
    assert outcome.bm25_hits == 3
    # RRF 手算：A=1/61+1/63 > C=1/63+1/62 > D=1/61 > B=1/62
    expected_candidate_order = [
        text_by_page[page_a.id],
        text_by_page[page_c.id],
        text_by_page[page_d.id],
        text_by_page[page_b.id],
    ]
    assert len(reranker.calls) == 1
    query_to_rerank, docs_to_rerank = reranker.calls[0]
    assert query_to_rerank == "周伯通 大理"
    assert docs_to_rerank == expected_candidate_order

    expected_hit_order = [page_d.id, page_c.id, page_b.id, page_a.id]
    assert [hit["pageId"] for hit in outcome.hits] == expected_hit_order
    keys = {
        "pageId",
        "scope",
        "bookId",
        "title",
        "summary",
        "snippet",
        "updatedAtMs",
        "importance",
        "rerankScore",
        "similarity",
    }
    for hit in outcome.hits:
        assert set(hit.keys()) == keys
        assert isinstance(hit["pageId"], str)
        assert isinstance(hit["scope"], str)
        assert hit["bookId"] == "book-A"
        assert isinstance(hit["title"], str)
        assert isinstance(hit["summary"], str)
        assert isinstance(hit["snippet"], str)
        assert isinstance(hit["updatedAtMs"], int)
        assert isinstance(hit["importance"], int)
        assert isinstance(hit["rerankScore"], float)

    by_id = {hit["pageId"]: hit for hit in outcome.hits}
    assert by_id[page_d.id]["similarity"] is None
    assert by_id[page_a.id]["similarity"] == 1.0
    assert by_id[page_b.id]["similarity"] == 0.8
    assert by_id[page_c.id]["similarity"] == 0.0
    assert by_id[page_a.id]["rerankScore"] == 0.1
    assert by_id[page_b.id]["rerankScore"] == 0.2
    assert by_id[page_c.id]["rerankScore"] == 0.4
    assert by_id[page_d.id]["rerankScore"] == 0.9
    assert by_id[page_a.id]["importance"] == 3
    assert by_id[page_a.id]["updatedAtMs"] == 1000


def test_wiki_search_engine_snippet_truncation_and_score_rounding() -> None:
    """锚点：V3 §5.2（snippet 去换行空白前 300 字符超长加 …；rerankScore 与 similarity 保留 4 位小数）。"""
    repo = _new_repo()
    long_body = "丙" * 350
    page = _create_page(
        repo,
        title="片段测试",
        summary="摘要",
        body=long_body,
        now_ms=1000,
        importance=5,
    )
    assert repo.save_wiki_embeddings(
        items=[(page.id, 1, _vec({0: 1.0, 1: 1.0}))]
    ) == 1
    embedder = _SpyEmbedder(_vec({0: 1.0}))
    reranker = _SpyReranker(scores=[0.123456])
    engine = _engine(repo, embedder, reranker)

    outcome = engine.search(query="片段测试", current_book_id="book-A", limit=1)
    assert outcome.vector_hits == 1
    assert outcome.bm25_hits == 1
    assert len(outcome.hits) == 1
    hit = outcome.hits[0]
    assert hit["pageId"] == page.id
    assert hit["importance"] == 5
    assert hit["snippet"] == ("丙" * 300) + "…"
    assert len(hit["snippet"]) == 301
    assert hit["rerankScore"] == 0.1235
    assert hit["similarity"] == 0.7071


def test_search_wiki_tool_schema_metadata_and_description() -> None:
    """锚点：V3 §5.3（search_wiki 固定顺序第 4 个工具、元数据、参数/output schema 精确键与 oneOf/nullable、description 用途与不是原著证据提醒）。"""
    from bookfriend.harness.tools import ToolDefinition

    service = _FakeWikiService()
    box = _make_box(service)
    from bookfriend.novel_app.memory.tools import build_memory_tools

    tools = build_memory_tools(box)
    assert isinstance(tools, tuple)
    assert len(tools) == 4
    assert tuple(tool.name for tool in tools) == (
        "read_wiki_page",
        "save_memory",
        "search_conversation",
        "search_wiki",
    )
    assert all(isinstance(tool, ToolDefinition) for tool in tools)
    tool = tools[3]
    assert tool.read_only is True
    assert tool.idempotent is True
    assert tool.timeout_s == 30.0
    assert callable(tool.concurrency_safe)
    assert tool.concurrency_safe({}) is True

    params = tool.parameters
    assert params["type"] == "object"
    assert params["additionalProperties"] is False
    assert set(params["properties"]) == {"query", "scope", "limit"}
    assert list(params["required"]) == ["query"]
    assert params["properties"]["query"]["type"] == "string"
    scope_node = params["properties"]["scope"]
    assert scope_node["type"] == "string"
    assert set(scope_node["enum"]) == {"context", "user"}
    assert params["properties"]["limit"]["type"] == "integer"

    out = tool.output.schema
    assert out["type"] == "object"
    assert out["additionalProperties"] is False
    top_keys = {
        "query",
        "scope",
        "bookId",
        "count",
        "vectorHits",
        "bm25Hits",
        "hits",
    }
    assert set(out["properties"]) == top_keys
    assert set(out["required"]) == top_keys
    properties = out["properties"]
    assert properties["query"]["type"] == "string"
    assert properties["scope"]["type"] == "string"
    assert properties["count"]["type"] == "integer"
    assert properties["vectorHits"]["type"] == "integer"
    assert properties["bm25Hits"]["type"] == "integer"
    book_node = properties["bookId"]
    assert "type" not in book_node
    assert {branch["type"] for branch in book_node["oneOf"]} == {"string", "null"}

    hits_node = properties["hits"]
    assert hits_node["type"] == "array"
    hit_schema = hits_node["items"]
    assert hit_schema["type"] == "object"
    assert hit_schema["additionalProperties"] is False
    hit_keys = {
        "pageId",
        "scope",
        "bookId",
        "title",
        "summary",
        "snippet",
        "updatedAtMs",
        "importance",
        "rerankScore",
        "similarity",
    }
    assert set(hit_schema["properties"]) == hit_keys
    assert set(hit_schema["required"]) == hit_keys
    hit_properties = hit_schema["properties"]
    for key in ("pageId", "scope", "title", "summary", "snippet"):
        assert hit_properties[key]["type"] == "string", key
    assert hit_properties["updatedAtMs"]["type"] == "integer"
    assert hit_properties["importance"]["type"] == "integer"
    assert hit_properties["rerankScore"]["type"] == "number"
    hit_book = hit_properties["bookId"]
    assert "type" not in hit_book
    assert {branch["type"] for branch in hit_book["oneOf"]} == {"string", "null"}
    hit_similarity = hit_properties["similarity"]
    assert "type" not in hit_similarity
    assert {branch["type"] for branch in hit_similarity["oneOf"]} == {
        "number",
        "null",
    }

    description = tool.description
    assert isinstance(description, str) and description.strip() != ""
    for marker in ("检索", "长期记忆", "不是原著证据", "原著"):
        assert marker in description


def test_search_wiki_tool_execute_success_passes_args_and_returns_payload() -> None:
    """锚点：V3 §5.3（execute 成功输出 query/scope/bookId/count/vectorHits/bm25Hits/hits，参数默认与透传）。"""
    from bookfriend.harness.tools import validate_schema_value

    hits = [
        _wiki_hit(page_id="mem_page_001"),
        _wiki_hit(
            page_id="mem_page_002",
            scope="user",
            book_id=None,
            title="跨书偏好",
            summary="读者偏好摘要",
            snippet="跨书片段",
            importance=5,
            rerank_score=0.5,
            similarity=None,
        ),
    ]
    service = _FakeWikiService()
    service.search_wiki_result = SimpleNamespace(
        hits=hits, vector_hits=4, bm25_hits=3
    )
    box = _make_box(service)
    tool = _tools_by_name(box)["search_wiki"]
    context = _tool_context(book_id="book-A")

    result = tool.execute({"query": "  周伯通  "}, context)
    assert service.search_wiki_calls == [
        {
            "query": "周伯通",
            "current_book_id": "book-A",
            "scope": "context",
            "limit": 5,
        }
    ]
    assert result == {
        "query": "周伯通",
        "scope": "context",
        "bookId": "book-A",
        "count": 2,
        "vectorHits": 4,
        "bm25Hits": 3,
        "hits": hits,
    }
    assert validate_schema_value(tool.output.schema, result) == ()

    custom = tool.execute(
        {"query": "周伯通", "scope": "user", "limit": 10}, context
    )
    assert service.search_wiki_calls[1] == {
        "query": "周伯通",
        "current_book_id": "book-A",
        "scope": "user",
        "limit": 10,
    }
    assert custom["scope"] == "user"
    assert custom["bookId"] == "book-A"
    assert custom["count"] == 2
    assert validate_schema_value(tool.output.schema, custom) == ()


def test_search_wiki_tool_render_hits_and_empty_zero_counts() -> None:
    """锚点：V3 §5.3（render 命中含 pageId/title/importance/rerankScore/summary/snippet；空结果明确向量命中 0 / 关键词命中 0）。"""
    service = _FakeWikiService()
    hit = _wiki_hit(
        page_id="mem_page_009",
        title="周伯通态度",
        summary="读者对周伯通的态度摘要",
        snippet="读者认为周伯通并不讨喜。",
        importance=4,
        rerank_score=0.8765,
    )
    service.search_wiki_result = SimpleNamespace(
        hits=[hit], vector_hits=2, bm25_hits=1
    )
    tool = _tools_by_name(_make_box(service))["search_wiki"]
    args = {"query": "周伯通"}
    result = tool.execute(args, _tool_context(book_id="book-A"))
    rendered = _render_text(tool, args, result)
    for marker in (
        "mem_page_009",
        "周伯通态度",
        "4",
        "0.8765",
        "读者对周伯通的态度摘要",
        "读者认为周伯通并不讨喜。",
    ):
        assert marker in rendered
    assert "read_wiki_page" in rendered
    assert "原著" in rendered

    service.search_wiki_result = SimpleNamespace(
        hits=[], vector_hits=0, bm25_hits=0
    )
    empty_result = tool.execute(args, _tool_context(book_id="book-A"))
    assert empty_result == {
        "query": "周伯通",
        "scope": "context",
        "bookId": "book-A",
        "count": 0,
        "vectorHits": 0,
        "bm25Hits": 0,
        "hits": [],
    }
    empty_rendered = _render_text(tool, args, empty_result)
    assert "未检索到" in empty_rendered
    assert "向量命中 0" in empty_rendered
    assert "关键词命中 0" in empty_rendered


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"query": ""},
        {"query": "   "},
        {"query": 123},
        {"query": None},
        {"query": "周伯通", "scope": "book"},
        {"query": "周伯通", "scope": "all"},
        {"query": "周伯通", "scope": "CONTEXT"},
        {"query": "周伯通", "limit": 0},
        {"query": "周伯通", "limit": 11},
        {"query": "周伯通", "limit": True},
        {"query": "周伯通", "limit": "5"},
        {"query": "周伯通", "limit": 1.5},
    ],
)
def test_search_wiki_tool_invalid_arguments_rejected(args: dict[str, Any]) -> None:
    """锚点：V3 §5.3（非法 query/scope/limit 抛 ToolRuntimeError INVALID_ARGS，不调服务、不 clamp）。"""
    from bookfriend.harness.tools import ToolRuntimeError

    service = _FakeWikiService()
    tool = _tools_by_name(_make_box(service))["search_wiki"]
    with pytest.raises(ToolRuntimeError) as excinfo:
        tool.execute(args, _tool_context(book_id="book-A"))
    assert excinfo.value.code == "INVALID_ARGS"
    assert str(excinfo.value).strip() != ""
    assert service.search_wiki_calls == []


def test_search_wiki_tool_subagent_and_backend_errors() -> None:
    """锚点：V3 §5.3（子代理 INVALID_ARGS；MemoryServiceError/RuntimeError 转 MEMORY_UNAVAILABLE 不返回空 hits）。"""
    from bookfriend.harness.tools import ToolRuntimeError

    from bookfriend.novel_app.memory.repo import MemoryServiceError

    service = _FakeWikiService()
    tool = _tools_by_name(_make_box(service))["search_wiki"]
    with pytest.raises(ToolRuntimeError) as excinfo:
        tool.execute(
            {"query": "周伯通"}, _tool_context(book_id="book-A", origin="subagent")
        )
    assert excinfo.value.code == "INVALID_ARGS"
    assert service.search_wiki_calls == []

    for error in (MemoryServiceError("模拟存储故障"), RuntimeError("模拟连接中断")):
        service = _FakeWikiService()
        service.search_wiki_error = error
        tool = _tools_by_name(_make_box(service))["search_wiki"]
        with pytest.raises(ToolRuntimeError) as excinfo:
            tool.execute({"query": "周伯通"}, _tool_context(book_id="book-A"))
        assert excinfo.value.code == "MEMORY_UNAVAILABLE"
        assert str(excinfo.value).strip() != ""


def test_wiki_store_render_index_lists_search_wiki_and_context_behavior_unchanged() -> None:
    """锚点：V3 §5.4（render_index 约定文案增加 search_wiki 且保持首行/标签成对；PromptContext 行为不变）。"""
    from bookfriend.harness.context import PromptContext

    repo = _new_repo()
    repo.explicit_upsert(
        scope="user",
        book_id=None,
        target_page_id=None,
        title="跨书偏好",
        summary="读者偏好摘要",
        body_markdown="正文",
        now_ms=1000,
    )
    from bookfriend.novel_app.memory.wiki_store import WikiStore

    text = WikiStore(repo).render_index(None)
    assert text.startswith(_FIRST_LINE)
    assert "<user_wiki_index label=" in text and "</user_wiki_index>" in text
    for name in ("read_wiki_page", "search_conversation", "search_wiki"):
        assert name in text

    service = _FakeWikiService()
    service.index_text = text
    box = _make_box(service)
    from bookfriend.novel_app.memory.context import build_wiki_index_prompt_context

    context = build_wiki_index_prompt_context(box)
    assert isinstance(context, PromptContext)
    assert context.name == "memory-wiki-index"
    assert context.order == 25
    assert context.interpolate is False
    assert context.channel == "wiki-index"
    assert context.required is False

    session = SimpleNamespace(
        id="sess-v3",
        header=SimpleNamespace(origin=None, metadata={"bookId": "book-A"}),
    )
    assembly = SimpleNamespace(session=session, turn=1, step=1, tools=(), variables={})
    rendered = context.text(assembly)
    assert rendered.strip() == text.strip()
    assert "search_wiki" in rendered


class _FakeWikiService:
    """p16 工具/HTTP 测试用门面替身。"""

    def __init__(self) -> None:
        self.search_wiki_result: Any = SimpleNamespace(
            hits=[], vector_hits=0, bm25_hits=0
        )
        self.search_wiki_error: BaseException | None = None
        self.search_wiki_calls: list[dict[str, Any]] = []
        self.read_page_result: Any = None
        self.read_page_error: BaseException | None = None
        self.read_page_calls: list[dict[str, Any]] = []
        self.read_page_evidence_result: list[Any] = []
        self.read_page_evidence_error: BaseException | None = None
        self.read_page_evidence_calls: list[dict[str, Any]] = []
        self.index_text = ""
        self.trigger_review_result: Any = None
        self.trigger_review_error: BaseException | None = None
        self.trigger_review_calls = 0
        self.pages_payload_result: Any = None
        self.pages_payload_error: BaseException | None = None
        self.pages_payload_calls: list[dict[str, Any]] = []
        self.page_payload_result: Any = None
        self.page_payload_error: BaseException | None = None
        self.page_payload_calls: list[str] = []

    def search_wiki(
        self,
        *,
        query: str,
        current_book_id: str | None,
        scope: str = "context",
        limit: int = 5,
    ) -> Any:
        self.search_wiki_calls.append(
            {
                "query": query,
                "current_book_id": current_book_id,
                "scope": scope,
                "limit": limit,
            }
        )
        if self.search_wiki_error is not None:
            raise self.search_wiki_error
        return self.search_wiki_result

    def read_page(self, page_id: str, *, current_book_id: str | None) -> Any:
        self.read_page_calls.append(
            {"page_id": page_id, "current_book_id": current_book_id}
        )
        if self.read_page_error is not None:
            raise self.read_page_error
        return self.read_page_result

    def read_page_evidence(
        self, page_id: str, *, version: int | None = None
    ) -> list[Any]:
        self.read_page_evidence_calls.append(
            {"page_id": page_id, "version": version}
        )
        if self.read_page_evidence_error is not None:
            raise self.read_page_evidence_error
        return list(self.read_page_evidence_result)

    def render_index(
        self, current_book_id: str | None, book_title: str | None = None
    ) -> str:
        del current_book_id, book_title
        return self.index_text

    def trigger_review(self) -> Any:
        self.trigger_review_calls += 1
        if self.trigger_review_error is not None:
            raise self.trigger_review_error
        return self.trigger_review_result

    def pages_payload(
        self,
        *,
        scope: str | None,
        status: str | None,
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        self.pages_payload_calls.append(
            {"scope": scope, "status": status, "limit": limit, "offset": offset}
        )
        if self.pages_payload_error is not None:
            raise self.pages_payload_error
        return self.pages_payload_result

    def page_payload(self, page_id: str) -> dict[str, Any]:
        self.page_payload_calls.append(page_id)
        if self.page_payload_error is not None:
            raise self.page_payload_error
        return self.page_payload_result


def test_read_wiki_page_tool_returns_and_renders_current_version_evidence() -> None:
    """锚点：V3 §6.5（read_wiki_page output evidence 来自当前 version；render 追加依据原话列表；无证据不渲染）。"""
    from bookfriend.harness.tools import validate_schema_value

    from bookfriend.novel_app.memory.repo import MemoryEvidence

    service = _FakeWikiService()
    service.read_page_result = _page(
        "mem_book_001",
        scope="book",
        book_id="book-A",
        title="周伯通态度",
        summary="读者态度摘要",
        body_markdown="读者认为周伯通并不讨喜。",
        origin="auto",
        version=2,
        updated_at_ms=1700000005000,
    )
    service.read_page_evidence_result = [
        MemoryEvidence(
            page_id="mem_book_001",
            version=2,
            message_id=77,
            quote="读者原话：周伯通不讨喜",
            created_at_ms=1700000005000,
        ),
        MemoryEvidence(
            page_id="mem_book_001",
            version=2,
            message_id=78,
            quote="第二条依据",
            created_at_ms=1700000006000,
        ),
    ]
    tool = _tools_by_name(_make_box(service))["read_wiki_page"]
    result = tool.execute(
        {"page_id": "mem_book_001"}, _tool_context(book_id="book-A")
    )
    assert service.read_page_calls == [
        {"page_id": "mem_book_001", "current_book_id": "book-A"}
    ]
    assert service.read_page_evidence_calls == [
        {"page_id": "mem_book_001", "version": 2}
    ]
    assert result["evidence"] == [
        {
            "messageId": 77,
            "quote": "读者原话：周伯通不讨喜",
            "createdAtMs": 1700000005000,
        },
        {
            "messageId": 78,
            "quote": "第二条依据",
            "createdAtMs": 1700000006000,
        },
    ]
    assert validate_schema_value(tool.output.schema, result) == ()
    rendered = _render_text(tool, {"page_id": "mem_book_001"}, result)
    assert "依据原话" in rendered
    assert "读者原话：周伯通不讨喜" in rendered
    assert "第二条依据" in rendered

    service.read_page_evidence_result = []
    result_no_evidence = tool.execute(
        {"page_id": "mem_book_001"}, _tool_context(book_id="book-A")
    )
    assert result_no_evidence["evidence"] == []
    rendered_no_evidence = _render_text(
        tool, {"page_id": "mem_book_001"}, result_no_evidence
    )
    assert "依据原话" not in rendered_no_evidence


# ---------------------------------------------------------------------------
# D. 复习 / 休眠 / 访问强化 / worker / HTTP
# ---------------------------------------------------------------------------


def test_page_strength_and_age_days_hand_calculated() -> None:
    """锚点：V3 §6.2（explicit 恒 1.0；importance/boost/半衰期 30 天指数衰减；last_accessed 回退 updated；now<base 按 0）。"""
    from bookfriend.novel_app.memory.review import page_age_days, page_strength

    base = 1_700_000_000_000
    day = _MS_PER_DAY

    explicit_page = _page(
        origin="explicit",
        importance=1,
        created_at_ms=base,
        updated_at_ms=base,
        last_accessed_at_ms=None,
    )
    assert page_strength(explicit_page, base + 1000 * day) == 1.0
    assert page_strength(explicit_page, base) == 1.0

    auto = _page(
        origin="auto",
        status="active",
        importance=3,
        access_count=0,
        updated_at_ms=base,
        last_accessed_at_ms=None,
    )
    assert page_strength(auto, base) == 1.0
    assert page_strength(auto, base + 30 * day) == 0.5
    assert page_strength(auto, base + 45 * day) == pytest.approx(
        0.3535533905932738, rel=1e-12
    )
    high = _page(
        origin="auto",
        importance=5,
        access_count=0,
        updated_at_ms=base,
        last_accessed_at_ms=None,
    )
    assert page_strength(high, base) == pytest.approx(5.0 / 3.0, rel=1e-12)
    low = _page(
        origin="auto",
        importance=1,
        access_count=0,
        updated_at_ms=base,
        last_accessed_at_ms=None,
    )
    assert page_strength(low, base) == pytest.approx(1.0 / 3.0, rel=1e-12)

    for access_count, expected in ((1, 1.25), (2, 1.5), (4, 2.0), (5, 2.0), (10, 2.0)):
        boosted = _page(
            origin="auto",
            importance=3,
            access_count=access_count,
            updated_at_ms=base,
            last_accessed_at_ms=None,
        )
        assert page_strength(boosted, base) == pytest.approx(expected, rel=1e-12)

    uses_last_accessed = _page(
        origin="auto",
        importance=3,
        access_count=0,
        updated_at_ms=base,
        last_accessed_at_ms=base + 70 * day,
    )
    assert page_strength(uses_last_accessed, base + 100 * day) == pytest.approx(
        0.5, rel=1e-12
    )
    assert page_age_days(uses_last_accessed, base + 100 * day) == pytest.approx(
        30.0, rel=1e-12
    )
    assert page_age_days(auto, base + 10 * day) == pytest.approx(10.0, rel=1e-12)
    future = _page(
        origin="auto",
        importance=3,
        updated_at_ms=base + 10 * day,
        last_accessed_at_ms=None,
    )
    assert page_age_days(future, base) == 0.0
    assert page_strength(future, base) == 1.0


def test_should_dormant_boundaries() -> None:
    """锚点：V3 §6.2（auto+active+age>=45 且 strength<0.30 才休眠；44.9 天否；explicit/dormant/retired 否；严格小于）。"""
    from bookfriend.novel_app.memory.review import page_strength, should_dormant

    base = 1_700_000_000_000
    day = _MS_PER_DAY

    def auto_page(**overrides):
        fields = dict(
            origin="auto",
            status="active",
            importance=2,
            access_count=0,
            updated_at_ms=base,
            last_accessed_at_ms=None,
        )
        fields.update(overrides)
        return _page(**fields)

    dormant_candidate = auto_page()
    now_45 = base + 45 * day
    assert page_strength(dormant_candidate, now_45) == pytest.approx(
        0.2357022603955158, rel=1e-12
    )
    assert page_strength(dormant_candidate, now_45) < 0.30
    assert should_dormant(dormant_candidate, now_45) is True

    # 44.9 天：strength 仍低于阈值，但 age_days < 45 不得休眠
    now_449 = base + 3_879_360_000
    assert page_strength(dormant_candidate, now_449) < 0.30
    assert should_dormant(dormant_candidate, now_449) is False

    # 45 天但 strength >= 0.30：importance=3 默认无访问 -> 0.3536
    strong_at_45 = auto_page(importance=3)
    assert page_strength(strong_at_45, now_45) == pytest.approx(0.3535533905932738)
    assert should_dormant(strong_at_45, now_45) is False

    # 严格阈值：importance=3 时 52 天强度 0.3009 >= 0.30 否；53 天 0.2947 < 0.30 是
    age_52 = base + 52 * day
    age_53 = base + 53 * day
    assert page_strength(strong_at_45, age_52) > 0.30
    assert should_dormant(strong_at_45, age_52) is False
    assert page_strength(strong_at_45, age_53) < 0.30
    assert should_dormant(strong_at_45, age_53) is True

    explicit = auto_page(origin="explicit", importance=1)
    assert should_dormant(explicit, base + 1000 * day) is False
    assert should_dormant(auto_page(status="dormant"), base + 1000 * day) is False
    assert should_dormant(auto_page(status="retired"), base + 1000 * day) is False


def test_review_engine_run_once_dormants_only_old_auto_pages_and_skips_explicit() -> None:
    """锚点：V3 §6.3（run_once 只休眠低强度 auto 页；explicit 跳过不写；ReviewReport 字段；revision action/actor/reason）。"""
    from bookfriend.novel_app.memory.review import MemoryReviewEngine, ReviewReport

    assert dataclasses.is_dataclass(ReviewReport)
    assert {field.name for field in dataclasses.fields(ReviewReport)} == {
        "evaluated",
        "dormant_ids",
        "skipped_explicit",
        "skipped_conflicts",
    }
    frozen_report = ReviewReport(
        evaluated=0, dormant_ids=(), skipped_explicit=0, skipped_conflicts=0
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        frozen_report.evaluated = 1  # type: ignore[misc]

    base = 1_700_000_000_000
    day = _MS_PER_DAY
    now_ms = base + 150 * day
    repo = _new_repo()
    old_auto = _create_page(repo, title="久未复习页", now_ms=base)
    fresh_auto = _create_page(
        repo, title="最近复习页", now_ms=base + 149 * day
    )
    explicit_page, created = repo.explicit_upsert(
        scope="user",
        book_id=None,
        target_page_id=None,
        title="显式约定",
        summary="摘要",
        body_markdown="正文",
        now_ms=base,
    )
    assert created is True

    engine = MemoryReviewEngine(repo, clock_ms=lambda: now_ms)
    report = engine.run_once()
    assert isinstance(report, ReviewReport)
    assert report.evaluated == 3
    assert report.dormant_ids == (old_auto.id,)
    assert report.skipped_explicit == 1
    assert report.skipped_conflicts == 0

    dormant_pages, dormant_total = repo.list_wiki_pages(
        scope=None, status="dormant", limit=10, offset=0
    )
    assert dormant_total == 1
    dormant = dormant_pages[0]
    assert dormant.id == old_auto.id
    assert dormant.status == "dormant"
    assert dormant.version == 2
    assert dormant.updated_at_ms == now_ms
    assert dormant.importance == 3
    assert dormant.access_count == 0
    assert dormant.last_accessed_at_ms is None

    revisions = repo.list_recent_revisions(page_id=old_auto.id, limit=10)
    assert len(revisions) == 2
    dormant_revisions = [rev for rev in revisions if rev.action == "dormant"]
    assert len(dormant_revisions) == 1
    revision = dormant_revisions[0]
    assert revision.version == 2
    assert revision.actor == "system_review"
    assert revision.created_at_ms == now_ms
    assert revision.reason == "长期未复习自动休眠（重要度 3，强度 0.03）"
    assert revision.snapshot_title == "久未复习页"
    assert revision.snapshot_summary == "摘要"
    assert revision.snapshot_body == "正文"

    fresh_stored = repo.get_page(fresh_auto.id, current_book_id="book-A")
    assert fresh_stored.status == "active"
    assert fresh_stored.version == 1
    assert fresh_stored.updated_at_ms == base + 149 * day
    assert repo.list_recent_revisions(page_id=fresh_auto.id, limit=10)[0].action == "create"

    explicit_stored = repo.get_page(explicit_page.id, current_book_id=None)
    assert explicit_stored.status == "active"
    assert explicit_stored.version == 1
    assert explicit_stored.updated_at_ms == base
    explicit_revisions = repo.list_recent_revisions(page_id=explicit_page.id, limit=10)
    assert len(explicit_revisions) == 1
    assert explicit_revisions[0].action == "create"


def test_review_engine_skips_conflicts_and_propagates_other_errors() -> None:
    """锚点：V3 §6.3（版本冲突记 skipped_conflicts 继续其余页；其他异常上抛不吞；扫描参数 max_pages/active）。"""
    from bookfriend.novel_app.memory.repo import MemoryRepoConflictError
    from bookfriend.novel_app.memory.review import MemoryReviewEngine

    base = 1_700_000_000_000
    now_ms = base + 100 * _MS_PER_DAY
    old_pages = [
        _page(
            page_id="auto-conflict",
            title="冲突页",
            importance=1,
            updated_at_ms=base,
            last_accessed_at_ms=None,
        ),
        _page(
            page_id="auto-ok",
            title="正常页",
            importance=1,
            updated_at_ms=base,
            last_accessed_at_ms=None,
        ),
    ]

    class _FakeReviewRepo:
        def __init__(self, pages, *, conflict_ids=(), error_ids=()):
            self.pages = list(pages)
            self.conflict_ids = set(conflict_ids)
            self.error_ids = set(error_ids)
            self.list_args: tuple[Any, Any, Any, Any] | None = None
            self.mark_calls: list[dict[str, Any]] = []

        def list_wiki_pages(self, *, scope, status, limit, offset):
            self.list_args = (scope, status, limit, offset)
            return list(self.pages), len(self.pages)

        def mark_page_dormant(self, *, page_id, expected_version, now_ms, reason):
            self.mark_calls.append(
                {
                    "page_id": page_id,
                    "expected_version": expected_version,
                    "now_ms": now_ms,
                    "reason": reason,
                }
            )
            if page_id in self.error_ids:
                raise RuntimeError("review boom")
            if page_id in self.conflict_ids:
                raise MemoryRepoConflictError("版本冲突")
            for page in self.pages:
                if page.id == page_id:
                    return dataclasses.replace(
                        page, status="dormant", version=page.version + 1, updated_at_ms=now_ms
                    )
            raise AssertionError("unknown page")

    conflict_repo = _FakeReviewRepo(old_pages, conflict_ids={"auto-conflict"})
    report = MemoryReviewEngine(conflict_repo, clock_ms=lambda: now_ms).run_once()
    assert conflict_repo.list_args == (None, "active", 200, 0)
    assert report.evaluated == 2
    assert report.dormant_ids == ("auto-ok",)
    assert report.skipped_explicit == 0
    assert report.skipped_conflicts == 1
    assert [call["page_id"] for call in conflict_repo.mark_calls] == [
        "auto-conflict",
        "auto-ok",
    ]
    assert all(call["now_ms"] == now_ms for call in conflict_repo.mark_calls)
    assert conflict_repo.mark_calls[0]["expected_version"] == 1

    error_repo = _FakeReviewRepo(old_pages, error_ids={"auto-conflict"})
    with pytest.raises(RuntimeError):
        MemoryReviewEngine(error_repo, clock_ms=lambda: now_ms).run_once()
    assert [call["page_id"] for call in error_repo.mark_calls] == ["auto-conflict"]


def test_mark_page_dormant_requires_current_version_active_and_protects_explicit() -> None:
    """锚点：V3 §3.2 6（不存在/非 active/版本不符抛 MemoryRepoConflictError；explicit 抛 MemoryRepoProtectedError；更新页+revision）。"""
    from bookfriend.novel_app.memory.repo import (
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
        MemoryRepoProtectedError,
        WikiPage,
    )

    repo = _new_repo()
    auto = _create_page(repo, title="自动页", summary="摘要", body="正文", now_ms=1000)
    with pytest.raises(MemoryRepoConflictError):
        repo.mark_page_dormant(
            page_id="missing", expected_version=1, now_ms=2000, reason="r"
        )
    with pytest.raises(MemoryRepoConflictError):
        repo.mark_page_dormant(
            page_id=auto.id, expected_version=0, now_ms=2000, reason="r"
        )
    unchanged = repo.get_page(auto.id, current_book_id="book-A")
    assert unchanged.status == "active"
    assert unchanged.version == 1
    assert unchanged.updated_at_ms == 1000

    updated = repo.mark_page_dormant(
        page_id=auto.id,
        expected_version=1,
        now_ms=2000,
        reason="原因文本",
    )
    assert isinstance(updated, WikiPage)
    assert updated.id == auto.id
    assert updated.status == "dormant"
    assert updated.version == 2
    assert updated.updated_at_ms == 2000
    assert updated.importance == 3
    assert updated.access_count == 0
    assert updated.last_accessed_at_ms is None
    revisions = repo.list_recent_revisions(page_id=auto.id, limit=10)
    dormant_revs = [rev for rev in revisions if rev.action == "dormant"]
    assert len(dormant_revs) == 1
    revision = dormant_revs[0]
    assert revision.version == 2
    assert revision.actor == "system_review"
    assert revision.reason == "原因文本"
    assert revision.created_at_ms == 2000
    assert revision.snapshot_title == "自动页"
    assert revision.snapshot_summary == "摘要"
    assert revision.snapshot_body == "正文"

    with pytest.raises(MemoryRepoConflictError):
        repo.mark_page_dormant(
            page_id=auto.id, expected_version=2, now_ms=3000, reason="again"
        )

    retired = _create_page(repo, title="将废止", now_ms=3000)
    _apply(
        repo,
        [
            _op(
                "retire",
                scope="book",
                book_id="book-A",
                target_page_id=retired.id,
                reason="废止",
            )
        ],
        expected_versions={retired.id: 1},
        now_ms=3500,
    )
    with pytest.raises(MemoryRepoConflictError):
        repo.mark_page_dormant(
            page_id=retired.id, expected_version=2, now_ms=4000, reason="r"
        )

    explicit_page, created = repo.explicit_upsert(
        scope="user",
        book_id=None,
        target_page_id=None,
        title="显式页",
        summary="摘要",
        body_markdown="正文",
        now_ms=4000,
    )
    assert created is True
    with pytest.raises(MemoryRepoProtectedError):
        repo.mark_page_dormant(
            page_id=explicit_page.id,
            expected_version=1,
            now_ms=5000,
            reason="试图休眠显式页",
        )
    stored_explicit = repo.get_page(explicit_page.id, current_book_id=None)
    assert stored_explicit.status == "active"
    assert stored_explicit.version == 1
    assert stored_explicit.updated_at_ms == 4000
    with pytest.raises(MemoryPageNotFoundError):
        repo.get_page("missing", current_book_id="book-A")


def test_revive_page_dormant_revives_active_idempotent_and_errors() -> None:
    """锚点：V3 §3.2 7（dormant→active version/access/last_accessed+1、revision revive actor system_review reason 固定；active 幂等；不存在/retired 异常）。"""
    from bookfriend.novel_app.memory.repo import (
        MemoryPageNotFoundError,
        MemoryRepoConflictError,
    )

    repo = _new_repo()
    auto = _create_page(
        repo, title="休眠唤醒页", summary="摘要", body="正文", now_ms=1000
    )
    dormant = repo.mark_page_dormant(
        page_id=auto.id, expected_version=1, now_ms=2000, reason="休眠"
    )
    assert dormant.status == "dormant"
    assert dormant.version == 2

    revived = repo.revive_page(page_id=auto.id, now_ms=3000)
    assert revived.id == auto.id
    assert revived.status == "active"
    assert revived.version == 3
    assert revived.access_count == 1
    assert revived.last_accessed_at_ms == 3000
    assert revived.updated_at_ms == 3000
    assert revived.importance == 3
    assert revived.title == "休眠唤醒页"
    assert revived.summary == "摘要"
    assert revived.body_markdown == "正文"
    revisions = repo.list_recent_revisions(page_id=auto.id, limit=10)
    revive_revs = [rev for rev in revisions if rev.action == "revive"]
    assert len(revive_revs) == 1
    revision = revive_revs[0]
    assert revision.version == 3
    assert revision.actor == "system_review"
    assert revision.reason == "检索命中自动唤醒"
    assert revision.created_at_ms == 3000
    assert revision.snapshot_title == "休眠唤醒页"
    assert revision.snapshot_summary == "摘要"
    assert revision.snapshot_body == "正文"

    again = repo.revive_page(page_id=auto.id, now_ms=4000)
    assert again.status == "active"
    assert again.version == 3
    assert again.access_count == 1
    assert again.last_accessed_at_ms == 3000
    assert again.updated_at_ms == 3000
    revisions_after = repo.list_recent_revisions(page_id=auto.id, limit=10)
    assert len(revisions_after) == len(revisions)
    assert len([rev for rev in revisions_after if rev.action == "revive"]) == 1

    with pytest.raises(MemoryPageNotFoundError):
        repo.revive_page(page_id="missing", now_ms=5000)

    retired = _create_page(repo, title="已废止页", now_ms=1000)
    _apply(
        repo,
        [
            _op(
                "retire",
                scope="book",
                book_id="book-A",
                target_page_id=retired.id,
                reason="废止",
            )
        ],
        expected_versions={retired.id: 1},
        now_ms=2000,
    )
    with pytest.raises(MemoryRepoConflictError):
        repo.revive_page(page_id=retired.id, now_ms=5000)


def test_touch_page_access_only_active_and_leaves_version_updated_revisions() -> None:
    """锚点：V3 §3.2 5（仅存在且 active 原子 access_count+1、last_accessed=now，不改 version/updated_at/不写 revision；dormant/retired/不存在返回 False 不改）。"""
    repo = _new_repo()
    auto = _create_page(repo, title="活跃触摸页", now_ms=1000)
    assert auto.access_count == 0
    assert auto.last_accessed_at_ms is None
    revisions_before = repo.list_recent_revisions(page_id=auto.id, limit=10)
    assert len(revisions_before) == 1

    assert repo.touch_page_access(page_id=auto.id, now_ms=5000) is True
    touched = repo.get_page(auto.id, current_book_id="book-A")
    assert touched.access_count == 1
    assert touched.last_accessed_at_ms == 5000
    assert touched.version == 1
    assert touched.updated_at_ms == 1000
    assert touched.importance == 3

    assert repo.touch_page_access(page_id=auto.id, now_ms=6000) is True
    touched_again = repo.get_page(auto.id, current_book_id="book-A")
    assert touched_again.access_count == 2
    assert touched_again.last_accessed_at_ms == 6000
    assert touched_again.version == 1
    assert touched_again.updated_at_ms == 1000
    assert repo.list_recent_revisions(page_id=auto.id, limit=10) == revisions_before

    dormant_page = _create_page(repo, title="休眠触摸页", now_ms=1000)
    repo.mark_page_dormant(
        page_id=dormant_page.id,
        expected_version=1,
        now_ms=2000,
        reason="休眠",
    )
    assert repo.touch_page_access(page_id=dormant_page.id, now_ms=7000) is False
    dormant_pages, _ = repo.list_wiki_pages(
        scope=None, status="dormant", limit=10, offset=0
    )
    dormant_stored = [p for p in dormant_pages if p.id == dormant_page.id][0]
    assert dormant_stored.access_count == 0
    assert dormant_stored.last_accessed_at_ms is None
    assert dormant_stored.version == 2
    assert dormant_stored.updated_at_ms == 2000

    retired_page = _create_page(repo, title="废止触摸页", now_ms=1000)
    _apply(
        repo,
        [
            _op(
                "retire",
                scope="book",
                book_id="book-A",
                target_page_id=retired_page.id,
                reason="废止",
            )
        ],
        expected_versions={retired_page.id: 1},
        now_ms=2000,
    )
    assert repo.touch_page_access(page_id=retired_page.id, now_ms=8000) is False
    retired_pages, _ = repo.list_wiki_pages(
        scope=None, status="retired", limit=10, offset=0
    )
    retired_stored = [p for p in retired_pages if p.id == retired_page.id][0]
    assert retired_stored.access_count == 0
    assert retired_stored.last_accessed_at_ms is None
    assert retired_stored.version == 2
    assert retired_stored.updated_at_ms == 2000

    assert repo.touch_page_access(page_id="missing", now_ms=9000) is False


def test_facade_read_page_touches_access_and_propagates_get_touch_errors() -> None:
    """锚点：V3 §6.4（read_page 成功后 touch_page_access(now_ms)；get_page 失败不 touch；touch 错误显式上抛）。"""
    from bookfriend.novel_app.memory.repo import (
        MemoryPageNotFoundError,
        MemoryServiceError,
    )

    repo = _new_repo()
    auto = _create_page(repo, title="读取强化页", now_ms=1000)
    facade = _make_facade(repo, clock_ms=lambda: 5000)
    page = facade.read_page(auto.id, current_book_id="book-A")
    assert page.id == auto.id
    stored = repo.get_page(auto.id, current_book_id="book-A")
    assert stored.access_count == 1
    assert stored.last_accessed_at_ms == 5000
    assert stored.version == 1
    assert stored.updated_at_ms == 1000

    class _ReadPageFakeRepo:
        def __init__(self, *, page=None, get_error=None, touch_error=None):
            self.page = page
            self.get_error = get_error
            self.touch_error = touch_error
            self.get_calls: list[tuple[str, str | None]] = []
            self.touch_calls: list[tuple[str, int]] = []

        def get_page(self, page_id: str, *, current_book_id: str | None):
            self.get_calls.append((page_id, current_book_id))
            if self.get_error is not None:
                raise self.get_error
            return self.page

        def touch_page_access(self, *, page_id: str, now_ms: int) -> bool:
            self.touch_calls.append((page_id, now_ms))
            if self.touch_error is not None:
                raise self.touch_error
            return True

    page_literal = _page("p-read", title="读取页")
    failing_get = _ReadPageFakeRepo(
        page=page_literal, get_error=MemoryPageNotFoundError("不存在")
    )
    with pytest.raises(MemoryPageNotFoundError):
        _make_facade(failing_get, clock_ms=lambda: 5000).read_page(
            "p-read", current_book_id="book-A"
        )
    assert failing_get.touch_calls == []

    failing_touch = _ReadPageFakeRepo(
        page=page_literal, touch_error=MemoryServiceError("写入访问统计失败")
    )
    with pytest.raises(MemoryServiceError):
        _make_facade(failing_touch, clock_ms=lambda: 5000).read_page(
            "p-read", current_book_id="book-A"
        )
    assert failing_touch.get_calls == [("p-read", "book-A")]
    assert failing_touch.touch_calls == [("p-read", 5000)]


def test_facade_search_wiki_revives_dormant_touches_active_and_requires_engine() -> None:
    """锚点：V3 §5.3/§6.4（search_wiki 对 dormant hit revive、active hit touch，now_ms 来自 clock_ms；存储错误上抛；engine None 抛 MemoryConfigError）。"""
    from bookfriend.novel_app.memory.repo import MemoryConfigError, MemoryServiceError
    from bookfriend.novel_app.memory.wiki_search import WikiSearchOutcome

    class _RecordingWikiEngine:
        def __init__(self, outcome):
            self.outcome = outcome
            self.calls: list[dict[str, Any]] = []

        def search(self, *, query, current_book_id, scope="context", limit=5):
            self.calls.append(
                {
                    "query": query,
                    "current_book_id": current_book_id,
                    "scope": scope,
                    "limit": limit,
                }
            )
            return self.outcome

    repo = _new_repo()
    active = _create_page(repo, title="活跃命中页", now_ms=1000)
    dormant = _create_page(repo, title="休眠命中页", now_ms=1000)
    repo.mark_page_dormant(
        page_id=dormant.id, expected_version=1, now_ms=2000, reason="休眠"
    )
    hits = [
        _wiki_hit(page_id=dormant.id, title="休眠命中页"),
        _wiki_hit(page_id=active.id, title="活跃命中页"),
    ]
    outcome = WikiSearchOutcome(hits=hits, vector_hits=2, bm25_hits=1)
    engine = _RecordingWikiEngine(outcome)
    facade = _make_facade(repo, wiki_search_engine=engine, clock_ms=lambda: 5000)

    result = facade.search_wiki(
        query="周伯通", current_book_id="book-A", scope="context", limit=5
    )
    assert engine.calls == [
        {
            "query": "周伯通",
            "current_book_id": "book-A",
            "scope": "context",
            "limit": 5,
        }
    ]
    assert result.hits == hits
    assert result.vector_hits == 2
    assert result.bm25_hits == 1

    revived = repo.get_page(dormant.id, current_book_id="book-A")
    assert revived.status == "active"
    assert revived.version == 3
    assert revived.access_count == 1
    assert revived.last_accessed_at_ms == 5000
    assert revived.updated_at_ms == 5000
    revive_revisions = [
        rev
        for rev in repo.list_recent_revisions(page_id=dormant.id, limit=10)
        if rev.action == "revive"
    ]
    assert len(revive_revisions) == 1
    assert revive_revisions[0].actor == "system_review"

    touched = repo.get_page(active.id, current_book_id="book-A")
    assert touched.access_count == 1
    assert touched.last_accessed_at_ms == 5000
    assert touched.version == 1
    assert touched.updated_at_ms == 1000

    class _FailingTouchRepo(type(repo)):
        def touch_page_access(self, *, page_id: str, now_ms: int) -> bool:
            raise MemoryServiceError("模拟访问更新失败")

    class _FailingReviveRepo(type(repo)):
        def revive_page(self, *, page_id: str, now_ms: int):
            raise MemoryServiceError("模拟唤醒失败")

    failing_touch_repo = _FailingTouchRepo()
    _create_page(failing_touch_repo, title="活跃失败页", now_ms=1000)
    active_id = failing_touch_repo.list_wiki_pages_for_scope(
        current_book_id="book-A", scope="context", include_dormant=False
    )[0].id
    touch_outcome = WikiSearchOutcome(
        hits=[_wiki_hit(page_id=active_id)], vector_hits=1, bm25_hits=0
    )
    with pytest.raises(MemoryServiceError):
        _make_facade(
            failing_touch_repo,
            wiki_search_engine=_RecordingWikiEngine(touch_outcome),
            clock_ms=lambda: 5000,
        ).search_wiki(query="周伯通", current_book_id="book-A")

    failing_revive_repo = _FailingReviveRepo()
    dormant_page = _create_page(failing_revive_repo, title="休眠失败页", now_ms=1000)
    failing_revive_repo.mark_page_dormant(
        page_id=dormant_page.id, expected_version=1, now_ms=2000, reason="休眠"
    )
    revive_outcome = WikiSearchOutcome(
        hits=[_wiki_hit(page_id=dormant_page.id)], vector_hits=1, bm25_hits=0
    )
    with pytest.raises(MemoryServiceError):
        _make_facade(
            failing_revive_repo,
            wiki_search_engine=_RecordingWikiEngine(revive_outcome),
            clock_ms=lambda: 5000,
        ).search_wiki(query="周伯通", current_book_id="book-A")

    no_engine = _make_facade(repo, wiki_search_engine=None, clock_ms=lambda: 5000)
    with pytest.raises(MemoryConfigError):
        no_engine.search_wiki(query="周伯通", current_book_id="book-A")


def test_facade_trigger_review_calls_review_engine_and_requires_engine() -> None:
    """锚点：V3 §6.4（facade trigger_review 调用 review_engine.run_once；review_engine None 抛 MemoryConfigError）。"""
    from bookfriend.novel_app.memory.repo import MemoryConfigError
    from bookfriend.novel_app.memory.review import ReviewReport

    class _FakeReviewEngine:
        def __init__(self):
            self.calls = 0

        def run_once(self):
            self.calls += 1
            return ReviewReport(
                evaluated=3,
                dormant_ids=("p-1",),
                skipped_explicit=1,
                skipped_conflicts=0,
            )

    repo = _new_repo()
    engine = _FakeReviewEngine()
    facade = _make_facade(repo, review_engine=engine, clock_ms=lambda: 5000)
    facade.trigger_review()
    assert engine.calls == 1

    no_engine = _make_facade(repo, review_engine=None, clock_ms=lambda: 5000)
    with pytest.raises(MemoryConfigError):
        no_engine.trigger_review()


class _WorkerProjector:
    def __init__(self) -> None:
        self.calls = 0

    def reconcile_all(self) -> int:
        self.calls += 1
        return 0


class _WorkerExtractor:
    cooldown_store = None

    def run_once(self, *, manual: bool = False):
        from bookfriend.novel_app.memory.extractor import ExtractRunReport

        del manual
        return ExtractRunReport(status="no_work")


class _FakeReviewEngineForWorker:
    def __init__(self, *, error: BaseException | None = None) -> None:
        self.error = error
        self.calls = 0
        self.event = threading.Event()

    def run_once(self):
        from bookfriend.novel_app.memory.review import ReviewReport

        self.calls += 1
        self.event.set()
        if self.error is not None:
            raise self.error
        return ReviewReport(
            evaluated=0,
            dormant_ids=(),
            skipped_explicit=0,
            skipped_conflicts=0,
        )


def _make_worker(*, review_engine=None, clock_ms=None):
    from bookfriend.novel_app.memory.worker import MemoryWorker

    return MemoryWorker(
        _WorkerProjector(),
        _WorkerExtractor(),
        _new_repo(),
        None,
        settings=_enabled_settings(),
        clock_ms=clock_ms if clock_ms is not None else (lambda: 1_700_000_000_000),
        review_engine=review_engine,
    )


def test_worker_review_engine_runs_once_on_start_and_not_before_interval() -> None:
    """锚点：V3 §6.4（worker 首次 start 后立即调用 review_engine.run_once 一次；非 due 不重复调用；线程存活）。"""
    review_engine = _FakeReviewEngineForWorker()
    worker = _make_worker(
        review_engine=review_engine, clock_ms=lambda: 1_700_000_000_000
    )
    try:
        worker.start()
        assert review_engine.event.wait(2.0) is True
        time.sleep(0.2)
        assert review_engine.calls == 1
        snapshot = worker.status_snapshot()
        assert snapshot["alive"] is True
        assert snapshot["lastWorkerError"] is None
    finally:
        worker.close(timeout_s=2.0)
    assert _wait_until(
        lambda: worker.status_snapshot()["alive"] is False, timeout_s=2.0
    )


def test_worker_review_engine_exception_records_last_worker_error_and_thread_survives() -> None:
    """锚点：V3 §6.4（review_engine 异常写 lastWorkerError 且线程不崩，之后仍 alive）。"""
    review_engine = _FakeReviewEngineForWorker(error=RuntimeError("review boom"))
    worker = _make_worker(
        review_engine=review_engine, clock_ms=lambda: 1_700_000_000_000
    )
    try:
        worker.start()
        assert review_engine.event.wait(2.0) is True
        assert _wait_until(
            lambda: worker.status_snapshot()["lastWorkerError"] is not None,
            timeout_s=2.0,
        )
        snapshot = worker.status_snapshot()
        assert isinstance(snapshot["lastWorkerError"], str)
        assert snapshot["lastWorkerError"].strip() != ""
        assert snapshot["alive"] is True
    finally:
        worker.close(timeout_s=2.0)
    assert _wait_until(
        lambda: worker.status_snapshot()["alive"] is False, timeout_s=2.0
    )


class _DualReviewReport(dict):
    """同时支持 HTTP 映射（ReviewReport 属性）与直接 dict 透传两种契约解读的测试替身。"""

    def __init__(
        self,
        *,
        evaluated: int,
        dormant_ids: tuple[str, ...],
        skipped_explicit: int,
        skipped_conflicts: int,
    ) -> None:
        super().__init__(
            {
                "evaluated": evaluated,
                "dormantCount": len(dormant_ids),
                "dormantPageIds": list(dormant_ids),
                "skippedExplicit": skipped_explicit,
                "skippedConflicts": skipped_conflicts,
            }
        )

    @property
    def evaluated(self) -> int:
        return self["evaluated"]

    @property
    def dormant_ids(self) -> tuple[str, ...]:
        return tuple(self["dormantPageIds"])

    @property
    def skipped_explicit(self) -> int:
        return self["skippedExplicit"]

    @property
    def skipped_conflicts(self) -> int:
        return self["skippedConflicts"]


def test_http_post_review_returns_report_and_503_when_unavailable() -> None:
    """锚点：V3 §6.5（POST /api/memory/review 200 固定 5 键报告；disabled/service None 503 MEMORY_UNAVAILABLE）。"""
    from bookfriend.novel_app.memory.http import create_memory_router

    service = _FakeWikiService()
    service.trigger_review_result = _DualReviewReport(
        evaluated=7,
        dormant_ids=("mem_page_a", "mem_page_b"),
        skipped_explicit=2,
        skipped_conflicts=1,
    )
    expected = {
        "evaluated": 7,
        "dormantCount": 2,
        "dormantPageIds": ["mem_page_a", "mem_page_b"],
        "skippedExplicit": 2,
        "skippedConflicts": 1,
    }
    with _client_for_router(create_memory_router(_make_box(service))) as client:
        response = client.post("/api/memory/review")
        assert response.status_code == 200
        assert response.json() == expected
    assert service.trigger_review_calls == 1

    disabled_service = _FakeWikiService()
    with _client_for_router(
        create_memory_router(_make_box(disabled_service, enabled=False))
    ) as client:
        _assert_error_envelope(
            client.post("/api/memory/review"),
            status=503,
            code="MEMORY_UNAVAILABLE",
            retryable=True,
        )
    assert disabled_service.trigger_review_calls == 0

    with _client_for_router(create_memory_router(_make_box(None))) as client:
        _assert_error_envelope(
            client.post("/api/memory/review"),
            status=503,
            code="MEMORY_UNAVAILABLE",
            retryable=True,
        )

    failing_service = _FakeWikiService()
    failing_service.trigger_review_error = RuntimeError("模拟复习失败")
    with _client_for_router(create_memory_router(_make_box(failing_service))) as client:
        _assert_error_envelope(
            client.post("/api/memory/review"),
            status=503,
            code="MEMORY_UNAVAILABLE",
            retryable=True,
        )
    assert failing_service.trigger_review_calls == 1


def test_http_pages_accepts_dormant_status_and_passes_to_service() -> None:
    """锚点：V3 §6.5（GET /api/memory/pages status 过滤允许 active|dormant|retired，dormant 透传）。"""
    from bookfriend.novel_app.memory.http import create_memory_router

    service = _FakeWikiService()
    payload = {
        "pages": [
            {
                "id": "mem_dormant_001",
                "scope": "book",
                "bookId": "book-A",
                "title": "休眠页",
                "summary": "摘要",
                "origin": "auto",
                "status": "dormant",
                "version": 2,
                "createdAtMs": 1700000000000,
                "updatedAtMs": 1700000005000,
                "importance": 3,
                "accessCount": 0,
                "lastAccessedAtMs": None,
                "strength": 0.0313,
            }
        ],
        "total": 1,
        "limit": 50,
        "offset": 0,
    }
    service.pages_payload_result = payload
    with _client_for_router(create_memory_router(_make_box(service))) as client:
        response = client.get("/api/memory/pages?status=dormant")
        assert response.status_code == 200
        assert response.json() == payload
    assert service.pages_payload_calls == [
        {"scope": None, "status": "dormant", "limit": 50, "offset": 0}
    ]


def test_http_page_detail_passes_v3_fields_evidence_and_revision_snapshots() -> None:
    """锚点：V3 §6.5（GET /api/memory/pages/{id} 透传新增字段、evidence 与 revisions 快照字段）。"""
    from bookfriend.novel_app.memory.http import create_memory_router

    payload = {
        "id": "mem_001",
        "scope": "book",
        "bookId": "book-A",
        "title": "周伯通态度",
        "summary": "摘要",
        "bodyMarkdown": "正文",
        "origin": "auto",
        "status": "active",
        "version": 2,
        "createdAtMs": 1700000000000,
        "updatedAtMs": 1700000005000,
        "importance": 4,
        "accessCount": 1,
        "lastAccessedAtMs": 1700000006000,
        "strength": 0.8123,
        "revisions": [
            {
                "version": 2,
                "action": "update",
                "actor": "b_auto",
                "createdAtMs": 1700000005000,
                "reason": "",
                "snapshotTitle": "周伯通态度",
                "snapshotSummary": "摘要",
                "snapshotBody": "正文",
            }
        ],
        "evidence": [
            {
                "version": 2,
                "messageId": 101,
                "quote": "读者原话",
                "createdAtMs": 1700000005000,
            }
        ],
    }
    service = _FakeWikiService()
    service.page_payload_result = payload
    with _client_for_router(create_memory_router(_make_box(service))) as client:
        response = client.get("/api/memory/pages/mem_001")
        assert response.status_code == 200
        assert response.json() == payload
    assert service.page_payload_calls == ["mem_001"]


def test_facade_pages_payload_and_page_payload_include_v3_fields_evidence_and_snapshots() -> None:
    """锚点：V3 §6.5（pages/page_payload 新字段 importance/accessCount/lastAccessedAtMs/strength；页详情 evidence 与修订快照）。"""
    now_ms = int(time.time() * 1000)
    repo = _new_repo()
    batch = _insert_rows(
        repo,
        [
            _row("s1", 0, 1, "user", "user", "第一版原话", book_id="book-A"),
            _row("s1", 1, 1, "assistant", "reply", "第二版原话", book_id="book-A"),
        ],
    )
    first_id, second_id = [message.id for message in batch]
    auto_page = _apply(
        repo,
        [
            _op(
                "create",
                scope="book",
                book_id="book-A",
                title="初版标题",
                summary="初版摘要",
                body_markdown="初版正文",
                evidence_message_ids=[first_id],
                importance=4,
            )
        ],
        now_ms=now_ms,
    )[0]
    updated = _apply(
        repo,
        [
            _op(
                "update",
                scope="book",
                book_id="book-A",
                target_page_id=auto_page.id,
                title="新版标题",
                summary="新版摘要",
                body_markdown="新版正文",
                evidence_message_ids=[second_id],
            )
        ],
        expected_versions={auto_page.id: 1},
        now_ms=now_ms + 5,
    )[0]
    assert updated.version == 2
    explicit_page, created = repo.explicit_upsert(
        scope="user",
        book_id=None,
        target_page_id=None,
        title="显式约定",
        summary="显式摘要",
        body_markdown="显式正文",
        now_ms=now_ms + 10,
    )
    assert created is True

    facade = _make_facade(repo, clock_ms=lambda: now_ms + 10)
    pages_payload = facade.pages_payload(
        scope=None, status=None, limit=50, offset=0
    )
    assert set(pages_payload.keys()) == {"pages", "total", "limit", "offset"}
    assert pages_payload["total"] == 2
    assert pages_payload["limit"] == 50
    assert pages_payload["offset"] == 0
    by_id = {page["id"]: page for page in pages_payload["pages"]}
    assert set(by_id) == {auto_page.id, explicit_page.id}
    summary_keys = {
        "id",
        "scope",
        "bookId",
        "title",
        "summary",
        "origin",
        "status",
        "version",
        "createdAtMs",
        "updatedAtMs",
        "importance",
        "accessCount",
        "lastAccessedAtMs",
        "strength",
    }
    auto_summary = by_id[auto_page.id]
    assert set(auto_summary) == summary_keys
    assert auto_summary["title"] == "新版标题"
    assert auto_summary["version"] == 2
    assert auto_summary["importance"] == 4
    assert auto_summary["accessCount"] == 0
    assert auto_summary["lastAccessedAtMs"] is None
    assert isinstance(auto_summary["strength"], float)
    assert auto_summary["strength"] == 1.3333
    explicit_summary = by_id[explicit_page.id]
    assert set(explicit_summary) == summary_keys
    assert explicit_summary["origin"] == "explicit"
    assert explicit_summary["importance"] == 3
    assert explicit_summary["strength"] == 1.0

    detail = facade.page_payload(auto_page.id)
    detail_keys = summary_keys | {"bodyMarkdown", "revisions", "evidence"}
    assert set(detail) == detail_keys
    assert detail["title"] == "新版标题"
    assert detail["summary"] == "新版摘要"
    assert detail["bodyMarkdown"] == "新版正文"
    assert detail["version"] == 2
    assert detail["importance"] == 4
    assert detail["accessCount"] == 0
    assert detail["lastAccessedAtMs"] is None
    assert detail["strength"] == 1.3333
    assert detail["evidence"] == [
        {
            "version": 2,
            "messageId": second_id,
            "quote": "第二版原话",
            "createdAtMs": now_ms + 5,
        },
        {
            "version": 1,
            "messageId": first_id,
            "quote": "第一版原话",
            "createdAtMs": now_ms,
        },
    ]
    assert len(detail["revisions"]) == 2
    revisions_by_version = {
        revision["version"]: revision for revision in detail["revisions"]
    }
    assert set(revisions_by_version) == {1, 2}
    revision_keys = {"version", "action", "actor", "createdAtMs", "reason", "snapshotTitle", "snapshotSummary", "snapshotBody"}
    assert set(revisions_by_version[1]) == revision_keys
    assert revisions_by_version[1]["action"] == "create"
    assert revisions_by_version[1]["actor"] == "b_auto"
    assert revisions_by_version[1]["createdAtMs"] == now_ms
    assert revisions_by_version[1]["snapshotTitle"] == "初版标题"
    assert revisions_by_version[1]["snapshotSummary"] == "初版摘要"
    assert revisions_by_version[1]["snapshotBody"] == "初版正文"
    assert set(revisions_by_version[2]) == revision_keys
    assert revisions_by_version[2]["action"] == "update"
    assert revisions_by_version[2]["actor"] == "b_auto"
    assert revisions_by_version[2]["createdAtMs"] == now_ms + 5
    assert revisions_by_version[2]["snapshotTitle"] == "新版标题"
    assert revisions_by_version[2]["snapshotSummary"] == "新版摘要"
    assert revisions_by_version[2]["snapshotBody"] == "新版正文"
