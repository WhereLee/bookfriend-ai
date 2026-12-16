from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest
from quota_helpers import (
    DEFAULT_SECRET,
    FakeQuotaClient,
    QuotaStubServer,
    make_runtime,
)
from v1_04_helpers import error_script, text_script

from bookfriend.harness.llm import (
    BlockStart,
    FinishChunk,
    Stop,
    TextDelta,
    TokenUsage,
    ToolCallDelta,
    ToolCalls,
    UsageChunk,
)
from bookfriend.quota import (
    QuotaClient,
    QuotaConfig,
    QuotaConflictError,
    QuotaContextError,
    QuotaNotFoundError,
    QuotaTurn,
    QuotaUnavailableError,
    Reservation,
    classify_turn,
    extract_turn_usage,
    resolve_model_info,
    source_request_id,
)


def slow_script(
    started: threading.Event,
    release: threading.Event,
    *,
    usage: TokenUsage | None = None,
):
    def script(options):
        started.set()
        release.wait(5.0)
        yield BlockStart(index=0, block_type="text")
        yield TextDelta(index=0, text="慢答")
        yield UsageChunk(usage or TokenUsage(input_tokens=4, output_tokens=2))
        yield FinishChunk(Stop())

    return script


def blocking_script(started: threading.Event):
    def script(options):
        started.set()
        while not options.cancel.cancelled:
            time.sleep(0.005)
        return
        yield

    return script


def partial_script(started: threading.Event):
    def script(options):
        yield BlockStart(index=0, block_type="text")
        yield TextDelta(index=0, text="半截")
        yield UsageChunk(
            TokenUsage(
                input_tokens=20,
                output_tokens=5,
                reasoning_tokens=1,
                cache_read_tokens=3,
            )
        )
        started.set()
        while not options.cancel.cancelled:
            time.sleep(0.005)

    return script


def tool_script_with_usage(
    call_id: str,
    name: str,
    arguments: str,
    *,
    input_tokens: int,
    output_tokens: int,
):
    return [
        BlockStart(index=0, block_type="tool-call"),
        ToolCallDelta(
            index=0, id=call_id, name=name, arguments_delta=arguments
        ),
        UsageChunk(
            TokenUsage(
                input_tokens=input_tokens, output_tokens=output_tokens
            )
        ),
        FinishChunk(ToolCalls()),
    ]


def wait_until(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition not met in time")


def test_normal_turn_reports_usage_once(tmp_path) -> None:
    quota = FakeQuotaClient()
    script = text_script(
        "答",
        usage=TokenUsage(
            input_tokens=12,
            output_tokens=7,
            reasoning_tokens=2,
            cache_read_tokens=5,
        ),
    )
    harness, _record, _adapter = make_runtime(tmp_path, [script], quota)
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(
            session_id, "问", client_message_id="msg-1", user_id=7
        )
        runtime._agent.when_idle()

        assert quota.named("reserve") == [
            {
                "user_id": 7,
                "session_id": session_id,
                "client_message_id": "msg-1",
                "job_type": "chat",
                "estimate_credits": 500,
            }
        ]
        usage = quota.named("usage")
        assert len(usage) == 1
        payload = usage[0]
        assert payload == {
            "user_id": 7,
            "reservation_no": "RSV-test-1",
            "outcome": "SUCCESS",
            "usage": {
                "prompt_tokens": 12,
                "completion_tokens": 7,
                "reasoning_tokens": 2,
                "cached_tokens": 5,
                "cache_miss_tokens": 12,
                "llm_calls": 1,
                "tool_calls": 0,
                "web_calls": 0,
            },
            "source_request_id": "turn-msg-1:usage",
            "job_type": "chat",
            "provider": "scripted",
            "model": "scripted-model",
            "source": "PYTHON",
        }
        assert quota.named("finalize") == []
        assert runtime._quota_turn is None

        runtime._on_status("idle")
        assert len(quota.named("usage")) == 1
    finally:
        harness.close()


def test_cancel_without_usage_finalizes_unused_and_is_idempotent(
    tmp_path,
) -> None:
    started = threading.Event()
    quota = FakeQuotaClient()
    harness, _record, _adapter = make_runtime(
        tmp_path, [blocking_script(started)], quota
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(
            session_id, "取消", client_message_id="msg-cancel", user_id=7
        )
        assert started.wait(3.0)
        assert harness.cancel(session_id) is True
        runtime._agent.when_idle()

        assert quota.named("usage") == []
        finalize = quota.named("finalize")
        assert finalize == [
            {
                "reservation_no": "RSV-test-1",
                "source": "PYTHON",
                "source_request_id": "turn-msg-cancel:finalize",
                "reason": "cancelled_without_usage",
            }
        ]
        assert runtime._quota_turn is None

        runtime._on_status("idle")
        harness.cancel(session_id)
        assert len(quota.named("finalize")) == 1
    finally:
        harness.close()


def test_cancel_after_partial_usage_reports_cancelled_usage(tmp_path) -> None:
    started = threading.Event()
    quota = FakeQuotaClient()
    harness, _record, _adapter = make_runtime(
        tmp_path, [partial_script(started)], quota
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(
            session_id, "半截", client_message_id="msg-partial", user_id=7
        )
        assert started.wait(3.0)
        assert harness.cancel(session_id) is True
        runtime._agent.when_idle()

        assert quota.named("finalize") == []
        usage = quota.named("usage")
        assert len(usage) == 1
        payload = usage[0]
        assert payload["outcome"] == "CANCELLED"
        assert payload["source_request_id"] == "turn-msg-partial:usage"
        assert payload["usage"]["prompt_tokens"] == 20
        assert payload["usage"]["completion_tokens"] == 5
        assert payload["usage"]["reasoning_tokens"] == 1
        assert payload["usage"]["cached_tokens"] == 3
        assert payload["usage"]["cache_miss_tokens"] == 20
        assert payload["usage"]["llm_calls"] == 1

        events = list(runtime.session.events)
        ends = [event for event in events if event.type == "turn/end"]
        assert ends[-1].data["reason"]["kind"] == "aborted"
    finally:
        harness.close()


def test_error_without_usage_finalizes_unused(tmp_path) -> None:
    quota = FakeQuotaClient()
    harness, _record, _adapter = make_runtime(
        tmp_path, [error_script()], quota
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(session_id, "失败", client_message_id="msg-err", user_id=7)
        runtime._agent.when_idle()

        assert quota.named("usage") == []
        assert quota.named("finalize") == [
            {
                "reservation_no": "RSV-test-1",
                "source": "PYTHON",
                "source_request_id": "turn-msg-err:finalize",
                "reason": "error_without_usage",
            }
        ]
    finally:
        harness.close()


def test_error_after_tool_step_reports_error_usage(tmp_path) -> None:
    quota = FakeQuotaClient()
    first = tool_script_with_usage(
        "call-1",
        "read_chapter",
        '{"chapter": 1}',
        input_tokens=10,
        output_tokens=3,
    )
    harness, _record, _adapter = make_runtime(
        tmp_path, [first, error_script()], quota
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(
            session_id, "读原文", client_message_id="msg-tool-err", user_id=7
        )
        runtime._agent.when_idle()

        assert quota.named("finalize") == []
        usage = quota.named("usage")
        assert len(usage) == 1
        payload = usage[0]
        assert payload["outcome"] == "ERROR"
        assert payload["usage"]["prompt_tokens"] == 10
        assert payload["usage"]["completion_tokens"] == 3
        assert payload["usage"]["llm_calls"] == 1
        assert payload["usage"]["tool_calls"] == 1
        assert payload["source_request_id"] == "turn-msg-tool-err:usage"
    finally:
        harness.close()


def test_long_turn_renews_then_reports_usage(tmp_path) -> None:
    started = threading.Event()
    release = threading.Event()
    quota = FakeQuotaClient(
        renew_interval_s=0.02, min_renew_interval_s=0.005
    )
    harness, _record, _adapter = make_runtime(
        tmp_path, [slow_script(started, release)], quota
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(
            session_id, "长任务", client_message_id="msg-long", user_id=7
        )
        assert started.wait(3.0)
        quota.wait_for(
            lambda calls: len([c for c in calls if c[0] == "renew"]) >= 2
        )
        turn = runtime._quota_turn
        assert turn is not None
        assert turn.renewal_count >= 2
        release.set()
        runtime._agent.when_idle()

        assert quota.named("usage")[0]["outcome"] == "SUCCESS"
        assert quota.named("finalize") == []
        assert turn._stop.is_set()
        count = len(quota.named("renew"))
        time.sleep(0.06)
        assert len(quota.named("renew")) == count
    finally:
        release.set()
        harness.close()


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (
            QuotaConflictError(
                "预留状态不可续期", status=409, code="STATE_CONFLICT"
            ),
            "conflict",
        ),
        (
            QuotaNotFoundError("预留不存在", status=404, code="NOT_FOUND"),
            "not_found",
        ),
    ],
)
def test_renewal_stops_on_terminal_errors(error, reason) -> None:
    quota = FakeQuotaClient(
        renew_interval_s=0.01,
        min_renew_interval_s=0.005,
        renew_errors=[error],
    )
    turn = QuotaTurn(
        quota,
        user_id=1,
        session_id="s-1",
        turn_number=1,
        client_message_id="msg-1",
        reservation=Reservation(
            reservation_no="RSV-1",
            reserved_credits=500,
            expires_at=time.time() + 30,
            raw={},
        ),
    )
    try:
        turn.start_renewals()
        wait_until(lambda: turn.renewal_stop_reason == reason)
        assert len(quota.named("renew")) == 1
        time.sleep(0.06)
        assert len(quota.named("renew")) == 1
    finally:
        turn.stop_renewals()


def test_renewal_conflict_still_reports_usage_on_finish(tmp_path) -> None:
    started = threading.Event()
    release = threading.Event()
    quota = FakeQuotaClient(
        renew_interval_s=0.01,
        min_renew_interval_s=0.005,
        renew_errors=[
            QuotaConflictError(
                "预留租约已达最大续期上限", status=409, code="STATE_CONFLICT"
            )
        ],
    )
    harness, _record, _adapter = make_runtime(
        tmp_path, [slow_script(started, release)], quota
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(
            session_id, "长任务", client_message_id="msg-max", user_id=7
        )
        assert started.wait(3.0)
        quota.wait_for(
            lambda calls: any(call[0] == "renew" for call in calls)
        )
        turn = runtime._quota_turn
        wait_until(lambda: turn.renewal_stop_reason == "conflict")
        release.set()
        runtime._agent.when_idle()

        assert quota.named("usage")[0]["outcome"] == "SUCCESS"
        assert quota.named("finalize") == []
    finally:
        release.set()
        harness.close()


def test_quota_turn_finish_is_idempotent() -> None:
    quota = FakeQuotaClient()
    turn = QuotaTurn(
        quota,
        user_id=1,
        session_id="s-1",
        turn_number=1,
        client_message_id="msg-1",
        reservation=Reservation(
            reservation_no="RSV-1",
            reserved_credits=500,
            expires_at=None,
            raw={},
        ),
    )
    events = [
        SimpleNamespace(
            type="turn/start", data={"turn": 1}
        ),
        SimpleNamespace(
            type="turn/end",
            data={"turn": 1, "reason": {"kind": "completed"}},
        ),
    ]
    first = turn.finish(events)
    second = turn.finish(events)
    assert first is second
    assert first.action == "usage"
    assert len(quota.named("usage")) == 1
    assert turn.usage_request_id == "turn-msg-1:usage"
    assert turn.finalize_request_id == "turn-msg-1:finalize"


def test_reserve_unavailable_fails_closed_by_default(tmp_path) -> None:
    quota = FakeQuotaClient(
        reserve_error=QuotaUnavailableError(
            "core down", status=503, code="UNAVAILABLE"
        )
    )
    script = text_script("还能回答")
    harness, _record, adapter = make_runtime(tmp_path, [script], quota)
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        with pytest.raises(QuotaUnavailableError):
            harness.submit(
                session_id, "问", client_message_id="msg-1", user_id=7
            )

        assert len(quota.named("reserve")) == 1
        assert quota.named("usage") == []
        assert quota.named("finalize") == []
        assert runtime._quota_turn is None
        assert adapter.calls == []
        assert not any(
            event.type == "turn/start" for event in runtime.session.events
        )
    finally:
        harness.close()


def test_reserve_unavailable_degrades_only_with_fail_open(tmp_path) -> None:
    quota = FakeQuotaClient(
        fail_open=True,
        reserve_error=QuotaUnavailableError(
            "core down", status=503, code="UNAVAILABLE"
        ),
    )
    script = text_script("还能回答")
    harness, _record, adapter = make_runtime(tmp_path, [script], quota)
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(session_id, "问", client_message_id="msg-1", user_id=7)
        runtime._agent.when_idle()

        assert len(quota.named("reserve")) == 1
        assert quota.named("usage") == []
        assert quota.named("finalize") == []
        assert runtime._quota_turn is None
        assert len(adapter.calls) == 1
    finally:
        harness.close()


def test_reserve_5xx_retries_then_fails_closed_over_http(tmp_path) -> None:
    with QuotaStubServer(
        responses=[(500, {"code": "INTERNAL"})] * 3
    ) as server:
        client = QuotaClient(
            QuotaConfig(
                enabled=True,
                base_url=server.base_url,
                secret=DEFAULT_SECRET,
                timeout_s=1.0,
                max_retries=2,
                retry_backoff_s=0.001,
                renew_interval_s=10.0,
            )
        )
        script = text_script("降级也能答")
        harness, _record, adapter = make_runtime(tmp_path, [script], client)
        try:
            session_id = harness.create_session("book-1")["id"]
            runtime = harness.open_runtime(session_id)
            with pytest.raises(QuotaUnavailableError):
                harness.submit(
                    session_id, "问", client_message_id="msg-1", user_id=7
                )

            assert len(server.requests_for("/internal/quota/reservations")) == 3
            assert server.requests_for("/internal/quota/usages") == []
            assert server.requests_for("/finalize-unused") == []
            assert adapter.calls == []
            assert runtime._quota_turn is None
            assert not any(
                event.type == "turn/start"
                for event in runtime.session.events
            )
        finally:
            harness.close()


def test_reserve_5xx_fail_open_when_configured_over_http(tmp_path) -> None:
    with QuotaStubServer(
        responses=[(500, {"code": "INTERNAL"})] * 3
    ) as server:
        client = QuotaClient(
            QuotaConfig(
                enabled=True,
                base_url=server.base_url,
                secret=DEFAULT_SECRET,
                timeout_s=1.0,
                max_retries=2,
                retry_backoff_s=0.001,
                renew_interval_s=10.0,
                fail_open=True,
            )
        )
        script = text_script("降级也能答")
        harness, _record, adapter = make_runtime(tmp_path, [script], client)
        try:
            session_id = harness.create_session("book-1")["id"]
            runtime = harness.open_runtime(session_id)
            harness.submit(
                session_id, "问", client_message_id="msg-1", user_id=7
            )
            runtime._agent.when_idle()

            assert len(server.requests_for("/internal/quota/reservations")) == 3
            assert server.requests_for("/internal/quota/usages") == []
            assert len(adapter.calls) == 1
            assert runtime._quota_turn is None
        finally:
            harness.close()


def test_missing_context_degrades_when_not_required(tmp_path, caplog) -> None:
    quota = FakeQuotaClient(require_context=False)
    harness, _record, adapter = make_runtime(
        tmp_path, [text_script("降级")], quota
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        with caplog.at_level("WARNING", logger="bookfriend.app.runtime"):
            harness.submit(
                session_id,
                "无上下文",
                client_message_id="msg-1",
                user_id=None,
                context_error="missing",
            )
            runtime._agent.when_idle()

        assert quota.calls == []
        assert len(adapter.calls) == 1
        assert any(
            "gateway context missing" in record.getMessage()
            for record in caplog.records
        )
    finally:
        harness.close()


def test_missing_context_rejected_when_required(tmp_path) -> None:
    quota = FakeQuotaClient(require_context=True)
    harness, _record, adapter = make_runtime(
        tmp_path, [text_script("不会执行")], quota
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        with pytest.raises(QuotaContextError):
            harness.submit(
                session_id,
                "无上下文",
                client_message_id="msg-1",
                user_id=None,
                context_error="bad_signature",
            )
        assert quota.calls == []
        assert adapter.calls == []
        events = list(runtime.session.events)
        assert not any(event.type == "turn/start" for event in events)
    finally:
        harness.close()


def test_completion_failure_is_logged_not_raised(tmp_path, caplog) -> None:
    quota = FakeQuotaClient(
        finalize_error=QuotaUnavailableError(
            "down", status=503, code="UNAVAILABLE"
        )
    )
    started = threading.Event()
    harness, _record, _adapter = make_runtime(
        tmp_path, [blocking_script(started)], quota
    )
    try:
        session_id = harness.create_session("book-1")["id"]
        runtime = harness.open_runtime(session_id)
        harness.submit(
            session_id, "取消", client_message_id="msg-cancel", user_id=7
        )
        assert started.wait(3.0)
        harness.cancel(session_id)
        with caplog.at_level("WARNING", logger="bookfriend.quota"):
            runtime._agent.when_idle()
        assert runtime._agent.status == "idle"
        assert len(quota.named("finalize")) == 1
        assert any(
            "quota completion failed" in record.getMessage()
            for record in caplog.records
        )
    finally:
        harness.close()


def test_extract_turn_usage_scopes_turn_and_adds_web_delta() -> None:
    events = [
        SimpleNamespace(
            type="assistant/message",
            data={
                "turn": 1,
                "usage": {
                    "inputTokens": 100,
                    "outputTokens": 20,
                    "reasoningTokens": 5,
                    "cacheReadTokens": 30,
                },
            },
        ),
        SimpleNamespace(type="tool/call", data={"turn": 1, "name": "stats"}),
        SimpleNamespace(
            type="assistant/message",
            data={"turn": 2, "usage": {"inputTokens": 999}},
        ),
        SimpleNamespace(type="tool/call", data={"turn": 2, "name": "stats"}),
    ]
    usage = extract_turn_usage(
        events,
        1,
        {
            "prompt_tokens": 7,
            "completion_tokens": 3,
            "reasoning_tokens": 1,
            "cached_tokens": 2,
            "llm_calls": 1,
            "web_calls": 2,
        },
    )
    assert usage.prompt_tokens == 107
    assert usage.completion_tokens == 23
    assert usage.reasoning_tokens == 6
    assert usage.cached_tokens == 32
    assert usage.cache_miss_tokens == 107
    assert usage.llm_calls == 2
    assert usage.tool_calls == 1
    assert usage.web_calls == 2
    assert usage.consumed is True
    assert extract_turn_usage([], 1).consumed is False


def test_classify_turn_maps_turn_end_kinds() -> None:
    def events(kind: str | None):
        if kind is None:
            return []
        return [
            SimpleNamespace(
                type="turn/end",
                data={"turn": 1, "reason": {"kind": kind}},
            )
        ]

    assert classify_turn(events("completed"), 1).outcome == "SUCCESS"
    assert classify_turn(events("max-tokens"), 1).outcome == "SUCCESS"
    aborted = classify_turn(events("aborted"), 1)
    assert aborted.outcome == "CANCELLED"
    assert aborted.zero_reason == "cancelled_without_usage"
    assert classify_turn(events("error"), 1).outcome == "ERROR"
    assert classify_turn(events("error"), 1).zero_reason == "error_without_usage"
    blocked = classify_turn(events("blocked"), 1)
    assert blocked.outcome == "CANCELLED"
    assert blocked.zero_reason == "blocked_without_usage"
    fallback = classify_turn(
        [],
        1,
        fallback_outcome="CANCELLED",
        fallback_reason="submit_failed_without_usage",
    )
    assert fallback.outcome == "CANCELLED"
    assert fallback.zero_reason == "submit_failed_without_usage"


def test_resolve_model_info_strips_chat_route_suffix() -> None:
    events = [
        SimpleNamespace(
            type="assistant/message",
            data={
                "turn": 1,
                "message": {
                    "source": {
                        "provider": "deepseek-chat",
                        "model": "deepseek-flash",
                    }
                },
            },
        )
    ]
    assert resolve_model_info(events, 1, "mimo", "mimo-v2.6-flash") == (
        "deepseek",
        "deepseek-flash",
    )
    assert resolve_model_info([], 1, "mimo-chat", "mimo-v2.6-flash") == (
        "mimo",
        "mimo-v2.6-flash",
    )


def test_source_request_id_is_stable_and_bounded() -> None:
    assert source_request_id("msg-1", "usage") == "turn-msg-1:usage"
    long_key = "x" * 200
    first = source_request_id(long_key, "finalize")
    second = source_request_id(long_key, "finalize")
    assert first == second
    assert first.startswith("turn-")
    assert first.endswith(":finalize")
    assert len(first) <= 128


def test_turn_lifecycle_over_http_with_hmac(tmp_path) -> None:
    started = threading.Event()
    release = threading.Event()
    with QuotaStubServer() as server:
        client = QuotaClient(
            QuotaConfig(
                enabled=True,
                base_url=server.base_url,
                secret=DEFAULT_SECRET,
                timeout_s=1.0,
                max_retries=2,
                retry_backoff_s=0.001,
                renew_interval_s=0.02,
                min_renew_interval_s=0.005,
            )
        )
        harness, _record, _adapter = make_runtime(
            tmp_path, [slow_script(started, release)], client
        )
        try:
            session_id = harness.create_session("book-1")["id"]
            runtime = harness.open_runtime(session_id)
            harness.submit(
                session_id, "长任务", client_message_id="msg-e2e", user_id=9
            )
            assert started.wait(3.0)
            server.wait_for(lambda item: item.path.endswith("/renew"))
            release.set()
            runtime._agent.when_idle()

            reservation = server.requests_for(
                "/internal/quota/reservations"
            )[0]
            assert reservation.signature_ok is True
            assert reservation.json == {
                "user_id": 9,
                "session_id": session_id,
                "client_message_id": "msg-e2e",
                "job_type": "chat",
                "estimate_credits": 500,
            }
            renew = server.requests_for("/renew")[0]
            assert renew.signature_ok is True
            assert renew.path == (
                "/internal/quota/reservations/RSV-stub-1/renew"
            )
            assert renew.json == {}
            usage = server.requests_for("/internal/quota/usages")[0]
            assert usage.signature_ok is True
            assert usage.json["user_id"] == 9
            assert usage.json["reservation_no"] == "RSV-stub-1"
            assert usage.json["outcome"] == "SUCCESS"
            assert usage.json["source"] == "PYTHON"
            assert usage.json["source_request_id"] == "turn-msg-e2e:usage"
            assert usage.json["prompt_tokens"] == 4
            assert usage.json["completion_tokens"] == 2
            assert "occurred_at" not in usage.json
            assert server.requests_for("/finalize-unused") == []
        finally:
            release.set()
            harness.close()


def test_cancel_zero_usage_over_http_with_hmac(tmp_path) -> None:
    started = threading.Event()
    with QuotaStubServer() as server:
        client = QuotaClient(
            QuotaConfig(
                enabled=True,
                base_url=server.base_url,
                secret=DEFAULT_SECRET,
                timeout_s=1.0,
                max_retries=2,
                retry_backoff_s=0.001,
                renew_interval_s=10.0,
            )
        )
        harness, _record, _adapter = make_runtime(
            tmp_path, [blocking_script(started)], client
        )
        try:
            session_id = harness.create_session("book-1")["id"]
            runtime = harness.open_runtime(session_id)
            harness.submit(
                session_id,
                "取消",
                client_message_id="msg-cancel-e2e",
                user_id=9,
            )
            assert started.wait(3.0)
            assert harness.cancel(session_id) is True
            runtime._agent.when_idle()

            assert server.requests_for("/internal/quota/usages") == []
            finalize = server.requests_for("/finalize-unused")[0]
            assert finalize.signature_ok is True
            assert finalize.path == (
                "/internal/quota/reservations/RSV-stub-1/finalize-unused"
            )
            assert finalize.json == {
                "source": "PYTHON",
                "source_request_id": "turn-msg-cancel-e2e:finalize",
                "reason": "cancelled_without_usage",
            }
        finally:
            harness.close()
