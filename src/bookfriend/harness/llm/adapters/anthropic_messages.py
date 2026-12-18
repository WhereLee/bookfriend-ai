
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterator, Literal, Mapping
from urllib.parse import urlparse

from ..adapter import LlmAdapter, PreparedAdapterCall
from ..cancel import CancelToken, IdleWatchdog
from ..config import LlmModelConfig
from ..errors import (
    ABORTED,
    INVALID_REQUEST,
    MISSING_CREDENTIAL,
    TIMEOUT,
    TRANSPORT,
    LlmError,
)
from ..retry import RetryPolicy
from ..sse import parse_event_stream
from ...standards import (
    LLM_DEFAULT_MAX_OUTPUT_TOKENS,
    LLM_REQUEST_TIMEOUT_S,
    LLM_STREAM_IDLE_TIMEOUT_S,
)
from ..transport import (
    HttpRequest,
    HttpResponse,
    HttpTransport,
    TransportError,
    UrllibHttpTransport,
)
from ..types import (
    GenerateOptions,
    LlmProviderInfo,
    LlmResolvedModelInfo,
    StreamChunk,
)
from .common import (
    body_for,
    http_failure,
    read_body,
    transport_failure,
)
from .messages_serialize import serialize_request
from .messages_translate import translate_messages

AuthStyle = Literal["bearer", "x-api-key", "api-key"]


@dataclass(frozen=True)
class AnthropicMessagesConfig:
    provider: str
    display_name: str
    messages_base_url: str
    api_key: str
    auth_style: AuthStyle = "bearer"
    headers: Mapping[str, str] = field(default_factory=dict)
    request_timeout_s: float = LLM_REQUEST_TIMEOUT_S
    stream_idle_timeout_s: float = LLM_STREAM_IDLE_TIMEOUT_S
    max_output_tokens: int = LLM_DEFAULT_MAX_OUTPUT_TOKENS
    models: tuple[LlmModelConfig, ...] = ()
    retry_policy: RetryPolicy | None = None
    supports_output_effort: bool = False
    extra_body: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.provider:
            raise ValueError("provider must not be empty")
        if not self.display_name:
            raise ValueError("display_name must not be empty")
        if not self.messages_base_url:
            raise ValueError("messages_base_url must not be empty")
        if self.auth_style not in {"bearer", "x-api-key", "api-key"}:
            raise ValueError("unsupported auth_style")
        if self.max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be positive")
        if self.request_timeout_s <= 0 or self.stream_idle_timeout_s <= 0:
            raise ValueError("timeouts must be positive")
        headers = {str(key): str(value) for key, value in self.headers.items()}
        object.__setattr__(self, "headers", headers)
        object.__setattr__(self, "extra_body", dict(self.extra_body))
        models = tuple(self.models)
        if any(not isinstance(model, LlmModelConfig) for model in models):
            raise TypeError("models must contain LlmModelConfig values")
        object.__setattr__(self, "models", models)
        if not isinstance(self.supports_output_effort, bool):
            raise TypeError("supports_output_effort must be a boolean")

    def model(self, model_id: str) -> LlmModelConfig | None:
        return next((model for model in self.models if model.id == model_id), None)


class AnthropicMessagesAdapter(LlmAdapter):
    def __init__(
        self,
        config: AnthropicMessagesConfig,
        transport: HttpTransport | None = None,
    ):
        self.config = config
        self.transport = transport or UrllibHttpTransport()

    def provider_info(self, provider: str | None = None) -> LlmProviderInfo:
        return LlmProviderInfo(
            id=provider or self.config.provider,
            name=self.config.display_name,
        )

    def provider_retry_policy(self, provider: str) -> RetryPolicy | None:
        return self.config.retry_policy

    def provider_timeouts(self, provider: str) -> tuple[float, float]:
        return (
            self.config.request_timeout_s,
            self.config.stream_idle_timeout_s,
        )

    def resolve_model(
        self,
        provider: str,
        model: str,
        cancel: CancelToken | None = None,
    ) -> LlmResolvedModelInfo:
        self._require_provider(provider)
        configured = self.config.model(model)
        if configured is None:
            return LlmResolvedModelInfo(
                provider=provider,
                id=model,
                name=model,
                default_max_tokens=self.config.max_output_tokens,
                input_modalities=("text",),
            )
        return LlmResolvedModelInfo(
            provider=provider,
            id=configured.id,
            name=configured.name,
            context_window=configured.context_window,
            default_max_tokens=(
                configured.max_tokens or self.config.max_output_tokens
            ),
            input_modalities=configured.input_modalities,
            reasoning_efforts=configured.reasoning_efforts,
            default_reasoning_effort=configured.default_reasoning_effort,
            system_prompt_update=configured.system_prompt_update,
            tool_update=configured.tool_update,
        )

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

    def stream(self, options: GenerateOptions) -> Iterator[StreamChunk]:
        return self._generate(options)

    def _generate(self, options: GenerateOptions) -> Iterator[StreamChunk]:
        self._require_provider(options.provider)
        self._require_credential()
        caller = options.cancel or CancelToken()
        watchdog = IdleWatchdog(self.config.stream_idle_timeout_s, caller)
        cancel = CancelToken.combine(caller, watchdog.token)
        response: HttpResponse | None = None
        try:
            request = HttpRequest(
                method="POST",
                url=self._endpoint(),
                headers=self._headers(),
                body=self._body(options),
                timeout_s=self.config.request_timeout_s,
                read_timeout_s=self.config.stream_idle_timeout_s,
            )
            response = self.transport.open(request, cancel)
            if response.status < 200 or response.status >= 300:
                raise http_failure(
                    response.status,
                    response.headers,
                    read_body(response),
                )
            events = parse_event_stream(response.iter_bytes(), on_activity=watchdog.pulse)
            yield from translate_messages(
                events,
                provider=options.provider,
                model=options.model,
            )
        except LlmError as error:
            if watchdog.timed_out:
                raise LlmError.create(
                    "Messages stream idle timeout",
                    TIMEOUT,
                ) from error
            if caller.cancelled:
                raise LlmError.create(
                    "Messages request cancelled",
                    ABORTED,
                ) from error
            raise
        except TransportError as error:
            if watchdog.timed_out:
                raise LlmError.create(
                    "Messages stream idle timeout",
                    TIMEOUT,
                ) from error
            if caller.cancelled:
                raise LlmError.create(
                    "Messages request cancelled",
                    ABORTED,
                ) from error
            raise transport_failure(error, cancel) from error
        except Exception as error:
            if watchdog.timed_out:
                raise LlmError.create(
                    "Messages stream idle timeout",
                    TIMEOUT,
                ) from error
            if caller.cancelled:
                raise LlmError.create(
                    "Messages request cancelled",
                    ABORTED,
                ) from error
            raise LlmError.create(
                f"Messages transport failed: {error}",
                TRANSPORT,
            ) from error
        finally:
            if response is not None:
                response.close()
            watchdog.close()

    def _body(self, options: GenerateOptions) -> bytes:
        body = serialize_request(
            options,
            provider=options.provider,
            max_tokens=options.max_tokens or self.config.max_output_tokens,
            supports_output_effort=self.config.supports_output_effort,
        )
        return body_for(self.config, body)

    def _endpoint(self) -> str:
        base = self.config.messages_base_url.rstrip("/")
        if base.endswith("/messages"):
            return base
        path = urlparse(base).path
        root = base if path.endswith("/v1") else f"{base}/v1"
        return f"{root}/messages"

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "anthropic-version": "2023-06-01",
        }
        api_key = self.config.api_key.strip()
        if api_key:
            if self.config.auth_style == "bearer":
                headers["Authorization"] = f"Bearer {api_key}"
            elif self.config.auth_style == "x-api-key":
                headers["x-api-key"] = api_key
            else:
                headers["api-key"] = api_key
        headers.update(
            {str(key): str(value) for key, value in self.config.headers.items()}
        )
        return headers

    def _require_provider(self, provider: str) -> None:
        if provider != self.config.provider:
            raise LlmError.create(
                f'adapter configured for "{self.config.provider}" cannot serve '
                f'provider "{provider}"',
                INVALID_REQUEST,
            )

    def _require_credential(self) -> None:
        credential_headers = {"authorization", "x-api-key", "api-key"}
        if not self.config.api_key.strip() and not any(
            value.strip()
            for key, value in self.config.headers.items()
            if key.lower() in credential_headers
        ):
            raise LlmError.create(
                f'no credential configured for provider "{self.config.provider}"',
                MISSING_CREDENTIAL,
            )


__all__ = ["AnthropicMessagesAdapter", "AnthropicMessagesConfig"]
