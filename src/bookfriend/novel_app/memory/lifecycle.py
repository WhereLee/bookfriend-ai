"""记忆系统生命周期装配（SQLite Schema v7 版）。

- ``MemoryRuntimeBox``：工具 / 目录上下文 / HTTP 路由共同捕获的可变持有者，
  解决 ``local/server.py`` 先 mount domain/router 再 ``lifecycle.attach`` 的时序问题；
- ``MemoryFeatureLifecycle``：disabled 直接返回；enabled 启动时初始化 SQLite schema 并
  组装仓储/抽取/后台 worker（不再依赖 PostgreSQL、pgvector 或本地 ONNX 模型）；
- ``build_memory_components``：组合入口，供 ``feature.py`` 与验收测试使用；
- ``MemoryServiceFacade`` 实体位于 ``memory.facade``，此处重导出以保持既有导入路径。

门面不感知生命周期启动、装配与关闭；本模块只负责依赖组装与资源生命周期。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter

from bookfriend.harness.domain import DomainPack

from ..shared_contracts import is_memory_admin_header
from .config import MemorySettings, check_runtime_ready
from .db import db_connection, ensure_schema
from .extractor import MemoryExtractor
from .facade import MemoryServiceFacade
from .ingest import ConversationProjector
from .repo import MemoryConfigError
from .retrieval import ConversationRecallEngine
from .review import MemoryReviewEngine
from .sqlite_repo import SqliteMemoryRepo
from .wiki_search import WikiBrowseEngine
from .wiki_store import WikiStore
from .worker import MemoryWorker

log = logging.getLogger(__name__)


@dataclass
class MemoryRuntimeBox:
    """工具 / 目录 / 路由共享的可变运行时持有者。"""

    settings: MemorySettings
    service: "MemoryServiceFacade | None" = None
    lifecycle_attached: bool = False
    lock: threading.RLock = field(
        default_factory=threading.RLock, repr=False, compare=False
    )


class MemoryFeatureLifecycle:
    """实现 ``local.features.FeatureLifecycle``；enabled 时初始化 SQLite 并启动 worker。"""

    def __init__(
        self,
        settings: MemorySettings,
        *,
        box: MemoryRuntimeBox,
        llm: Any = None,
        route_plan: Any = None,
        persistence: Any = None,
        library: Any = None,
    ) -> None:
        self._settings = settings
        self._box = box
        self._llm = llm
        self._route_plan = route_plan
        self._persistence = persistence
        self._library = library
        self._worker: MemoryWorker | None = None
        self._listener_disposers: list[Callable[[], None]] = []

    def attach(self, runtime: Any) -> None:
        settings = self._settings
        if settings.enabled is False:
            log.info("memory feature disabled by config")
            with self._box.lock:
                self._box.service = None
                self._box.lifecycle_attached = True
            return
        if self._worker is not None:
            return

        check_runtime_ready(settings)
        with db_connection(settings) as conn:
            ensure_schema(conn)

        llm = self._llm if self._llm is not None else getattr(runtime, "llm", None)
        route_plan = (
            self._route_plan
            if self._route_plan is not None
            else getattr(runtime, "route_plan", None)
        )
        if llm is None or route_plan is None:
            raise MemoryConfigError("记忆功能缺少可用的 LLM 或路由配置")
        persistence = (
            self._persistence
            if self._persistence is not None
            else getattr(runtime, "persistence", None)
        )
        list_ids = getattr(persistence, "list_ids", None)
        session_path = getattr(persistence, "path", None)
        if not callable(list_ids) or not callable(session_path):
            raise MemoryConfigError("记忆功能缺少可用的会话持久化存储")

        repo = SqliteMemoryRepo(settings)
        wiki_store = WikiStore(repo)
        title_resolver = _build_title_resolver(self._library)

        def visible_session_ids() -> list[str]:
            return _visible_session_ids(persistence, list_ids)

        extractor = MemoryExtractor(
            repo,
            wiki_store,
            llm=llm,
            route_plan=route_plan,
            book_title_resolver=title_resolver,
            settings=settings,
        )
        projector = ConversationProjector(
            repo,
            list_session_ids=visible_session_ids,
            session_file_path=lambda session_id: session_path(session_id),
        )
        search_engine = ConversationRecallEngine(repo)
        wiki_search_engine = WikiBrowseEngine(repo)
        review_engine = MemoryReviewEngine(repo)
        worker = MemoryWorker(
            projector,
            extractor,
            repo,
            settings,
            review_engine=review_engine,
        )
        self._register_runtime_listeners(runtime, worker)
        try:
            worker.start()
        except Exception:
            self._dispose_listeners()
            worker.close()
            raise
        facade = MemoryServiceFacade(
            settings=settings,
            repo=repo,
            wiki_store=wiki_store,
            extractor=extractor,
            worker=worker,
            search_engine=search_engine,
            projector=projector,
            list_session_ids=visible_session_ids,
            wiki_search_engine=wiki_search_engine,
            review_engine=review_engine,
            book_exists=_build_book_exists(self._library),
        )
        with self._box.lock:
            self._worker = worker
            self._box.service = facade
            self._box.lifecycle_attached = True

    def _register_runtime_listeners(self, runtime: Any, worker: MemoryWorker) -> None:
        add_listener = getattr(runtime, "add_session_event_listener", None)
        if callable(add_listener):

            def _on_session_events(session_id: str, events: Any) -> None:
                for event in events:
                    if isinstance(event, Mapping):
                        event_type = event.get("type")
                        event_seq = event.get("seq")
                    else:
                        event_type = getattr(event, "type", None)
                        event_seq = getattr(event, "seq", None)
                    if event_type == "turn/end":
                        worker.notify_session(session_id)
                    elif event_type == "compaction/summary":
                        worker.notify_compaction(
                            session_id,
                            event_seq if type(event_seq) is int else None,
                        )

            disposer = add_listener(_on_session_events)
            if callable(disposer):
                self._listener_disposers.append(disposer)

        add_deleted = getattr(runtime, "add_session_deleted_listener", None)
        if callable(add_deleted):

            def _on_session_deleted(session_id: str) -> None:
                worker.cleanup_deleted_session(session_id)

            disposer = add_deleted(_on_session_deleted)
            if callable(disposer):
                self._listener_disposers.append(disposer)

        add_book_removed = getattr(self._library, "add_book_removed_listener", None)
        if callable(add_book_removed):

            def _on_book_removed(book_id: str) -> None:
                worker.cleanup_deleted_book(book_id)

            disposer = add_book_removed(_on_book_removed)
            if callable(disposer):
                self._listener_disposers.append(disposer)

    def _dispose_listeners(self) -> None:
        disposers = list(self._listener_disposers)
        self._listener_disposers.clear()
        for dispose in disposers:
            try:
                dispose()
            except Exception:
                log.warning("disposing session event listener failed", exc_info=True)

    def close(self) -> None:
        self._dispose_listeners()
        with self._box.lock:
            worker = self._worker
            self._worker = None
            self._box.service = None
            self._box.lifecycle_attached = False
        if worker is not None:
            try:
                worker.close()
            except Exception:
                log.warning("closing memory worker failed", exc_info=True)


def _visible_session_ids(
    persistence: Any, list_ids: Callable[[], list[str]]
) -> list[str]:
    """列出应进入记忆对账的会话：跳过管理员会话，读取失败则保留以显式报错。"""
    ids = list(list_ids())
    read_header = getattr(persistence, "read_header", None)
    if not callable(read_header):
        return ids
    visible: list[str] = []
    for session_id in ids:
        try:
            header = read_header(session_id)
        except Exception:
            visible.append(session_id)
            continue
        if is_memory_admin_header(header):
            continue
        visible.append(session_id)
    return visible


def _build_book_exists(library: Any) -> Callable[[str], bool] | None:
    if library is None:
        return None

    def exists(book_id: str) -> bool:
        try:
            library.book_meta(book_id)
        except Exception as exc:
            code = getattr(exc, "code", None)
            if code == "BOOK_NOT_FOUND":
                return False
            raise
        return True

    return exists


def _build_title_resolver(library: Any) -> Callable[[str], str | None] | None:
    if library is None:
        return None

    def resolve(book_id: str) -> str | None:
        meta = library.book_meta(book_id)
        if isinstance(meta, Mapping):
            title = meta.get("title")
            if isinstance(title, str) and title.strip():
                return title.strip()
        return None

    return resolve


@dataclass(frozen=True)
class MemoryComponents:
    domain: DomainPack
    router: APIRouter
    lifecycle: MemoryFeatureLifecycle
    box: MemoryRuntimeBox | None = None


def build_memory_components(
    settings: MemorySettings,
    *,
    library: Any = None,
    data_dir: Any = None,
) -> MemoryComponents:
    """构建 box、5 个工具、目录/画像/记忆点上下文、router 与 lifecycle（不触碰 SQLite 与 LLM）。"""
    from .context import (
        build_book_prompt_context,
        build_memory_points_context,
        build_user_profile_context,
        build_wiki_index_prompt_context,
    )
    from .http import create_memory_router
    from .tools import build_memory_tools

    resolved = settings.with_data_dir(data_dir)
    box = MemoryRuntimeBox(settings=resolved)
    tools = build_memory_tools(box)
    index_context = build_wiki_index_prompt_context(
        box, book_title_resolver=_build_title_resolver(library)
    )
    book_prompt_context = build_book_prompt_context(box)
    user_profile_context = build_user_profile_context(box)
    memory_points_context = build_memory_points_context(box)
    domain = DomainPack(
        id="novel-memory",
        name="记忆",
        order=15,
        tools=tools,
        prompt_contexts=(
            book_prompt_context,
            user_profile_context,
            memory_points_context,
            index_context,
        ),
    )
    router = create_memory_router(box)
    lifecycle = MemoryFeatureLifecycle(resolved, box=box, library=library)
    return MemoryComponents(
        domain=domain, router=router, lifecycle=lifecycle, box=box
    )


__all__ = [
    "MemoryComponents",
    "MemoryFeatureLifecycle",
    "MemoryRuntimeBox",
    "MemoryServiceFacade",
    "build_memory_components",
]
