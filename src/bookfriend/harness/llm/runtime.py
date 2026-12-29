
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, replace
from typing import Callable, Iterator, Sequence

from .adapter import LlmAdapter
from .cancel import CancelToken
from .errors import (
    DUPLICATE_ADAPTER,
    INVALID_ADAPTER,
    INVALID_MODEL_CONTEXT,
    INVALID_MODEL_INFO,
    INVALID_MODEL_MAX_TOKENS,
    INVALID_PREPARED_CALL,
    NO_ADAPTER,
    REGISTRATION_DISPOSED,
    UNSUPPORTED_REASONING_EFFORT,
    LlmError,
    failure_finish,
)
from .retry import RetryPolicy
from .types import (
    AssistantMessage,
    FinishChunk,
    GenerateOptions,
    LlmCallConfig,
    LlmCallConfigAdapterDefaults,
    LlmProviderInfo,
    LlmResolvedModelInfo,
    StreamChunk,
    call_config_equals,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AdapterRegistration:
    adapter: LlmAdapter
    provider: LlmProviderInfo
    retry_policy: RetryPolicy


@dataclass(frozen=True)
class PreparedDispatch:
    registration: AdapterRegistration
    config: LlmCallConfig
    model_info: LlmResolvedModelInfo
    dispatch: Callable[[GenerateOptions], Iterator[StreamChunk]]


class PreparedLlmCall:

    def __init__(
        self,
        runtime: "LlmRuntime",
        dispatch: PreparedDispatch,
        *,
        adapter_defaults: LlmCallConfigAdapterDefaults,
    ):
        self._runtime = runtime
        self._dispatch = dispatch
        self.config = dispatch.config
        self.retry_policy = dispatch.registration.retry_policy
        timeouts = dispatch.registration.adapter.provider_timeouts(
            dispatch.registration.provider.id
        )
        self.request_timeout_s: float | None = (
            timeouts[0] if timeouts is not None else None
        )
        self.stream_idle_timeout_s: float | None = (
            timeouts[1] if timeouts is not None else None
        )
        self.context_window = dispatch.model_info.context_window
        self.input_modalities = dispatch.model_info.input_modalities
        self.system_prompt_update = dispatch.model_info.system_prompt_update
        self.tool_update = dispatch.model_info.tool_update
        self.adapter_defaults = adapter_defaults
        self._dispatched = False
        self._dispatch_lock = threading.Lock()

    def stream(self, options: GenerateOptions) -> Iterator[StreamChunk]:
        with self._dispatch_lock:
            if self._dispatched:
                raise LlmError.create(
                    "a prepared LLM call can only be dispatched once",
                    INVALID_PREPARED_CALL,
                )
            if not call_config_equals(options, self.config):
                raise LlmError.create(
                    "prepared LLM call config changed before adapter dispatch",
                    INVALID_PREPARED_CALL,
                )
            self._dispatched = True
        return self._runtime._stream_with_registration(options, self._dispatch)


class AdapterRegistrationHandle:

    def __init__(
        self,
        runtime: "LlmRuntime",
        adapter: LlmAdapter,
        providers: Sequence[str],
    ):
        self._runtime = runtime
        self._adapter = adapter
        self._owned: set[str] = set()
        self._released = False
        with self._runtime._lock:
            self._replace(providers)

    def dispose(self) -> None:
        with self._runtime._lock:
            if self._released:
                return
            self._released = True
            for provider in tuple(self._owned):
                registration = self._runtime._adapters.get(provider)
                if registration is not None and registration.adapter is self._adapter:
                    del self._runtime._adapters[provider]
            self._owned.clear()

    def replace(self, providers: Sequence[str]) -> None:
        with self._runtime._lock:
            if self._released:
                raise LlmError.create(
                    "a disposed adapter registration cannot replace its routes",
                    REGISTRATION_DISPOSED,
                )
            self._replace(providers, allow_empty=True)

    def _replace(self, providers: Sequence[str], *, allow_empty: bool = False) -> None:
        prepared = self._runtime._prepare_routes(
            providers,
            self._adapter,
            owned=self._owned,
            allow_empty=allow_empty,
        )
        for provider in tuple(self._owned):
            registration = self._runtime._adapters.get(provider)
            if registration is not None and registration.adapter is self._adapter:
                del self._runtime._adapters[provider]
        self._owned.clear()
        for registration in prepared:
            self._runtime._adapters[registration.provider.id] = registration
            self._owned.add(registration.provider.id)


class LlmRuntime:

    def __init__(self) -> None:
        self._adapters: dict[str, AdapterRegistration] = {}
        self._lock = threading.RLock()

    def register_adapter(
        self,
        providers: Sequence[str],
        adapter: LlmAdapter,
    ) -> AdapterRegistrationHandle:
        if not isinstance(adapter, LlmAdapter):
            raise TypeError("adapter must be an LlmAdapter")
        return AdapterRegistrationHandle(self, adapter, providers)

    def list_providers(self) -> tuple[LlmProviderInfo, ...]:
        with self._lock:
            return tuple(
                LlmProviderInfo(id=item.provider.id, name=item.provider.name)
                for item in self._adapters.values()
            )

    def provider_retry_policy(self, provider: str) -> RetryPolicy:
        return self._registration(provider).retry_policy

    def prepare_call(
        self,
        config: LlmCallConfig,
        cancel: CancelToken | None = None,
        configure: Callable[[LlmCallConfig, LlmResolvedModelInfo], LlmCallConfig]
        | None = None,
    ) -> PreparedLlmCall:
        if cancel is not None:
            cancel.raise_if_cancelled()
        registration = self._registration(config.provider)
        adapter_call = registration.adapter.prepare_call(
            config.provider,
            config.model,
            cancel,
        )
        if cancel is not None:
            cancel.raise_if_cancelled()
        model_info = self._normalize_model_info(
            registration,
            config.model,
            adapter_call.model,
        )
        proposed = config if configure is None else configure(config, model_info)
        if proposed.provider != config.provider or proposed.model != config.model:
            raise LlmError.create(
                "configure may not change the prepared provider or model",
                INVALID_PREPARED_CALL,
            )
        resolved = self._resolve_call_config(proposed, model_info)
        defaults = LlmCallConfigAdapterDefaults(
            reasoning_effort=(
                proposed.reasoning_effort is None
                and resolved.reasoning_effort is not None
            ),
            max_tokens=(
                proposed.max_tokens is None and resolved.max_tokens is not None
            ),
        )
        dispatch = PreparedDispatch(
            registration=registration,
            config=resolved,
            model_info=model_info,
            dispatch=adapter_call.stream,
        )
        return PreparedLlmCall(self, dispatch, adapter_defaults=defaults)

    def stream(self, options: GenerateOptions) -> Iterator[StreamChunk]:
        return self._stream_with_registration(options)

    def _registration(self, provider: str) -> AdapterRegistration:
        with self._lock:
            registration = self._adapters.get(provider)
        if registration is None:
            raise LlmError.create(
                f'no adapter registered for provider "{provider}"',
                NO_ADAPTER,
            )
        return registration

    def _prepare_routes(
        self,
        providers: Sequence[str],
        adapter: LlmAdapter,
        *,
        owned: Sequence[str] = (),
        allow_empty: bool = False,
    ) -> tuple[AdapterRegistration, ...]:
        if isinstance(providers, str):
            raise LlmError.create(
                "adapter providers must be a sequence of route names",
                INVALID_ADAPTER,
            )
        if not providers:
            if allow_empty:
                return ()
            raise LlmError.create(
                "an adapter must register at least one provider",
                INVALID_ADAPTER,
            )
        owned_set = set(owned)
        unique: set[str] = set()
        prepared: list[AdapterRegistration] = []
        for provider in providers:
            if not isinstance(provider, str) or not provider:
                raise LlmError.create(
                    "adapter provider names must be non-empty strings",
                    INVALID_ADAPTER,
                )
            if provider in unique or (
                provider in self._adapters and provider not in owned_set
            ):
                raise LlmError.create(
                    f'an adapter for provider "{provider}" is already registered',
                    DUPLICATE_ADAPTER,
                )
            info = adapter.provider_info(provider)
            if (
                not isinstance(info, LlmProviderInfo)
                or info.id != provider
                or not info.name
            ):
                raise LlmError.create(
                    f'adapter metadata for provider "{provider}" is invalid',
                    INVALID_ADAPTER,
                )
            policy = adapter.provider_retry_policy(provider)
            if policy is None:
                policy = RetryPolicy()
            if not isinstance(policy, RetryPolicy):
                raise LlmError.create(
                    f'adapter retry policy for provider "{provider}" is invalid',
                    INVALID_ADAPTER,
                )
            unique.add(provider)
            prepared.append(
                AdapterRegistration(
                    adapter=adapter,
                    provider=info,
                    retry_policy=policy,
                )
            )
        return tuple(prepared)

    def _normalize_model_info(
        self,
        registration: AdapterRegistration,
        model: str,
        resolved: LlmResolvedModelInfo,
    ) -> LlmResolvedModelInfo:
        provider = registration.provider.id
        if not isinstance(resolved, LlmResolvedModelInfo):
            raise LlmError.create(
                f'adapter returned invalid model metadata for "{provider}/{model}"',
                INVALID_MODEL_INFO,
            )
        if resolved.provider != provider or resolved.id != model:
            raise LlmError.create(
                f'adapter returned mismatched model metadata for "{provider}/{model}"',
                INVALID_MODEL_INFO,
            )
        if not resolved.name:
            raise LlmError.create(
                f'adapter returned an empty model name for "{provider}/{model}"',
                INVALID_MODEL_INFO,
            )
        if resolved.context_window is not None and resolved.context_window <= 0:
            raise LlmError.create(
                f'adapter returned invalid context metadata for "{provider}/{model}"',
                INVALID_MODEL_CONTEXT,
            )
        if (
            resolved.default_max_tokens is not None
            and resolved.default_max_tokens <= 0
        ):
            raise LlmError.create(
                f'adapter returned invalid default maxTokens for "{provider}/{model}"',
                INVALID_MODEL_MAX_TOKENS,
            )
        return resolved

    def _resolve_call_config(
        self,
        config: LlmCallConfig,
        model_info: LlmResolvedModelInfo,
    ) -> LlmCallConfig:
        max_tokens = (
            model_info.default_max_tokens
            if config.max_tokens is None
            else config.max_tokens
        )
        requested = config.reasoning_effort
        efforts = {effort.id for effort in model_info.reasoning_efforts}
        if requested is not None and requested not in efforts:
            raise LlmError.create(
                f"reasoning effort {requested!r} is not supported by "
                f"{model_info.provider}/{model_info.id}",
                UNSUPPORTED_REASONING_EFFORT,
            )
        effective = (
            requested
            if requested is not None
            else model_info.default_reasoning_effort
        )
        if effective is not None and effective not in efforts:
            raise LlmError.create(
                f"default reasoning effort {effective!r} is not supported by "
                f"{model_info.provider}/{model_info.id}",
                UNSUPPORTED_REASONING_EFFORT,
            )
        return replace(
            config,
            reasoning_effort=effective,
            max_tokens=max_tokens,
        )

    def _stream_with_registration(
        self,
        options: GenerateOptions,
        prepared: PreparedDispatch | None = None,
    ) -> Iterator[StreamChunk]:
        yield from self._adapter_stream(options, prepared)

    def _adapter_stream(
        self,
        options: GenerateOptions,
        prepared: PreparedDispatch | None,
    ) -> Iterator[StreamChunk]:
        iterator: Iterator[StreamChunk] | None = None
        try:
            try:
                if prepared is None:
                    registration = self._registration(options.provider)
                    adapter_call = registration.adapter.prepare_call(
                        options.provider,
                        options.model,
                        options.cancel,
                    )
                    model_info = self._normalize_model_info(
                        registration,
                        options.model,
                        adapter_call.model,
                    )
                    config = self._resolve_call_config(options, model_info)
                    dispatch = adapter_call.stream
                else:
                    registration = prepared.registration
                    model_info = prepared.model_info
                    config = prepared.config
                    dispatch = prepared.dispatch
                    if not call_config_equals(options, config):
                        raise LlmError.create(
                            "prepared LLM call config changed before adapter dispatch",
                            INVALID_PREPARED_CALL,
                        )
                resolved_options = (
                    options
                    if call_config_equals(options, config)
                    else replace(
                        options,
                        reasoning_effort=config.reasoning_effort,
                        temperature=config.temperature,
                        max_tokens=config.max_tokens,
                        stop=config.stop,
                    )
                )
                projected = self._for_adapter(resolved_options, registration.adapter)
                iterator = iter(dispatch(projected))
            except Exception as error:
                yield failure_finish(
                    error,
                    cancelled=(
                        options.cancel is not None and options.cancel.cancelled
                    ),
                )
                return

            while True:
                try:
                    chunk = next(iterator)
                except StopIteration:
                    return
                except Exception as error:
                    yield failure_finish(
                        error,
                        cancelled=(
                            options.cancel is not None and options.cancel.cancelled
                        ),
                    )
                    return
                if isinstance(chunk, FinishChunk):
                    yield chunk
                    return
                yield chunk
        finally:
            if iterator is not None:
                close = getattr(iterator, "close", None)
                if close is not None:
                    try:
                        close()
                    except Exception as exc:
                        log.warning(
                            "llm iterator close failed: %s",
                            type(exc).__name__,
                            exc_info=True,
                        )

    def _for_adapter(
        self,
        options: GenerateOptions,
        adapter: LlmAdapter,
    ) -> GenerateOptions:
        changed = False
        messages = []
        for message in options.messages:
            if isinstance(message, AssistantMessage) and message.source.replay_state is not None:
                with self._lock:
                    registration = self._adapters.get(message.source.provider)
                if registration is None or registration.adapter is not adapter:
                    message = replace(
                        message,
                        source=message.source.without_replay_state(),
                    )
                    changed = True
            messages.append(message)
        if not changed:
            return options
        return replace(options, messages=tuple(messages))


__all__ = [
    "AdapterRegistration",
    "AdapterRegistrationHandle",
    "LlmRuntime",
    "PreparedLlmCall",
]
