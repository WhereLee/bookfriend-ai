
from __future__ import annotations

import json
import math
import socket
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from novel_harness.config import ModelSpec, ProviderConfig

from ..harness.llm.cancel import CancelToken
from ..harness.tools import TOOL_ABORTED, ToolRuntimeError
from .novel.pack import extract_sources

DEFAULT_TIMEOUT_S = 30.0
DEFAULT_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_BRIEF_CHARS = 6000
DEFAULT_MAX_SOURCES = 8
_MAX_ERROR_DETAIL_BYTES = 512
_READ_CHUNK_BYTES = 65536
_CONNECT_POLL_S = 0.02


def _headers(provider: ProviderConfig) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {provider.api_key}",
    }
    if provider.name == "mimo":
        headers["api-key"] = provider.api_key
    return headers


def _native_tools(provider: str) -> list[dict[str, Any]]:
    if provider == "mimo":
        return [
            {
                "type": "web_search",
                "max_keyword": 5,
                "force_search": True,
                "limit": 10,
            }
        ]
    if provider == "deepseek":
        return [
            {"type": "deepseek_web_search", "name": "deepseek_web_search"},
            {"type": "deepseek_read_url", "name": "deepseek_read_url"},
        ]
    raise ValueError(f"未知 provider：{provider}")


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _cached_tokens(usage: dict[str, Any]) -> int:
    for key in ("input_tokens_details", "prompt_tokens_details"):
        details = usage.get(key)
        if isinstance(details, dict):
            value = _as_int(details.get("cached_tokens"))
            if value:
                return value
    for key in (
        "prompt_cache_hit_tokens",
        "cached_tokens",
        "prompt_cache_hit",
    ):
        value = _as_int(usage.get(key))
        if value:
            return value
    return 0


def _reasoning_tokens(usage: dict[str, Any]) -> int:
    for key in ("output_tokens_details", "completion_tokens_details"):
        details = usage.get(key)
        if isinstance(details, dict):
            value = _as_int(details.get("reasoning_tokens"))
            if value:
                return value
    return _as_int(usage.get("reasoning_tokens"))


def _positive_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def _effective_timeout(provider_timeout: Any, requested: Any) -> float:
    candidates = [
        item
        for item in (
            _positive_float(provider_timeout),
            _positive_float(requested),
        )
        if item is not None
    ]
    return min(candidates) if candidates else DEFAULT_TIMEOUT_S


def _cancelled_error() -> ToolRuntimeError:
    return ToolRuntimeError(
        "web search was cancelled",
        TOOL_ABORTED,
        name="AbortError",
    )


def _close_quietly(raw: Any) -> None:
    close = getattr(raw, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


@dataclass(frozen=True)
class _UsageResponse:
    prompt_tokens: int
    completion_tokens: int
    reasoning_tokens: int
    cached_tokens: int


class WebSearcher:
    def __init__(
        self,
        provider: ProviderConfig,
        model: ModelSpec,
        usage: Any,
    ) -> None:
        self.provider = provider
        self.model = model
        self.usage = usage

    def search(
        self,
        query: str,
        *,
        cancel: CancelToken | None = None,
        timeout_s: float | None = None,
        max_response_bytes: int | None = None,
        max_brief_chars: int | None = None,
        max_sources: int | None = None,
    ) -> dict[str, Any]:
        started = time.monotonic()
        if cancel is not None and cancel.cancelled:
            raise _cancelled_error()
        effective_timeout = _effective_timeout(self.provider.timeout, timeout_s)
        response_limit = (
            _positive_int(max_response_bytes) or DEFAULT_MAX_RESPONSE_BYTES
        )
        brief_limit = _positive_int(max_brief_chars) or DEFAULT_MAX_BRIEF_CHARS
        source_limit = _positive_int(max_sources) or DEFAULT_MAX_SOURCES
        body = {
            "model": self.model.model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "你是搜索助手。只用联网搜索工具查公开资料，"
                        "返回简洁的研究简报和来源；不要给小说情节的最终结论。"
                    ),
                },
                {"role": "user", "content": f"搜索：{query}"},
            ],
            "tools": _native_tools(self.provider.name),
            "temperature": 0.2,
            "stream": False,
        }
        request = urllib.request.Request(
            f"{self.provider.base_url.rstrip('/')}/chat/completions",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=_headers(self.provider),
            method="POST",
        )
        raw = self._open(
            request,
            cancel=cancel,
            timeout_s=effective_timeout,
        )
        deadline = started + effective_timeout
        remove_cancel: Any = None
        if cancel is not None:
            remove_cancel = cancel.add_callback(lambda: _close_quietly(raw))
        try:
            data_bytes = self._read_bounded(
                raw,
                cancel=cancel,
                deadline=deadline,
                max_bytes=response_limit,
                error_prefix="web search 响应",
            )
        finally:
            if remove_cancel is not None:
                remove_cancel()
            _close_quietly(raw)
        try:
            raw_text = data_bytes.decode("utf-8")
            data = json.loads(raw_text)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            if cancel is not None and cancel.cancelled:
                raise _cancelled_error() from exc
            raise RuntimeError(
                f"web search 响应不是合法 JSON：{type(exc).__name__}"
            ) from exc
        choices = data.get("choices") if isinstance(data, dict) else None
        first = choices[0] if isinstance(choices, list) and choices else None
        message = first.get("message") if isinstance(first, dict) else None
        if not isinstance(message, dict):
            raise RuntimeError(
                f"web search 响应缺少 choices[0].message：{raw_text[:300]}"
            )
        content = message.get("content")
        content = content if isinstance(content, str) else ""
        annotations = message.get("annotations")
        if not isinstance(annotations, list):
            annotations = data.get("annotations")
        annotations = annotations if isinstance(annotations, list) else []
        usage = data.get("usage") if isinstance(data, dict) else {}
        usage = usage if isinstance(usage, dict) else {}
        prompt_tokens = _as_int(usage.get("prompt_tokens"))
        completion_tokens = _as_int(usage.get("completion_tokens"))
        response_usage = _UsageResponse(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            reasoning_tokens=_reasoning_tokens(usage),
            cached_tokens=_cached_tokens(usage),
        )
        try:
            self.usage.add(response_usage)
        except AttributeError:
            pass
        sources = extract_sources(
            [item for item in annotations if isinstance(item, dict)],
            content,
        )[:source_limit]
        brief = content or "（联网搜索未返回正文）"
        truncated = False
        if len(brief) > brief_limit:
            brief = brief[: max(1, brief_limit - 1)].rstrip() + "…"
            truncated = True
        result: dict[str, Any] = {
            "query": query,
            "brief": brief,
            "sources": sources,
            "web_usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "latency_ms": int((time.monotonic() - started) * 1000),
            },
        }
        if truncated:
            result["truncated"] = True
        return result

    def _open(
        self,
        request: urllib.request.Request,
        *,
        cancel: CancelToken | None,
        timeout_s: float,
    ) -> Any:
        result: dict[str, Any] = {}
        done = threading.Event()
        abandoned = threading.Event()

        def connect() -> None:
            try:
                raw = urllib.request.urlopen(request, timeout=timeout_s)
            except BaseException as exc:
                result["error"] = exc
                if abandoned.is_set():
                    _close_quietly(exc)
            else:
                if abandoned.is_set():
                    _close_quietly(raw)
                else:
                    result["raw"] = raw
            finally:
                done.set()

        worker = threading.Thread(
            target=connect,
            name="web-search-connect",
            daemon=True,
        )
        worker.start()
        deadline = time.monotonic() + timeout_s
        while not done.wait(_CONNECT_POLL_S):
            if cancel is not None and cancel.cancelled:
                abandoned.set()
                raise _cancelled_error()
            if time.monotonic() >= deadline:
                abandoned.set()
                raise RuntimeError(
                    f"web search 超时：超过 {timeout_s:g}s 未响应"
                )
        error = result.get("error")
        if error is not None:
            if cancel is not None and cancel.cancelled:
                raise _cancelled_error()
            if isinstance(error, urllib.error.HTTPError):
                detail = ""
                try:
                    body = self._read_bounded(
                        error,
                        cancel=cancel,
                        deadline=deadline,
                        max_bytes=_MAX_ERROR_DETAIL_BYTES,
                        error_prefix="web search 错误响应",
                    )
                    detail = body.decode("utf-8", errors="replace")[:300]
                except ToolRuntimeError:
                    raise
                except Exception:
                    detail = ""
                raise RuntimeError(
                    f"web search HTTP {error.code}: {detail or error.reason}"
                ) from error
            if isinstance(error, TimeoutError | socket.timeout):
                raise RuntimeError(
                    f"web search 超时：超过 {timeout_s:g}s 未响应"
                ) from error
            if isinstance(error, urllib.error.URLError):
                reason = getattr(error, "reason", None)
                if isinstance(reason, TimeoutError | socket.timeout):
                    raise RuntimeError(
                        f"web search 超时：超过 {timeout_s:g}s 未响应"
                    ) from error
            raise RuntimeError(
                f"web search 失败：{type(error).__name__}: {error}"
            ) from error
        raw = result.get("raw")
        if raw is None:
            raise RuntimeError("web search 连接没有返回响应")
        return raw

    def _read_bounded(
        self,
        raw: Any,
        *,
        cancel: CancelToken | None,
        deadline: float,
        max_bytes: int,
        error_prefix: str,
    ) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            if cancel is not None and cancel.cancelled:
                raise _cancelled_error()
            if time.monotonic() >= deadline:
                raise RuntimeError(f"{error_prefix}超时")
            try:
                try:
                    chunk = raw.read(_READ_CHUNK_BYTES)
                except TypeError:
                    chunk = raw.read()
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise RuntimeError(
                            f"{error_prefix}过大（超过 {max_bytes} 字节上限）"
                        )
                    chunks.append(bytes(chunk))
                    break
            except RuntimeError:
                raise
            except (TimeoutError, socket.timeout) as exc:
                if cancel is not None and cancel.cancelled:
                    raise _cancelled_error() from exc
                raise RuntimeError(f"{error_prefix}超时") from exc
            except OSError as exc:
                if cancel is not None and cancel.cancelled:
                    raise _cancelled_error() from exc
                raise RuntimeError(
                    f"web search 读取失败：{type(exc).__name__}: {exc}"
                ) from exc
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise RuntimeError(
                    f"{error_prefix}过大（超过 {max_bytes} 字节上限）"
                )
            chunks.append(bytes(chunk))
        return b"".join(chunks)


__all__ = ["WebSearcher"]
