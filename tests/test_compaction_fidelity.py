from __future__ import annotations

from bookfriend.harness.compaction import (
    EVIDENCE_HEADER,
    BasicCompactionEngine,
    CompactSpec,
    LlmSummarizer,
    SummaryInput,
    SummaryOutput,
    compact_region,
    open_calls_without_results,
    select_range,
    unmatched_compaction_start,
)
from bookfriend.harness.llm import (
    BlockStart,
    FinishChunk,
    LlmRuntime,
    Stop,
    TextDelta,
    TokenUsage,
    UsageChunk,
)
from bookfriend.harness.meter import TokenMeter, estimate_message
from bookfriend.harness.session import Session, SessionHeader

from v1_04_helpers import ScriptedAdapter


def _session(id_: str = "fidelity") -> Session:
    return Session(SessionHeader(id=id_, created_at=0))


def _call(
    session: Session,
    call_id: str,
    name: str,
    arguments: str,
    *,
    text: str = "",
    step: int = 1,
) -> int:
    blocks: list[dict] = []
    if text:
        blocks.append({"type": "text", "text": text})
    blocks.append(
        {"type": "tool-call", "id": call_id, "name": name, "arguments": arguments}
    )
    return session.append(
        "assistant/message",
        {
            "turn": 1,
            "step": step,
            "message": {
                "role": "assistant",
                "content": blocks,
                "source": {"kind": "model", "provider": "p", "model": "m"},
            },
            "stream": [],
        },
    ).seq


def _result(
    session: Session,
    call_id: str,
    text: str,
    *,
    is_error: bool = False,
    step: int = 1,
) -> int:
    message: dict = {
        "role": "tool",
        "toolCallId": call_id,
        "content": [{"type": "text", "text": text}],
    }
    if is_error:
        message["isError"] = True
    return session.append(
        "tool/result", {"turn": 1, "step": step, "message": message}
    ).seq


def _summary(text: str = "short") -> SummaryOutput:
    return SummaryOutput(
        blocks=({"type": "text", "text": text},),
        provider="p",
        model="m",
    )


def _tool_session() -> Session:
    session = _session()
    session.append("turn/start", {"turn": 1})
    session.append(
        "user/message",
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": "请阅读第一章，找出降龙十八掌的原文。"
                    + "背景材料。" * 80,
                }
            ],
        },
    )
    _call(
        session,
        "call-abc123",
        "read_chapter",
        '{"chapter": 1, "start": 1, "end": 40}',
        text="我先读取第一章。",
        step=1,
    )
    _result(
        session,
        "call-abc123",
        "第一章关键原文：降龙十八掌，刚猛无俦，郭靖习得此掌法。"
        + "后文细节。" * 60,
        step=1,
    )
    _call(session, "call-miss", "read_chapter", '{"chapter": 99}', step=2)
    _result(
        session,
        "call-miss",
        "章节不存在，无法读取。",
        is_error=True,
        step=2,
    )
    return session


def _range(session: Session, retain: int = 0):
    measurement = TokenMeter().measure(session)
    return select_range(session, measurement.nodes, retain_tokens=retain)


def _request_text(options) -> str:
    parts: list[str] = []
    for message in options.messages:
        for block in message.content:
            text = getattr(block, "text", "")
            if text:
                parts.append(text)
    return "\n".join(parts)


def _summary_script(captured: dict):
    def script(options):
        captured["options"] = options
        yield BlockStart(index=0, block_type="text")
        yield TextDelta(index=0, text="摘要")
        yield UsageChunk(TokenUsage(input_tokens=10, output_tokens=2))
        yield FinishChunk(Stop())

    return script


def test_summarizer_keeps_tool_calls_and_tool_results_in_input() -> None:
    captured: dict = {}
    adapter = ScriptedAdapter([_summary_script(captured)])
    runtime = LlmRuntime()
    runtime.register_adapter(["p"], adapter)
    summarizer = LlmSummarizer(runtime, provider="p", model="m", max_tokens=128)
    input_ = SummaryInput(
        messages=(
            {
                "role": "user",
                "content": [{"type": "text", "text": "先读第一章"}],
            },
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "我来查证。"},
                    {"type": "reasoning", "text": "内部推理不应进入摘要"},
                    {
                        "type": "tool-call",
                        "id": "call-abc123",
                        "name": "read_chapter",
                        "arguments": '{"chapter": 1}',
                    },
                ],
                "source": {"kind": "model", "provider": "p", "model": "m"},
            },
            {
                "role": "tool",
                "toolCallId": "call-abc123",
                "content": [
                    {"type": "text", "text": "第一章关键原文：降龙十八掌。"}
                ],
            },
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool-call",
                        "id": "call-err",
                        "name": "read_chapter",
                        "arguments": '{"chapter": 99}',
                    }
                ],
            },
            {
                "role": "tool",
                "toolCallId": "call-err",
                "content": [{"type": "text", "text": "章节不存在"}],
                "isError": True,
            },
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool-call",
                        "id": "call-empty",
                        "name": "list_chapters",
                        "arguments": "{}",
                    }
                ],
            },
            {
                "role": "tool",
                "toolCallId": "call-empty",
                "content": [{"type": "text", "text": ""}],
            },
            {
                "role": "user",
                "content": [{"type": "text", "text": "继续分析"}],
            },
        ),
        provider="p",
        model="m",
    )

    output = summarizer(input_)
    text = _request_text(captured["options"])

    assert output.blocks == ({"type": "text", "text": "摘要"},)
    assert output.usage is not None
    assert adapter.calls[0].purpose == "compaction"
    assert "[user]\n先读第一章" in text
    assert "[assistant]\n我来查证。" in text
    assert "[tool-call id=call-abc123 name=read_chapter]" in text
    assert 'arguments={"chapter": 1}' in text
    assert "[tool result id=call-abc123 error=false]" in text
    assert "第一章关键原文：降龙十八掌。" in text
    assert "[tool result id=call-err error=true]" in text
    assert "章节不存在" in text
    assert "[tool-call id=call-empty name=list_chapters]" in text
    assert "[tool result id=call-empty error=false]" in text
    assert "[user]\n继续分析" in text
    assert "内部推理不应进入摘要" not in text


def test_summarizer_accepts_openai_style_tool_calls() -> None:
    captured: dict = {}
    adapter = ScriptedAdapter([_summary_script(captured)])
    runtime = LlmRuntime()
    runtime.register_adapter(["p"], adapter)
    summarizer = LlmSummarizer(runtime, provider="p", model="m")
    input_ = SummaryInput(
        messages=(
            {
                "role": "assistant",
                "content": [{"type": "text", "text": "查一下"}],
                "tool_calls": [
                    {
                        "id": "call-openai",
                        "type": "function",
                        "function": {
                            "name": "search_text",
                            "arguments": '{"pattern": "郭靖"}',
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call-openai",
                "content": [{"type": "text", "text": "命中 3 处"}],
            },
        ),
        provider="p",
        model="m",
    )

    summarizer(input_)
    text = _request_text(captured["options"])

    assert "[tool-call id=call-openai name=search_text]" in text
    assert 'arguments={"pattern": "郭靖"}' in text
    assert "[tool result id=call-openai error=false]" in text
    assert "命中 3 处" in text


def test_summarizer_warm_prefix_falls_back_when_input_exceeds_limit() -> None:
    captured: dict = {}
    adapter = ScriptedAdapter([_summary_script(captured)])
    runtime = LlmRuntime()
    runtime.register_adapter(["p"], adapter)
    summarizer = LlmSummarizer(
        runtime,
        provider="p",
        model="m",
        max_tokens=64,
        warm_prefix=True,
        max_input_tokens=8,
    )
    input_ = SummaryInput(
        messages=(
            {
                "role": "user",
                "content": [{"type": "text", "text": "material " * 50}],
            },
        ),
        provider="p",
        model="m",
    )
    summarizer(input_)
    options = captured["options"]
    assert options.tools is None
    assert all(message.role == "user" for message in options.messages)
    text = _request_text(options)
    assert "[user]\nmaterial" in text


def test_compact_region_preserves_tool_evidence_in_summary_and_checkpoint() -> None:
    session = _tool_session()
    range_ = _range(session)
    assert range_ is not None

    result = compact_region(
        session,
        range_,
        lambda _input: _summary("short"),
        owner=1,
        stability="whole-surface",
    )

    events = list(session.events)
    summaries = [event for event in events if event.type == "compaction/summary"]
    assert len(summaries) == 1
    blocks = summaries[0].data["summary"]
    assert blocks and all(block["type"] == "text" for block in blocks)
    summary_text = "\n".join(block["text"] for block in blocks)
    framed_text = result.summary[0]["text"]
    checkpoint = session.derive_messages()[-1]

    for text in (summary_text, framed_text, checkpoint["content"][0]["text"]):
        assert EVIDENCE_HEADER in text
        assert "read_chapter [call-abc123]" in text
        assert "降龙十八掌" in text
        assert "read_chapter [call-miss]" in text
        assert "ERROR" in text
        assert "章节不存在" in text

    assert checkpoint["source"]["kind"] == "compact-checkpoint"
    assert checkpoint["source"]["compactionId"] == result.compaction_id
    assert unmatched_compaction_start(session) is None
    assert open_calls_without_results(session) == ()
    assert estimate_message(
        {"role": "user", "content": list(result.summary)}
    ) < result.shadowed_token_count
    assert result.shadowed_seqs == range_.shadowed_seqs
    summary_event = summaries[0]
    checkpoint_event = next(
        event
        for event in events
        if event.type == "user/message"
        and event.data.get("source", {}).get("kind") == "compact-checkpoint"
    )
    assert set(range_.shadowed_seqs) <= set(checkpoint_event.source_event_seqs)
    assert summary_event.seq in checkpoint_event.source_event_seqs
    messages = session.derive_messages()
    assert all(message.get("role") != "tool" for message in messages)


def test_compact_region_without_tools_keeps_plain_summary() -> None:
    session = _session("plain")
    session.append("turn/start", {"turn": 1})
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "one " + "a" * 300}]},
    )
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "two " + "b" * 300}]},
    )
    range_ = _range(session)
    result = compact_region(
        session,
        range_,
        lambda _input: _summary("short"),
        owner=1,
    )

    summaries = [e for e in session.events if e.type == "compaction/summary"]
    assert len(summaries[0].data["summary"]) == 1
    assert EVIDENCE_HEADER not in result.summary[0]["text"]
    assert "short" in result.summary[0]["text"]


def test_compact_region_skips_ledger_when_summary_covers_tool_anchors() -> None:
    session = _tool_session()
    covered = (
        "read_chapter [call-abc123] 返回 第一章关键原文：降龙十八掌，"
        "刚猛无俦，郭靖习得此掌法。 "
        "read_chapter [call-miss] ERROR 章节不存在，无法读取。"
    )
    range_ = _range(session)
    result = compact_region(
        session,
        range_,
        lambda _input: _summary(covered),
        owner=1,
    )

    summaries = [e for e in session.events if e.type == "compaction/summary"]
    assert len(summaries[0].data["summary"]) == 1
    assert EVIDENCE_HEADER not in result.summary[0]["text"]
    assert "call-abc123" in result.summary[0]["text"]


def test_tool_evidence_shrinks_to_compact_anchors_when_budget_is_tight() -> None:
    session = _session("tight")
    session.append("turn/start", {"turn": 1})
    session.append(
        "user/message",
        {
            "role": "user",
            "content": [{"type": "text", "text": "请查这一章。" + "x" * 90}],
        },
    )
    _call(
        session,
        "call-small",
        "read_chapter",
        '{"chapter": 1, "note": "' + "a" * 80 + '"}',
    )
    _result(
        session,
        "call-small",
        "工具执行失败：" + "细节" * 30,
        is_error=True,
    )
    range_ = _range(session)
    result = compact_region(
        session,
        range_,
        lambda _input: _summary("s"),
        owner=1,
    )

    framed_text = result.summary[0]["text"]
    assert estimate_message(
        {"role": "user", "content": list(result.summary)}
    ) < result.shadowed_token_count
    assert EVIDENCE_HEADER in framed_text
    assert "call-small" in framed_text
    assert "read_chapter" in framed_text
    assert "ERROR" in framed_text


def test_pre_step_compaction_keeps_tool_evidence() -> None:
    session = _session("engine")
    session.append("turn/start", {"turn": 1})
    session.append(
        "user/message",
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "请阅读第一章并记住原文。" + "材料" * 300}
            ],
        },
    )
    _call(
        session,
        "call-engine",
        "read_chapter",
        '{"chapter": 1}',
        text="我来读。",
    )
    _result(
        session,
        "call-engine",
        "第一章关键原文：降龙十八掌，刚猛无俦。",
    )
    spec = CompactSpec(
        context_window=200,
        threshold_ratio=0.5,
        retain_tokens=0,
        summary_max_tokens=64,
    )
    engine = BasicCompactionEngine(
        ask_model=lambda _input: _summary("short"),
        meter=TokenMeter(),
        spec=spec,
        provider="p",
        model="m",
    )

    result = engine.compact_if_needed(session, trigger="pre-step", owner=1)

    assert result is not None
    frames = [e for e in session.events if e.type == "compaction/summary"]
    assert len(frames) == 1
    text = frames[0].data["summary"][-1]["text"]
    assert EVIDENCE_HEADER in text
    assert "call-engine" in text
    assert "降龙十八掌" in text
    assert unmatched_compaction_start(session) is None
