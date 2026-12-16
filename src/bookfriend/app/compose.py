from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from bookfriend.harness.api.controller import HarnessSessionService
from bookfriend.harness.jobs import jobs_registry
from bookfriend.harness.knowledge import KnowledgeJobs
from bookfriend.library import Library
from bookfriend.metrics import MetricsStore
from bookfriend.quota import QuotaClient

from .runtime import ProductionHarness


@dataclass(frozen=True, slots=True)
class AppComponents:
    library: Library
    harness: ProductionHarness
    knowledge_jobs: KnowledgeJobs
    metrics: MetricsStore
    quota: QuotaClient | None = None


def compose_app(
    library_root: Path, *, quota: QuotaClient | None = None
) -> AppComponents:
    library = Library(library_root)
    if quota is None:
        quota = QuotaClient.from_env()
    metrics = MetricsStore()
    harness = ProductionHarness(
        library,
        quota=quota,
        service=HarnessSessionService(registry=jobs_registry()),
        metrics=metrics,
    )
    harness.jobs.attach_controller()
    return AppComponents(
        library=library,
        harness=harness,
        knowledge_jobs=KnowledgeJobs(harness.jobs),
        metrics=metrics,
        quota=quota,
    )
