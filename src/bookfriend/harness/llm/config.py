
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from ..session.types import freeze_json
from ..standards import (
    LLM_DEFAULT_MAX_OUTPUT_TOKENS,
    LLM_REQUEST_TIMEOUT_S,
    LLM_STREAM_IDLE_TIMEOUT_S,
)
from .types import ReasoningEffort


def _positive(value: float, name: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise TypeError(f"{name} must be a number")
    if value <= 0:
        raise TypeError(f"{name} must be positive")
    return float(value)


@dataclass(frozen=True)
class LlmModelConfig:
    id: str
    name: str
    context_window: int | None = None
    max_tokens: int | None = None
    input_modalities: tuple[str, ...] = ("text",)
    reasoning_efforts: tuple[ReasoningEffort, ...] = ()
    default_reasoning_effort: str | None = None
    system_prompt_update: str | None = None
    tool_update: str | None = None

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("model id must not be empty")
        if not self.name:
            raise ValueError("model name must not be empty")
        if self.context_window is not None and self.context_window <= 0:
            raise ValueError("context_window must be positive")
        if self.max_tokens is not None and self.max_tokens <= 0:
            raise ValueError("max_tokens must be positive")
        if any(item not in {"text", "image"} for item in self.input_modalities):
            raise ValueError("input_modalities must contain text or image")
        ids = [effort.id for effort in self.reasoning_efforts]
        if len(set(ids)) != len(ids):
            raise ValueError("reasoning effort ids must be unique")
        if self.default_reasoning_effort is not None and (
            self.default_reasoning_effort not in ids
        ):
            raise ValueError("default_reasoning_effort must be listed")
        if self.system_prompt_update not in (None, "in-history"):
            raise ValueError("unsupported system_prompt_update")
        if self.tool_update not in (None, "in-history", "addition-only"):
            raise ValueError("unsupported tool_update")


@dataclass(frozen=True)
class LlmProviderConfig:
    provider: str
    display_name: str
    base_url: str
    api_key: str
    headers: Mapping[str, str] = field(default_factory=dict)
    request_timeout_s: float = LLM_REQUEST_TIMEOUT_S
    stream_idle_timeout_s: float = LLM_STREAM_IDLE_TIMEOUT_S
    max_output_tokens: int = LLM_DEFAULT_MAX_OUTPUT_TOKENS
    models: tuple[LlmModelConfig, ...] = ()
    retry_policy: Any | None = None
    extra_body: Mapping[str, Any] = field(default_factory=dict)
    include_usage: bool = True

    def __post_init__(self) -> None:
        if not self.provider:
            raise ValueError("provider must not be empty")
        if not self.display_name:
            raise ValueError("display_name must not be empty")
        if not self.base_url:
            raise ValueError("base_url must not be empty")
        if self.max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be positive")
        if not isinstance(self.include_usage, bool):
            raise TypeError("include_usage must be a boolean")
        _positive(self.request_timeout_s, "request_timeout_s")
        _positive(self.stream_idle_timeout_s, "stream_idle_timeout_s")
        headers = {str(key): str(value) for key, value in self.headers.items()}
        object.__setattr__(self, "headers", freeze_json(headers))
        extra = dict(self.extra_body)
        object.__setattr__(self, "extra_body", freeze_json(extra))
        models = tuple(self.models)
        if any(not isinstance(model, LlmModelConfig) for model in models):
            raise TypeError("models must contain LlmModelConfig values")
        object.__setattr__(self, "models", models)

    def model(self, model_id: str) -> LlmModelConfig | None:
        return next((model for model in self.models if model.id == model_id), None)


__all__ = ["LlmModelConfig", "LlmProviderConfig"]
