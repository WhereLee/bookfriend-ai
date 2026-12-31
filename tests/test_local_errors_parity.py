from __future__ import annotations

import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bookfriend.harness.agent import AgentCancelCause, AgentOptions
from bookfriend.harness.agent.errors import (
    AgentBusyError,
    AgentCancelled,
    AgentDisposed,
    AgentError,
    AgentStepRecoveryError,
    CompactionEngineMissingError,
)
from bookfriend.harness.compaction import CompactionError, ManualCompactionError
from bookfriend.harness.llm.errors import LlmError
from bookfriend.local.config import LocalSettings
from bookfriend.local.errors import (
    ERROR_CATALOG,
    CompactionFailureError,
    LocalError,
    SessionBusyError,
    compaction_error,
    compaction_error_code,
    error_spec,
    http_error_envelope,
    job_error_code,
    sse_error_payload,
)
from bookfriend.local.runtime import LocalRuntime, _error_payload
from bookfriend.local.server import create_app

from support.local import assistant_texts, make_runtime, model_endpoint, new_runtime, wait_view
from support.scripted import ScriptedAdapter, error_script, make_loop, make_session, text_script

EXPECTED_CATALOG = {
    "MODEL_NOT_CONFIGURED": (503, False), "MODEL_UNAVAILABLE": (503, True), "AGENT_BUSY": (409, True),
    "PENDING_INPUTS": (409, False), "COMPACTION_DISABLED": (409, False), "COMPACTION_FAILED": (502, False),
    "COMPACTION_SUMMARY_FAILED": (502, True), "COMPACTION_CANCELLED": (409, True), "COMPACTION_CHANGED": (409, True),
    "COMPACTION_COMMIT": (409, True), "COMPACTION_PERSISTENCE_FAILED": (503, True), "INVALID_REQUEST": (400, False),
    "APPROVAL_NOT_PENDING": (409, False), "SUBAGENT_SESSION_READ_ONLY": (409, False), "SUBAGENT_NOT_FOUND": (404, False),
    "JOBS_DISABLED": (409, False), "JOB_NOT_FOUND": (404, False), "JOB_FOREIGN_SESSION": (403, False),
    "INVALID_ARGS": (400, False), "JOB_DISPOSED": (409, False), "JOB_OWNER_NOT_LIVE": (409, False),
    "JOB_OWNER_REGISTRY_UNAVAILABLE": (409, False), "JOB_CONTROLLER_UNAVAILABLE": (409, False), "JOB_LIMIT_REACHED": (409, False),
    "JOB_ERROR": (409, False), "SESSION_NOT_FOUND": (404, False), "INVALID_SESSION": (400, False),
    "BOOK_NOT_FOUND": (404, False), "NOT_FOUND": (404, False), "METHOD_NOT_ALLOWED": (405, False),
    "SESSION_BUSY": (409, True), "SESSION_CORRUPT": (422, False), "SESSION_VERSION_UNSUPPORTED": (422, False),
    "HOST_NOT_ALLOWED": (421, False), "CROSS_SITE_BLOCKED": (403, False), "ORIGIN_NOT_ALLOWED": (403, False),
    "REQUEST_TOO_LARGE": (413, False), "SSE_OVERFLOW": (503, True), "MODEL_SELECTION_PERSIST_FAILED": (500, True),
    "STATE_READ_FAILED": (500, True), "SESSION_DELETE_FAILED": (500, True),
    "MEMORY_UNAVAILABLE": (503, True), "MEMORY_PAGE_NOT_FOUND": (404, False),
    "MEMORY_CONFLICT": (409, True), "MEMORY_INVALID_INPUT": (400, False),
    "MEMORY_CONFIG_INVALID": (500, False),
    "CLOUD_NOT_CONFIGURED": (409, False), "CLOUD_UNREACHABLE": (503, True),
    "CLOUD_AUTH_FAILED": (401, False), "CLOUD_DEVICE_PENDING": (409, True),
    "CLOUD_DEVICE_EXPIRED": (410, False), "CLOUD_CONNECT_FAILED": (502, True),
    "UNKNOWN": (500, False), "AGENT_ERROR": (500, False),
}


def _http_compact(tmp: Path, error_factory) -> dict:
    runtime = new_runtime(tmp, compact_enabled=True)
    try:
        session_id = runtime.create_session()["id"]
        state = runtime._states[session_id]
        assert state.agent is not None
        state.agent.compact_now = lambda: (_ for _ in ()).throw(error_factory())
        with TestClient(create_app(runtime), base_url="http://127.0.0.1:8000") as client:
            response = client.post(f"/api/sessions/{session_id}/compact")
            body = response.json()
            error = body.get("error", {})
            return {
                "status": response.status_code, "body_keys": sorted(body),
                "error_keys": sorted(error), "code": error.get("code"),
                "message": error.get("message"), "detail": body.get("detail"),
                "retryable": error.get("retryable"),
                "content_type": response.headers.get("content-type", ""),
            }
    finally:
        runtime.close()


def _listener_payload(tmp: Path, error, kind: str = "error") -> dict:
    runtime = new_runtime(tmp)
    session_id = runtime.create_session()["id"]
    queue, unsubscribe = runtime.subscribe(session_id)
    try:
        (runtime._on_warning if kind == "warning" else runtime._on_error)(session_id, error)
        return queue.get_nowait()
    finally:
        unsubscribe()
        runtime.close()


def _assistant_has(view: dict, needle: str) -> bool:
    return any(needle in text for text in assistant_texts(view))


def test_error_catalog_is_single_source_with_canonical_envelopes() -> None:
    actual = {code: (spec.http_status, spec.retryable) for code, spec in ERROR_CATALOG.items()}
    assert actual == EXPECTED_CATALOG
    assert error_spec("COMPACTION_COMMIT") == ERROR_CATALOG["COMPACTION_COMMIT"]
    assert http_error_envelope("REQUEST_TOO_LARGE", "too big") == {
        "detail": "too big",
        "error": {"code": "REQUEST_TOO_LARGE", "message": "too big", "retryable": False},
    }
    assert sse_error_payload("sid", "SSE_OVERFLOW", "overflow") == {
        "type": "error", "sessionId": "sid", "code": "SSE_OVERFLOW",
        "message": "overflow", "retryable": True, "severity": "error",
    }
    assert job_error_code("JOB_NOT_FOUND") == "JOB_NOT_FOUND"
    assert job_error_code("JOB_NEW_FUTURE_CODE") == "JOB_ERROR"
    assert {reason: compaction_error_code(reason) for reason in (
        "busy", "cancelled", "changed", "commit", "persistence", "summary",
    )} == {
        "busy": "AGENT_BUSY", "cancelled": "COMPACTION_CANCELLED",
        "changed": "COMPACTION_CHANGED", "commit": "COMPACTION_COMMIT",
        "persistence": "COMPACTION_PERSISTENCE_FAILED", "summary": "COMPACTION_SUMMARY_FAILED",
    }
    assert compaction_error_code("unknown") == "COMPACTION_SUMMARY_FAILED"
    busy = compaction_error("busy", "busy")
    assert isinstance(busy, SessionBusyError) and busy.code == "AGENT_BUSY"
    failed = compaction_error("changed", "changed")
    assert isinstance(failed, CompactionFailureError) and failed.code == "COMPACTION_CHANGED"


def test_http_and_sse_agree_for_every_manual_compaction_reason(tmp_path: Path) -> None:
    cases = [
        ("commit", 409, "COMPACTION_COMMIT", True),
        ("changed", 409, "COMPACTION_CHANGED", True),
        ("summary", 502, "COMPACTION_SUMMARY_FAILED", True),
        ("cancelled", 409, "COMPACTION_CANCELLED", True),
        ("persistence", 503, "COMPACTION_PERSISTENCE_FAILED", True),
        ("busy", 409, "AGENT_BUSY", True),
        ("unknown", 502, "COMPACTION_SUMMARY_FAILED", True),
    ]
    for reason, status, code, retryable in cases:
        http = _http_compact(
            tmp_path / f"http-{reason}",
            lambda reason=reason: ManualCompactionError(f"{reason} boom", code=reason),
        )
        assert (http["status"], http["code"], http["retryable"]) == (status, code, retryable)
        assert http["message"] == http["detail"] == f"{reason} boom"
        assert http["body_keys"] == ["detail", "error"]
        assert http["error_keys"] == ["code", "message", "retryable"]
        assert "application/json" in http["content_type"]
        for kind in ("error", "warning"):
            payload = _listener_payload(
                tmp_path / f"sse-{kind}-{reason}",
                ManualCompactionError(f"{reason} boom", code=reason),
                kind,
            )
            assert payload["code"] == code and payload["retryable"] is retryable
            assert payload["message"] == f"{reason} boom" and payload["sessionId"]
            assert payload["type"] == kind == payload["severity"]
            assert "seq" not in payload or isinstance(payload["seq"], int)


def test_warning_mapping_never_forces_retryable_and_real_pre_step_warns(
    tmp_path: Path,
) -> None:
    warning_cases = [
        (RuntimeError("plain failure"), "AGENT_ERROR", False, "plain failure"),
        (LlmError.create("auth down", "AUTH"), "AUTH", False, "auth down"),
        (LlmError.create("server down", "SERVER"), "SERVER", True, "server down"),
        (CompactionError("summary down", code="summary"), "COMPACTION_SUMMARY_FAILED", True, "summary down"),
        (LocalError("pending", code="PENDING_INPUTS"), "PENDING_INPUTS", False, "pending"),
        (SessionBusyError("busy"), "AGENT_BUSY", True, "busy"),
        (None, "UNKNOWN", False, "unknown error"),
    ]
    for index, (error, code, retryable, message) in enumerate(warning_cases):
        payload = _listener_payload(tmp_path / f"warn-{index}", error, "warning")
        assert payload["type"] == payload["severity"] == "warning"
        assert (payload["code"], payload["retryable"], payload["message"]) == (code, retryable, message)
        assert set(payload) - {"seq"} == {
            "type", "sessionId", "code", "message", "retryable", "severity",
        }
    runtime, _adapter = make_runtime(
        tmp_path / "real-warning",
        [
            text_script("first answer " + "x" * 2000),
            text_script("second answer " + "y" * 2000),
            error_script("SERVER", "summary down"),
            text_script("third answer"),
        ],
        compact_enabled=True,
        compact_retain_ratio=0.16,
        compact_summary_max_tokens=None,
        compact_pin_user_brief=True,
        compact_retries=0,
        primary=model_endpoint(context_window=4000, max_output_tokens=1024),
    )
    try:
        session_id = runtime.create_session()["id"]
        queue, unsubscribe = runtime.subscribe(session_id)

        def send(text: str, needle: str) -> dict:
            runtime.submit(session_id, text)
            return wait_view(
                runtime, session_id,
                lambda item: item["status"] == "idle" and _assistant_has(item, needle),
            )

        send("first question", "first answer")
        send("second question", "second answer")
        view = send("third question " + "z" * 10_000, "third answer")
        frames = []
        while True:
            try:
                frames.append(queue.get_nowait())
            except Exception:
                break
        unsubscribe()
        warnings = [item for item in frames if item.get("type") == "warning"]
        errors = [item for item in frames if item.get("type") == "error"]
        assert warnings and warnings[0]["code"] == "COMPACTION_SUMMARY_FAILED"
        assert warnings[0]["retryable"] is True and warnings[0]["severity"] == "warning"
        assert warnings[0]["sessionId"] == session_id and errors == []
        assert view["title"] == "first question"
    finally:
        runtime.close()


def test_agent_error_codes_are_class_based_not_message_based(tmp_path: Path) -> None:
    cases = [
        ("busy", lambda: AgentBusyError("agent x already has active work"), 409, "AGENT_BUSY", True),
        ("missing-engine", lambda: CompactionEngineMissingError("agent x has no compaction engine"), 409, "COMPACTION_DISABLED", False),
        ("plain-active-work", lambda: AgentError("agent x already has active work"), 502, "COMPACTION_FAILED", False),
        ("plain-no-engine", lambda: AgentError("agent x has no compaction engine"), 502, "COMPACTION_FAILED", False),
        ("cancelled", lambda: AgentCancelled(AgentCancelCause("user")), 502, "COMPACTION_FAILED", False),
        ("disposed", lambda: AgentDisposed("disposed"), 502, "COMPACTION_FAILED", False),
        ("step-recovery", lambda: AgentStepRecoveryError(RuntimeError("step"), RuntimeError("recover")), 502, "COMPACTION_FAILED", False),
    ]
    for label, factory, status, code, retryable in cases:
        http = _http_compact(tmp_path / f"agent-{label}", factory)
        assert (http["status"], http["code"], http["retryable"]) == (status, code, retryable), label
        assert http["message"] == str(factory()), label
        assert http["body_keys"] == ["detail", "error"]
        assert http["error_keys"] == ["code", "message", "retryable"]
    loop = make_loop(ScriptedAdapter([]))
    agent = loop.create(make_session(), AgentOptions("p", "m")).agent
    with pytest.raises(CompactionEngineMissingError) as missing:
        agent.compact_now()
    assert missing.value.code == "COMPACTION_ENGINE_MISSING"
    assert "has no compaction engine" in str(missing.value)
    entered, release = threading.Event(), threading.Event()

    def job(_token: object) -> None:
        entered.set()
        release.wait(2.0)

    worker = threading.Thread(target=lambda: agent.run_maintenance(job), daemon=True)
    worker.start()
    try:
        assert entered.wait(2.0)
        with pytest.raises(AgentBusyError) as busy:
            agent.run_maintenance(job)
        assert busy.value.code == "AGENT_ACTIVE_WORK"
        assert "already has active work" in str(busy.value)
    finally:
        release.set()
        worker.join(2.0)


def test_model_switch_folds_to_summary_failed_and_overflow_payload_is_canonical(
    tmp_path: Path,
) -> None:
    for error in (
        CompactionError("model switch blocked", code="MODEL_SWITCH_COMPACTION_FAILED"),
        ManualCompactionError("model switch blocked", code="MODEL_SWITCH_COMPACTION_FAILED"),
    ):
        payload = _error_payload("sid", error)
        assert payload["code"] == "COMPACTION_SUMMARY_FAILED"
        assert payload["retryable"] is True and payload["severity"] == "error"
    assert compaction_error_code("MODEL_SWITCH_COMPACTION_FAILED") == "COMPACTION_SUMMARY_FAILED"
    http = _http_compact(
        tmp_path / "http-switch",
        lambda: CompactionError("model switch blocked", code="MODEL_SWITCH_COMPACTION_FAILED"),
    )
    assert (http["status"], http["code"], http["retryable"]) == (502, "COMPACTION_SUMMARY_FAILED", True)
    overflow = _error_payload("sid", LocalError("overflow", code="SSE_OVERFLOW"))
    assert set(overflow) == {"type", "sessionId", "code", "message", "retryable", "severity"}
    assert overflow["code"] == "SSE_OVERFLOW" and overflow["retryable"] is True
    unknown = _listener_payload(tmp_path / "overflow", None, "error")
    assert unknown["code"] == "UNKNOWN" and unknown["retryable"] is False
    assert error_spec("SSE_OVERFLOW").http_status == 503


def test_real_summary_failure_and_existing_error_codes(tmp_path: Path) -> None:
    runtime, _adapter = make_runtime(
        tmp_path / "summary",
        [text_script("draft answer"), error_script("SERVER", "summary down")],
        compact_enabled=True,
        compact_retain_ratio=0.0,
        compact_summary_max_tokens=256,
    )
    try:
        with TestClient(create_app(runtime), base_url="http://127.0.0.1:8000") as client:
            session_id = client.post("/api/sessions", json={}).json()["id"]
            sent = client.post(
                f"/api/sessions/{session_id}/messages",
                json={"text": "a question " + "material " * 300},
            )
            assert sent.status_code == 202
            wait_view(runtime, session_id, lambda item: item["status"] == "idle" and _assistant_has(item, "draft answer"))
            compact = client.post(f"/api/sessions/{session_id}/compact")
            body = compact.json()
            assert compact.status_code == 502
            assert body["error"]["code"] == "COMPACTION_SUMMARY_FAILED"
            assert body["error"]["retryable"] is True
            assert body["detail"] == body["error"]["message"] and "summary down" in body["detail"]
            view = client.get(f"/api/sessions/{session_id}").json()
            assert "draft answer" in view["messages"][-1]["content"][0]["text"]
            missing = client.get("/api/sessions/session-missing")
            assert missing.status_code == 404 and missing.json()["error"]["code"] == "SESSION_NOT_FOUND"
            invalid = client.post(f"/api/sessions/{session_id}/messages", json={"text": ""})
            assert invalid.status_code == 400 and invalid.json()["error"]["code"] == "INVALID_REQUEST"
            assert invalid.json()["error"]["retryable"] is False
    finally:
        runtime.close()

    unconfigured = LocalRuntime(
        LocalSettings(
            data_dir=tmp_path / "unconfigured",
            compact_enabled=False,
            jobs_enabled=False,
            subagents_enabled=False,
        )
    )
    try:
        with TestClient(create_app(unconfigured), base_url="http://127.0.0.1:8000") as client:
            assert client.get("/api/health").json()["modelConfigured"] is False
            session_id = client.post("/api/sessions", json={}).json()["id"]
            response = client.post(f"/api/sessions/{session_id}/messages", json={"text": "hello"})
            assert response.status_code == 503
            payload = response.json()
            assert payload["error"]["code"] == "MODEL_NOT_CONFIGURED"
            assert payload["error"]["retryable"] is False
            assert payload["detail"] == payload["error"]["message"]
    finally:
        unconfigured.close()


def test_request_validation_errors_use_the_unified_envelope(tmp_path: Path) -> None:
    runtime, _adapter = make_runtime(tmp_path)
    try:
        with TestClient(create_app(runtime), base_url="http://127.0.0.1:8000") as client:
            bad_session = client.post("/api/sessions", json={"title": 123})
            assert bad_session.status_code == 400
            session_body = bad_session.json()
            assert session_body["error"]["code"] == "INVALID_REQUEST"
            assert session_body["error"]["retryable"] is False
            assert session_body["detail"] == session_body["error"]["message"]
            assert isinstance(session_body["detail"], str) and session_body["detail"]

            session_id = client.post("/api/sessions", json={}).json()["id"]
            bad_message = client.post(
                f"/api/sessions/{session_id}/messages", json={"text": 5}
            )
            assert bad_message.status_code == 400
            message_body = bad_message.json()
            assert message_body["error"]["code"] == "INVALID_REQUEST"
            assert message_body["detail"] == message_body["error"]["message"]
    finally:
        runtime.close()
