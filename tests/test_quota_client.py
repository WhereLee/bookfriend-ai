from __future__ import annotations

import time
import urllib.error

import pytest
from quota_helpers import DEFAULT_SECRET, QuotaStubServer

from bookfriend.quota import (
    QuotaClient,
    QuotaConfig,
    QuotaConflictError,
    QuotaInsufficientCreditsError,
    QuotaNotFoundError,
    QuotaProtocolError,
    QuotaUnauthorizedError,
    QuotaUnavailableError,
    QuotaValidationError,
    parse_expires_at,
    reset_warnings,
)
from bookfriend.quota.client import _reservation_path


@pytest.fixture(autouse=True)
def _clean_warnings() -> None:
    reset_warnings()


def make_client(
    server: QuotaStubServer,
    *,
    max_retries: int = 2,
    backoff: float = 0.0,
) -> QuotaClient:
    return QuotaClient(
        QuotaConfig(
            enabled=True,
            base_url=server.base_url + "/",
            secret=DEFAULT_SECRET,
            timeout_s=2.0,
            max_retries=max_retries,
            retry_backoff_s=backoff,
        )
    )


def test_from_env_disabled_by_default_quietly(monkeypatch) -> None:
    for name in (
        "BOOKFRIEND_QUOTA_ENABLED",
        "BOOKFRIEND_CORE_BASE_URL",
        "BOOKFRIEND_INTERNAL_AUTH_SECRET",
    ):
        monkeypatch.delenv(name, raising=False)
    reset_warnings()
    assert QuotaClient.from_env() is None
    config = QuotaConfig.from_env()
    assert config.enabled is False
    assert config.configured is False
    assert config.active is False
    assert config.require_context is True
    assert config.fail_open is False


def test_from_env_warns_once_when_enabled_without_config(
    monkeypatch, caplog
) -> None:
    monkeypatch.setenv("BOOKFRIEND_QUOTA_ENABLED", "on")
    monkeypatch.delenv("BOOKFRIEND_CORE_BASE_URL", raising=False)
    monkeypatch.delenv("BOOKFRIEND_INTERNAL_AUTH_SECRET", raising=False)
    reset_warnings()
    with caplog.at_level("WARNING", logger="bookfriend.quota"):
        assert QuotaClient.from_env() is None
        assert QuotaClient.from_env() is None
    warnings = [
        record
        for record in caplog.records
        if "quota integration stays disabled" in record.getMessage()
    ]
    assert len(warnings) == 1


def test_from_env_reads_settings_and_clamps_values(monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_QUOTA_ENABLED", "on")
    monkeypatch.setenv("BOOKFRIEND_CORE_BASE_URL", "http://core:8081/")
    monkeypatch.setenv("BOOKFRIEND_INTERNAL_AUTH_SECRET", "shared-secret")
    monkeypatch.setenv("BOOKFRIEND_QUOTA_TIMEOUT_S", "1.5")
    monkeypatch.setenv("BOOKFRIEND_QUOTA_MAX_RETRIES", "9")
    monkeypatch.setenv("BOOKFRIEND_QUOTA_ESTIMATE_CREDITS", "700")
    monkeypatch.setenv("BOOKFRIEND_QUOTA_RENEW_INTERVAL_S", "120")
    monkeypatch.setenv("BOOKFRIEND_QUOTA_REQUIRE_CONTEXT", "true")
    config = QuotaConfig.from_env()
    assert config.active is True
    assert config.base_url == "http://core:8081"
    assert config.secret == "shared-secret"
    assert config.timeout_s == 1.5
    assert config.max_retries == 2
    assert config.estimate_credits == 700
    assert config.renew_interval_s == 120.0
    assert config.require_context is True
    client = QuotaClient.from_env()
    assert client is not None
    assert client.config.secret == "shared-secret"


def test_require_context_defaults_on_and_can_be_disabled(
    monkeypatch,
) -> None:
    monkeypatch.setenv("BOOKFRIEND_QUOTA_ENABLED", "on")
    monkeypatch.setenv("BOOKFRIEND_CORE_BASE_URL", "http://core:8081")
    monkeypatch.setenv("BOOKFRIEND_INTERNAL_AUTH_SECRET", "shared-secret")
    monkeypatch.delenv("BOOKFRIEND_QUOTA_REQUIRE_CONTEXT", raising=False)
    assert QuotaConfig.from_env().require_context is True

    monkeypatch.setenv("BOOKFRIEND_QUOTA_REQUIRE_CONTEXT", "off")
    assert QuotaConfig.from_env().require_context is False


def test_fail_open_defaults_off_and_can_be_enabled(monkeypatch) -> None:
    monkeypatch.setenv("BOOKFRIEND_QUOTA_ENABLED", "on")
    monkeypatch.setenv("BOOKFRIEND_CORE_BASE_URL", "http://core:8081")
    monkeypatch.setenv("BOOKFRIEND_INTERNAL_AUTH_SECRET", "shared-secret")
    monkeypatch.delenv("BOOKFRIEND_QUOTA_FAIL_OPEN", raising=False)
    assert QuotaConfig.from_env().fail_open is False

    monkeypatch.setenv("BOOKFRIEND_QUOTA_FAIL_OPEN", "on")
    assert QuotaConfig.from_env().fail_open is True


def test_reserve_signature_and_payload_match_contract() -> None:
    with QuotaStubServer() as server:
        client = make_client(server)
        reservation = client.reserve(
            user_id=7,
            session_id="sess-1",
            client_message_id="msg-1",
        )
        request = server.requests_for("/internal/quota/reservations")[0]
        assert request.method == "POST"
        assert request.path == "/internal/quota/reservations"
        assert request.signature_ok is True
        assert request.headers["content-type"] == "application/json"
        assert len(request.nonce) >= 16
        assert abs(int(time.time()) - int(request.timestamp)) <= 300
        assert request.json == {
            "user_id": 7,
            "session_id": "sess-1",
            "client_message_id": "msg-1",
            "job_type": "chat",
            "estimate_credits": 500,
        }
        assert reservation.reservation_no == "RSV-stub-1"
        assert reservation.reserved_credits == 500
        assert reservation.expires_at is not None
        assert reservation.expires_at > time.time()

        second = client.reserve(
            user_id=7,
            session_id="sess-1",
            client_message_id="msg-2",
        )
        assert second.reservation_no == "RSV-stub-1"
        requests = server.requests_for("/internal/quota/reservations")
        assert requests[0].nonce != requests[1].nonce


def test_reserve_maps_http_errors_without_retry() -> None:
    cases = [
        (402, "INSUFFICIENT_CREDITS", QuotaInsufficientCreditsError),
        (409, "STATE_CONFLICT", QuotaConflictError),
        (422, "VALIDATION_FAILED", QuotaValidationError),
        (404, "NOT_FOUND", QuotaNotFoundError),
        (401, "UNAUTHORIZED", QuotaUnauthorizedError),
    ]
    for status, code, error_type in cases:
        with QuotaStubServer(
            responses=[(status, {"code": code, "message": "upstream message"})]
        ) as server:
            client = make_client(server)
            with pytest.raises(error_type) as caught:
                client.reserve(
                    user_id=1,
                    session_id="s",
                    client_message_id="m",
                )
            assert caught.value.status == status
            assert caught.value.code == code
            assert len(server.requests) == 1


def test_reserve_retries_5xx_then_succeeds() -> None:
    success = (
        200,
        {
            "reservation_no": "RSV-after-retry",
            "reserved_credits": 500,
            "expires_at": "2026-12-17T03:00:00",
        },
    )
    with QuotaStubServer(
        responses=[(500, {"code": "INTERNAL"}), (503, "bad gateway"), success]
    ) as server:
        client = make_client(server, backoff=0.001)
        reservation = client.reserve(
            user_id=1, session_id="s", client_message_id="m"
        )
        assert reservation.reservation_no == "RSV-after-retry"
        requests = server.requests_for("/internal/quota/reservations")
        assert len(requests) == 3
        assert all(item.signature_ok for item in requests)
        assert requests[0].body == requests[1].body == requests[2].body
        assert len({item.nonce for item in requests}) == 3


def test_reserve_5xx_exhausts_retries() -> None:
    with QuotaStubServer(
        responses=[(500, {"code": "INTERNAL"})] * 3
    ) as server:
        client = make_client(server, backoff=0.001)
        with pytest.raises(QuotaUnavailableError) as caught:
            client.reserve(user_id=1, session_id="s", client_message_id="m")
        assert caught.value.status == 500
        assert len(server.requests) == 3


def test_network_failure_retries_with_backoff(monkeypatch) -> None:
    config = QuotaConfig(
        enabled=True,
        base_url="http://127.0.0.1:1",
        secret=DEFAULT_SECRET,
        timeout_s=0.2,
        max_retries=2,
        retry_backoff_s=0.01,
    )
    client = QuotaClient(config)
    attempts: list[int] = []
    sleeps: list[float] = []

    class FailingOpener:
        def open(self, request, timeout=None):
            attempts.append(1)
            raise urllib.error.URLError("connection refused")

    client._opener = FailingOpener()
    client._sleep = sleeps.append
    with pytest.raises(QuotaUnavailableError) as caught:
        client.reserve(user_id=1, session_id="s", client_message_id="m")
    assert caught.value.code == "NETWORK_ERROR"
    assert len(attempts) == 3
    assert sleeps == [0.01, 0.02]


def test_renew_path_body_and_terminal_errors() -> None:
    with QuotaStubServer() as server:
        client = make_client(server)
        renewal = client.renew("RSV-9")
        request = server.requests_for("/renew")[0]
        assert request.path == "/internal/quota/reservations/RSV-9/renew"
        assert request.json == {}
        assert request.signature_ok is True
        assert renewal.reservation_no == "RSV-stub-1"
        assert renewal.status == "RESERVED"
        assert renewal.expires_at is not None

    for status, code, error_type in (
        (409, "STATE_CONFLICT", QuotaConflictError),
        (404, "NOT_FOUND", QuotaNotFoundError),
    ):
        with QuotaStubServer(
            responses=[(status, {"code": code, "message": "stop"})]
        ) as server:
            client = make_client(server)
            with pytest.raises(error_type):
                client.renew("RSV-9")
            assert len(server.requests) == 1


def test_finalize_unused_payload_and_idempotent_response() -> None:
    response = {
        "reservation_no": "RSV-9",
        "status": "SETTLED",
        "outcome": "CANCELLED",
        "actual_credits": 0,
        "unbilled_credits": 0,
        "charged": False,
        "idempotent": True,
    }
    with QuotaStubServer(responses=[(200, response)]) as server:
        client = make_client(server)
        result = client.finalize_unused(
            "RSV-9",
            source_request_id="turn-msg-1:finalize",
            reason="cancelled_without_usage",
        )
        request = server.requests_for("/finalize-unused")[0]
        assert (
            request.path
            == "/internal/quota/reservations/RSV-9/finalize-unused"
        )
        assert request.signature_ok is True
        assert request.json == {
            "source": "PYTHON",
            "source_request_id": "turn-msg-1:finalize",
            "reason": "cancelled_without_usage",
        }
        assert result["idempotent"] is True
        assert result["status"] == "SETTLED"


def test_finalize_retry_keeps_body_and_409_is_not_retried() -> None:
    with QuotaStubServer(
        responses=[
            (500, {"code": "INTERNAL"}),
            (
                200,
                {
                    "reservation_no": "RSV-9",
                    "status": "RELEASED",
                    "outcome": "CANCELLED",
                    "idempotent": False,
                },
            ),
        ]
    ) as server:
        client = make_client(server, backoff=0.001)
        client.finalize_unused(
            "RSV-9",
            source_request_id="turn-msg-2:finalize",
            reason="cancelled_without_usage",
        )
        requests = server.requests_for("/finalize-unused")
        assert len(requests) == 2
        assert requests[0].body == requests[1].body
        assert requests[0].json["source_request_id"] == (
            requests[1].json["source_request_id"]
        )

    with QuotaStubServer(
        responses=[(409, {"code": "STATE_CONFLICT", "message": "nonzero"})]
    ) as server:
        client = make_client(server)
        with pytest.raises(QuotaConflictError):
            client.finalize_unused(
                "RSV-9",
                source_request_id="turn-msg-2:finalize",
            )
        assert len(server.requests) == 1


def test_report_usage_fields_and_retry_stability() -> None:
    with QuotaStubServer(
        responses=[
            (502, {"code": "BAD_GATEWAY"}),
            (
                200,
                {
                    "reservation_no": "RSV-9",
                    "status": "SETTLED",
                    "actual_credits": 4,
                    "unbilled_credits": 0,
                    "charged": True,
                },
            ),
        ]
    ) as server:
        client = make_client(server, backoff=0.001)
        result = client.report_usage(
            user_id=3,
            reservation_no="RSV-9",
            outcome="success",
            usage={
                "prompt_tokens": 2000,
                "completion_tokens": 1000,
                "reasoning_tokens": 0,
                "cached_tokens": 0,
                "cache_miss_tokens": 2000,
                "llm_calls": 1,
                "tool_calls": 0,
                "web_calls": 0,
            },
            source_request_id="turn-msg-1:usage",
            provider="mimo",
            model="mimo-v2.6-flash",
        )
        requests = server.requests_for("/internal/quota/usages")
        assert len(requests) == 2
        assert requests[0].body == requests[1].body
        assert requests[0].json == {
            "user_id": 3,
            "reservation_no": "RSV-9",
            "outcome": "SUCCESS",
            "prompt_tokens": 2000,
            "completion_tokens": 1000,
            "reasoning_tokens": 0,
            "cached_tokens": 0,
            "cache_miss_tokens": 2000,
            "llm_calls": 1,
            "tool_calls": 0,
            "web_calls": 0,
            "job_type": "chat",
            "source": "PYTHON",
            "source_request_id": "turn-msg-1:usage",
            "provider": "mimo",
            "model": "mimo-v2.6-flash",
        }
        assert "occurred_at" not in requests[0].json
        assert result["actual_credits"] == 4

        minimal = client.report_usage(
            user_id=3,
            reservation_no="RSV-9",
            outcome="CANCELLED",
            usage={"prompt_tokens": 10, "completion_tokens": 2},
            source_request_id="turn-msg-2:usage",
        )
        assert minimal["status"] == "SETTLED"
        requests = server.requests_for("/internal/quota/usages")
        assert "provider" not in requests[-1].json
        assert "model" not in requests[-1].json
        assert requests[-1].json["cache_miss_tokens"] == 10
        assert requests[-1].json["source_request_id"] == "turn-msg-2:usage"


def test_report_usage_4xx_is_not_retried() -> None:
    with QuotaStubServer(
        responses=[(409, {"code": "STATE_CONFLICT"})]
    ) as server:
        client = make_client(server)
        with pytest.raises(QuotaConflictError):
            client.report_usage(
                user_id=1,
                reservation_no="RSV-1",
                outcome="SUCCESS",
                usage={},
                source_request_id="turn-x:usage",
            )
        assert len(server.requests) == 1


def test_protocol_error_on_invalid_success_body() -> None:
    with QuotaStubServer(responses=[(200, "<html>not-json</html>")]) as server:
        client = make_client(server)
        with pytest.raises(QuotaProtocolError):
            client.reserve(user_id=1, session_id="s", client_message_id="m")


def test_parse_expires_at_formats() -> None:
    assert parse_expires_at(None) is None
    assert parse_expires_at("2026-12-17T03:00:00") is not None
    assert parse_expires_at("2026-12-17T03:00:00+08:00") is not None
    assert parse_expires_at([2026, 12, 17, 3, 0, 0]) is not None
    assert parse_expires_at(1765930800000) == 1765930800.0
    assert parse_expires_at("not-a-date") is None


def test_reservation_path_quotes_segments() -> None:
    assert _reservation_path("RSV-1", "renew") == (
        "/internal/quota/reservations/RSV-1/renew"
    )
    assert _reservation_path("a/b", "") == "/internal/quota/reservations/a%2Fb"
