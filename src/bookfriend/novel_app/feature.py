from __future__ import annotations

from ..local.config import LocalSettings
from ..local.features import LocalFeature
from ..novel.service import NovelLibrary
from .domain import create_novel_domain
from .http import (
    API_PREFIX,
    UPLOAD_BODY_LIMIT_BYTES,
    UPLOAD_PATH,
    create_novel_router,
)
from .memory import build_memory_components
from .memory.config import MemorySettings
from .policy import NovelSessionPolicy


def build_novel_feature(settings: LocalSettings) -> LocalFeature:
    library = NovelLibrary(settings.data_dir)
    policy = NovelSessionPolicy(library)
    memory_settings = MemorySettings.from_env()
    components = build_memory_components(
        memory_settings, library=library, data_dir=settings.data_dir
    )
    error_prefixes = tuple(dict.fromkeys((API_PREFIX, "/api/memory")))
    return LocalFeature(
        name="novel",
        domains=(create_novel_domain(library), components.domain),
        routers=(create_novel_router(library), components.router),
        body_limit_overrides={UPLOAD_PATH: UPLOAD_BODY_LIMIT_BYTES},
        session_policy=policy,
        lifecycle=components.lifecycle,
        error_prefixes=error_prefixes,
    )


__all__ = ["build_novel_feature"]
