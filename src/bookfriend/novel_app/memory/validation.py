"""B 输出严格校验器（Spec v2 §8.2 + V3 §4.2）。

纯函数、零网络、零文件 IO：只接受合法 JSON（或整段被 ```json 围栏完整包裹的 JSON），
逐条严格校验 action/scope/book_id/字段长度、V3 证据 msg_id 与重要度以及 explicit
保护，收集全部错误后一次性抛 `MemoryValidationError(errors)`，全有或全无，绝不部分执行。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from . import constants
from .repo import (
    BookPrompt,
    MemoryOperationInput,
    MemoryPoint,
    MemoryPointOperationInput,
    MemoryValidationError,
    ProfileItem,
    ProfileUpdateInput,
    PromptFeedbackInput,
    WikiPage,
)


@dataclass(frozen=True)
class ValidatedExtraction:
    operations: list[MemoryOperationInput]
    profile_updates: list[ProfileUpdateInput]
    prompt_feedback: PromptFeedbackInput | None
    memory_points: list[MemoryPointOperationInput] = field(default_factory=list)

_ACTIONS = frozenset({"create", "update", "retire"})
_SCOPES = frozenset({"user", "book"})
_INVALID_JSON_MESSAGE = "输出不是合法 JSON"


def parse_json_payload(raw_text: Any) -> Any:
    if not isinstance(raw_text, str):
        raise MemoryValidationError([_INVALID_JSON_MESSAGE])
    try:
        return json.loads(raw_text)
    except (json.JSONDecodeError, TypeError, ValueError):
        pass
    stripped = raw_text.strip()
    lines = stripped.splitlines()
    if (
        len(lines) >= 2
        and lines[0].strip() == "```json"
        and lines[-1].strip() == "```"
    ):
        inner = "\n".join(lines[1:-1])
        try:
            return json.loads(inner)
        except (json.JSONDecodeError, TypeError, ValueError):
            pass
    raise MemoryValidationError([_INVALID_JSON_MESSAGE])


def _check_required_text(
    errors: list[str],
    label: str,
    operation: dict[str, Any],
    field: str,
    max_chars: int,
) -> bool:
    value = operation.get(field)
    if not isinstance(value, str) or value.strip() == "":
        errors.append(f"{label}：{field} 必须是非空字符串")
        return False
    if len(value) > max_chars:
        errors.append(f"{label}：{field} 超过 {max_chars} 字符上限")
        return False
    return True


def _optional_text(operation: dict[str, Any], field: str) -> str | None:
    value = operation.get(field)
    return value if isinstance(value, str) else None


def _normalized_book_id(scope: str, book_id: Any) -> str | None:
    if scope == "user":
        return None
    return book_id if isinstance(book_id, str) else None


def _parse_evidence_message_ids(
    errors: list[str],
    label: str,
    operation: dict[str, Any],
    action: str,
    batch_message_ids: set[int] | None,
    reader_message_ids: set[int] | None = None,
) -> tuple[int, ...] | None:
    """校验 V3 `evidence_message_ids`；返回保序去重后的 tuple，出错返回 None。"""
    raw = operation.get("evidence_message_ids", [])
    if not isinstance(raw, list):
        errors.append(f"{label}：evidence_message_ids 必须是整数数组")
        return None
    ids: list[int] = []
    seen: set[int] = set()
    valid = True
    for element in raw:
        if type(element) is not int or element <= 0:
            errors.append(
                f"{label}：evidence_message_ids 的每个元素必须是正整数 msg_id"
            )
            valid = False
            continue
        if element in seen:
            errors.append(
                f"{label}：evidence_message_ids 不允许重复的 msg_id（{element}）"
            )
            valid = False
            continue
        seen.add(element)
        ids.append(element)
    if not valid:
        return None
    if batch_message_ids is not None:
        if action in ("create", "update") and not ids:
            errors.append(
                f"{label}：{action} 的 evidence_message_ids 必须非空，"
                "且只能引用本批对话的 msg_id"
            )
            return None
        out_of_batch = [msg_id for msg_id in ids if msg_id not in batch_message_ids]
        if out_of_batch:
            errors.append(
                f"{label}：evidence_message_ids 含本批对话之外的 msg_id"
            )
            return None
    if reader_message_ids is not None:
        non_reader = [msg_id for msg_id in ids if msg_id not in reader_message_ids]
        if non_reader:
            errors.append(
                f"{label}：evidence_message_ids 只能引用读者原话"
                f"（msg_id {non_reader[0]} 是书友消息，不作为证据）"
            )
            return None
    return tuple(ids)


def _parse_importance(
    errors: list[str], label: str, operation: dict[str, Any]
) -> int | None:
    """校验 V3 `importance`；键缺省返回 None，非法时记录错误并返回 None。"""
    if "importance" not in operation:
        return None
    value = operation["importance"]
    minimum = constants.WIKI_IMPORTANCE_MIN
    maximum = constants.WIKI_IMPORTANCE_MAX
    if type(value) is not int or not minimum <= value <= maximum:
        errors.append(f"{label}：importance 必须是 {minimum}–{maximum} 之间的整数")
        return None
    return value


def validate_extraction_output(
    raw_text: str,
    *,
    current_book_id: str | None,
    allowed_update_targets: dict[str, WikiPage],
    summary_max_chars: int,
    body_max_chars: int,
    title_max_chars: int,
    batch_message_ids: set[int] | None = None,
    reader_message_ids: set[int] | None = None,
    allowed_profile_items: dict[int, ProfileItem] | None = None,
    allowed_point_targets: dict[str, MemoryPoint] | None = None,
    current_book_prompt: BookPrompt | None = None,
) -> ValidatedExtraction:
    """严格校验 B 的单批输出（wiki 操作 + 画像更新 + 书本提示词反哺）；全有或全无。"""
    root = parse_json_payload(raw_text)
    if not isinstance(root, dict):
        raise MemoryValidationError(["输出根对象必须是 JSON 对象"])

    errors: list[str] = []
    schema_version = root.get("schema_version")
    if type(schema_version) is not int or schema_version != 1:
        errors.append("schema_version 必须是整数 1")
    operations_value = root.get("operations")
    if not isinstance(operations_value, list):
        errors.append("operations 必须是数组")
    if errors:
        raise MemoryValidationError(errors)

    results: list[MemoryOperationInput] = []
    seen_targets: set[str] = set()
    seen_creates: set[tuple[str, str | None, str]] = set()

    for index, operation in enumerate(operations_value, start=1):
        _validate_wiki_operation(
            errors,
            results,
            operation,
            index=index,
            current_book_id=current_book_id,
            allowed_update_targets=allowed_update_targets,
            batch_message_ids=batch_message_ids,
            reader_message_ids=reader_message_ids,
            title_max_chars=title_max_chars,
            summary_max_chars=summary_max_chars,
            body_max_chars=body_max_chars,
            seen_targets=seen_targets,
            seen_creates=seen_creates,
        )

    point_results = _validate_memory_points(
        errors,
        root,
        allowed_point_targets if allowed_point_targets is not None else {},
        current_book_id=current_book_id,
        batch_message_ids=batch_message_ids,
        reader_message_ids=reader_message_ids,
    )
    profile_results = _validate_profile_updates(
        errors,
        root,
        allowed_profile_items
        if allowed_profile_items is not None
        else {},
        batch_message_ids,
        reader_message_ids,
    )
    feedback = _validate_prompt_feedback(
        errors,
        root,
        current_book_id=current_book_id,
        current_book_prompt=current_book_prompt,
        batch_message_ids=batch_message_ids,
        reader_message_ids=reader_message_ids,
    )

    if errors:
        raise MemoryValidationError(errors)
    return ValidatedExtraction(
        operations=results,
        profile_updates=profile_results,
        prompt_feedback=feedback,
        memory_points=point_results,
    )


def _validate_wiki_operation(
    errors: list[str],
    results: list[MemoryOperationInput],
    operation: Any,
    *,
    index: int,
    current_book_id: str | None,
    allowed_update_targets: dict[str, WikiPage],
    batch_message_ids: set[int] | None,
    reader_message_ids: set[int] | None,
    title_max_chars: int,
    summary_max_chars: int,
    body_max_chars: int,
    seen_targets: set[str],
    seen_creates: set[tuple[str, str | None, str]],
) -> None:
    label = f"第 {index} 条操作"
    start_errors = len(errors)
    if not isinstance(operation, dict):
        errors.append(f"{label}必须是 JSON 对象")
        return

    action = operation.get("action")
    if not isinstance(action, str) or action not in _ACTIONS:
        errors.append(f"{label}：action 必须是 create/update/retire 之一")
        action = None

    scope = operation.get("scope")
    scope_valid = isinstance(scope, str) and scope in _SCOPES
    if not scope_valid:
        errors.append(f"{label}：scope 必须是 user 或 book 之一")

    raw_book_id = operation.get("book_id")
    if scope_valid and scope == "user" and raw_book_id is not None:
        errors.append(f"{label}：scope=user 时 book_id 必须为 null")
    if scope_valid and scope == "book":
        if not isinstance(current_book_id, str) or current_book_id.strip() == "":
            errors.append(
                f"{label}：当前批次没有 current_book_id，不允许 book 作用域操作"
            )
        elif raw_book_id != current_book_id:
            errors.append(f"{label}：scope=book 时 book_id 必须等于 current_book_id")

    if action is None or not scope_valid:
        return

    book_id = _normalized_book_id(scope, raw_book_id)
    evidence_ids = _parse_evidence_message_ids(
        errors, label, operation, action, batch_message_ids, reader_message_ids
    )
    importance = _parse_importance(errors, label, operation)

    if action == "create":
        _validate_create_wiki_operation(
            errors,
            results,
            operation,
            label=label,
            start_errors=start_errors,
            scope=scope,
            book_id=book_id,
            evidence_ids=evidence_ids,
            importance=importance,
            title_max_chars=title_max_chars,
            summary_max_chars=summary_max_chars,
            body_max_chars=body_max_chars,
            seen_creates=seen_creates,
        )
        return
    _validate_revision_wiki_operation(
        errors,
        results,
        operation,
        action=action,
        label=label,
        start_errors=start_errors,
        scope=scope,
        book_id=book_id,
        raw_book_id=raw_book_id,
        evidence_ids=evidence_ids,
        importance=importance,
        allowed_update_targets=allowed_update_targets,
        title_max_chars=title_max_chars,
        summary_max_chars=summary_max_chars,
        body_max_chars=body_max_chars,
        seen_targets=seen_targets,
    )


def _validate_create_wiki_operation(
    errors: list[str],
    results: list[MemoryOperationInput],
    operation: dict[str, Any],
    *,
    label: str,
    start_errors: int,
    scope: str,
    book_id: str | None,
    evidence_ids: list[int],
    importance: int | None,
    title_max_chars: int,
    summary_max_chars: int,
    body_max_chars: int,
    seen_creates: set[tuple[str, str | None, str]],
) -> None:
    target = operation.get("target_page_id")
    if target is not None:
        errors.append(f"{label}：create 的 target_page_id 必须为 null")
    fields_ok = True
    fields_ok = _check_required_text(
        errors, label, operation, "title", title_max_chars
    ) and fields_ok
    fields_ok = _check_required_text(
        errors, label, operation, "summary", summary_max_chars
    ) and fields_ok
    fields_ok = _check_required_text(
        errors, label, operation, "body_markdown", body_max_chars
    ) and fields_ok
    if target is None and fields_ok:
        create_key = (scope, book_id, operation["title"])
        if create_key in seen_creates:
            errors.append(
                f"{label}：同一批次不允许创建两条 (scope, book_id, title) 相同的页"
            )
        else:
            seen_creates.add(create_key)
    if len(errors) == start_errors:
        results.append(
            MemoryOperationInput(
                action="create",
                scope=scope,
                book_id=book_id,
                target_page_id=None,
                title=operation["title"],
                summary=operation["summary"],
                body_markdown=operation["body_markdown"],
                reason=_optional_text(operation, "reason"),
                evidence_message_ids=evidence_ids or (),
                importance=importance,
            )
        )


def _validate_revision_wiki_operation(
    errors: list[str],
    results: list[MemoryOperationInput],
    operation: dict[str, Any],
    *,
    action: str,
    label: str,
    start_errors: int,
    scope: str,
    book_id: str | None,
    raw_book_id: Any,
    evidence_ids: list[int],
    importance: int | None,
    allowed_update_targets: dict[str, WikiPage],
    title_max_chars: int,
    summary_max_chars: int,
    body_max_chars: int,
    seen_targets: set[str],
) -> None:
    target = operation.get("target_page_id")
    target_valid = isinstance(target, str) and target.strip() != ""
    if not target_valid:
        errors.append(f"{label}：{action} 的 target_page_id 必须是非空字符串")
    else:
        if target in seen_targets:
            errors.append(f"{label}：同一 target_page_id 在本批次中出现了多条操作")
        else:
            seen_targets.add(target)
        page = allowed_update_targets.get(target)
        if page is None:
            errors.append(f"{label}：target_page_id 不在本批候选页中，禁止 {action}")
        else:
            if page.origin == "explicit":
                errors.append(f"{label}：目标页为用户显式锁定页，禁止 {action}")
            if scope != page.scope or raw_book_id != page.book_id:
                errors.append(f"{label}：scope 与 book_id 必须与目标页原值保持一致")

    if action == "update":
        fields_ok = True
        fields_ok = _check_required_text(
            errors, label, operation, "title", title_max_chars
        ) and fields_ok
        fields_ok = _check_required_text(
            errors, label, operation, "summary", summary_max_chars
        ) and fields_ok
        fields_ok = _check_required_text(
            errors, label, operation, "body_markdown", body_max_chars
        ) and fields_ok
        if len(errors) == start_errors:
            results.append(
                MemoryOperationInput(
                    action="update",
                    scope=scope,
                    book_id=book_id,
                    target_page_id=target,
                    title=operation["title"],
                    summary=operation["summary"],
                    body_markdown=operation["body_markdown"],
                    reason=_optional_text(operation, "reason"),
                    evidence_message_ids=evidence_ids or (),
                    importance=importance,
                )
            )
        return

    reason = operation.get("reason")
    if not isinstance(reason, str) or reason.strip() == "":
        errors.append(f"{label}：retire 的 reason 必须是必填非空字符串")
    elif len(reason) > constants.B_RETIRE_REASON_MAX_CHARS:
        errors.append(
            f"{label}：retire 的 reason 超过 "
            f"{constants.B_RETIRE_REASON_MAX_CHARS} 字符上限"
        )
    if len(errors) == start_errors:
        results.append(
            MemoryOperationInput(
                action="retire",
                scope=scope,
                book_id=book_id,
                target_page_id=target,
                title=_optional_text(operation, "title"),
                summary=_optional_text(operation, "summary"),
                body_markdown=_optional_text(operation, "body_markdown"),
                reason=reason,
                evidence_message_ids=evidence_ids or (),
                importance=importance,
            )
        )


def _validate_memory_points(
    errors: list[str],
    root: dict[str, Any],
    allowed_point_targets: dict[str, MemoryPoint],
    *,
    current_book_id: str | None,
    batch_message_ids: set[int] | None,
    reader_message_ids: set[int] | None,
) -> list[MemoryPointOperationInput]:
    raw_points = root.get("memory_points", [])
    if raw_points is None:
        raw_points = []
    if not isinstance(raw_points, list):
        errors.append("memory_points 必须是数组")
        return []
    if len(raw_points) > constants.B_POINT_UPDATES_MAX:
        errors.append(f"memory_points 最多 {constants.B_POINT_UPDATES_MAX} 条")
        return []
    results: list[MemoryPointOperationInput] = []
    seen_targets: set[str] = set()
    seen_creates: set[tuple[str, str | None, str]] = set()
    for index, raw in enumerate(raw_points, start=1):
        _validate_memory_point_entry(
            errors,
            results,
            raw,
            index=index,
            allowed_point_targets=allowed_point_targets,
            current_book_id=current_book_id,
            batch_message_ids=batch_message_ids,
            reader_message_ids=reader_message_ids,
            seen_targets=seen_targets,
            seen_creates=seen_creates,
        )
    return results


def _validate_memory_point_entry(
    errors: list[str],
    results: list[MemoryPointOperationInput],
    raw: Any,
    *,
    index: int,
    allowed_point_targets: dict[str, MemoryPoint],
    current_book_id: str | None,
    batch_message_ids: set[int] | None,
    reader_message_ids: set[int] | None,
    seen_targets: set[str],
    seen_creates: set[tuple[str, str | None, str]],
) -> None:
    label = f"第 {index} 条记忆点操作"
    start_errors = len(errors)
    if not isinstance(raw, dict):
        errors.append(f"{label}必须是 JSON 对象")
        return
    action = raw.get("action")
    if action not in _ACTIONS:
        errors.append(f"{label}：action 必须是 create/update/retire 之一")
        return
    scope = raw.get("scope")
    scope_valid = isinstance(scope, str) and scope in _SCOPES
    if not scope_valid:
        errors.append(f"{label}：scope 必须是 user 或 book 之一")
        return
    raw_book_id = raw.get("book_id")
    if scope == "user" and raw_book_id is not None:
        errors.append(f"{label}：scope=user 时 book_id 必须为 null")
    if scope == "book":
        if not isinstance(current_book_id, str) or current_book_id.strip() == "":
            errors.append(
                f"{label}：当前批次没有 current_book_id，不允许 book 作用域记忆点"
            )
        elif raw_book_id != current_book_id:
            errors.append(f"{label}：scope=book 时 book_id 必须等于 current_book_id")
    book_id = _normalized_book_id(scope, raw_book_id)
    evidence_ids = _parse_evidence_message_ids(
        errors, label, raw, action, batch_message_ids, reader_message_ids
    )
    importance = _parse_importance(errors, label, raw)
    content = raw.get("content")
    if action in ("create", "update"):
        if not isinstance(content, str) or not content.strip():
            errors.append(f"{label}：content 必须是非空字符串")
        elif len(content) > constants.MEMORY_POINT_CONTENT_MAX_CHARS:
            errors.append(
                f"{label}：content 超过 {constants.MEMORY_POINT_CONTENT_MAX_CHARS} 字符上限"
            )
    if action == "create":
        _append_memory_point_create(
            errors,
            results,
            raw,
            label=label,
            start_errors=start_errors,
            scope=scope,
            book_id=book_id,
            content=content,
            evidence_ids=evidence_ids,
            importance=importance,
            seen_creates=seen_creates,
        )
        return
    _validate_memory_point_revision(
        errors,
        results,
        raw,
        action=action,
        label=label,
        start_errors=start_errors,
        scope=scope,
        book_id=book_id,
        raw_book_id=raw_book_id,
        content=content,
        evidence_ids=evidence_ids,
        importance=importance,
        allowed_point_targets=allowed_point_targets,
        seen_targets=seen_targets,
    )


def _append_memory_point_create(
    errors: list[str],
    results: list[MemoryPointOperationInput],
    raw: dict[str, Any],
    *,
    label: str,
    start_errors: int,
    scope: str,
    book_id: str | None,
    content: Any,
    evidence_ids: list[int],
    importance: int | None,
    seen_creates: set[tuple[str, str | None, str]],
) -> None:
    if raw.get("target_point_id") is not None:
        errors.append(f"{label}：create 的 target_point_id 必须为 null")
    elif isinstance(content, str) and content.strip():
        create_key = (scope, book_id, content.strip())
        if create_key in seen_creates:
            errors.append(f"{label}：同一批次不允许创建两条内容相同的记忆点")
        else:
            seen_creates.add(create_key)
    if len(errors) == start_errors:
        results.append(
            MemoryPointOperationInput(
                action="create",
                scope=scope,
                book_id=book_id,
                target_point_id=None,
                content=content,
                reason=_optional_text(raw, "reason"),
                evidence_message_ids=evidence_ids or (),
                importance=importance,
            )
        )


def _validate_memory_point_revision(
    errors: list[str],
    results: list[MemoryPointOperationInput],
    raw: dict[str, Any],
    *,
    action: str,
    label: str,
    start_errors: int,
    scope: str,
    book_id: str | None,
    raw_book_id: Any,
    content: Any,
    evidence_ids: list[int],
    importance: int | None,
    allowed_point_targets: dict[str, MemoryPoint],
    seen_targets: set[str],
) -> None:
    target = raw.get("target_point_id")
    if not isinstance(target, str) or not target.strip():
        errors.append(f"{label}：{action} 的 target_point_id 必须是非空字符串")
        return
    if target in seen_targets:
        errors.append(f"{label}：同一 target_point_id 在本批次中出现多条操作")
        return
    seen_targets.add(target)
    current_point = allowed_point_targets.get(target)
    if current_point is None or current_point.status != "active":
        errors.append(
            f"{label}：target_point_id 不在本批可更新的记忆点中，禁止 {action}"
        )
        return
    if scope != current_point.scope or raw_book_id != current_point.book_id:
        errors.append(f"{label}：scope 与 book_id 必须与目标记忆点原值保持一致")
    if action == "update":
        if len(errors) == start_errors:
            results.append(
                MemoryPointOperationInput(
                    action="update",
                    scope=scope,
                    book_id=book_id,
                    target_point_id=target,
                    content=content,
                    reason=_optional_text(raw, "reason"),
                    evidence_message_ids=evidence_ids or (),
                    importance=importance,
                )
            )
        return
    reason = raw.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        errors.append(f"{label}：retire 的 reason 必须是必填非空字符串")
    elif len(reason) > constants.B_RETIRE_REASON_MAX_CHARS:
        errors.append(f"{label}：retire 的 reason 超过字符上限")
    if len(errors) == start_errors:
        results.append(
            MemoryPointOperationInput(
                action="retire",
                scope=scope,
                book_id=book_id,
                target_point_id=target,
                content=content if isinstance(content, str) else None,
                reason=reason,
                evidence_message_ids=evidence_ids or (),
                importance=importance,
            )
        )


def _validate_profile_updates(
    errors: list[str],
    root: dict[str, Any],
    allowed_profile_items: dict[int, ProfileItem],
    batch_message_ids: set[int] | None,
    reader_message_ids: set[int] | None = None,
) -> list[ProfileUpdateInput]:
    raw_updates = root.get("profile_updates", [])
    if raw_updates is None:
        raw_updates = []
    if not isinstance(raw_updates, list):
        errors.append("profile_updates 必须是数组")
        return []
    if len(raw_updates) > constants.B_PROFILE_UPDATES_MAX:
        errors.append(
            f"profile_updates 最多 {constants.B_PROFILE_UPDATES_MAX} 条"
        )
        return []
    results: list[ProfileUpdateInput] = []
    seen_targets: set[int] = set()
    for index, raw in enumerate(raw_updates, start=1):
        label = f"第 {index} 条画像更新"
        start_errors = len(errors)
        if not isinstance(raw, dict):
            errors.append(f"{label}必须是 JSON 对象")
            continue
        action = raw.get("action")
        if action not in ("upsert", "retire"):
            errors.append(f"{label}：action 必须是 upsert 或 retire")
            continue
        target_raw = raw.get("target_item_id")
        target_id: int | None = None
        target_item: ProfileItem | None = None
        if target_raw is not None:
            if type(target_raw) is not int or target_raw <= 0:
                errors.append(f"{label}：target_item_id 必须是正整数")
            else:
                target_id = target_raw
                target_item = allowed_profile_items.get(target_id)
                if target_item is None or target_item.status != "active":
                    errors.append(f"{label}：target_item_id 不在当前可用画像条目中")
                else:
                    if target_item.origin == "explicit":
                        errors.append(f"{label}：显式画像条目禁止自动修改或废止")
                    if target_id in seen_targets:
                        errors.append(f"{label}：同一 target_item_id 在本批次中出现多次")
                    seen_targets.add(target_id)
        evidence_ids = _parse_evidence_message_ids(
            errors,
            label,
            {**raw, "evidence_message_ids": raw.get("evidence_message_ids", [])},
            "create" if action == "upsert" else "retire",
            batch_message_ids,
            reader_message_ids,
        )
        reason = raw.get("reason")
        if reason is not None and not isinstance(reason, str):
            errors.append(f"{label}：reason 必须是字符串")
        if isinstance(reason, str) and len(reason) > constants.B_RETIRE_REASON_MAX_CHARS:
            errors.append(f"{label}：reason 超过字符上限")
        if action == "retire":
            if target_id is None:
                errors.append(f"{label}：retire 必须指定 target_item_id")
            if not isinstance(reason, str) or not reason.strip():
                errors.append(f"{label}：retire 的 reason 必须是必填非空字符串")
            if len(errors) == start_errors and target_item is not None:
                results.append(
                    ProfileUpdateInput(
                        action="retire",
                        target_item_id=target_id,
                        category=target_item.category,
                        content=target_item.content,
                        importance=target_item.importance,
                        reason=reason,
                        evidence_message_ids=evidence_ids or (),
                        expected_version=target_item.version,
                    )
                )
            continue
        category = raw.get("category")
        if category not in constants.PROFILE_CATEGORIES:
            errors.append(
                f"{label}：category 必须是 {'/'.join(constants.PROFILE_CATEGORIES)} 之一"
            )
        content = raw.get("content")
        if not isinstance(content, str) or not content.strip():
            errors.append(f"{label}：content 必须是非空字符串")
        elif len(content) > constants.PROFILE_ITEM_MAX_CHARS:
            errors.append(f"{label}：content 超过字符上限")
        importance_raw = raw.get("importance")
        importance: int | None = None
        if importance_raw is not None:
            if (
                type(importance_raw) is not int
                or not constants.WIKI_IMPORTANCE_MIN
                <= importance_raw
                <= constants.WIKI_IMPORTANCE_MAX
            ):
                errors.append(f"{label}：importance 必须是 1–5 的整数")
            else:
                importance = importance_raw
        elif target_item is not None:
            importance = target_item.importance
        if len(errors) == start_errors:
            results.append(
                ProfileUpdateInput(
                    action="upsert",
                    target_item_id=target_id,
                    category=category,
                    content=content,
                    importance=importance,
                    reason=reason if isinstance(reason, str) else None,
                    evidence_message_ids=evidence_ids or (),
                    expected_version=target_item.version if target_item else None,
                )
            )
    return results


def _validate_prompt_feedback(
    errors: list[str],
    root: dict[str, Any],
    *,
    current_book_id: str | None,
    current_book_prompt: BookPrompt | None,
    batch_message_ids: set[int] | None,
    reader_message_ids: set[int] | None = None,
) -> PromptFeedbackInput | None:
    raw = root.get("prompt_feedback")
    if raw is None:
        return None
    label = "prompt_feedback"
    if not isinstance(raw, dict):
        errors.append(f"{label} 必须是 JSON 对象")
        return None
    should_update = raw.get("should_update")
    if not isinstance(should_update, bool):
        errors.append(f"{label}：should_update 必须是布尔值")
        return None
    reason = raw.get("reason", "")
    if not isinstance(reason, str):
        errors.append(f"{label}：reason 必须是字符串")
        reason = ""
    elif not reason.strip():
        errors.append(f"{label}：reason 不能为空（无论是否更新都要说明原因）")
    elif len(reason) > constants.B_RETIRE_REASON_MAX_CHARS:
        errors.append(f"{label}：reason 超过字符上限")
    new_prompt = raw.get("new_prompt")
    evidence_ids = _parse_evidence_message_ids(
        errors,
        label,
        {
            "evidence_message_ids": raw.get("evidence_message_ids", []),
        },
        "create" if should_update else "retire",
        batch_message_ids,
        reader_message_ids,
    )
    if not should_update:
        if new_prompt not in (None, ""):
            errors.append(f"{label}：should_update=false 时 new_prompt 必须为 null")
        return PromptFeedbackInput(
            should_update=False,
            book_id=current_book_id,
            new_prompt=None,
            reason=reason,
            evidence_message_ids=(),
            expected_version=None,
        )
    if not isinstance(current_book_id, str) or not current_book_id.strip():
        errors.append(f"{label}：当前没有绑定书籍，不能更新书本提示词")
    if not isinstance(new_prompt, str) or not new_prompt.strip():
        errors.append(f"{label}：should_update=true 时 new_prompt 必须是非空字符串")
    elif len(new_prompt) > constants.BOOK_PROMPT_MAX_CHARS:
        errors.append(
            f"{label}：new_prompt 超过 {constants.BOOK_PROMPT_MAX_CHARS} 字符上限"
        )
    elif (
        current_book_prompt is not None
        and new_prompt.strip() == current_book_prompt.prompt.strip()
    ):
        errors.append(f"{label}：new_prompt 与当前书本提示词没有实质变化")
    expected_version = current_book_prompt.version if current_book_prompt else 0
    return PromptFeedbackInput(
        should_update=True,
        book_id=current_book_id,
        new_prompt=new_prompt if isinstance(new_prompt, str) else None,
        reason=reason,
        evidence_message_ids=evidence_ids or (),
        expected_version=expected_version,
    )


def validate_batch_output(
    raw_text: str,
    *,
    current_book_id: str | None,
    allowed_update_targets: dict[str, WikiPage],
    summary_max_chars: int,
    body_max_chars: int,
    title_max_chars: int,
    batch_message_ids: set[int] | None = None,
    reader_message_ids: set[int] | None = None,
) -> list[MemoryOperationInput]:
    """兼容入口：仅返回 wiki 操作列表。"""
    return validate_extraction_output(
        raw_text,
        current_book_id=current_book_id,
        allowed_update_targets=allowed_update_targets,
        summary_max_chars=summary_max_chars,
        body_max_chars=body_max_chars,
        title_max_chars=title_max_chars,
        batch_message_ids=batch_message_ids,
        reader_message_ids=reader_message_ids,
    ).operations


__all__ = [
    "ValidatedExtraction",
    "parse_json_payload",
    "validate_batch_output",
    "validate_extraction_output",
]
