from __future__ import annotations

import threading

from fastapi.testclient import TestClient

from bookfriend.harness.api import (
    HarnessSessionService,
    SubagentControlService,
)
from bookfriend.harness.api.fastapi import create_app
from bookfriend.harness.api.subagent import tree_authorizer
from bookfriend.harness.subagent import (
    SubagentActivationSpec,
    SubagentError,
    subagent_registry,
)
from bookfriend.harness.session import SessionHeader

from v1_04_helpers import text_script
from v1_08_helpers import (
    gated_text,
    make_env,
    make_root,
    wait_until,
)


def _env(tmp_path, *, authorizer=None):
    runtime, adapter, persistence, _registry = make_env(tmp_path, control_tools=True)
    service = HarnessSessionService(subagent_registry(), authorizer=authorizer)
    control = SubagentControlService(runtime, service)
    parent, handle = make_root(runtime, persistence)
    service.register(parent.session)
    control.bind_root("root", parent)
    app = create_app(service, subagents=control)
    return runtime, adapter, persistence, parent, handle, control, TestClient(app)


def _start(tmp_path, adapter, runtime, parent, *, name="researcher", child_id="child-1",
           scripts=()):
    adapter.add(child_id, *scripts)
    return runtime.start_activation(
        SubagentActivationSpec(
            label="research assistant",
            prompt=({"type": "text", "text": "research"},),
            parent=parent,
            name=name,
            child_id=child_id,
        )
    )


def test_list_reports_live_and_settled_agents(tmp_path):
    runtime, adapter, persistence, parent, handle, control, client = _env(tmp_path)
    adapter.add("root", text_script("notice handled"))
    before = client.get("/api/harness/sessions/root/subagents")
    assert before.status_code == 200
    assert before.json()["agents"] == []
    gate = threading.Event()
    activation = _start(
        tmp_path, adapter, runtime, parent, scripts=(gated_text(gate, "answer"),)
    )
    wait_until(
        lambda: any(
            event.type == "step/start"
            for event in persistence.open(activation.child_id, access="read").session.events
        ),
        label="child running",
    )
    live = client.get("/api/harness/sessions/root/subagents").json()
    assert live["running"] == 1
    assert live["limit"] == 8
    assert live["agents"][0]["name"] == "researcher"
    assert live["agents"][0]["status"] == "running"
    assert live["agents"][0]["activationStatus"] == "live"
    gate.set()
    assert activation.wait(timeout=5).stop_reason == "completed"
    settled = client.get("/api/harness/sessions/root/subagents").json()
    assert settled["running"] == 0
    assert settled["agents"][0]["status"] == "inactive"
    assert settled["agents"][0]["stopReason"] == "completed"
    assert settled["agents"][0]["activationStatus"] == "settled"
    handle.close()


def test_prompt_steers_running_child_then_queues_restore(tmp_path):
    runtime, adapter, persistence, parent, handle, control, client = _env(tmp_path)
    adapter.add("root", text_script("notice one"), text_script("notice two"))
    entered = threading.Event()
    gate = threading.Event()

    def pause(_options):
        entered.set()
        if not gate.wait(5):
            raise AssertionError("gate was not opened")
        yield from text_script("first answer")

    activation = _start(
        tmp_path,
        adapter,
        runtime,
        parent,
        scripts=(pause, text_script("steered answer")),
    )
    wait_until(entered.is_set, label="child attempt in flight")
    response = client.post(
        "/api/harness/sessions/root/subagents/prompt",
        json={"agent": "researcher", "message": "add a caveat", "delivery": "steer"},
    )
    assert response.status_code == 200
    assert response.json()["messageId"]
    gate.set()
    assert activation.wait(timeout=5).stop_reason == "completed"
    events = persistence.open(activation.child_id, access="read").session.events
    assert any(
        event.type == "user/message" and "add a caveat" in str(event.data)
        for event in events
    )
    adapter.add(activation.child_id, text_script("resumed answer"))
    queued = client.post(
        "/api/harness/sessions/root/subagents/prompt",
        json={"agent": activation.child_id, "message": "follow up", "delivery": "queue"},
    )
    assert queued.status_code == 200
    wait_until(
        lambda: len(
            [
                event
                for event in persistence.open(
                    activation.child_id, access="read"
                ).session.events
                if event.type == "subagent/end"
            ]
        )
        == 2,
        label="resumed epoch settled",
    )
    handle.close()


def test_interrupt_marks_aborted(tmp_path):
    runtime, adapter, persistence, parent, handle, control, client = _env(tmp_path)
    adapter.add("root", text_script("notice handled"))
    gate = threading.Event()
    activation = _start(
        tmp_path, adapter, runtime, parent, scripts=(gated_text(gate, "late"),)
    )
    wait_until(
        lambda: any(
            event.type == "step/start"
            for event in persistence.open(activation.child_id, access="read").session.events
        ),
        label="child running",
    )
    response = client.post(
        "/api/harness/sessions/root/subagents/interrupt",
        json={"agent": "researcher"},
    )
    assert response.status_code == 200
    assert response.json() == {"accepted": True}
    gate.set()
    assert activation.wait(timeout=5).stop_reason == "aborted"
    listed = client.get("/api/harness/sessions/root/subagents").json()
    assert listed["agents"][0]["stopReason"] == "aborted"
    handle.close()


def test_prompt_and_interrupt_errors(tmp_path):
    runtime, adapter, persistence, parent, handle, control, client = _env(tmp_path)
    missing = client.post(
        "/api/harness/sessions/root/subagents/prompt",
        json={"agent": "ghost", "message": "x"},
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "AGENT_NAME_NOT_FOUND"
    empty = client.post(
        "/api/harness/sessions/root/subagents/prompt",
        json={"agent": "ghost", "message": ""},
    )
    assert empty.status_code == 400
    assert empty.json()["error"]["code"] == "INVALID_ARGS"
    bad_delivery = client.post(
        "/api/harness/sessions/root/subagents/prompt",
        json={"agent": "ghost", "message": "x", "delivery": "later"},
    )
    assert bad_delivery.status_code == 400
    unknown_root = client.get("/api/harness/sessions/ghost/subagents")
    assert unknown_root.status_code == 404
    assert unknown_root.json()["error"]["code"] == "NOT_FOUND"
    handle.close()


def test_unconfigured_and_denied(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path)
    service = HarnessSessionService(subagent_registry())
    parent, handle = make_root(runtime, persistence)
    service.register(parent.session)
    bare = TestClient(create_app(service))
    response = bare.get("/api/harness/sessions/root/subagents")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_CONFIGURED"

    denied_service = HarnessSessionService(
        subagent_registry(), authorizer=lambda _p, _r, _a: False
    )
    denied_service.register(parent.session)
    denied_control = SubagentControlService(runtime, denied_service)
    denied = TestClient(create_app(denied_service, subagents=denied_control))
    denied_response = denied.get("/api/harness/sessions/root/subagents")
    assert denied_response.status_code == 403
    assert denied_response.json()["error"]["code"] == "ACCESS_DENIED"
    handle.close()


def test_child_session_is_registered_and_readable(tmp_path):
    runtime, adapter, persistence, parent, handle, control, client = _env(tmp_path)
    adapter.add("root", text_script("notice handled"))
    child_id = "child-readable"
    activation = _start(
        tmp_path,
        adapter,
        runtime,
        parent,
        child_id=child_id,
        scripts=(text_script("plain answer"),),
    )
    assert activation.wait(timeout=5).stop_reason == "completed"
    snapshot = client.get(f"/api/harness/sessions/{child_id}")
    assert snapshot.status_code == 200
    projections = snapshot.json()["projections"]
    assert projections["subagentRun"]["value"]["stopReason"] == "completed"
    assert projections["subagentCatalog"]["value"]["children"] == []
    page = client.get(
        f"/api/harness/sessions/{child_id}/pages",
        params={"streamId": "s1", "generation": 1, "keys": "subagentRun"},
    )
    assert page.status_code == 200
    keys = [entry["key"] for entry in page.json()["patches"]]
    assert keys == ["subagentRun"]
    handle.close()


def test_tree_authorizer_walks_to_root():
    parents = {"root": None, "child": "root", "grand": "child"}
    authorize = tree_authorizer(parents.__getitem__)
    assert authorize("owner", "session:grand", "read") is True
    assert authorize("intruder", "session:root", "read") is False
    assert authorize("owner", "session:missing", "read") is False


def test_cross_tree_targets_are_not_found(tmp_path):
    runtime, adapter, persistence, parent, handle, control, client = _env(tmp_path)
    other_parent, other_handle = make_root(runtime, persistence, session_id="root-b")
    gate = threading.Event()
    adapter.add("other-child", gated_text(gate, "other answer"))
    other = runtime.start_activation(
        SubagentActivationSpec(
            label="other",
            prompt=({"type": "text", "text": "work"},),
            parent=other_parent,
            name="other-child",
            child_id="other-child",
        )
    )
    wait_until(
        lambda: runtime.live_agent("other-child") is not None,
        label="other child live",
    )
    prompt = client.post(
        "/api/harness/sessions/root/subagents/prompt",
        json={"agent": "other-child", "message": "x"},
    )
    assert prompt.status_code == 404
    assert prompt.json()["error"]["code"] == "AGENT_NAME_NOT_FOUND"
    stopped = client.post(
        "/api/harness/sessions/root/subagents/interrupt",
        json={"agent": "other-child"},
    )
    assert stopped.status_code == 404
    assert stopped.json()["error"]["code"] == "AGENT_NAME_NOT_FOUND"
    assert runtime.live_agent("other-child") is not None
    gate.set()
    assert other.wait(timeout=5).stop_reason == "completed"
    handle.close()
    other_handle.close()


def test_interrupt_unknown_agent_is_404(tmp_path):
    runtime, adapter, persistence, parent, handle, control, client = _env(tmp_path)
    response = client.post(
        "/api/harness/sessions/root/subagents/interrupt",
        json={"agent": "ghost"},
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "AGENT_NAME_NOT_FOUND"
    handle.close()


def test_write_requires_write_permission(tmp_path):
    runtime, adapter, persistence, parent, handle, control, client = _env(
        tmp_path, authorizer=lambda _p, _r, action: action == "read"
    )
    assert client.get("/api/harness/sessions/root/subagents").status_code == 200
    prompt = client.post(
        "/api/harness/sessions/root/subagents/prompt",
        json={"agent": "ghost", "message": "x"},
    )
    assert prompt.status_code == 403
    assert prompt.json()["error"]["code"] == "ACCESS_DENIED"
    stopped = client.post(
        "/api/harness/sessions/root/subagents/interrupt",
        json={"agent": "ghost"},
    )
    assert stopped.status_code == 403
    handle.close()


def test_closing_codes_map_to_409(tmp_path, monkeypatch):
    runtime, adapter, persistence, parent, handle, control, client = _env(tmp_path)

    def closing(*_args, **_kwargs):
        raise SubagentError("closing; retry", "ACTIVATION_CLOSING")

    monkeypatch.setattr(runtime, "send_message", closing)
    response = client.post(
        "/api/harness/sessions/root/subagents/prompt",
        json={"agent": "researcher", "message": "x"},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ACTIVATION_CLOSING"

    def closed(*_args, **_kwargs):
        raise SubagentError("input closed", "INPUT_CLOSED")

    monkeypatch.setattr(runtime, "send_message", closed)
    response = client.post(
        "/api/harness/sessions/root/subagents/prompt",
        json={"agent": "researcher", "message": "x"},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "INPUT_CLOSED"
    handle.close()


def test_unexpected_errors_map_to_500(tmp_path, monkeypatch):
    runtime, adapter, persistence, parent, handle, control, client = _env(tmp_path)

    def boom(*_args, **_kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(control, "list_view", boom)
    response = client.get("/api/harness/sessions/root/subagents")
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL"
    handle.close()


def test_delivery_must_be_an_enum(tmp_path):
    runtime, adapter, persistence, parent, handle, control, client = _env(tmp_path)
    for value in (None, 0, "later"):
        response = client.post(
            "/api/harness/sessions/root/subagents/prompt",
            json={"agent": "researcher", "message": "x", "delivery": value},
        )
        assert response.status_code == 400, value
        assert response.json()["error"]["code"] == "INVALID_ARGS"
    handle.close()


def test_restored_child_session_is_announced(tmp_path):
    runtime, adapter, persistence, parent, handle, control, client = _env(tmp_path)
    adapter.add("root", text_script("notice"))
    activation = _start(
        tmp_path, adapter, runtime, parent, scripts=(text_script("first"),)
    )
    assert activation.wait(timeout=5).stop_reason == "completed"
    seen: list[str] = []
    runtime.add_session_listener(lambda session: seen.append(session.id))
    adapter.add(activation.child_id, text_script("second"))
    queued = client.post(
        "/api/harness/sessions/root/subagents/prompt",
        json={"agent": activation.child_id, "message": "again", "delivery": "queue"},
    )
    assert queued.status_code == 200
    wait_until(
        lambda: activation.child_id in seen, label="restored child announced"
    )
    handle.close()


def test_authorization_precedes_configuration(tmp_path):
    runtime, adapter, persistence, _registry = make_env(tmp_path)
    service = HarnessSessionService(
        subagent_registry(), authorizer=lambda _p, _r, _a: False
    )
    parent, handle = make_root(runtime, persistence)
    service.register(parent.session)
    client = TestClient(create_app(service))
    response = client.get("/api/harness/sessions/root/subagents")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "ACCESS_DENIED"
    handle.close()


def test_recovered_orphan_reports_orphaned(tmp_path):
    runtime, adapter, persistence, parent, handle, control, client = _env(tmp_path)
    orphan_handle = persistence.create(
        SessionHeader(
            id="orphan-1",
            created_at=1,
            parent_session="root",
            origin="subagent",
            delegation_depth=1,
        )
    )
    orphan_handle.session.append(
        "subagent/descriptor",
        {"version": 3, "mode": "continuable", "provider": "spawn", "label": "x"},
    )
    orphan_handle.session.append(
        "subagent/start",
        {
            "runId": "orphan-run",
            "provider": "spawn",
            "parentSessionId": "root",
            "id": "orphan-1",
            "local": True,
        },
    )
    orphan_handle.session.append("turn/start", {"turn": 1})
    orphan_handle.session.append(
        "turn/end", {"turn": 1, "reason": {"kind": "completed"}}
    )
    orphan_handle.session.flush()
    orphan_handle.close()
    parent.session.append(
        "subagent/catalog",
        {
            "version": 3,
            "childId": "orphan-1",
            "childCreatedAt": 1,
            "mode": "continuable",
            "label": "orphan",
            "name": "orphan",
        },
    )
    assert runtime.recover("root") == 1
    reader = persistence.open("orphan-1", access="read")
    control.service.register(reader.session)
    try:
        listing = client.get("/api/harness/sessions/root/subagents").json()
        assert listing["agents"][0]["activationStatus"] == "orphaned"
        assert listing["agents"][0]["stopReason"] == "aborted"
    finally:
        reader.close()
    handle.close()
