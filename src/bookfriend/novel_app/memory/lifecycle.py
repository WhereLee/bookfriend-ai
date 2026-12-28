"""记忆系统生命周期装配（Spec v2 §11.1 / §11.2）。

- ``MemoryRuntimeBox``：工具 / 目录上下文 / HTTP 路由共同捕获的可变持有者，
  解决 ``local/server.py`` 先 mount domain/router 再 ``lifecycle.attach`` 的时序问题；
- ``MemoryFeatureLifecycle``：disabled 直接返回；enabled 严格按规范 fail-fast 启动；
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
from . import constants
from .config import MemorySettings, check_runtime_ready
from .db import db_connection, ensure_schema
from .extractor import MemoryExtractor
from .facade import MemoryServiceFacade, _model_dir_name
from .ingest import ConversationProjector
from .onnx_models import OnnxEmbedder, OnnxReranker
from .pg_repo import PgMemoryRepo
from .repo import MemoryConfigError
from .retrieval import Bm25Index, HybridSearchEngine
from .review import MemoryReviewEngine
from .wiki_search import WikiSearchEngine
from .wiki_store import WikiStore
from .worker import MemoryWorker

log = logging.getLogger(__name__)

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
        bm25_index = Bm25Index()
        search_engine = HybridSearchEngine(
            repo, embedder, reranker, bm25_index=bm25_index
        )
        wiki_search_engine = WikiSearchEngine(repo, embedder, reranker)
        review_engine = MemoryReviewEngine(repo)
        worker = MemoryWorker(
            projector,
            extractor,
            repo,
            embedder,
            settings,
            review_engine=review_engine,
        )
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
            list_session_ids=visible_session_ids,
            wiki_search_engine=wiki_search_engine,
            review_engine=review_engine,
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
    box: MemoryRuntimeBox | None = None


def build_memory_components(
    settings: MemorySettings,
    *,
    library: Any = None,
    data_dir: Any = None,
) -> MemoryComponents:
    """构建 box、4 个工具、目录上下文、router 与 lifecycle（不触碰 PG/模型）。"""
    del data_dir  # 目录由 runtime.persistence 提供；保留形参对齐 Spec 装配签名
    from .context import build_wiki_index_prompt_context
    from .http import create_memory_router
    from .tools import build_memory_tools

    box = MemoryRuntimeBox(settings=settings)
    tools = build_memory_tools(box)
    index_context = build_wiki_index_prompt_context(
        box, book_title_resolver=_build_title_resolver(library)
    )
    domain = DomainPack(
        id="novel-memory",
        name="记忆",
        order=15,
        tools=tools,
        prompt_contexts=(index_context,),
    )
    router = create_memory_router(box)
    lifecycle = MemoryFeatureLifecycle(settings, box=box, library=library)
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
