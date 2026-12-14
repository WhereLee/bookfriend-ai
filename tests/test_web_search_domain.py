from __future__ import annotations

import json
from types import SimpleNamespace

from bookfriend.domains.web import WebSearcher


class FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self) -> bytes:
        return self._payload


class FakeUsage:
    def __init__(self) -> None:
        self.calls: list = []

    def add(self, item) -> None:
        self.calls.append(item)


def provider(name: str) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        base_url="https://example.test/v1",
        api_key="test-key",
        timeout=2.0,
        stream_timeout=None,
        max_output_tokens=128,
    )


def test_mimo_search_uses_native_web_search(monkeypatch) -> None:
    captured: dict = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["headers"] = dict(request.header_items())
        return FakeResponse(
            {
                "choices": [
                    {
                        "message": {
                            "content": "金庸生平简介",
                            "annotations": [
                                {
                                    "type": "url_citation",
                                    "url": "https://example.test/jinyong",
                                    "title": "金庸",
                                }
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 7},
            }
        )

    monkeypatch.setattr(
        "bookfriend.domains.web.urllib.request.urlopen", fake_urlopen
    )
    usage = FakeUsage()
    searcher = WebSearcher(
        provider("mimo"), SimpleNamespace(model="mimo-v1"), usage
    )
    result = searcher.search("金庸")

    assert captured["url"].endswith("/chat/completions")
    assert captured["body"]["tools"][0]["type"] == "web_search"
    assert captured["body"]["stream"] is False
    assert captured["headers"].get("Api-key") == "test-key"
    assert result["brief"] == "金庸生平简介"
    assert result["sources"]
    assert result["web_usage"]["prompt_tokens"] == 5
    assert usage.calls[0].completion_tokens == 7


def test_deepseek_search_uses_both_native_tools(monkeypatch) -> None:
    captured: dict = {}

    def fake_urlopen(request, timeout):
        captured["body"] = json.loads(request.data.decode("utf-8"))
        return FakeResponse(
            {"choices": [{"message": {"content": "摘要"}}], "usage": {}}
        )

    monkeypatch.setattr(
        "bookfriend.domains.web.urllib.request.urlopen", fake_urlopen
    )
    usage = FakeUsage()
    searcher = WebSearcher(
        provider("deepseek"), SimpleNamespace(model="deepseek-v1"), usage
    )
    result = searcher.search("金庸")

    names = [tool["type"] for tool in captured["body"]["tools"]]
    assert names == ["deepseek_web_search", "deepseek_read_url"]
    assert result["brief"] == "摘要"
    assert result["sources"] == []
