"""B 批次抽取器：组批、调用模型、严格校验、重试反馈与冷却（Spec v2 §8.3）。

真实模型调用照 `harness/compaction/summarizer.py` 的公开范式使用独立
`ProviderCircuitBreaker`、`FallbackExecutor` 与 `prepare_attempt_call`；单测通过
`llm_runner` 注入缝跳过网络。冷却状态默认持久化在 SQLite `memory_batches_state`
（state_key='cooldown'），单测可注入内存冷却对象。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable

from bookfriend.harness.llm.attempt_plan import build_attempt_run, prepare_attempt_call
from bookfriend.harness.llm.attempts import (
    AbortedOutcome,
    AttemptEnd,
    FailureOutcome,
    SuccessOutcome,
)
from bookfriend.harness.llm.cancel import CancelToken
from bookfriend.harness.llm.circuit import ProviderCircuitBreaker
from bookfriend.harness.llm.errors import LlmError
from bookfriend.harness.llm.fallback import FallbackExecutor, Route, RoutePlan
from bookfriend.harness.llm.retry import RetryPolicy, RetryState
from bookfriend.harness.llm.types import (
    GenerateOptions,
    SystemMessage,
    TextBlock,
    UserMessage,
)

from . import constants
from .config import MemorySettings
from .db import db_transaction
from .prompts import (
    B_MEMORY_SYSTEM_PROMPT,
    B_PAGE_SELECTION_SYSTEM_PROMPT,
    render_batch_user_prompt,
    render_page_selection_user_prompt,
)
from .repo import (
    BookPrompt,
    DialogueMessage,
    MemoryConfigError,
    MemoryPoint,
    MemoryValidationError,
    ProfileItem,
    WikiPage,
)
from .validation import (
    ValidatedExtraction,
    parse_json_payload,
    validate_extraction_output,
)

log = logging.getLogger(__name__)

_COOLDOWN_STATE_KEY = "cooldown"
_NO_TEXT_ERROR = "模型请求未完成或未返回有效 JSON"


class MemoryExtractError(Exception):
    """B 抽取调用或输出失败（可重试或进入冷却）。"""

    def __init__(self, message: str) -> None:
        self.message = message or "记忆抽取失败"
        super().__init__(self.message)


@dataclass(frozen=True)
class ExtractRunReport:
    status: str
    book_id: str | None = None
    message_count: int = 0
    applied_operations: int = 0
    error: str | None = None
    profile_updates_applied: int = 0
    memory_points_applied: int = 0
    prompt_updated: bool = False
    prompt_decision_reason: str = ""


class SqliteCooldownStore:
    """读写 SQLite `memory_batches_state` 中 state_key='cooldown' 的冷却记录。"""

    def __init__(self, settings: MemorySettings) -> None:
        self._settings = settings

    def get(self) -> dict | None:
        with db_transaction(self._settings) as conn:
            row = conn.execute(
                "SELECT payload FROM memory_batches_state WHERE state_key = ?",
                (_COOLDOWN_STATE_KEY,),
            ).fetchone()
        if row is None:
            return None
        payload_raw = row["payload"]
        try:
            payload = json.loads(payload_raw)
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            raise MemoryConfigError("记忆冷却状态损坏") from exc
        if not isinstance(payload, dict):
            raise MemoryConfigError("记忆冷却状态损坏")
        until_ms = payload.get("until_ms")
        last_error = payload.get("last_error")
        if type(until_ms) is not int or not isinstance(last_error, str):
            raise MemoryConfigError("记忆冷却状态损坏")
        return {"until_ms": until_ms, "last_error": last_error}

    def set(
        self, until_ms: int, last_error: str, now_ms: int | None = None
    ) -> None:
        if now_ms is None:
            now_ms = int(time.time() * 1000)
        payload = json.dumps(
            {"until_ms": int(until_ms), "last_error": str(last_error)},
            ensure_ascii=False,
        )
        with db_transaction(self._settings) as conn:
            conn.execute(
                "INSERT INTO memory_batches_state (state_key, payload, updated_at_ms) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT (state_key) DO UPDATE SET "
                "payload = excluded.payload, updated_at_ms = excluded.updated_at_ms",
                (_COOLDOWN_STATE_KEY, payload, int(now_ms)),
            )

    def clear(self) -> None:
        with db_transaction(self._settings) as conn:
            conn.execute(
                "DELETE FROM memory_batches_state WHERE state_key = ?",
                (_COOLDOWN_STATE_KEY,),
            )


class MemoryExtractor:
    """单个批次的 B 抽取执行器。"""

    def __init__(
        self,
        repo: Any,
        wiki_store: Any,
        *,
        llm: Any = None,
        route_plan: Any = None,
        book_title_resolver: Callable[[str], str | None] | None = None,
        prompt_version: str = constants.MEMORY_PROMPT_VERSION,
        settings: MemorySettings,
        llm_runner: Callable[[str, str], str] | None = None,
        cooldown_store: Any = None,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        self._repo = repo
        self._wiki_store = wiki_store
        self._llm = llm
        self._route_plan = route_plan
        self._book_title_resolver = book_title_resolver
        self.prompt_version = prompt_version
        self.settings = settings
        self._llm_runner = llm_runner
        self.cooldown_store = (
            cooldown_store
            if cooldown_store is not None
            else SqliteCooldownStore(settings)
        )
        self._clock_ms = clock_ms
        self._circuit_breaker = ProviderCircuitBreaker()

    # ------------------------------------------------------------------
    # 基础工具
    # ------------------------------------------------------------------

    def _now_ms(self) -> int:
        if self._clock_ms is not None:
            return int(self._clock_ms())
        return int(time.time() * 1000)

    def _resolve_book_display_name(self, book_id: str | None) -> str | None:
        if book_id is None:
            return None
        if self._book_title_resolver is None:
            return book_id
        try:
            title = self._book_title_resolver(book_id)
        except Exception:
            return book_id
        if isinstance(title, str) and title.strip():
            return title
        return book_id

    @staticmethod
    def _retry_feedback(validation_errors: list[str], llm_failure: str | None) -> str:
        if validation_errors:
            details = "\n".join(f"- {reason}" for reason in validation_errors)
            body = (
                "上一次输出未通过校验，错误如下：\n"
                f"{details}\n"
                "请修正后重新输出完整 JSON，不要输出任何解释性前言。"
            )
        else:
            detail = llm_failure or "上一次请求未完成或未返回有效 JSON"
            body = (
                f"{detail}\n"
                "请重新仅输出合法 JSON 结果，不要输出任何解释性前言。"
            )
        return f"<retry_feedback>\n{body}\n</retry_feedback>"

    @staticmethod
    def _failure_summary(
        validation_errors: list[str], llm_failure: str | None
    ) -> str:
        if validation_errors:
            joined = "；".join(
                validation_errors[: constants.B_ERROR_SUMMARY_MAX_ITEMS]
            )
            return f"输出未通过校验：{joined}"[: constants.B_ERROR_SUMMARY_MAX_CHARS]
        return (llm_failure or _NO_TEXT_ERROR)[: constants.B_LLM_FAILURE_MAX_CHARS]

    # ------------------------------------------------------------------
    # 模型调用
    # ------------------------------------------------------------------

    def _call_llm(
        self,
        user_prompt: str,
        system_prompt: str = B_MEMORY_SYSTEM_PROMPT,
        max_tokens: int = constants.B_LLM_MAX_TOKENS,
    ) -> str:
        if self._llm_runner is not None:
            return self._llm_runner(system_prompt, user_prompt)
        if self._llm is None or self._route_plan is None:
            raise MemoryConfigError("记忆抽取未配置模型或路由计划")
        return self._run_llm_request(user_prompt, system_prompt, max_tokens)

    def _run_llm_request(
        self,
        user_prompt: str,
        system_prompt: str = B_MEMORY_SYSTEM_PROMPT,
        max_tokens: int = constants.B_LLM_MAX_TOKENS,
    ) -> str:
        routes = tuple(getattr(self._route_plan, "routes", ()) or ())
        if not routes:
            raise MemoryConfigError("记忆抽取路由计划为空")
        plan = RoutePlan(routes=routes)
        default_policy = plan.routes[0].retry_policy or RetryPolicy()
        cancel = CancelToken()
        message_tuple = (
            SystemMessage(content=(TextBlock(text=system_prompt),)),
            UserMessage(content=(TextBlock(text=user_prompt),)),
        )
        llm = self._llm

        def attempt_factory(route: Route) -> Callable[[RetryState], Any]:
            def make(state: RetryState) -> Any:
                del state
                prepared = prepare_attempt_call(
                    llm,
                    route,
                    cancel,
                    max_tokens=max_tokens,
                    temperature=constants.B_LLM_TEMPERATURE,
                )
                options = GenerateOptions(
                    provider=route.provider,
                    model=route.model,
                    messages=message_tuple,
                    tools=None,
                    reasoning_effort=prepared.config.reasoning_effort,
                    temperature=prepared.config.temperature,
                    max_tokens=prepared.config.max_tokens,
                    stop=prepared.config.stop,
                    cancel=cancel,
                    purpose="memory",
                    request_timeout_s=constants.B_REQUEST_TIMEOUT_S,
                    stream_idle_timeout_s=constants.B_STREAM_IDLE_TIMEOUT_S,
                )
                return build_attempt_run(route, prepared, options)

            return make

        outcome: Any = None
        stream = FallbackExecutor().stream(
            plan,
            attempt_factory,
            default_policy,
            lambda _route, _policy: RetryState(),
            cancel,
            circuit=self._circuit_breaker,
        )
        try:
            for frame in stream:
                if cancel.cancelled:
                    break
                if isinstance(frame, AttemptEnd):
                    outcome = frame.outcome
        except LlmError as exc:
            if cancel.cancelled:
                raise MemoryExtractError("cancelled") from exc
            raise MemoryExtractError(str(exc) or _NO_TEXT_ERROR) from exc
        finally:
            close = getattr(stream, "close", None)
            if callable(close):
                try:
                    close()
                except Exception as exc:
                    log.warning("extract stream close failed: %s", type(exc).__name__, exc_info=True)

        if cancel.cancelled or isinstance(outcome, AbortedOutcome):
            raise MemoryExtractError("cancelled")
        if isinstance(outcome, FailureOutcome):
            raise MemoryExtractError(outcome.failure.message or _NO_TEXT_ERROR)
        if not isinstance(outcome, SuccessOutcome):
            raise MemoryExtractError("记忆抽取未得到成功结果")
        if outcome.finish.kind in {"error", "aborted", "max-tokens"}:
            raise MemoryExtractError(f"模型输出异常结束（{outcome.finish.kind}）")
        parts: list[str] = []
        for block in outcome.message.content:
            record = block.to_record() if hasattr(block, "to_record") else block
            if isinstance(record, dict) and record.get("type") == "text":
                text = record.get("text")
                if isinstance(text, str) and text:
                    parts.append(text)
        if not parts:
            raise MemoryExtractError("模型未返回可用文本")
        return "\n".join(parts)

    # ------------------------------------------------------------------
    # 组批选择
    # ------------------------------------------------------------------

    def _select_book_id(
        self, *, manual: bool, only_book_id: str | None = None
    ) -> tuple[bool, Any]:
        counts = self._repo.count_unprocessed_closed_turns()
        threshold = self.settings.turn_threshold
        eligible: list[Any] = []
        for book_key, count in counts.items():
            if only_book_id is not None and book_key != only_book_id:
                continue
            if manual:
                if count > 0:
                    eligible.append(book_key)
            elif count >= threshold:
                eligible.append(book_key)
        if not eligible:
            return False, None
        ordered: list[tuple[int, Any]] = []
        for book_key in eligible:
            preview = self._repo.fetch_unprocessed_batch(
                book_id=book_key,
                max_messages=1,
                max_dialogue_chars=constants.B_BATCH_USER_PROMPT_MAX_CHARS,
                context_per_message_chars=constants.B_SINGLE_MESSAGE_PROMPT_CHARS,
            )
            if not preview:
                continue
            ordered.append((preview[0].id, book_key))
        if not ordered:
            return False, None
        ordered.sort(key=lambda item: item[0])
        return True, ordered[0][1]

    # ------------------------------------------------------------------
    # 单批执行
    # ------------------------------------------------------------------

    def _parse_selection_output(
        self,
        raw_text: str,
        catalog_by_id: dict[str, WikiPage],
        max_select: int,
    ) -> tuple[list[WikiPage] | None, list[str]]:
        errors: list[str] = []
        if not isinstance(raw_text, str) or not raw_text.strip():
            return None, ["页面选择输出为空"]
        try:
            payload = parse_json_payload(raw_text)
        except MemoryValidationError:
            return None, ["页面选择输出不是合法 JSON"]
        if not isinstance(payload, dict):
            return None, ["页面选择输出必须是 JSON 对象"]
        if payload.get("schema_version") != 1:
            errors.append("页面选择输出 schema_version 必须是整数 1")
        page_ids = payload.get("page_ids")
        if not isinstance(page_ids, list):
            errors.append("页面选择输出 page_ids 必须是数组")
            return None, errors
        if len(page_ids) > max_select:
            errors.append(f"页面选择最多只能选择 {max_select} 个页面")
        selected: list[WikiPage] = []
        seen: set[str] = set()
        for raw_id in page_ids:
            if not isinstance(raw_id, str) or raw_id not in catalog_by_id:
                errors.append("页面选择包含目录之外或不存在的 page_id")
                continue
            if raw_id in seen:
                continue
            seen.add(raw_id)
            page = catalog_by_id[raw_id]
            if page.origin == "explicit":
                errors.append("页面选择包含受显式保护的页面")
                continue
            selected.append(page)
        if errors:
            return None, errors
        return selected, []

    def _select_candidate_pages_with_model(
        self,
        *,
        book_id: str | None,
        book_display_name: str | None,
        batch: list[DialogueMessage],
        catalog_pages: list[WikiPage],
    ) -> tuple[list[WikiPage] | None, str | None]:
        if not catalog_pages:
            return [], None
        ordered = sorted(catalog_pages, key=lambda page: (-page.updated_at_ms, page.id))
        included: list[WikiPage] = []
        used_chars = 0
        for page in ordered:
            if len(included) >= constants.B_CANDIDATE_CATALOG_MAX_PAGES:
                break
            line_cost = (
                len(page.title)
                + len(page.summary)
                + constants.B_CATALOG_LINE_OVERHEAD_CHARS
            )
            if included and used_chars + line_cost > constants.B_CANDIDATE_CATALOG_MAX_CHARS:
                continue
            included.append(page)
            used_chars += line_cost
        omitted = len(ordered) - len(included)
        catalog_by_id = {page.id: page for page in included}
        base_prompt = render_page_selection_user_prompt(
            current_book_id=book_id,
            book_display_name=book_display_name,
            batch=batch,
            catalog_pages=included,
            omitted_pages=omitted,
            max_select=constants.B_MAX_SELECTED_CANDIDATE_PAGES,
        )
        errors: list[str] = []
        failure: str | None = None
        for attempt in range(constants.B_MAX_ATTEMPTS_PER_RUN):
            prompt = base_prompt
            if attempt > 0:
                prompt = f"{base_prompt}\n\n{self._retry_feedback(errors, failure)}"
            try:
                raw = self._call_llm(
                    prompt,
                    B_PAGE_SELECTION_SYSTEM_PROMPT,
                    constants.B_PAGE_SELECTION_MAX_TOKENS,
                )
            except MemoryConfigError:
                raise
            except (MemoryExtractError, LlmError, TimeoutError, OSError) as exc:
                errors = []
                failure = f"页面选择请求失败（{type(exc).__name__}）"
                continue
            selected, parse_errors = self._parse_selection_output(
                raw, catalog_by_id, constants.B_MAX_SELECTED_CANDIDATE_PAGES
            )
            if selected is not None:
                return selected, None
            errors = parse_errors
            failure = None
        return None, self._failure_summary(errors, failure)

    def run_once(
        self,
        *,
        manual: bool = False,
        book_id: str | None = None,
        trigger: str = "threshold",
    ) -> ExtractRunReport:
        now_ms = self._now_ms()
        if not manual:
            stored = self.cooldown_store.get()
            if isinstance(stored, dict):
                until_ms = stored.get("until_ms")
                if type(until_ms) is int and now_ms < until_ms:
                    return ExtractRunReport(status="cooldown")

        has_work, selected_book_id = self._select_book_id(
            manual=manual, only_book_id=book_id
        )
        if not has_work:
            return ExtractRunReport(status="no_work", book_id=book_id)
        book_id = selected_book_id

        batch: list[DialogueMessage] = self._repo.fetch_unprocessed_batch(
            book_id=book_id,
            max_messages=constants.B_BATCH_MAX_MESSAGES,
            max_dialogue_chars=constants.B_BATCH_USER_PROMPT_MAX_CHARS,
            context_per_message_chars=constants.B_SINGLE_MESSAGE_PROMPT_CHARS,
        )
        if not batch:
            return ExtractRunReport(status="no_work", book_id=book_id)

        user_index_pages, book_index_pages = self._wiki_store.list_index(book_id)
        book_display_name = self._resolve_book_display_name(book_id)
        profile_items = list(self._repo.list_profile_items(status="active"))
        point_catalog, omitted_points = self._build_point_catalog(book_id)
        allowed_point_targets = {point.id: point for point in point_catalog}
        expected_point_versions = {point.id: point.version for point in point_catalog}
        current_prompt = (
            self._repo.get_book_prompt(book_id) if book_id is not None else None
        )
        catalog_pages = self._catalog_pages(book_id)
        selected_pages, selection_error = self._select_candidate_pages_with_model(
            book_id=book_id,
            book_display_name=book_display_name,
            batch=batch,
            catalog_pages=catalog_pages,
        )
        if selected_pages is None:
            return self._selection_failure_report(
                book_id=book_id,
                batch=batch,
                selection_error=selection_error,
            )
        candidate_pages = selected_pages
        expected_versions = {page.id: page.version for page in candidate_pages}
        allowed_update_targets = {page.id: page for page in candidate_pages}
        allowed_profile_items = {item.id: item for item in profile_items}
        base_prompt = render_batch_user_prompt(
            current_book_id=book_id,
            book_display_name=book_display_name,
            batch=batch,
            candidate_pages=candidate_pages,
            user_index_pages=list(user_index_pages),
            book_index_pages=list(book_index_pages),
            profile_items=profile_items,
            point_catalog=point_catalog,
            omitted_points=omitted_points,
            current_book_prompt=current_prompt,
        )

        validated, validation_errors, llm_failure = self._obtain_validated(
            base_prompt=base_prompt,
            book_id=book_id,
            allowed_update_targets=allowed_update_targets,
            allowed_profile_items=allowed_profile_items,
            allowed_point_targets=allowed_point_targets,
            current_prompt=current_prompt,
            batch_message_ids={message.id for message in batch},
            reader_message_ids={
                message.id for message in batch if message.role == "user"
            },
        )
        if validated is None:
            return self._extraction_failure_report(
                book_id=book_id,
                batch=batch,
                validation_errors=validation_errors,
                llm_failure=llm_failure,
            )

        feedback_to_apply = validated.prompt_feedback
        self._repo.apply_extraction_result(
            operations=validated.operations,
            expected_versions=expected_versions,
            message_ids_to_mark=[message.id for message in batch],
            prompt_version=self.prompt_version,
            now_ms=self._now_ms(),
            profile_updates=validated.profile_updates,
            prompt_feedback=feedback_to_apply,
            point_operations=validated.memory_points,
            expected_point_versions=expected_point_versions,
        )
        self.cooldown_store.clear()
        prompt_updated = bool(
            feedback_to_apply is not None and feedback_to_apply.should_update
        )
        if feedback_to_apply is None:
            prompt_decision_reason = "模型未返回书本提示词判断"
        else:
            prompt_decision_reason = feedback_to_apply.reason.strip()
        return ExtractRunReport(
            status="ok",
            book_id=book_id,
            message_count=len(batch),
            applied_operations=len(validated.operations),
            error=None,
            profile_updates_applied=len(validated.profile_updates),
            memory_points_applied=len(validated.memory_points),
            prompt_updated=prompt_updated,
            prompt_decision_reason=prompt_decision_reason,
        )

    def _selection_failure_report(
        self,
        *,
        book_id: str | None,
        batch: list[DialogueMessage],
        selection_error: str | None,
    ) -> ExtractRunReport:
        fail_now_ms = self._now_ms()
        until_ms = fail_now_ms + int(constants.B_FAILURE_COOLDOWN_S * 1000)
        last_error = selection_error or "页面选择失败"
        self.cooldown_store.set(until_ms, last_error, fail_now_ms)
        return ExtractRunReport(
            status="cooldown_started",
            book_id=book_id,
            message_count=len(batch),
            applied_operations=0,
            error=last_error,
        )

    def _obtain_validated(
        self,
        *,
        base_prompt: str,
        book_id: str | None,
        allowed_update_targets: dict[str, WikiPage],
        allowed_profile_items: dict[int, ProfileItem],
        allowed_point_targets: dict[str, MemoryPoint],
        current_prompt: BookPrompt | None,
        batch_message_ids: set[int],
        reader_message_ids: set[int],
    ) -> tuple[ValidatedExtraction | None, list[str], str | None]:
        validation_errors: list[str] = []
        llm_failure: str | None = None
        validated: ValidatedExtraction | None = None
        for attempt_index in range(constants.B_MAX_ATTEMPTS_PER_RUN):
            user_prompt = base_prompt
            if attempt_index > 0:
                feedback = self._retry_feedback(validation_errors, llm_failure)
                user_prompt = f"{base_prompt}\n\n{feedback}"
            try:
                raw_text = self._call_llm(user_prompt)
            except MemoryConfigError:
                raise
            except (MemoryExtractError, LlmError, TimeoutError, OSError) as exc:
                validation_errors = []
                llm_failure = (
                    f"上一次请求未完成或未返回有效 JSON（{type(exc).__name__}）"
                )
                validated = None
                continue
            try:
                validated = validate_extraction_output(
                    raw_text,
                    current_book_id=book_id,
                    allowed_update_targets=allowed_update_targets,
                    summary_max_chars=constants.B_SUMMARY_MAX_CHARS,
                    body_max_chars=constants.B_BODY_MAX_CHARS,
                    title_max_chars=constants.B_TITLE_MAX_CHARS,
                    batch_message_ids=batch_message_ids,
                    reader_message_ids=reader_message_ids,
                    allowed_profile_items=allowed_profile_items,
                    allowed_point_targets=allowed_point_targets,
                    current_book_prompt=current_prompt,
                )
            except MemoryValidationError as exc:
                validated = None
                reasons = [reason for reason in exc.reasons if reason.strip()]
                validation_errors = reasons or ["输出未通过 JSON 校验"]
                llm_failure = None
                continue
            validation_errors = []
            llm_failure = None
            break
        return validated, validation_errors, llm_failure

    def _extraction_failure_report(
        self,
        *,
        book_id: str | None,
        batch: list[DialogueMessage],
        validation_errors: list[str],
        llm_failure: str | None,
    ) -> ExtractRunReport:
        fail_now_ms = self._now_ms()
        until_ms = fail_now_ms + int(constants.B_FAILURE_COOLDOWN_S * 1000)
        last_error = self._failure_summary(validation_errors, llm_failure)
        self.cooldown_store.set(until_ms, last_error, fail_now_ms)
        log.warning(
            "memory extract failed: book_present=%s messages=%d attempts=%d error=%s",
            book_id is not None,
            len(batch),
            constants.B_MAX_ATTEMPTS_PER_RUN,
            last_error,
        )
        return ExtractRunReport(
            status="cooldown_started",
            book_id=book_id,
            message_count=len(batch),
            applied_operations=0,
            error=last_error,
        )

    def _catalog_pages(self, book_id: str | None) -> list[WikiPage]:
        catalog_pages: list[WikiPage] = list(
            self._repo.list_active_pages(scope="user", book_id=None)
        )
        if book_id is not None:
            catalog_pages.extend(
                self._repo.list_active_pages(scope="book", book_id=book_id)
            )
        return catalog_pages

    def _build_point_catalog(
        self, book_id: str | None
    ) -> tuple[list[Any], int]:
        pool = list(self._repo.list_active_points(scope="user", book_id=None))
        if book_id is not None:
            pool.extend(
                self._repo.list_active_points(scope="book", book_id=book_id)
            )
        pool.sort(key=lambda point: (-point.updated_at_ms, point.id))
        included: list[Any] = []
        used_chars = 0
        for point in pool:
            if len(included) >= constants.B_POINT_CATALOG_MAX_POINTS:
                break
            cost = len(point.content) + constants.B_CATALOG_LINE_OVERHEAD_CHARS
            if (
                included
                and used_chars + cost > constants.B_POINT_CATALOG_MAX_CHARS
            ):
                continue
            included.append(point)
            used_chars += cost
        return included, len(pool) - len(included)


__all__ = [
    "ExtractRunReport",
    "MemoryExtractError",
    "MemoryExtractor",
    "SqliteCooldownStore",
]
