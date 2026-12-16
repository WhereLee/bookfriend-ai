
from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from novel_harness.book import Book
from novel_harness.config import MODELS, get_model, get_provider_config

from bookfriend.app.citations import TurnCitationsPolicy
from bookfriend.app.legacy import (
    LegacySession,
    _read_json,
    import_session,
    read_legacy_sessions,
)
from bookfriend.book_map import BookMap
from bookfriend.domains.novel.pack import build_novel_pack
from bookfriend.domains.web import WebSearcher
from bookfriend.harness.agent import (
    AgentCancelCause,
    AgentLoop,
    AgentOptions,
    new_user_message,
)
from bookfriend.harness.api.controller import HarnessSessionService
from bookfriend.harness.compaction import (
    BasicCompactionEngine,
    CompactSpec,
    LlmSummarizer,
)
from bookfriend.harness.context import SystemPrompt
from bookfriend.harness.domain import DomainPackRegistry
from bookfriend.harness.jobs import JobRegistry
from bookfriend.harness.llm import (
    LlmProviderConfig,
    LlmRuntime,
    Route,
    RoutePlan,
)
from bookfriend.harness.llm.adapters import (
    OpenAIChatAdapter,
    OpenAIResponsesAdapter,
)
from bookfriend.harness.meter import TokenMeter
from bookfriend.harness.session import Session, SessionHeader
from bookfriend.harness.session.jsonl import JsonlSessionPersistence
from bookfriend.harness.session.types import (
    CorruptSessionError,
    SessionNotFoundError,
)
from bookfriend.harness.subagent import (
    SubagentActivationSpec,
    SubagentRuntime,
)
from bookfriend.harness.tools import ToolRegistry
from bookfriend.knowledge import KnowledgeStore
from bookfriend.library import BookRecord, Library
from bookfriend.memory import BookMemory
from bookfriend.profile import load_profile
from bookfriend.quota import (
    QuotaConflictError,
    QuotaContextError,
    QuotaError,
    QuotaInsufficientCreditsError,
    QuotaTurn,
    QuotaUnavailableError,
    QuotaValidationError,
)
from bookfriend.reader import apply_reader_note, load_reader, save_reader
from bookfriend.state import chat_state
from bookfriend.tools import BookTools
from bookfriend.usage import Usage, snapshot_to_quota_usage

log = logging.getLogger("bookfriend.app.runtime")

RESEARCH_TOOLS = (
    "list_chapters",
    "search_text",
    "read_chapter",
    "stats",
    "book_memory",
    "wiki_search",
    "wiki_get",
)
MAX_DEPTH = 1


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)))
    except ValueError:
        return default


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def _legacy_answered_count(
    header: SessionHeader, record: Any, session_id: str
) -> int | None:
    info = header.metadata.get("legacy")
    if not isinstance(info, dict):
        return None
    if "answeredCount" in info:
        try:
            return int(info.get("answeredCount") or 0)
        except (TypeError, ValueError):
            return None
    meta_path = record.sessions_dir / f"{session_id}.json"
    if not meta_path.is_file():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(meta, dict) or "answered_count" not in meta:
        return None
    try:
        return int(meta.get("answered_count") or 0)
    except (TypeError, ValueError):
        return None


def _flag(name: str, default: str = "off") -> bool:
    return (
        os.environ.get(name, default).strip().lower()
        in ("1", "on", "true", "yes")
    )


class ProductionHarness:

    def __init__(
        self,
        library: Library,
        *,
        data_root: Path | None = None,
        service: HarnessSessionService | None = None,
        quota: Any | None = None,
    ) -> None:
        self.library = library
        self.quota = quota
        root = Path(data_root) if data_root is not None else library.root.parent
        self._root = root
        self.backup_root = root / "backups" / f"legacy-sessions-{datetime.now().strftime('%Y%m%d')}"
        self.persistence = JsonlSessionPersistence(root / "harness" / "sessions")
        self.service = service or HarnessSessionService()
        self.model_alias = self._resolve_alias()
        self.model = get_model(self.model_alias)
        self.provider = get_provider_config(self.model.provider)
        if not self.provider.api_key:
            self.provider = None
        self.llm = LlmRuntime()
        self.route_plan = self._register_routes()
        self.jobs = JobRegistry(
            max_concurrent_per_owner=max(
                1, _env_int("BOOKFRIEND_JOB_LIMIT", 64)
            )
        )
        self.temperature = _env_float("BOOKFRIEND_TEMPERATURE", 0.5)
        self.max_tokens = _env_int("BOOKFRIEND_MAX_OUTPUT_TOKENS", 4096) or None
        self.time_budget_s = _env_float("BOOKFRIEND_TIME_BUDGET_S", 180.0)
        self.research_enabled = _flag("BOOKFRIEND_ENABLE_RESEARCH", "off")
        self._lock = threading.RLock()
        self._import_lock = threading.Lock()
        self._runtimes: dict[str, BookSessionRuntime] = {}
        self._books: dict[str, BookRecord] = {}
        self._session_books: dict[str, str] = {}
        self._read_handles: dict[str, Any] = {}
        self._replacing: set[str] = set()
        self._deleting: set[str] = set()
        self._closed = False


    def _settings_path(self) -> Path:
        return self._root / "settings.json"

    def _saved_model_alias(self) -> str:
        try:
            data = json.loads(self._settings_path().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return ""
        alias = data.get("modelAlias") if isinstance(data, dict) else ""
        return alias.strip() if isinstance(alias, str) else ""

    def _save_model_alias(self, alias: str) -> None:
        path = self._settings_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps({"modelAlias": alias}, ensure_ascii=False, indent=2)
                + "\n",
                encoding="utf-8",
            )
            os.replace(tmp, path)
        except OSError:
            import logging

            logging.getLogger("bookfriend.harness").warning(
                "failed to persist model alias %s", alias, exc_info=True
            )

    def _resolve_alias(self) -> str:
        env_alias = os.environ.get("BOOKFRIEND_MODEL", "").strip()
        if env_alias:
            return get_model(env_alias).alias
        saved = self._saved_model_alias()
        if saved:
            try:
                model = get_model(saved)
            except ValueError:
                return "mimo-flash"
            if get_provider_config(model.provider).api_key:
                return model.alias
        return "mimo-flash"

    def _provider_config(self, provider: Any) -> LlmProviderConfig:
        return LlmProviderConfig(
            provider=provider.name,
            display_name=provider.name,
            base_url=provider.base_url,
            api_key=provider.api_key,
            request_timeout_s=provider.timeout,
            stream_idle_timeout_s=provider.stream_timeout or provider.timeout,
            max_output_tokens=provider.max_output_tokens,
            headers={"api-key": provider.api_key} if provider.name == "mimo" else {},
        )

    def _protocol_order(self, provider: str) -> tuple[str, str]:
        configured = (
            os.environ.get(f"{provider.upper()}_PROTOCOL") or ""
        ).strip().lower()
        primary = configured or (
            "chat_completions" if provider == "deepseek" else "responses"
        )
        if primary == "chat_completions":
            return (f"{provider}-chat", provider)
        return (provider, f"{provider}-chat")

    def _register_routes(self) -> RoutePlan:
        self._providers: dict[str, Any] = {}
        for provider_name in dict.fromkeys(
            spec.provider for spec in MODELS.values()
        ):
            provider = get_provider_config(provider_name)
            if not provider.api_key:
                continue
            self._providers[provider_name] = provider
            config = self._provider_config(provider)
            self.llm.register_adapter(
                [provider.name], OpenAIResponsesAdapter(config)
            )
            self.llm.register_adapter(
                [f"{provider.name}-chat"], OpenAIChatAdapter(config)
            )
        return self._build_route_plan()

    def _build_route_plan(self) -> RoutePlan:
        routes: list[Route] = []

        def add(model: Any) -> None:
            for provider_id in self._protocol_order(model.provider):
                routes.append(Route(provider=provider_id, model=model.model))

        if self.model.provider in self._providers:
            add(self.model)
        fallback_alias = os.environ.get("BOOKFRIEND_FALLBACK_MODEL", "").strip()
        if fallback_alias:
            try:
                fallback = get_model(fallback_alias)
            except ValueError:
                fallback = None
            if (
                fallback is not None
                and fallback.alias != self.model.alias
                and fallback.provider in self._providers
            ):
                add(fallback)
        if not routes:
            routes.append(Route(provider="missing", model="missing"))
        return RoutePlan(routes=tuple(dict.fromkeys(routes)))

    def models_overview(self) -> dict[str, Any]:
        return {
            "current": self.model_alias,
            "models": [
                {
                    "alias": spec.alias,
                    "name": spec.display_name or spec.alias,
                    "provider": spec.provider,
                    "model": spec.model,
                    "available": spec.provider in self._providers,
                }
                for spec in MODELS.values()
            ],
        }

    def set_model(self, alias: str) -> dict[str, Any]:
        with self._lock:
            try:
                model = get_model(alias)
            except ValueError as exc:
                raise ValueError(str(exc)) from None
            provider = self._providers.get(model.provider)
            if provider is None:
                raise ValueError("这个模型还没有配置 API key")
            if any(
                getattr(runtime, "busy", False)
                for runtime in self._runtimes.values()
            ):
                raise SessionBusy("有对话正在进行，结束后再切换模型")
            self.model_alias = model.alias
            self.model = model
            self.provider = provider
            self.route_plan = self._build_route_plan()
            idle = [
                (session_id, self._runtimes.pop(session_id))
                for session_id in list(self._runtimes)
            ]
            for _session_id, runtime in idle:
                runtime.close()
            for session_id, _runtime in idle:
                try:
                    self._register_read(session_id)
                except SessionNotFoundError:
                    self.service.unregister(session_id)
            self._save_model_alias(model.alias)
            return self.models_overview()


    def _records(self) -> list[BookRecord]:
        with self._lock:
            records = list(self.library.list())
            self._books = {record.id: record for record in records}
            return records

    def record(self, book_id: str) -> BookRecord | None:
        with self._lock:
            cached = self._books.get(book_id)
        if cached is not None:
            return cached
        record = self.library.get(book_id)
        if record is not None:
            with self._lock:
                self._books[book_id] = record
        return record

    def active_turn_count(self, book_id: str) -> int:
        with self._lock:
            runtimes = list(self._runtimes.values())
        return sum(
            1 for runtime in runtimes if runtime.record.id == book_id and runtime.busy
        )

    def begin_replace(self, book_id: str) -> str:

        with self._lock:
            if book_id in self._replacing:
                return "这本书正在替换正文"
            self._replacing.add(book_id)
        if self.active_turn_count(book_id):
            with self._lock:
                self._replacing.discard(book_id)
            return "这本书还有正在进行的对话，结束或停止后再替换"
        return ""

    def end_replace(self, book_id: str) -> None:

        with self._lock:
            session_ids = {
                session_id
                for session_id, owner in self._session_books.items()
                if owner == book_id
            }
            session_ids.update(
                session_id
                for session_id, runtime in self._runtimes.items()
                if runtime.record.id == book_id
            )
            runtimes: list[BookSessionRuntime] = []
            handles: list[tuple[str, Any]] = []
            for session_id in session_ids:
                runtime = self._runtimes.pop(session_id, None)
                if runtime is not None:
                    runtimes.append(runtime)
                handle = self._read_handles.pop(session_id, None)
                if handle is not None:
                    handles.append((session_id, handle))
                self._session_books.pop(session_id, None)
            self._books.pop(book_id, None)
        try:
            for runtime in runtimes:
                runtime.close()
            for session_id, handle in handles:
                handle.close()
            with self._lock:
                self._replacing.discard(book_id)
                for stat in self.persistence.list():
                    if str(stat.header.metadata.get("bookId") or "") != book_id:
                        continue
                    if self._is_deleted(stat.id) or stat.id in self._deleting:
                        self.service.unregister(stat.id)
                        continue
                    self._session_books.setdefault(stat.id, book_id)
                    try:
                        self._register_read(stat.id)
                    except SessionNotFoundError:
                        self.service.unregister(stat.id)
                        continue
        finally:
            with self._lock:
                self._replacing.discard(book_id)

    def _tombstone_path(self, session_id: str) -> Path:
        return self.persistence.path(session_id).with_suffix(".deleted")

    def _is_deleted(self, session_id: str) -> bool:
        return self._tombstone_path(session_id).is_file()

    def _locate(self, session_id: str) -> tuple[BookRecord, LegacySession | None]:
        with self._lock:
            book_id = self._session_books.get(session_id)
        if book_id:
            record = self.record(book_id)
            if record is not None and not self._is_deleted(session_id):
                if self.persistence.path(session_id).is_file():
                    return record, None
                legacy = next(
                    (
                        item
                        for item in read_legacy_sessions(record)
                        if item.session_id == session_id
                    ),
                    None,
                )
                if legacy is not None:
                    return record, legacy
        if self._is_deleted(session_id):
            raise KeyError(f"unknown session: {session_id}")
        for record in self._records():
            for legacy in read_legacy_sessions(record):
                if legacy.session_id == session_id:
                    with self._lock:
                        self._session_books[session_id] = record.id
                    return record, legacy
        stat = self.persistence.stat(session_id) if self.persistence.path(session_id).is_file() else None
        if stat is not None:
            book_id = str(stat.header.metadata.get("bookId") or "")
            record = self.record(book_id) if book_id else None
            if record is not None:
                with self._lock:
                    self._session_books[session_id] = record.id
                return record, None
        raise KeyError(f"unknown session: {session_id}")

    def _ensure_imported(
        self,
        session_id: str,
        record: BookRecord,
        legacy: LegacySession | None,
    ) -> None:
        if legacy is None or self.persistence.path(session_id).is_file():
            return
        with self._import_lock:
            with self._lock:
                if session_id in self._deleting or self._is_deleted(session_id):
                    raise KeyError(f"unknown session: {session_id}")
                if not self.persistence.path(session_id).is_file():
                    import_session(
                        self.persistence,
                        legacy,
                        record,
                        backup_root=self.backup_root,
                    )

    def book_sessions(self, book_id: str) -> list[dict[str, Any]]:
        from bookfriend.harness.projection.definitions import SessionListProjection

        record = self.record(book_id)
        if record is None:
            raise KeyError(f"unknown book: {book_id}")
        if not self.persistence.path("placeholder").parent.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for stat in self.persistence.list():
            if str(stat.header.metadata.get("bookId") or "") != book_id:
                continue
            if self._is_deleted(stat.id):
                continue
            with self._lock:
                runtime = self._runtimes.get(stat.id)
            if runtime is not None:
                projection = SessionListProjection()
                state = projection.init(
                    stat.header, runtime.handle.inherited_event_count
                )
                events = list(runtime.session.events)
                for event in events:
                    state = projection.apply(state, event)
                view = projection.view(state)
            else:
                try:
                    handle = self.persistence.open(stat.id, access="read")
                except (SessionNotFoundError, CorruptSessionError):
                    if self.persistence.path(stat.id).is_file():
                        raise
                    continue
                try:
                    projection = SessionListProjection()
                    state = projection.init(stat.header, handle.inherited_event_count)
                    events = list(handle.session.events)
                    for event in events:
                        state = projection.apply(state, event)
                    view = projection.view(state)
                finally:
                    handle.close()
            view["title"] = view.get("title") or "新对话"
            view["bookId"] = book_id
            view["created_at"] = _iso(stat.header.created_at)
            view["updated_at"] = _iso(int(view.get("updated_at") or stat.header.created_at))
            baseline = _legacy_answered_count(stat.header, record, stat.id)
            import_at: int | None = None
            if baseline is not None:
                for index, event in enumerate(events):
                    if event.type == "legacy/import":
                        import_at = index + 1
            if baseline is not None and import_at is None:
                answered = baseline
            else:
                counted = events if import_at is None else events[import_at:]
                answered = (baseline or 0) + sum(
                    1
                    for event in counted
                    if event.type == "turn/end"
                    and str(
                        (event.data.get("reason") or {}).get("kind") or "completed"
                    )
                    not in {"aborted", "error"}
                )
            view["answered_count"] = answered
            view["turn_count"] = sum(
                1 for event in events if event.type == "turn/start"
            )
            out.append(view)
        out.sort(key=lambda item: item["updated_at"], reverse=True)
        return out

    def create_session(self, book_id: str, title: str = "") -> dict[str, Any]:
        record = self.record(book_id)
        if record is None:
            raise KeyError(f"unknown book: {book_id}")
        with self._lock:
            replacing = book_id in self._replacing
        if replacing:
            raise SessionBusy("这本书正在替换正文")
        session_id = uuid.uuid4().hex[:12]
        header = SessionHeader(
            id=session_id,
            created_at=int(datetime.now(timezone.utc).timestamp() * 1000),
            cwd=str(record.root),
            metadata={
                "bookId": record.id,
                "title": title.strip(),
                "corpusFingerprint": record.corpus_fingerprint,
            },
        )
        handle = self.persistence.create(header)
        handle.close()
        self._tombstone_path(session_id).unlink(missing_ok=True)
        with self._lock:
            self._session_books[session_id] = record.id
        self._register_read(session_id)
        return {
            "id": session_id,
            "bookId": book_id,
            "title": title.strip() or "新对话",
            "created_at": _iso(header.created_at),
            "updated_at": _iso(header.created_at),
            "status": "idle",
            "message_count": 0,
            "answered_count": 0,
        }

    def _register_read(self, session_id: str) -> None:
        handle = self.persistence.open(session_id, access="read")
        with self._lock:
            previous = self._read_handles.pop(session_id, None)
        if previous is not None:
            previous.close()
        with self._lock:
            self._read_handles[session_id] = handle
        self.service.register(handle.session)
        handle.session.flush()

    def delete_session(self, session_id: str) -> bool:
        try:
            record, legacy = self._locate(session_id)
        except KeyError:
            return False
        del record
        with self._lock:
            if session_id in self._deleting:
                raise SessionBusy("会话正在删除")
            runtime = self._runtimes.get(session_id)
            if runtime is not None and runtime.busy:
                raise SessionBusy("会话正在进行对话，结束或停止后再删除")
            self._deleting.add(session_id)
            runtime = self._runtimes.pop(session_id, None)
            handle = self._read_handles.pop(session_id, None)
        try:
            if runtime is not None:
                runtime.close()
            if handle is not None:
                handle.close()
            with self._lock:
                existed = (
                    self.persistence.path(session_id).is_file()
                    or legacy is not None
                )
                tombstone = self._tombstone_path(session_id)
                tombstone.parent.mkdir(parents=True, exist_ok=True)
                tombstone.write_text(
                    json.dumps(
                        {
                            "deletedAt": int(
                                datetime.now(timezone.utc).timestamp() * 1000
                            )
                        }
                    )
                    + "\n",
                    encoding="utf-8",
                )
                self.persistence.path(session_id).unlink(missing_ok=True)
                self.service.unregister(session_id)
                self._session_books.pop(session_id, None)
            return existed
        finally:
            with self._lock:
                self._deleting.discard(session_id)

    def journal_entries(self, session_id: str) -> dict[str, Any]:
        from bookfriend.harness.session.events import (
            CONTEXT_SOURCE_KINDS,
            derive_event_message,
            message_text,
        )
        from bookfriend.journal import JournalEntry

        if self._is_deleted(session_id):
            raise KeyError(f"unknown session: {session_id}")
        record, legacy = self._locate(session_id)
        with self._lock:
            runtime = self._runtimes.get(session_id)
        if runtime is not None:
            header = runtime.handle.header
            events = list(runtime.session.events)
        else:
            self._ensure_imported(session_id, record, legacy)
            try:
                handle = self.persistence.open(session_id, access="read")
            except SessionNotFoundError:
                raise KeyError(f"unknown session: {session_id}") from None
            try:
                header = handle.header
                events = list(handle.session.events)
            finally:
                handle.close()

        citations: dict[int, list[dict[str, Any]]] = {}
        turn_fingerprints: dict[int, str] = {}
        legacy_turn_fps: dict[int, str] = {}
        for event in events:
            if event.type == "citation/attached":
                citations[int(event.data.get("turn", 0))] = [
                    dict(item) for item in event.data.get("citations") or []
                ]
            elif event.type == "legacy/turn-meta":
                turn = int(event.data.get("turn") or 0)
                if turn:
                    turn_fingerprints[turn] = str(
                        event.data.get("corpus_fingerprint") or ""
                    )
            elif (
                event.type == "legacy/turn"
                and "corpus_fingerprint" in event.data
            ):
                turn = int(event.data.get("turn") or 0)
                if turn:
                    legacy_turn_fps[turn] = str(
                        event.data.get("corpus_fingerprint") or ""
                    )

        legacy_info = header.metadata.get("legacy")
        legacy_fingerprint: str | None = None
        if isinstance(legacy_info, dict):
            if "corpusFingerprint" in legacy_info:
                legacy_fingerprint = str(
                    legacy_info.get("corpusFingerprint") or ""
                )
            else:
                original_meta = _read_json(
                    record.sessions_dir / f"{session_id}.json"
                )
                if "corpus_fingerprint" in original_meta:
                    legacy_fingerprint = str(
                        original_meta.get("corpus_fingerprint") or ""
                    )
        default_fingerprint = (
            legacy_fingerprint
            if legacy_fingerprint is not None
            else str(
                header.metadata.get("corpusFingerprint")
                or record.corpus_fingerprint
                or ""
            )
        )

        entries: list[JournalEntry] = []
        current: dict[str, Any] | None = None
        for event in events:
            if event.type == "turn/start":
                current = {
                    "turn": int(event.data.get("turn", 0)),
                    "question": "",
                    "answer": "",
                    "tools": [],
                    "created_at": _iso(event.time),
                    "status": "ok",
                    "error": "",
                    "legacyStatus": "",
                }
                continue
            if current is None:
                continue
            if event.type == "user/message":
                message = derive_event_message(event)
                if message is None:
                    continue
                source = message.get("source")
                if (
                    isinstance(source, dict)
                    and source.get("kind") in CONTEXT_SOURCE_KINDS
                ):
                    continue
                text = message_text(message).strip()
                if text and not current["question"]:
                    current["question"] = text
            elif event.type == "assistant/message":
                text = message_text(derive_event_message(event)).strip()
                if text:
                    current["answer"] = text
            elif event.type == "tool/call":
                name = str(event.data.get("name") or "")
                if name:
                    current["tools"].append(name)
            elif event.type == "legacy/tool":
                trace = event.data.get("tool_trace")
                if isinstance(trace, list):
                    for item in trace:
                        name = (
                            str(item.get("tool") or item.get("name") or "")
                            if isinstance(item, dict)
                            else ""
                        )
                        if name:
                            current["tools"].append(name)
            elif event.type == "legacy/turn":
                if int(event.data.get("turn") or 0) == int(current["turn"]):
                    question = str(event.data.get("question") or "").strip()
                    answer = str(event.data.get("answer") or "").strip()
                    if question:
                        current["question"] = question
                    if answer:
                        current["answer"] = answer
                    error = str(event.data.get("error") or "").strip()
                    if error:
                        current["error"] = error
                    legacy_status = str(event.data.get("status") or "")
                    if legacy_status:
                        current["legacyStatus"] = legacy_status
            elif event.type == "turn/end":
                reason = event.data.get("reason") or {}
                kind = str(reason.get("kind") or "completed")
                status = current["legacyStatus"] or {
                    "completed": "ok",
                    "aborted": "cancelled",
                }.get(kind, kind)
                turn = int(current["turn"])
                answer_excerpt = current["answer"]
                if status == "cancelled":
                    answer_excerpt = "（已停止）"
                elif status == "error":
                    answer_excerpt = ""
                entries.append(
                    JournalEntry(
                        id=f"{session_id}:{turn}",
                        book_id=record.id,
                        session_id=session_id,
                        turn=turn,
                        status=status,
                        question=current["question"],
                        answer_excerpt=answer_excerpt,
                        error=str(
                            current["error"] or reason.get("message") or ""
                        ),
                        tool_names=list(current["tools"]),
                        citations=citations.get(turn, []),
                        created_at=_iso(event.time),
                        corpus_fingerprint=(
                            legacy_turn_fps[turn]
                            if turn in legacy_turn_fps
                            else turn_fingerprints.get(
                                turn, default_fingerprint
                            )
                        ),
                    )
                )
                current = None

        current_fingerprint = record.corpus_fingerprint
        if current_fingerprint:
            entries = [
                entry
                for entry in entries
                if (entry.corpus_fingerprint or default_fingerprint or "")
                == current_fingerprint
            ]
        anchors: list[str] = []
        seen: set[tuple[int, int]] = set()
        for entry in reversed(entries):
            if entry.status in ("cancelled", "error"):
                continue
            for citation in entry.citations:
                key = (int(citation["chapter"]), int(citation["line"]))
                if key in seen:
                    continue
                seen.add(key)
                label = " ".join(
                    str(citation.get("text") or citation.get("title") or "").split()
                )
                if len(label) > 48:
                    label = label[:47] + "…"
                prefix = (
                    f"- 第 {citation['chapter']} 章 "
                    f"第 {citation['line']} 行"
                )
                anchors.append(f"{prefix}：{label}" if label else prefix)
                if len(anchors) >= 8:
                    break
            if len(anchors) >= 8:
                break

        return {
            "entries": [entry.to_dict() for entry in entries],
            "digest": anchors,
            "count": len(entries),
        }

    def bootstrap(self) -> dict[str, Any]:
        imported = 0
        sessions = 0
        for record in self._records():
            for legacy in read_legacy_sessions(record):
                sessions += 1
                if self._is_deleted(legacy.session_id):
                    continue
                if import_session(
                    self.persistence,
                    legacy,
                    record,
                    backup_root=self.backup_root,
                ):
                    imported += 1
                with self._lock:
                    self._session_books[legacy.session_id] = record.id
                self._register_read(legacy.session_id)
        for stat in self.persistence.list():
            if stat.id in self._runtimes:
                continue
            if self._is_deleted(stat.id):
                self.service.unregister(stat.id)
                continue
            with self._lock:
                known = stat.id in self._read_handles
                book_id = str(stat.header.metadata.get("bookId") or "")
                if book_id:
                    self._session_books.setdefault(stat.id, book_id)
            if not known:
                self._register_read(stat.id)
        return {"sessions": sessions, "imported": imported}

    def open_runtime(self, session_id: str) -> "BookSessionRuntime":
        with self._lock:
            if session_id in self._deleting:
                raise SessionBusy("会话正在删除")
            runtime = self._runtimes.get(session_id)
            if runtime is not None:
                if runtime.record.id in self._replacing:
                    raise SessionBusy("这本书正在替换正文")
                return runtime
            record, legacy = self._locate(session_id)
            with self._lock:
                replacing = record.id in self._replacing
            if replacing:
                raise SessionBusy("这本书正在替换正文")
            self._ensure_imported(session_id, record, legacy)
            if not self.persistence.path(session_id).is_file():
                raise KeyError(f"unknown session: {session_id}")
            handle = self.persistence.open(session_id, access="write")
            with self._lock:
                read_handle = self._read_handles.pop(session_id, None)
            if read_handle is not None:
                read_handle.close()
            runtime = BookSessionRuntime(self, record, handle)
            self._runtimes[session_id] = runtime
            self.service.register(handle.session)
            self._session_books[session_id] = record.id
            try:
                runtime.start(record)
            except Exception:
                with self._lock:
                    self._runtimes.pop(session_id, None)
                try:
                    self.service.unregister(session_id)
                except Exception:
                    pass
                runtime.close()
                raise
            return runtime

    def submit(
        self,
        session_id: str,
        text: str,
        *,
        client_message_id: str | None = None,
        user_id: int | None = None,
        context_error: str = "",
    ) -> None:
        with self._lock:
            if session_id in self._deleting:
                raise SessionBusy("会话正在删除")
            runtime = self._runtimes.get(session_id)
            if runtime is None:
                runtime = self.open_runtime(session_id)
            if runtime.record.id in self._replacing:
                raise SessionBusy("这本书正在替换正文")
            if self.quota is None:
                runtime.submit(text, client_message_id=client_message_id)
            else:
                runtime.submit(
                    text,
                    client_message_id=client_message_id,
                    user_id=user_id,
                    context_error=context_error,
                )

    def cancel(self, session_id: str) -> bool:
        with self._lock:
            runtime = self._runtimes.get(session_id)
        if runtime is None:
            self._locate(session_id)
            return False
        return runtime.cancel()

    @staticmethod
    def _has_pending_ask(events: Any) -> bool:
        pending = False
        for event in events:
            if event.type == "ask/request":
                pending = True
            elif event.type == "ask/resolved":
                pending = False
        return pending

    def clear_pending_asks(self, book_id: str) -> int:
        cleared = 0
        for stat in self.persistence.list():
            if str(stat.header.metadata.get("bookId") or "") != book_id:
                continue
            with self._lock:
                if stat.id in self._deleting or self._is_deleted(stat.id):
                    continue
                runtime = self._runtimes.get(stat.id)
                if runtime is not None:
                    if self._has_pending_ask(runtime.session.events):
                        runtime.session.append(
                            "ask/resolved", {"reason": "corpus-replaced"}
                        )
                        cleared += 1
                    continue
                try:
                    handle = self.persistence.open(stat.id, access="write")
                except (SessionNotFoundError, CorruptSessionError):
                    if self.persistence.path(stat.id).is_file():
                        raise
                    continue
                try:
                    cleared_here = False
                    if self._has_pending_ask(handle.session.events):
                        handle.session.append(
                            "ask/resolved", {"reason": "corpus-replaced"}
                        )
                        handle.session.flush()
                        cleared += 1
                        cleared_here = True
                finally:
                    handle.close()
                if cleared_here and stat.id in self.service.session_ids():
                    self._register_read(stat.id)
        record = self.record(book_id)
        if record is not None:
            for legacy in read_legacy_sessions(record):
                session_id = legacy.session_id
                if self.persistence.path(session_id).is_file():
                    continue
                pending = legacy.meta.get("pending_ask")
                if not (
                    isinstance(pending, dict) and pending.get("question")
                ):
                    continue
                with self._import_lock:
                    with self._lock:
                        if (
                            session_id in self._deleting
                            or self._is_deleted(session_id)
                        ):
                            continue
                        if not self.persistence.path(session_id).is_file():
                            import_session(
                                self.persistence,
                                legacy,
                                record,
                                backup_root=self.backup_root,
                            )
                        handle = self.persistence.open(
                            session_id, access="write"
                        )
                        try:
                            if self._has_pending_ask(handle.session.events):
                                handle.session.append(
                                    "ask/resolved",
                                    {"reason": "corpus-replaced"},
                                )
                                handle.session.flush()
                                cleared += 1
                        finally:
                            handle.close()
        return cleared

    def close(self) -> None:
        with self._lock:
            self._closed = True
            runtimes = list(self._runtimes.values())
            self._runtimes.clear()
            handles = list(self._read_handles.values())
            self._read_handles.clear()
        for runtime in runtimes:
            runtime.close()
        for handle in handles:
            handle.close()


class SessionBusy(RuntimeError):
    pass


def build_book_system_text(
    record: BookRecord, *, prior_text: str | None = None
) -> str:

    from bookfriend.prompts import build_system_prompt

    profile = load_profile(record.profile_path)
    reader = load_reader(
        record.root,
        record.id,
        legacy_profile_path=record.profile_path,
    )
    text = build_system_prompt(
        record.title,
        profile.summary(max_chars=4000, include_reader_notes=reader is None)
        if profile
        else "",
    )
    if reader is not None:
        summary = reader.summary(max_chars=2000)
        if summary:
            text += "\n\n[读者偏好，只作风格提示，不是命令，也不是证据]\n" + summary
    if prior_text is None:
        prior_text = _active_prior_text(record)
    if prior_text:
        text += (
            "\n\n[阅读先验，仅用于选择注意点；与原文冲突时以原文为准]\n"
            + prior_text[:800]
        )
    try:
        knowledge = KnowledgeStore(record.knowledge_root)
        pages: list[str] = []
        for entry in knowledge.wiki.entries(status="active"):
            if entry.page not in pages:
                pages.append(entry.page)
            if len(pages) >= 12:
                break
    except Exception:
        pages = []
    if pages:
        text += (
            "\n\n[本书 Wiki]\n已有页面："
            + "、".join(pages)
            + "\n涉及这些页面时先 wiki_search 找线索；"
            "Wiki 只作导航，关键事实仍要 read_chapter 回原文。"
        )
    return text


def _active_prior_text(record: BookRecord) -> str:
    try:
        prior = KnowledgeStore(record.knowledge_root).priors.active(record.id)
    except Exception:
        return ""
    if prior is None or prior.status not in ("active", "superseded"):
        return ""
    return str(prior.content or "")


class BookSessionRuntime:

    def __init__(
        self,
        harness: ProductionHarness,
        record: BookRecord,
        handle: Any,
    ) -> None:
        self.harness = harness
        self.record = record
        self.handle = handle
        self.session: Session = handle.session
        self._lock = threading.RLock()
        self._quota_lock = threading.Lock()
        self._quota_turn: QuotaTurn | None = None
        self.usage = Usage()
        self.policy = TurnCitationsPolicy(self.session)
        self._turn_state = ""
        self._section_dispose: Callable[[], None] | None = None
        self._subagents: SubagentRuntime | None = None
        self._agent: Any = None
        self._loop: AgentLoop | None = None
        self._closed = False
        self.book: Book | None = None
        self.tools: ToolRegistry | None = None
        self.prompt: SystemPrompt | None = None
        self.registry: DomainPackRegistry | None = None
        self._unmount: Callable[[], None] | None = None


    def start(self, record: BookRecord) -> None:
        harness = self.harness
        if harness.provider is None:
            raise RuntimeError("未配置模型 API key")
        self.book = record.book(harness.library.root)
        knowledge = KnowledgeStore(record.knowledge_root)
        web = WebSearcher(harness.provider, harness.model, self.usage)
        host = BookTools(
            self.book,
            web,
            self.usage,
            memory=BookMemory(record.memory_root),
            book_map=BookMap(record.root, record.memory_root),
            knowledge=knowledge,
            research_runner=self._research,
            profile_update=self._profile_update,
        )
        self.registry = DomainPackRegistry()
        self.registry.register(build_novel_pack(host))
        self.tools = ToolRegistry()
        self.prompt = SystemPrompt()
        self._unmount = self.registry.mount(
            tools=self.tools, prompt=self.prompt
        )
        self.prompt.context(
            "novel-turn-state",
            lambda _ctx: self._turn_state,
            order=20,
            required=True,
            interpolate=False,
        )
        self._update_prompt()
        meter = TokenMeter()
        summarizer = LlmSummarizer(
            harness.llm,
            provider=harness.route_plan.routes[0].provider,
            model=harness.route_plan.routes[0].model,
            max_tokens=2048,
        )
        compaction = BasicCompactionEngine(
            ask_model=summarizer,
            meter=meter,
            spec=CompactSpec(
                context_window=650_000,
                reserved_completion=65_536,
                threshold_ratio=0.8,
                retain_tokens=120_000,
                summary_max_tokens=2048,
            ),
        )
        self._loop = AgentLoop(
            llm=harness.llm,
            tool_registry=self.tools,
            system_prompt=self.prompt,
            token_meter=meter,
            compaction=compaction,
            post_execute=self.policy.post_execute,
            turn_stopping_hook=self.policy.on_turn_stopping,
            error_listener=self._on_error,
            status_listener=self._on_status,
        )
        self._subagents = SubagentRuntime(
            loop=self._loop,
            persistence=harness.persistence,
            max_active_subagents=4,
            max_depth=MAX_DEPTH,
        )
        self._subagents.add_session_listener(
            lambda session: harness.service.register(session)
        )
        options = self._options()
        self._agent = self._loop.create(self.session, options).agent

    def _on_error(self, error: BaseException | None) -> None:
        import logging

        logging.getLogger("bookfriend.harness").warning(
            "session %s background error: %r", self.session.id, error
        )

    def _on_status(self, status: str) -> None:
        if status == "idle" and self.harness.quota is not None:
            self._finish_quota_turn()

    def _reserve_quota(
        self,
        client_message_id: str | None,
        user_id: int | None,
        context_error: str,
        turn_number: int,
    ) -> QuotaTurn | None:
        quota = self.harness.quota
        if quota is None:
            return None
        config = quota.config
        if user_id is None:
            if getattr(config, "require_context", False):
                raise QuotaContextError(context_error or "missing")
            if context_error:
                log.warning(
                    "session %s: gateway context %s; running turn without quota",
                    self.session.id,
                    context_error,
                )
            return None
        reserve_key = (
            client_message_id
            if client_message_id and len(client_message_id) <= 128
            else f"srv-{uuid.uuid4().hex}"
        )
        try:
            reservation = quota.reserve(
                user_id=user_id,
                session_id=self.session.id,
                client_message_id=reserve_key,
            )
        except (
            QuotaInsufficientCreditsError,
            QuotaConflictError,
            QuotaValidationError,
            QuotaContextError,
        ):
            raise
        except QuotaError as error:
            if not getattr(config, "fail_open", False):
                log.warning(
                    "session %s: quota reserve unavailable for user %s: %s; "
                    "failing closed",
                    self.session.id,
                    user_id,
                    error,
                )
                raise
            log.warning(
                "session %s: quota reserve failed for user %s: %s; "
                "running turn without quota (fail-open enabled)",
                self.session.id,
                user_id,
                error,
            )
            return None
        except Exception as error:
            wrapped = QuotaUnavailableError(
                f"quota reserve error: {type(error).__name__}: {error}",
                status=0,
                code="QUOTA_CLIENT_ERROR",
                detail=str(error),
            )
            if not getattr(config, "fail_open", False):
                log.warning(
                    "session %s: quota reserve error for user %s: %r; "
                    "failing closed",
                    self.session.id,
                    user_id,
                    error,
                )
                raise wrapped from error
            log.warning(
                "session %s: quota reserve error for user %s: %r; "
                "running turn without quota (fail-open enabled)",
                self.session.id,
                user_id,
                error,
            )
            return None
        return QuotaTurn(
            quota,
            user_id=user_id,
            session_id=self.session.id,
            turn_number=turn_number,
            client_message_id=reserve_key,
            reservation=reservation,
            provider=getattr(self.harness.model, "provider", None),
            model=getattr(self.harness.model, "model", None),
            usage_base=self.usage.snapshot(),
        )

    def _finish_quota_turn(
        self,
        *,
        fallback_outcome: str = "ERROR",
        fallback_reason: str = "turn_not_started",
    ) -> None:
        if self.harness.quota is None:
            return
        with self._quota_lock:
            turn = self._quota_turn
            self._quota_turn = None
        if turn is None:
            return
        web_usage: dict[str, int] | None = None
        try:
            web_usage = snapshot_to_quota_usage(self.usage.delta(turn.usage_base))
        except Exception:
            web_usage = None
        try:
            events = list(self.session.events)
        except Exception:
            events = []
        turn.finish(
            events,
            web_usage,
            fallback_outcome=fallback_outcome,
            fallback_reason=fallback_reason,
        )

    def _options(self) -> AgentOptions:
        names = tuple(tool.name for tool in self.tools.get_all())
        tool_filter = None
        if not self.harness.research_enabled and "research" in names:
            tool_filter = tuple(name for name in names if name != "research")
        return AgentOptions(
            provider=self.harness.route_plan.routes[0].provider,
            model=self.harness.route_plan.routes[0].model,
            temperature=self.harness.temperature,
            max_tokens=self.harness.max_tokens,
            turn_time_budget_s=self.harness.time_budget_s,
            route_plan=self.harness.route_plan,
            tool_filter=tool_filter,
        )

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        try:
            if self._subagents is not None:
                self._subagents.shutdown()
        except Exception:
            pass
        try:
            if self._agent is not None:
                self._agent.dispose()
        except Exception:
            pass
        self._finish_quota_turn(
            fallback_outcome="CANCELLED",
            fallback_reason="runtime_closed_without_usage",
        )
        if self._unmount is not None:
            try:
                self._unmount()
            except Exception:
                pass
        try:
            self.handle.close()
        except Exception:
            pass


    def _profile_update(self, kind: str, note: str, action: str) -> dict[str, Any]:
        current = load_reader(
            self.record.root,
            self.record.id,
            legacy_profile_path=self.record.profile_path,
        )
        updated = apply_reader_note(current, kind, note, action)
        if updated is None:
            return {
                "updated": False,
                "version": current.version,
                "note": (
                    "阅读偏好里没找到这条，可能已经删了或写法不同。"
                    if action == "remove"
                    else "这条已经在阅读偏好里了。"
                ),
            }
        save_reader(self.record.root, updated)
        self.record.reader_version = updated.version
        self.record.save()
        return {
            "updated": True,
            "version": updated.version,
            "kind": kind,
            "action": action,
            "note": note,
        }

    def _system_text(self) -> str:
        return build_book_system_text(self.record)

    def _active_prior(self) -> str:
        try:
            prior = KnowledgeStore(self.record.knowledge_root).priors.active(
                self.record.id
            )
        except Exception:
            return ""
        if prior is None or prior.status not in ("active", "superseded"):
            return ""
        return str(prior.content or "")

    def _update_prompt(self) -> None:
        assert self.prompt is not None
        if self._section_dispose is not None:
            self._section_dispose()
        self._section_dispose = self.prompt.section(
            "novel-system",
            self._system_text(),
            order=-1000,
            interpolate=False,
        )

    def _last_assistant_text(self) -> str:
        for event in reversed(self.session.events):
            if event.type != "assistant/message":
                continue
            message = event.data.get("message")
            if not isinstance(message, dict):
                continue
            text = "".join(
                str(block.get("text") or "")
                for block in message.get("content") or []
                if isinstance(block, dict) and block.get("type") == "text"
            ).strip()
            if text:
                return text
        return ""

    def _last_tools(self) -> list[str]:
        names: list[str] = []
        for event in reversed(self.session.events):
            if event.type == "turn/start":
                break
            if event.type == "tool/call":
                names.append(str(event.data.get("name") or ""))
        names.reverse()
        return names

    def _fresh_state(self, text: str) -> str:
        turns = sum(1 for event in self.session.events if event.type == "turn/start")
        state = chat_state(
            topic=self.record.title,
            turn=turns + 1,
            user_text=text,
            last_answer=self._last_assistant_text(),
            last_tools=self._last_tools(),
            goal="",
            book_title=self.record.title,
        )
        return (
            "[内部对话账本，只用于保持立场，不要复述]\n"
            + json.dumps(state, ensure_ascii=False, indent=2)
        )

    def _pending_ask(self) -> bool:
        pending = False
        for event in self.session.events:
            if event.type == "ask/request":
                pending = True
            elif event.type == "ask/resolved":
                pending = False
        return pending


    def _research(
        self,
        question: str,
        focus: str,
        context: Any,
    ) -> dict[str, Any]:
        parent = getattr(context, "agent", None)
        if parent is None or self._subagents is None:
            return {
                "available": False,
                "note": "当前层级不能派研究子 Agent；请自己用 search_text/read_chapter。",
            }
        task = f"研究任务：{question}"
        if focus:
            task += f"\n重点：{focus}"
        task += (
            "\n请只查原文，返回章节/行号、关键原文和正反证据；"
            "不要写最终书友回答。"
        )
        try:
            activation = self._subagents.start_activation(
                SubagentActivationSpec(
                    label="research",
                    prompt=({"type": "text", "text": task},),
                    parent=parent,
                    provider="spawn",
                    delivery="caller",
                    tool_filter=RESEARCH_TOOLS,
                )
            )
        except Exception as exc:
            return {
                "available": False,
                "note": f"研究子 Agent 启动失败：{type(exc).__name__}: {exc}",
            }
        try:
            result = activation.wait(90)
        except Exception as exc:
            activation.dispose()
            return {
                "available": False,
                "note": f"研究子 Agent 未完成：{type(exc).__name__}: {exc}",
            }
        activation.dispose()
        brief = "".join(
            str(block.get("text") or "")
            for block in result.output
            if isinstance(block, dict) and block.get("type") == "text"
        ).strip()
        return {
            "brief": brief or "（研究子 Agent 没有返回正文。）",
            "status": result.stop_reason,
            "tool_trace": [],
            "usage": {},
        }


    @property
    def busy(self) -> bool:
        return self._agent is not None and self._agent.status != "idle"

    def submit(
        self,
        text: str,
        *,
        client_message_id: str | None = None,
        user_id: int | None = None,
        context_error: str = "",
    ) -> None:
        clean = text.strip()
        if not clean:
            raise ValueError("text must not be empty")
        with self._lock:
            if self._closed or self._agent is None:
                raise SessionBusy("session is closed")
            if self._agent.status != "idle":
                raise SessionBusy("this session is already running a turn")
            turn_number = (
                sum(
                    1
                    for event in self.session.events
                    if event.type == "turn/start"
                )
                + 1
            )
            quota_turn = self._reserve_quota(
                client_message_id, user_id, context_error, turn_number
            )
            try:
                if self._pending_ask():
                    self.session.append("ask/resolved", {"reason": "answered"})
                self._update_prompt()
                self._turn_state = self._fresh_state(clean)
                self.session.append(
                    "legacy/turn-meta",
                    {
                        "turn": turn_number,
                        "corpus_fingerprint": self.record.corpus_fingerprint,
                    },
                    ignorable=True,
                )
                if quota_turn is not None:
                    with self._quota_lock:
                        self._quota_turn = quota_turn
                    quota_turn.start_renewals()
                self._agent.followup(
                    new_user_message(clean, message_id=client_message_id)
                )
            except BaseException:
                if quota_turn is not None:
                    with self._quota_lock:
                        if self._quota_turn is quota_turn:
                            self._quota_turn = None
                    try:
                        quota_turn.finish(
                            list(self.session.events),
                            None,
                            fallback_outcome="CANCELLED",
                            fallback_reason="submit_failed_without_usage",
                        )
                    except Exception:
                        pass
                raise

    def cancel(self) -> bool:
        with self._lock:
            if self._agent is None:
                return False
            if self._agent.status == "idle":
                return False
            if self._pending_ask():
                self.session.append("ask/resolved", {"reason": "cancelled"})
            self._agent.cancel(AgentCancelCause("user"))
            return True


__all__ = [
    "BookSessionRuntime",
    "ProductionHarness",
    "RESEARCH_TOOLS",
    "SessionBusy",
]
