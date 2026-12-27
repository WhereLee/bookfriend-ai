"""独立验收：跨路由回退/熔断跳过可观测、暖前缀压缩与 usage、游标失效契约。

契约锚点（唯一题源）：
- docs/harness-standards.md §1：usage 汇总含 `compaction/summary`，`usageEstimated` 口径。
- docs/harness-standards.md §2.2：暖前缀摘要默认 `warm_prefix=True`、保留角色顺序、
  不携带 tools、超预算/不可 1:1 重放抛 `CompactionError(code="summary")` 不静默扁平化。
- docs/harness-standards.md §3：`CircuitSkip` 帧、`llm/fallback` 持久化事件 schema、
  `lastFallback` 派生视图字段（`turn/start` 清空、`turn/end` 保留）、全熔断 `PROVIDER_CIRCUIT_OPEN`。
- docs/harness-standards.md §5：`SessionProjection.page` / HTTP `cursorStale` 分页规则。
- docs/architecture.md §3：已知事件 `llm/fallback`、非 surface 事件不入气泡、usage 派生口径。
- docs/architecture.md §4：LLM 回退可观测、`LlmSummarizer` 暖前缀与禁止静默扁平化、
  `SummaryOutput.usage_estimated` 落 `compaction/summary.usageEstimated` 并计入 usage。
- docs/architecture.md §5：`_session_view` 含 `lastFallback` 与 `lastTurnError`、
  `GET /api/sessions/{id}/messages` 恒含布尔 `cursorStale`。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator

import httpx
import pytest
from fastapi.testclient import TestClient

from bookfriend.harness.compaction import CompactionError, LlmSummarizer, SummaryInput
from bookfriend.harness.compaction.types import SummaryOutput
from bookfriend.harness.llm import (
    BlockStart,
    FinishChunk,
    LlmRuntime,
    Stop,
    TextDelta,
    TokenUsage,
    ToolSchema,
)
from bookfriend.harness.session import (
    Session,
    SessionHeader,
    SurfaceOp,
    parse_event_record,
    validate_event_data,
)
from bookfriend.harness.session.types import SessionValidationError
from bookfriend.harness.session.payloads import assistant_message_data
from bookfriend.harness.session.read_model import SessionProjection
from bookfriend.harness.session.views import usage_from_events
from bookfriend.local.server import create_app
from support.local import make_runtime, serve, wait_view
from support.loopback import Action, Provider, loopback_endpoint, loopback_runtime
from support.scripted import ScriptedAdapter, text_script

BASE = "http://127.0.0.1:8000"
SUMMARY_USAGE_TYPES = frozenset(
    {"assistant/message", "assistant/attempt", "compaction/summary"}
)
SURFACE_TYPES = frozenset(
    {
        "system/message",
        "developer/message",
        "user/message",
        "assistant/message",
        "tool/result",
    }
)


def _disk_records(data_dir: Path, session_id: str) -> list[dict[str, Any]]:
    path = data_dir / "sessions" / f"{session_id}.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines if line.strip()]
    return [record for record in records if record.get("type") != "session/header"]


def _session_events_from_records(records: list[dict[str, Any]]) -> list[Any]:
    return [parse_event_record(record) for record in records]


def _assistant_texts(view: dict[str, Any]) -> list[str]:
    return [
        block.get("text", "")
        for message in view.get("messages", [])
        if message.get("role") == "assistant"
        for block in message.get("content", [])
        if isinstance(block, dict) and block.get("type") == "text"
    ]


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _usage_totals_independently(
    records: list[dict[str, Any]],
) -> tuple[int, int, int, int]:
    usage_events = [
        record
        for record in records
        if record.get("type") in SUMMARY_USAGE_TYPES
        and isinstance(record.get("data"), dict)
        and isinstance(record["data"].get("usage"), dict)
    ]
    input_tokens = sum(
        record["data"]["usage"].get("inputTokens", 0) for record in usage_events
    )
    output_tokens = sum(
        record["data"]["usage"].get("outputTokens", 0) for record in usage_events
    )
    estimated_calls = sum(
        1
        for record in usage_events
        if record["data"].get("usageEstimated") is True
    )
    return input_tokens, output_tokens, len(usage_events), estimated_calls


def _summarizer_adapter(
    scripts: list[Any],
) -> tuple[LlmRuntime, ScriptedAdapter]:
    adapter = ScriptedAdapter(scripts)
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    return llm, adapter


# ---------------------------------------------------------------------------
# 1. `llm/fallback` 跨路由切换（switch）黑盒链路
# 契约锚点：harness-standards §3（switch schema、lastFallback）、architecture §3/§4/§5
# ---------------------------------------------------------------------------


def test_llm_fallback_switch_persists_event_and_view_and_clears_next_turn(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    primary = Provider(
        [
            Action.error(429, "main provider rate limited"),
            Action.text("primary second-turn reply"),
        ]
    )
    alt = Provider([Action.text("alt route reply", prompt=31, completion=7)])
    runtime = loopback_runtime(
        data_dir,
        loopback_endpoint(primary.url, provider="p-main", model="m-main"),
        fallback=loopback_endpoint(alt.url, provider="p-alt", model="m-alt"),
    )
    try:
        assert runtime.route_plan is not None
        main_route = runtime.route_plan.routes[0]
        alt_route = runtime.route_plan.routes[1]
        with serve(runtime) as base:
            with httpx.Client(base_url=base, timeout=5.0) as client:
                created = client.post("/api/sessions", json={})
                assert created.status_code == 201
                session_id = created.json()["id"]

                sent = client.post(
                    f"/api/sessions/{session_id}/messages",
                    json={"text": "first question triggers fallback"},
                )
                assert sent.status_code == 202
                wait_view(
                    runtime,
                    session_id,
                    lambda view: view["status"] == "idle"
                    and "alt route reply" in _assistant_texts(view),
                )
                response = client.get(f"/api/sessions/{session_id}")
                assert response.status_code == 200
                view = response.json()

                last_fallback = view.get("lastFallback")
                assert isinstance(last_fallback, dict)
                assert last_fallback["kind"] == "switch"
                assert last_fallback["code"] == "RATE_LIMIT"
                assert last_fallback["fromProvider"] == main_route.provider
                assert last_fallback["fromModel"] == main_route.model
                assert last_fallback["toProvider"] == alt_route.provider
                assert last_fallback["toModel"] == alt_route.model
                assert _is_int(last_fallback["turn"]) and last_fallback["turn"] >= 1
                assert _is_int(last_fallback["step"]) and last_fallback["step"] >= 1

                records = _disk_records(data_dir, session_id)
                fallback_records = [
                    record
                    for record in records
                    if record.get("type") == "llm/fallback"
                ]
                assert len(fallback_records) == 1
                event_data = fallback_records[0]["data"]
                assert event_data["kind"] == "switch"
                assert _is_int(event_data["turn"]) and event_data["turn"] >= 1
                assert _is_int(event_data["step"]) and event_data["step"] >= 1
                assert event_data["fromProvider"] == main_route.provider
                assert event_data["fromModel"] == main_route.model
                assert event_data["toProvider"] == alt_route.provider
                assert event_data["toModel"] == alt_route.model
                failure = event_data.get("failure")
                assert isinstance(failure, dict)
                assert failure["code"] == "RATE_LIMIT"
                assert isinstance(failure.get("message"), str) and failure["message"]

                assert _assistant_texts(view) == ["alt route reply"]
                assert view["hasEarlierMessages"] is False
                surface_count = sum(
                    1
                    for record in records
                    if record.get("type") in SURFACE_TYPES
                    and record.get("surfaceOp") is not None
                )
                assert view["messagesTotal"] == surface_count
                assert view["messagesTotal"] == len(view["messages"])
                assert len(primary.requests) == 1
                assert len(alt.requests) == 1

                second_sent = client.post(
                    f"/api/sessions/{session_id}/messages",
                    json={"text": "second turn main recovers"},
                )
                assert second_sent.status_code == 202
                wait_view(
                    runtime,
                    session_id,
                    lambda item: item["status"] == "idle"
                    and "primary second-turn reply" in _assistant_texts(item),
                )
                second_view_response = client.get(f"/api/sessions/{session_id}")
                assert second_view_response.status_code == 200
                assert second_view_response.json()["lastFallback"] is None
    finally:
        runtime.close()
        primary.close()
        alt.close()


# ---------------------------------------------------------------------------
# 2. 熔断打开跳路由（circuit-skip）与全熔断显式失败
# 契约锚点：harness-standards §3（CircuitSkip / PROVIDER_CIRCUIT_OPEN）、architecture §4
# ---------------------------------------------------------------------------


def _open_provider_circuit(runtime: Any, provider_route_id: str) -> None:
    breaker = runtime.circuit_breaker
    for _ in range(10):
        breaker.record_failure(provider_route_id)
    assert breaker.allow(provider_route_id) is False


def test_circuit_open_skip_emits_llm_fallback_and_last_fallback(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    primary = Provider([Action.text("primary should not be called")])
    alt = Provider([Action.text("circuit fallback reply", prompt=19, completion=3)])
    runtime = loopback_runtime(
        data_dir,
        loopback_endpoint(primary.url, provider="p-main", model="m-main"),
        fallback=loopback_endpoint(alt.url, provider="p-alt", model="m-alt"),
    )
    try:
        assert runtime.route_plan is not None
        main_route = runtime.route_plan.routes[0]
        alt_route = runtime.route_plan.routes[1]
        _open_provider_circuit(runtime, main_route.provider)

        with TestClient(create_app(runtime), base_url=BASE) as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            sent = client.post(
                f"/api/sessions/{session_id}/messages", json={"text": "hello"}
            )
            assert sent.status_code == 202
            wait_view(
                runtime,
                session_id,
                lambda view: view["status"] == "idle"
                and "circuit fallback reply" in _assistant_texts(view),
            )
            response = client.get(f"/api/sessions/{session_id}")
            assert response.status_code == 200
            view = response.json()

            records = _disk_records(data_dir, session_id)
            skip_payloads = [
                record["data"]
                for record in records
                if record.get("type") == "llm/fallback"
                and isinstance(record.get("data"), dict)
                and record["data"].get("kind") == "circuit-skip"
            ]
            assert len(skip_payloads) == 1
            payload = skip_payloads[0]
            assert payload["fromProvider"] == main_route.provider
            assert payload["fromModel"] == main_route.model
            assert _is_int(payload["turn"]) and payload["turn"] >= 1
            assert _is_int(payload["step"]) and payload["step"] >= 1
            failure = payload.get("failure")
            assert isinstance(failure, dict)
            assert failure["code"] == "PROVIDER_CIRCUIT_OPEN"
            assert "message" in failure and isinstance(failure["message"], str)
            if payload.get("toProvider") is not None:
                assert payload["toProvider"] == alt_route.provider
            if payload.get("toModel") is not None:
                assert payload["toModel"] == alt_route.model

            last_fallback = view.get("lastFallback")
            assert isinstance(last_fallback, dict)
            assert last_fallback["kind"] == "circuit-skip"
            assert last_fallback["code"] == "PROVIDER_CIRCUIT_OPEN"
            assert _assistant_texts(view) == ["circuit fallback reply"]
            assert len(primary.requests) == 0
            assert len(alt.requests) == 1
    finally:
        runtime.close()
        primary.close()
        alt.close()


def test_all_providers_circuit_open_fails_turn_and_records_skips(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    primary = Provider([Action.text("unreachable primary")])
    alt = Provider([Action.text("unreachable alt")])
    runtime = loopback_runtime(
        data_dir,
        loopback_endpoint(primary.url, provider="p-main", model="m-main"),
        fallback=loopback_endpoint(alt.url, provider="p-alt", model="m-alt"),
    )
    try:
        assert runtime.route_plan is not None
        main_route = runtime.route_plan.routes[0]
        alt_route = runtime.route_plan.routes[1]
        _open_provider_circuit(runtime, main_route.provider)
        _open_provider_circuit(runtime, alt_route.provider)

        with TestClient(create_app(runtime), base_url=BASE) as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            sent = client.post(
                f"/api/sessions/{session_id}/messages", json={"text": "hello"}
            )
            assert sent.status_code == 202
            final_view = wait_view(
                runtime,
                session_id,
                lambda view: view["status"] == "idle"
                and isinstance(view.get("lastTurnError"), dict),
            )
            response = client.get(f"/api/sessions/{session_id}")
            assert response.status_code == 200
            view = response.json()

            last_error = view.get("lastTurnError")
            assert isinstance(last_error, dict)
            assert last_error["code"] == "PROVIDER_CIRCUIT_OPEN"
            assert _assistant_texts(view) == []
            assert _assistant_texts(final_view) == []
            assert len(primary.requests) == 0
            assert len(alt.requests) == 0

            records = _disk_records(data_dir, session_id)
            skip_payloads = [
                record["data"]
                for record in records
                if record.get("type") == "llm/fallback"
                and isinstance(record.get("data"), dict)
                and record["data"].get("kind") == "circuit-skip"
            ]
            assert len(skip_payloads) >= 2
            skipped_from = {payload["fromProvider"] for payload in skip_payloads}
            assert skipped_from == {main_route.provider, alt_route.provider}
            for payload in skip_payloads:
                assert isinstance(payload.get("failure"), dict)
                assert payload["failure"]["code"] == "PROVIDER_CIRCUIT_OPEN"
    finally:
        runtime.close()
        primary.close()
        alt.close()


# ---------------------------------------------------------------------------
# 3. 压缩摘要暖前缀与禁止静默扁平化（LlmSummarizer 公开接口）
# 契约锚点：harness-standards §2.2、architecture §4（默认暖前缀 / 超预算与不可重放报错）
# ---------------------------------------------------------------------------


def _rich_summary_input() -> SummaryInput:
    messages = (
        {"role": "system", "content": [{"type": "text", "text": "系统设定说明"}]},
        {"role": "user", "content": [{"type": "text", "text": "用户提问：解释一下"}]},
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "我先查询资料"},
                {
                    "type": "tool-call",
                    "id": "call-001",
                    "name": "lookup",
                    "arguments": '{"q": "chapter 1"}',
                },
            ],
            "source": {"kind": "model", "provider": "p", "model": "m"},
        },
        {
            "role": "tool",
            "toolCallId": "call-001",
            "content": [{"type": "text", "text": "查询结果：章节正文片段"}],
        },
    )
    return SummaryInput(
        messages=messages,
        tools=(
            ToolSchema(
                name="lookup",
                description="lookup text",
                parameters={"type": "object"},
            ),
        ),
        provider="p",
        model="m",
    )


def test_summarizer_default_warm_prefix_preserves_roles_and_omits_tools() -> None:
    llm, adapter = _summarizer_adapter([text_script("摘要正文")])
    summarizer = LlmSummarizer(llm, provider="p", model="m")
    input_ = _rich_summary_input()

    output = summarizer(input_)

    assert isinstance(output, SummaryOutput)
    assert len(adapter.calls) == 1
    call = adapter.calls[0]
    roles = [message.role for message in call.messages]
    expected_roles = [
        input_message["role"] for input_message in input_.messages
    ] + ["user"]
    assert roles == expected_roles
    assert call.tools is None
    text_parts = [
        getattr(block, "text", "")
        for block in call.messages[-1].content
    ]
    assert any(len(part) > 0 for part in text_parts)


def test_summarizer_warm_prefix_over_budget_raises_summary_without_call() -> None:
    llm, adapter = _summarizer_adapter([text_script("不应发出的摘要")])
    summarizer = LlmSummarizer(
        llm,
        provider="p",
        model="m",
        warm_prefix=True,
        max_input_tokens=10,
    )
    long_text = "这是一段很长的需要压缩的对话内容 " * 40
    input_ = SummaryInput(
        messages=(
            {"role": "user", "content": [{"type": "text", "text": long_text}]},
            {
                "role": "assistant",
                "content": [{"type": "text", "text": long_text}],
                "source": {"kind": "model", "provider": "p", "model": "m"},
            },
        ),
        provider="p",
        model="m",
    )

    with pytest.raises(CompactionError) as excinfo:
        summarizer(input_)

    assert excinfo.value.code == "summary"
    assert adapter.calls == []


def test_summarizer_warm_prefix_non_replayable_raises_summary_without_call() -> None:
    llm, adapter = _summarizer_adapter([text_script("不应发出的摘要")])
    summarizer = LlmSummarizer(
        llm,
        provider="p",
        model="m",
        warm_prefix=True,
    )
    input_ = SummaryInput(
        messages=(
            {"role": "user", "content": [{"type": "text", "text": "合法用户消息"}]},
            {
                "role": "assistant",
                "content": [{"type": "text", "text": "缺少 source 不可重放"}],
            },
        ),
        provider="p",
        model="m",
    )

    with pytest.raises(CompactionError) as excinfo:
        summarizer(input_)

    assert excinfo.value.code == "summary"
    assert adapter.calls == []


def test_summarizer_explicit_flat_transcript_when_warm_prefix_disabled() -> None:
    llm, adapter = _summarizer_adapter([text_script("扁平摘要结果")])
    summarizer = LlmSummarizer(
        llm,
        provider="p",
        model="m",
        warm_prefix=False,
    )
    input_ = _rich_summary_input()

    output = summarizer(input_)

    assert isinstance(output, SummaryOutput)
    assert len(output.blocks) >= 1
    assert any(block.get("type") == "text" for block in output.blocks)
    assert len(adapter.calls) == 1
    roles = [message.role for message in adapter.calls[0].messages]
    assert "assistant" not in roles
    assert "tool" not in roles
    assert roles[-1] == "user"
    assert roles[:-1].count("user") >= 3


# ---------------------------------------------------------------------------
# 4. 压缩 usage 计量与 `usageEstimated` 一致性
# 契约锚点：harness-standards §1、architecture §3/§4（三类事件统一汇总与估算打标）
# ---------------------------------------------------------------------------


def test_compaction_explicit_usage_is_counted_in_all_usage_aggregates(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    runtime, _adapter = make_runtime(
        data_dir,
        [
            text_script(
                "draft answer",
                usage=TokenUsage(input_tokens=137, output_tokens=11),
            ),
            text_script(
                "SUMMARY-MARKER-USAGE-A",
                usage=TokenUsage(input_tokens=53, output_tokens=4),
            ),
        ],
        compact_enabled=True,
        compact_retain_ratio=0.0,
        compact_summary_max_tokens=256,
    )
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            sent = client.post(
                f"/api/sessions/{session_id}/messages",
                json={"text": "背景材料 " * 500},
            )
            assert sent.status_code == 202
            wait_view(
                runtime,
                session_id,
                lambda view: view["status"] == "idle"
                and "draft answer" in _assistant_texts(view),
            )
            compacted = client.post(f"/api/sessions/{session_id}/compact")
            assert compacted.status_code == 200
            assert compacted.json() == {"compacted": True, "sessionId": session_id}

            records = _disk_records(data_dir, session_id)
            summary_records = [
                record
                for record in records
                if record.get("type") == "compaction/summary"
            ]
            assert len(summary_records) == 1
            summary_data = summary_records[0]["data"]
            assert isinstance(summary_data.get("usage"), dict)
            assert summary_data.get("usageEstimated") is not True

            input_sum, output_sum, calls, estimated = _usage_totals_independently(
                records
            )
            assert (input_sum, output_sum) == (137 + 53, 11 + 4)
            assert calls == 2
            assert estimated == 0

            view_response = client.get(f"/api/sessions/{session_id}")
            assert view_response.status_code == 200
            view_usage = view_response.json()["usage"]
            assert view_usage["inputTokens"] == input_sum == 190
            assert view_usage["outputTokens"] == output_sum == 15
            assert view_usage["calls"] == calls == 2
            assert view_usage["estimatedCalls"] == estimated == 0

            events = _session_events_from_records(records)
            oracle = usage_from_events(events)
            assert oracle["inputTokens"] == 190
            assert oracle["outputTokens"] == 15
            assert oracle["calls"] == 2
            assert oracle["estimatedCalls"] == 0

            projection_usage = SessionProjection(events).usage()
            assert projection_usage["inputTokens"] == 190
            assert projection_usage["outputTokens"] == 15
            assert projection_usage["calls"] == 2
            assert projection_usage["estimatedCalls"] == 0
    finally:
        runtime.close()


def _summary_without_usage(text: str) -> Iterator[object]:
    yield BlockStart(index=0, block_type="text")
    yield TextDelta(index=0, text=text)
    yield FinishChunk(Stop())


def test_compaction_missing_usage_is_estimated_flagged_and_counted(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    runtime, _adapter = make_runtime(
        data_dir,
        [
            text_script(
                "draft answer",
                usage=TokenUsage(input_tokens=137, output_tokens=11),
            ),
            lambda _options: _summary_without_usage("SUMMARY-MARKER-USAGE-B"),
        ],
        compact_enabled=True,
        compact_retain_ratio=0.0,
        compact_summary_max_tokens=256,
    )
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            sent = client.post(
                f"/api/sessions/{session_id}/messages",
                json={"text": "背景材料 " * 500},
            )
            assert sent.status_code == 202
            wait_view(
                runtime,
                session_id,
                lambda view: view["status"] == "idle"
                and "draft answer" in _assistant_texts(view),
            )
            compacted = client.post(f"/api/sessions/{session_id}/compact")
            assert compacted.status_code == 200
            assert compacted.json() == {"compacted": True, "sessionId": session_id}

            records = _disk_records(data_dir, session_id)
            summary_records = [
                record
                for record in records
                if record.get("type") == "compaction/summary"
            ]
            assert len(summary_records) == 1
            summary_data = summary_records[0]["data"]
            assert summary_data.get("usageEstimated") is True
            usage = summary_data.get("usage")
            assert isinstance(usage, dict)
            assert _is_int(usage.get("inputTokens")) and usage["inputTokens"] > 0
            assert _is_int(usage.get("outputTokens")) and usage["outputTokens"] > 0

            input_sum, _output_sum, _calls, estimated_calls = (
                _usage_totals_independently(records)
            )
            assert estimated_calls == 1
            view_usage = client.get(f"/api/sessions/{session_id}").json()["usage"]
            assert view_usage["estimatedCalls"] == estimated_calls == 1
            assert view_usage["inputTokens"] == input_sum
            assert view_usage["calls"] == 2
    finally:
        runtime.close()


def test_compaction_summary_rejects_non_true_usage_estimated() -> None:
    base_payload = {
        "compactionId": "cmp-usage-flag-negative",
        "summary": [{"type": "text", "text": "摘要"}],
        "shadowedRange": {"start": 1, "end": 2},
        "shadowedSeqs": [1, 2],
        "shadowedTokenCount": 40,
        "provider": "p",
        "model": "m",
        "usage": {"inputTokens": 20, "outputTokens": 5},
    }
    for bad_value in (False, None, 0, "true"):
        payload = {**base_payload, "usageEstimated": bad_value}
        with pytest.raises(SessionValidationError):
            validate_event_data("compaction/summary", payload)
        session = Session(SessionHeader(id=f"neg-{bad_value!r}"[:20], created_at=0))
        with pytest.raises(SessionValidationError):
            session.append("compaction/summary", dict(payload))


# ---------------------------------------------------------------------------
# 5. 分页游标失效显式 `cursorStale`（#10 后端契约）
# 契约锚点：harness-standards §5、architecture §5（游标不在可见锚点且 >0 时 cursorStale）
# ---------------------------------------------------------------------------


def test_session_projection_page_marks_shadowed_cursor_stale() -> None:
    session = Session(SessionHeader(id="page-proj", created_at=0))
    session.append("turn/start", {"turn": 1})
    seqs: list[int] = []
    for index in range(3):
        user_event = session.append(
            "user/message",
            {
                "id": f"u{index}",
                "role": "user",
                "content": [{"type": "text", "text": f"question {index}"}],
            },
        )
        assistant_event = session.append(
            "assistant/message",
            assistant_message_data(
                1,
                index + 1,
                f"a{index}",
                {
                    "role": "assistant",
                    "content": [{"type": "text", "text": f"answer {index}"}],
                },
                stream=[],
            ),
            surface_op=SurfaceOp("append"),
        )
        seqs.extend([user_event.seq, assistant_event.seq])

    session.compact(
        message={
            "id": "checkpoint-1",
            "role": "user",
            "content": [{"type": "text", "text": "summary checkpoint"}],
            "source": {"kind": "compact-checkpoint", "compactionId": "cmp-page-1"},
        },
        start_seq=seqs[0],
        end_seq=seqs[3],
    )
    projection = SessionProjection(session.events)
    full = projection.page(limit=999)
    assert len(full.anchors) >= 2
    shadowed_seq = seqs[2]
    assert shadowed_seq > 0
    assert shadowed_seq not in full.anchors

    stale_page = projection.page(before=shadowed_seq, limit=2)
    assert stale_page.messages == []
    assert stale_page.has_earlier is False
    assert stale_page.next_before is None
    assert getattr(stale_page, "cursor_stale", None) is True

    zero_page = projection.page(before=0, limit=2)
    assert zero_page.messages == []
    assert zero_page.has_earlier is False
    assert getattr(zero_page, "cursor_stale", None) is False

    valid_anchor = full.anchors[1]
    anchor_page = projection.page(before=valid_anchor, limit=1)
    assert getattr(anchor_page, "cursor_stale", None) is False
    assert anchor_page.messages == [full.messages[0]]
    assert len(anchor_page.messages) == 1


def test_http_messages_before_shadowed_anchor_returns_cursor_stale(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    runtime, _adapter = make_runtime(
        data_dir,
        [
            text_script("答一"),
            text_script("答二"),
            text_script("答三"),
            text_script("摘要四五六七八九十"),
        ],
        compact_enabled=True,
        compact_retain_ratio=0.0,
        compact_summary_max_tokens=256,
        session_message_window=2,
    )
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            for index, answer in enumerate(("答一", "答二", "答三"), 1):
                sent = client.post(
                    f"/api/sessions/{session_id}/messages",
                    json={"text": f"第{index}问 " + "背景细节 " * 120},
                )
                assert sent.status_code == 202
                wait_view(
                    runtime,
                    session_id,
                    lambda view, i=index, expected=answer: view["status"] == "idle"
                    and view["messagesTotal"] >= i * 2
                    and expected in _assistant_texts(view),
                )

            first_page = client.get(
                f"/api/sessions/{session_id}/messages",
                params={"limit": 2},
            )
            assert first_page.status_code == 200
            assert first_page.json()["cursorStale"] is False
            zero_cursor = client.get(
                f"/api/sessions/{session_id}/messages",
                params={"before": 0, "limit": 2},
            )
            assert zero_cursor.status_code == 200
            assert zero_cursor.json()["cursorStale"] is False

            records_before = _disk_records(data_dir, session_id)
            pre_anchors = [
                event["seq"]
                for event in records_before
                if event.get("type") in SURFACE_TYPES
                and event.get("surfaceOp") is not None
            ]
            assert len(pre_anchors) >= 6

            compacted = client.post(f"/api/sessions/{session_id}/compact")
            assert compacted.status_code == 200
            assert compacted.json() == {"compacted": True, "sessionId": session_id}

            records_after = _disk_records(data_dir, session_id)
            summary_records = [
                record
                for record in records_after
                if record.get("type") == "compaction/summary"
            ]
            assert len(summary_records) == 1
            shadowed_seqs = set(summary_records[0]["data"]["shadowedSeqs"])
            current_visible = {
                message["anchorSeq"]
                for message in client.get(f"/api/sessions/{session_id}").json()[
                    "messages"
                ]
            }
            candidates = [
                seq
                for seq in sorted(shadowed_seqs)
                if seq > 0 and seq not in current_visible
            ]
            assert len(candidates) >= 1
            stale_cursor = candidates[0]

            stale_response = client.get(
                f"/api/sessions/{session_id}/messages",
                params={"before": stale_cursor, "limit": 2},
            )
            assert stale_response.status_code == 200
            stale_body = stale_response.json()
            assert stale_body["cursorStale"] is True
            assert stale_body["messages"] == []
            assert stale_body["hasEarlierMessages"] is False
            assert stale_body["nextBefore"] is None

            valid_anchor = sorted(current_visible)[0]
            valid_response = client.get(
                f"/api/sessions/{session_id}/messages",
                params={"before": valid_anchor, "limit": 2},
            )
            assert valid_response.status_code == 200
            assert valid_response.json()["cursorStale"] is False

            zero_response = client.get(
                f"/api/sessions/{session_id}/messages",
                params={"before": 0, "limit": 2},
            )
            assert zero_response.status_code == 200
            assert zero_response.json()["cursorStale"] is False
            assert zero_response.json()["messages"] == []
            assert zero_response.json()["hasEarlierMessages"] is False
    finally:
        runtime.close()
