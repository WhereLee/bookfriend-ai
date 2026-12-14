
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from novel_harness.config import ModelSpec, ProviderConfig

from .novel.pack import extract_sources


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

    def search(self, query: str) -> dict[str, Any]:
        started = time.monotonic()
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
        try:
            with urllib.request.urlopen(
                request, timeout=self.provider.timeout
            ) as response:
                raw = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            raise RuntimeError(
                f"web search HTTP {exc.code}: {detail or exc.reason}"
            ) from exc
        except Exception as exc:
            raise RuntimeError(
                f"web search 失败：{type(exc).__name__}: {exc}"
            ) from exc
        data = json.loads(raw)
        choices = data.get("choices") if isinstance(data, dict) else None
        first = choices[0] if isinstance(choices, list) and choices else None
        message = first.get("message") if isinstance(first, dict) else None
        if not isinstance(message, dict):
            raise RuntimeError(f"web search 响应缺少 choices[0].message：{raw[:300]}")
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
        )
        return {
            "query": query,
            "brief": content or "（联网搜索未返回正文）",
            "sources": sources,
            "web_usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "latency_ms": int((time.monotonic() - started) * 1000),
            },
        }


__all__ = ["WebSearcher"]
