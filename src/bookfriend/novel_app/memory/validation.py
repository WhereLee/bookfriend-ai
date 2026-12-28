"""B 输出严格校验器（Spec v2 §8.2 + V3 §4.2）。

纯函数、零网络、零文件 IO：只接受合法 JSON（或整段被 ```json 围栏完整包裹的 JSON），
逐条严格校验 action/scope/book_id/字段长度、V3 证据 msg_id 与重要度以及 explicit
保护，收集全部错误后一次性抛 `MemoryValidationError(errors)`，全有或全无，绝不部分执行。
"""

from __future__ import annotations

import json
from typing import Any

from . import constants
from .repo import MemoryOperationInput, MemoryValidationError, WikiPage

_ACTIONS = frozenset({"create", "update", "retire"})
_SCOPES = frozenset({"user", "book"})
_INVALID_JSON_MESSAGE = "输出不是合法 JSON"


def _parse_json(raw_text: Any) -> Any:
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


def validate_batch_output(
    raw_text: str,
    *,
    current_book_id: str | None,
    allowed_update_targets: dict[str, WikiPage],
    summary_max_chars: int,
    body_max_chars: int,
    title_max_chars: int,
    batch_message_ids: set[int] | None = None,
) -> list[MemoryOperationInput]:
    """严格校验 B 的单批输出；任何错误整批拒绝并抛出全部原因。"""
    root = _parse_json(raw_text)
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
        label = f"第 {index} 条操作"
        start_errors = len(errors)
        if not isinstance(operation, dict):
            errors.append(f"{label}必须是 JSON 对象")
            continue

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
                errors.append(f"{label}：当前批次没有 current_book_id，不允许 book 作用域操作")
            elif raw_book_id != current_book_id:
                errors.append(f"{label}：scope=book 时 book_id 必须等于 current_book_id")

        if action is None or not scope_valid:
            continue

        book_id = _normalized_book_id(scope, raw_book_id)
        evidence_ids = _parse_evidence_message_ids(
            errors, label, operation, action, batch_message_ids
        )
        importance = _parse_importance(errors, label, operation)

        if action == "create":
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
            continue

        if action in ("update", "retire"):
            target = operation.get("target_page_id")
            target_valid = isinstance(target, str) and target.strip() != ""
            if not target_valid:
                errors.append(f"{label}：{action} 的 target_page_id 必须是非空字符串")
            else:
                if target in seen_targets:
                    errors.append(
                        f"{label}：同一 target_page_id 在本批次中出现了多条操作"
                    )
                else:
                    seen_targets.add(target)
                page = allowed_update_targets.get(target)
                if page is None:
                    errors.append(
                        f"{label}：target_page_id 不在本批候选页中，禁止 {action}"
                    )
                else:
                    if page.origin == "explicit":
                        errors.append(
                            f"{label}：目标页为用户显式锁定页，禁止 {action}"
                        )
                    if scope != page.scope or raw_book_id != page.book_id:
                        errors.append(
                            f"{label}：scope 与 book_id 必须与目标页原值保持一致"
                        )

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
                continue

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

    if errors:
        raise MemoryValidationError(errors)
    return results


__all__ = ["validate_batch_output"]
