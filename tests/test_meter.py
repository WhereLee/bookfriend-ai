from __future__ import annotations

from bookfriend.harness.compaction import BasicCompactionEngine, CompactSpec, SummaryOutput
from bookfriend.harness.meter import (
    TokenMeter,
    estimate_message,
    estimate_text,
    estimate_tools,
    fold_surface,
)
from bookfriend.harness.llm import ToolSchema
from bookfriend.harness.session import Session, SessionHeader


def _session() -> Session:
    return Session(SessionHeader(id="meter", created_at=0))


def test_estimate_text_rounds_up_code_points() -> None:
    assert estimate_text("") == 0
    assert estimate_text("a") == 1
    assert estimate_text("abcd") == 1
    assert estimate_text("abcde") == 2


def test_estimate_message_and_tools() -> None:
    message = {"role": "user", "content": [{"type": "text", "text": "abcd"}]}
    assert estimate_message(message) == 4 + 4 + 1
    tools = (ToolSchema(name="a", description="desc"),)
    assert estimate_tools(tools) > 0
    assert estimate_message({"role": "system", "content": []}) == 0


def test_measure_uses_usage_anchor_and_signed_delta() -> None:
    session = _session()
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "x" * 400}]},
    )
    session.append(
        "request/header",
        {"header": {"provider": "p", "model": "m"}, "reason": "initial"},
    )
    session.append(
        "assistant/message",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "ok"}],
                "source": {"kind": "model", "provider": "p", "model": "m"},
            },
            "usage": {"inputTokens": 500, "outputTokens": 10, "totalTokens": 510},
            "stream": [],
        },
    )
    meter = TokenMeter()
    first = meter.measure(session, header={"provider": "p", "model": "m"})
    assert first.baseline == 510
    assert first.total == first.baseline + first.surface_delta
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "y" * 800}]},
    )
    second = meter.measure(session, header={"provider": "p", "model": "m"})
    assert second.surface_delta > first.surface_delta
    assert second.total > first.total


def test_anchor_is_dropped_when_header_changes() -> None:
    session = _session()
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "x"}]},
    )
    session.append(
        "assistant/message",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "ok"}],
                "source": {"kind": "model", "provider": "p", "model": "m"},
            },
            "usage": {"inputTokens": 50, "outputTokens": 5, "totalTokens": 55},
            "stream": [],
        },
    )
    meter = TokenMeter()
    changed = meter.measure(session, header={"provider": "other", "model": "m"})
    assert changed.surface_delta == 0
    assert changed.baseline == changed.surface_tokens


def test_compaction_shadow_price_lowers_surface_tokens() -> None:
    session = _session()
    for index in range(3):
        session.append(
            "user/message",
            {
                "role": "user",
                "content": [{"type": "text", "text": f"m{index} " + "z" * 400}],
            },
        )
    before = fold_surface(session.events).surface_tokens
    spec = CompactSpec(context_window=10_000, threshold_ratio=0.5, retain_tokens=0)
    engine = BasicCompactionEngine(
        ask_model=lambda _input: SummaryOutput(
            blocks=({"type": "text", "text": "tiny"},),
            provider="p",
            model="m",
        ),
        meter=TokenMeter(),
        spec=spec,
    )
    result = engine.compact_now(session)
    assert result is not None
    after = fold_surface(session.events).surface_tokens
    assert after < before


def test_estimate_block_serializes_dict_text_payloads_conservatively() -> None:
    import json

    payload = {"text": '"' * 60}
    block = {"type": "text", "text": payload}
    message = {"role": "user", "content": [block]}
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    assert estimate_message(message) >= 4 + 4 + estimate_text(encoded)


def test_unknown_block_type_is_priced_by_its_whole_payload() -> None:
    block = {
        "type": "tool-result",
        "toolCallId": "call-1",
        "content": [{"type": "text", "text": "z" * 400}],
    }
    message = {"role": "tool", "content": [block]}
    assert estimate_message(message) >= 4 + 4 + 100


def test_non_list_content_is_estimated_by_its_payload() -> None:
    assert estimate_message({"role": "user", "content": "x" * 400}) >= 104
    assert estimate_message({"role": "user", "content": {"text": "y" * 400}}) >= 100
    assert estimate_message({"role": "user", "content": ""}) == 4


def test_unserializable_payload_falls_back_without_raising() -> None:
    class Weird:
        def __str__(self) -> str:
            return "w" * 200

    message = {
        "role": "user",
        "content": [{"type": "tool-result", "text": Weird()}],
    }
    assert estimate_message(message) >= 50
    assert estimate_tools([Weird()]) >= 50
