"""B 批次抽取器：组批、调用模型、严格校验、重试反馈与冷却（Spec v2 §8.3）。

真实模型调用照 `harness/compaction/summarizer.py` 的公开范式使用独立
`ProviderCircuitBreaker`、`FallbackExecutor` 与 `prepare_attempt_call`；单测通过
`llm_runner` 注入缝跳过网络。冷却状态默认持久化在 PG `memory_batches_state`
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
from .prompts import B_MEMORY_SYSTEM_PROMPT, render_batch_user_prompt
from .repo import (
    DialogueMessage,
    MemoryConfigError,
    MemoryOperationInput,
    MemoryValidationError,
    WikiPage,
)
from .validation import validate_batch_output

log = logging.getLogger(__name__)

_COOLDOWN_STATE_KEY = "cooldown"
_LLM_TEMPERATURE = 0.2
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


class PgCooldownStore:
    """读写 PG `memory_batches_state` 中 state_key='cooldown' 的冷却记录。"""

    def __init__(self, settings: MemorySettings) -> None:
        self._settings = settings

    def get(self) -> dict | None:
        with db_transaction(self._settings) as conn:
            row = conn.execute(
                "SELECT payload FROM memory_batches_state WHERE state_key = %s",
                (_COOLDOWN_STATE_KEY,),
            ).fetchone()
        if row is None:
            return None
        payload = row.get("payload") if isinstance(row, dict) else row[0]
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except (json.JSONDecodeError, ValueError):
                return None
        if not isinstance(payload, dict):
            return None
        return {
            "until_ms": payload.get("until_ms"),
            "last_error": payload.get("last_error"),
        }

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
                "VALUES (%s, %s::jsonb, %s) "
                "ON CONFLICT (state_key) DO UPDATE SET "
                "payload = EXCLUDED.payload, updated_at_ms = EXCLUDED.updated_at_ms",
                (_COOLDOWN_STATE_KEY, payload, int(now_ms)),
            )

    def clear(self) -> None:
        with db_transaction(self._settings) as conn:
            conn.execute(
                "DELETE FROM memory_batches_state WHERE state_key = %s",
                (_COOLDOWN_STATE_KEY,),
            )


class InMemoryCooldownStore:
    """供单测/无 PG 场景使用的冷却存储。"""

    def __init__(self) -> None:
        self._current: dict | None = None

    def get(self) -> dict | None:
        return dict(self._current) if self._current is not None else None

    def set(
        self, until_ms: int, last_error: str, now_ms: int | None = None
    ) -> None:
        del now_ms
        self._current = {"until_ms": until_ms, "last_error": last_error}

    def clear(self) -> None:
        self._current = None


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
            else PgCooldownStore(settings)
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
            joined = "；".join(validation_errors[:3])
            return f"输出未通过校验：{joined}"[:500]
        return (llm_failure or _NO_TEXT_ERROR)[:300]

    # ------------------------------------------------------------------
    # 模型调用
    # ------------------------------------------------------------------

    def _call_llm(self, user_prompt: str) -> str:
        if self._llm_runner is not None:
            return self._llm_runner(B_MEMORY_SYSTEM_PROMPT, user_prompt)
        if self._llm is None or self._route_plan is None:
            raise MemoryConfigError("记忆抽取未配置模型或路由计划")
        return self._run_llm_request(user_prompt)

    def _run_llm_request(self, user_prompt: str) -> str:
        routes = tuple(getattr(self._route_plan, "routes", ()) or ())
        if not routes:
            raise MemoryConfigError("记忆抽取路由计划为空")
        plan = RoutePlan(routes=routes)
        default_policy = plan.routes[0].retry_policy or RetryPolicy()
        cancel = CancelToken()
        message_tuple = (
            SystemMessage(content=(TextBlock(text=B_MEMORY_SYSTEM_PROMPT),)),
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
                    max_tokens=constants.B_LLM_MAX_TOKENS,
                    temperature=_LLM_TEMPERATURE,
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
                except Exception:
                    pass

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

    def _select_book_id(self, *, manual: bool) -> tuple[bool, Any]:
        counts = self._repo.count_unprocessed_closed_turns()
        threshold = self.settings.turn_threshold
        eligible: list[Any] = []
        for book_key, count in counts.items():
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

    def run_once(self, *, manual: bool = False) -> ExtractRunReport:
        now_ms = self._now_ms()
        if not manual:
            stored = self.cooldown_store.get()
            if isinstance(stored, dict):
                until_ms = stored.get("until_ms")
                if (
                    type(until_ms) is int
                    and now_ms < until_ms
                ):
                    return ExtractRunReport(status="cooldown")

        has_work, book_id = self._select_book_id(manual=manual)
        if not has_work:
            return ExtractRunReport(status="no_work")

        batch: list[DialogueMessage] = self._repo.fetch_unprocessed_batch(
            book_id=book_id,
            max_messages=constants.B_BATCH_MAX_MESSAGES,
            max_dialogue_chars=constants.B_BATCH_USER_PROMPT_MAX_CHARS,
            context_per_message_chars=constants.B_SINGLE_MESSAGE_PROMPT_CHARS,
        )
        if not batch:
            return ExtractRunReport(status="no_work")

        batch_text = "\n".join(message.content for message in batch)
        candidate_pages: list[WikiPage] = list(
            self._wiki_store.select_candidate_pages(
                book_id=book_id,
                batch_text=batch_text,
                max_pages=constants.B_MAX_CANDIDATE_PAGES,
                max_total_chars=constants.B_CANDIDATE_FULL_MAX_CHARS,
            )
        )
        expected_versions = {page.id: page.version for page in candidate_pages}
        allowed_update_targets = {page.id: page for page in candidate_pages}
        user_index_pages, book_index_pages = self._wiki_store.list_index(book_id)
        book_display_name = self._resolve_book_display_name(book_id)

        base_prompt = render_batch_user_prompt(
            current_book_id=book_id,
            book_display_name=book_display_name,
            batch=batch,
            candidate_pages=candidate_pages,
            user_index_pages=list(user_index_pages),
            book_index_pages=list(book_index_pages),
        )

        validation_errors: list[str] = []
        llm_failure: str | None = None
        operations: list[MemoryOperationInput] | None = None
        batch_message_ids = {message.id for message in batch}

        for attempt_index in range(constants.B_MAX_ATTEMPTS_PER_RUN):
            user_prompt = base_prompt
            if attempt_index > 0:
                feedback = self._retry_feedback(validation_errors, llm_failure)
                user_prompt = f"{base_prompt}\n\n{feedback}"
            try:
                raw_text = self._call_llm(user_prompt)
            except MemoryConfigError:
                raise
            except Exception as exc:
                validation_errors = []
                llm_failure = (
                    f"上一次请求未完成或未返回有效 JSON（{type(exc).__name__}）"
                )
                operations = None
                continue
            try:
                operations = validate_batch_output(
                    raw_text,
                    current_book_id=book_id,
                    allowed_update_targets=allowed_update_targets,
                    summary_max_chars=constants.B_SUMMARY_MAX_CHARS,
                    body_max_chars=constants.B_BODY_MAX_CHARS,
                    title_max_chars=constants.B_TITLE_MAX_CHARS,
                    batch_message_ids=batch_message_ids,
                )
            except MemoryValidationError as exc:
                operations = None
                reasons = [reason for reason in exc.reasons if reason.strip()]
                validation_errors = reasons or ["输出未通过 JSON 校验"]
                llm_failure = None
                continue
            validation_errors = []
            llm_failure = None
            break

        if operations is None:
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

        self._repo.apply_extraction_result(
            operations=operations,
            expected_versions=expected_versions,
            message_ids_to_mark=[message.id for message in batch],
            prompt_version=self.prompt_version,
            now_ms=self._now_ms(),
        )
        self.cooldown_store.clear()
        return ExtractRunReport(
            status="ok",
            book_id=book_id,
            message_count=len(batch),
            applied_operations=len(operations),
            error=None,
        )


__all__ = [
    "ExtractRunReport",
    "InMemoryCooldownStore",
    "MemoryExtractError",
    "MemoryExtractor",
    "PgCooldownStore",
]
