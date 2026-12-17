from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from bookfriend.harness.llm.compat import LLMResponse, make_client
from bookfriend.harness.llm.protocols import (
    AGENT_REQUIRED_CAPABILITIES,
    ANTHROPIC_MESSAGES,
    CHAT_COMPLETIONS,
    PROTOCOLS,
    RESPONSES,
    configured_protocol_order,
    normalize_protocol,
    protocol_route_id,
    route_protocol,
    select_protocols,
)
from novel_harness.config import MODELS, PROVIDER_PROTOCOLS, get_provider_config


def _provider(name: str = "mimo", **extra: object):
    values = {
        "name": name,
        "base_url": "http://127.0.0.1:9",
        "api_key": "test-key",
        "timeout": 1.0,
        "stream_timeout": None,
        "max_output_tokens": 128,
    }
    values.update(extra)
    return SimpleNamespace(**values)


def _response(text: str = "ok") -> LLMResponse:
    return LLMResponse(
        content=text,
        tool_calls=[],
        annotations=[],
        prompt_tokens=1,
        completion_tokens=1,
        finish_reason="stop",
    )


def test_capability_table_is_explicit_and_agent_safe() -> None:
    chat = PROTOCOLS[CHAT_COMPLETIONS]
    responses = PROTOCOLS[RESPONSES]
    anthropic = PROTOCOLS[ANTHROPIC_MESSAGES]
    assert chat.tools and chat.parallel_tools and chat.cache_usage
    assert chat.reasoning_replay == "content"
    assert chat.replay_reasoning_without_tools is False
    assert responses.tools and responses.parallel_tools
    assert responses.reasoning_replay == "none"
    assert not responses.supports(AGENT_REQUIRED_CAPABILITIES)
    assert AGENT_REQUIRED_CAPABILITIES == frozenset(
        {"tools", "parallel_tools", "reasoning_replay"}
    )
    assert chat.supports(AGENT_REQUIRED_CAPABILITIES)
    assert anthropic.reasoning_replay == "signed"
    assert anthropic.supports(AGENT_REQUIRED_CAPABILITIES)
    with pytest.raises(ValueError, match="unknown protocol capability"):
        chat.supports(frozenset({"not_a_capability"}))


def test_protocol_order_defaults_and_overrides(monkeypatch) -> None:
    for name in ("MIMO_PROTOCOL", "DEEPSEEK_PROTOCOL", "BOOKFRIEND_PROTOCOL"):
        monkeypatch.delenv(name, raising=False)
    assert configured_protocol_order("mimo")[:2] == (
        CHAT_COMPLETIONS,
        RESPONSES,
    )
    assert configured_protocol_order("deepseek")[:2] == (
        CHAT_COMPLETIONS,
        RESPONSES,
    )
    monkeypatch.setenv("MIMO_PROTOCOL", "responses")
    monkeypatch.setenv("DEEPSEEK_PROTOCOL", "responses")
    assert configured_protocol_order("mimo")[0] == RESPONSES
    assert configured_protocol_order("deepseek")[0] == RESPONSES
    monkeypatch.setenv("BOOKFRIEND_PROTOCOL", "chat")
    assert configured_protocol_order("deepseek")[0] == RESPONSES
    monkeypatch.delenv("DEEPSEEK_PROTOCOL")
    assert configured_protocol_order("deepseek")[0] == CHAT_COMPLETIONS
    with pytest.raises(ValueError, match="unsupported protocol"):
        configured_protocol_order("mimo", environ={"MIMO_PROTOCOL": "bogus"})


def test_protocol_route_ids_round_trip() -> None:
    assert protocol_route_id("mimo", CHAT_COMPLETIONS) == "mimo-chat"
    assert protocol_route_id("mimo", RESPONSES) == "mimo"
    assert protocol_route_id("mimo", ANTHROPIC_MESSAGES) == "mimo-messages"
    assert route_protocol("mimo", "mimo-chat") == CHAT_COMPLETIONS
    assert route_protocol("mimo", "mimo") == RESPONSES
    assert route_protocol("mimo", "mimo-messages") == ANTHROPIC_MESSAGES
    assert route_protocol("mimo", "other") is None
    assert normalize_protocol("chat") == CHAT_COMPLETIONS
    assert normalize_protocol("messages") == ANTHROPIC_MESSAGES


def test_agent_capabilities_skip_responses_and_fall_back_to_chat() -> None:
    selection = select_protocols(
        "mimo",
        available=(CHAT_COMPLETIONS, RESPONSES),
        required=AGENT_REQUIRED_CAPABILITIES,
        supported=(CHAT_COMPLETIONS, RESPONSES),
        environ={"MIMO_PROTOCOL": "responses"},
    )
    assert selection.requested == RESPONSES
    assert selection.protocols == (CHAT_COMPLETIONS,)
    assert "responses skipped" in selection.fallback_reason
    assert "reasoning_replay" in selection.fallback_reason
    assert selection.skipped == (
        (RESPONSES, "missing:reasoning_replay"),
    )
    assert selection.selected == CHAT_COMPLETIONS


def test_unknown_protocol_is_not_silently_selected() -> None:
    with pytest.raises(ValueError, match="unsupported protocol"):
        select_protocols(
            "mimo",
            available=(CHAT_COMPLETIONS, RESPONSES),
            environ={"MIMO_PROTOCOL": "bogus"},
        )


def test_no_capable_protocol_yields_explicit_empty_selection() -> None:
    selection = select_protocols(
        "mimo",
        available=(RESPONSES,),
        required=AGENT_REQUIRED_CAPABILITIES,
        supported=(RESPONSES,),
        environ={},
    )
    assert selection.protocols == ()
    assert selection.selected == ""
    assert "using no protocol" in selection.fallback_reason
    assert "reasoning_replay" in selection.fallback_reason


def test_provider_configuration_declares_protocols() -> None:
    assert PROVIDER_PROTOCOLS["mimo"] == (CHAT_COMPLETIONS, RESPONSES)
    assert PROVIDER_PROTOCOLS["deepseek"] == (CHAT_COMPLETIONS, RESPONSES)
    for spec in MODELS.values():
        provider = get_provider_config(spec.provider)
        assert provider.protocols == PROVIDER_PROTOCOLS[spec.provider]


def test_compat_client_defaults_to_chat_and_honors_override() -> None:
    default = make_client(_provider(), SimpleNamespace(model="m"))
    assert default.protocol == CHAT_COMPLETIONS
    assert default.route_plan.routes[0].provider == "mimo-chat"
    override = make_client(
        _provider(), SimpleNamespace(model="m"), protocol="responses"
    )
    assert override.protocol == RESPONSES
    assert override.route_plan.routes[0].provider == "mimo"


def test_compat_client_requires_replay_capable_protocol_for_reasoning_history() -> None:
    client = make_client(
        _provider(), SimpleNamespace(model="m"), protocol="responses"
    )
    seen: list[str] = []

    def fake_collect(options, on_delta, **kwargs):
        seen.append(options.provider)
        return _response()

    client._collect = fake_collect
    result = client.chat(
        [
            {
                "role": "assistant",
                "reasoning_content": "先想一下",
                "content": "答案",
            },
            {"role": "user", "content": "继续"},
        ]
    )
    assert result.content == "ok"
    assert seen == ["mimo-chat"]
    assert client.protocol == CHAT_COMPLETIONS


def test_compat_client_tools_only_override_can_select_responses() -> None:
    client = make_client(
        _provider(), SimpleNamespace(model="m"), protocol="responses"
    )
    seen: list[str] = []

    def fake_collect(options, on_delta, **kwargs):
        seen.append(options.provider)
        return _response()

    client._collect = fake_collect
    result = client.chat(
        [{"role": "user", "content": "hi"}],
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "search_text",
                    "parameters": {"type": "object"},
                },
            }
        ],
    )
    assert result.content == "ok"
    assert seen == ["mimo"]
    assert client.protocol == RESPONSES


def test_compat_client_respects_provider_declared_protocols() -> None:
    client = make_client(
        _provider(protocols=(RESPONSES,)),
        SimpleNamespace(model="m"),
    )
    assert client._available_protocols == (RESPONSES,)
    assert client.protocol == RESPONSES
    assert client.route_plan.routes[0].provider == "mimo"


def test_compat_fallback_false_does_not_try_second_protocol() -> None:
    client = make_client(
        _provider(), SimpleNamespace(model="m"), fallback=False
    )
    calls = 0

    def fake_collect(options, on_delta, **kwargs):
        nonlocal calls
        calls += 1
        raise ValueError("unexpected")

    client._collect = fake_collect
    with pytest.raises(ValueError):
        client.chat([{"role": "user", "content": "hi"}])
    assert calls == 1


def test_env_example_documents_protocol_overrides() -> None:
    root = Path(__file__).resolve().parents[1]
    text = (root / ".env.example").read_text(encoding="utf-8")
    assert "MIMO_PROTOCOL=chat_completions" in text
    assert "DEEPSEEK_PROTOCOL=chat_completions" in text
    assert "BOOKFRIEND_PROTOCOL=" in text
    assert "BOOKFRIEND_FALLBACK_MODEL=deepseek-flash" in text
