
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
    INVALID_RESPONSE,
    MALFORMED_RESPONSE,
    MISSING_CREDENTIAL,
    STREAM_CLOSED,
    TIMEOUT,
    TRANSPORT,
    LlmError,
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
    FinishChunk,
    GenerateOptions,
    LlmProviderInfo,
    LlmResolvedModelInfo,
    MaxTokens,
    ReasoningBlock,
    ReasoningDelta,
    Stop,
    StreamChunk,
    TextBlock,
    TextDelta,
    ToolCallBlock,
    ToolCallDelta,
    ToolCalls,
    ToolResultMessage,
    UserMessage,
    SystemMessage,
    DeveloperMessage,
    UsageChunk,
)
from ..usage import normalize_responses_usage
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
from .finish import RESPONSES_INCOMPLETE_FINISH_POLICY


@dataclass
class _Block:
    index: int
    kind: str
    text: str = ""
    tool_id: str = ""
    tool_name: str = ""
    args: str = ""
    closed: bool = False


class OpenAIResponsesAdapter(LlmAdapter):
    def __init__(
        self,
        config: LlmProviderConfig,
        transport: HttpTransport | None = None,
    ):
        self.config = config
        self.transport = transport or UrllibHttpTransport()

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
                context_window=None,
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

    def _payload(self, options: GenerateOptions) -> dict[str, Any]:
        instructions: list[str] = [options.system] if options.system else []
        items: list[dict[str, Any]] = []
        for message in options.messages:
            if isinstance(message, SystemMessage | DeveloperMessage):
                text = text_of(message.content)
                if text:
                    instructions.append(text)
                continue
            if isinstance(message, UserMessage):
                text = text_of(message.content)
                if text:
                    items.append(
                        {
                            "role": "user",
                            "content": [{"type": "input_text", "text": text}],
                        }
                    )
                continue
            if isinstance(message, AssistantMessage):
                text = text_of(message.content)
                if text:
                    items.append(
                        {
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": text}],
                        }
                    )
                for block in message.content:
                    if block.type == "tool-call":
                        items.append(
                            {
                                "type": "function_call",
                                "call_id": block.id,
                                "name": block.name,
                                "arguments": block.arguments,
                            }
                        )
                    elif block.type == "reasoning":
                        raise LlmError.create(
                            "Responses cannot replay historical reasoning blocks",
                            INVALID_REQUEST,
                        )
                    elif block.type != "text":
                        raise LlmError.create(
                            f"Responses cannot represent assistant block {block.type}",
                            INVALID_REQUEST,
                        )
                continue
            if isinstance(message, ToolResultMessage):
                items.append(
                    {
                        "type": "function_call_output",
                        "call_id": message.tool_call_id,
                        "output": text_of(message.content),
                    }
                )
                continue
            raise LlmError.create(
                f"Responses cannot represent message role {message.role}",
                INVALID_REQUEST,
            )
        payload: dict[str, Any] = {
            "model": options.model,
            "input": items,
            "max_output_tokens": options.max_tokens or self.config.max_output_tokens,
            "stream": True,
            "store": False,
        }
        if instructions:
            payload["instructions"] = "\n\n".join(instructions)
        if options.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                    **({"defer_loading": True} if tool.defer_loading else {}),
                }
                for tool in options.tools
            ]
        if options.temperature is not None:
            payload["temperature"] = options.temperature
        if options.reasoning_effort is not None:
            payload["reasoning"] = {"effort": options.reasoning_effort}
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
            endpoint_url = endpoint(self.config.base_url, "/responses")
            request = HttpRequest(
                method="POST",
                url=endpoint_url,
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
                    "Responses stream idle timeout",
                    TIMEOUT,
                ) from error
            if caller.cancelled:
                raise LlmError.create(
                    "Responses request cancelled",
                    ABORTED,
                ) from error
            raise
        except TransportError as error:
            if watchdog.timed_out:
                raise LlmError.create("Responses stream idle timeout", TIMEOUT) from error
            if caller.cancelled:
                raise LlmError.create("Responses request cancelled", ABORTED) from error
            raise transport_failure(error, cancel) from error
        except Exception as error:
            if watchdog.timed_out:
                raise LlmError.create("Responses stream idle timeout", TIMEOUT) from error
            if caller.cancelled:
                raise LlmError.create("Responses request cancelled", ABORTED) from error
            raise LlmError.create(
                f"Responses transport failed: {error}",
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
        blocks: dict[int, _Block] = {}
        item_index: dict[str, int] = {}
        finished = False
        refused = False
        usage = None

        def ensure(index: int, kind: str) -> _Block:
            block = blocks.get(index)
            if block is None:
                block = _Block(index=index, kind=kind)
                blocks[index] = block
            return block

        for event in events:
            cancel.raise_if_cancelled()
            if event.data == "[DONE]":
                if not finished:
                    raise LlmError.create(
                        "Responses stream closed before completion",
                        STREAM_CLOSED,
                    )
                return
            payload = ensure_object(sse_json(event))
            kind = payload.get("type")
            if (
                event.event is not None
                and isinstance(kind, str)
                and event.event != kind
            ):
                raise LlmError.create(
                    "Responses SSE event type does not match its payload",
                    MALFORMED_RESPONSE,
                )
            if kind == "error":
                raise provider_error(payload)
            if kind == "response.output_item.added":
                item = ensure_object(payload.get("item"))
                index = self._index(payload, item_index, item)
                item_type = item.get("type")
                if item_type == "message":
                    if self._has_refusal(item):
                        refused = True
                    text = self._content_text(item)
                    if text:
                        block = ensure(index, "text")
                        block.text += text
                        yield BlockStart(index=index, block_type="text")
                        yield TextDelta(index=index, text=text)
                elif item_type == "reasoning":
                    text = self._reasoning_text(item)
                    if text:
                        block = ensure(index, "reasoning")
                        block.text += text
                        yield BlockStart(index=index, block_type="reasoning")
                        yield ReasoningDelta(index=index, text=text)
                elif item_type == "function_call":
                    block = ensure(index, "tool-call")
                    block.tool_id = str(item.get("call_id") or item.get("id") or "")
                    block.tool_name = str(item.get("name") or "")
                    yield BlockStart(index=index, block_type="tool-call")
                    yield ToolCallDelta(
                        index=index,
                        id=block.tool_id,
                        name=block.tool_name or None,
                        arguments_delta="",
                    )
                else:
                    raise LlmError.create(
                        f"Responses returned unsupported item {item_type!r}",
                        "UNSUPPORTED_CONTENT",
                    )
                continue
            if kind in (
                "response.output_text.delta",
                "response.reasoning_summary_text.delta",
                "response.reasoning_text.delta",
            ):
                index = self._index(payload, item_index, None)
                text = payload.get("delta")
                if not isinstance(text, str):
                    raise LlmError.create(
                        "Responses delta must be a string",
                        MALFORMED_RESPONSE,
                    )
                if text == "":
                    continue
                if kind == "response.output_text.delta":
                    block = ensure(index, "text")
                    if block.closed:
                        continue
                    if not block.text:
                        yield BlockStart(index=index, block_type="text")
                    block.text += text
                    yield TextDelta(index=index, text=text)
                else:
                    block = ensure(index, "reasoning")
                    if block.closed:
                        continue
                    if not block.text:
                        yield BlockStart(index=index, block_type="reasoning")
                    block.text += text
                    yield ReasoningDelta(index=index, text=text)
                continue
            if kind == "response.refusal.delta":
                delta = payload.get("delta")
                if not isinstance(delta, str):
                    raise LlmError.create(
                        "Responses refusal delta must be a string",
                        MALFORMED_RESPONSE,
                    )
                if delta:
                    refused = True
                continue
            if kind == "response.function_call_arguments.delta":
                index = self._index(payload, item_index, None)
                block = ensure(index, "tool-call")
                if block.closed:
                    continue
                delta = payload.get("delta")
                if not isinstance(delta, str):
                    raise LlmError.create(
                        "Responses tool argument delta must be a string",
                        MALFORMED_RESPONSE,
                    )
                if not block.tool_id:
                    block.tool_id = str(payload.get("call_id") or "")
                block.args += delta
                yield ToolCallDelta(
                    index=index,
                    id=block.tool_id,
                    name=None,
                    arguments_delta=delta,
                )
                continue
            if kind == "response.output_item.done":
                item = ensure_object(payload.get("item"))
                index = self._index(payload, item_index, item)
                item_type = item.get("type")
                block = blocks.get(index)
                if item_type == "message":
                    if self._has_refusal(item):
                        refused = True
                    if block is None:
                        text = self._content_text(item)
                        if text:
                            block = ensure(index, "text")
                            block.text = text
                            yield BlockStart(index=index, block_type="text")
                    if block is not None and not block.closed:
                        if not block.text:
                            block.text = self._content_text(item)
                        block.closed = True
                        yield BlockEnd(
                            index=index,
                            block=TextBlock(text=block.text),
                        )
                elif item_type == "reasoning":
                    if block is None:
                        text = self._reasoning_text(item)
                        if text:
                            block = ensure(index, "reasoning")
                            block.text = text
                            yield BlockStart(index=index, block_type="reasoning")
                    if block is not None and not block.closed:
                        if not block.text:
                            block.text = self._reasoning_text(item)
                        block.closed = True
                        yield BlockEnd(
                            index=index,
                            block=ReasoningBlock(text=block.text),
                        )
                elif item_type == "function_call":
                    if block is None:
                        block = ensure(index, "tool-call")
                        yield BlockStart(index=index, block_type="tool-call")
                    if not block.closed:
                        block.tool_id = str(
                            item.get("call_id") or item.get("id") or block.tool_id
                        )
                        block.tool_name = str(item.get("name") or block.tool_name)
                        if not block.args:
                            block.args = str(item.get("arguments") or "")
                        block.closed = True
                        yield BlockEnd(
                            index=index,
                            block=ToolCallBlock(
                                id=block.tool_id or f"call-{index}",
                                name=block.tool_name,
                                arguments=block.args,
                            ),
                        )
                continue
            if kind in ("response.completed", "response.incomplete"):
                response = payload.get("response")
                tool_blocks = [
                    block for block in blocks.values() if block.kind == "tool-call"
                ]
                try:
                    reason = self._finish_reason(
                        kind,
                        response,
                        bool(tool_blocks),
                        refused,
                    )
                except LlmError:
                    if (
                        isinstance(response, Mapping)
                        and response.get("usage") is not None
                    ):
                        usage = normalize_responses_usage(response["usage"])
                        yield UsageChunk(usage=usage)
                    raise
                open_blocks = [block for block in blocks.values() if not block.closed]
                if open_blocks:
                    raise LlmError.create(
                        "Responses completed with an open content block",
                        MALFORMED_RESPONSE,
                    )
                if isinstance(response, Mapping) and response.get("usage") is not None:
                    usage = normalize_responses_usage(response.get("usage"))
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
                has_visible_answer = any(
                    block.kind == "tool-call"
                    or (block.kind == "text" and bool(block.text.strip()))
                    for block in blocks.values()
                )
                if not has_visible_answer:
                    raise LlmError.create(
                        "Responses returned no visible answer",
                        EMPTY_RESPONSE,
                    )
                yield FinishChunk(reason)
                finished = True
                return
            if kind in ("response.failed", "response.error"):
                raise provider_error(payload.get("response") or payload)
        if not finished:
            raise LlmError.create(
                "Responses stream ended before completion",
                STREAM_CLOSED,
            )

    def _index(
        self,
        payload: Mapping[str, Any],
        item_index: dict[str, int],
        item: Mapping[str, Any] | None,
    ) -> int:
        raw = payload.get("output_index")
        if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
            index = raw
        else:
            item_id = str((item or {}).get("id") or payload.get("item_id") or "")
            index = item_index.get(item_id, 0)
        item_id = str((item or {}).get("id") or payload.get("item_id") or "")
        if item_id:
            item_index[item_id] = index
        return index

    def _content_text(self, item: Mapping[str, Any]) -> str:
        parts = item.get("content")
        if not isinstance(parts, list):
            return ""
        texts = []
        for part in parts:
            if isinstance(part, Mapping) and part.get("type") in (
                "output_text",
                "text",
            ):
                value = part.get("text")
                if isinstance(value, str):
                    texts.append(value)
        return "".join(texts)

    def _reasoning_text(self, item: Mapping[str, Any]) -> str:
        texts = []
        for key in ("summary", "content"):
            parts = item.get(key)
            if isinstance(parts, list):
                for part in parts:
                    if isinstance(part, Mapping) and isinstance(part.get("text"), str):
                        texts.append(part["text"])
        return "".join(texts)

    def _has_refusal(self, item: Mapping[str, Any]) -> bool:
        parts = item.get("content")
        if not isinstance(parts, list):
            return False
        for part in parts:
            if isinstance(part, Mapping) and part.get("type") == "refusal":
                value = part.get("refusal")
                if isinstance(value, str) and value.strip():
                    return True
        return False

    def _finish_reason(
        self,
        kind: str,
        response: Any,
        has_tools: bool,
        refused: bool = False,
    ) -> Any:
        mapping = response if isinstance(response, Mapping) else None
        if mapping is not None and (
            mapping.get("error") is not None
            or mapping.get("status") in {"failed", "cancelled"}
        ):
            raise provider_error(mapping)
        if refused:
            raise LlmError.create("Responses content was refused", CONTENT_REFUSED)
        details = mapping.get("incomplete_details") if mapping is not None else None
        incomplete = (
            kind == "response.incomplete"
            or isinstance(details, Mapping)
            or (mapping is not None and mapping.get("status") == "incomplete")
        )
        if incomplete:
            if isinstance(details, Mapping) and isinstance(details.get("reason"), str):
                return RESPONSES_INCOMPLETE_FINISH_POLICY.resolve(details["reason"])
            raise LlmError.create(
                "Responses completed without a supported finish reason",
                INVALID_RESPONSE,
            )
        if kind == "response.completed":
            return ToolCalls() if has_tools else Stop()
        raise LlmError.create(
            "Responses completed without a supported finish reason",
            INVALID_RESPONSE,
        )


__all__ = ["OpenAIResponsesAdapter"]
