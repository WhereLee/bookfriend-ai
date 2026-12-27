"""Independent acceptance contracts for local state/protocol/model-selection observability.

Contract anchors:
- docs/harness-standards.md §2.3 (model selection read/write rules, modelSelectionWarning)
- docs/harness-standards.md §3 (single-source protocol env selection, startup fail-fast,
  removed protocol selection helpers)
- docs/harness-standards.md §4 (MODEL_SELECTION_PERSIST_FAILED, STATE_READ_FAILED)
- docs/harness-standards.md §5 (GET /api/sessions {sessions, errors}, _events_need_resume,
  subagents_info / _subagent_summary / jobs_info explicit error envelopes)
- docs/architecture.md §2 (mimo api-key header rule, protocol single source)
- docs/architecture.md §5 (health modelSelectionWarning, select_model persist-first,
  sessions report and orchestration error envelopes)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import bookfriend.harness.llm as llm_pkg
import bookfriend.harness.llm.protocols as proto_mod
from bookfriend.harness.session import JsonlSessionPersistence, SessionHeader
from bookfriend.harness.session.types import SessionNotFoundError
from bookfriend.local.config import LocalSettings, ModelEndpoint
from bookfriend.local.errors import ERROR_CATALOG, LocalError
from bookfriend.local.server import create_app
from support.local import make_runtime
from support.loopback import loopback_endpoint, loopback_runtime

BASE = "http://127.0.0.1:8000"


def _base_env(tmp_path: Path, **overrides: str) -> dict[str, str]:
    env = {
        "HARNESS_PROVIDER": "deepseek",
        "HARNESS_MODEL": "model-a",
        "HARNESS_API_KEY": "primary-key",
        "HARNESS_BASE_URL": "https://primary.example.test/v1",
        "HARNESS_CONTEXT_WINDOW": "200000",
        "HARNESS_MAX_OUTPUT_TOKENS": "4096",
        "HARNESS_DATA_DIR": str(tmp_path / "env-data"),
        "HARNESS_INSTRUCTIONS_FILES": "off",
    }
    env.update(overrides)
    return env


def _fallback_env() -> dict[str, str]:
    return {
        "HARNESS_FALLBACK_PROVIDER": "q",
        "HARNESS_FALLBACK_MODEL": "model-b",
        "HARNESS_FALLBACK_API_KEY": "fallback-key",
        "HARNESS_FALLBACK_BASE_URL": "https://fallback.example.test/v1",
        "HARNESS_FALLBACK_CONTEXT_WINDOW": "200000",
        "HARNESS_FALLBACK_MAX_OUTPUT_TOKENS": "4096",
    }


def _endpoint(**overrides: Any) -> ModelEndpoint:
    values: dict[str, Any] = {
        "provider": "p",
        "model": "m",
        "base_url": "https://endpoint.example.test/v1",
        "api_key": "endpoint-key",
        "context_window": 200_000,
        "max_output_tokens": 4096,
        "max_retries": 0,
        "timeout_max_retries": 0,
    }
    values.update(overrides)
    return ModelEndpoint(**values)


def _dual_loopback_runtime(tmp_path: Path) -> Any:
    return loopback_runtime(
        tmp_path,
        loopback_endpoint("http://127.0.0.1:9/v1", provider="p", model="model-a"),
        fallback=loopback_endpoint(
            "http://127.0.0.1:9/v1", provider="q", model="model-b"
        ),
    )


def _write_mid_corrupt_session(
    sessions_dir: Path, session_id: str, *, origin: str | None = None
) -> None:
    persistence = JsonlSessionPersistence(sessions_dir)
    handle = persistence.create(
        SessionHeader(id=session_id, created_at=1700000000000, origin=origin)
    )
    handle.session.append(
        "agent/inbox/spliced",
        {"target": "next-turn", "start": 0, "inserted": []},
    )
    handle.close()
    path = sessions_dir / f"{session_id}.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    # Garbage line sits in the middle (not torn tail); final line is a valid JSON event.
    path.write_text(
        lines[0] + "\n{broken-json\n" + lines[1] + "\n", encoding="utf-8"
    )


def _write_bad_inbox_session(sessions_dir: Path, session_id: str) -> None:
    # Both events pass validate_event_data, but folding InboxProjection raises ValueError
    # because the second splice inserts a duplicate pending message id.
    persistence = JsonlSessionPersistence(sessions_dir)
    handle = persistence.create(
        SessionHeader(id=session_id, created_at=1700000000000)
    )
    handle.session.append(
        "agent/inbox/spliced",
        {
            "target": "next-turn",
            "start": 0,
            "inserted": [
                {
                    "id": "dup-inbox-msg-1",
                    "role": "user",
                    "content": [{"type": "text", "text": "第一条排队消息"}],
                }
            ],
        },
    )
    handle.session.append(
        "agent/inbox/spliced",
        {
            "target": "next-turn",
            "start": 1,
            "inserted": [
                {
                    "id": "dup-inbox-msg-1",
                    "role": "user",
                    "content": [{"type": "text", "text": "重复 id 的第二条消息"}],
                }
            ],
        },
    )
    handle.close()


def _write_bad_version_session(sessions_dir: Path, session_id: str) -> None:
    persistence = JsonlSessionPersistence(sessions_dir)
    handle = persistence.create(
        SessionHeader(id=session_id, created_at=1700000000000)
    )
    handle.close()
    path = sessions_dir / f"{session_id}.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[0])
    record["header"]["version"] = 999
    lines[0] = json.dumps(record)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# --- Scenario 1: protocol single source & startup fail-fast ---


def test_model_endpoint_protocol_normalization_and_fail_fast(tmp_path: Path) -> None:
    """锚点：harness-standards §3；architecture §2（normalize_protocol 构造归一与 fail-fast）。"""
    endpoint = _endpoint(protocol="chat")
    assert endpoint.protocol == "chat_completions"
    with pytest.raises(ValueError):
        _endpoint(protocol="bogus-protocol")


def test_from_env_invalid_protocol_fails_at_startup(tmp_path: Path) -> None:
    """锚点：harness-standards §3；architecture §2（启动期协议非法即 ValueError）。"""
    env = _base_env(tmp_path, HARNESS_PROTOCOL="not-a-protocol")
    with pytest.raises(ValueError):
        LocalSettings.from_env(env)


def test_from_env_protocol_source_is_route_prefix_only(tmp_path: Path) -> None:
    """锚点：harness-standards §3；architecture §2（不读 <PROVIDER>_PROTOCOL，路由前缀优先）。"""
    env_with_provider_var = _base_env(
        tmp_path,
        HARNESS_PROVIDER="deepseek",
        HARNESS_PROTOCOL="chat_completions",
        DEEPSEEK_PROTOCOL="responses",
    )
    settings = LocalSettings.from_env(env_with_provider_var)
    assert settings.primary.protocol == "chat_completions"

    env_default_only = _base_env(
        tmp_path, HARNESS_PROVIDER="deepseek", DEEPSEEK_PROTOCOL="responses"
    )
    default_settings = LocalSettings.from_env(env_default_only)
    assert default_settings.primary.protocol == "chat_completions"

    env_fallback = _base_env(
        tmp_path, HARNESS_PROTOCOL="chat_completions", **_fallback_env()
    )
    env_fallback["HARNESS_FALLBACK_PROTOCOL"] = "responses"
    fallback_settings = LocalSettings.from_env(env_fallback)
    assert fallback_settings.primary.protocol == "chat_completions"
    assert fallback_settings.fallback is not None
    assert fallback_settings.fallback.protocol == "responses"


def test_protocol_legacy_selection_symbols_removed() -> None:
    """锚点：harness-standards §3（废弃 select_protocols 等符号移除，保留 normalize_protocol）。"""
    for symbol in (
        "select_protocols",
        "configured_protocol_order",
        "protocol_preference",
        "ProtocolSelection",
        "AGENT_REQUIRED_CAPABILITIES",
    ):
        assert not hasattr(proto_mod, symbol), f"stale protocol symbol: {symbol}"
    assert not hasattr(llm_pkg, "select_protocols")
    assert hasattr(proto_mod, "normalize_protocol")
    assert callable(proto_mod.normalize_protocol)


# --- Scenario 2: mimo api-key header ---


def test_mimo_api_key_header_injected_when_key_present(tmp_path: Path) -> None:
    """锚点：architecture §2（mimo 默认头表 api-key 注入）。"""
    settings = LocalSettings.from_env(
        _base_env(
            tmp_path,
            HARNESS_PROVIDER="mimo",
            HARNESS_API_KEY="mimo-secret-key",
            HARNESS_BASE_URL="https://mimo.example.test/v1",
        )
    )
    keys = [k for k in settings.primary.headers if k.lower() == "api-key"]
    assert keys == ["api-key"]
    assert settings.primary.headers[keys[0]] == "mimo-secret-key"


def test_mimo_api_key_header_absent_when_key_empty(tmp_path: Path) -> None:
    """锚点：architecture §2（mimo 空密钥绝不注入空 api-key 头）。"""
    env = _base_env(
        tmp_path,
        HARNESS_PROVIDER="mimo",
        HARNESS_BASE_URL="https://mimo.example.test/v1",
    )
    env.pop("HARNESS_API_KEY", None)
    env.pop("MIMO_API_KEY", None)
    settings = LocalSettings.from_env(env)
    assert all(k.lower() != "api-key" for k in settings.primary.headers)


def test_mimo_api_key_header_respects_case_insensitive_user_override(
    tmp_path: Path,
) -> None:
    """锚点：architecture §2（用户 HEADERS 大小写不敏感指定 api-key 时不重复注入/覆盖）。"""
    settings = LocalSettings.from_env(
        _base_env(
            tmp_path,
            HARNESS_PROVIDER="mimo",
            HARNESS_API_KEY="mimo-secret-key",
            HARNESS_BASE_URL="https://mimo.example.test/v1",
            HARNESS_HEADERS='{"API-Key": "custom-key"}',
        )
    )
    matches = [
        (k, v) for k, v in settings.primary.headers.items() if k.lower() == "api-key"
    ]
    assert len(matches) == 1
    assert matches[0][1] == "custom-key"


# --- Scenario 3: model-selection.json read warning & atomic write ---


def test_model_selection_missing_file_no_warning(tmp_path: Path) -> None:
    """锚点：harness-standards §2.3；architecture §5（文件不存在回退主路由且无告警）。"""
    runtime = _dual_loopback_runtime(tmp_path)
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            resp = client.get("/api/health")
            assert resp.status_code == 200
            body = resp.json()
            assert body["ok"] is True
            assert "modelSelectionWarning" in body
            assert body["modelSelectionWarning"] is None
            assert (body["provider"], body["model"]) == ("p", "model-a")
    finally:
        runtime.close()


@pytest.mark.parametrize(
    "raw_content",
    [
        "{bad",
        "[]",
        '{"provider": "p"}',
        '{"provider": "p", "model": "model-a", "protocol": "nope"}',
        '{"provider": "ghost", "model": "ghost", "protocol": "chat_completions"}',
    ],
    ids=["bad-json", "non-object", "missing-fields", "bad-protocol", "unconfigured-route"],
)
def test_model_selection_corrupt_or_invalid_file_warns_and_falls_back(
    tmp_path: Path, raw_content: str
) -> None:
    """锚点：harness-standards §2.3；architecture §5（坏选择文件回退默认路由 + MODEL_SELECTION_IGNORED）。"""
    (tmp_path / "model-selection.json").write_text(raw_content, encoding="utf-8")
    runtime = _dual_loopback_runtime(tmp_path)
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            resp = client.get("/api/health")
            assert resp.status_code == 200
            body = resp.json()
            assert body["ok"] is True
            assert (body["provider"], body["model"]) == ("p", "model-a")
            warning = body.get("modelSelectionWarning")
            assert isinstance(warning, dict)
            assert warning.get("code") == "MODEL_SELECTION_IGNORED"
            message = warning.get("message")
            assert isinstance(message, str) and message.strip() != ""
            assert str(tmp_path) not in message
            assert str(tmp_path / "model-selection.json") not in message
            assert "p-key" not in message and "q-key" not in message
    finally:
        runtime.close()


def test_model_selection_warning_cleared_after_successful_switch(tmp_path: Path) -> None:
    """锚点：harness-standards §2.3；architecture §5（告警后成功切换清空告警并持久化）。"""
    (tmp_path / "model-selection.json").write_text("{bad", encoding="utf-8")
    runtime = _dual_loopback_runtime(tmp_path)
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            initial = client.get("/api/health").json()
            assert isinstance(initial.get("modelSelectionWarning"), dict)
            switched = client.put(
                "/api/model",
                json={
                    "provider": "q",
                    "model": "model-b",
                    "protocol": "chat_completions",
                },
            )
            assert switched.status_code == 200
            body = switched.json()
            assert "modelSelectionWarning" in body
            assert body["modelSelectionWarning"] is None
            assert (body["provider"], body["model"]) == ("q", "model-b")

            health = client.get("/api/health")
            assert health.status_code == 200
            hbody = health.json()
            assert hbody["modelSelectionWarning"] is None
            assert (hbody["provider"], hbody["model"]) == ("q", "model-b")
            assert runtime.active_endpoint.model == "model-b"

            on_disk = json.loads(
                (tmp_path / "model-selection.json").read_text(encoding="utf-8")
            )
            assert on_disk == {
                "provider": "q",
                "model": "model-b",
                "protocol": "chat_completions",
            }
    finally:
        runtime.close()


def test_model_selection_persist_failure_keeps_memory_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """锚点：harness-standards §2.3/§4；architecture §5（先落盘后切内存，OSError -> 500 且内存不变）。"""

    def fail_replace(_src: Any, _dst: Any) -> None:
        raise OSError("simulated disk full at " + str(tmp_path))

    def assert_persist_failure(resp: Any, expected_model: str, provider: str) -> None:
        assert resp.status_code == 500
        assert "application/json" in resp.headers.get("content-type", "")
        body = resp.json()
        assert isinstance(body.get("detail"), str) and body["detail"] != ""
        error = body.get("error")
        assert isinstance(error, dict)
        assert error.get("code") == "MODEL_SELECTION_PERSIST_FAILED"
        assert error.get("retryable") is True
        assert isinstance(error.get("message"), str) and error["message"] != ""
        assert str(tmp_path) not in error["message"]
        assert str(tmp_path) not in body["detail"]
        health = client.get("/api/health")
        assert health.status_code == 200
        hbody = health.json()
        assert (hbody["provider"], hbody["model"]) == (provider, expected_model)
        assert runtime.active_endpoint.model == expected_model

    runtime = _dual_loopback_runtime(tmp_path)
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            monkeypatch.setattr(
                "bookfriend.local.runtime_routing.os.replace", fail_replace
            )
            failed_to_b = client.put(
                "/api/model",
                json={
                    "provider": "q",
                    "model": "model-b",
                    "protocol": "chat_completions",
                },
            )
            assert_persist_failure(failed_to_b, "model-a", "p")

            monkeypatch.undo()
            switched_b = client.put(
                "/api/model",
                json={
                    "provider": "q",
                    "model": "model-b",
                    "protocol": "chat_completions",
                },
            )
            assert switched_b.status_code == 200
            assert (runtime.active_endpoint.provider, runtime.active_endpoint.model) == (
                "q",
                "model-b",
            )

            monkeypatch.setattr(
                "bookfriend.local.runtime_routing.os.replace", fail_replace
            )
            failed_to_a = client.put(
                "/api/model",
                json={
                    "provider": "p",
                    "model": "model-a",
                    "protocol": "chat_completions",
                },
            )
            assert_persist_failure(failed_to_a, "model-b", "q")
    finally:
        monkeypatch.undo()
        runtime.close()


# --- Scenario 4: GET /api/sessions {sessions, errors} & _events_need_resume ---


def _seed_sessions_contract_fixtures(client: Any, tmp_path: Path) -> str:
    created = client.post("/api/sessions", json={"title": "healthy-root"})
    assert created.status_code == 201
    good_id = created.json()["id"]

    sessions_dir = tmp_path / "sessions"
    (sessions_dir / "brokenhead.jsonl").write_text(
        "{not valid json\n", encoding="utf-8"
    )
    _write_bad_version_session(sessions_dir, "badversion")
    _write_mid_corrupt_session(sessions_dir, "brokenmid")
    _write_bad_inbox_session(sessions_dir, "badinbox")
    _write_mid_corrupt_session(sessions_dir, "subbad", origin="subagent")
    return good_id


def test_sessions_report_errors_codes_and_no_paths(tmp_path: Path) -> None:
    """锚点：harness-standards §5；architecture §3/§5（{sessions, errors}、三类文件错误+inbox 投影失败、跳过 subagent）。"""
    runtime, _ = make_runtime(tmp_path)
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            good_id = _seed_sessions_contract_fixtures(client, tmp_path)
            resp = client.get("/api/sessions")
            assert resp.status_code == 200
            body = resp.json()
            assert "sessions" in body and isinstance(body["sessions"], list)
            assert "errors" in body and isinstance(body["errors"], list)
            assert {item["id"] for item in body["sessions"]} == {good_id}

            errors_by_id = {item["id"]: item for item in body["errors"]}
            expected_codes = {
                "brokenhead": "SESSION_CORRUPT",
                "badversion": "SESSION_VERSION_UNSUPPORTED",
                "brokenmid": "SESSION_CORRUPT",
                "badinbox": "SESSION_CORRUPT",
            }
            for bad_id, expected_code in expected_codes.items():
                assert bad_id in errors_by_id, f"missing bad session {bad_id}"
                item = errors_by_id[bad_id]
                assert item["code"] == expected_code
                message = item["message"]
                assert isinstance(message, str) and message.strip() != ""
                assert str(tmp_path) not in message
                assert "\\" not in message and "/" not in message

            assert "subbad" not in errors_by_id
            assert "subbad" not in {item["id"] for item in body["sessions"]}
    finally:
        runtime.close()


def test_sessions_report_cache_pairing_and_invalidation(tmp_path: Path) -> None:
    """锚点：harness-standards §5；architecture §5（sessions/errors 成对缓存与按 _data_version 同步失效）。"""
    runtime, _ = make_runtime(tmp_path)
    try:
        with TestClient(create_app(runtime), base_url=BASE) as client:
            good_id = _seed_sessions_contract_fixtures(client, tmp_path)
            first = client.get("/api/sessions")
            assert first.status_code == 200
            first_body = first.json()
            assert isinstance(first_body.get("errors"), list)
            assert len(first_body["errors"]) == 4
            for _ in range(2):
                again = client.get("/api/sessions")
                assert again.status_code == 200
                assert again.json()["errors"] == first_body["errors"]
                assert {s["id"] for s in again.json()["sessions"]} == {good_id}

            (tmp_path / "sessions" / "brokenhead.jsonl").unlink()
            created_after = client.post("/api/sessions", json={"title": "after"})
            assert created_after.status_code == 201
            new_id = created_after.json()["id"]

            refreshed = client.get("/api/sessions")
            assert refreshed.status_code == 200
            rbody = refreshed.json()
            error_ids = {item["id"] for item in rbody["errors"]}
            assert "brokenhead" not in error_ids
            assert error_ids == {"badversion", "brokenmid", "badinbox"}
            assert new_id in {item["id"] for item in rbody["sessions"]}
            assert "brokenhead" not in {item["id"] for item in rbody["sessions"]}
    finally:
        runtime.close()


def test_sessions_report_skips_concurrently_deleted_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """锚点：harness-standards §5（白盒边界探针：扫描期间并发删除 SessionNotFoundError 直接跳过）。"""
    runtime, _ = make_runtime(tmp_path)
    try:
        persistence = JsonlSessionPersistence(tmp_path / "sessions")
        handle = persistence.create(
            SessionHeader(id="vanishing01", created_at=1700000000000)
        )
        handle.close()

        real_open = runtime.persistence.open

        def flaky_open(session_id: str, *, access: str = "read") -> Any:
            if session_id == "vanishing01":
                raise SessionNotFoundError("session vanished during scan")
            return real_open(session_id, access=access)

        with TestClient(create_app(runtime), base_url=BASE) as client:
            good = client.post("/api/sessions", json={"title": "keeper"})
            assert good.status_code == 201
            good_id = good.json()["id"]
            monkeypatch.setattr(runtime.persistence, "open", flaky_open)
            resp = client.get("/api/sessions")
            assert resp.status_code == 200
            body = resp.json()
            assert "errors" in body
            assert {item["id"] for item in body["sessions"]} == {good_id}
            assert all(item["id"] != "vanishing01" for item in body["errors"])
    finally:
        runtime.close()


# --- Scenario 5: subagents_info / _subagent_summary / jobs_info & ERROR_CATALOG ---


def test_subagents_info_corrupt_parent_events_returns_error_envelope(
    tmp_path: Path,
) -> None:
    """锚点：harness-standards §5；architecture §5（subagents_info 读事件失败返回 422 SESSION_CORRUPT 而非伪空列表）。"""
    runtime, _ = make_runtime(
        tmp_path, jobs_enabled=True, subagents_enabled=True
    )
    try:
        assert runtime.subagents is not None
        sessions_dir = tmp_path / "sessions"
        _write_mid_corrupt_session(sessions_dir, "brokenbody")
        # require_session_access only reads header and therefore passes.
        header = runtime.require_session_access("brokenbody")
        assert header.id == "brokenbody"

        with TestClient(create_app(runtime), base_url=BASE) as client:
            resp = client.get("/api/sessions/brokenbody/subagents")
            assert resp.status_code == 422
            body = resp.json()
            assert isinstance(body.get("error"), dict)
            assert body["error"]["code"] == "SESSION_CORRUPT"
    finally:
        runtime.close()


def _catalog_payload(child_id: str, name: str) -> dict[str, Any]:
    return {
        "version": 3,
        "childId": child_id,
        "childCreatedAt": 1700000000000,
        "mode": "continuable",
        "label": "测试子代理",
        "name": name,
    }


def test_subagent_summary_distinguishes_missing_and_corrupt_child(
    tmp_path: Path,
) -> None:
    """锚点：harness-standards §5；architecture §5（missing 仅映射不存在；损坏子会话返回 422 SESSION_CORRUPT）。"""
    runtime, _ = make_runtime(
        tmp_path, jobs_enabled=True, subagents_enabled=True
    )
    try:
        assert runtime.subagents is not None
        persistence = JsonlSessionPersistence(tmp_path / "sessions")
        parent = persistence.create(
            SessionHeader(id="parentsub", created_at=1700000000000)
        )
        parent.session.append(
            "subagent/catalog", _catalog_payload("childok01", "worker-1")
        )
        parent.close()

        with TestClient(create_app(runtime), base_url=BASE) as client:
            missing_resp = client.get("/api/sessions/parentsub/subagents")
            assert missing_resp.status_code == 200
            children = {
                item["childId"]: item
                for item in missing_resp.json()["subagents"]
            }
            assert children["childok01"]["status"] == "missing"

            # Write corrupt child file and add a second catalog entry with fresh childId
            # so _subagent_summary_cache cannot mask the corrupt child.
            (tmp_path / "sessions" / "childbad1.jsonl").write_text(
                "{corrupt child header\n", encoding="utf-8"
            )
            writer = persistence.open("parentsub", access="write")
            writer.session.append(
                "subagent/catalog", _catalog_payload("childbad1", "worker-2")
            )
            writer.close()

            corrupt_resp = client.get("/api/sessions/parentsub/subagents")
            assert corrupt_resp.status_code == 422
            assert corrupt_resp.json()["error"]["code"] == "SESSION_CORRUPT"

            # SessionView also embeds subagents_info(catalog=...); must fail explicitly too.
            view_resp = client.get("/api/sessions/parentsub")
            assert view_resp.status_code == 422
            assert view_resp.json()["error"]["code"] == "SESSION_CORRUPT"
    finally:
        runtime.close()


def test_jobs_info_serialization_failure_raises_state_read_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """锚点：harness-standards §4/§5；architecture §5（白盒故障注入：public_job 失败抛 STATE_READ_FAILED 而非丢弃任务）。"""
    runtime, _ = make_runtime(tmp_path, jobs_enabled=True)
    try:
        assert runtime.jobs is not None
        session_id = runtime.create_session("job-parent", metadata={})["id"]
        # 白盒故障注入：替代 job 列表边界输入，返回缺少 id/label/status 等键的畸形任务字典。
        monkeypatch.setattr(
            runtime.jobs, "list", lambda _sid: [{"kind": "x"}]
        )
        with pytest.raises(LocalError) as exc_info:
            runtime.jobs_info(session_id)
        err = exc_info.value
        assert err.code == "STATE_READ_FAILED"
        assert err.status_code == 500
        assert err.retryable is True

        with TestClient(create_app(runtime), base_url=BASE) as client:
            resp = client.get(f"/api/sessions/{session_id}/jobs")
            assert resp.status_code == 500
            assert "application/json" in resp.headers.get("content-type", "")
            body = resp.json()
            assert isinstance(body.get("detail"), str)
            assert body["error"]["code"] == "STATE_READ_FAILED"
            assert body["error"]["retryable"] is True
    finally:
        runtime.close()


def test_error_catalog_new_codes_registered() -> None:
    """锚点：harness-standards §4（MODEL_SELECTION_PERSIST_FAILED 与 STATE_READ_FAILED 均 500 retryable=true）。"""
    assert "MODEL_SELECTION_PERSIST_FAILED" in ERROR_CATALOG
    assert ERROR_CATALOG["MODEL_SELECTION_PERSIST_FAILED"].http_status == 500
    assert ERROR_CATALOG["MODEL_SELECTION_PERSIST_FAILED"].retryable is True
    assert "STATE_READ_FAILED" in ERROR_CATALOG
    assert ERROR_CATALOG["STATE_READ_FAILED"].http_status == 500
    assert ERROR_CATALOG["STATE_READ_FAILED"].retryable is True
