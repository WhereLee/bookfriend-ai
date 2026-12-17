from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from bookfriend.app.routes import create_production_router
from bookfriend.app.runtime import ProductionHarness, SessionBusy
from bookfriend.library import BookRecord


class StubLibrary:
    def __init__(self, record: BookRecord) -> None:
        self.record = record

    def list(self) -> list[BookRecord]:
        return [self.record]

    def get(self, book_id: str) -> BookRecord | None:
        return self.record if book_id == self.record.id else None


def make_harness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    env_alias: str | None = None,
    deepseek_key: str = "test-deepseek-key",
    fallback_alias: str | None = None,
    mimo_protocol: str | None = None,
    global_protocol: str | None = None,
) -> tuple[ProductionHarness, BookRecord]:
    monkeypatch.setenv("MIMO_API_KEY", "test-mimo-key")
    monkeypatch.setenv("DEEPSEEK_API_KEY", deepseek_key)
    monkeypatch.delenv("BOOKFRIEND_MODEL", raising=False)
    for name in ("MIMO_PROTOCOL", "DEEPSEEK_PROTOCOL", "BOOKFRIEND_PROTOCOL"):
        monkeypatch.delenv(name, raising=False)
    if fallback_alias is not None:
        monkeypatch.setenv("BOOKFRIEND_FALLBACK_MODEL", fallback_alias)
    else:
        monkeypatch.delenv("BOOKFRIEND_FALLBACK_MODEL", raising=False)
    if mimo_protocol is not None:
        monkeypatch.setenv("MIMO_PROTOCOL", mimo_protocol)
    if global_protocol is not None:
        monkeypatch.setenv("BOOKFRIEND_PROTOCOL", global_protocol)
    if env_alias is not None:
        monkeypatch.setenv("BOOKFRIEND_MODEL", env_alias)
    record = BookRecord(
        id="book-1",
        title="测试书",
        corpus_fingerprint="fp-1",
    ).bind(tmp_path / "library" / "book-1")
    record.sessions_dir.mkdir(parents=True, exist_ok=True)
    harness = ProductionHarness(StubLibrary(record), data_root=tmp_path / "data")
    return harness, record


def test_models_overview_lists_keyed_models(tmp_path: Path, monkeypatch) -> None:
    harness, _record = make_harness(tmp_path, monkeypatch)
    overview = harness.models_overview()
    assert overview["current"] == "mimo-flash"
    aliases = [model["alias"] for model in overview["models"]]
    assert aliases == ["mimo-flash", "mimo-pro", "deepseek-flash", "deepseek-pro"]
    assert all(model["available"] for model in overview["models"])
    names = {model["alias"]: model["name"] for model in overview["models"]}
    assert names["deepseek-flash"] == "DeepSeek Flash"

    routes = harness.route_plan.routes
    assert [(route.provider, route.model) for route in routes] == [
        ("mimo-chat", "mimo-v2.6-flash"),
    ]
    assert overview["protocol"] == "chat_completions"
    assert overview["fallback"] == ""
    assert overview["fallback_model"] == ""
    assert overview["protocol_requested"] == "chat_completions"
    assert overview["protocol_fallback_reason"] == ""
    assert [(route["route"], route["protocol"]) for route in overview["routes"]] == [
        ("mimo-chat", "chat_completions"),
    ]
    mimo = next(
        model for model in overview["models"] if model["alias"] == "mimo-flash"
    )
    assert mimo["protocol"] == "chat_completions"
    assert mimo["protocols"] == ["chat_completions"]
    assert mimo["route"] == "mimo-chat"


def test_set_model_switches_routes_and_persists(
    tmp_path: Path, monkeypatch
) -> None:
    harness, _record = make_harness(tmp_path, monkeypatch)
    overview = harness.set_model("deepseek-flash")
    assert overview["current"] == "deepseek-flash"
    assert harness.model_alias == "deepseek-flash"
    assert harness.model.model == "deepseek-flash"
    assert [(route.provider, route.model) for route in harness.route_plan.routes] == [
        ("deepseek-chat", "deepseek-flash"),
    ]
    assert overview["protocol"] == "chat_completions"

    saved = json.loads(
        (tmp_path / "data" / "settings.json").read_text(encoding="utf-8")
    )
    assert saved == {"modelAlias": "deepseek-flash"}

    reloaded, _record = make_harness(tmp_path, monkeypatch)
    assert reloaded.model_alias == "deepseek-flash"
    assert reloaded.route_plan.routes[0].provider == "deepseek-chat"


def test_set_model_rejects_unknown_and_unconfigured(
    tmp_path: Path, monkeypatch
) -> None:
    harness, _record = make_harness(tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        harness.set_model("nope")
    assert harness.model_alias == "mimo-flash"

    harness, _record = make_harness(tmp_path, monkeypatch, deepseek_key="")
    deepseek = next(
        model
        for model in harness.models_overview()["models"]
        if model["alias"] == "deepseek-flash"
    )
    assert deepseek["available"] is False
    with pytest.raises(ValueError):
        harness.set_model("deepseek-flash")
    assert harness.model_alias == "mimo-flash"


def test_set_model_refuses_busy_and_closes_idle_runtime(
    tmp_path: Path, monkeypatch
) -> None:
    harness, _record = make_harness(tmp_path, monkeypatch)
    session_id = harness.create_session("book-1")["id"]

    harness._runtimes[session_id] = SimpleNamespace(
        busy=True, record=harness.record("book-1")
    )
    with pytest.raises(SessionBusy):
        harness.set_model("deepseek-flash")
    assert harness.model_alias == "mimo-flash"
    assert session_id in harness._runtimes
    harness._runtimes.pop(session_id)

    closed: list[str] = []

    class IdleRuntime:
        busy = False

        def __init__(self, runtime_session_id: str) -> None:
            self.session_id = runtime_session_id

        def close(self) -> None:
            closed.append(self.session_id)

    harness._runtimes[session_id] = IdleRuntime(session_id)
    harness.set_model("deepseek-flash")
    assert closed == [session_id]
    assert session_id not in harness._runtimes
    assert harness.service.session(session_id).id == session_id


def test_saved_alias_with_missing_key_falls_back(tmp_path: Path, monkeypatch) -> None:
    harness, _record = make_harness(tmp_path, monkeypatch)
    harness.set_model("deepseek-flash")
    fallback, _record = make_harness(tmp_path, monkeypatch, deepseek_key="")
    assert fallback.model_alias == "mimo-flash"


def test_session_model_is_isolated_and_persisted(
    tmp_path: Path, monkeypatch
) -> None:
    harness, _record = make_harness(tmp_path, monkeypatch)
    first = harness.create_session("book-1")["id"]
    second = harness.create_session("book-1")["id"]

    overview = harness.set_model("deepseek-flash", session_id=first)
    assert overview["current"] == "deepseek-flash"
    assert harness.model_alias == "mimo-flash"
    assert harness.models_overview(first)["current"] == "deepseek-flash"
    assert harness.models_overview(second)["current"] == "mimo-flash"

    model, _provider, plan = harness._runtime_model(first)
    assert model.alias == "deepseek-flash"
    assert [(route.provider, route.model) for route in plan.routes] == [
        ("deepseek-chat", "deepseek-flash"),
    ]
    saved = json.loads(
        (tmp_path / "data" / "settings.json").read_text(encoding="utf-8")
    )
    assert saved["modelAlias"] == "mimo-flash"
    assert saved["sessionModels"][first] == "deepseek-flash"

    reloaded, _record = make_harness(tmp_path, monkeypatch)
    assert reloaded.models_overview(first)["current"] == "deepseek-flash"
    assert reloaded.models_overview(second)["current"] == "mimo-flash"


def test_session_model_route(tmp_path: Path, monkeypatch) -> None:
    harness, _record = make_harness(tmp_path, monkeypatch)
    session_id = harness.create_session("book-1")["id"]
    app = FastAPI()
    app.include_router(create_production_router(harness))
    client = TestClient(app)

    selected = client.post(
        "/api/models/select",
        json={"alias": "deepseek-flash", "sessionId": session_id},
    )
    assert selected.status_code == 200
    assert selected.json()["current"] == "deepseek-flash"
    listed = client.get("/api/models", params={"sessionId": session_id})
    assert listed.json()["current"] == "deepseek-flash"
    global_listed = client.get("/api/models")
    assert global_listed.json()["current"] == "mimo-flash"
    unknown = client.post(
        "/api/models/select",
        json={"alias": "deepseek-flash", "sessionId": "missing"},
    )
    assert unknown.status_code == 400


def test_routes_expose_models_and_map_errors(
    tmp_path: Path, monkeypatch
) -> None:
    harness, _record = make_harness(tmp_path, monkeypatch)
    app = FastAPI()
    app.include_router(create_production_router(harness))
    client = TestClient(app)

    listed = client.get("/api/models")
    assert listed.status_code == 200
    assert listed.json()["current"] == "mimo-flash"

    switched = client.post(
        "/api/models/select", json={"alias": "deepseek-flash"}
    )
    assert switched.status_code == 200
    assert switched.json()["current"] == "deepseek-flash"

    assert (
        client.post("/api/models/select", json={"alias": ""}).status_code == 400
    )
    assert (
        client.post("/api/models/select", json={"alias": "nope"}).status_code
        == 400
    )

    class BusyHarness:
        def set_model(self, alias: str) -> dict:
            raise SessionBusy("有对话正在进行")

    busy_app = FastAPI()
    busy_app.include_router(create_production_router(BusyHarness()))
    busy_client = TestClient(busy_app)
    assert (
        busy_client.post(
            "/api/models/select", json={"alias": "deepseek-flash"}
        ).status_code
        == 409
    )


def test_fallback_model_route_and_summary(tmp_path: Path, monkeypatch) -> None:
    harness, _record = make_harness(
        tmp_path, monkeypatch, fallback_alias="deepseek-flash"
    )
    routes = harness.route_plan.routes
    assert [(route.provider, route.model) for route in routes] == [
        ("mimo-chat", "mimo-v2.6-flash"),
        ("deepseek-chat", "deepseek-flash"),
    ]
    summary = harness.route_summary()
    assert summary["protocol"] == "chat_completions"
    assert summary["fallback"] == ""
    assert summary["fallback_model"] == "deepseek-flash"
    assert summary["protocol_requested"] == "chat_completions"
    assert summary["protocol_fallback_reason"] == ""
    assert [(item["route"], item["protocol"]) for item in summary["routes"]] == [
        ("mimo-chat", "chat_completions"),
        ("deepseek-chat", "chat_completions"),
    ]
    overview = harness.models_overview()
    assert overview["fallback_model"] == "deepseek-flash"
    assert overview["routes"] == summary["routes"]


def test_responses_override_is_skipped_for_agent_capabilities(
    tmp_path: Path, monkeypatch
) -> None:
    harness, _record = make_harness(
        tmp_path, monkeypatch, mimo_protocol="responses"
    )
    assert [
        (route.provider, route.model)
        for route in harness.route_plan.routes
    ] == [("mimo-chat", "mimo-v2.6-flash")]
    summary = harness.route_summary()
    assert summary["protocol"] == "chat_completions"
    assert summary["protocol_requested"] == "responses"
    assert "responses skipped" in summary["protocol_fallback_reason"]
    assert "reasoning_replay" in summary["protocol_fallback_reason"]
    assert (
        next(
            route["route"]
            for route in summary["routes"]
            if route["alias"] == "mimo-flash"
        )
        == "mimo-chat"
    )


def test_global_protocol_override_is_preference_not_unsafe_selection(
    tmp_path: Path, monkeypatch
) -> None:
    harness, _record = make_harness(
        tmp_path, monkeypatch, global_protocol="responses"
    )
    summary = harness.route_summary()
    assert summary["protocol"] == "chat_completions"
    assert summary["protocol_requested"] == "responses"
    assert "reasoning_replay" in summary["protocol_fallback_reason"]


def test_unknown_protocol_override_is_rejected(
    tmp_path: Path, monkeypatch
) -> None:
    with pytest.raises(ValueError, match="unsupported protocol"):
        make_harness(tmp_path, monkeypatch, mimo_protocol="bogus")


def test_health_reports_actual_route_summary(
    tmp_path: Path, monkeypatch
) -> None:
    from bookfriend import server

    harness, _record = make_harness(
        tmp_path, monkeypatch, fallback_alias="deepseek-flash"
    )
    monkeypatch.setattr(server, "production_harness", harness)
    data = server.health()
    assert data["model"] == "mimo-flash"
    assert data["provider"] == "mimo"
    assert data["protocol"] == "chat_completions"
    assert data["fallback"] == ""
    assert data["fallback_model"] == "deepseek-flash"
    assert data["protocol_requested"] == "chat_completions"
    assert data["protocol_fallback_reason"] == ""
    assert [(item["route"], item["protocol"]) for item in data["routes"]] == [
        ("mimo-chat", "chat_completions"),
        ("deepseek-chat", "chat_completions"),
    ]
    assert data["api_key_configured"] is True
