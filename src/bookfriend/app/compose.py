from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from bookfriend.harness.knowledge import KnowledgeJobs
from bookfriend.library import Library
from bookfriend.metrics import MetricsStore

from .runtime import ProductionHarness


@dataclass(frozen=True, slots=True)
class AppComponents:
    library: Library
    harness: ProductionHarness
    knowledge_jobs: KnowledgeJobs
    metrics: MetricsStore


def compose_app(library_root: Path) -> AppComponents:
    library = Library(library_root)
    harness = ProductionHarness(library)
    harness.jobs.attach_controller()
    return AppComponents(
        library=library,
        harness=harness,
        knowledge_jobs=KnowledgeJobs(harness.jobs),
        metrics=MetricsStore(),
    )
