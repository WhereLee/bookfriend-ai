"""先红独立验收契约：记忆系统 P1.3（B 提示词、严格校验器、抽取器、后台 worker）。

契约锚点（docs/memory-coding-spec.md）：
- §8.1 B_MEMORY_SYSTEM_PROMPT 与 render_batch_user_prompt 批次模板结构
- §8.2 validate_batch_output 严格纯函数校验（全有或全无、bool 不得冒充 int、explicit 保护、重复目标拒绝）
- §8.3 MemoryExtractor 组批隔离、重试反馈、2 次失败写冷却（不翻 0→1）、manual 忽略冷却并成功清冷却
- §8.4 MemoryWorker 幂等启动守护线程、手动抽取循环、向量补齐、周期对账、status_snapshot 固定键、close
- §13.2 验收锚点：校验器 ≥12 独立用例、不同 book_id 绝不混批、未达阈值非 manual 不调用、重试反馈、
  2 次失败写冷却且消息仍为 0
- docs/memory-coding-spec.md §8.1 B_MEMORY_SYSTEM_PROMPT 与批次模板

先红约束：不在模块顶层 import `bookfriend.novel_app.memory.*`，全部延迟到测试函数/helper 内部，
保证 pytest 能收集全部用例并逐个 failed（不是 collection error）。
"""

from __future__ import annotations

import json
import threading
import time

import pytest

FIXED_TAIL_LINE = (
    "以上是本批全部输入。请严格按照 system 中的规则输出一个 JSON 对象"
    "（schema_version=1，含 operations、profile_updates、memory_points、prompt_feedback）；"
    "本批没有值得长期保留的读者信息时，输出空的 operations、profile_updates 与 memory_points，"
    "并把 prompt_feedback.should_update 设为 false（reason 仍必须说明本批为什么不需要改）。"
)

TRUNCATION_SUFFIX = "……（本条过长，仅展示前段）"


# ---------------------------------------------------------------------------
# 通用 helper（生产模块 import 全部延迟到 helper 内部）
# ---------------------------------------------------------------------------


def _make_settings(*, turn_threshold: int = 2):
    from bookfriend.novel_app.memory.config import MemorySettings

    return MemorySettings.from_mapping(
        {
            "BOOKFRIEND_MEMORY_ENABLED": "true",
            "BOOKFRIEND_MEMORY_DB_PATH": "/tmp/test-memory.sqlite3",
            "BOOKFRIEND_MEMORY_TURN_THRESHOLD": str(turn_threshold),
        }
    )


def _new_repo():
    from support.memory_inmemory import InMemoryMemoryRepo

    return InMemoryMemoryRepo()


def _wiki_page(
    page_id: str,
    *,
    scope: str = "book",
    book_id: str | None = "book-A",
    title: str = "页标题",
    summary: str = "页摘要",
    body: str = "页正文",
    origin: str = "auto",
    status: str = "active",
    version: int = 1,
    created_at_ms: int = 1_700_000_000_000,
    updated_at_ms: int = 1_700_000_001_000,
):
    from bookfriend.novel_app.memory.repo import WikiPage

    return WikiPage(
        id=page_id,
        scope=scope,
        book_id=book_id,
        title=title,
        summary=summary,
        body_markdown=body,
        origin=origin,
        status=status,
        version=version,
        created_at_ms=created_at_ms,
        updated_at_ms=updated_at_ms,
    )


def _message(
    msg_id: int,
    *,
    kind: str = "user",
    role: str = "user",
    content: str = "示例内容",
    turn: int = 1,
    book_id: str | None = "book-A",
    session_id: str = "sess-1",
):
    from bookfriend.novel_app.memory.repo import DialogueMessage

    return DialogueMessage(
        id=msg_id,
        session_id=session_id,
        seq=msg_id,
        book_id=book_id,
        turn_index=turn,
        role=role,
        kind=kind,
        content=content,
        created_at_ms=1_700_000_000_000 + msg_id,
        memory_processed=0,
    )


# ---------------------------------------------------------------------------
# A. validation.py 严格输出校验器（Spec §8.2 / §13.2）
# ---------------------------------------------------------------------------


def _validate(raw_text: str, **overrides):
    from bookfriend.novel_app.memory.validation import validate_batch_output

    kwargs = {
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


def _payload(operations, *, schema_version=1) -> str:
    return json.dumps(
        {"schema_version": schema_version, "operations": operations},
        ensure_ascii=False,
    )


def _selection_payload(page_ids) -> str:
    return json.dumps(
        {"schema_version": 1, "page_ids": list(page_ids)}, ensure_ascii=False
    )


def _create_op(**overrides):
    base = {
        "action": "create",
        "target_page_id": None,
        "scope": "book",
        "book_id": "book-A",
        "title": "周伯通态度",
        "summary": "读者对周伯通的态度",
        "body_markdown": "读者认为周伯通并不讨喜。",
        "reason": "本批用户明确表达了态度",
    }
    base.update(overrides)
    return base


def _update_op(**overrides):
    base = {
        "action": "update",
        "target_page_id": "page-auto-1",
        "scope": "book",
        "book_id": "book-A",
        "title": "更新后的标题",
        "summary": "更新后的摘要",
        "body_markdown": "更新后的正文",
        "reason": "融合本批新认识",
    }
    base.update(overrides)
    return base


def _retire_op(target_page_id: str = "page-auto-1", **overrides):
    base = {
        "action": "retire",
        "target_page_id": target_page_id,
        "scope": "book",
        "book_id": "book-A",
        "reason": "读者明确改口推翻了旧结论",
    }
    base.update(overrides)
    return base


def _allowed_targets():
    return {
        "page-auto-1": _wiki_page(
            "page-auto-1", scope="book", book_id="book-A", origin="auto"
        ),
        "page-auto-retire": _wiki_page(
            "page-auto-retire", scope="book", book_id="book-A", origin="auto"
        ),
        "page-user-1": _wiki_page(
            "page-user-1", scope="user", book_id=None, origin="auto"
        ),
        "page-book-b": _wiki_page(
            "page-book-b", scope="book", book_id="book-B", origin="auto"
        ),
    }


def test_validation_accepts_single_create() -> None:
    """锚点：Spec §8.2 解析规则 3（合法 create 返回 MemoryOperationInput 列表且字段正确）。"""
    from bookfriend.novel_app.memory.repo import MemoryOperationInput

    raw = _payload([_create_op()])
    result = _validate(raw)
    assert isinstance(result, list)
    assert len(result) == 1
    op = result[0]
    assert isinstance(op, MemoryOperationInput)
    assert op.action == "create"
    assert op.scope == "book"
    assert op.book_id == "book-A"
    assert op.target_page_id is None
    assert op.title == "周伯通态度"
    assert op.summary == "读者对周伯通的态度"
    assert op.body_markdown == "读者认为周伯通并不讨喜。"


def test_validation_accepts_single_update() -> None:
    """锚点：Spec §8.2 解析规则 3（对候选 auto 页的合法 update 通过）。"""
    raw = _payload([_update_op()])
    result = _validate(raw, allowed_update_targets=_allowed_targets())
    assert len(result) == 1
    op = result[0]
    assert op.action == "update"
    assert op.target_page_id == "page-auto-1"
    assert op.scope == "book"
    assert op.book_id == "book-A"
    assert op.title == "更新后的标题"
    assert op.summary == "更新后的摘要"
    assert op.body_markdown == "更新后的正文"


def test_validation_accepts_single_retire() -> None:
    """锚点：Spec §8.2 解析规则 3（对候选 auto 页的合法 retire 通过；reason 必填）。"""
    raw = _payload([_retire_op()])
    result = _validate(raw, allowed_update_targets=_allowed_targets())
    assert len(result) == 1
    op = result[0]
    assert op.action == "retire"
    assert op.target_page_id == "page-auto-1"
    assert op.scope == "book"
    assert op.book_id == "book-A"
    assert op.reason == "读者明确改口推翻了旧结论"


def test_validation_accepts_retire_with_empty_body_fields() -> None:
    """锚点：Spec §8.2 解析规则 3（retire 时 title/summary/body_markdown 允许为空字符串）。"""
    retire = _retire_op(title="", summary="", body_markdown="")
    result = _validate(_payload([retire]), allowed_update_targets=_allowed_targets())
    assert len(result) == 1
    assert result[0].action == "retire"
    assert result[0].target_page_id == "page-auto-1"


def test_validation_accepts_create_without_target_page_id_key() -> None:
    """锚点：Spec §8.2 解析规则 3（create 的 target_page_id 键可不存在，等价于 None）。"""
    op = _create_op()
    op.pop("target_page_id")
    result = _validate(_payload([op]))
    assert len(result) == 1
    assert result[0].target_page_id is None


def test_validation_accepts_fields_exactly_at_limits() -> None:
    """锚点：Spec §8.2 解析规则 3（长度等于上限应通过，只有超限才拒绝）。"""
    op = _create_op(
        title="标" * 40,
        summary="摘" * 120,
        body_markdown="正" * 6000,
    )
    result = _validate(_payload([op]))
    assert len(result) == 1
    assert result[0].title == "标" * 40
    assert len(result[0].summary) == 120
    assert len(result[0].body_markdown) == 6000

    small = _create_op(title="标" * 3, summary="摘" * 5, body_markdown="正" * 10)
    small_result = _validate(
        _payload([small]),
        summary_max_chars=5,
        body_max_chars=10,
        title_max_chars=3,
    )
    assert len(small_result) == 1
    assert small_result[0].title == "标" * 3


def test_validation_accepts_multiple_operations_in_order() -> None:
    """锚点：Spec §8.2 解析规则 6（多条均合法时按输出顺序整体返回）。"""
    operations = [
        _create_op(scope="user", book_id=None, title="跨书偏好页"),
        _create_op(title="周伯通态度"),
        _update_op(),
        _retire_op("page-auto-retire"),
    ]
    result = _validate(_payload(operations), allowed_update_targets=_allowed_targets())
    assert [op.action for op in result] == ["create", "create", "update", "retire"]
    assert [op.target_page_id for op in result] == [
        None,
        None,
        "page-auto-1",
        "page-auto-retire",
    ]
    assert result[0].scope == "user" and result[0].book_id is None
    assert result[1].title == "周伯通态度"


def test_validation_accepts_same_title_created_in_different_scopes() -> None:
    """锚点：Spec §8.2 解析规则 5（重复 create 只按 (scope, book_id, title) 三元组判定）。"""
    operations = [
        _create_op(scope="user", book_id=None, title="共同标题"),
        _create_op(scope="book", book_id="book-A", title="共同标题"),
    ]
    result = _validate(_payload(operations))
    assert len(result) == 2
    assert result[0].scope == "user"
    assert result[1].scope == "book"


def test_validation_accepts_markdown_json_fence() -> None:
    """锚点：Spec §8.2 解析规则 1 与 §13.2（整段 ```json 围栏剥离后解析成功）。"""
    raw = "```json\n" + _payload([_create_op()]) + "\n```"
    result = _validate(raw)
    assert len(result) == 1
    assert result[0].action == "create"
    assert result[0].title == "周伯通态度"


@pytest.mark.parametrize(
    "schema_version",
    [True, 2, 1.0, "1", 0, None],
    ids=["bool_true", "int_two", "float_one", "str_one", "zero", "null"],
)
def test_validation_rejects_invalid_schema_version(schema_version) -> None:
    """锚点：Spec §8.2 解析规则 2 与 §13.2（schema_version 必须是严格 int 1，True 布尔不得冒充 1）。"""
    raw = _payload([_create_op()], schema_version=schema_version)
    _expect_validation_error(raw)


def test_validation_rejects_missing_schema_version() -> None:
    """锚点：Spec §8.2 解析规则 2（缺 schema_version 键拒绝）。"""
    raw = json.dumps({"operations": [_create_op()]}, ensure_ascii=False)
    _expect_validation_error(raw)


@pytest.mark.parametrize(
    "operations_value",
    [{}, "[]", None, 5],
    ids=["dict", "str", "null", "int"],
)
def test_validation_rejects_non_list_operations(operations_value) -> None:
    """锚点：Spec §8.2 解析规则 2（operations 必须是 list）。"""
    raw = _payload(operations_value)
    _expect_validation_error(raw)


@pytest.mark.parametrize(
    "operations_value",
    [["not-a-dict"], [123]],
    ids=["str_element", "int_element"],
)
def test_validation_rejects_non_dict_operation(operations_value) -> None:
    """锚点：Spec §8.2 解析规则 3（operations 内每条 operation 必须是 dict）。"""
    raw = _payload(operations_value)
    _expect_validation_error(raw)


@pytest.mark.parametrize(
    "root_body",
    ["[1, 2, 3]", '"hello"'],
    ids=["json_list", "json_str"],
)
def test_validation_rejects_non_dict_root(root_body: str) -> None:
    """锚点：Spec §8.2 解析规则 2（根对象必须是 dict）。"""
    raw = root_body
    _expect_validation_error(raw)


@pytest.mark.parametrize("book_id", ["book-A", ""], ids=["non_empty", "empty_str"])
def test_validation_rejects_user_scope_with_book_id(book_id: str) -> None:
    """锚点：Spec §8.2 解析规则 3（scope=user 时 book_id 必须为 None）。"""
    op = _create_op(scope="user", book_id=book_id)
    _expect_validation_error(_payload([op]))


@pytest.mark.parametrize(
    ("current_book_id", "book_id"),
    [(None, "book-A"), ("book-A", None), (None, None)],
    ids=["no_current_book", "null_book_id", "both_null"],
)
def test_validation_rejects_book_scope_without_matching_book(
    current_book_id, book_id
) -> None:
    """锚点：Spec §8.2 解析规则 3（scope=book 要求 current_book_id 非空且 book_id 严格等于它）。"""
    op = _create_op(scope="book", book_id=book_id)
    _expect_validation_error(_payload([op]), current_book_id=current_book_id)


def test_validation_rejects_book_scope_for_other_book() -> None:
    """锚点：Spec §8.2 解析规则 3 与 §13.2（book_id 偷换成别的书直接判整批非法）。"""
    op = _create_op(scope="book", book_id="book-B")
    _expect_validation_error(_payload([op]), current_book_id="book-A")


@pytest.mark.parametrize(
    "scope", ["global", "session", "Book", "", None], ids=["global", "session", "caps", "empty", "null"]
)
def test_validation_rejects_unknown_scope(scope) -> None:
    """锚点：Spec §8.2 解析规则 3（scope 只能是 user / book）。"""
    op = _create_op(scope=scope, book_id="book-A")
    _expect_validation_error(_payload([op]))


@pytest.mark.parametrize(
    "action",
    ["delete", "CREATE", "", None],
    ids=["delete", "caps", "empty", "null"],
)
def test_validation_rejects_unknown_action(action) -> None:
    """锚点：Spec §8.2 解析规则 3（action 只能是 create / update / retire）。"""
    op = _create_op(action=action)
    _expect_validation_error(_payload([op]))


@pytest.mark.parametrize(
    "field",
    ["title", "summary", "body_markdown"],
    ids=["title", "summary", "body"],
)
def test_validation_rejects_create_missing_required_field(field: str) -> None:
    """锚点：Spec §8.2 解析规则 3（create 缺必填字段拒绝）。"""
    op = _create_op()
    op.pop(field)
    _expect_validation_error(_payload([op]))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title", ""),
        ("title", "   "),
        ("summary", ""),
        ("summary", " \n "),
        ("body_markdown", ""),
        ("body_markdown", None),
        ("title", None),
    ],
    ids=[
        "title_empty",
        "title_blank",
        "summary_empty",
        "summary_blank",
        "body_empty",
        "body_null",
        "title_null",
    ],
)
def test_validation_rejects_create_blank_required_field(field: str, value) -> None:
    """锚点：Spec §8.2 解析规则 3（title/summary/body_markdown 必须为 strip 后非空字符串）。"""
    op = _create_op(**{field: value})
    _expect_validation_error(_payload([op]))


@pytest.mark.parametrize(
    ("overrides", "limits"),
    [
        (
            {"summary": "摘" * 121},
            {},
        ),
        (
            {"body_markdown": "正" * 6001},
            {},
        ),
        (
            {"title": "标" * 41},
            {},
        ),
        (
            {"summary": "摘" * 6},
            {"summary_max_chars": 5},
        ),
        (
            {"body_markdown": "正" * 11},
            {"body_max_chars": 10},
        ),
        (
            {"title": "标" * 4},
            {"title_max_chars": 3},
        ),
    ],
    ids=[
        "default_summary_over",
        "default_body_over",
        "default_title_over",
        "small_summary_over",
        "small_body_over",
        "small_title_over",
    ],
)
def test_validation_rejects_create_over_length_limits(overrides, limits) -> None:
    """锚点：Spec §8.2 解析规则 3 与 §13.2（超过传入的 title/summary/body 上限必须拒绝）。"""
    op = _create_op(**overrides)
    _expect_validation_error(_payload([op]), **limits)


def test_validation_rejects_create_with_target_page_id() -> None:
    """锚点：Spec §8.2 解析规则 3（create 的 target_page_id 必须为 None 或键不存在）。"""
    op = _create_op(target_page_id="page-auto-1")
    _expect_validation_error(_payload([op]), allowed_update_targets=_allowed_targets())


def test_validation_rejects_update_unknown_target() -> None:
    """锚点：Spec §8.2 解析规则 3 与 §13.2（update 的 page_id 未出现在 allowed_update_targets 中拒绝）。"""
    op = _update_op(target_page_id="page-not-provided")
    _expect_validation_error(_payload([op]), allowed_update_targets=_allowed_targets())


def test_validation_rejects_update_explicit_page() -> None:
    """锚点：Spec §8.2 解析规则 3 与 §13.2（update 目标为 origin=explicit 页直接拒绝）。"""
    allowed = {
        "page-exp-1": _wiki_page(
            "page-exp-1", scope="book", book_id="book-A", origin="explicit"
        )
    }
    op = _update_op(target_page_id="page-exp-1")
    _expect_validation_error(_payload([op]), allowed_update_targets=allowed)


@pytest.mark.parametrize(
    ("target_page_id", "overrides"),
    [
        ("page-auto-1", {"scope": "user", "book_id": None}),
        ("page-auto-1", {"scope": "book", "book_id": "book-B"}),
        ("page-user-1", {"scope": "book", "book_id": "book-A"}),
        ("page-book-b", {"scope": "book", "book_id": "book-A"}),
    ],
    ids=[
        "book_page_as_user",
        "book_page_other_book_id",
        "user_page_as_book",
        "target_is_other_book",
    ],
)
def test_validation_rejects_update_scope_or_book_mismatch(
    target_page_id: str, overrides
) -> None:
    """锚点：Spec §8.2 解析规则 3（update 的 scope/book_id 必须与目标页完全一致，不得借 update 换作用域）。"""
    op = _update_op(target_page_id=target_page_id, **overrides)
    _expect_validation_error(_payload([op]), allowed_update_targets=_allowed_targets())


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title", ""),
        ("summary", "   "),
        ("body_markdown", ""),
        ("body_markdown", None),
    ],
    ids=["title_empty", "summary_blank", "body_empty", "body_null"],
)
def test_validation_rejects_update_blank_fields(field: str, value) -> None:
    """锚点：Spec §8.2 解析规则 3（update 的 title/summary/body_markdown 必填非空）。"""
    op = _update_op(**{field: value})
    _expect_validation_error(_payload([op]), allowed_update_targets=_allowed_targets())


def test_validation_rejects_update_missing_required_field() -> None:
    """锚点：Spec §8.2 解析规则 3（update 缺 summary 字段拒绝）。"""
    op = _update_op()
    op.pop("summary")
    _expect_validation_error(_payload([op]), allowed_update_targets=_allowed_targets())


@pytest.mark.parametrize(
    "reason_case",
    ["missing", "empty", "blank", "null"],
    ids=["missing", "empty", "blank", "null"],
)
def test_validation_rejects_retire_without_valid_reason(reason_case: str) -> None:
    """锚点：Spec §8.2 解析规则 3（retire 的 reason 必填非空字符串）。"""
    op = _retire_op()
    if reason_case == "missing":
        op.pop("reason")
    elif reason_case == "empty":
        op["reason"] = ""
    elif reason_case == "blank":
        op["reason"] = "   "
    else:
        op["reason"] = None
    _expect_validation_error(_payload([op]), allowed_update_targets=_allowed_targets())


def test_validation_rejects_retire_reason_over_300_chars() -> None:
    """锚点：Spec §8.2 解析规则 3 与 §4.2（retire reason 上限 300 字符，不接参数）。"""
    op = _retire_op(reason="因" * 301)
    _expect_validation_error(_payload([op]), allowed_update_targets=_allowed_targets())


def test_validation_accepts_retire_reason_at_300_chars() -> None:
    """锚点：Spec §4.2 B_RETIRE_REASON_MAX_CHARS=300（恰好 300 字符允许，不误杀边界）。"""
    op = _retire_op(reason="因" * 300)
    result = _validate(_payload([op]), allowed_update_targets=_allowed_targets())
    assert len(result) == 1
    assert result[0].reason == "因" * 300


def test_validation_rejects_retire_explicit_page() -> None:
    """锚点：Spec §8.2 解析规则 3（retire 目标为 explicit 页拒绝，explicit 双保险保护）。"""
    allowed = {
        "page-exp-1": _wiki_page(
            "page-exp-1", scope="book", book_id="book-A", origin="explicit"
        )
    }
    op = _retire_op("page-exp-1")
    _expect_validation_error(_payload([op]), allowed_update_targets=allowed)


def test_validation_rejects_retire_unknown_target() -> None:
    """锚点：Spec §8.2 解析规则 3（retire 目标不在 allowed_update_targets 中拒绝）。"""
    op = _retire_op("page-not-provided")
    _expect_validation_error(_payload([op]), allowed_update_targets=_allowed_targets())


@pytest.mark.parametrize(
    ("target_page_id", "overrides"),
    [
        ("page-auto-1", {"scope": "user", "book_id": None}),
        ("page-user-1", {"scope": "book", "book_id": "book-A"}),
    ],
    ids=["book_page_as_user", "user_page_as_book"],
)
def test_validation_rejects_retire_scope_or_book_mismatch(
    target_page_id: str, overrides
) -> None:
    """锚点：Spec §8.2 解析规则 3（retire 的 scope/book_id 必须保持目标页原值）。"""
    op = _retire_op(target_page_id, **overrides)
    _expect_validation_error(_payload([op]), allowed_update_targets=_allowed_targets())


@pytest.mark.parametrize(
    "operations",
    [
        [_update_op(), _update_op(summary="第二次更新摘要")],
        [_update_op(), _retire_op()],
        [_retire_op(), _retire_op(reason="第二次废止说明")],
    ],
    ids=["update-update", "update-retire", "retire-retire"],
)
def test_validation_rejects_duplicate_target_page_in_same_batch(operations) -> None:
    """锚点：Spec §8.2 解析规则 4 与 §13.2（同一 target_page_id 同批出现两次即拒绝）。"""
    _expect_validation_error(
        _payload(operations), allowed_update_targets=_allowed_targets()
    )


def test_validation_rejects_duplicate_create_same_scope_book_title() -> None:
    """锚点：Spec §8.2 解析规则 5（同批两条 create 的 (scope, book_id, title) 相同拒绝）。"""
    operations = [
        _create_op(),
        _create_op(summary="另一份摘要", body_markdown="另一份正文"),
    ]
    _expect_validation_error(_payload(operations))


@pytest.mark.parametrize(
    "raw_text",
    [
        "好的，以下是结果：\n" + _payload([_create_op()]),
        "以下是结果：\n```json\n" + _payload([_create_op()]) + "\n```",
    ],
    ids=["plain_preamble", "preamble_outside_fence"],
)
def test_validation_rejects_explanatory_preamble(raw_text: str) -> None:
    """锚点：Spec §8.2 解析规则 1 与 §13.2（仅剥整段围栏，含解释性前言拒绝且 reasons 非空）。"""
    reasons = _expect_validation_error(raw_text)
    assert len(reasons) >= 1


@pytest.mark.parametrize(
    "raw_text",
    ["not json at all", "{broken", "", "```json\n{broken\n```"],
    ids=["plain_text", "truncated_json", "empty", "broken_fence"],
)
def test_validation_rejects_invalid_json_text(raw_text: str) -> None:
    """锚点：Spec §8.2 解析规则 1（无法解析的文本抛 MemoryValidationError 且 reasons 非空）。"""
    _expect_validation_error(raw_text)


def test_validation_rejects_mixed_valid_and_invalid_batch_all_or_nothing() -> None:
    """锚点：Spec §8.2 解析规则 6（任意一条错误整批拒绝、绝不部分返回）。"""
    operations = [
        _create_op(),
        _update_op(target_page_id="page-not-provided"),
    ]
    _expect_validation_error(_payload(operations), allowed_update_targets=_allowed_targets())


# ---------------------------------------------------------------------------
# B. prompts.py 提示词与批次模板（Spec §8.1 / 设计 §2.6（3）（4））
# ---------------------------------------------------------------------------


def _system_prompt() -> str:
    from bookfriend.novel_app.memory.prompts import B_MEMORY_SYSTEM_PROMPT

    return B_MEMORY_SYSTEM_PROMPT


def _render_prompt(**overrides) -> str:
    from bookfriend.novel_app.memory.prompts import render_batch_user_prompt

    kwargs = {
        "current_book_id": "book-A",
        "book_display_name": "射雕英雄传",
        "batch": [],
        "candidate_pages": [],
        "user_index_pages": [],
        "book_index_pages": [],
    }
    kwargs.update(overrides)
    return render_batch_user_prompt(**kwargs)


def _section(prompt: str, tag: str) -> str:
    open_tag = f"<{tag}>"
    close_tag = f"</{tag}>"
    start = prompt.index(open_tag) + len(open_tag)
    end = prompt.index(close_tag, start)
    return prompt[start:end]


def _sample_batch():
    return [
        _message(
            101,
            role="user",
            kind="user",
            content="周伯通在大理到底做了什么",
            turn=1,
        ),
        _message(
            102,
            role="assistant",
            kind="progress",
            content="我先翻翻原文核对一下",
            turn=1,
        ),
        _message(
            103,
            role="assistant",
            kind="reply",
            content="周伯通因与瑛姑的旧事离开了大理。",
            turn=2,
        ),
    ]


def _sample_pages():
    auto_page = _wiki_page(
        "page-auto-9",
        scope="book",
        book_id="book-A",
        title="周伯通态度",
        summary="读者对周伯通的态度摘要",
        body="读者认为周伯通自由散漫但不讨人厌。",
        origin="auto",
    )
    explicit_page = _wiki_page(
        "page-exp-1",
        scope="user",
        book_id=None,
        title="读者偏好",
        summary="读者明确要求记住的偏好摘要",
        body="读者希望讨论人物时少用道德评判。",
        origin="explicit",
    )
    return auto_page, explicit_page


def test_prompt_system_prompt_is_static_rules_text() -> None:
    """锚点：Spec §8.1 与设计 §2.6（3）（B_MEMORY_SYSTEM_PROMPT 为非空固定规则文本，含输出格式关键规则字面量）。"""
    prompt = _system_prompt()
    assert isinstance(prompt, str)
    assert len(prompt) > 200
    for marker in ("JSON", "schema_version", "operations", "create", "update", "retire"):
        assert marker in prompt
    assert "scope" in prompt and "user" in prompt and "book" in prompt
    assert "explicit" in prompt
    assert "书友" in prompt
    assert "reason" in prompt
    # V3 §4.1/§4.2：提示词新增证据与重要度字段要求，版本升级为 v0.2
    for marker in ("evidence_message_ids", "importance", "msg_id", "1", "5"):
        assert marker in prompt
    for marker in ("profile_updates", "prompt_feedback", "should_update"):
        assert marker in prompt
    for marker in ("显式页不替代画像", "不替书友立传", "不把单次表现写成长期习惯"):
        assert marker in prompt
    for marker in ("memory_points", "existing_memory_points", "默认 should_update=false"):
        assert marker in prompt
    assert 5200 <= len(prompt) <= 7200
    assert "证据与重要度规则同第五节" in prompt
    assert "证据规则与 wiki 相同" not in prompt
    assert "importance 与 wiki 页同义" not in prompt
    assert "create 时：target_page_id 必须为 null" not in prompt
    # v0.7：证据只能是读者原话；v0.8：判据化改写（条件 + 判据 + 理由，去掉堆叠威慑）
    assert "书友消息（含 [正式回复]）不作证据" in prompt
    assert "只在用户明确认可其结论时作为辅助证据" not in prompt
    assert "判据" in prompt
    for word in ("严禁", "禁止", "不得", "绝不"):
        assert word not in prompt
    assert prompt.count("必须") <= 8
    from bookfriend.novel_app.memory.constants import MEMORY_PROMPT_VERSION

    assert MEMORY_PROMPT_VERSION == "memory-b-v0.8"


def test_prompt_renders_batch_meta_and_section_order() -> None:
    """锚点：Spec §8.1 与设计 §2.6（4）（四段标签齐全且按固定顺序，batch_meta 写入输入与常量 120、条数）。"""
    prompt = _render_prompt(batch=_sample_batch())
    for tag in ("batch_meta", "existing_wiki_index", "candidate_pages_full", "dialogue_batch"):
        assert f"<{tag}>" in prompt
        assert f"</{tag}>" in prompt
    positions = [
        prompt.index(f"<{tag}>")
        for tag in ("batch_meta", "existing_wiki_index", "candidate_pages_full", "dialogue_batch")
    ]
    assert positions == sorted(positions)

    meta = _section(prompt, "batch_meta")
    assert "current_book_id: book-A" in meta
    assert "book_display_name: 射雕英雄传" in meta
    assert "summary_max_chars: 120" in meta
    assert "batch_message_count: 3" in meta


def test_prompt_renders_null_meta_values_when_book_missing() -> None:
    """锚点：Spec §8.1（current_book_id / book_display_name 为 None 时写 null 字面量）。"""
    user_page = _wiki_page(
        "page-user-only",
        scope="user",
        book_id=None,
        title="跨书偏好",
        summary="跨书偏好摘要",
        body="跨书偏好正文",
    )
    prompt = _render_prompt(
        current_book_id=None,
        book_display_name=None,
        user_index_pages=[user_page],
    )
    meta = _section(prompt, "batch_meta")
    assert "current_book_id: null" in meta
    assert "book_display_name: null" in meta
    assert "batch_message_count: 0" in meta
    index_section = _section(prompt, "existing_wiki_index")
    assert "page-user-only" in index_section


def test_prompt_renders_message_tags_speakers_and_turn() -> None:
    """锚点：Spec §8.1 与设计 §2.6（4）（每条消息含 msg_id/turn、三类标签与读者/书友 speaker）。"""
    prompt = _render_prompt(batch=_sample_batch())
    dialogue = _section(prompt, "dialogue_batch")
    lines = prompt.splitlines()

    user_line = next(line for line in lines if "msg_id=101" in line)
    assert "turn=1" in user_line
    assert "[读者原话]" in user_line
    assert "读者" in user_line
    assert "周伯通在大理到底做了什么" in user_line

    progress_line = next(line for line in lines if "msg_id=102" in line)
    assert "turn=1" in progress_line
    assert "[过程播报]" in progress_line
    assert "书友" in progress_line
    assert "我先翻翻原文核对一下" in progress_line

    reply_line = next(line for line in lines if "msg_id=103" in line)
    assert "turn=2" in reply_line
    assert "[正式回复]" in reply_line
    assert "书友" in reply_line
    assert "周伯通因与瑛姑的旧事离开了大理。" in reply_line

    assert "msg_id=101" in dialogue
    assert "msg_id=102" in dialogue
    assert "msg_id=103" in dialogue


def test_prompt_renders_candidate_pages_with_all_fields_and_explicit_marker() -> None:
    """锚点：Spec §8.1 与设计 §2.6（4）（候选页含 page_id/scope/book_id/origin/title/summary/body，explicit 页带锁定标记）。"""
    auto_page, explicit_page = _sample_pages()
    prompt = _render_prompt(candidate_pages=[auto_page, explicit_page])
    section = _section(prompt, "candidate_pages_full")
    for page in (auto_page, explicit_page):
        assert page.id in section
        assert page.title in section
        assert page.summary in section
        assert page.body_markdown in section
        assert page.scope in section
        assert page.origin in section
    assert "null" in section
    assert "book-A" in section
    assert "用户显式锁定，禁止修改" in section


def test_prompt_renders_user_and_book_index_groups_separately() -> None:
    """锚点：Spec §8.1（<existing_wiki_index> 分 user 目录与当前书 book 目录两组渲染、互不混淆）。"""
    user_page = _wiki_page(
        "page-user-idx",
        scope="user",
        book_id=None,
        title="用户目录页标题",
        summary="用户目录页摘要",
        body="用户目录页正文",
    )
    book_page = _wiki_page(
        "page-book-idx",
        scope="book",
        book_id="book-A",
        title="本书目录页标题",
        summary="本书目录页摘要",
        body="本书目录页正文",
    )
    prompt = _render_prompt(
        user_index_pages=[user_page],
        book_index_pages=[book_page],
    )
    index_section = _section(prompt, "existing_wiki_index")
    assert "page-user-idx" in index_section
    assert "page-book-idx" in index_section
    assert "用户目录页标题" in index_section
    assert "本书目录页标题" in index_section
    assert index_section.index("page-user-idx") < index_section.index("page-book-idx")
    # 目录只列摘要，不混入正文
    assert "用户目录页正文" not in index_section
    assert "本书目录页正文" not in index_section

    only_user = _render_prompt(user_index_pages=[user_page], book_index_pages=[])
    only_user_section = _section(only_user, "existing_wiki_index")
    assert "page-user-idx" in only_user_section
    assert "page-book-idx" not in only_user_section


def test_prompt_empty_index_and_candidates_have_placeholder_lines() -> None:
    """锚点：Spec §8.1（user/book 目录为空、候选页为空时标签内写固定说明行，不是空白）。"""
    prompt = _render_prompt()
    index_section = _section(prompt, "existing_wiki_index")
    candidate_section = _section(prompt, "candidate_pages_full")
    assert index_section.strip() != ""
    assert candidate_section.strip() != ""
    assert any("\u4e00" <= ch <= "\u9fff" for ch in index_section)
    assert any("\u4e00" <= ch <= "\u9fff" for ch in candidate_section)
    assert "page-user-idx" not in index_section


def test_prompt_truncates_long_message_content_with_suffix() -> None:
    """锚点：Spec §8.1 与 §4.2（单条 content 超 6000 字符时截取前 6000 字符并加固定展示后缀）。"""
    marker = "☆尾部独特标记XYZ"
    content = "甲" * 6000 + marker + "后文还有内容" + "乙" * 50
    prompt = _render_prompt(batch=[_message(201, content=content)])
    assert "甲" * 6000 in prompt
    assert TRUNCATION_SUFFIX in prompt
    assert marker not in prompt


def test_prompt_does_not_truncate_message_at_6000_chars() -> None:
    """锚点：Spec §8.1 与 §4.2（恰好 6000 字符不触发截断，也不加截断后缀）。"""
    content = "丙" * 6000
    prompt = _render_prompt(batch=[_message(202, content=content)])
    assert content in prompt
    assert TRUNCATION_SUFFIX not in prompt


def test_prompt_last_non_empty_line_is_fixed_instruction() -> None:
    """锚点：Spec §8.1 与设计 §2.6（4）（prompt 末尾最后一行固定为指定生成指令原句）。"""
    prompt = _render_prompt(batch=_sample_batch())
    lines = [line for line in prompt.splitlines() if line.strip()]
    assert len(lines) >= 1
    assert lines[-1].strip() == FIXED_TAIL_LINE


# ---------------------------------------------------------------------------
# C. extractor.py 组批 / 重试 / 冷却 / 落库（Spec §8.3 / §13.2）
# ---------------------------------------------------------------------------


class _FakeClock:
    def __init__(self, now_ms: int) -> None:
        self.now_ms = now_ms

    def __call__(self) -> int:
        return self.now_ms


class _FakeCooldownStore:
    def __init__(self) -> None:
        self._current: dict | None = None
        self.set_calls: list[tuple[int, str, int | None]] = []
        self.clear_calls = 0

    def get(self):
        return dict(self._current) if self._current is not None else None

    def set(self, until_ms, last_error, now_ms=None) -> None:
        self._current = {"until_ms": until_ms, "last_error": last_error}
        self.set_calls.append((until_ms, last_error, now_ms))

    def clear(self) -> None:
        self.clear_calls += 1
        self._current = None


class _ScriptedLLMRunner:
    def __init__(self, responses) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def __call__(self, system_prompt: str, user_prompt: str) -> str:
        self.calls.append((system_prompt, user_prompt))
        if not self._responses:
            raise AssertionError("llm_runner called more times than scripted")
        return self._responses.pop(0)


def _insert_message(
    repo,
    *,
    session_id: str,
    book_id: str | None,
    seq: int,
    turn_index: int,
    role: str,
    kind: str,
    content: str,
    created_at_ms: int,
) -> int:
    from bookfriend.novel_app.memory.repo import DialogueMessageInput

    row = DialogueMessageInput(
        session_id=session_id,
        seq=seq,
        book_id=book_id,
        turn_index=turn_index,
        role=role,
        kind=kind,
        content=content,
        created_at_ms=created_at_ms,
    )
    return repo.commit_ingest_batch(
        session_id=session_id,
        book_id=book_id,
        rows=[row],
        next_last_seq=seq,
        byte_offset=0,
        turn_counter=0,
        now_ms=created_at_ms + 1,
    )


def _insert_turn(
    repo,
    *,
    session_id: str,
    book_id: str | None,
    turn_index: int,
    user_text: str,
    reply_text: str,
    base_ms: int,
) -> None:
    _insert_message(
        repo,
        session_id=session_id,
        book_id=book_id,
        seq=turn_index * 10,
        turn_index=turn_index,
        role="user",
        kind="user",
        content=user_text,
        created_at_ms=base_ms,
    )
    _insert_message(
        repo,
        session_id=session_id,
        book_id=book_id,
        seq=turn_index * 10 + 1,
        turn_index=turn_index,
        role="assistant",
        kind="reply",
        content=reply_text,
        created_at_ms=base_ms + 1000,
    )


def _seed_book_turns(
    repo,
    *,
    book_id: str,
    session_id: str,
    user_texts,
    reply_texts,
    base_ms: int = 1_700_000_000_000,
) -> None:
    for index, (user_text, reply_text) in enumerate(
        zip(user_texts, reply_texts), start=1
    ):
        _insert_turn(
            repo,
            session_id=session_id,
            book_id=book_id,
            turn_index=index,
            user_text=user_text,
            reply_text=reply_text,
            base_ms=base_ms + index * 10_000,
        )


def _unprocessed_contents(repo, book_id: str | None) -> list[str]:
    batch = repo.fetch_unprocessed_batch(
        book_id=book_id,
        max_messages=80,
        max_dialogue_chars=48000,
        context_per_message_chars=6000,
    )
    return [message.content for message in batch]


def _wiki_pages(repo):
    pages, total = repo.list_wiki_pages(scope=None, status=None, limit=50, offset=0)
    return pages, total


def _make_extractor(
    repo,
    *,
    llm_runner,
    cooldown_store=None,
    clock=None,
    settings=None,
):
    from bookfriend.novel_app.memory.extractor import MemoryExtractor
    from bookfriend.novel_app.memory.wiki_store import WikiStore

    return MemoryExtractor(
        repo,
        WikiStore(repo),
        settings=settings or _make_settings(turn_threshold=2),
        llm_runner=llm_runner,
        cooldown_store=cooldown_store,
        clock_ms=clock,
    )


def _batch_ids(repo, book_id: str = "book-A") -> list[int]:
    batch = repo.fetch_unprocessed_batch(
        book_id=book_id,
        max_messages=80,
        max_dialogue_chars=48000,
        context_per_message_chars=6000,
    )
    return [message.id for message in batch]


def _create_json(
    *,
    title: str = "周伯通的态度",
    summary: str = "读者对周伯通的整体态度",
    body_markdown: str = "读者认为周伯通并不讨喜。",
    scope: str = "book",
    book_id: str | None = "book-A",
    evidence_message_ids: list[int],
    importance: int | None = None,
) -> str:
    operation: dict = {
        "action": "create",
        "target_page_id": None,
        "scope": scope,
        "book_id": book_id,
        "title": title,
        "summary": summary,
        "body_markdown": body_markdown,
        "reason": "本批用户明确表达了长期态度",
        "evidence_message_ids": list(evidence_message_ids),
    }
    if importance is not None:
        operation["importance"] = importance
    return _payload([operation])


def _update_json(
    *,
    target_page_id: str,
    title: str = "周伯通态度（更新）",
    summary: str = "读者对周伯通的新态度",
    body_markdown: str = "更新后的正文内容",
    scope: str = "book",
    book_id: str | None = "book-A",
    evidence_message_ids: list[int],
    importance: int | None = None,
) -> str:
    operation: dict = {
        "action": "update",
        "target_page_id": target_page_id,
        "scope": scope,
        "book_id": book_id,
        "title": title,
        "summary": summary,
        "body_markdown": body_markdown,
        "reason": "融合本批新认识",
        "evidence_message_ids": list(evidence_message_ids),
    }
    if importance is not None:
        operation["importance"] = importance
    return _payload([operation])


def test_extract_run_report_default_fields() -> None:
    """锚点：Spec §8.3（ExtractRunReport 字段固定：status/book_id/message_count/applied_operations/error 及默认值）。"""
    from bookfriend.novel_app.memory.extractor import ExtractRunReport

    report = ExtractRunReport(status="ok")
    assert report.status == "ok"
    assert report.book_id is None
    assert report.message_count == 0
    assert report.applied_operations == 0
    assert report.error is None

    no_work = ExtractRunReport(status="no_work")
    assert no_work.status == "no_work"


def test_extractor_never_mixes_books_across_batches() -> None:
    """锚点：Spec §8.3 步骤 2/3 与 §13.2（按 book_id 分组组批，不同书消息绝不混入同一批；多书按最小未处理 id 轮流）。"""
    repo = _new_repo()
    _seed_book_turns(
        repo,
        book_id="book-A",
        session_id="sess-a",
        user_texts=["甲书独有词 周伯通 第一回合", "甲书独有词 第二回合"],
        reply_texts=["甲书回复独有词 第一回合", "甲书回复 第二回合"],
        base_ms=1_700_000_000_000,
    )
    _seed_book_turns(
        repo,
        book_id="book-B",
        session_id="sess-b",
        user_texts=["乙书独有词 瑛姑 第一回合", "乙书独有词 第二回合"],
        reply_texts=["乙书回复独有词 第一回合", "乙书回复 第二回合"],
        base_ms=1_700_001_000_000,
    )
    cooldown = _FakeCooldownStore()
    llm = _ScriptedLLMRunner([_payload([]), _payload([])])
    extractor = _make_extractor(
        repo,
        llm_runner=llm,
        cooldown_store=cooldown,
        clock=_FakeClock(1_700_002_000_000),
        settings=_make_settings(turn_threshold=2),
    )

    first = extractor.run_once(manual=False)
    assert first.status == "ok"
    assert first.book_id == "book-A"
    assert first.message_count == 4
    assert len(llm.calls) == 1
    first_prompt = llm.calls[0][1]
    assert "甲书独有词" in first_prompt
    assert "甲书回复独有词" in first_prompt
    assert "乙书独有词" not in first_prompt
    assert "乙书回复独有词" not in first_prompt
    assert _unprocessed_contents(repo, "book-A") == []
    assert len(_unprocessed_contents(repo, "book-B")) == 4

    second = extractor.run_once(manual=False)
    assert second.status == "ok"
    assert second.book_id == "book-B"
    assert second.message_count == 4
    assert len(llm.calls) == 2
    second_prompt = llm.calls[1][1]
    assert "乙书独有词" in second_prompt
    assert "甲书独有词" not in second_prompt
    assert _unprocessed_contents(repo, "book-B") == []
    _pages, total = _wiki_pages(repo)
    assert total == 0


def test_extractor_below_threshold_skips_until_manual() -> None:
    """锚点：Spec §8.3 步骤 2 与 §13.2（未达 turn_threshold 非 manual 不调用 llm_runner；manual 时处理并翻 1）。"""
    repo = _new_repo()
    _seed_book_turns(
        repo,
        book_id="book-A",
        session_id="sess-a",
        user_texts=["独有句甲 周伯通 第一回合", "独有句甲 第二回合"],
        reply_texts=["书友回一", "书友回二"],
    )
    cooldown = _FakeCooldownStore()
    llm = _ScriptedLLMRunner([_payload([])])
    extractor = _make_extractor(
        repo,
        llm_runner=llm,
        cooldown_store=cooldown,
        clock=_FakeClock(1_700_002_000_000),
        settings=_make_settings(turn_threshold=3),
    )

    report = extractor.run_once(manual=False)
    assert report.status == "no_work"
    assert len(llm.calls) == 0
    assert len(_unprocessed_contents(repo, "book-A")) == 4

    manual_report = extractor.run_once(manual=True)
    assert manual_report.status == "ok"
    assert len(llm.calls) == 1
    assert manual_report.message_count == 4
    assert manual_report.applied_operations == 0
    assert _unprocessed_contents(repo, "book-A") == []


def test_extractor_empty_operations_marks_messages_processed_success() -> None:
    """锚点：Spec §8.3 步骤 5 与设计 §2.4（3）（合法空 operations 同样成功并把整批消息翻为 1，不新建页）。"""
    repo = _new_repo()
    _seed_book_turns(
        repo,
        book_id="book-A",
        session_id="sess-a",
        user_texts=["独有句甲 第一回合", "独有句甲 第二回合"],
        reply_texts=["书友回一", "书友回二"],
    )
    cooldown = _FakeCooldownStore()
    llm = _ScriptedLLMRunner([_payload([])])
    extractor = _make_extractor(
        repo,
        llm_runner=llm,
        cooldown_store=cooldown,
        clock=_FakeClock(1_700_002_000_000),
    )

    report = extractor.run_once(manual=False)
    assert report.status == "ok"
    assert report.applied_operations == 0
    assert report.message_count == 4
    assert report.error is None
    assert _unprocessed_contents(repo, "book-A") == []
    pages, total = _wiki_pages(repo)
    assert pages == [] and total == 0
    assert cooldown.get() is None


def test_extractor_retry_with_feedback_then_succeeds() -> None:
    """锚点：Spec §8.3 步骤 4 与 §13.2（首次坏 JSON 后带 <retry_feedback> 重试成功，落库并翻 1）。"""
    repo = _new_repo()
    _seed_book_turns(
        repo,
        book_id="book-A",
        session_id="sess-a",
        user_texts=["独有句甲 周伯通 第一回合", "独有句甲 周伯通 第二回合"],
        reply_texts=["书友回一", "书友回二"],
    )
    cooldown = _FakeCooldownStore()
    llm = _ScriptedLLMRunner(
        ["这不是 JSON 原始文本", _create_json(evidence_message_ids=[_batch_ids(repo)[0]])]
    )
    extractor = _make_extractor(
        repo,
        llm_runner=llm,
        cooldown_store=cooldown,
        clock=_FakeClock(1_700_002_000_000),
    )

    report = extractor.run_once(manual=False)
    assert report.status == "ok"
    assert report.book_id == "book-A"
    assert report.message_count == 4
    assert report.applied_operations == 1
    assert report.error is None
    assert len(llm.calls) == 2

    first_system, first_prompt = llm.calls[0]
    second_system, second_prompt = llm.calls[1]
    assert first_system == second_system
    assert "独有句甲" not in first_system
    assert len(first_system) > 200
    assert "<retry_feedback>" not in first_prompt
    assert "<retry_feedback>" in second_prompt
    assert "上一次输出未通过校验" in second_prompt
    assert len(second_prompt) > len(first_prompt)
    feedback_tail = second_prompt.split("<retry_feedback>", 1)[1]
    assert "JSON" in feedback_tail

    pages, total = _wiki_pages(repo)
    assert total == 1 and len(pages) == 1
    page = pages[0]
    assert page.title == "周伯通的态度"
    assert page.summary == "读者对周伯通的整体态度"
    assert page.body_markdown == "读者认为周伯通并不讨喜。"
    assert page.scope == "book"
    assert page.book_id == "book-A"
    assert page.origin == "auto"
    assert page.status == "active"
    assert page.version == 1
    assert _unprocessed_contents(repo, "book-A") == []
    assert cooldown.get() is None


def test_extractor_two_failures_start_cooldown_blocks_and_expires() -> None:
    """锚点：Spec §8.3 步骤 1/6 与 §13.2（2 次失败写冷却 until=now+300000、不翻 0→1；冷却期内不再调用；过期后可重试）。"""
    repo = _new_repo()
    _seed_book_turns(
        repo,
        book_id="book-A",
        session_id="sess-a",
        user_texts=["独有句甲 周伯通 第一回合", "独有句甲 周伯通 第二回合"],
        reply_texts=["书友回一", "书友回二"],
    )
    clock = _FakeClock(1_000_000)
    cooldown = _FakeCooldownStore()
    llm = _ScriptedLLMRunner(["broken output"] * 8)
    extractor = _make_extractor(
        repo,
        llm_runner=llm,
        cooldown_store=cooldown,
        clock=clock,
        settings=_make_settings(turn_threshold=2),
    )

    first = extractor.run_once(manual=False)
    assert first.status == "cooldown_started"
    assert len(llm.calls) == 2
    assert len(cooldown.set_calls) == 1
    assert cooldown.set_calls[0][0] == 1_300_000
    stored = cooldown.get()
    assert stored is not None
    assert stored["until_ms"] == 1_300_000
    last_error = stored["last_error"]
    assert isinstance(last_error, str) and last_error.strip() != ""
    assert "test-password" not in last_error
    assert len(_unprocessed_contents(repo, "book-A")) == 4
    assert repo.stats_snapshot()["unprocessed_messages"] == 4
    _pages, total = _wiki_pages(repo)
    assert total == 0

    blocked = extractor.run_once(manual=False)
    assert blocked.status == "cooldown"
    assert len(llm.calls) == 2

    clock.now_ms = 1_300_001
    retried = extractor.run_once(manual=False)
    assert len(llm.calls) == 4
    assert retried.status == "cooldown_started"
    assert len(cooldown.set_calls) == 2
    assert cooldown.set_calls[1][0] == 1_600_001
    assert len(_unprocessed_contents(repo, "book-A")) == 4


def test_extractor_manual_ignores_cooldown_and_clears_it_on_success() -> None:
    """锚点：Spec §8.3 步骤 1/5 与 §13.2（冷却期内 manual 仍调用模型，成功后清除冷却且消息翻 1）。"""
    repo = _new_repo()
    _seed_book_turns(
        repo,
        book_id="book-A",
        session_id="sess-a",
        user_texts=["独有句甲 周伯通 第一回合", "独有句甲 周伯通 第二回合"],
        reply_texts=["书友回一", "书友回二"],
    )
    clock = _FakeClock(1_000_000)
    cooldown = _FakeCooldownStore()
    llm = _ScriptedLLMRunner(
        ["not json", "still not json", _create_json(evidence_message_ids=[_batch_ids(repo)[0]])]
    )
    extractor = _make_extractor(
        repo,
        llm_runner=llm,
        cooldown_store=cooldown,
        clock=clock,
        settings=_make_settings(turn_threshold=2),
    )

    failed = extractor.run_once(manual=False)
    assert failed.status == "cooldown_started"
    assert len(llm.calls) == 2
    assert cooldown.get() is not None
    assert cooldown.get()["until_ms"] == 1_300_000

    manual_report = extractor.run_once(manual=True)
    assert manual_report.status == "ok"
    assert len(llm.calls) == 3
    assert manual_report.applied_operations == 1
    assert cooldown.get() is None
    assert cooldown.clear_calls >= 1
    assert _unprocessed_contents(repo, "book-A") == []
    _pages, total = _wiki_pages(repo)
    assert total == 1


def test_extractor_updates_existing_auto_page_after_direct_create() -> None:
    """锚点：Spec §8.3 步骤 5 与 §8.2（对候选 auto 页的 update：版本 +1、内容更新、本批消息翻 1）。"""
    from bookfriend.novel_app.memory.repo import MemoryOperationInput

    repo = _new_repo()
    _seed_book_turns(
        repo,
        book_id="book-A",
        session_id="sess-a",
        user_texts=[
            "独有句甲 周伯通 第一回合",
            "独有句甲 周伯通 第二回合",
            "独有句甲 周伯通 第三回合",
        ],
        reply_texts=["书友回一", "书友回二", "书友回三"],
    )
    batch = repo.fetch_unprocessed_batch(
        book_id="book-A",
        max_messages=80,
        max_dialogue_chars=48000,
        context_per_message_chars=6000,
    )
    assert len(batch) == 6
    first_turn_ids = [message.id for message in batch[:2]]
    applied = repo.apply_extraction_result(
        operations=[
            MemoryOperationInput(
                action="create",
                scope="book",
                book_id="book-A",
                target_page_id=None,
                title="周伯通态度",
                summary="读者对周伯通的最初态度",
                body_markdown="最初正文",
                reason="准备已有自动页",
            )
        ],
        expected_versions={},
        message_ids_to_mark=first_turn_ids,
        prompt_version="memory-b-v0.2",
        now_ms=1_700_000_100_000,
    )
    assert len(applied) == 1
    page_id = applied[0].id
    assert applied[0].version == 1
    assert len(_unprocessed_contents(repo, "book-A")) == 4

    cooldown = _FakeCooldownStore()
    llm = _ScriptedLLMRunner(
        [
            _selection_payload([page_id]),
            _update_json(
                target_page_id=page_id,
                title="周伯通态度（更新）",
                summary="读者对周伯通的新态度",
                body_markdown="更新后的正文内容",
                evidence_message_ids=[_batch_ids(repo)[0]],
            ),
        ]
    )
    extractor = _make_extractor(
        repo,
        llm_runner=llm,
        cooldown_store=cooldown,
        clock=_FakeClock(1_700_002_000_000),
        settings=_make_settings(turn_threshold=2),
    )

    report = extractor.run_once(manual=False)
    assert report.status == "ok"
    assert report.applied_operations == 1
    assert report.message_count == 4
    assert len(llm.calls) == 2
    assert page_id in llm.calls[0][1]
    assert page_id in llm.calls[1][1]
    assert "更新后的正文内容" not in llm.calls[0][1]
    updated = repo.get_page(page_id, current_book_id="book-A")
    assert updated.version == 2
    assert updated.title == "周伯通态度（更新）"
    assert updated.summary == "读者对周伯通的新态度"
    assert updated.body_markdown == "更新后的正文内容"
    assert updated.origin == "auto"
    assert _unprocessed_contents(repo, "book-A") == []
    assert cooldown.get() is None


def test_extractor_update_explicit_page_is_rejected_without_modifying_it() -> None:
    """锚点：T2-2 候选页模型选择 + explicit 双保险（explicit 页在目录中标记受保护，模型试图选择/改它被拒并冷却，原页与消息不变）。"""
    repo = _new_repo()
    explicit_page, created = repo.explicit_upsert(
        scope="book",
        book_id="book-A",
        target_page_id=None,
        title="周伯通 显式记忆",
        summary="读者明确要求记住周伯通相关",
        body_markdown="读者要求牢记：周伯通这个人物别乱评价",
        now_ms=1_700_000_000_000,
    )
    assert created is True
    assert explicit_page.origin == "explicit"
    assert explicit_page.version == 1

    _seed_book_turns(
        repo,
        book_id="book-A",
        session_id="sess-a",
        user_texts=[
            "独有句甲 周伯通 显式 第一回合",
            "独有句甲 周伯通 显式 第二回合",
        ],
        reply_texts=["书友回一 周伯通", "书友回二 周伯通"],
    )
    selection_attempt = _selection_payload([explicit_page.id])
    cooldown = _FakeCooldownStore()
    llm = _ScriptedLLMRunner([selection_attempt, selection_attempt])
    extractor = _make_extractor(
        repo,
        llm_runner=llm,
        cooldown_store=cooldown,
        clock=_FakeClock(1_700_002_000_000),
        settings=_make_settings(turn_threshold=2),
    )

    report = extractor.run_once(manual=False)
    assert report.status == "cooldown_started"
    assert len(llm.calls) == 2
    first_prompt = llm.calls[0][1]
    assert explicit_page.id in first_prompt
    assert "独有句甲" in first_prompt
    assert "origin=explicit" in first_prompt
    assert cooldown.get() is not None
    assert "显式保护" in (report.error or "") or "explicit" in (report.error or "")

    unchanged = repo.get_page(explicit_page.id, current_book_id="book-A")
    assert unchanged.version == 1
    assert unchanged.origin == "explicit"
    assert unchanged.title == explicit_page.title
    assert unchanged.summary == explicit_page.summary
    assert unchanged.body_markdown == explicit_page.body_markdown
    assert len(_unprocessed_contents(repo, "book-A")) == 4


# ---------------------------------------------------------------------------
# D. worker.py 后台线程职责（Spec §8.4）
# ---------------------------------------------------------------------------


def _wait_until(predicate, *, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def _worker_threads():
    return [
        thread
        for thread in threading.enumerate()
        if thread.name == "bookfriend-memory-worker" and thread.is_alive()
    ]


class _FakeProjector:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls = 0
        self.fail = fail
        self.event = threading.Event()
        self.projected: list[str] = []
        self.projected_event = threading.Event()

    def reconcile_all(self):
        self.calls += 1
        self.event.set()
        if self.fail:
            raise RuntimeError("reconcile boom")
        return 0

    def project_session(self, session_id: str):
        self.projected.append(session_id)
        self.projected_event.set()
        return 0


class _FakeExtractor:
    def __init__(self, manual_reports=None) -> None:
        self._manual_reports = list(manual_reports or [])
        self.calls: list[bool] = []
        self.manual_event = threading.Event()
        self.cooldown_store = _FakeCooldownStore()

    def run_once(self, *, manual: bool = False, book_id=None, trigger="threshold"):
        from bookfriend.novel_app.memory.extractor import ExtractRunReport

        self.calls.append(bool(manual))
        if not manual:
            return ExtractRunReport(status="no_work")
        if self._manual_reports:
            report = self._manual_reports.pop(0)
        else:
            report = ExtractRunReport(status="no_work")
        self.manual_event.set()
        return report

    def manual_calls(self) -> list[bool]:
        return [flag for flag in self.calls if flag]


def _report(status: str, **kwargs):
    from bookfriend.novel_app.memory.extractor import ExtractRunReport

    return ExtractRunReport(status=status, **kwargs)


def _make_worker(
    *,
    projector=None,
    extractor=None,
    repo=None,
    turn_threshold: int = 10,
):
    from bookfriend.novel_app.memory.worker import MemoryWorker

    return MemoryWorker(
        projector if projector is not None else _FakeProjector(),
        extractor if extractor is not None else _FakeExtractor(),
        repo if repo is not None else _new_repo(),
        settings=_make_settings(turn_threshold=turn_threshold),
    )


def test_worker_not_started_snapshot_and_idempotent_start_close() -> None:
    """锚点：Spec §8.4（构造不启动线程、未 start alive=False；start 幂等只建一条命名守护线程；close 后退出）。"""
    projector = _FakeProjector()
    extractor = _FakeExtractor()
    worker = _make_worker(projector=projector, extractor=extractor)
    try:
        snapshot = worker.status_snapshot()
        assert set(snapshot.keys()) == {
            "alive",
            "lastWorkerError",
            "cooldown",
            "cooldownError",
        }
        assert snapshot["alive"] is False
        assert snapshot["lastWorkerError"] is None
        assert snapshot["cooldown"] is None
        assert snapshot["cooldownError"] is None
        assert _worker_threads() == []

        worker.start()
        assert _wait_until(
            lambda: worker.status_snapshot()["alive"] is True, timeout_s=2.0
        )
        threads = _worker_threads()
        assert len(threads) == 1
        assert threads[0].daemon is True

        worker.start()
        assert len(_worker_threads()) == 1
        assert worker.status_snapshot()["alive"] is True
    finally:
        worker.close(timeout_s=2.0)
    assert worker.status_snapshot()["alive"] is False
    assert _wait_until(lambda: len(_worker_threads()) == 0, timeout_s=2.0)


def test_worker_manual_extract_loops_until_no_work() -> None:
    """锚点：Spec §8.4（request_manual_extract 唤醒后以 manual=True 循环 run_once 直到 no_work）。"""
    extractor = _FakeExtractor(
        manual_reports=[
            _report(
                "ok",
                book_id="book-A",
                message_count=4,
                applied_operations=2,
            ),
            _report("no_work"),
        ]
    )
    worker = _make_worker(extractor=extractor)
    try:
        worker.start()
        worker.request_manual_extract()
        assert extractor.manual_event.wait(2.0)
        assert _wait_until(
            lambda: len(extractor.manual_calls()) >= 2, timeout_s=2.0
        )
    finally:
        worker.close(timeout_s=2.0)
    assert extractor.manual_calls() == [True, True]
    assert _wait_until(lambda: len(_worker_threads()) == 0, timeout_s=2.0)


def test_worker_manual_extract_stops_on_cooldown_started() -> None:
    """锚点：Spec §8.4（手动循环遇到 cooldown_started 立即停止，不再继续消耗后续批次）。"""
    extractor = _FakeExtractor(
        manual_reports=[
            _report("cooldown_started", book_id="book-A"),
            _report("ok", book_id="book-A", message_count=2, applied_operations=1),
        ]
    )
    worker = _make_worker(extractor=extractor)
    try:
        worker.start()
        worker.request_manual_extract()
        assert extractor.manual_event.wait(2.0)
        assert _wait_until(
            lambda: not worker._manual_event.is_set(), timeout_s=2.0
        )
        assert extractor.manual_calls() == [True]
    finally:
        worker.close(timeout_s=2.0)


def test_worker_startup_catchup_once_without_periodic_polling() -> None:
    """锚点：T1-1 事件驱动摄入（启动只 catch-up 一次 projector.reconcile_all，不再周期轮询）。"""
    projector = _FakeProjector()
    worker = _make_worker(projector=projector)
    try:
        worker.start()
        assert projector.event.wait(2.0) is True
        worker.notify_session("probe-session")
        assert projector.projected_event.wait(2.0) is True
        assert projector.calls == 1
        assert projector.projected == ["probe-session"]
        assert worker.status_snapshot()["lastWorkerError"] is None
        assert worker.status_snapshot()["alive"] is True
    finally:
        worker.close(timeout_s=2.0)


def test_worker_reconcile_exception_is_recorded_without_crash() -> None:
    """锚点：Spec §8.4 异常兜底（reconcile 抛异常写入 lastWorkerError、线程不崩、close 正常退出）。"""
    projector = _FakeProjector(fail=True)
    worker = _make_worker(projector=projector)
    try:
        worker.start()
        assert projector.event.wait(2.0) is True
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
    assert worker.status_snapshot()["alive"] is False
    assert _wait_until(lambda: len(_worker_threads()) == 0, timeout_s=2.0)


def test_worker_status_snapshot_exposes_cooldown_from_extractor_store() -> None:
    """锚点：Spec §8.4（status_snapshot 的 cooldown 键读取公开属性 extractor.cooldown_store.get()）。"""
    extractor = _FakeExtractor()
    extractor.cooldown_store.set(9_999_000, "上一次失败原因", 1_000)
    worker = _make_worker(extractor=extractor)
    snapshot = worker.status_snapshot()
    assert snapshot["cooldown"] == {
        "until_ms": 9_999_000,
        "last_error": "上一次失败原因",
    }
    assert snapshot["alive"] is False


def test_evidence_must_reference_reader_messages_only() -> None:
    """锚点：V3 §4.2 + 提示词 v0.7（evidence_message_ids 只允许读者原话 msg_id；书友消息即使在同一批也拒绝）。"""
    from bookfriend.novel_app.memory.repo import MemoryValidationError

    # 只引用读者原话：通过
    result = _validate(
        _create_json(evidence_message_ids=[101]),
        batch_message_ids={101, 102},
        reader_message_ids={101},
    )
    assert len(result) == 1
    assert result[0].evidence_message_ids == (101,)

    # 引用本批的书友消息：拒绝，并给出可回传给模型重试的中文原因
    reasons = _expect_validation_error(
        _create_json(evidence_message_ids=[102]),
        batch_message_ids={101, 102},
        reader_message_ids={101},
    )
    assert any("只能引用读者原话" in reason and "102" in reason for reason in reasons)

    # 读者原话 + 书友消息混合引用：整体拒绝，不做静默丢弃
    mixed = _expect_validation_error(
        _create_json(evidence_message_ids=[101, 102]),
        batch_message_ids={101, 102},
        reader_message_ids={101},
    )
    assert any("只能引用读者原话" in reason for reason in mixed)

    # 记忆点、画像、书本提示词反哺走同一 guard（逐节传参不漏）
    from bookfriend.novel_app.memory.validation import validate_extraction_output

    base = dict(
        current_book_id="book-A",
        allowed_update_targets={},
        summary_max_chars=120,
        body_max_chars=6000,
        title_max_chars=40,
        batch_message_ids={101, 102},
        reader_message_ids={101},
        allowed_point_targets={},
        allowed_profile_items={},
    )
    points_raw = json.dumps(
        {
            "schema_version": 1,
            "operations": [],
            "memory_points": [
                {
                    "action": "create",
                    "target_point_id": None,
                    "scope": "book",
                    "book_id": "book-A",
                    "content": "读者认为周伯通大理旧事不妥",
                    "importance": 3,
                    "reason": "读者明确表态",
                    "evidence_message_ids": [102],
                }
            ],
        },
        ensure_ascii=False,
    )
    with pytest.raises(MemoryValidationError) as point_exc:
        validate_extraction_output(points_raw, **base)
    assert any("只能引用读者原话" in r for r in point_exc.value.reasons)

    feedback_raw = json.dumps(
        {
            "schema_version": 1,
            "operations": [],
            "prompt_feedback": {
                "should_update": False,
                "new_prompt": None,
                "reason": "本批没有需要改写的长期脉络",
                "evidence_message_ids": [102],
            },
        },
        ensure_ascii=False,
    )
    with pytest.raises(MemoryValidationError) as feedback_exc:
        validate_extraction_output(feedback_raw, **base)
    assert any("只能引用读者原话" in r for r in feedback_exc.value.reasons)


def test_extractor_retries_with_feedback_when_evidence_cites_assistant() -> None:
    """锚点：Spec §8.3 重试反馈 + 提示词 v0.7：书友消息当证据 → 校验拒绝 → 带着原因重试 → 改用读者原话成功入库。"""
    repo = _new_repo()
    _seed_book_turns(
        repo,
        book_id="book-A",
        session_id="sess-a",
        user_texts=["读者明确表态：周伯通跑进大理后宫这事做得不妥，桃花岛十五年也值得讨论。"],
        reply_texts=["书友回复：周伯通确实有失分寸，不过也有天真的一面。"],
    )
    batch = repo.fetch_unprocessed_batch(
        book_id="book-A",
        max_messages=80,
        max_dialogue_chars=48000,
        context_per_message_chars=6000,
    )
    user_id = next(message.id for message in batch if message.role == "user")
    assistant_id = next(message.id for message in batch if message.role == "assistant")
    assert user_id != assistant_id

    llm = _ScriptedLLMRunner(
        [
            _create_json(evidence_message_ids=[assistant_id]),
            _create_json(evidence_message_ids=[user_id]),
        ]
    )
    extractor = _make_extractor(
        repo,
        llm_runner=llm,
        cooldown_store=_FakeCooldownStore(),
        clock=_FakeClock(1_700_002_000_000),
        settings=_make_settings(turn_threshold=1),
    )

    report = extractor.run_once(manual=False)
    assert report.status == "ok"
    assert report.applied_operations == 1
    assert len(llm.calls) == 2
    assert "只能引用读者原话" in llm.calls[1][1]
    pages, total = _wiki_pages(repo)
    assert total == 1
    assert pages[0].title == "周伯通的态度"
    evidence = repo.list_page_evidence(page_id=pages[0].id, version=pages[0].version)
    assert [item.message_id for item in evidence] == [user_id]
