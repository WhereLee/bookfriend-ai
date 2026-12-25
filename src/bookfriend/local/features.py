from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol

from fastapi import APIRouter

from ..harness.domain import DomainPack
from ..harness.session.types import SessionHeader


class SessionPolicy(Protocol):
    def prepare_metadata(self, metadata: Mapping[str, Any]) -> dict[str, Any]: ...

    def tool_filter(self, header: SessionHeader) -> tuple[str, ...] | None: ...

    def view_fields(self, header: SessionHeader) -> Mapping[str, Any]: ...


class FeatureLifecycle(Protocol):
    def attach(self, runtime: Any) -> None: ...

    def close(self) -> None: ...


@dataclass(frozen=True)
class LocalFeature:
    name: str
    domains: tuple[DomainPack, ...] = ()
    routers: tuple[APIRouter, ...] = ()
    body_limit_overrides: Mapping[str, int] = field(default_factory=dict)
    session_policy: SessionPolicy | None = None
    error_prefixes: tuple[str, ...] = ()
    lifecycle: FeatureLifecycle | None = None


__all__ = ["FeatureLifecycle", "LocalFeature", "SessionPolicy"]
