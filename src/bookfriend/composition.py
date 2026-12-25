from __future__ import annotations

from fastapi import FastAPI

from .local.config import LocalSettings
from .local.server import create_app as create_local_app
from .novel_app.feature import build_novel_feature
from .novel_app.memory.feature import build_memory_feature


def create_app() -> FastAPI:
    settings = LocalSettings.from_env()
    return create_local_app(
        settings=settings,
        features=(build_novel_feature(settings), build_memory_feature(settings)),
    )


__all__ = ["create_app"]
