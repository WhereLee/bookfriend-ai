
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from novel_harness.book import Book
from novel_harness.config import MODELS, get_model, get_provider_config

from bookfriend.app.legacy import (
    LegacySession,
    import_session,
    read_legacy_sessions,
)
from bookfriend.app.domain_assembly import mount_book_domain
from bookfriend.app.gateway_principal import gateway_auth_configured
from bookfriend.app.turn_hooks import BookfriendTurnHooks, TurnHooks
from bookfriend.app.turn_coordinator import TurnCoordinator
from bookfriend.app.runtime_types import AdmissionBusy, SessionBusy
from bookfriend.app.untrusted import wrap_untrusted_records
from bookfriend.harness.agent import (
    AgentCancelCause,
    AgentLoop,
    AgentOptions,
    new_user_message,
)
from bookfriend.harness.api.controller import HarnessSessionService
from bookfriend.harness.api.subagent import SubagentControlHub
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
    ProviderCircuitBreaker,
    RetryPolicy,
    Route,
    RoutePlan,
)
from bookfriend.harness.llm.adapters import (
    OpenAIChatAdapter,
    OpenAIResponsesAdapter,
)
from bookfriend.harness.llm.protocols import (
    AGENT_REQUIRED_CAPABILITIES,
    CHAT_COMPLETIONS,
    RESPONSES,
    ProtocolSelection,
    normalize_protocol,
    protocol_route_id,
    route_protocol,
    select_protocols,
)
from bookfriend.harness.meter import TokenMeter
from bookfriend.harness.session import Session, SessionHeader
from bookfriend.harness.session.catalog import SessionCatalog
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
from bookfriend.journal_projector import JournalProjector
from bookfriend.library import BookRecord, Library
from bookfriend.metrics import MetricsStore, TurnMetrics, cache_hit_ratio
from bookfriend.profile import load_profile
from bookfriend.quota import extract_turn_usage
from bookfriend.reader import apply_reader_note, load_reader, save_reader
from bookfriend.state import chat_state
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


def _turn_end_status(turn_end: Any) -> tuple[str, str]:
    reason = turn_end.data.get("reason") or {}
    kind = str(reason.get("kind") or "completed")
    status = {"aborted": "cancelled"}.get(kind, kind)
    error_kind = ""
    if kind == "error":
        error = reason.get("error")
        if isinstance(error, dict):
            error_kind = str(error.get("code") or "error")
        else:
            error_kind = "error"
    return status, error_kind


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
        metrics: MetricsStore | None = None,
        turn_hooks: TurnHooks | None = None,
    ) -> None:
        self.library = library
        self.quota = quota
        self.metrics = metrics or MetricsStore()
        self.turn_hooks = turn_hooks or BookfriendTurnHooks()
        root = Path(data_root) if data_root is not None else library.root.parent
        self._root = root
        self.backup_root = root / "backups" / f"legacy-sessions-{datetime.now().strftime('%Y%m%d')}"
        self.persistence = JsonlSessionPersistence(root / "harness" / "sessions")
        self.catalog = SessionCatalog(root / "harness" / "session-catalog.json")
        self.service = service or HarnessSessionService()
        if hasattr(self.service, "set_loader"):
            self.service.set_loader(self._load_service_session)
        self.subagent_control = SubagentControlHub(self.service)
        self.model_alias = self._resolve_alias()
        self.model = get_model(self.model_alias)
        self.provider = get_provider_config(self.model.provider)
        if not self.provider.api_key:
            self.provider = None
        self._session_models = self._saved_session_models()
        self.llm = LlmRuntime()
        self.circuit_breaker = ProviderCircuitBreaker.from_env()
        bind_circuit = getattr(self.metrics, "bind_circuit", None)
        if callable(bind_circuit):
            bind_circuit(self.circuit_breaker)
        self.route_plan = self._register_routes()
        self.jobs = JobRegistry(
            max_concurrent_per_owner=max(
                1, _env_int("BOOKFRIEND_JOB_PER_OWNER_LIMIT", 10)
            ),
            max_concurrent_unowned=max(
                1, _env_int("BOOKFRIEND_JOB_LIMIT", 64)
            ),
            max_concurrent_total=max(
                1, _env_int("BOOKFRIEND_JOB_GLOBAL_LIMIT", 64)
            ),
        )
        self.temperature = _env_float("BOOKFRIEND_TEMPERATURE", 0.5)
        self.max_tokens = _env_int("BOOKFRIEND_MAX_OUTPUT_TOKENS", 4096) or None
        self.time_budget_s = _env_float("BOOKFRIEND_TIME_BUDGET_S", 180.0)
        self.turn_token_budget = max(
            1, _env_int("BOOKFRIEND_TURN_TOKEN_BUDGET", 24_000_000)
        )
        self.max_steps_per_turn = max(
            1, _env_int("BOOKFRIEND_MAX_STEPS_PER_TURN", 32)
        )
        self.max_tool_calls_per_turn = max(
            1, _env_int("BOOKFRIEND_MAX_TOOL_CALLS_PER_TURN", 64)
        )
        self.research_enabled = _flag("BOOKFRIEND_ENABLE_RESEARCH", "off")
        self._lock = threading.RLock()
        self._import_lock = threading.Lock()
        self._runtimes: dict[str, BookSessionRuntime] = {}
        self._books: dict[str, BookRecord] = {}
        self._session_books: dict[str, str] = {}
        self._read_handles: dict[str, Any] = {}
        self._runtime_last_used: dict[str, float] = {}
        self._read_last_used: dict[str, float] = {}
        self._max_cached_runtimes = max(
            1, _env_int("BOOKFRIEND_MAX_CACHED_RUNTIMES", 64)
        )
        self._max_cached_reads = max(
            1, _env_int("BOOKFRIEND_MAX_CACHED_READS", 128)
        )
        self._max_active_turns = max(
            1, _env_int("BOOKFRIEND_MAX_ACTIVE_TURNS", 32)
        )
        self._max_active_turns_per_user = max(
            1, _env_int("BOOKFRIEND_MAX_ACTIVE_TURNS_PER_USER", 4)
        )
        self._cache_ttl_s = max(
            1.0, _env_float("BOOKFRIEND_SESSION_CACHE_TTL_S", 1800.0)
        )
        self._replacing: set[str] = set()
        self._deleting: set[str] = set()
        self._session_users: dict[str, int] = {}
        self._session_stripe_count = max(
            1, _env_int("BOOKFRIEND_SESSION_LOCK_STRIPES", 256)
        )
        self._session_stripes = tuple(
            threading.RLock() for _ in range(self._session_stripe_count)
        )
        self._closed = False
        for session_id, entry in self.catalog.snapshot().items():
            book_id = str(entry.get("bookId") or "")
            if book_id:
                self._session_books[session_id] = book_id
        self.journal_projector = JournalProjector(
            self.persistence,
            self.record,
        )


    def _touch_runtime(self, session_id: str) -> None:
        with self._lock:
            if session_id in self._runtimes and session_id not in self._deleting:
                self._runtime_last_used[session_id] = time.monotonic()

    def _touch_read(self, session_id: str) -> None:
        with self._lock:
            if session_id in self._read_handles and session_id not in self._deleting:
                self._read_last_used[session_id] = time.monotonic()

    def _session_lock(self, session_id: str) -> threading.RLock:
        index = zlib.crc32(session_id.encode("utf-8", "replace"))
        return self._session_stripes[index % self._session_stripe_count]

    def _service_retained(self, session_id: str) -> bool:
        checker = getattr(self.service, "is_retained", None)
        return bool(checker(session_id)) if checker is not None else False

    def _admit_submit(self, session_id: str, user_id: int | None) -> None:
        active = 0
        user_active = 0
        for runtime_session_id, runtime in self._runtimes.items():
            if not getattr(runtime, "busy", False):
                continue
            active += 1
            if (
                user_id is not None
                and self._session_users.get(runtime_session_id) == user_id
            ):
                user_active += 1
        if active >= self._max_active_turns:
            raise AdmissionBusy("当前并发对话已达上限，请稍后再试")
        if (
            user_id is not None
            and user_active >= self._max_active_turns_per_user
        ):
            raise AdmissionBusy("你的并发对话已达上限，请稍后再试")

    def _runtime_evictable(self, session_id: str, runtime: Any) -> bool:
        if getattr(runtime, "busy", False):
            return False
        if self._service_retained(session_id):
            return False
        if session_id in self._deleting:
            return False
        book_id = str(
            getattr(getattr(runtime, "record", None), "id", "")
            or self._session_books.get(session_id, "")
        )
        if book_id and book_id in self._replacing:
            return False
        return True

    def _evict_caches(self) -> None:
        now = time.monotonic()
        runtime_victims: list[tuple[str, Any]] = []
        read_victims: list[tuple[str, Any]] = []
        with self._lock:
            for stale in set(self._runtime_last_used) - set(self._runtimes):
                self._runtime_last_used.pop(stale, None)
            for stale in set(self._read_last_used) - set(self._read_handles):
                self._read_last_used.pop(stale, None)

            runtime_candidates = sorted(
                (
                    (
                        self._runtime_last_used.get(session_id, 0.0),
                        session_id,
                        runtime,
                    )
                    for session_id, runtime in self._runtimes.items()
                    if self._runtime_evictable(session_id, runtime)
                ),
                key=lambda item: item[0],
            )
            runtime_excess = max(
                0, len(self._runtimes) - self._max_cached_runtimes
            )
            runtime_chosen = {
                session_id for _, session_id, _ in runtime_candidates[:runtime_excess]
            }
            runtime_chosen.update(
                session_id
                for used_at, session_id, _ in runtime_candidates
                if used_at > 0 and now - used_at > self._cache_ttl_s
            )
            for session_id in runtime_chosen:
                runtime = self._runtimes.pop(session_id, None)
                self._runtime_last_used.pop(session_id, None)
                self._session_users.pop(session_id, None)
                if runtime is not None:
                    runtime_victims.append((session_id, runtime))

            read_candidates = sorted(
                (
                    (
                        self._read_last_used.get(session_id, 0.0),
                        session_id,
                        handle,
                    )
                    for session_id, handle in self._read_handles.items()
                    if session_id not in self._runtimes
                    and not self._service_retained(session_id)
                    and session_id not in self._deleting
                ),
                key=lambda item: item[0],
            )
            read_excess = max(0, len(self._read_handles) - self._max_cached_reads)
            read_chosen = {
                session_id for _, session_id, _ in read_candidates[:read_excess]
            }
            read_chosen.update(
                session_id
                for used_at, session_id, _ in read_candidates
                if used_at > 0 and now - used_at > self._cache_ttl_s
            )
            for session_id in read_chosen:
                handle = self._read_handles.pop(session_id, None)
                self._read_last_used.pop(session_id, None)
                if handle is not None:
                    read_victims.append((session_id, handle))

        for session_id, runtime in runtime_victims:
            try:
                runtime.close()
            except Exception:
                log.warning(
                    "failed to close evicted runtime %s", session_id, exc_info=True
                )
            try:
                self.service.unregister(session_id, notify=False)
            except Exception:
                log.warning(
                    "failed to unregister evicted session %s",
                    session_id,
                    exc_info=True,
                )
        for session_id, handle in read_victims:
            try:
                handle.close()
            except Exception:
                log.warning(
                    "failed to close evicted read handle %s",
                    session_id,
                    exc_info=True,
                )
            try:
                self.service.unregister(session_id, notify=False)
            except Exception:
                log.warning(
                    "failed to unregister evicted session %s",
                    session_id,
                    exc_info=True,
                )

    def _load_service_session(self, session_id: str) -> Session | None:
        session = self._load_service_session_locked(session_id)
        self._evict_caches()
        return session

    def _load_service_session_locked(self, session_id: str) -> Session | None:
        with self._session_lock(session_id):
            with self._lock:
                if session_id in self._deleting or self._is_deleted(session_id):
                    return None
                runtime = self._runtimes.get(session_id)
                if runtime is not None:
                    self._touch_runtime(session_id)
                    return getattr(runtime, "session", None)
                handle = self._read_handles.get(session_id)
                if handle is not None:
                    self._touch_read(session_id)
                    return handle.session
            if not self.persistence.path(session_id).is_file():
                return None
            try:
                handle = self.persistence.open(session_id, access="read")
            except (SessionNotFoundError, KeyError):
                return None
            with self._lock:
                existing = self._read_handles.get(session_id)
                if existing is not None:
                    self._touch_read(session_id)
                    handle.close()
                    return existing.session
                self._read_handles[session_id] = handle
                self._touch_read(session_id)
            self.service.register(handle.session)
        return handle.session

    def _summary_from_events(
        self,
        session_id: str,
        header: SessionHeader,
        inherited_event_count: int,
        events: list[Any],
        record: BookRecord,
    ) -> dict[str, Any]:
        from bookfriend.harness.projection.definitions import SessionListProjection

        projection = SessionListProjection()
        state = projection.init(header, inherited_event_count)
        for event in events:
            state = projection.apply(state, event)
        view = projection.view(state)
        view["title"] = view.get("title") or "新对话"
        view["bookId"] = record.id
        view["created_at"] = _iso(header.created_at)
        view["updated_at"] = _iso(
            int(view.get("updated_at") or header.created_at)
        )
        baseline = _legacy_answered_count(header, record, session_id)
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
        return view

    def _live_summary(
        self, session_id: str, runtime: Any, record: BookRecord
    ) -> dict[str, Any] | None:
        handle = getattr(runtime, "handle", None)
        session = getattr(runtime, "session", None)
        if handle is None or session is None:
            return None
        header = getattr(handle, "header", None) or getattr(
            session, "header", None
        )
        if header is None or str(header.metadata.get("bookId") or "") != record.id:
            return None
        inherited = int(getattr(handle, "inherited_event_count", 0) or 0)
        return self._summary_from_events(
            session_id,
            header,
            inherited,
            list(session.events),
            record,
        )

    def _cold_summary(
        self, session_id: str, record: BookRecord
    ) -> dict[str, Any] | None:
        if self._is_deleted(session_id):
            return None
        try:
            handle = self.persistence.open(session_id, access="read")
        except SessionNotFoundError:
            return None
        try:
            header = handle.header
            if str(header.metadata.get("bookId") or "") != record.id:
                return None
            events = list(handle.session.events)
            inherited = handle.inherited_event_count
        finally:
            handle.close()
        return self._summary_from_events(
            session_id, header, inherited, events, record
        )

    def _remember_summary(self, session_id: str, row: dict[str, Any]) -> None:
        signature = self.persistence.file_signature(session_id)
        if signature is None:
            return
        self.catalog.put(
            session_id,
            {
                "bookId": str(row.get("bookId") or ""),
                "summary": row,
                "signature": list(signature),
            },
        )

    def _settings_path(self) -> Path:
        return self._root / "settings.json"

    def _read_settings(self) -> dict[str, Any]:
        try:
            data = json.loads(self._settings_path().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _saved_model_alias(self) -> str:
        data = self._read_settings()
        alias = data.get("modelAlias") if isinstance(data, dict) else ""
        return alias.strip() if isinstance(alias, str) else ""

    def _saved_session_models(self) -> dict[str, str]:
        data = self._read_settings()
        raw = data.get("sessionModels")
        if not isinstance(raw, dict):
            return {}
        out: dict[str, str] = {}
        for session_id, alias in raw.items():
            if (
                isinstance(session_id, str)
                and session_id
                and isinstance(alias, str)
                and alias.strip()
            ):
                out[session_id] = alias.strip()
        return out

    def _save_model_alias(self, alias: str) -> None:
        payload: dict[str, Any] = {"modelAlias": alias}
        if self._session_models:
            payload["sessionModels"] = dict(self._session_models)
        path = self._settings_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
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
            retry_policy=RetryPolicy(
                max_retries=provider.max_retries,
                timeout_max_retries=max(
                    0, _env_int("BOOKFRIEND_LLM_TIMEOUT_RETRIES", 1)
                ),
            ),
            headers={"api-key": provider.api_key} if provider.name == "mimo" else {},
        )

    def _register_routes(self) -> RoutePlan:
        self._providers: dict[str, Any] = {}
        self._available_protocols: dict[str, tuple[str, ...]] = {}
        self._protocol_decisions: dict[str, ProtocolSelection] = {}
        for provider_name in dict.fromkeys(
            spec.provider for spec in MODELS.values()
        ):
            provider = get_provider_config(provider_name)
            if not provider.api_key:
                continue
            self._providers[provider_name] = provider
            config = self._provider_config(provider)
            available: list[str] = []
            for declared in getattr(
                provider, "protocols", (CHAT_COMPLETIONS, RESPONSES)
            ):
                try:
                    protocol = normalize_protocol(declared)
                except ValueError:
                    continue
                adapter_id = protocol_route_id(provider.name, protocol)
                if protocol == CHAT_COMPLETIONS:
                    self.llm.register_adapter(
                        [adapter_id], OpenAIChatAdapter(config)
                    )
                elif protocol == RESPONSES:
                    self.llm.register_adapter(
                        [adapter_id], OpenAIResponsesAdapter(config)
                    )
                else:
                    continue
                available.append(protocol)
            self._available_protocols[provider_name] = tuple(available)
        return self._build_route_plan()

    def _select_protocols(
        self,
        provider: str,
        *,
        required: frozenset[str] = AGENT_REQUIRED_CAPABILITIES,
    ) -> ProtocolSelection:
        config = self._providers.get(provider)
        if config is None:
            return ProtocolSelection(
                requested="",
                protocols=(),
                skipped=(),
                fallback_reason="provider not configured",
            )
        return select_protocols(
            provider,
            available=self._available_protocols.get(provider, ()),
            required=required,
            supported=getattr(
                config, "protocols", (CHAT_COMPLETIONS, RESPONSES)
            ),
        )

    def _routes_for(
        self, model: Any
    ) -> tuple[list[Route], dict[str, ProtocolSelection]]:
        routes: list[Route] = []
        selections: dict[str, ProtocolSelection] = {}

        def add(target: Any) -> None:
            if target.provider not in self._providers:
                return
            selection = self._select_protocols(target.provider)
            selections[target.provider] = selection
            for protocol in selection.protocols:
                route_id = protocol_route_id(target.provider, protocol)
                try:
                    retry_policy = self.llm.provider_retry_policy(route_id)
                except Exception:
                    retry_policy = None
                routes.append(
                    Route(
                        provider=route_id,
                        model=target.model,
                        retry_policy=retry_policy,
                    )
                )

        add(model)
        fallback_alias = os.environ.get("BOOKFRIEND_FALLBACK_MODEL", "").strip()
        if fallback_alias:
            try:
                fallback = get_model(fallback_alias)
            except ValueError:
                fallback = None
            if (
                fallback is not None
                and fallback.alias != model.alias
                and fallback.provider in self._providers
            ):
                add(fallback)
        return routes, selections

    def _build_route_plan_for(self, model: Any) -> RoutePlan:
        routes, selections = self._routes_for(model)
        self._protocol_decisions.update(selections)
        if not routes:
            routes.append(Route(provider="missing", model="missing"))
        return RoutePlan(routes=tuple(dict.fromkeys(routes)))

    def _build_route_plan(self) -> RoutePlan:
        return self._build_route_plan_for(self.model)

    def _describe_route(self, route: Route) -> dict[str, str]:
        base_provider = ""
        protocol = ""
        for provider_name in self._providers:
            found = route_protocol(provider_name, route.provider)
            if found:
                base_provider = provider_name
                protocol = found
                break
        alias = route.model
        for spec in MODELS.values():
            if spec.provider == base_provider and spec.model == route.model:
                alias = spec.alias
                break
        return {
            "provider": base_provider or route.provider,
            "route": route.provider,
            "model": route.model,
            "alias": alias,
            "protocol": protocol,
        }

    def route_summary(self, alias: str | None = None) -> dict[str, Any]:
        model = get_model(alias) if alias is not None else self.model
        routes, selections = self._routes_for(model)
        if not routes:
            routes = [Route(provider="missing", model="missing")]
        described = [self._describe_route(route) for route in routes]
        primary = described[0]
        fallback_protocol = ""
        fallback_model = ""
        requested_present = any(
            item["alias"] == model.alias
            and item["provider"] == model.provider
            for item in described
        )
        if (
            not requested_present
            and primary["route"] != "missing"
            and primary["alias"] != model.alias
        ):
            fallback_model = primary["alias"]
        for item in described[1:]:
            if (
                item["model"] == primary["model"]
                and item["route"] != primary["route"]
                and item["protocol"]
                and not fallback_protocol
            ):
                fallback_protocol = item["protocol"]
            if (
                requested_present
                and item["model"] != primary["model"]
                and not fallback_model
            ):
                fallback_model = item["alias"]
        selection = selections.get(model.provider)
        return {
            "model": model.alias,
            "provider": model.provider,
            "protocol": primary["protocol"],
            "fallback": fallback_protocol,
            "fallback_model": fallback_model,
            "protocol_requested": (
                selection.requested if selection is not None else ""
            ),
            "protocol_fallback_reason": (
                selection.fallback_reason if selection is not None else ""
            ),
            "routes": described,
        }

    def _session_model_alias(self, session_id: str | None) -> str:
        if session_id:
            selected = self._session_models.get(session_id)
            if selected:
                try:
                    model = get_model(selected)
                except ValueError:
                    return self.model_alias
                if model.provider in self._providers:
                    return model.alias
        return self.model_alias

    def _runtime_model(self, session_id: str | None) -> tuple[Any, Any, RoutePlan]:
        selected = self._session_models.get(session_id) if session_id else None
        if selected:
            try:
                model = get_model(selected)
            except ValueError:
                model = None
            if model is not None:
                provider = self._providers.get(model.provider)
                if provider is not None:
                    return model, provider, self._build_route_plan_for(model)
        if self.provider is None:
            raise RuntimeError("未配置模型 API key")
        return self.model, self.provider, self.route_plan

    def models_overview(self, session_id: str | None = None) -> dict[str, Any]:
        current_alias = self._session_model_alias(session_id)
        summary = self.route_summary(current_alias)
        models: list[dict[str, Any]] = []
        for spec in MODELS.values():
            selection = (
                self._select_protocols(spec.provider)
                if spec.provider in self._providers
                else None
            )
            protocols = list(selection.protocols) if selection is not None else []
            models.append(
                {
                    "alias": spec.alias,
                    "name": spec.display_name or spec.alias,
                    "provider": spec.provider,
                    "model": spec.model,
                    "available": spec.provider in self._providers,
                    "protocol": protocols[0] if protocols else "",
                    "protocols": protocols,
                    "route": (
                        protocol_route_id(spec.provider, protocols[0])
                        if protocols
                        else ""
                    ),
                }
            )
        return {
            "current": current_alias,
            "models": models,
            "protocol": summary["protocol"],
            "fallback": summary["fallback"],
            "fallback_model": summary["fallback_model"],
            "protocol_requested": summary["protocol_requested"],
            "protocol_fallback_reason": summary["protocol_fallback_reason"],
            "routes": summary["routes"],
        }

    def set_model(
        self, alias: str, session_id: str | None = None
    ) -> dict[str, Any]:
        if session_id:
            return self._set_session_model(alias, session_id)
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
            for session_id, _runtime in idle:
                self._runtime_last_used.pop(session_id, None)
                self._session_users.pop(session_id, None)
        for session_id, runtime in idle:
            try:
                runtime.close()
            except Exception:
                log.warning(
                    "failed to close session %s while switching model",
                    session_id,
                    exc_info=True,
                )
        for session_id, _runtime in idle:
            with self._session_lock(session_id):
                with self._lock:
                    skip = (
                        session_id in self._runtimes
                        or session_id in self._deleting
                        or self._is_deleted(session_id)
                    )
                if skip:
                    continue
                try:
                    self._register_read(session_id)
                except SessionNotFoundError:
                    self.service.unregister(session_id)
        self._evict_caches()
        self._save_model_alias(model.alias)
        return self.models_overview()

    def _set_session_model(self, alias: str, session_id: str) -> dict[str, Any]:
        try:
            model = get_model(alias)
        except ValueError as exc:
            raise ValueError(str(exc)) from None
        if model.provider not in self._providers:
            raise ValueError("这个模型还没有配置 API key")
        with self._session_lock(session_id):
            try:
                record, legacy = self._locate(session_id)
            except KeyError:
                raise ValueError("unknown session") from None
            del record, legacy
            with self._lock:
                runtime = self._runtimes.get(session_id)
                if runtime is not None and getattr(runtime, "busy", False):
                    raise SessionBusy("有对话正在进行，结束后再切换模型")
                self._session_models[session_id] = model.alias
                idle_runtime = self._runtimes.pop(session_id, None)
                read_handle = self._read_handles.pop(session_id, None)
                self._runtime_last_used.pop(session_id, None)
                self._read_last_used.pop(session_id, None)
                self._session_users.pop(session_id, None)
            try:
                if idle_runtime is not None:
                    idle_runtime.close()
                if read_handle is not None:
                    read_handle.close()
            except Exception:
                log.warning(
                    "failed to close session %s while switching model",
                    session_id,
                    exc_info=True,
                )
            if self.persistence.path(session_id).is_file():
                try:
                    self._register_read(session_id)
                except SessionNotFoundError:
                    self.service.unregister(session_id)
            else:
                self.service.unregister(session_id)
            self._evict_caches()
            self._save_model_alias(self.model_alias)
            return self.models_overview(session_id)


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

    def reconcile_journal(self, record: BookRecord) -> Any:
        return self.journal_projector.reconcile_book(record)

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
            live_sessions = {
                session_id
                for session_id in self.service.session_ids()
                if session_id in session_ids
            }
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
                self._runtime_last_used.pop(session_id, None)
                self._read_last_used.pop(session_id, None)
                self._session_users.pop(session_id, None)
            self._books.pop(book_id, None)
        try:
            for runtime in runtimes:
                runtime.close()
            for session_id, handle in handles:
                handle.close()
            with self._lock:
                self._replacing.discard(book_id)
                for session_id in live_sessions:
                    if (
                        self._is_deleted(session_id)
                        or session_id in self._deleting
                    ):
                        self.service.unregister(session_id)
                        continue
                    if not self.persistence.path(session_id).is_file():
                        self.service.unregister(session_id)
                        continue
                    self._session_books.setdefault(session_id, book_id)
                    try:
                        self._register_read(session_id)
                    except SessionNotFoundError:
                        self.service.unregister(session_id)
                        continue
        finally:
            with self._lock:
                self._replacing.discard(book_id)
        self._evict_caches()

    def _tombstone_path(self, session_id: str) -> Path:
        return self.persistence.path(session_id).with_suffix(".deleted")

    def _is_deleted(self, session_id: str) -> bool:
        return self._tombstone_path(session_id).is_file()

    def _prune_deleted_session_state(self) -> bool:
        """Drop in-memory residue for tombstoned sessions.

        Scans registry keys only (no persistence scan). Returns True when
        ``_session_models`` changed and settings need rewriting.
        """
        with self._lock:
            model_keys = list(self._session_models)
            user_keys = list(self._session_users)
            book_keys = list(self._session_books)
            runtime_keys = list(self._runtime_last_used)
            read_keys = list(self._read_last_used)
        deleted_models = [key for key in model_keys if self._is_deleted(key)]
        deleted_users = [key for key in user_keys if self._is_deleted(key)]
        deleted_books = [key for key in book_keys if self._is_deleted(key)]
        stale_runtime = [
            key
            for key in runtime_keys
            if self._is_deleted(key) or key not in self._runtimes
        ]
        stale_read = [
            key
            for key in read_keys
            if self._is_deleted(key) or key not in self._read_handles
        ]
        with self._lock:
            for key in deleted_models:
                self._session_models.pop(key, None)
            for key in deleted_users:
                self._session_users.pop(key, None)
            for key in deleted_books:
                self._session_books.pop(key, None)
            for key in stale_runtime:
                self._runtime_last_used.pop(key, None)
            for key in stale_read:
                self._read_last_used.pop(key, None)
        return bool(deleted_models)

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
        with self._lock:
            if session_id in self._deleting or self._is_deleted(session_id):
                raise KeyError(f"unknown session: {session_id}")
            if self.persistence.path(session_id).is_file():
                return
            with self._import_lock:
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
        record = self.record(book_id)
        if record is None:
            raise KeyError(f"unknown book: {book_id}")
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        with self._lock:
            runtimes = list(self._runtimes.items())
        for session_id, runtime in runtimes:
            self._touch_runtime(session_id)
            row = self._live_summary(session_id, runtime, record)
            if row is not None:
                out.append(row)
                seen.add(session_id)

        entries = self.catalog.snapshot()
        to_compute: list[str] = []
        for session_id, entry in entries.items():
            if session_id in seen:
                continue
            if str(entry.get("bookId") or "") != book_id:
                continue
            if self._is_deleted(session_id):
                self.catalog.delete(session_id)
                continue
            signature = self.persistence.file_signature(session_id)
            if signature is None:
                self.catalog.delete(session_id)
                continue
            summary = entry.get("summary")
            if isinstance(summary, dict) and entry.get("signature") == list(signature):
                out.append(dict(summary))
                seen.add(session_id)
                continue
            to_compute.append(session_id)
            seen.add(session_id)

        known = set(entries) | {session_id for session_id, _ in runtimes}
        for session_id in self.persistence.list_ids():
            if session_id in known or session_id in seen or self._is_deleted(session_id):
                continue
            header = self.persistence.read_header(session_id)
            entry_book = str(header.metadata.get("bookId") or "")
            if not entry_book:
                continue
            with self._lock:
                self._session_books.setdefault(session_id, entry_book)
            if entry_book == book_id:
                to_compute.append(session_id)
                seen.add(session_id)
            else:
                self.catalog.put(
                    session_id, {"bookId": entry_book, "summary": None}
                )

        for session_id in to_compute:
            if self._is_deleted(session_id):
                self.catalog.delete(session_id)
                continue
            with self._lock:
                runtime = self._runtimes.get(session_id)
            if runtime is not None:
                row = self._live_summary(session_id, runtime, record)
            else:
                row = self._cold_summary(session_id, record)
            if row is None:
                self.catalog.delete(session_id)
                continue
            with self._lock:
                self._session_books.setdefault(session_id, book_id)
            if runtime is None:
                self._remember_summary(session_id, row)
            out.append(row)
        out.sort(key=lambda item: item["updated_at"], reverse=True)
        self.catalog.flush()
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
        self._evict_caches()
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
            self._touch_read(session_id)
        self.service.register(handle.session)
        handle.session.flush()

    def delete_session(self, session_id: str) -> bool:
        with self._session_lock(session_id):
            return self._delete_session_locked(session_id)

    def _delete_session_locked(self, session_id: str) -> bool:
        try:
            record, legacy = self._locate(session_id)
        except KeyError:
            return False
        model_removed = False
        with self._lock:
            if session_id in self._deleting:
                raise SessionBusy("会话正在删除")
            runtime = self._runtimes.get(session_id)
            if runtime is not None and runtime.busy:
                raise SessionBusy("会话正在进行对话，结束或停止后再删除")
            self._deleting.add(session_id)
            runtime = self._runtimes.pop(session_id, None)
            handle = self._read_handles.pop(session_id, None)
            self._runtime_last_used.pop(session_id, None)
            self._read_last_used.pop(session_id, None)
            self._session_users.pop(session_id, None)
            if self._session_models.pop(session_id, None) is not None:
                model_removed = True
        try:
            if runtime is not None:
                runtime.close()
            if handle is not None:
                handle.close()
            with self.journal_projector.locked():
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
                                    datetime.now(
                                        timezone.utc
                                    ).timestamp()
                                    * 1000
                                )
                            }
                        )
                        + "\n",
                        encoding="utf-8",
                    )
                    self.persistence.path(session_id).unlink(missing_ok=True)
                    self.service.unregister(session_id)
                    self._session_books.pop(session_id, None)
                    self.catalog.delete(session_id)
                    self.catalog.flush()
                try:
                    self.journal_projector.delete_session(
                        record, session_id
                    )
                except Exception:
                    log.warning(
                        "failed to clean journal entries for deleted "
                        "session %s",
                        session_id,
                        exc_info=True,
                    )
            return existed
        finally:
            with self._lock:
                self._deleting.discard(session_id)
            pruned = self._prune_deleted_session_state()
            if model_removed or pruned:
                self._save_model_alias(self.model_alias)

    def journal_entries(self, session_id: str) -> dict[str, Any]:
        from bookfriend.journal import journal_digest
        from bookfriend.journal_projection import (
            filter_current_fingerprint,
            legacy_original_meta,
            project_journal_entries,
        )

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

        projection = project_journal_entries(
            session_id=session_id,
            header=header,
            events=events,
            record=record,
            legacy_meta=legacy_original_meta(record, session_id, header),
        )
        entries = filter_current_fingerprint(
            projection.entries,
            current_fingerprint=record.corpus_fingerprint,
            default_fingerprint=projection.default_fingerprint,
        )
        return {
            "entries": [entry.to_dict() for entry in entries],
            "digest": journal_digest(entries, limit=8),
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
        for session_id in self.service.session_ids():
            if self._is_deleted(session_id) and session_id not in self._runtimes:
                self.service.unregister(session_id)
        pruned = self._prune_deleted_session_state()
        if pruned:
            self._save_model_alias(self.model_alias)
        repaired = self.persistence.repair_all_open_turns(
            skip=self._is_deleted
        )
        repaired_sessions = sum(
            1 for item in repaired if item.status == "repaired"
        )
        if repaired_sessions:
            log.info(
                "bootstrap repaired %d crashed open turn(s)",
                repaired_sessions,
            )
        if not gateway_auth_configured(self):
            log.warning(
                "gateway signed context is not configured; "
                "per-user admission limits are inactive"
            )
        return {
            "sessions": sessions,
            "imported": imported,
            "repaired_open_turns": repaired_sessions,
        }

    def open_runtime(self, session_id: str) -> "BookSessionRuntime":
        runtime = self._open_runtime_locked(session_id)
        self._evict_caches()
        return runtime

    def _open_runtime_locked(self, session_id: str) -> "BookSessionRuntime":
        with self._lock:
            if session_id in self._deleting:
                raise SessionBusy("会话正在删除")
            runtime = self._runtimes.get(session_id)
            if runtime is not None:
                self._touch_runtime(session_id)
                if runtime.record.id in self._replacing:
                    raise SessionBusy("这本书正在替换正文")
                return runtime
        with self._session_lock(session_id):
            with self._lock:
                if session_id in self._deleting:
                    raise SessionBusy("会话正在删除")
                runtime = self._runtimes.get(session_id)
                if runtime is not None:
                    self._touch_runtime(session_id)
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
            model, provider, route_plan = self._runtime_model(session_id)
            runtime = BookSessionRuntime(
                self,
                record,
                handle,
                model=model,
                provider=provider,
                route_plan=route_plan,
            )
            try:
                runtime.start(record)
            except Exception:
                try:
                    handle.close()
                except Exception:
                    pass
                raise
            abort = False
            conflict: Any = None
            read_handle: Any = None
            with self._lock:
                if (
                    session_id in self._deleting
                    or record.id in self._replacing
                ):
                    abort = True
                else:
                    existing = self._runtimes.get(session_id)
                    if existing is not None:
                        conflict = existing
                    else:
                        read_handle = self._read_handles.pop(
                            session_id, None
                        )
                        self._read_last_used.pop(session_id, None)
                        self._runtimes[session_id] = runtime
                        self._touch_runtime(session_id)
                        self._session_books[session_id] = record.id
                        self.service.register(handle.session)
            if abort:
                runtime.close()
                raise SessionBusy("会话正在删除或替换正文")
            if conflict is not None:
                runtime.close()
                if read_handle is not None:
                    read_handle.close()
                return conflict
            if read_handle is not None:
                read_handle.close()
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
        runtime: Any = None
        claimed = False
        with self._lock:
            if session_id in self._deleting:
                raise SessionBusy("会话正在删除")
            runtime = self._runtimes.get(session_id)
            if runtime is None:
                self._admit_submit(session_id, user_id)
            elif runtime.record.id in self._replacing:
                raise SessionBusy("这本书正在替换正文")
        if runtime is None:
            runtime = self.open_runtime(session_id)
        with self._lock:
            if session_id in self._deleting:
                raise SessionBusy("会话正在删除")
            current = self._runtimes.get(session_id)
            if current is None:
                raise SessionBusy("会话状态已变化，请重试")
            runtime = current
            if runtime.record.id in self._replacing:
                raise SessionBusy("这本书正在替换正文")
            if not getattr(runtime, "busy", False):
                self._admit_submit(session_id, user_id)
            claim = getattr(runtime, "claim_submit", None)
            if callable(claim):
                claim()
                claimed = True
            if user_id is not None:
                self._session_users[session_id] = user_id
        try:
            if self.quota is None:
                if claimed:
                    runtime.submit(
                        text,
                        client_message_id=client_message_id,
                        claimed=True,
                    )
                else:
                    runtime.submit(text, client_message_id=client_message_id)
            else:
                if claimed:
                    runtime.submit(
                        text,
                        client_message_id=client_message_id,
                        user_id=user_id,
                        context_error=context_error,
                        claimed=True,
                    )
                else:
                    runtime.submit(
                        text,
                        client_message_id=client_message_id,
                        user_id=user_id,
                        context_error=context_error,
                    )
            self._touch_runtime(session_id)
        finally:
            if claimed:
                end_claim = getattr(runtime, "end_submit", None)
                if callable(end_claim):
                    end_claim()
        self._evict_caches()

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
                with self._lock:
                    with self._import_lock:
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
            self._runtime_last_used.clear()
            self._read_last_used.clear()
            self._session_users.clear()
            self._session_books.clear()
            self._books.clear()
        for runtime in runtimes:
            runtime.close()
        for handle in handles:
            handle.close()
        self.journal_projector.close()
        close_service = getattr(self.service, "close", None)
        if callable(close_service):
            close_service()
        self.catalog.flush()


def build_book_base_system_text(record: BookRecord) -> str:
    from bookfriend.prompts import build_system_prompt

    return build_system_prompt(record.title)


BOOK_CONTEXT_LATEST_NOTE = (
    "这是当前最新书籍上下文/阅读偏好/Wiki 快照；"
    "若历史消息中出现同频道（book-data）的旧快照，以本条为准。"
)


def _book_data_blocks(
    record: BookRecord, *, prior_text: str | None = None
) -> list[tuple[str, str]]:
    from bookfriend.prompts import profile_data_text, untrusted_block

    profile = load_profile(record.profile_path)
    reader = load_reader(
        record.root,
        record.id,
        legacy_profile_path=record.profile_path,
    )
    blocks: list[tuple[str, str]] = []
    if profile is not None:
        summary = profile.summary(
            max_chars=4000, include_reader_notes=reader is None
        )
        if summary:
            blocks.append(("reading-profile", profile_data_text(summary)))
    if reader is not None:
        summary = reader.summary(max_chars=2000)
        if summary:
            blocks.append(
                (
                    "reader-notes",
                    untrusted_block("reader-notes", summary, max_chars=2000),
                )
            )
    if prior_text is None:
        prior_text = _active_prior_text(record)
    if prior_text:
        blocks.append(
            (
                "reading-prior",
                untrusted_block("reading-prior", prior_text, max_chars=800),
            )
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
        blocks.append(
            (
                "wiki-pages",
                untrusted_block(
                    "wiki-pages", "、".join(pages), max_chars=600
                )
                + "\n涉及这些页面时先 wiki_search 找线索；"
                "Wiki 只作导航，关键事实仍要 read_chapter 回原文。",
            )
        )
    return blocks


def build_book_system_text(
    record: BookRecord, *, prior_text: str | None = None
) -> str:
    parts = [build_book_base_system_text(record)]
    parts.extend(
        text for _name, text in _book_data_blocks(record, prior_text=prior_text)
    )
    return "\n\n".join(part for part in parts if part)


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
        *,
        model: Any | None = None,
        provider: Any | None = None,
        route_plan: RoutePlan | None = None,
    ) -> None:
        self.harness = harness
        self.record = record
        self.handle = handle
        self.session: Session = handle.session
        self.model = model or harness.model
        self.provider = provider if provider is not None else harness.provider
        self.route_plan = route_plan or harness.route_plan
        self._lock = threading.RLock()
        self._turns = TurnCoordinator(self, harness.turn_hooks)
        self._close_done: threading.Event | None = None
        self._last_metrics_turn = 0
        self._metrics_start_seq: int | None = None
        self._metrics_usage_base: Any = None
        self.usage = Usage()
        self.policy = harness.turn_hooks.create_policy(self.session)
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
        if self.provider is None:
            raise RuntimeError("未配置模型 API key")
        domain = mount_book_domain(
            record=record,
            library_root=harness.library.root,
            provider=self.provider,
            model=self.model,
            usage=self.usage,
            research_runner=self._research,
            profile_update=self._profile_update,
        )
        self.book = domain.book
        self.registry = domain.registry
        self.tools = domain.tools
        self.prompt = domain.prompt
        self._unmount = domain.unmount
        try:
            self._start_components(harness)
        except BaseException:
            try:
                self._unmount()
            except Exception:
                log.warning(
                    "failed to unmount domain for session %s",
                    self.session.id,
                    exc_info=True,
                )
            raise

    def _start_components(self, harness: ProductionHarness) -> None:
        self.prompt.context(
            "novel-turn-state",
            lambda _ctx: self._turn_state,
            order=20,
            required=True,
            interpolate=False,
            channel="turn",
        )
        self.prompt.context(
            "book-data",
            lambda _ctx: self._book_context_text(),
            order=30,
            required=False,
            interpolate=False,
            channel="book",
        )
        self._update_prompt()
        meter = TokenMeter()
        summarizer = LlmSummarizer(
            harness.llm,
            provider=self.route_plan.routes[0].provider,
            model=self.route_plan.routes[0].model,
            max_tokens=2048,
            route_plan=self.route_plan,
            circuit_breaker=harness.circuit_breaker,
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
            outbound_transform=wrap_untrusted_records,
            persist_stream_events=False,
            live_stream_listener=lambda session_id, payload: (
                harness.service.publish_live(session_id, payload)
            ),
            circuit_breaker=harness.circuit_breaker,
        )
        self._subagents = SubagentRuntime(
            loop=self._loop,
            persistence=harness.persistence,
            max_active_subagents=4,
            max_depth=MAX_DEPTH,
            allow_idle_wake=self._allow_subagent_wake,
        )
        self._subagents.add_session_listener(
            lambda session: harness.service.register(session)
        )
        self._subagents.add_session_end_listener(
            lambda session_id: harness.service.unregister(
                session_id, notify=False
            )
        )
        options = self._options()
        self._agent = self._loop.resume(self.session, options).agent
        if self._subagents is not None and self._agent is not None:
            self._subagents.register(self._agent)
            self.harness.subagent_control.register(
                self.session.id, self._subagents, self._agent
            )
        self._last_metrics_turn = sum(
            1 for event in self.session.events if event.type == "turn/start"
        )

    def _on_error(self, error: BaseException | None) -> None:
        import logging

        logging.getLogger("bookfriend.harness").warning(
            "session %s background error: %r", self.session.id, error
        )

    def _allow_subagent_wake(self, _parent: Any) -> bool:
        if self._closed:
            return False
        if self.harness.quota is not None:
            return False
        user_id = self.harness._session_users.get(self.session.id)
        try:
            self.harness._admit_submit(self.session.id, user_id)
        except Exception:
            return False
        return True

    def _on_status(self, status: str) -> None:
        if status != "idle":
            return
        if self._agent is None or self._agent.status != "idle":
            return
        events: tuple[Any, ...] | None = None
        end_seq: int | None = None
        web_usage: dict[str, int] | None = None
        if self._metrics_start_seq is not None:
            end_seq, events = self.session.snapshot()
            base = self._metrics_usage_base
            if base is not None:
                try:
                    web_usage = snapshot_to_quota_usage(
                        self.usage.delta(base)
                    )
                except Exception:
                    log.warning(
                        "failed to compute web usage for metrics on %s",
                        self.session.id,
                        exc_info=True,
                    )
                    web_usage = None
        try:
            self._turns.on_agent_idle()
        finally:
            self._notify_journal_projection()
        self._record_turn_metrics(
            events=events,
            end_seq=end_seq,
            web_usage=web_usage,
        )

    def _notify_journal_projection(self) -> None:
        header = self.session.header
        if header.origin == "subagent" or header.parent_session is not None:
            return
        projector = getattr(self.harness, "journal_projector", None)
        if projector is None or not projector.enabled:
            return
        try:
            self.session.flush()
            projector.enqueue(self.record.id, self.session.id)
        except Exception:
            log.warning(
                "failed to enqueue journal projection for session %s; "
                "reconcile will retry",
                self.session.id,
                exc_info=True,
            )

    def _finish_quota_turn(
        self,
        *,
        fallback_outcome: str = "ERROR",
        fallback_reason: str = "turn_not_started",
    ) -> None:
        self._turns.settle_fallback(
            fallback_outcome=fallback_outcome,
            fallback_reason=fallback_reason,
        )

    def _record_turn_metrics(
        self,
        *,
        events: tuple[Any, ...] | None = None,
        end_seq: int | None = None,
        web_usage: dict[str, int] | None = None,
    ) -> None:
        try:
            start_seq = self._metrics_start_seq
            if start_seq is not None:
                self._record_scoped_metrics(
                    start_seq=start_seq,
                    events=events,
                    end_seq=end_seq,
                    web_usage=web_usage,
                )
                return
            self._record_latest_turn_metrics(events)
        except Exception:
            log.warning(
                "failed to record turn metrics for %s",
                self.session.id,
                exc_info=True,
            )

    def _record_scoped_metrics(
        self,
        *,
        start_seq: int,
        events: tuple[Any, ...] | None,
        end_seq: int | None,
        web_usage: dict[str, int] | None,
    ) -> None:
        if events is None:
            snapshot_seq, events = self.session.snapshot()
            if end_seq is None:
                end_seq = snapshot_seq
        if end_seq is None:
            end_seq = (
                max((int(event.seq) for event in events), default=start_seq - 1)
                + 1
            )
        scoped = [
            event
            for event in events
            if start_seq <= int(event.seq) < end_seq
        ]
        starts = [event for event in scoped if event.type == "turn/start"]
        ends = [event for event in scoped if event.type == "turn/end"]
        if not ends:
            self._metrics_start_seq = None
            self._metrics_usage_base = None
            return
        turn_numbers = [
            int(event.data.get("turn") or 0)
            for event in (*starts, *ends)
            if int(event.data.get("turn") or 0) > 0
        ]
        if not turn_numbers:
            self._metrics_start_seq = None
            self._metrics_usage_base = None
            return
        first_turn = min(turn_numbers)
        first_start = next(
            (
                event
                for event in events
                if event.type == "turn/start"
                and int(event.data.get("turn") or 0) == first_turn
            ),
            None,
        )
        if first_start is None:
            first_start = starts[0] if starts else scoped[0]
        last_end = ends[-1]
        turn_end = int(last_end.data.get("turn") or 0)
        last_start_turn = max(
            [int(event.data.get("turn") or 0) for event in starts]
            or [first_turn]
        )
        if (
            turn_end <= 0
            or turn_end < last_start_turn
            or turn_end <= self._last_metrics_turn
        ):
            self._metrics_start_seq = None
            self._metrics_usage_base = None
            return
        base = self._metrics_usage_base
        if web_usage is None and base is not None:
            try:
                web_usage = snapshot_to_quota_usage(self.usage.delta(base))
            except Exception:
                log.warning(
                    "failed to compute web usage for metrics on %s",
                    self.session.id,
                    exc_info=True,
                )
                web_usage = None
        usage = extract_turn_usage(
            events,
            first_turn,
            web_usage,
            start_seq=start_seq,
            end_seq=end_seq,
        )
        chars, quoted, retries, ttft_ms = self._scan_turn_extras(
            scoped,
            first_start=first_start,
            turn_low=first_turn,
            turn_high=turn_end,
        )
        self._last_metrics_turn = turn_end
        self._metrics_start_seq = None
        self._metrics_usage_base = None
        self._record_metrics(
            first_start=first_start,
            last_end=last_end,
            turn_id=str(first_start.data.get("turn_id") or first_turn),
            usage=usage,
            chars=chars,
            quoted=quoted,
            retries=retries,
            ttft_ms=ttft_ms,
        )

    def _record_latest_turn_metrics(
        self,
        events: tuple[Any, ...] | None = None,
    ) -> None:
        snapshot = (
            list(events) if events is not None else list(self.session.events)
        )
        turn = 0
        turn_start = None
        turn_end = None
        for event in snapshot:
            if event.type == "turn/start":
                value = int(event.data.get("turn") or 0)
                if value:
                    turn = value
                    turn_start = event
            elif (
                event.type == "turn/end"
                and int(event.data.get("turn") or 0) == turn
            ):
                turn_end = event
        if (
            turn <= 0
            or turn <= self._last_metrics_turn
            or turn_start is None
            or turn_end is None
        ):
            return
        self._last_metrics_turn = turn
        usage = extract_turn_usage(snapshot, turn)
        chars, quoted, retries, ttft_ms = self._scan_turn_extras(
            snapshot,
            first_start=turn_start,
            turn_low=turn,
            turn_high=turn,
        )
        self._record_metrics(
            first_start=turn_start,
            last_end=turn_end,
            turn_id=str(turn_start.data.get("turn_id") or turn),
            usage=usage,
            chars=chars,
            quoted=quoted,
            retries=retries,
            ttft_ms=ttft_ms,
        )

    def _scan_turn_extras(
        self,
        events: Any,
        *,
        first_start: Any,
        turn_low: int,
        turn_high: int,
    ) -> tuple[int, int, int, int]:
        chars = 0
        quoted = 0
        retries = 0
        ttft_ms = 0
        for event in events:
            data = event.data if isinstance(event.data, dict) else {}
            event_turn = int(data.get("turn") or 0)
            if event_turn and not (turn_low <= event_turn <= turn_high):
                continue
            if event.type == "assistant/message":
                message = data.get("message")
                content = (
                    message.get("content") if isinstance(message, dict) else None
                )
                if isinstance(content, list):
                    chars += sum(
                        len(str(block.get("text") or ""))
                        for block in content
                        if isinstance(block, dict)
                        and block.get("type") == "text"
                    )
                if ttft_ms == 0:
                    ttft_ms = max(0, event.time - first_start.time)
            elif event.type == "assistant/stream" and ttft_ms == 0:
                ttft_ms = max(0, event.time - first_start.time)
            elif event.type == "citation/attached":
                quoted += len(data.get("citations") or [])
            elif event.type == "llm/retry":
                retries += 1
        return chars, quoted, retries, ttft_ms

    def _record_metrics(
        self,
        *,
        first_start: Any,
        last_end: Any,
        turn_id: str,
        usage: Any,
        chars: int,
        quoted: int,
        retries: int,
        ttft_ms: int,
    ) -> None:
        status, error_kind = _turn_end_status(last_end)
        self.harness.metrics.record(
            TurnMetrics(
                ts=_iso(int(last_end.time)),
                session_id=self.session.id,
                turn_id=turn_id,
                status=status,
                elapsed_ms=max(0, int(last_end.time - first_start.time)),
                ttft_ms=ttft_ms,
                llm_calls=usage.llm_calls,
                tool_calls=usage.tool_calls,
                quoted=quoted,
                chars=chars,
                prompt_tokens=usage.prompt_tokens,
                completion_tokens=usage.completion_tokens,
                cached_tokens=usage.cached_tokens,
                cache_miss_tokens=usage.cache_miss_tokens,
                cache_hit_ratio=cache_hit_ratio(
                    usage.cached_tokens, usage.cache_miss_tokens
                ),
                retries=retries,
                error_kind=error_kind,
            )
        )

    def _options(self) -> AgentOptions:
        names = tuple(tool.name for tool in self.tools.get_all())
        tool_filter = None
        if not self.harness.research_enabled and "research" in names:
            tool_filter = tuple(name for name in names if name != "research")
        return AgentOptions(
            provider=self.route_plan.routes[0].provider,
            model=self.route_plan.routes[0].model,
            temperature=self.harness.temperature,
            max_tokens=self.harness.max_tokens,
            turn_time_budget_s=self.harness.time_budget_s,
            turn_token_budget=self.harness.turn_token_budget,
            max_steps=self.harness.max_steps_per_turn,
            max_tool_calls=self.harness.max_tool_calls_per_turn,
            route_plan=self.route_plan,
            tool_filter=tool_filter,
        )

    def close(self) -> None:
        with self._lock:
            if self._closed:
                done = self._close_done
                first = False
            else:
                self._closed = True
                done = threading.Event()
                self._close_done = done
                first = True
        if not first:
            if done is not None:
                done.wait()
            return
        try:
            self._turns.begin_close()
            self.harness.subagent_control.unregister(self.session.id)
            try:
                if self._subagents is not None:
                    if self._agent is not None:
                        self._subagents.unregister(self._agent)
                    self._subagents.shutdown()
            except Exception:
                pass
            try:
                if self._agent is not None:
                    self._agent.dispose()
            except Exception:
                log.warning(
                    "failed to dispose agent for session %s",
                    self.session.id,
                    exc_info=True,
                )
            self._turns.finish_close(
                fallback_outcome="CANCELLED",
                fallback_reason="runtime_closed_without_usage",
            )
        finally:
            if self._unmount is not None:
                try:
                    self._unmount()
                except Exception:
                    pass
            try:
                self.handle.close()
            except Exception:
                log.warning(
                    "failed to close session handle for %s",
                    self.session.id,
                    exc_info=True,
                )
            if done is not None:
                done.set()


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
        return build_book_base_system_text(self.record)

    def _book_context_text(self) -> str:
        blocks = [
            text
            for _name, text in _book_data_blocks(self.record)
            if text.strip()
        ]
        if not blocks:
            return ""
        return BOOK_CONTEXT_LATEST_NOTE + "\n\n" + "\n\n".join(blocks)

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

    def _fresh_state(self) -> str:
        turns = sum(1 for event in self.session.events if event.type == "turn/start")
        state = chat_state(
            topic=self.record.title,
            turn=turns + 1,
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
        signal = getattr(context, "cancel", None)
        try:
            activation = self._subagents.start_activation(
                SubagentActivationSpec(
                    label="research",
                    prompt=({"type": "text", "text": task},),
                    parent=parent,
                    provider="spawn",
                    delivery="caller",
                    tool_filter=RESEARCH_TOOLS,
                    signal=signal,
                )
            )
        except Exception as exc:
            return {
                "available": False,
                "note": f"研究子 Agent 启动失败：{type(exc).__name__}: {exc}",
            }
        try:
            result = activation.wait(90, cancel=signal)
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
        if self._turns.busy:
            return True
        return self._agent is not None and self._agent.status != "idle"

    @property
    def _quota_turn(self) -> Any | None:
        return self._turns.quota_turn

    def _next_turn_number(self) -> int:
        _seq, events = self.session.snapshot()
        return sum(1 for event in events if event.type == "turn/start") + 1

    def _begin_agent_turn(
        self,
        text: str,
        client_message_id: str | None,
        turn_number: int,
    ) -> None:
        reservation = self._turns.quota_turn
        start_seq = getattr(reservation, "start_seq", None)
        usage_base = getattr(reservation, "usage_base", None)
        self._metrics_start_seq = (
            start_seq if start_seq is not None else self.session.seq
        )
        self._metrics_usage_base = (
            usage_base if usage_base is not None else self.usage.snapshot()
        )
        with self._lock:
            if self._closed or self._agent is None:
                raise SessionBusy("session is closed")
            if self._pending_ask():
                self.session.append("ask/resolved", {"reason": "answered"})
            self._update_prompt()
            self._turn_state = self._fresh_state()
            self.session.append(
                "legacy/turn-meta",
                {
                    "turn": turn_number,
                    "corpus_fingerprint": self.record.corpus_fingerprint,
                },
                ignorable=True,
            )
            self._agent.followup(
                new_user_message(text, message_id=client_message_id),
                committed=True,
            )

    def _cancel_agent(self) -> bool:
        with self._lock:
            if self._agent is None or self._agent.status == "idle":
                return False
            if self._pending_ask():
                self.session.append("ask/resolved", {"reason": "cancelled"})
            self._agent.cancel(AgentCancelCause("user"))
            return True

    def claim_submit(self) -> None:
        self._turns.claim_submit()

    def end_submit(self) -> None:
        self._turns.end_submit()

    def submit(
        self,
        text: str,
        *,
        client_message_id: str | None = None,
        user_id: int | None = None,
        context_error: str = "",
        claimed: bool = False,
    ) -> None:
        self._turns.submit(
            text,
            client_message_id=client_message_id,
            user_id=user_id,
            context_error=context_error,
            claimed=claimed,
        )

    def cancel(self) -> bool:
        return self._turns.cancel()


__all__ = [
    "AdmissionBusy",
    "BookSessionRuntime",
    "ProductionHarness",
    "RESEARCH_TOOLS",
    "SessionBusy",
]
