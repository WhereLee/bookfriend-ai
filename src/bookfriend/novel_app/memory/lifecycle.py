"""记忆系统生命周期装配与门面（Spec v2 §11.1 / §11.2）。

- ``MemoryRuntimeBox``：工具 / 目录上下文 / HTTP 路由共同捕获的可变持有者，
  解决 ``local/server.py`` 先 mount domain/router 再 ``lifecycle.attach`` 的时序问题；
- ``MemoryServiceFacade``：聚合真实 repo / wiki_store / extractor / worker /
  search_engine / projector，供 A 侧工具与 HTTP 接口调用；
- ``MemoryFeatureLifecycle``：disabled 直接返回；enabled 严格按规范 fail-fast 启动；
- ``build_memory_components``：组合入口，供 ``feature.py`` 与验收测试使用。
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import APIRouter

from bookfriend.harness.domain import DomainPack
from bookfriend.local.errors import LocalError

from . import constants
from .config import MemorySettings, check_runtime_ready
from .db import db_connection, ensure_schema
from .extractor import MemoryExtractor
from .ingest import ConversationProjector
from .onnx_models import OnnxEmbedder, OnnxReranker
from .pg_repo import PgMemoryRepo
from .repo import (
    MemoryConfigError,
    MemoryInvalidInputError,
    MemoryPageNotFoundError,
    WikiPage,
)
from .retrieval import Bm25Index, HybridSearchEngine, SearchOutcome
from .wiki_store import WikiStore
from .worker import MemoryWorker

log = logging.getLogger(__name__)

# Spec §10.6：GET /api/memory/pages/{page_id} 返回最近 20 条修订
_PAGE_REVISIONS_LIMIT = 20
_SELF_CHECK_TEXT = "记忆系统启动自检"
_SELF_CHECK_QUERY = "自检"
_SELF_CHECK_PASSAGE = "自检句子"


@dataclass
class MemoryRuntimeBox:
    """工具 / 目录 / 路由共享的可变运行时持有者。"""

    settings: MemorySettings
    service: "MemoryServiceFacade | None" = None
    lifecycle_attached: bool = False
    lock: threading.RLock = field(
        default_factory=threading.RLock, repr=False, compare=False
    )


# ---------------------------------------------------------------------------
# 序列化辅助
# ---------------------------------------------------------------------------


def _page_summary_payload(page: WikiPage) -> dict[str, Any]:
    return {
        "id": page.id,
        "scope": page.scope,
        "bookId": page.book_id,
        "title": page.title,
        "summary": page.summary,
        "origin": page.origin,
        "status": page.status,
        "version": page.version,
        "createdAtMs": page.created_at_ms,
        "updatedAtMs": page.updated_at_ms,
    }


def _cooldown_payload(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {"active": False, "untilMs": None, "lastError": None}
    until_raw = raw.get("until_ms")
    until_ms = int(until_raw) if type(until_raw) is int else None
    last_error_raw = raw.get("last_error")
    last_error = last_error_raw if isinstance(last_error_raw, str) else None
    active = until_ms is not None and int(time.time() * 1000) < until_ms
    return {"active": active, "untilMs": until_ms, "lastError": last_error}


def _model_dir_name(path: str) -> str:
    return Path(path).name


# ---------------------------------------------------------------------------
# 门面
# ---------------------------------------------------------------------------


class MemoryServiceFacade:
    """A 侧工具与 HTTP 接口的唯一调用入口，全部转发真实存储/模型/后台组件。"""

    def __init__(
        self,
        *,
        settings: MemorySettings,
        repo: Any,
        wiki_store: WikiStore,
        extractor: MemoryExtractor,
        worker: MemoryWorker,
        search_engine: HybridSearchEngine,
        projector: ConversationProjector,
        list_session_ids: Callable[[], list[str]],
    ) -> None:
        self._settings = settings
        self._repo = repo
        self._wiki_store = wiki_store
        self._extractor = extractor
        self._worker = worker
        self._search_engine = search_engine
        self._projector = projector
        self._list_session_ids = list_session_ids

    # -- 第二层 wiki ---------------------------------------------------

    def read_page(self, page_id: str, *, current_book_id: str | None) -> WikiPage:
        return self._repo.get_page(page_id, current_book_id=current_book_id)

    def explicit_save(
        self,
        *,
        scope: str,
        book_id: str | None,
        title: str,
        summary: str,
        body_markdown: str,
        target_page_id: str | None = None,
    ) -> tuple[WikiPage, bool]:
        if scope not in ("book", "user"):
            raise MemoryInvalidInputError("未知的记忆作用域")
        if scope == "user":
            book_id = None
        now_ms = int(time.time() * 1000)
        return self._wiki_store.explicit_save(
            scope=scope,
            book_id=book_id,
            target_page_id=target_page_id,
            title=title,
            summary=summary,
            body_markdown=body_markdown,
            now_ms=now_ms,
        )

    def render_index(
        self, current_book_id: str | None, book_title: str | None = None
    ) -> str:
        return self._wiki_store.render_index(current_book_id, book_title)

    # -- 第三层 RAG ----------------------------------------------------

    def search_conversation(
        self,
        *,
        query: str,
        current_book_id: str | None,
        scope: str = "book",
        limit: int = constants.RAG_FINAL_LIMIT_DEFAULT,
    ) -> SearchOutcome:
        return self._search_engine.search(
            query=query,
            current_book_id=current_book_id,
            scope=scope,
            limit=limit,
        )

    # -- 后台任务触发 --------------------------------------------------

    def trigger_extract(self, book_id: str | None = None) -> None:
        del book_id  # worker 手动抽取覆盖全部待整理书籍
        self._projector.reconcile_all()
        if self._projector.last_errors():
            raise LocalError(
                "会话记录读取失败，暂时无法触发记忆整理，请检查会话文件后重试。",
                code="STATE_READ_FAILED",
            )
        cooldown_store = getattr(self._extractor, "cooldown_store", None)
        clear = getattr(cooldown_store, "clear", None)
        if callable(clear):
            clear()
        self._worker.request_manual_extract()

    def trigger_vectorize(self) -> None:
        self._worker.request_vectorize()

    # -- 可观测读取 ----------------------------------------------------

    def status_payload(self) -> dict[str, Any]:
        snapshot = self._worker.status_snapshot()
        stats_raw = self._repo.stats_snapshot()
        stats = {
            "totalConversations": int(stats_raw.get("total_conversations", 0)),
            "unprocessedMessages": int(stats_raw.get("unprocessed_messages", 0)),
            "unembeddedMessages": int(stats_raw.get("unembedded_messages", 0)),
            "activeWikiPages": int(stats_raw.get("active_wiki_pages", 0)),
            "userWikiPages": int(stats_raw.get("user_wiki_pages", 0)),
            "bookWikiPages": int(stats_raw.get("book_wiki_pages", 0)),
            "explicitWikiPages": int(stats_raw.get("explicit_wiki_pages", 0)),
        }
        ingest_errors = [
            dict(entry)
            for entry in self._projector.last_errors()
            if isinstance(entry, Mapping)
        ]
        snapshot_cooldown = snapshot.get("cooldown") if isinstance(snapshot, Mapping) else None
        return {
            "enabled": True,
            "workerAlive": bool(
                snapshot.get("alive") if isinstance(snapshot, Mapping) else False
            ),
            "pendingIngestSessions": self._pending_ingest_sessions(),
            "ingestErrors": ingest_errors,
            "stats": stats,
            "cooldown": _cooldown_payload(snapshot_cooldown),
            "lastEmbeddingError": (
                snapshot.get("lastEmbeddingError")
                if isinstance(snapshot, Mapping)
                else None
            ),
            "lastWorkerError": (
                snapshot.get("lastWorkerError")
                if isinstance(snapshot, Mapping)
                else None
            ),
            "embeddingModel": _model_dir_name(self._settings.embedding_model_dir),
            "rerankModel": _model_dir_name(self._settings.rerank_model_dir),
        }

    def _pending_ingest_sessions(self) -> int:
        pending = 0
        for session_id in self._list_session_ids():
            if self._repo.get_ingest_cursor(session_id) < 0:
                pending += 1
        return pending

    def pages_payload(
        self,
        *,
        scope: str | None,
        status: str | None,
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        pages, total = self._repo.list_wiki_pages(
            scope=scope, status=status, limit=limit, offset=offset
        )
        return {
            "pages": [_page_summary_payload(page) for page in pages],
            "total": int(total),
            "limit": int(limit),
            "offset": int(offset),
        }

    def page_payload(self, page_id: str) -> dict[str, Any]:
        page = self._find_page(page_id)
        revisions = self._repo.list_recent_revisions(
            page_id=page.id, limit=_PAGE_REVISIONS_LIMIT
        )
        payload = _page_summary_payload(page)
        payload["bodyMarkdown"] = page.body_markdown
        payload["revisions"] = [
            {
                "version": revision.version,
                "action": revision.action,
                "actor": revision.actor,
                "createdAtMs": revision.created_at_ms,
                "reason": revision.reason,
            }
            for revision in revisions
        ]
        return payload

    def _find_page(self, page_id: str) -> WikiPage:
        """HTTP 管理视角按 id 读取任意记忆页（不限定当前书籍、含已废止页）。"""
        offset = 0
        page_size = constants.MEMORY_HTTP_LIST_MAX_LIMIT
        while True:
            pages, total = self._repo.list_wiki_pages(
                scope=None, status=None, limit=page_size, offset=offset
            )
            for page in pages:
                if page.id == page_id:
                    return page
            if not pages:
                break
            offset += len(pages)
            if offset >= total:
                break
        raise MemoryPageNotFoundError("未找到指定的记忆页，或该页已失效")


# ---------------------------------------------------------------------------
# 生命周期
# ---------------------------------------------------------------------------


def _load_models(settings: MemorySettings) -> tuple[OnnxEmbedder, OnnxReranker]:
    embedding_name = _model_dir_name(settings.embedding_model_dir)
    rerank_name = _model_dir_name(settings.rerank_model_dir)
    try:
        embedder = OnnxEmbedder(settings.embedding_model_dir)
    except Exception as exc:
        raise MemoryConfigError(
            f"记忆向量模型无法加载（{embedding_name}）：{type(exc).__name__}"
        ) from exc
    try:
        vectors = embedder.encode([_SELF_CHECK_TEXT])
    except Exception as exc:
        raise MemoryConfigError(
            f"记忆向量模型自检失败（{embedding_name}）：{type(exc).__name__}"
        ) from exc
    if (
        len(vectors) != 1
        or len(vectors[0]) != constants.EMBEDDING_DIM
    ):
        raise MemoryConfigError(
            f"记忆向量模型输出维度异常（{embedding_name}）"
        )

    try:
        reranker = OnnxReranker(settings.rerank_model_dir)
    except Exception as exc:
        raise MemoryConfigError(
            f"记忆重排模型无法加载（{rerank_name}）：{type(exc).__name__}"
        ) from exc
    try:
        scores = reranker.score(_SELF_CHECK_QUERY, [_SELF_CHECK_PASSAGE])
    except Exception as exc:
        raise MemoryConfigError(
            f"记忆重排模型自检失败（{rerank_name}）：{type(exc).__name__}"
        ) from exc
    if len(scores) != 1 or not isinstance(scores[0], (int, float)):
        raise MemoryConfigError(f"记忆重排模型输出异常（{rerank_name}）")
    return embedder, reranker


class MemoryFeatureLifecycle:
    """实现 ``local.features.FeatureLifecycle``；enabled 时 fail-fast 启动。"""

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

        embedder, reranker = _load_models(settings)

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

        repo = PgMemoryRepo(settings)
        wiki_store = WikiStore(repo)
        title_resolver = _build_title_resolver(self._library)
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
            list_session_ids=lambda: list(list_ids()),
            session_file_path=lambda session_id: session_path(session_id),
        )
        bm25_index = Bm25Index()
        search_engine = HybridSearchEngine(
            repo, embedder, reranker, bm25_index=bm25_index
        )
        worker = MemoryWorker(projector, extractor, repo, embedder, settings)
        try:
            worker.start()
        except Exception:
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
            list_session_ids=lambda: list(list_ids()),
        )
        with self._box.lock:
            self._worker = worker
            self._box.service = facade
            self._box.lifecycle_attached = True

    def close(self) -> None:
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


# ---------------------------------------------------------------------------
# 组合入口
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MemoryComponents:
    domain: DomainPack
    router: APIRouter
    lifecycle: MemoryFeatureLifecycle


def build_memory_components(
    settings: MemorySettings,
    *,
    library: Any = None,
    data_dir: Any = None,
) -> MemoryComponents:
    """构建 box、3 个工具、目录上下文、router 与 lifecycle（不触碰 PG/模型）。"""
    del data_dir  # 目录由 runtime.persistence 提供；保留形参对齐 Spec 装配签名
    from .context import build_wiki_index_prompt_context
    from .http import create_memory_router
    from .tools import build_memory_tools

    box = MemoryRuntimeBox(settings=settings)
    read_tool, save_tool, search_tool = build_memory_tools(box)
    index_context = build_wiki_index_prompt_context(
        box, book_title_resolver=_build_title_resolver(library)
    )
    domain = DomainPack(
        id="novel-memory",
        name="记忆",
        order=15,
        tools=(read_tool, save_tool, search_tool),
        prompt_contexts=(index_context,),
    )
    router = create_memory_router(box)
    lifecycle = MemoryFeatureLifecycle(settings, box=box, library=library)
    return MemoryComponents(domain=domain, router=router, lifecycle=lifecycle)


__all__ = [
    "MemoryComponents",
    "MemoryFeatureLifecycle",
    "MemoryRuntimeBox",
    "MemoryServiceFacade",
    "build_memory_components",
]
