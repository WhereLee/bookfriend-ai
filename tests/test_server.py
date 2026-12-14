from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from bookfriend.knowledge import (
    KnowledgeStore,
    PriorVersion,
    ProbeCase,
    WikiEntry,
)
from bookfriend.library import Library
from bookfriend import server


def make_client(tmp_path: Path, monkeypatch: Any) -> TestClient:
    monkeypatch.setattr(server, "library", Library(tmp_path / "library"))
    monkeypatch.setattr(server, "LIBRARY_ROOT", tmp_path / "library")
    monkeypatch.setenv("BOOKFRIEND_AUTO_PROFILE", "off")
    return TestClient(server.app)


def upload_book(client: TestClient) -> dict[str, Any]:
    response = client.post(
        "/api/books",
        files={
            "file": (
                "测试小说.txt",
                "第一章 开端\n张三走进房间。\n第二章 转折\n李四离开。\n".encode(
                    "utf-8"
                ),
                "text/plain",
            )
        },
        data={"title": "测试小说", "author": "某人"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_book_cache_reuses_one_reader_per_fingerprint(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    client = make_client(tmp_path, monkeypatch)
    book = upload_book(client)
    record = server.library.get(book["id"])
    assert record is not None

    first = server._book_for(record)
    second = server._book_for(record)

    assert first is second


def test_health_reports_setup_state(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    client = make_client(tmp_path, monkeypatch)
    data = client.get("/api/health").json()

    assert data["ok"] is True
    assert data["model"]
    assert isinstance(data["api_key_configured"], bool)
    assert isinstance(data["web_built"], bool)
    assert data["library"].endswith("library")


def test_upload_book_and_list(tmp_path: Path, monkeypatch: Any) -> None:
    client = make_client(tmp_path, monkeypatch)
    book = upload_book(client)

    assert book["title"] == "测试小说"
    assert book["chapter_count"] == 2
    books = client.get("/api/books").json()
    assert any(item["id"] == book["id"] for item in books)
    detail = client.get(f"/api/books/{book['id']}").json()
    assert detail["book"]["status"] == "ready"
    assert len(detail["chapters"]) == 2


def test_knowledge_action_endpoints_are_wired(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    client = make_client(tmp_path, monkeypatch)
    book = upload_book(client)

    class FakeProvider:
        name = "fake"
        api_key = "test-key"
        max_output_tokens = 65536

    class FakeResult:
        def to_dict(self) -> dict[str, Any]:
            return {"status": "ok"}

    class FakeLibrarian:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def run(self, **kwargs: Any) -> FakeResult:
            return FakeResult()

    class FakeSelection:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def run(self, **kwargs: Any) -> FakeResult:
            return FakeResult()

    class FakeEval:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def run(self, **kwargs: Any) -> FakeResult:
            return FakeResult()

    monkeypatch.setattr(server, "get_provider_config", lambda provider: FakeProvider())
    monkeypatch.setattr(server, "make_client", lambda *args, **kwargs: object())
    monkeypatch.setattr(server, "LibrarianRunner", FakeLibrarian)
    monkeypatch.setattr(server, "PriorSelectionRunner", FakeSelection)
    monkeypatch.setattr(server, "EvalRunner", FakeEval)

    assert client.post(
        f"/api/books/{book['id']}/knowledge/consolidate",
        json={"max_entries": 1},
    ).json() == {"status": "ok"}
    assert client.post(
        f"/api/books/{book['id']}/knowledge/select-prior",
        json={"max_candidates": 1},
    ).json() == {"status": "ok"}
    assert client.post(
        f"/api/books/{book['id']}/knowledge/eval",
        json={"min_pass_rate": 0.8},
    ).json() == {"status": "ok"}


def test_knowledge_endpoints_read_wiki_priors_and_probes(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    client = make_client(tmp_path, monkeypatch)
    book = upload_book(client)
    record = server.library.get(book["id"])
    assert record is not None
    knowledge = KnowledgeStore(record.knowledge_root)
    knowledge.wiki.create(
        WikiEntry(
            id="wiki-1",
            book_id=record.id,
            page="一灯",
            claim="使用一阳指",
            sources=[
                {
                    "chapter": 1,
                    "start": 1,
                    "end": 2,
                    "quote": "张三走进房间。",
                }
            ],
        )
    )
    knowledge.wiki.promote("wiki-1")
    knowledge.wiki.create(
        WikiEntry(
            id="wiki-2",
            book_id=record.id,
            page="黄药师",
            claim="会弹指神通",
            sources=[
                {
                    "chapter": 1,
                    "start": 1,
                    "end": 2,
                    "quote": "张三走进房间。",
                }
            ],
        )
    )
    knowledge.priors.create(
        PriorVersion(
            id="prior-1",
            book_id=record.id,
            content="这是一段阅读先验。",
        )
    )
    knowledge.priors.promote("prior-1")
    knowledge.probes.create(
        ProbeCase(
            id="probe-1",
            book_id=record.id,
            question="张三做了什么？",
            expect={"must_include": ["张三"]},
        )
    )

    overview = client.get(
        f"/api/books/{book['id']}/knowledge/overview"
    ).json()
    assert overview["wiki"]["active"] == 1
    assert overview["priors"]["active"] == 1
    assert overview["active_prior"]["id"] == "prior-1"

    wiki = client.get(
        f"/api/books/{book['id']}/knowledge/wiki",
        params={"q": "一阳指"},
    ).json()
    assert wiki[0]["id"] == "wiki-1"
    promoted = client.post(
        f"/api/books/{book['id']}/knowledge/wiki/wiki-2/promote"
    )
    assert promoted.status_code == 200
    assert promoted.json()["status"] == "active"
    priors = client.get(
        f"/api/books/{book['id']}/knowledge/priors"
    ).json()
    assert priors[0]["id"] == "prior-1"
    probes = client.get(
        f"/api/books/{book['id']}/knowledge/probes"
    ).json()
    assert probes[0]["id"] == "probe-1"
    reports = client.get(
        f"/api/books/{book['id']}/knowledge/reports"
    ).json()
    assert reports == {"selection": None, "eval": None}


def test_journal_route_maps_session_errors(
    tmp_path: Path,
    monkeypatch: Any,
    caplog: Any,
) -> None:
    import logging

    from bookfriend.harness.session.types import (
        CorruptSessionError,
        SessionNotFoundError,
    )

    client = make_client(tmp_path, monkeypatch)

    def missing(session_id: str) -> dict:
        raise SessionNotFoundError(session_id)

    monkeypatch.setattr(server.production_harness, "journal_entries", missing)
    assert client.get("/api/sessions/gone/journal").status_code == 404

    def corrupt(session_id: str) -> dict:
        raise CorruptSessionError("bad log at C:/secret/book-1/session.jsonl")

    monkeypatch.setattr(server.production_harness, "journal_entries", corrupt)
    with caplog.at_level(logging.WARNING):
        response = client.get("/api/sessions/bad/journal")
    assert response.status_code == 500
    assert "C:/secret" not in response.text
    assert "bad log" not in response.text
    assert response.json()["detail"] == "session store is corrupted"
    assert any(record.exc_info for record in caplog.records)


def test_book_map_endpoint_reports_partial_summary_failure(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    client = make_client(tmp_path, monkeypatch)
    book = upload_book(client)

    class FakeModel:
        provider = "fake"

    class FakeProvider:
        api_key = "test-key"

    monkeypatch.setattr(server, "get_model", lambda _alias: FakeModel())
    monkeypatch.setattr(
        server, "get_provider_config", lambda _provider: FakeProvider()
    )
    monkeypatch.setattr(server, "make_client", lambda *a, **k: object())
    monkeypatch.setattr(server, "write_book_map", lambda *a, **k: None)
    monkeypatch.setattr(
        server,
        "build_book_map",
        lambda *a, **k: {
            "chapters": [{"seq": 1, "title": "第一章", "summary": "x"}],
            "characters": [],
            "scenes": [],
            "sample_chars": 10,
            "summary_batches": 1,
            "summary_error": "RuntimeError: summary batch down",
        },
    )
    response = client.post(
        f"/api/books/{book['id']}/book-map/build", json={}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "partial"
    assert body["summary_batches"] == 1
    assert "summary batch down" in body["summary_error"]
    assert body["chapters"] == 1
    assert "usage" in body

    monkeypatch.setattr(
        server,
        "build_book_map",
        lambda *a, **k: {
            "chapters": [],
            "characters": [],
            "scenes": [],
            "sample_chars": 0,
            "summary_batches": 0,
            "summary_error": "",
        },
    )
    ok = client.post(
        f"/api/books/{book['id']}/book-map/build", json={}
    ).json()
    assert ok["status"] == "ok"
    assert ok["summary_error"] == ""
    assert ok["summary_batches"] == 0
    assert {
        "status",
        "chapters",
        "characters",
        "scenes",
        "sample_chars",
        "summary_batches",
        "summary_error",
        "usage",
    } <= set(ok)


def test_knowledge_async_job_returns_legacy_payload(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    client = make_client(tmp_path, monkeypatch)
    book = upload_book(client)
    monkeypatch.setattr(
        server,
        "_do_eval",
        lambda _record, _payload: {"status": "insufficient", "runs": []},
    )
    response = client.post(
        f"/api/books/{book['id']}/knowledge/eval?async=1",
        json={},
    )
    assert response.status_code == 200, response.text
    started = response.json()
    assert started["status"] == "running"
    assert started["kind"] == "eval"
    assert started["job_id"]

    deadline = time.monotonic() + 5
    job: dict[str, Any] = started
    while time.monotonic() < deadline:
        job = client.get(
            f"/api/books/{book['id']}/knowledge/jobs/{started['job_id']}"
        ).json()
        if job["status"] != "running":
            break
        time.sleep(0.01)
    assert job["status"] == "succeeded"
    assert job["result"] == {"status": "insufficient", "runs": []}
    assert job["error"] == ""
    assert job["book_id"] == book["id"]

    missing = client.get(
        f"/api/books/{book['id']}/knowledge/jobs/job-missing"
    )
    assert missing.status_code == 404
    other = client.get(
        "/api/books/no-such-book/knowledge/jobs/job-missing"
    )
    assert other.status_code == 404


def test_server_probe_runner_is_the_harness_runner(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    from bookfriend.app.probe import HarnessProbeRunner

    client = make_client(tmp_path, monkeypatch)
    book = upload_book(client)
    record = server.library.get(book["id"])
    assert record is not None
    monkeypatch.setattr(server.production_harness, "provider", object())
    runner = server._make_probe_runner(
        record, reading_prior="先验正文", reading_prior_id="p1"
    )
    assert isinstance(runner, HarnessProbeRunner)
    assert runner.prior_text == "先验正文"
    assert runner.prior_id == "p1"


def test_knowledge_async_job_conflicts_and_failure_detail(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    import threading

    client = make_client(tmp_path, monkeypatch)
    book = upload_book(client)
    gate = threading.Event()

    def slow(_record, _payload):
        gate.wait(timeout=5)
        return {"status": "passed"}

    monkeypatch.setattr(server, "_do_eval", slow)
    first = client.post(
        f"/api/books/{book['id']}/knowledge/eval?async=1", json={}
    )
    assert first.status_code == 200, first.text
    started = first.json()
    conflict = client.post(
        f"/api/books/{book['id']}/knowledge/eval?async=1", json={}
    )
    assert conflict.status_code == 409
    gate.set()
    deadline = time.monotonic() + 5
    job: dict[str, Any] = started
    while time.monotonic() < deadline:
        job = client.get(
            f"/api/books/{book['id']}/knowledge/jobs/{started['job_id']}"
        ).json()
        if job["status"] != "running":
            break
        time.sleep(0.01)
    assert job["status"] == "succeeded"
    assert job["created_at"] == started["created_at"]
    again = client.get(
        f"/api/books/{book['id']}/knowledge/jobs/{started['job_id']}"
    ).json()
    assert again["result"] == job["result"]

    from fastapi import HTTPException

    def bad(_record, _payload):
        raise HTTPException(status_code=400, detail="评测参数不对")

    monkeypatch.setattr(server, "_do_eval", bad)
    failed = client.post(
        f"/api/books/{book['id']}/knowledge/eval?async=1", json={}
    )
    assert failed.status_code == 200
    failed_id = failed.json()["job_id"]
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        payload = client.get(
            f"/api/books/{book['id']}/knowledge/jobs/{failed_id}"
        ).json()
        if payload["status"] != "running":
            break
        time.sleep(0.01)
    assert payload["status"] == "failed"
    assert payload["error"] == "评测参数不对"


def test_knowledge_async_job_limit_maps_to_429(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    from bookfriend.harness.jobs import JobError

    client = make_client(tmp_path, monkeypatch)
    book = upload_book(client)

    def limited(**_kwargs):
        raise JobError("too many", "JOB_LIMIT_REACHED")

    monkeypatch.setattr(server._knowledge_jobs, "submit", limited)
    for _ in range(2):
        response = client.post(
            f"/api/books/{book['id']}/knowledge/eval?async=1", json={}
        )
        assert response.status_code == 429


def test_knowledge_async_submit_failure_releases_busy_flag(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    client = make_client(tmp_path, monkeypatch)
    book = upload_book(client)
    attempts: list[None] = []

    def boom(**_kwargs):
        attempts.append(None)
        raise RuntimeError("thread pool exhausted")

    monkeypatch.setattr(server._knowledge_jobs, "submit", boom)
    for _ in range(2):
        response = client.post(
            f"/api/books/{book['id']}/knowledge/eval?async=1", json={}
        )
        assert response.status_code == 500
    assert len(attempts) == 2
