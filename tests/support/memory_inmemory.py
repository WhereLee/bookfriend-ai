"""测试替身：记忆仓储的纯内存参考实现。

从 `bookfriend.novel_app.memory.repo` 迁出，仅供单测与语义契约使用，生产代码不得导入。
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import replace

from bookfriend.novel_app.memory import constants
from bookfriend.novel_app.memory.repo import (
    MemoryRepoConflictError,
    MemoryRepoProtectedError,
    MemoryPageNotFoundError,
    MemoryPointNotFoundError,
    DialogueMessageInput,
    IngestCursorState,
    DialogueMessage,
    WikiPage,
    WikiRevision,
    MemoryOperationInput,
    BookPrompt,
    BookPromptRevision,
    ProfileItem,
    ProfileUpdateInput,
    MemoryPoint,
    MemoryPointRevision,
    MemoryPointEvidence,
    MemoryPointOperationInput,
    PromptFeedbackInput,
    ExtractJob,
    MemoryEvidence,
    _evidence_quote,
    _validate_wiki_scope,
    _wiki_page_in_scope,
    _wiki_page_status_allowed,
    _is_strict_int,
    _validate_admin_scope_and_book,
    _validate_admin_list_params,
    _validate_admin_merge_request,
)


def _page_order_key(page: WikiPage) -> tuple[int, str]:
    return (-page.updated_at_ms, page.id)


def _revision_order_key(revision: WikiRevision) -> tuple[int, int, str]:
    return (-revision.created_at_ms, -revision.version, revision.page_id)


class InMemoryMemoryRepo:
    """纯 Python 内存存储，语义与 SqliteMemoryRepo 完全一致。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._next_message_id = 1
        self._messages: dict[int, DialogueMessage] = {}
        self._seen_message_keys: set[tuple[str, int]] = set()
        self._cursor_states: dict[str, IngestCursorState] = {}
        self._pages: dict[str, WikiPage] = {}
        self._revisions: list[WikiRevision] = []
        self._evidence: list[MemoryEvidence] = []
        self._book_prompts: dict[str, BookPrompt] = {}
        self._book_prompt_revisions: list[BookPromptRevision] = []
        self._profile_items: dict[int, ProfileItem] = {}
        self._next_profile_id = 1
        self._profile_revisions: list[tuple[int, int, str, str, str, str, int, str, int]] = []
        self._profile_evidence: list[tuple[int, int, int, str, int]] = []
        self._points: dict[str, MemoryPoint] = {}
        self._point_revisions: list[MemoryPointRevision] = []
        self._point_evidence: list[MemoryPointEvidence] = []
        self._deleted_sessions: set[str] = set()
        self._extract_jobs: list[ExtractJob] = []
        self._next_job_id = 1

    # ---- 1. 对账与游标 ----

    def get_ingest_cursor(self, session_id: str) -> int:
        with self._lock:
            state = self._cursor_states.get(session_id)
            return -1 if state is None else state.last_seq

    def get_ingest_cursor_state(self, session_id: str) -> IngestCursorState:
        with self._lock:
            return self._cursor_states.get(session_id, IngestCursorState())

    def commit_ingest_batch(
        self,
        *,
        session_id: str,
        book_id: str | None,
        rows: list[DialogueMessageInput],
        next_last_seq: int,
        byte_offset: int,
        turn_counter: int,
        now_ms: int,
    ) -> int:
        del now_ms
        inserted = 0
        with self._lock:
            for row in rows:
                key = (row.session_id, row.seq)
                if key in self._seen_message_keys:
                    continue
                self._seen_message_keys.add(key)
                message_id = self._next_message_id
                self._next_message_id += 1
                self._messages[message_id] = DialogueMessage(
                    id=message_id,
                    session_id=row.session_id,
                    seq=row.seq,
                    book_id=row.book_id,
                    turn_index=row.turn_index,
                    role=row.role,
                    kind=row.kind,
                    content=row.content,
                    created_at_ms=row.created_at_ms,
                    memory_processed=0,
                )
                inserted += 1
            previous = self._cursor_states.get(session_id, IngestCursorState())
            self._cursor_states[session_id] = IngestCursorState(
                last_seq=max(previous.last_seq, next_last_seq),
                byte_offset=byte_offset,
                turn_counter=turn_counter,
                book_id=book_id,
            )
            return inserted

    # ---- 2. B 组批读取与原子提交 ----

    def count_unprocessed_closed_turns(self) -> dict[str | None, int]:
        with self._lock:
            turns: dict[str | None, set[tuple[str, int]]] = {}
            for message in self._messages.values():
                if message.memory_processed != 0:
                    continue
                if message.kind not in ("user", "reply"):
                    continue
                if message.session_id in self._deleted_sessions:
                    continue
                bucket = turns.setdefault(message.book_id, set())
                bucket.add((message.session_id, message.turn_index))
            return {
                book_id: len(keys)
                for book_id, keys in turns.items()
                if keys
            }

    def fetch_unprocessed_batch(
        self,
        *,
        book_id: str | None,
        max_messages: int,
        max_dialogue_chars: int,
        context_per_message_chars: int,
    ) -> list[DialogueMessage]:
        del context_per_message_chars
        with self._lock:
            rows = [
                message
                for message in self._messages.values()
                if message.memory_processed == 0
                and message.book_id == book_id
                and message.session_id not in self._deleted_sessions
            ]
        rows.sort(key=lambda m: (m.turn_index, m.session_id, m.seq))
        groups: list[list[DialogueMessage]] = []
        for message in rows:
            if groups:
                last = groups[-1]
                if (
                    last[0].session_id == message.session_id
                    and last[0].turn_index == message.turn_index
                ):
                    last.append(message)
                    continue
            groups.append([message])
        batch: list[DialogueMessage] = []
        batch_chars = 0
        for group in groups:
            group_chars = sum(len(message.content) for message in group)
            if batch:
                if len(batch) + len(group) > max_messages:
                    break
                if batch_chars + group_chars > max_dialogue_chars:
                    break
            batch.extend(group)
            batch_chars += group_chars
        return batch

    def _collect_profile_evidence(
        self,
        raw_ids: tuple[int, ...] | list[int],
        item_id: int,
        version: int,
        now_ms: int,
        sink: list[tuple[int, int, int, str, int]],
        messages: dict[int, DialogueMessage] | None = None,
    ) -> None:
        source = messages if messages is not None else self._messages
        for message_id in dict.fromkeys(raw_ids):
            message = source.get(message_id)
            if message is None:
                raise MemoryRepoConflictError("画像证据引用的对话消息不存在")
            sink.append((item_id, version, message_id, _evidence_quote(message.content), now_ms))

    def apply_extraction_result(
        self,
        *,
        operations: list[MemoryOperationInput],
        expected_versions: dict[str, int],
        message_ids_to_mark: list[int],
        prompt_version: str,
        now_ms: int,
        profile_updates: list[ProfileUpdateInput] | None = None,
        prompt_feedback: PromptFeedbackInput | None = None,
        point_operations: list[MemoryPointOperationInput] | None = None,
        expected_point_versions: dict[str, int] | None = None,
    ) -> list[WikiPage]:
        del prompt_version
        expected = dict(expected_versions)
        expected_points = dict(expected_point_versions or {})
        unique_ids = list(dict.fromkeys(message_ids_to_mark))
        with self._lock:
            working_pages = dict(self._pages)
            new_revisions: list[WikiRevision] = []
            new_evidence: list[MemoryEvidence] = []
            result_pages: list[WikiPage] = []
            working_profile = dict(self._profile_items)
            next_profile_id = self._next_profile_id
            new_profile_revisions: list[tuple[int, int, str, str, str, str, int, str, int]] = []
            new_profile_evidence: list[tuple[int, int, int, str, int]] = []
            working_prompts = dict(self._book_prompts)
            new_prompt_revisions = list(self._book_prompt_revisions)
            working_points = dict(self._points)
            new_point_revisions: list[MemoryPointRevision] = []
            new_point_evidence: list[MemoryPointEvidence] = []
            result_points: list[MemoryPoint] = []

            def collect_point_evidence(
                point_id: str,
                version: int,
                raw_message_ids: tuple[int, ...] | list[int],
            ) -> None:
                for message_id in dict.fromkeys(raw_message_ids):
                    message = self._messages.get(message_id)
                    if message is None:
                        raise MemoryRepoConflictError("记忆点证据引用的对话消息不存在")
                    new_point_evidence.append(
                        MemoryPointEvidence(
                            point_id=point_id,
                            version=version,
                            message_id=message_id,
                            quote=_evidence_quote(message.content),
                            created_at_ms=now_ms,
                        )
                    )

            def collect_evidence(
                page_id: str,
                version: int,
                raw_message_ids: tuple[int, ...] | list[int],
            ) -> None:
                for message_id in dict.fromkeys(raw_message_ids):
                    message = self._messages.get(message_id)
                    if message is None:
                        raise MemoryRepoConflictError("证据引用的对话消息不存在")
                    new_evidence.append(
                        MemoryEvidence(
                            page_id=page_id,
                            version=version,
                            message_id=message_id,
                            quote=_evidence_quote(message.content),
                            created_at_ms=now_ms,
                        )
                    )

            for operation in operations:
                action = operation.action
                if action == "create":
                    if operation.scope == "user":
                        if operation.book_id is not None:
                            raise MemoryRepoConflictError("user 作用域记忆页不能绑定 book_id")
                        book_id: str | None = None
                    elif operation.scope == "book":
                        if not isinstance(operation.book_id, str) or not operation.book_id:
                            raise MemoryRepoConflictError("book 作用域记忆页必须提供 book_id")
                        book_id = operation.book_id
                    else:
                        raise MemoryRepoConflictError("未知的记忆作用域")
                    page_id = uuid.uuid4().hex
                    while page_id in working_pages:
                        page_id = uuid.uuid4().hex
                    importance = (
                        operation.importance
                        if operation.importance is not None
                        else constants.WIKI_IMPORTANCE_DEFAULT
                    )
                    page = WikiPage(
                        id=page_id,
                        scope=operation.scope,
                        book_id=book_id,
                        title=operation.title or "",
                        summary=operation.summary or "",
                        body_markdown=operation.body_markdown or "",
                        origin="auto",
                        status="active",
                        version=1,
                        created_at_ms=now_ms,
                        updated_at_ms=now_ms,
                        importance=importance,
                        access_count=0,
                        last_accessed_at_ms=None,
                    )
                    working_pages[page_id] = page
                    new_revisions.append(
                        WikiRevision(
                            page_id=page_id,
                            version=1,
                            action="create",
                            actor="b_auto",
                            snapshot_title=page.title,
                            snapshot_summary=page.summary,
                            snapshot_body=page.body_markdown,
                            reason="",
                            created_at_ms=now_ms,
                        )
                    )
                    collect_evidence(page_id, 1, operation.evidence_message_ids)
                    result_pages.append(page)
                    continue
                if action not in ("update", "retire"):
                    raise MemoryRepoConflictError("未知的记忆操作类型")
                target_id = operation.target_page_id
                current = working_pages.get(target_id) if target_id else None
                if current is None or current.status != "active":
                    raise MemoryRepoConflictError("目标记忆页不存在或已废止")
                if current.origin == "explicit":
                    raise MemoryRepoProtectedError("用户显式记忆页不允许自动修改或废止")
                expected_version = expected.get(target_id) if target_id else None
                if expected_version is None or current.version != expected_version:
                    raise MemoryRepoConflictError("目标记忆页版本已变化")
                if operation.scope != current.scope or operation.book_id != current.book_id:
                    raise MemoryRepoConflictError("目标记忆页作用域与请求不一致")
                if action == "update":
                    importance = (
                        operation.importance
                        if operation.importance is not None
                        else current.importance
                    )
                    updated = replace(
                        current,
                        title=operation.title or "",
                        summary=operation.summary or "",
                        body_markdown=operation.body_markdown or "",
                        importance=importance,
                        version=current.version + 1,
                        updated_at_ms=now_ms,
                    )
                    new_revisions.append(
                        WikiRevision(
                            page_id=current.id,
                            version=updated.version,
                            action="update",
                            actor="b_auto",
                            snapshot_title=updated.title,
                            snapshot_summary=updated.summary,
                            snapshot_body=updated.body_markdown,
                            reason="",
                            created_at_ms=now_ms,
                        )
                    )
                else:
                    updated = replace(
                        current,
                        status="retired",
                        version=current.version + 1,
                        updated_at_ms=now_ms,
                    )
                    new_revisions.append(
                        WikiRevision(
                            page_id=current.id,
                            version=updated.version,
                            action="retire",
                            actor="b_auto",
                            snapshot_title=current.title,
                            snapshot_summary=current.summary,
                            snapshot_body=current.body_markdown,
                            reason=operation.reason or "",
                            created_at_ms=now_ms,
                        )
                    )
                collect_evidence(current.id, updated.version, operation.evidence_message_ids)
                working_pages[current.id] = updated
                result_pages.append(updated)

            for point_op in point_operations or []:
                action = point_op.action
                scope = point_op.scope
                if scope == "user":
                    if point_op.book_id is not None:
                        raise MemoryRepoConflictError("user 作用域记忆点不能绑定 book_id")
                    normalized_book_id: str | None = None
                elif scope == "book":
                    if not isinstance(point_op.book_id, str) or not point_op.book_id:
                        raise MemoryRepoConflictError("book 作用域记忆点必须提供 book_id")
                    normalized_book_id = point_op.book_id
                else:
                    raise MemoryRepoConflictError("未知的记忆点作用域")
                if action == "create":
                    if point_op.target_point_id is not None:
                        raise MemoryRepoConflictError("create 的 target_point_id 必须为空")
                    content = point_op.content or ""
                    if not content.strip():
                        raise MemoryRepoConflictError("记忆点内容不能为空")
                    if len(content) > constants.MEMORY_POINT_CONTENT_MAX_CHARS:
                        raise MemoryRepoConflictError("记忆点内容超过长度上限")
                    point_id = uuid.uuid4().hex
                    while point_id in working_points:
                        point_id = uuid.uuid4().hex
                    importance = (
                        point_op.importance
                        if point_op.importance is not None
                        else constants.WIKI_IMPORTANCE_DEFAULT
                    )
                    point = MemoryPoint(
                        id=point_id,
                        scope=scope,
                        book_id=normalized_book_id,
                        content=content,
                        importance=importance,
                        status="active",
                        version=1,
                        created_at_ms=now_ms,
                        updated_at_ms=now_ms,
                        access_count=0,
                        last_accessed_at_ms=None,
                    )
                    working_points[point_id] = point
                    new_point_revisions.append(
                        MemoryPointRevision(
                            point_id=point_id,
                            version=1,
                            action="create",
                            actor="b_auto",
                            snapshot_content=content,
                            snapshot_importance=importance,
                            reason="",
                            created_at_ms=now_ms,
                        )
                    )
                    collect_point_evidence(point_id, 1, point_op.evidence_message_ids)
                    result_points.append(point)
                    continue
                if action not in ("update", "retire"):
                    raise MemoryRepoConflictError("未知的记忆点操作类型")
                target_id = point_op.target_point_id
                current_point = working_points.get(target_id) if target_id else None
                if current_point is None or current_point.status != "active":
                    raise MemoryRepoConflictError("目标记忆点不存在或已失效")
                expected_version = expected_points.get(target_id) if target_id else None
                if expected_version is None or current_point.version != expected_version:
                    raise MemoryRepoConflictError("目标记忆点版本已变化")
                if (
                    point_op.scope != current_point.scope
                    or point_op.book_id != current_point.book_id
                ):
                    raise MemoryRepoConflictError("目标记忆点作用域与请求不一致")
                new_version = current_point.version + 1
                if action == "update":
                    content = point_op.content or ""
                    if not content.strip():
                        raise MemoryRepoConflictError("记忆点内容不能为空")
                    if len(content) > constants.MEMORY_POINT_CONTENT_MAX_CHARS:
                        raise MemoryRepoConflictError("记忆点内容超过长度上限")
                    importance = (
                        point_op.importance
                        if point_op.importance is not None
                        else current_point.importance
                    )
                    updated_point = replace(
                        current_point,
                        content=content,
                        importance=importance,
                        version=new_version,
                        updated_at_ms=now_ms,
                    )
                    new_point_revisions.append(
                        MemoryPointRevision(
                            point_id=current_point.id,
                            version=new_version,
                            action="update",
                            actor="b_auto",
                            snapshot_content=content,
                            snapshot_importance=importance,
                            reason="",
                            created_at_ms=now_ms,
                        )
                    )
                else:
                    reason = point_op.reason or ""
                    if not reason.strip():
                        raise MemoryRepoConflictError("retire 必须提供原因")
                    updated_point = replace(
                        current_point,
                        status="retired",
                        version=new_version,
                        updated_at_ms=now_ms,
                    )
                    new_point_revisions.append(
                        MemoryPointRevision(
                            point_id=current_point.id,
                            version=new_version,
                            action="retire",
                            actor="b_auto",
                            snapshot_content=current_point.content,
                            snapshot_importance=current_point.importance,
                            reason=reason,
                            created_at_ms=now_ms,
                        )
                    )
                collect_point_evidence(
                    current_point.id, new_version, point_op.evidence_message_ids
                )
                working_points[current_point.id] = updated_point
                result_points.append(updated_point)

            for update in profile_updates or []:
                if update.action == "retire":
                    if update.target_item_id is None:
                        raise MemoryRepoConflictError("retire 必须指定目标画像条目")
                    current_item = working_profile.get(update.target_item_id)
                    if current_item is None or current_item.status != "active":
                        raise MemoryRepoConflictError("目标画像条目不存在或已失效")
                    if current_item.origin == "explicit":
                        raise MemoryRepoProtectedError("显式画像条目不允许自动修改")
                    if (
                        update.expected_version is not None
                        and current_item.version != update.expected_version
                    ):
                        raise MemoryRepoConflictError("目标画像条目版本已变化")
                    retired = replace(
                        current_item,
                        status="retired",
                        version=current_item.version + 1,
                        updated_at_ms=now_ms,
                    )
                    working_profile[current_item.id] = retired
                    new_profile_revisions.append(
                        (
                            current_item.id,
                            retired.version,
                            "retire",
                            "b_auto",
                            current_item.category,
                            current_item.content,
                            current_item.importance,
                            update.reason or "",
                            now_ms,
                        )
                    )
                    self._collect_profile_evidence(
                        update.evidence_message_ids,
                        retired.id,
                        retired.version,
                        now_ms,
                        new_profile_evidence,
                    )
                    continue
                if update.action != "upsert":
                    raise MemoryRepoConflictError("未知的画像更新动作")
                category = update.category
                if category not in constants.PROFILE_CATEGORIES:
                    raise MemoryRepoConflictError("画像条目的类别非法")
                content = update.content or ""
                if not content.strip():
                    raise MemoryRepoConflictError("画像条目内容不能为空")
                importance = (
                    update.importance
                    if update.importance is not None
                    else constants.WIKI_IMPORTANCE_DEFAULT
                )
                if update.target_item_id is None:
                    if len(working_profile) >= constants.PROFILE_ITEMS_MAX:
                        raise MemoryRepoConflictError("用户画像条目数量已达上限")
                    new_id = next_profile_id
                    next_profile_id += 1
                    item = ProfileItem(
                        id=new_id,
                        category=category,
                        content=content,
                        importance=importance,
                        origin="auto",
                        status="active",
                        version=1,
                        access_count=0,
                        last_accessed_at_ms=None,
                        created_at_ms=now_ms,
                        updated_at_ms=now_ms,
                    )
                    working_profile[new_id] = item
                    new_profile_revisions.append(
                        (
                            new_id,
                            1,
                            "create",
                            "b_auto",
                            category,
                            content,
                            importance,
                            update.reason or "",
                            now_ms,
                        )
                    )
                    action_version = 1
                    target_id = new_id
                else:
                    existing_item = working_profile.get(update.target_item_id)
                    if existing_item is None or existing_item.status != "active":
                        raise MemoryRepoConflictError("目标画像条目不存在或已失效")
                    if existing_item.origin == "explicit":
                        raise MemoryRepoProtectedError("显式画像条目不允许自动修改")
                    if (
                        update.expected_version is not None
                        and existing_item.version != update.expected_version
                    ):
                        raise MemoryRepoConflictError("目标画像条目版本已变化")
                    item = replace(
                        existing_item,
                        category=category,
                        content=content,
                        importance=importance,
                        version=existing_item.version + 1,
                        updated_at_ms=now_ms,
                    )
                    working_profile[item.id] = item
                    new_profile_revisions.append(
                        (
                            item.id,
                            item.version,
                            "update",
                            "b_auto",
                            category,
                            content,
                            importance,
                            update.reason or "",
                            now_ms,
                        )
                    )
                    action_version = item.version
                    target_id = item.id
                self._collect_profile_evidence(
                    update.evidence_message_ids,
                    target_id,
                    action_version,
                    now_ms,
                    new_profile_evidence,
                )

            if prompt_feedback is not None and prompt_feedback.should_update:
                feedback_book = prompt_feedback.book_id
                if not isinstance(feedback_book, str) or not feedback_book.strip():
                    raise MemoryRepoConflictError("书本提示词更新缺少 book_id")
                new_text = prompt_feedback.new_prompt or ""
                if not new_text.strip():
                    raise MemoryRepoConflictError("书本提示词更新内容不能为空")
                if len(new_text) > constants.BOOK_PROMPT_MAX_CHARS:
                    raise MemoryRepoConflictError("书本提示词超过长度上限")
                current_prompt = working_prompts.get(feedback_book)
                current_version = current_prompt.version if current_prompt else 0
                if prompt_feedback.expected_version is None or current_version != prompt_feedback.expected_version:
                    raise MemoryRepoConflictError("书本提示词版本已变化")
                if current_prompt is not None and current_prompt.prompt.strip() == new_text.strip():
                    raise MemoryRepoConflictError("书本提示词没有实质变化")
                next_version = current_version + 1
                updated_prompt = BookPrompt(
                    book_id=feedback_book,
                    prompt=new_text,
                    version=next_version,
                    updated_at_ms=now_ms,
                    updated_by="auto_feedback",
                    reason=prompt_feedback.reason,
                )
                working_prompts[feedback_book] = updated_prompt
                new_prompt_revisions.append(
                    BookPromptRevision(
                        book_id=feedback_book,
                        version=next_version,
                        prompt=new_text,
                        reason=prompt_feedback.reason,
                        actor="b_auto",
                        created_at_ms=now_ms,
                        evidence_message_ids=tuple(prompt_feedback.evidence_message_ids),
                    )
                )
                for message_id in prompt_feedback.evidence_message_ids:
                    if message_id not in self._messages:
                        raise MemoryRepoConflictError("提示词证据引用的对话消息不存在")

            for message_id in unique_ids:
                if message_id not in self._messages:
                    raise MemoryRepoConflictError("要标记的对话消息不存在")
            for message_id in unique_ids:
                message = self._messages[message_id]
                if message.memory_processed == 0:
                    self._messages[message_id] = replace(message, memory_processed=1)
            self._pages = working_pages
            self._revisions.extend(new_revisions)
            self._evidence.extend(new_evidence)
            self._profile_items = working_profile
            self._next_profile_id = next_profile_id
            self._profile_revisions.extend(new_profile_revisions)
            self._profile_evidence.extend(new_profile_evidence)
            self._book_prompts = working_prompts
            self._book_prompt_revisions = new_prompt_revisions
            self._points = working_points
            self._point_revisions.extend(new_point_revisions)
            self._point_evidence.extend(new_point_evidence)
            return result_pages

    # ---- 2b. 书本提示词、用户画像、任务与清理（内存实现） ----

    def list_profile_items(self, *, status: str = "active") -> list[ProfileItem]:
        with self._lock:
            items = [item for item in self._profile_items.values() if item.status == status]
        items.sort(key=lambda item: (-item.importance, -item.updated_at_ms, item.id))
        return items

    def get_book_prompt(self, book_id: str) -> BookPrompt | None:
        with self._lock:
            return self._book_prompts.get(book_id)

    def list_book_prompt_revisions(self, book_id: str) -> list[BookPromptRevision]:
        with self._lock:
            rows = [rev for rev in self._book_prompt_revisions if rev.book_id == book_id]
        rows.sort(key=lambda rev: rev.version, reverse=True)
        return rows

    def revert_book_prompt(self, book_id: str, version: int, *, now_ms: int) -> BookPrompt:
        with self._lock:
            current = self._book_prompts.get(book_id)
            target = next(
                (
                    rev
                    for rev in self._book_prompt_revisions
                    if rev.book_id == book_id and rev.version == version
                ),
                None,
            )
            if current is None or target is None:
                raise MemoryRepoConflictError("书本提示词或目标版本不存在")
            next_version = current.version + 1
            updated = BookPrompt(
                book_id=book_id,
                prompt=target.prompt,
                version=next_version,
                updated_at_ms=now_ms,
                updated_by="manual",
                reason=f"回退到版本 {version}",
            )
            self._book_prompts[book_id] = updated
            self._book_prompt_revisions.append(
                BookPromptRevision(
                    book_id=book_id,
                    version=next_version,
                    prompt=target.prompt,
                    reason=f"回退到版本 {version}",
                    actor="manual",
                    created_at_ms=now_ms,
                    evidence_message_ids=(),
                )
            )
            return updated

    def create_extract_job(
        self,
        *,
        dedupe_key: str,
        book_id: str | None,
        session_id: str | None,
        trigger: str,
        compaction_seq: int | None,
        now_ms: int,
    ) -> tuple[ExtractJob, bool]:
        with self._lock:
            for job in self._extract_jobs:
                if job.dedupe_key == dedupe_key:
                    return job, False
            job_id = self._next_job_id
            self._next_job_id += 1
            job = ExtractJob(
                id=job_id,
                dedupe_key=dedupe_key,
                book_id=book_id,
                session_id=session_id,
                trigger=trigger,
                compaction_seq=compaction_seq,
                status="pending",
                attempts=0,
                last_error=None,
                created_at_ms=now_ms,
                updated_at_ms=now_ms,
            )
            self._extract_jobs.append(job)
            return job, True

    def update_extract_job(
        self,
        job_id: int,
        *,
        status: str,
        attempts: int | None = None,
        last_error: str | None = None,
        applied_operations: int | None = None,
        profile_updates_applied: int | None = None,
        memory_points_applied: int | None = None,
        prompt_updated: bool | None = None,
        prompt_decision_reason: str | None = None,
        now_ms: int,
    ) -> ExtractJob:
        with self._lock:
            for index, job in enumerate(self._extract_jobs):
                if job.id != job_id:
                    continue
                updated = replace(
                    job,
                    status=status,
                    attempts=job.attempts if attempts is None else attempts,
                    last_error=last_error if last_error is not None else job.last_error,
                    applied_operations=(
                        job.applied_operations
                        if applied_operations is None
                        else applied_operations
                    ),
                    profile_updates_applied=(
                        job.profile_updates_applied
                        if profile_updates_applied is None
                        else profile_updates_applied
                    ),
                    memory_points_applied=(
                        job.memory_points_applied
                        if memory_points_applied is None
                        else memory_points_applied
                    ),
                    prompt_updated=(
                        job.prompt_updated if prompt_updated is None else prompt_updated
                    ),
                    prompt_decision_reason=(
                        job.prompt_decision_reason
                        if prompt_decision_reason is None
                        else prompt_decision_reason
                    ),
                    updated_at_ms=now_ms,
                )
                self._extract_jobs[index] = updated
                return updated
        raise MemoryRepoConflictError("抽取任务不存在")

    def list_extract_jobs(self, *, limit: int = 50) -> list[ExtractJob]:
        with self._lock:
            rows = list(self._extract_jobs)
        rows.sort(key=lambda job: job.id, reverse=True)
        return rows[: max(0, int(limit))]

    def cleanup_deleted_session(self, session_id: str, *, now_ms: int) -> dict[str, int]:
        with self._lock:
            self._deleted_sessions.add(session_id)
            referenced = (
                {ev.message_id for ev in self._evidence}
                | {ev[2] for ev in self._profile_evidence}
                | {ev.message_id for ev in self._point_evidence}
            )
            removable = [
                message_id
                for message_id, message in self._messages.items()
                if message.session_id == session_id and message_id not in referenced
            ]
            for message_id in removable:
                self._messages.pop(message_id, None)
            self._cursor_states.pop(session_id, None)
            kept = [
                message_id
                for message_id, message in self._messages.items()
                if message.session_id == session_id
            ]
            jobs_removed = 0
            remaining_jobs = []
            for job in self._extract_jobs:
                if job.session_id == session_id:
                    jobs_removed += 1
                else:
                    remaining_jobs.append(job)
            self._extract_jobs = remaining_jobs
            return {
                "removedMessages": len(removable),
                "keptEvidenceMessages": len(kept),
                "removedJobs": jobs_removed,
            }

    def cleanup_deleted_book(self, book_id: str, *, now_ms: int) -> dict[str, int]:
        del now_ms
        with self._lock:
            book_pages = {
                page_id
                for page_id, page in self._pages.items()
                if page.scope == "book" and page.book_id == book_id
            }
            removed_evidence = [ev for ev in self._evidence if ev.page_id in book_pages]
            self._evidence = [ev for ev in self._evidence if ev.page_id not in book_pages]
            self._revisions = [rev for rev in self._revisions if rev.page_id not in book_pages]
            for page_id in book_pages:
                self._pages.pop(page_id, None)
            message_ids = {
                message_id
                for message_id, message in self._messages.items()
                if message.book_id == book_id
            }
            # remove remaining evidence pointing at book messages (e.g. user pages)
            extra_wiki = [ev for ev in self._evidence if ev.message_id in message_ids]
            extra_wiki_ids = {(ev.page_id, ev.version, ev.message_id) for ev in extra_wiki}
            self._evidence = [ev for ev in self._evidence if ev.message_id not in message_ids]
            profile_removed = [
                ev for ev in self._profile_evidence if ev[2] in message_ids
            ]
            self._profile_evidence = [
                ev for ev in self._profile_evidence if ev[2] not in message_ids
            ]
            book_points = {
                point_id
                for point_id, point in self._points.items()
                if point.scope == "book" and point.book_id == book_id
            }
            point_removed = [
                ev for ev in self._point_evidence if ev.point_id in book_points
            ]
            self._point_evidence = [
                ev for ev in self._point_evidence if ev.point_id not in book_points
            ]
            self._point_revisions = [
                rev for rev in self._point_revisions if rev.point_id not in book_points
            ]
            for point_id in book_points:
                self._points.pop(point_id, None)
            point_removed_extra = [
                ev for ev in self._point_evidence if ev.message_id in message_ids
            ]
            self._point_evidence = [
                ev for ev in self._point_evidence if ev.message_id not in message_ids
            ]
            for message_id in message_ids:
                self._messages.pop(message_id, None)
            for key, state in list(self._cursor_states.items()):
                if state.book_id == book_id:
                    self._cursor_states.pop(key, None)
            prompt_revisions_removed = [
                rev for rev in self._book_prompt_revisions if rev.book_id == book_id
            ]
            self._book_prompt_revisions = [
                rev for rev in self._book_prompt_revisions if rev.book_id != book_id
            ]
            self._book_prompts.pop(book_id, None)
            jobs_removed = [job for job in self._extract_jobs if job.book_id == book_id]
            self._extract_jobs = [job for job in self._extract_jobs if job.book_id != book_id]
            return {
                "removedWikiPages": len(book_pages),
                "removedWikiEvidence": len(removed_evidence) + len(extra_wiki_ids),
                "removedMessages": len(message_ids),
                "removedPromptRevisions": len(prompt_revisions_removed),
                "removedProfileEvidence": len(profile_removed),
                "removedJobs": len(jobs_removed),
                "removedPoints": len(book_points),
                "removedPointEvidence": len(point_removed) + len(point_removed_extra),
            }

    # ---- 3. 显式工具写入 ----

    def explicit_upsert(
        self,
        *,
        scope: str,
        book_id: str | None,
        target_page_id: str | None,
        title: str,
        summary: str,
        body_markdown: str,
        now_ms: int,
    ) -> tuple[WikiPage, bool]:
        with self._lock:
            if target_page_id is not None:
                current = self._pages.get(target_page_id)
                if current is None or current.status != "active":
                    raise MemoryPageNotFoundError()
                if current.scope != scope or current.book_id != book_id:
                    raise MemoryRepoConflictError("目标记忆页作用域与请求不一致")
                return self._explicit_update(current, title, summary, body_markdown, now_ms)
            matches = [
                page
                for page in self._pages.values()
                if page.status == "active"
                and page.scope == scope
                and page.book_id == book_id
                and page.title == title
            ]
            if matches:
                matches.sort(key=_page_order_key)
                return self._explicit_update(matches[0], title, summary, body_markdown, now_ms)
            if scope == "user":
                if book_id is not None:
                    raise MemoryRepoConflictError("user 作用域记忆页不能绑定 book_id")
                normalized_book_id: str | None = None
            elif scope == "book":
                if not isinstance(book_id, str) or not book_id:
                    raise MemoryRepoConflictError("book 作用域记忆页必须提供 book_id")
                normalized_book_id = book_id
            else:
                raise MemoryRepoConflictError("未知的记忆作用域")
            page_id = uuid.uuid4().hex
            while page_id in self._pages:
                page_id = uuid.uuid4().hex
            page = WikiPage(
                id=page_id,
                scope=scope,
                book_id=normalized_book_id,
                title=title,
                summary=summary,
                body_markdown=body_markdown,
                origin="explicit",
                status="active",
                version=1,
                created_at_ms=now_ms,
                updated_at_ms=now_ms,
            )
            self._pages[page_id] = page
            self._revisions.append(
                WikiRevision(
                    page_id=page_id,
                    version=1,
                    action="create",
                    actor="explicit_tool",
                    snapshot_title=title,
                    snapshot_summary=summary,
                    snapshot_body=body_markdown,
                    reason="",
                    created_at_ms=now_ms,
                )
            )
            return page, True

    def _explicit_update(
        self,
        current: WikiPage,
        title: str,
        summary: str,
        body_markdown: str,
        now_ms: int,
    ) -> tuple[WikiPage, bool]:
        updated = replace(
            current,
            title=title,
            summary=summary,
            body_markdown=body_markdown,
            origin="explicit",
            version=current.version + 1,
            updated_at_ms=now_ms,
        )
        self._pages[current.id] = updated
        self._revisions.append(
            WikiRevision(
                page_id=current.id,
                version=updated.version,
                action="update",
                actor="explicit_tool",
                snapshot_title=title,
                snapshot_summary=summary,
                snapshot_body=body_markdown,
                reason="",
                created_at_ms=now_ms,
            )
        )
        return updated, False

    # ---- 4. 结构化翻阅（内存等价实现） ----

    def browse_conversations(
        self,
        *,
        book_id_filter: str | None,
        restrict_to_book: bool,
        session_id: str | None,
        role: str | None,
        kind: str | None,
        after_ms: int | None,
        before_ms: int | None,
        offset: int,
        limit: int,
    ) -> tuple[list[DialogueMessage], int]:
        with self._lock:
            rows = []
            for message in self._messages.values():
                if message.session_id in self._deleted_sessions:
                    continue
                if restrict_to_book:
                    if book_id_filter is None:
                        if message.book_id is not None:
                            continue
                    elif message.book_id != book_id_filter:
                        continue
                if session_id is not None and message.session_id != session_id:
                    continue
                if role is not None and message.role != role:
                    continue
                if kind is not None and message.kind != kind:
                    continue
                if after_ms is not None and message.created_at_ms < after_ms:
                    continue
                if before_ms is not None and message.created_at_ms > before_ms:
                    continue
                rows.append(message)
        rows.sort(key=lambda message: (message.created_at_ms, message.id))
        total = len(rows)
        start = max(int(offset), 0)
        return rows[start : start + max(int(limit), 0)], total

    def get_conversations_by_ids(self, ids: list[int]) -> list[DialogueMessage]:
        with self._lock:
            result: list[DialogueMessage] = []
            for message_id in ids:
                message = self._messages.get(message_id)
                if message is not None:
                    result.append(message)
            return result

    # ---- 5. HTTP 可观测只读方法 ----

    def list_active_pages(self, *, scope: str, book_id: str | None) -> list[WikiPage]:
        with self._lock:
            pages = [
                page
                for page in self._pages.values()
                if page.status == "active"
                and page.scope == scope
                and page.book_id == book_id
            ]
        pages.sort(key=_page_order_key)
        return pages

    def list_pages_for_index(
        self, *, current_book_id: str | None, max_user: int, max_book: int
    ) -> tuple[list[WikiPage], list[WikiPage]]:
        user_pages = self.list_active_pages(scope="user", book_id=None)[: max(max_user, 0)]
        if current_book_id is None:
            return user_pages, []
        book_pages = self.list_active_pages(scope="book", book_id=current_book_id)[
            : max(max_book, 0)
        ]
        return user_pages, book_pages

    def get_page(self, page_id: str, *, current_book_id: str | None) -> WikiPage:
        with self._lock:
            page = self._pages.get(page_id)
            if page is None or page.status != "active":
                raise MemoryPageNotFoundError()
            if page.scope == "book" and page.book_id != current_book_id:
                raise MemoryPageNotFoundError()
            return page

    def list_wiki_pages(
        self, *, scope: str | None, status: str | None, limit: int, offset: int
    ) -> tuple[list[WikiPage], int]:
        with self._lock:
            pages = [
                page
                for page in self._pages.values()
                if (scope is None or page.scope == scope)
                and (status is None or page.status == status)
            ]
        pages.sort(key=_page_order_key)
        total = len(pages)
        start = max(offset, 0)
        end = start + max(limit, 0)
        return pages[start:end], total

    def list_recent_revisions(
        self, *, page_id: str | None, limit: int
    ) -> list[WikiRevision]:
        with self._lock:
            revisions = [
                revision
                for revision in self._revisions
                if page_id is None or revision.page_id == page_id
            ]
        revisions.sort(key=_revision_order_key)
        return revisions[: max(limit, 0)]

    def stats_snapshot(self) -> dict[str, int]:
        with self._lock:
            messages = list(self._messages.values())
            pages = list(self._pages.values())
            active_pages = [page for page in pages if page.status == "active"]
            return {
                "total_conversations": len(messages),
                "unprocessed_messages": sum(
                    1 for message in messages if message.memory_processed == 0
                ),
                "active_wiki_pages": len(active_pages),
                "user_wiki_pages": sum(1 for page in active_pages if page.scope == "user"),
                "book_wiki_pages": sum(1 for page in active_pages if page.scope == "book"),
                "explicit_wiki_pages": sum(
                    1 for page in active_pages if page.origin == "explicit"
                ),
            }

    # ---- 6. V3：wiki 关键词检索支撑、访问强化与休眠/唤醒 ----

    def browse_wiki_pages(
        self,
        *,
        current_book_id: str | None,
        scope: str,
        status: str,
        offset: int,
        limit: int,
    ) -> tuple[list[WikiPage], int]:
        _validate_wiki_scope(scope)
        if status not in ("active", "dormant"):
            raise ValueError("invalid wiki status")
        with self._lock:
            pages = [
                page
                for page in self._pages.values()
                if page.status == status
                and _wiki_page_in_scope(page, current_book_id, scope)
            ]
        pages.sort(key=lambda page: (-page.updated_at_ms, page.id))
        total = len(pages)
        start = max(int(offset), 0)
        return pages[start : start + max(int(limit), 0)], total

    def list_review_candidates(self, *, limit: int) -> list[WikiPage]:
        with self._lock:
            pages = [
                page
                for page in self._pages.values()
                if page.status == "active" and page.origin == "auto"
            ]
        pages.sort(
            key=lambda page: (
                page.last_accessed_at_ms
                if page.last_accessed_at_ms is not None
                else page.updated_at_ms,
                page.id,
            )
        )
        return pages[: max(int(limit), 0)]

    def list_wiki_pages_for_scope(
        self,
        *,
        current_book_id: str | None,
        scope: str = "context",
        include_dormant: bool = False,
    ) -> list[WikiPage]:
        _validate_wiki_scope(scope)
        with self._lock:
            pages = [
                page
                for page in self._pages.values()
                if _wiki_page_status_allowed(page.status, include_dormant)
                and _wiki_page_in_scope(page, current_book_id, scope)
            ]
        pages.sort(key=_page_order_key)
        return pages

    def touch_page_access(self, *, page_id: str, now_ms: int) -> bool:
        with self._lock:
            page = self._pages.get(page_id)
            if page is None or page.status != "active":
                return False
            self._pages[page_id] = replace(
                page,
                access_count=page.access_count + 1,
                last_accessed_at_ms=now_ms,
            )
            return True

    def mark_page_dormant(
        self,
        *,
        page_id: str,
        expected_version: int,
        now_ms: int,
        reason: str,
    ) -> WikiPage:
        with self._lock:
            current = self._pages.get(page_id)
            if current is None:
                raise MemoryRepoConflictError("目标记忆页不存在或已失效")
            if current.origin == "explicit":
                raise MemoryRepoProtectedError("用户显式记忆页不允许自动休眠")
            if current.status != "active" or current.version != expected_version:
                raise MemoryRepoConflictError("目标记忆页状态或版本已变化")
            new_version = current.version + 1
            updated = replace(
                current,
                status="dormant",
                version=new_version,
                updated_at_ms=now_ms,
            )
            self._pages[page_id] = updated
            self._revisions.append(
                WikiRevision(
                    page_id=current.id,
                    version=new_version,
                    action="dormant",
                    actor="system_review",
                    snapshot_title=current.title,
                    snapshot_summary=current.summary,
                    snapshot_body=current.body_markdown,
                    reason=reason,
                    created_at_ms=now_ms,
                )
            )
            return updated

    def revive_page(self, *, page_id: str, now_ms: int) -> WikiPage:
        with self._lock:
            current = self._pages.get(page_id)
            if current is None:
                raise MemoryPageNotFoundError()
            if current.status == "active":
                return current
            if current.status == "retired":
                raise MemoryRepoConflictError("目标记忆页已废止，不可唤醒")
            if current.origin == "explicit":
                raise MemoryRepoConflictError("用户显式记忆页不允许自动唤醒")
            new_version = current.version + 1
            new_access_count = current.access_count + 1
            updated = replace(
                current,
                status="active",
                version=new_version,
                updated_at_ms=now_ms,
                access_count=new_access_count,
                last_accessed_at_ms=now_ms,
            )
            self._pages[page_id] = updated
            self._revisions.append(
                WikiRevision(
                    page_id=current.id,
                    version=new_version,
                    action="revive",
                    actor="system_review",
                    snapshot_title=current.title,
                    snapshot_summary=current.summary,
                    snapshot_body=current.body_markdown,
                    reason="检索命中自动唤醒",
                    created_at_ms=now_ms,
                )
            )
            return updated

    def list_page_evidence(
        self, *, page_id: str, version: int | None = None
    ) -> list[MemoryEvidence]:
        with self._lock:
            items = [
                item
                for item in self._evidence
                if item.page_id == page_id
                and (version is None or item.version == version)
            ]
        items.sort(key=lambda item: (-item.version, item.message_id))
        return items

    # ---- 6b. 记忆点（内存实现） ----

    def list_active_points(self, *, scope: str, book_id: str | None) -> list[MemoryPoint]:
        if scope == "user":
            if book_id is not None:
                return []
        elif scope == "book":
            if not isinstance(book_id, str) or not book_id:
                return []
        else:
            return []
        with self._lock:
            points = [
                point
                for point in self._points.values()
                if point.status == "active"
                and point.scope == scope
                and point.book_id == book_id
            ]
        points.sort(key=lambda point: (-point.importance, -point.updated_at_ms, point.id))
        return points

    def get_point(self, point_id: str, *, current_book_id: str | None) -> MemoryPoint:
        with self._lock:
            point = self._points.get(point_id)
        if point is None or point.status != "active":
            raise MemoryPointNotFoundError()
        if point.scope == "book" and point.book_id != current_book_id:
            raise MemoryPointNotFoundError()
        return point

    def browse_memory_points(
        self,
        *,
        current_book_id: str | None,
        scope: str,
        status: str,
        offset: int,
        limit: int,
    ) -> tuple[list[MemoryPoint], int]:
        _validate_wiki_scope(scope)
        if status not in ("active", "dormant"):
            raise ValueError("invalid point status")
        with self._lock:
            points = [
                point
                for point in self._points.values()
                if point.status == status
                and _wiki_page_in_scope(point, current_book_id, scope)
            ]
        points.sort(key=lambda point: (-point.updated_at_ms, point.id))
        total = len(points)
        start = max(int(offset), 0)
        return points[start : start + max(int(limit), 0)], total

    def list_point_evidence(
        self, *, point_id: str, version: int | None = None
    ) -> list[MemoryPointEvidence]:
        with self._lock:
            items = [
                item
                for item in self._point_evidence
                if item.point_id == point_id
                and (version is None or item.version == version)
            ]
        items.sort(key=lambda item: (-item.version, item.message_id))
        return items

    def list_recent_point_revisions(
        self, *, point_id: str, limit: int
    ) -> list[MemoryPointRevision]:
        with self._lock:
            rows = [rev for rev in self._point_revisions if rev.point_id == point_id]
        rows.sort(key=lambda rev: (-rev.version, rev.created_at_ms))
        return rows[: max(int(limit), 0)]

    def list_point_review_candidates(self, *, limit: int) -> list[MemoryPoint]:
        with self._lock:
            points = [
                point for point in self._points.values() if point.status == "active"
            ]
        points.sort(
            key=lambda point: (
                point.last_accessed_at_ms
                if point.last_accessed_at_ms is not None
                else point.updated_at_ms,
                point.id,
            )
        )
        return points[: max(int(limit), 0)]

    def touch_point_access(self, *, point_id: str, now_ms: int) -> bool:
        with self._lock:
            point = self._points.get(point_id)
            if point is None or point.status != "active":
                return False
            self._points[point_id] = replace(
                point,
                access_count=point.access_count + 1,
                last_accessed_at_ms=now_ms,
            )
            return True

    def mark_point_dormant(
        self,
        *,
        point_id: str,
        expected_version: int,
        now_ms: int,
        reason: str,
    ) -> MemoryPoint:
        with self._lock:
            current = self._points.get(point_id)
            if current is None:
                raise MemoryRepoConflictError("目标记忆点不存在或已失效")
            if current.status != "active" or current.version != expected_version:
                raise MemoryRepoConflictError("目标记忆点状态或版本已变化")
            new_version = current.version + 1
            updated = replace(
                current,
                status="dormant",
                version=new_version,
                updated_at_ms=now_ms,
            )
            self._points[point_id] = updated
            self._point_revisions.append(
                MemoryPointRevision(
                    point_id=current.id,
                    version=new_version,
                    action="dormant",
                    actor="system_review",
                    snapshot_content=current.content,
                    snapshot_importance=current.importance,
                    reason=reason,
                    created_at_ms=now_ms,
                )
            )
            return updated

    def revive_point(self, *, point_id: str, now_ms: int) -> MemoryPoint:
        with self._lock:
            current = self._points.get(point_id)
            if current is None:
                raise MemoryPointNotFoundError()
            if current.status == "active":
                return current
            if current.status == "retired":
                raise MemoryRepoConflictError("目标记忆点已废止，不可唤醒")
            new_version = current.version + 1
            updated = replace(
                current,
                status="active",
                version=new_version,
                updated_at_ms=now_ms,
                access_count=current.access_count + 1,
                last_accessed_at_ms=now_ms,
            )
            self._points[point_id] = updated
            self._point_revisions.append(
                MemoryPointRevision(
                    point_id=current.id,
                    version=new_version,
                    action="revive",
                    actor="system_review",
                    snapshot_content=current.content,
                    snapshot_importance=current.importance,
                    reason="检索命中自动唤醒",
                    created_at_ms=now_ms,
                )
            )
            return updated

    # ---- 7. 记忆管理员操作（memory-admin-architecture §5.2） ----

    def _copy_version_evidence(
        self, page_id: str, from_version: int, to_version: int
    ) -> list[MemoryEvidence]:
        return [
            replace(item, version=to_version)
            for item in self._evidence
            if item.page_id == page_id and item.version == from_version
        ]

    def _copy_point_version_evidence(
        self, point_id: str, from_version: int, to_version: int
    ) -> list[MemoryPointEvidence]:
        return [
            replace(item, version=to_version)
            for item in self._point_evidence
            if item.point_id == point_id and item.version == from_version
        ]

    def admin_get_point(self, *, point_id: str) -> MemoryPoint:
        with self._lock:
            point = self._points.get(point_id)
            if point is None:
                raise MemoryPointNotFoundError()
            return point

    def admin_list_points(
        self,
        *,
        bound_book_id: str | None,
        scope: str,
        status: str | None,
        limit: int,
        offset: int,
    ) -> tuple[list[MemoryPoint], int]:
        with self._lock:
            points = []
            for point in self._points.values():
                if status is not None and point.status != status:
                    continue
                if scope == "user" and point.scope != "user":
                    continue
                if scope == "book" and (
                    point.scope != "book" or point.book_id != bound_book_id
                ):
                    continue
                if scope == "context":
                    if point.scope == "book" and point.book_id != bound_book_id:
                        continue
                points.append(point)
        points.sort(key=lambda point: (-point.updated_at_ms, point.id))
        total = len(points)
        start = max(int(offset), 0)
        return points[start : start + max(int(limit), 0)], total

    def admin_update_point(
        self,
        *,
        point_id: str,
        expected_version: int,
        content: str,
        importance: int,
        reason: str,
        now_ms: int,
    ) -> MemoryPoint:
        with self._lock:
            current = self._points.get(point_id)
            if current is None:
                raise MemoryPointNotFoundError()
            if (
                current.status != "active"
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆点状态或版本已变化")
            new_version = current.version + 1
            updated = replace(
                current,
                content=content,
                importance=importance,
                version=new_version,
                updated_at_ms=now_ms,
            )
            self._points[point_id] = updated
            self._point_revisions.append(
                MemoryPointRevision(
                    point_id=point_id,
                    version=new_version,
                    action="update",
                    actor="memory_admin",
                    snapshot_content=content,
                    snapshot_importance=importance,
                    reason=reason,
                    created_at_ms=now_ms,
                )
            )
            self._point_evidence.extend(
                self._copy_point_version_evidence(
                    point_id, current.version, new_version
                )
            )
            return updated

    def admin_retire_point(
        self, *, point_id: str, expected_version: int, reason: str, now_ms: int
    ) -> MemoryPoint:
        with self._lock:
            current = self._points.get(point_id)
            if current is None:
                raise MemoryPointNotFoundError()
            if (
                current.status not in ("active", "dormant")
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆点状态或版本已变化")
            new_version = current.version + 1
            updated = replace(
                current,
                status="retired",
                version=new_version,
                updated_at_ms=now_ms,
            )
            self._points[point_id] = updated
            self._point_revisions.append(
                MemoryPointRevision(
                    point_id=point_id,
                    version=new_version,
                    action="retire",
                    actor="memory_admin",
                    snapshot_content=current.content,
                    snapshot_importance=current.importance,
                    reason=reason,
                    created_at_ms=now_ms,
                )
            )
            self._point_evidence.extend(
                self._copy_point_version_evidence(
                    point_id, current.version, new_version
                )
            )
            return updated

    def admin_restore_point(
        self, *, point_id: str, expected_version: int, reason: str, now_ms: int
    ) -> MemoryPoint:
        with self._lock:
            current = self._points.get(point_id)
            if current is None:
                raise MemoryPointNotFoundError()
            if (
                current.status not in ("dormant", "retired")
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆点状态或版本已变化")
            new_version = current.version + 1
            updated = replace(
                current,
                status="active",
                version=new_version,
                updated_at_ms=now_ms,
            )
            self._points[point_id] = updated
            self._point_revisions.append(
                MemoryPointRevision(
                    point_id=point_id,
                    version=new_version,
                    action="revive",
                    actor="memory_admin",
                    snapshot_content=current.content,
                    snapshot_importance=current.importance,
                    reason=reason,
                    created_at_ms=now_ms,
                )
            )
            self._point_evidence.extend(
                self._copy_point_version_evidence(
                    point_id, current.version, new_version
                )
            )
            return updated

    def admin_revert_point(
        self,
        *,
        point_id: str,
        expected_version: int,
        target_version: int,
        reason: str,
        now_ms: int,
    ) -> MemoryPoint:
        with self._lock:
            current = self._points.get(point_id)
            if current is None:
                raise MemoryPointNotFoundError()
            if (
                current.status != "active"
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆点状态或版本已变化")
            if (
                not _is_strict_int(target_version)
                or target_version <= 0
                or target_version >= expected_version
            ):
                raise MemoryRepoConflictError("回退目标版本不合法")
            target_revision = next(
                (
                    revision
                    for revision in self._point_revisions
                    if revision.point_id == point_id
                    and revision.version == target_version
                ),
                None,
            )
            if target_revision is None:
                raise MemoryRepoConflictError("回退目标版本不存在")
            new_version = current.version + 1
            updated = replace(
                current,
                content=target_revision.snapshot_content,
                importance=target_revision.snapshot_importance,
                version=new_version,
                updated_at_ms=now_ms,
            )
            self._points[point_id] = updated
            self._point_revisions.append(
                MemoryPointRevision(
                    point_id=point_id,
                    version=new_version,
                    action="update",
                    actor="memory_admin",
                    snapshot_content=updated.content,
                    snapshot_importance=updated.importance,
                    reason=f"回退至 v{target_version}：{reason}",
                    created_at_ms=now_ms,
                )
            )
            self._point_evidence.extend(
                self._copy_point_version_evidence(
                    point_id, target_version, new_version
                )
            )
            return updated

    def admin_get_page(self, *, page_id: str) -> WikiPage:
        with self._lock:
            page = self._pages.get(page_id)
            if page is None:
                raise MemoryPageNotFoundError()
            return page

    def admin_list_pages(
        self,
        *,
        scope: str,
        bound_book_id: str | None,
        status: str | None,
        query: str | None,
        limit: int,
        offset: int,
    ) -> tuple[list[WikiPage], int]:
        _validate_admin_list_params(
            scope=scope,
            bound_book_id=bound_book_id,
            status=status,
            query=query,
            limit=limit,
            offset=offset,
        )
        needle = None if query is None else query.casefold()
        with self._lock:
            pages: list[WikiPage] = []
            for page in self._pages.values():
                if scope == "context":
                    visible = page.scope == "user" or (
                        bound_book_id is not None
                        and page.scope == "book"
                        and page.book_id == bound_book_id
                    )
                elif scope == "user":
                    visible = page.scope == "user"
                else:
                    visible = page.scope == "book" and page.book_id == bound_book_id
                if not visible:
                    continue
                if status is not None and page.status != status:
                    continue
                if needle is not None:
                    haystack = f"{page.title} {page.summary} {page.body_markdown}"
                    if needle not in haystack.casefold():
                        continue
                pages.append(page)
        pages.sort(key=_page_order_key)
        total = len(pages)
        return pages[offset : offset + limit], total

    def admin_update_page(
        self,
        *,
        page_id: str,
        expected_version: int,
        title: str,
        summary: str,
        body_markdown: str,
        importance: int,
        scope: str,
        book_id: str | None,
        reason: str,
        now_ms: int,
    ) -> WikiPage:
        normalized_book_id = _validate_admin_scope_and_book(scope, book_id)
        with self._lock:
            current = self._pages.get(page_id)
            if current is None:
                raise MemoryPageNotFoundError()
            if (
                current.status != "active"
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆页状态或版本已变化")
            new_version = current.version + 1
            updated = replace(
                current,
                title=title,
                summary=summary,
                body_markdown=body_markdown,
                importance=importance,
                scope=scope,
                book_id=normalized_book_id,
                version=new_version,
                updated_at_ms=now_ms,
            )
            revision = WikiRevision(
                page_id=current.id,
                version=new_version,
                action="update",
                actor="memory_admin",
                snapshot_title=title,
                snapshot_summary=summary,
                snapshot_body=body_markdown,
                reason=reason,
                created_at_ms=now_ms,
            )
            new_evidence = self._copy_version_evidence(
                current.id, current.version, new_version
            )
            self._pages[page_id] = updated
            self._revisions.append(revision)
            self._evidence.extend(new_evidence)
            return updated

    def admin_merge_pages(
        self,
        *,
        target_page_id: str,
        page_versions: list[tuple[str, int]],
        title: str,
        summary: str,
        body_markdown: str,
        importance: int,
        reason: str,
        now_ms: int,
    ) -> tuple[WikiPage, list[WikiPage]]:
        pairs = _validate_admin_merge_request(target_page_id, page_versions)
        with self._lock:
            pages_by_id: dict[str, WikiPage] = {}
            for page_id, _version in pairs:
                page = self._pages.get(page_id)
                if page is None:
                    raise MemoryPageNotFoundError()
                pages_by_id[page_id] = page
            target = pages_by_id[target_page_id]
            for page_id, version in pairs:
                page = pages_by_id[page_id]
                if page.status != "active" or page.version != version:
                    raise MemoryRepoConflictError("合并目标页面状态或版本已变化")
            for page_id, _version in pairs:
                page = pages_by_id[page_id]
                if page.scope != target.scope or page.book_id != target.book_id:
                    raise MemoryRepoConflictError("合并页面作用域不一致")

            new_target_version = target.version + 1
            new_origin = (
                "explicit"
                if any(pages_by_id[page_id].origin == "explicit" for page_id, _ in pairs)
                else target.origin
            )
            updated_target = replace(
                target,
                title=title,
                summary=summary,
                body_markdown=body_markdown,
                importance=importance,
                origin=new_origin,
                status="active",
                version=new_target_version,
                updated_at_ms=now_ms,
            )
            new_revisions: list[WikiRevision] = [
                WikiRevision(
                    page_id=target.id,
                    version=new_target_version,
                    action="update",
                    actor="memory_admin",
                    snapshot_title=title,
                    snapshot_summary=summary,
                    snapshot_body=body_markdown,
                    reason=reason,
                    created_at_ms=now_ms,
                )
            ]
            new_evidence: list[MemoryEvidence] = []
            seen_message_ids: set[int] = set()
            for page_id, version in pairs:
                page_items = [
                    item
                    for item in self._evidence
                    if item.page_id == page_id and item.version == version
                ]
                page_items.sort(key=lambda item: item.message_id)
                for item in page_items:
                    if item.message_id in seen_message_ids:
                        continue
                    seen_message_ids.add(item.message_id)
                    new_evidence.append(
                        MemoryEvidence(
                            page_id=target.id,
                            version=new_target_version,
                            message_id=item.message_id,
                            quote=item.quote,
                            created_at_ms=item.created_at_ms,
                        )
                    )
            updated_sources: list[WikiPage] = []
            updated_pages: dict[str, WikiPage] = {target.id: updated_target}
            for page_id, version in pairs:
                if page_id == target_page_id:
                    continue
                source = pages_by_id[page_id]
                source_new_version = source.version + 1
                updated_source = replace(
                    source,
                    status="retired",
                    version=source_new_version,
                    updated_at_ms=now_ms,
                )
                updated_sources.append(updated_source)
                updated_pages[source.id] = updated_source
                new_revisions.append(
                    WikiRevision(
                        page_id=source.id,
                        version=source_new_version,
                        action="retire",
                        actor="memory_admin",
                        snapshot_title=source.title,
                        snapshot_summary=source.summary,
                        snapshot_body=source.body_markdown,
                        reason=f"合并至 {target_page_id}：{reason}",
                        created_at_ms=now_ms,
                    )
                )
                source_items = [
                    item
                    for item in self._evidence
                    if item.page_id == source.id and item.version == version
                ]
                source_items.sort(key=lambda item: item.message_id)
                for item in source_items:
                    new_evidence.append(
                        MemoryEvidence(
                            page_id=source.id,
                            version=source_new_version,
                            message_id=item.message_id,
                            quote=item.quote,
                            created_at_ms=item.created_at_ms,
                        )
                    )
            for page_id, page in updated_pages.items():
                self._pages[page_id] = page
            self._revisions.extend(new_revisions)
            self._evidence.extend(new_evidence)
            return updated_target, updated_sources

    def admin_retire_page(
        self, *, page_id: str, expected_version: int, reason: str, now_ms: int
    ) -> WikiPage:
        with self._lock:
            current = self._pages.get(page_id)
            if current is None:
                raise MemoryPageNotFoundError()
            if (
                current.status not in ("active", "dormant")
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆页状态或版本已变化")
            new_version = current.version + 1
            updated = replace(
                current,
                status="retired",
                version=new_version,
                updated_at_ms=now_ms,
            )
            revision = WikiRevision(
                page_id=current.id,
                version=new_version,
                action="retire",
                actor="memory_admin",
                snapshot_title=current.title,
                snapshot_summary=current.summary,
                snapshot_body=current.body_markdown,
                reason=reason,
                created_at_ms=now_ms,
            )
            new_evidence = self._copy_version_evidence(
                current.id, current.version, new_version
            )
            self._pages[page_id] = updated
            self._revisions.append(revision)
            self._evidence.extend(new_evidence)
            return updated

    def admin_restore_page(
        self, *, page_id: str, expected_version: int, reason: str, now_ms: int
    ) -> WikiPage:
        with self._lock:
            current = self._pages.get(page_id)
            if current is None:
                raise MemoryPageNotFoundError()
            if (
                current.status not in ("dormant", "retired")
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆页状态或版本已变化")
            new_version = current.version + 1
            updated = replace(
                current,
                status="active",
                version=new_version,
                updated_at_ms=now_ms,
            )
            revision = WikiRevision(
                page_id=current.id,
                version=new_version,
                action="revive",
                actor="memory_admin",
                snapshot_title=current.title,
                snapshot_summary=current.summary,
                snapshot_body=current.body_markdown,
                reason=reason,
                created_at_ms=now_ms,
            )
            new_evidence = self._copy_version_evidence(
                current.id, current.version, new_version
            )
            self._pages[page_id] = updated
            self._revisions.append(revision)
            self._evidence.extend(new_evidence)
            return updated

    def admin_revert_page(
        self,
        *,
        page_id: str,
        expected_version: int,
        target_version: int,
        reason: str,
        now_ms: int,
    ) -> WikiPage:
        with self._lock:
            current = self._pages.get(page_id)
            if current is None:
                raise MemoryPageNotFoundError()
            if (
                current.status != "active"
                or not _is_strict_int(expected_version)
                or current.version != expected_version
            ):
                raise MemoryRepoConflictError("目标记忆页状态或版本已变化")
            if (
                not _is_strict_int(target_version)
                or target_version <= 0
                or target_version >= expected_version
            ):
                raise MemoryRepoConflictError("回退目标版本不合法")
            target_revision = next(
                (
                    revision
                    for revision in self._revisions
                    if revision.page_id == page_id and revision.version == target_version
                ),
                None,
            )
            if target_revision is None:
                raise MemoryRepoConflictError("回退目标版本不存在")
            new_version = current.version + 1
            restored_title = target_revision.snapshot_title
            restored_summary = target_revision.snapshot_summary
            restored_body = target_revision.snapshot_body
            updated = replace(
                current,
                title=restored_title,
                summary=restored_summary,
                body_markdown=restored_body,
                version=new_version,
                updated_at_ms=now_ms,
            )
            revision = WikiRevision(
                page_id=current.id,
                version=new_version,
                action="update",
                actor="memory_admin",
                snapshot_title=restored_title,
                snapshot_summary=restored_summary,
                snapshot_body=restored_body,
                reason=f"回退至 v{target_version}：{reason}",
                created_at_ms=now_ms,
            )
            new_evidence = self._copy_version_evidence(
                current.id, current.version, new_version
            )
            self._pages[page_id] = updated
            self._revisions.append(revision)
            self._evidence.extend(new_evidence)
            return updated


__all__ = ["InMemoryMemoryRepo"]
