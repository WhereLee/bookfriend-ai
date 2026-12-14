from __future__ import annotations

import threading
from concurrent.futures import Future

from fastapi.testclient import TestClient

from bookfriend.harness.api import (
    HarnessSessionService,
    JobControlService,
)
from bookfriend.harness.api.fastapi import create_app
from bookfriend.harness.jobs import (
    JobOutcome,
    JobRegistry,
    JobRun,
    JobSpec,
    jobs_registry,
)

from v1_09_helpers import (
    FakeAgent,
    gated_producer,
    instant_producer,
    wait_until,
)


def make_world(*agents: FakeAgent):
    agents_by_id = {agent.id: agent for agent in agents}
    service = HarnessSessionService(registry=jobs_registry())
    for agent in agents:
        service.register(agent.session)
    registry = JobRegistry(agents=lambda sid: agents_by_id.get(sid))
    registry.attach_controller()
    control = JobControlService(registry, service)
    app = create_app(service, jobs=control)
    return TestClient(app), service, registry


def job_payload(response):
    assert response.status_code == 200, response.text
    return response.json()


def test_roster_merges_live_rows_and_reports_source():
    root = FakeAgent("root")
    client, service, registry = make_world(root)
    gate = threading.Event()
    job_id = registry.start(
        JobSpec(
            kind="stats",
            label="count chapter 3",
            owner="root",
            run=gated_producer(gate, chunks=(("42 lines\n", None),), progress="1/3"),
        )
    )
    wait_until(lambda: registry.get(job_id, "root").output_total > 0)
    jobs = job_payload(client.get("/api/harness/sessions/root/jobs"))["jobs"]
    row = next(item for item in jobs if item["id"] == job_id)
    assert row["source"] == "live"
    assert row["status"] == "running"
    assert row["progress"] == "1/3"
    assert row["output"]["total"] > 0
    gate.set()
    wait_until(lambda: registry.get(job_id, "root").status == "completed")
    rows = job_payload(client.get("/api/harness/sessions/root/jobs"))["jobs"]
    assert rows[0]["status"] == "completed"
    filtered = job_payload(
        client.get("/api/harness/sessions/root/jobs", params={"status": "running"})
    )["jobs"]
    assert filtered == []


def test_durable_rows_back_the_roster_after_restart():
    root = FakeAgent("root")
    client, service, registry = make_world(root)
    job_id = registry.start(
        JobSpec(kind="stats", label="was running", owner="root", run=instant_producer())
    )
    wait_until(lambda: registry.get(job_id, "root").status == "completed")
    restarted = TestClient(
        create_app(
            service,
            jobs=JobControlService(JobRegistry(agents=lambda _sid: None), service),
        )
    )
    rows = job_payload(restarted.get("/api/harness/sessions/root/jobs"))["jobs"]
    durable = next(item for item in rows if item["id"] == job_id)
    assert durable["source"] == "durable"
    assert durable["status"] == "completed"
    assert durable["cause"] == "producer"
    detail = job_payload(restarted.get(f"/api/harness/sessions/root/jobs/{job_id}"))
    assert detail["job"]["id"] == job_id
    filtered_out = job_payload(
        restarted.get(
            "/api/harness/sessions/root/jobs", params={"status": "running"}
        )
    )["jobs"]
    assert job_id not in [row["id"] for row in filtered_out]
    filtered_in = job_payload(
        restarted.get(
            "/api/harness/sessions/root/jobs", params={"status": "completed"}
        )
    )["jobs"]
    assert job_id in [row["id"] for row in filtered_in]
    missing_output = restarted.get(
        f"/api/harness/sessions/root/jobs/{job_id}/output"
    )
    assert missing_output.status_code == 404
    assert missing_output.json()["error"]["code"] == "JOB_OUTPUT_UNAVAILABLE"


def test_orphan_recovery_shows_up_in_the_roster():
    root = FakeAgent("root")
    root.session.append(
        "job/registered",
        {
            "jobId": "stats-orphan",
            "owner": "root",
            "kind": "stats",
            "label": "was running",
            "startedAt": 1,
        },
    )
    service = HarnessSessionService(registry=jobs_registry())
    service.register(root.session)
    registry = JobRegistry(agents=lambda _sid: None)
    registry.recover(root.session)
    client = TestClient(create_app(service, jobs=JobControlService(registry, service)))
    rows = job_payload(client.get("/api/harness/sessions/root/jobs"))["jobs"]
    orphan = next(item for item in rows if item["id"] == "stats-orphan")
    assert orphan["status"] == "failed"
    assert orphan["source"] == "durable"
    assert orphan["detail"].startswith("orphaned:")


def test_output_reads_are_non_consuming_and_offset_bound():
    root = FakeAgent("root")
    client, service, registry = make_world(root)
    gate = threading.Event()
    job_id = registry.start(
        JobSpec(
            kind="t",
            label="out",
            owner="root",
            run=gated_producer(gate, chunks=(("0123456789", None),)),
        )
    )
    wait_until(lambda: registry.get(job_id, "root").output_total == 10)
    first = job_payload(
        client.get(f"/api/harness/sessions/root/jobs/{job_id}/output")
    )
    assert "".join(chunk["text"] for chunk in first["chunks"]) == "0123456789"
    assert first["next"] == 10 and first["lossy"] is False
    again = job_payload(
        client.get(f"/api/harness/sessions/root/jobs/{job_id}/output", params={"from": 0})
    )
    assert "".join(chunk["text"] for chunk in again["chunks"]) == "0123456789"
    tail = job_payload(
        client.get(
            f"/api/harness/sessions/root/jobs/{job_id}/output", params={"from": 10}
        )
    )
    assert tail["chunks"] == [] and tail["next"] == 10
    registry.read(job_id, "root")
    read_again = job_payload(
        client.get(f"/api/harness/sessions/root/jobs/{job_id}/output")
    )
    assert "".join(chunk["text"] for chunk in read_again["chunks"]) == "0123456789"
    gate.set()
    wait_until(lambda: registry.get(job_id, "root").status == "completed")


def test_human_kill_stops_the_job_and_keeps_the_reason():
    root = FakeAgent("root")
    client, service, registry = make_world(root)
    gate = threading.Event()
    job_id = registry.start(
        JobSpec(kind="t", label="x", owner="root", run=gated_producer(gate))
    )
    killed = job_payload(
        client.post(f"/api/harness/sessions/root/jobs/{job_id}/kill")
    )
    assert killed["outcome"] == "requested"
    wait_until(lambda: registry.get(job_id, "root").status == "killed")
    detail = job_payload(client.get(f"/api/harness/sessions/root/jobs/{job_id}"))
    assert detail["job"]["status"] == "killed"
    assert "cancelled by the user" in detail["job"]["detail"]
    again = job_payload(
        client.post(f"/api/harness/sessions/root/jobs/{job_id}/kill")
    )
    assert again["outcome"] == "already-finished"


def test_foreign_and_unknown_jobs_are_invisible_and_un_killable():
    root = FakeAgent("root")
    other = FakeAgent("other")
    client, service, registry = make_world(root, other)
    foreign = registry.start(
        JobSpec(kind="t", label="other", owner="other", run=instant_producer())
    )
    wait_until(lambda: registry.get(foreign, "other").status == "completed")
    assert foreign not in [
        row["id"] for row in job_payload(client.get("/api/harness/sessions/root/jobs"))["jobs"]
    ]
    hidden = client.get(f"/api/harness/sessions/root/jobs/{foreign}")
    assert hidden.status_code == 404
    assert hidden.json()["error"]["code"] == "JOB_NOT_FOUND"
    denied = client.post(f"/api/harness/sessions/root/jobs/{foreign}/kill")
    assert denied.status_code == 404
    hidden_output = client.get(
        f"/api/harness/sessions/root/jobs/{foreign}/output"
    )
    assert hidden_output.status_code == 404
    assert hidden_output.json()["error"]["code"] == "JOB_NOT_FOUND"
    unknown = client.get("/api/harness/sessions/root/jobs/ghost")
    assert unknown.status_code == 404
    unknown_output = client.get("/api/harness/sessions/root/jobs/ghost/output")
    assert unknown_output.status_code == 404
    assert unknown_output.json()["error"]["code"] == "JOB_NOT_FOUND"


def test_unowned_jobs_are_visible_to_every_session():
    root = FakeAgent("root")
    client, service, registry = make_world(root)
    shared = registry.start(
        JobSpec(kind="t", label="shared", run=instant_producer())
    )
    wait_until(lambda: registry.get(shared).status == "completed")
    rows = job_payload(client.get("/api/harness/sessions/root/jobs"))["jobs"]
    assert shared in [row["id"] for row in rows]
    assert job_payload(client.get(f"/api/harness/sessions/root/jobs/{shared}"))["job"][
        "status"
    ] == "completed"


def test_status_and_offset_validation():
    root = FakeAgent("root")
    client, service, registry = make_world(root)
    job_id = registry.start(
        JobSpec(kind="t", label="x", owner="root", run=instant_producer(staged=True))
    )
    wait_until(lambda: registry.get(job_id, "root").status == "completed")
    bad_status = client.get(
        "/api/harness/sessions/root/jobs", params={"status": "bogus"}
    )
    assert bad_status.status_code == 400
    assert bad_status.json()["error"]["code"] == "INVALID_ARGS"
    bad_offset = client.get(
        f"/api/harness/sessions/root/jobs/{job_id}/output", params={"from": -1}
    )
    assert bad_offset.status_code == 400
    unknown_session = client.get("/api/harness/sessions/ghost/jobs")
    assert unknown_session.status_code == 404


def test_authorization_and_unconfigured_surface():
    root = FakeAgent("root")
    root_service = HarnessSessionService(registry=jobs_registry())
    root_service.register(root.session)
    guest_client = TestClient(create_app(root_service, http_principal="guest"))
    denied = guest_client.get("/api/harness/sessions/root/jobs")
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "ACCESS_DENIED"

    bare_client = TestClient(create_app(root_service))
    missing = bare_client.get("/api/harness/sessions/root/jobs")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "NOT_CONFIGURED"


def test_settled_retention_loss_is_reported():
    root = FakeAgent("root")
    service = HarnessSessionService(registry=jobs_registry())
    service.register(root.session)
    registry = JobRegistry(
        agents=lambda sid: root if sid == "root" else None,
        settled_retain_bytes=4,
    )
    registry.attach_controller()
    client = TestClient(create_app(service, jobs=JobControlService(registry, service)))
    job_id = registry.start(
        JobSpec(
            kind="t",
            label="long",
            owner="root",
            run=instant_producer(
                chunks=(("0123456789", None),), staged=True
            ),
        )
    )
    wait_until(lambda: registry.get(job_id, "root").status == "completed")
    registry.read(job_id, "root")
    read = job_payload(
        client.get(f"/api/harness/sessions/root/jobs/{job_id}/output", params={"from": 0})
    )
    assert read["lossy"] is True


def stuck_producer(pending: list[Future]):
    def run(handle):
        done: Future = Future()
        pending.append(done)
        return JobRun(done=done, cancel=lambda reason: None)

    return run


def test_status_filter_never_resurrects_a_live_job_from_the_fold():
    root = FakeAgent("root")
    client, service, registry = make_world(root)
    pending: list[Future] = []
    job_id = registry.start(
        JobSpec(kind="t", label="stuck", owner="root", run=stuck_producer(pending))
    )
    wait_until(lambda: registry.get(job_id, "root").status == "running")
    killed = job_payload(
        client.post(f"/api/harness/sessions/root/jobs/{job_id}/kill")
    )
    assert killed["outcome"] == "requested"
    wait_until(lambda: registry.get(job_id, "root").status == "stopping")
    running = job_payload(
        client.get("/api/harness/sessions/root/jobs", params={"status": "running"})
    )["jobs"]
    assert job_id not in [row["id"] for row in running]
    rows = job_payload(client.get("/api/harness/sessions/root/jobs"))["jobs"]
    assert next(row for row in rows if row["id"] == job_id)["status"] == "stopping"
    pending[0].set_result(JobOutcome(status="killed", detail="signal: SIGTERM"))
    wait_until(lambda: registry.get(job_id, "root").status == "killed")
    registry.dispose_all()


def test_kill_requires_write_authority():
    root = FakeAgent("root")
    service = HarnessSessionService(
        registry=jobs_registry(),
        authorizer=lambda principal, resource, action: action == "read",
    )
    service.register(root.session)
    registry = JobRegistry(agents=lambda sid: root if sid == "root" else None)
    registry.attach_controller()
    client = TestClient(
        create_app(service, jobs=JobControlService(registry, service))
    )
    gate = threading.Event()
    job_id = registry.start(
        JobSpec(kind="t", label="x", owner="root", run=gated_producer(gate))
    )
    assert client.get("/api/harness/sessions/root/jobs").status_code == 200
    denied = client.post(f"/api/harness/sessions/root/jobs/{job_id}/kill")
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "ACCESS_DENIED"
    registry.dispose_all()


def test_kill_tolerates_record_removal_after_admission():
    root = FakeAgent("root")
    client, service, registry = make_world(root)
    gate = threading.Event()
    job_id = registry.start(
        JobSpec(kind="t", label="x", owner="root", run=gated_producer(gate))
    )
    original = registry.kill

    def kill_then_dispose(target, caller=None, reason=None):
        outcome = original(target, caller, reason)
        registry.dispose_owner(root)
        return outcome

    registry.kill = kill_then_dispose
    result = job_payload(
        client.post(f"/api/harness/sessions/root/jobs/{job_id}/kill")
    )
    assert result["outcome"] == "requested"
    assert result["job"] is None
