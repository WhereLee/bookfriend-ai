from __future__ import annotations

import logging
from typing import Any

from ...local.config import LocalSettings
from ...local.features import LocalFeature
from .config import MemoryConfig
from .domain import create_memory_domain
from .http import API_PREFIX, create_memory_router
from .runtime import MemoryRuntime

log = logging.getLogger(__name__)


class MemoryFeatureLifecycle:
    def __init__(self, runtime: MemoryRuntime) -> None:
        self.runtime = runtime
        self._attached_to: Any = None

    def attach(self, app_runtime: Any) -> None:
        self._attached_to = app_runtime
        try:
            self.runtime.attach(app_runtime)
        except Exception:
            log.warning("memory feature attach failed", exc_info=True)
            self._attached_to = None
            raise

    def close(self) -> None:
        self.runtime.close()
        self._attached_to = None


def build_memory_feature(
    settings: LocalSettings,
    *,
    config: MemoryConfig | None = None,
    runtime: MemoryRuntime | None = None,
) -> LocalFeature:
    _ = settings
    resolved = config or MemoryConfig.from_env()
    if runtime is None and resolved.configured and resolved.validation_error() is None:
        runtime = MemoryRuntime(resolved)
    if runtime is not None:
        domains = (create_memory_domain(runtime),)
        lifecycle = MemoryFeatureLifecycle(runtime)
        router = create_memory_router(runtime, resolved)
    else:
        domains = ()
        lifecycle = None
        router = create_memory_router(None, resolved)
    return LocalFeature(
        name="memory",
        domains=domains,
        routers=(router,),
        error_prefixes=(API_PREFIX,),
        lifecycle=lifecycle,
    )


__all__ = ["MemoryFeatureLifecycle", "build_memory_feature"]
