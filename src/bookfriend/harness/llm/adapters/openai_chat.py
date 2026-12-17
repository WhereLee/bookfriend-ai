
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterator, Mapping

from ..adapter import LlmAdapter, PreparedAdapterCall
from ..cancel import CancelToken, IdleWatchdog
from ..config import LlmProviderConfig
from ..errors import (
    ABORTED,
    CONTENT_REFUSED,
    EMPTY_RESPONSE,
    INVALID_REQUEST,
    MALFORMED_RESPONSE,
    MISSING_CREDENTIAL,
    STREAM_CLOSED,
    TIMEOUT,
    TRANSPORT,
    LlmError,
)
from ..protocols import (
    CHAT_COMPLETIONS,
    PROTOCOLS,
    REASONING_REPLAY_CONTENT,
    ProtocolCapabilities,
)
from ..sse import SseEvent, parse_event_stream
from ..transport import (
    HttpRequest,
    HttpResponse,
    HttpTransport,
    TransportError,
    UrllibHttpTransport,
)
from ..types import (
    AssistantMessage,
    BlockEnd,
    BlockStart,
    DeveloperMessage,
    FinishChunk,
    GenerateOptions,
    LlmProviderInfo,
    LlmResolvedModelInfo,
    MaxTokens,
    ReasoningBlock,
    ReasoningDelta,
    StreamChunk,
    SystemMessage,
    TextBlock,
    TextDelta,
    ToolCallBlock,
    ToolCallDelta,
    ToolResultMessage,
    UsageChunk,
    UserMessage,
)
from ..usage import normalize_chat_usage
from .common import (
    body_for,
    endpoint,
    ensure_object,
    headers_for,
    http_failure,
    provider_error,
    read_body,
    sse_json,
    text_of,
    tool_text,
    transport_failure,
)
from .finish import CHAT_FINISH_POLICY


@dataclass
class _Block:
    index: int
    kind: str
    text: str = ""
    tool_id: str = ""
    tool_name: str = ""
    args: str = ""
    closed: bool = False


class OpenAIChatAdapter(LlmAdapter):
    def __init__(
        self,
        config: LlmProviderConfig,
        transport: HttpTransport | None = None,
        *,
        capabilities: ProtocolCapabilities | None = None,
    ):
        self.config = config
        self.transport = transport or UrllibHttpTransport()
        self.capabilities = capabilities or PROTOCOLS[CHAT_COMPLETIONS]

    def provider_info(self, provider: str | None = None) -> LlmProviderInfo:
        return LlmProviderInfo(
            id=provider or self.config.provider,
            name=self.config.display_name,
        )

    def provider_retry_policy(self, provider: str):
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

    def _assistant_reasoning(
        self,
        message: AssistantMessage,
        options: GenerateOptions,
    ) -> str:
        if self.capabilities.reasoning_replay != REASONING_REPLAY_CONTENT:
            return ""
        if not options.tools and not self.capabilities.replay_reasoning_without_tools:
            return ""
        return "".join(
            block.text for block in message.content if block.type == "reasoning"
        )

    def _payload(self, options: GenerateOptions) -> dict[str, Any]:
        messages: list[dict[str, Any]] = []
        if options.system:
            messages.append({"role": "system", "content": options.system})
        for message in options.messages:
            if isinstance(message, SystemMessage | DeveloperMessage):
                text = text_of(message.content)
                if text:
                    messages.append({"role": "system", "content": text})
                continue
            if isinstance(message, UserMessage):
                messages.append({"role": "user", "content": text_of(message.content)})
                continue
            if isinstance(message, AssistantMessage):
                text = text_of(message.content)
                calls = [
                    {
                        "id": block.id,
                        "type": "function",
                        "function": {
                            "name": block.name,
                            "arguments": block.arguments,
                        },
                    }
                    for block in message.content
                    if block.type == "tool-call"
                ]
                reasoning = self._assistant_reasoning(message, options)
                if not text and not calls and not reasoning:
                    continue
                item: dict[str, Any] = {"role": "assistant", "content": text}
                if reasoning:
                    item["reasoning_content"] = reasoning
                if calls:
                    item["tool_calls"] = calls
                messages.append(item)
                continue
            if isinstance(message, ToolResultMessage):
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": message.tool_call_id,
                        "content": text_of(message.content),
                    }
                )
                continue
            raise LlmError.create(
                f"Chat completions cannot represent role {message.role}",
                INVALID_REQUEST,
            )
        payload: dict[str, Any] = {
            "model": options.model,
            "messages": messages,
            "max_tokens": options.max_tokens or self.config.max_output_tokens,
            "stream": True,
        }
        if self.config.include_usage:
            payload["stream_options"] = {"include_usage": True}
        if options.temperature is not None:
            payload["temperature"] = options.temperature
        if options.stop is not None:
            payload["stop"] = list(options.stop)
        if options.reasoning_effort is not None:
            payload["reasoning_effort"] = options.reasoning_effort
        if options.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters,
                    },
                }
                for tool in options.tools
            ]
        if options.extra_body:
            payload.update(dict(options.extra_body))
        return payload

    def _generate(self, options: GenerateOptions) -> Iterator[StreamChunk]:
        self._require_credential()
        caller = options.cancel or CancelToken()
        request_timeout_s = (
            options.request_timeout_s or self.config.request_timeout_s
        )
        stream_idle_timeout_s = (
            options.stream_idle_timeout_s or self.config.stream_idle_timeout_s
        )
        watchdog = IdleWatchdog(stream_idle_timeout_s, caller)
        cancel = CancelToken.combine(caller, watchdog.token)
        response: HttpResponse | None = None
        try:
            request = HttpRequest(
                method="POST",
                url=endpoint(self.config.base_url, "/chat/completions"),
                headers=headers_for(self.config),
                body=body_for(self.config, self._payload(options)),
                timeout_s=request_timeout_s,
                read_timeout_s=stream_idle_timeout_s,
            )
            response = self.transport.open(request, cancel)
            if response.status < 200 or response.status >= 300:
                raise http_failure(
                    response.status,
                    response.headers,
                    read_body(response),
                )
            events = parse_event_stream(response.iter_bytes(), on_activity=watchdog.pulse)
            yield from self._translate(events, options, cancel)
        except LlmError as error:
            if watchdog.timed_out:
                raise LlmError.create(
                    "Chat completions stream idle timeout",
                    TIMEOUT,
                ) from error
            if caller.cancelled:
                raise LlmError.create(
                    "Chat completions request cancelled",
                    ABORTED,
                ) from error
            raise
        except TransportError as error:
            if watchdog.timed_out:
                raise LlmError.create(
                    "Chat completions stream idle timeout",
                    TIMEOUT,
                ) from error
            if caller.cancelled:
                raise LlmError.create(
                    "Chat completions request cancelled",
                    ABORTED,
                ) from error
            raise transport_failure(error, cancel) from error
        except Exception as error:
            if watchdog.timed_out:
                raise LlmError.create(
                    "Chat completions stream idle timeout",
                    TIMEOUT,
                ) from error
            if caller.cancelled:
                raise LlmError.create(
                    "Chat completions request cancelled",
                    ABORTED,
                ) from error
            raise LlmError.create(
                f"Chat completions transport failed: {error}",
                TRANSPORT,
            ) from error
        finally:
            if response is not None:
                response.close()
            watchdog.close()

    def _require_credential(self) -> None:
        headers = {key.lower() for key in self.config.headers}
        if not self.config.api_key and "authorization" not in headers:
            raise LlmError.create(
                f'no credential configured for provider "{self.config.provider}"',
                MISSING_CREDENTIAL,
            )

    def _translate(
        self,
        events: Iterator[SseEvent],
        options: GenerateOptions,
        cancel: CancelToken,
    ) -> Iterator[StreamChunk]:
        text: _Block | None = None
        reasoning: _Block | None = None
        tools: dict[int, _Block] = {}
        tools_by_id: dict[str, _Block] = {}
        tools_by_wire_index: dict[int, _Block] = {}
        finish_reason: str | None = None
        refused = False
        usage = None

        for event in events:
            cancel.raise_if_cancelled()
            if event.data == "[DONE]":
                if finish_reason is None:
                    raise LlmError.create(
                        "Chat completions stream closed before finish",
                        STREAM_CLOSED,
                    )
                yield from self._settle(
                    text,
                    reasoning,
                    tools,
                    finish_reason,
                    usage,
                    refused=refused,
                )
                return
            payload = ensure_object(sse_json(event))
            if payload.get("error") is not None:
                raise provider_error(payload)
            choices = payload.get("choices")
            if choices is not None and not isinstance(choices, list):
                raise LlmError.create(
                    "Chat completions choices must be an array",
                    MALFORMED_RESPONSE,
                )
            if isinstance(choices, list) and choices:
                choice = ensure_object(choices[0])
                delta = choice.get("delta")
                if delta is not None:
                    delta = ensure_object(delta)
                    if finish_reason is not None and (
                        delta.get("content")
                        or delta.get("reasoning_content")
                        or delta.get("reasoning")
                        or delta.get("tool_calls")
                        or delta.get("refusal")
                    ):
                        raise LlmError.create(
                            "Chat completions emitted content after finish",
                            MALFORMED_RESPONSE,
                        )
                    refusal_text = delta.get("refusal")
                    if isinstance(refusal_text, str) and refusal_text:
                        refused = True
                    reasoning_text = delta.get("reasoning_content")
                    if not isinstance(reasoning_text, str):
                        reasoning_text = delta.get("reasoning")
                    if isinstance(reasoning_text, str) and reasoning_text:
                        if reasoning is None:
                            reasoning = _Block(index=1, kind="reasoning")
                            yield BlockStart(index=1, block_type="reasoning")
                        reasoning.text += reasoning_text
                        yield ReasoningDelta(index=1, text=reasoning_text)
                    content = delta.get("content")
                    if isinstance(content, str) and content:
                        if text is None:
                            text = _Block(index=0, kind="text")
                            yield BlockStart(index=0, block_type="text")
                        text.text += content
                        yield TextDelta(index=0, text=content)
                    for item in delta.get("tool_calls") or []:
                        item = ensure_object(item)
                        index = item.get("index", 0)
                        if isinstance(index, bool) or not isinstance(index, int):
                            raise LlmError.create(
                                "Chat tool call index must be an integer",
                                MALFORMED_RESPONSE,
                            )
                        raw_id = item.get("id")
                        call_id = str(raw_id) if raw_id not in (None, "") else ""
                        function = item.get("function")
                        function = ensure_object(function) if function is not None else {}
                        block = tools_by_id.get(call_id) if call_id else None
                        if block is None and call_id:
                            candidate = tools_by_wire_index.get(index)
                            if candidate is not None and (
                                not candidate.tool_id
                                or candidate.tool_id == call_id
                            ):
                                block = candidate
                        if block is None and not call_id:
                            block = tools_by_wire_index.get(index)
                        created = block is None
                        if block is None:
                            slot_index = 2 + len(tools)
                            block = _Block(index=slot_index, kind="tool-call")
                            block.tool_id = call_id
                            block.tool_name = str(function.get("name") or "")
                            tools[slot_index] = block
                            if call_id:
                                tools_by_id[call_id] = block
                            tools_by_wire_index[index] = block
                            yield BlockStart(
                                index=slot_index,
                                block_type="tool-call",
                            )
                            yield ToolCallDelta(
                                index=slot_index,
                                id=block.tool_id,
                                name=block.tool_name or None,
                                arguments_delta="",
                            )
                        else:
                            if call_id and not block.tool_id:
                                block.tool_id = call_id
                                tools_by_id[call_id] = block
                            tools_by_wire_index[index] = block
                        slot_index = block.index
                        name_fragment = function.get("name")
                        if (
                            not created
                            and isinstance(name_fragment, str)
                            and name_fragment
                        ):
                            block.tool_name += name_fragment
                        arguments = function.get("arguments")
                        arguments_fragment = arguments if isinstance(arguments, str) else ""
                        if arguments_fragment:
                            block.args += arguments_fragment
                        if (
                            isinstance(name_fragment, str)
                            and name_fragment
                        ) or arguments_fragment:
                            yield ToolCallDelta(
                                index=slot_index,
                                id=block.tool_id,
                                name=block.tool_name or None,
                                arguments_delta=arguments_fragment,
                            )
                if choice.get("finish_reason") is not None:
                    finish_reason = str(choice["finish_reason"])
            if payload.get("usage") is not None:
                usage = normalize_chat_usage(payload["usage"])
        if finish_reason is None:
            raise LlmError.create(
                "Chat completions stream ended before finish",
                STREAM_CLOSED,
            )
        yield from self._settle(
            text,
            reasoning,
            tools,
            finish_reason,
            usage,
            refused=refused,
        )

    def _settle(
        self,
        text: _Block | None,
        reasoning: _Block | None,
        tools: Mapping[int, _Block],
        finish_reason: str,
        usage: Any,
        *,
        refused: bool = False,
    ) -> Iterator[StreamChunk]:
        if text is not None and not text.closed:
            text.closed = True
            yield BlockEnd(index=text.index, block=TextBlock(text=text.text))
        if reasoning is not None and not reasoning.closed:
            reasoning.closed = True
            yield BlockEnd(
                index=reasoning.index,
                block=ReasoningBlock(text=reasoning.text),
            )
        tool_blocks = list(tools.values())
        for block in tool_blocks:
            if not block.closed:
                block.closed = True
                yield BlockEnd(
                    index=block.index,
                    block=ToolCallBlock(
                        id=block.tool_id or f"call-{block.index}",
                        name=block.tool_name,
                        arguments=block.args,
                    ),
                )
        failure = CHAT_FINISH_POLICY.failure(finish_reason)
        if failure is None and refused:
            failure = LlmError.create(
                "Chat completions refused the request",
                CONTENT_REFUSED,
            )
        if failure is not None:
            if usage is not None:
                yield UsageChunk(usage=usage)
            raise failure
        reason = CHAT_FINISH_POLICY.resolve(finish_reason)
        if usage is not None:
            yield UsageChunk(usage=usage)
        if not isinstance(reason, MaxTokens):
            for block in tool_blocks:
                tool_text(
                    ToolCallBlock(
                        id=block.tool_id or f"call-{block.index}",
                        name=block.tool_name,
                        arguments=block.args,
                    )
                )
        has_visible_answer = (
            text is not None and bool(text.text.strip())
        ) or bool(tool_blocks)
        if not has_visible_answer:
            raise LlmError.create(
                "Chat completions returned no visible answer",
                EMPTY_RESPONSE,
            )
        yield FinishChunk(reason)

    def _finish_reason(self, raw: str) -> Any:
        return CHAT_FINISH_POLICY.resolve(raw)


__all__ = ["OpenAIChatAdapter"]
