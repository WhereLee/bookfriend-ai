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
from .policy import NovelSessionPolicy


def build_novel_feature(settings: LocalSettings) -> LocalFeature:
    library = NovelLibrary(settings.data_dir)
    policy = NovelSessionPolicy(library)
    return LocalFeature(
        name="novel",
        domains=(
            create_novel_domain(
                library,
                orchestration_enabled=settings.subagents_enabled,
            ),
        ),
        routers=(create_novel_router(library),),
        body_limit_overrides={UPLOAD_PATH: UPLOAD_BODY_LIMIT_BYTES},
        session_policy=policy,
        error_prefixes=(API_PREFIX,),
    )


__all__ = ["build_novel_feature"]
