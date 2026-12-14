from __future__ import annotations

from bookfriend.harness.api.contract import EXTENSIONS, snapshot_contract
from bookfriend.harness.jobs import JobCatalogProjection, JobRegistry, JobSpec, jobs_registry
from bookfriend.harness.session import Session, SessionHeader

from v1_09_helpers import FakeAgent, instant_producer, wait_until


def registered(job_id="job-1", started=10):
    return (
        "job/registered",
        {
            "jobId": job_id,
            "owner": "root",
            "kind": "stats",
            "label": "count chapter 3",
            "startedAt": started,
        },
    )


def settled(job_id="job-1", status="completed", cause="producer", detail=None, finished=20):
    return (
        "job/settled",
        {
            "jobId": job_id,
            "owner": "root",
            "kind": "stats",
            "label": "count chapter 3",
            "startedAt": 10,
            "finishedAt": finished,
            "status": status,
            "cause": cause,
            "producerReported": status != "failed" or cause != "teardown",
            "detail": detail,
        },
    )


def fold(events, inherited=0):
    projection = JobCatalogProjection()
    session = Session(SessionHeader(id="root", created_at=1))
    state = projection.init(session.header, inherited)
    for kind, data in events:
        seq = session.seq + 1
        session.append(kind, data)
        state = projection.apply(state, session.events[seq - 1])
    return projection.view(state)


def test_registered_row_is_running_then_settled():
    view = fold([registered()])
    assert view["jobs"][0]["status"] == "running"
    assert view["jobs"][0]["jobId"] == "job-1"
    view = fold([registered(), settled(detail="exit code: 0")])
    row = view["jobs"][0]
    assert row["status"] == "completed"
    assert row["finishedAt"] == 20
    assert row["cause"] == "producer"
    assert row["detail"] == "exit code: 0"


def test_first_settlement_wins_over_late_duplicate():
    view = fold(
        [
            registered(),
            settled(status="failed", cause="kill", detail="first"),
            settled(status="completed", cause="producer", detail="second"),
        ]
    )
    row = view["jobs"][0]
    assert row["status"] == "failed"
    assert row["detail"] == "first"


def test_duplicate_registration_is_ignored():
    session = Session(SessionHeader(id="root", created_at=1))
    projection = JobCatalogProjection()
    state = projection.init(session.header, 0)
    session.append(*registered(started=10))
    state = projection.apply(state, session.events[0])
    session.append(
        "job/registered",
        {
            "jobId": "job-1",
            "owner": "root",
            "kind": "stats",
            "label": "second registration",
            "startedAt": 99,
        },
    )
    state = projection.apply(state, session.events[1])
    view = projection.view(state)
    assert len(view["jobs"]) == 1
    assert view["jobs"][0]["startedAt"] == 10
    assert view["jobs"][0]["label"] == "count chapter 3"


def test_settlement_of_unknown_job_is_ignored():
    view = fold([settled(job_id="ghost")])
    assert view["jobs"] == []


def test_inherited_events_are_pre_fold_history():
    session = Session(SessionHeader(id="root", created_at=1))
    session.append(*registered())
    projection = JobCatalogProjection()
    state = projection.init(session.header, 1)
    state = projection.apply(state, session.events[0])
    assert projection.view(state)["jobs"] == []


def test_registry_events_fold_into_the_catalog():
    agent = FakeAgent("root")
    registry = JobRegistry(agents=lambda sid: agent if sid == "root" else None)
    registry.attach_controller()
    job_id = registry.start(
        JobSpec(kind="stats", label="x", owner="root", run=instant_producer())
    )
    wait_until(lambda: registry.get(job_id, "root").status == "completed")
    projection = JobCatalogProjection()
    state = projection.init(agent.session.header, agent.session.inherited_event_count)
    for event in agent.session.events:
        state = projection.apply(state, event)
    row = projection.view(state)["jobs"][0]
    assert row["jobId"] == job_id
    assert row["status"] == "completed"
    assert row["cause"] == "producer"


def test_jobs_registry_includes_catalog_and_contract_entry():
    registry = jobs_registry()
    keys = {projection.key for projection in registry.projections}
    assert "jobCatalog" in keys
    assert {"subagentCatalog", "subagentRun", "transcript"} <= keys
    assert EXTENSIONS["jobs"]["stateVersion"] == 1
    assert EXTENSIONS["jobs"]["keys"] == ["jobCatalog"]
    session = Session(SessionHeader(id="root", created_at=1))
    session.append(*registered())
    snapshot = snapshot_contract(
        session_id="root",
        seq=session.seq,
        header=session.header.to_record(),
        registry=registry,
        views=registry.snapshot(session),
    )
    entry = snapshot["projections"]["jobCatalog"]
    assert entry["stateVersion"] == 1
    assert entry["viewSchema"] == "jobCatalog.v1"
    assert entry["value"]["jobs"][0]["status"] == "running"


def test_settlement_before_registration_is_applied_when_row_lands():
    view = fold([settled(detail="early"), registered()])
    assert len(view["jobs"]) == 1
    row = view["jobs"][0]
    assert row["jobId"] == "job-1"
    assert row["status"] == "completed"
    assert row["finishedAt"] == 20
    assert row["cause"] == "producer"
    assert row["detail"] == "early"
    assert row["label"] == "count chapter 3"


def test_first_settlement_wins_even_when_it_precedes_registration():
    view = fold(
        [
            settled(status="failed", cause="kill", detail="first"),
            settled(status="completed", cause="producer", detail="second"),
            registered(),
        ]
    )
    row = view["jobs"][0]
    assert row["status"] == "failed"
    assert row["detail"] == "first"
