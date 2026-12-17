
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable, Iterator

from .cancel import CancelToken
from .types import (
    GenerateOptions,
    LlmProviderInfo,
    LlmResolvedModelInfo,
    StreamChunk,
)


@dataclass(frozen=True)
class PreparedAdapterCall:
    model: LlmResolvedModelInfo
    stream: Callable[[GenerateOptions], Iterator[StreamChunk]]


class LlmAdapter(ABC):

    def provider_info(self, provider: str) -> LlmProviderInfo:
        return LlmProviderInfo(id=provider, name=provider)

    def provider_retry_policy(self, provider: str) -> object | None:
        return None

    def provider_timeouts(self, provider: str) -> tuple[float, float] | None:
        return None

    def resolve_model(
        self,
        provider: str,
        model: str,
        cancel: CancelToken | None = None,
    ) -> LlmResolvedModelInfo:
        return LlmResolvedModelInfo(provider=provider, id=model, name=model)

    def prepare_call(
        self,
        provider: str,
        model: str,
        cancel: CancelToken | None = None,
    ) -> PreparedAdapterCall:
        return PreparedAdapterCall(
            model=self.resolve_model(provider, model, cancel),
            stream=self.stream,
        )

    @abstractmethod
    def stream(self, options: GenerateOptions) -> Iterator[StreamChunk]:
        pass


__all__ = ["LlmAdapter", "PreparedAdapterCall"]
