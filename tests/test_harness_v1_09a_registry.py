from __future__ import annotations

import threading
from concurrent.futures import Future

import pytest

from bookfriend.harness.jobs import (
    JobError,
    JobOutcome,
    JobOutputSource,
    JobRun,
    JobSourceRead,
    JobSpec,
    JobRegistry,
)
from bookfriend.harness.llm.cancel import CancelToken, CancelReason

from v1_09_helpers import (
    FakeAgent,
    buffer_source,
    collect_events,
    events_of,
    failing_source,
    gated_producer,
    instant_producer,
    wait_until,
)


def make_registry(agents=None, **kwargs):
    registry = JobRegistry(agents=agents, **kwargs)
    registry.attach_controller()
    return registry


def spec(run, *, owner=None, **kwargs):
    return JobSpec(kind="test", label="label text", run=run, owner=owner, **kwargs)


def test_start_requires_a_controller():
    registry = JobRegistry()
    with pytest.raises(JobError) as caught:
        registry.start(spec(instant_producer()))
    assert caught.value.code == "JOB_CONTROLLER_UNAVAILABLE"


def test_start_validates_kind_label_and_limit():
    registry = make_registry()
    for bad in (
        JobSpec(kind="", label="x", run=instant_producer()),
        JobSpec(kind="t", label="", run=instant_producer()),
        JobSpec(kind="t", label="x", run=instant_producer(), output_limit_bytes=0),
    ):
        with pytest.raises(ValueError):
            registry.start(bad)


def test_owner_resolution_errors():
    registry = make_registry()
    with pytest.raises(JobError) as caught:
        registry.start(spec(instant_producer(), owner="root"))
    assert caught.value.code == "JOB_OWNER_REGISTRY_UNAVAILABLE"

    resolved = make_registry(agents=lambda _sid: None)
    with pytest.raises(JobError) as caught:
        resolved.start(spec(instant_producer(), owner="root"))
    assert caught.value.code == "JOB_OWNER_NOT_LIVE"


def test_registration_records_durable_event_and_staged_output():
    agent = FakeAgent("root")
    registry = make_registry(agents=lambda sid: agent if sid == "root" else None)
    job_id = registry.start(
        spec(
            instant_producer(chunks=(("hello ", None),), progress="1/2", staged=True),
            owner="root",
        )
    )
    registered = events_of(agent.session, "job/registered")
    assert len(registered) == 1
    data = registered[0].data
    assert data["jobId"] == job_id
    assert data["owner"] == "root"
    assert data["kind"] == "test"
    assert data["label"] == "label text"
    view = registry.get(job_id, "root")
    assert view.output_total == 6


def test_foreign_session_cannot_read_or_control():
    agent = FakeAgent("root")
    registry = make_registry(agents=lambda sid: agent if sid == "root" else None)
    gate = threading.Event()
    job_id = registry.start(spec(gated_producer(gate), owner="root"))
    try:
        with pytest.raises(JobError) as caught:
            registry.get(job_id, "intruder")
        assert caught.value.code == "JOB_FOREIGN_SESSION"
        assert registry.list("intruder") == []
        assert registry.list("root")[0].id == job_id
        with pytest.raises(JobError):
            registry.kill(job_id, "intruder")
    finally:
        gate.set()
        wait_until(lambda: registry.get(job_id, "root").status == "completed")


def test_concurrency_limit_per_owner():
    agent = FakeAgent("root")
    registry = make_registry(
        agents=lambda sid: agent if sid == "root" else None,
        max_concurrent_per_owner=2,
    )
    gate_a = threading.Event()
    gate_b = threading.Event()
    ids = [
        registry.start(spec(gated_producer(gate_a), owner="root")),
        registry.start(spec(gated_producer(gate_b), owner="root")),
    ]
    try:
        with pytest.raises(JobError) as caught:
            registry.start(spec(gated_producer(threading.Event()), owner="root"))
        assert caught.value.code == "JOB_LIMIT_REACHED"
    finally:
        gate_a.set()
        gate_b.set()
        for job_id in ids:
            wait_until(lambda: registry.get(job_id, "root").status == "completed")


def test_kill_requests_cancellation_then_settles_killed_with_reason():
    agent = FakeAgent("root")
    registry = make_registry(agents=lambda sid: agent if sid == "root" else None)
    events = collect_events(registry)
    gate = threading.Event()
    job_id = registry.start(
        spec(
            gated_producer(
                gate,
                outcome=JobOutcome(status="completed"),
                kill_outcome=JobOutcome(
                    status="killed", detail="exit code: 3", exit_code=3
                ),
            ),
            owner="root",
        )
    )
    assert registry.kill(job_id, "root", "no longer needed") == "requested"
    wait_until(lambda: registry.get(job_id, "root").status == "killed")
    view = registry.get(job_id, "root")
    assert view.detail == "exit code: 3; no longer needed"
    assert view.exit_code == 3
    assert [event["type"] for event in events][:3] == [
        "registered",
        "stopping",
        "settled",
    ]
    settled = events_of(agent.session, "job/settled")[0]
    assert settled.data["status"] == "killed"
    assert settled.data["cause"] == "kill"
    assert settled.data["detail"] == "exit code: 3; no longer needed"
    assert registry.kill(job_id, "root") == "already-finished"


def test_first_terminal_wins_over_late_producer():
    agent = FakeAgent("root")
    registry = make_registry(agents=lambda sid: agent if sid == "root" else None)
    gate = threading.Event()
    late_done = threading.Event()
    done_future: Future[JobOutcome] = Future()

    def run(_handle):
        def work() -> None:
            gate.wait(5)
            if not done_future.done():
                done_future.set_result(JobOutcome(status="completed"))
            late_done.set()

        threading.Thread(target=work, daemon=True).start()

        def cancel(_reason):
            raise RuntimeError("cannot stop")

        return JobRun(done=done_future, cancel=cancel)

    registry.start(spec(run, owner="root"))
    registry.dispose_owner(agent)
    gate.set()
    assert late_done.wait(5)
    settled = events_of(agent.session, "job/settled")
    assert len(settled) == 1
    assert settled[0].data["status"] == "failed"
    assert settled[0].data["cause"] == "teardown"
    assert settled[0].data["producerReported"] is False


def test_producer_rejection_settles_failed():
    agent = FakeAgent("root")
    registry = make_registry(agents=lambda sid: agent if sid == "root" else None)
    job_id = registry.start(
        spec(instant_producer(reject=RuntimeError("boom")), owner="root")
    )
    wait_until(lambda: registry.get(job_id, "root").status == "failed")
    settled = events_of(agent.session, "job/settled")[0]
    assert settled.data["producerReported"] is False
    assert "boom" in settled.data["detail"]


def test_wait_timeout_returns_running_view_and_settlement_reports_awaited():
    agent = FakeAgent("root")
    registry = make_registry(agents=lambda sid: agent if sid == "root" else None)
    events = collect_events(registry)
    gate = threading.Event()
    job_id = registry.start(spec(gated_producer(gate), owner="root"))
    view = registry.wait(job_id, 20, "root")
    assert view.status == "running"
    result: list = []
    waiter = threading.Thread(
        target=lambda: result.append(registry.wait(job_id, 5000, "root"))
    )
    waiter.start()
    wait_until(lambda: bool(registry._store[job_id].waiters))
    gate.set()
    waiter.join(timeout=5)
    assert result[0].status == "completed"
    settled = [event for event in events if event["type"] == "settled"][0]
    assert settled["awaited"] is True


def test_wait_aborts_on_caller_cancel():
    agent = FakeAgent("root")
    registry = make_registry(agents=lambda sid: agent if sid == "root" else None)
    gate = threading.Event()
    job_id = registry.start(spec(gated_producer(gate), owner="root"))
    token = CancelToken()
    outcome: list[BaseException] = []

    def wait() -> None:
        try:
            registry.wait(job_id, 5000, "root", token)
        except BaseException as error:
            outcome.append(error)

    waiter = threading.Thread(target=wait)
    waiter.start()
    wait_until(lambda: bool(registry._store[job_id].waiters))
    token.cancel(CancelReason.USER)
    waiter.join(timeout=5)
    assert isinstance(outcome[0], JobError)
    assert outcome[0].name == "AbortError"
    gate.set()
    wait_until(lambda: registry.get(job_id, "root").status == "completed")


def test_read_consumes_cursor_and_delivers_result_once():
    agent = FakeAgent("root")
    registry = make_registry(agents=lambda sid: agent if sid == "root" else None)
    job_id = registry.start(
        spec(
            instant_producer(
                chunks=(("one", None), ("two", None)),
                outcome=JobOutcome(status="completed", result="RESULT"),
                staged=True,
            ),
            owner="root",
        )
    )
    wait_until(lambda: registry.get(job_id, "root").status == "completed")
    first = registry.read(job_id, "root")
    assert "".join(chunk.text for chunk in first.chunks) == "onetwo"
    assert first.result == "RESULT"
    second = registry.read(job_id, "root")
    assert second.chunks == ()
    assert second.result is None


def test_settlement_keeps_unread_bytes_then_trims_to_settled_cap():
    agent = FakeAgent("root")
    registry = make_registry(
        agents=lambda sid: agent if sid == "root" else None,
        retain_bytes=1024,
        settled_retain_bytes=8,
    )
    job_id = registry.start(
        spec(
            instant_producer(
                chunks=(("0123456789", None),),
                outcome=JobOutcome(status="completed"),
                staged=True,
            ),
            owner="root",
        )
    )
    wait_until(lambda: registry.get(job_id, "root").status == "completed")
    first = registry.read(job_id, "root")
    assert "".join(chunk.text for chunk in first.chunks) == "0123456789"
    later = registry.read_at(job_id, 0, "root")
    assert later.lossy is True
    assert "".join(chunk.text for chunk in later.chunks) == "23456789"


def test_pump_drains_sources_before_settlement():
    agent = FakeAgent("root")
    registry = make_registry(
        agents=lambda sid: agent if sid == "root" else None,
        pump_poll_ms=5,
    )
    job_id = registry.start(
        spec(
            instant_producer(outcome=JobOutcome(status="completed")),
            owner="root",
            output=(buffer_source("pumped"),),
        )
    )
    wait_until(lambda: registry.get(job_id, "root").status == "completed")
    read = registry.read(job_id, "root")
    assert "".join(chunk.text for chunk in read.chunks) == "pumped"


def test_failing_source_is_contained_and_job_settles():
    agent = FakeAgent("root")
    registry = make_registry(
        agents=lambda sid: agent if sid == "root" else None,
        pump_poll_ms=5,
    )
    job_id = registry.start(
        spec(
            instant_producer(outcome=JobOutcome(status="completed")),
            owner="root",
            output=(failing_source(),),
        )
    )
    wait_until(lambda: registry.get(job_id, "root").status == "completed")
    read = registry.read(job_id, "root")
    assert read.chunks == ()


def test_dispose_owner_cancels_awaits_and_removes():
    agent = FakeAgent("root")
    registry = make_registry(agents=lambda sid: agent if sid == "root" else None)
    events = collect_events(registry)
    gate = threading.Event()
    job_id = registry.start(spec(gated_producer(gate), owner="root"))
    registry.dispose_owner(agent)
    assert registry.list("root") == []
    kinds = [event["type"] for event in events]
    assert kinds[-1] == "removed"
    assert "stopping" in kinds and "settled" in kinds
    settled = events_of(agent.session, "job/settled")[0]
    assert settled.data["cause"] == "teardown"
    assert settled.data["jobId"] == job_id


def test_recover_marks_orphaned_registrations():
    agent = FakeAgent("root")
    session = agent.session
    session.append(
        "job/registered",
        {
            "jobId": "orphan-1",
            "owner": "root",
            "kind": "test",
            "label": "lost",
            "startedAt": 1,
        },
    )
    session.append(
        "job/registered",
        {
            "jobId": "paired-1",
            "owner": "root",
            "kind": "test",
            "label": "done",
            "startedAt": 1,
        },
    )
    session.append(
        "job/settled",
        {
            "jobId": "paired-1",
            "owner": "root",
            "kind": "test",
            "label": "done",
            "startedAt": 1,
            "finishedAt": 2,
            "status": "completed",
            "cause": "producer",
            "producerReported": True,
        },
    )
    registry = JobRegistry()
    assert registry.recover(session) == 1
    settled = [e.data for e in events_of(session, "job/settled")]
    orphan = [data for data in settled if data["jobId"] == "orphan-1"][0]
    assert orphan["status"] == "failed"
    assert orphan["cause"] == "teardown"
    assert orphan["producerReported"] is False
    assert orphan["detail"].startswith("orphaned:")
    assert registry.recover(session) == 0


def test_settlement_trims_to_settled_cap_after_cursor_consumed():
    agent = FakeAgent("root")
    registry = make_registry(
        agents=lambda sid: agent if sid == "root" else None,
        settled_retain_bytes=8,
    )
    gate = threading.Event()
    job_id = registry.start(
        spec(gated_producer(gate, chunks=(("0123456789", None),)), owner="root")
    )
    wait_until(lambda: registry.get(job_id, "root").output_total == 10)
    consumed = registry.read(job_id, "root")
    assert "".join(chunk.text for chunk in consumed.chunks) == "0123456789"
    gate.set()
    wait_until(lambda: registry.get(job_id, "root").status == "completed")
    view = registry.get(job_id, "root")
    assert view.output_earliest == 2
    assert "".join(chunk.text for chunk in registry.read_at(job_id, 0, "root").chunks) == "23456789"


def test_pump_final_drain_captures_late_bytes():
    agent = FakeAgent("root")
    registry = make_registry(
        agents=lambda sid: agent if sid == "root" else None,
        pump_poll_ms=500,
    )
    calls = {"n": 0}

    def read(from_byte: int) -> JobSourceRead:
        calls["n"] += 1
        if calls["n"] == 1:
            return JobSourceRead(text="", next_offset=0)
        return JobSourceRead(text="late bytes", next_offset=10)

    gate = threading.Event()
    job_id = registry.start(
        spec(
            gated_producer(gate, outcome=JobOutcome(status="completed")),
            owner="root",
            output=(JobOutputSource(read=read, channel=None),),
        )
    )
    wait_until(lambda: calls["n"] >= 1, label="first pump drain")
    gate.set()
    wait_until(lambda: registry.get(job_id, "root").status == "completed")
    read_all = registry.read(job_id, "root")
    assert "".join(chunk.text for chunk in read_all.chunks) == "late bytes"


def test_starter_may_join_its_producer():
    agent = FakeAgent("root")
    registry = make_registry(agents=lambda sid: agent if sid == "root" else None)

    def run(handle):
        done: Future[JobOutcome] = Future()

        def work() -> None:
            handle.append("joined before commit")
            done.set_result(JobOutcome(status="completed"))

        thread = threading.Thread(target=work)
        thread.start()
        thread.join(1.0)
        assert not thread.is_alive()

        return JobRun(done=done, cancel=lambda _reason: None)

    job_id = registry.start(spec(run, owner="root"))
    wait_until(lambda: registry.get(job_id, "root").status == "completed")


def test_capacity_counts_in_flight_starts():
    agent = FakeAgent("root")
    registry = make_registry(
        agents=lambda sid: agent if sid == "root" else None,
        max_concurrent_per_owner=2,
    )
    entered = threading.Condition()
    state = {"n": 0}
    release = threading.Event()

    def make_run():
        def run(_handle):
            with entered:
                state["n"] += 1
                entered.notify_all()
            assert release.wait(5)
            done: Future[JobOutcome] = Future()
            done.set_result(JobOutcome(status="completed"))
            return JobRun(done=done, cancel=lambda _reason: None)

        return run

    def starter():
        registry.start(spec(make_run(), owner="root"))

    threads = [threading.Thread(target=starter) for _ in range(2)]
    for thread in threads:
        thread.start()
    with entered:
        assert entered.wait_for(lambda: state["n"] == 2, timeout=5)
    with pytest.raises(JobError) as caught:
        registry.start(spec(make_run(), owner="root"))
    assert caught.value.code == "JOB_LIMIT_REACHED"
    release.set()
    for thread in threads:
        thread.join(timeout=5)


def test_start_racing_dispose_owner_is_rejected():
    agent = FakeAgent("root")
    registry = make_registry(agents=lambda sid: agent if sid == "root" else None)
    entered = threading.Event()
    release = threading.Event()
    cancelled: list[str | None] = []

    def run(_handle):
        entered.set()
        assert release.wait(5)
        done: Future[JobOutcome] = Future()
        done.set_result(JobOutcome(status="completed"))
        return JobRun(done=done, cancel=lambda reason: cancelled.append(reason))

    outcome: list[BaseException] = []

    def starter():
        try:
            registry.start(spec(run, owner="root"))
        except BaseException as error:
            outcome.append(error)

    thread = threading.Thread(target=starter)
    thread.start()
    assert entered.wait(5)
    registry.dispose_owner(agent)
    release.set()
    thread.join(timeout=5)
    assert isinstance(outcome[0], JobError)
    assert outcome[0].code == "JOB_OWNER_NOT_LIVE"
    assert cancelled
    assert registry.list("root") == []


def test_reservation_held_at_commit_entry(monkeypatch):
    agent = FakeAgent("root")
    registry = make_registry(
        agents=lambda sid: agent if sid == "root" else None,
        max_concurrent_per_owner=1,
    )
    observed: list[dict] = []
    original = registry._commit_job

    def commit_probe(**kwargs):
        observed.append(dict(registry._starting))
        return original(**kwargs)

    monkeypatch.setattr(registry, "_commit_job", commit_probe)
    registry.start(spec(instant_producer(), owner="root"))
    assert observed
    assert sum(observed[0].values()) == 1


def test_dispose_all_marks_disposed_before_waiting():
    agent = FakeAgent("root")
    registry = make_registry(agents=lambda sid: agent if sid == "root" else None)
    gate = threading.Event()

    def run(_handle):
        done: Future[JobOutcome] = Future()

        def work() -> None:
            gate.wait(5)
            done.set_result(JobOutcome(status="completed"))

        threading.Thread(target=work, daemon=True).start()
        return JobRun(done=done, cancel=lambda _reason: None)

    registry.start(spec(run, owner="root"))
    thread = threading.Thread(target=registry.dispose_all)
    thread.start()
    wait_until(lambda: registry._disposed, label="disposed flag set")
    with pytest.raises(JobError) as caught:
        registry.start(spec(instant_producer(), owner="root"))
    assert caught.value.code == "JOB_DISPOSED"
    gate.set()
    thread.join(timeout=5)
    assert registry.list("root") == []
