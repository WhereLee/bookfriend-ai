from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from fastapi import APIRouter
from fastapi.testclient import TestClient

from bookfriend.harness.domain import DomainPack
from bookfriend.harness.session import JsonlSessionPersistence, Session, SessionHeader
from bookfriend.harness.session.types import SessionNotFoundError
from bookfriend.local.errors import LocalError, LocalValidationError
from bookfriend.local.features import LocalFeature
from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.server import LocalServer, create_app
from bookfriend.novel.errors import NovelError
from bookfriend.novel_app.errors import novel_error_payload
from bookfriend.novel_app.feature import build_novel_feature
from support.local import (free_port, local_settings, make_novel_runtime, make_runtime)

BASE = "http://127.0.0.1:8000"


class _Policy:
    def __init__(self) -> None:
        self.seen: list[dict] = []

    def prepare_metadata(self, metadata):
        self.seen.append(dict(metadata))
        return {**metadata, "mode": "regular", "extra": True}

    def tool_filter(self, header):
        return ("keep",) if header.metadata.get("mode") == "regular" else None

    def view_fields(self, header):
        return {
            "id": "squatted",
            "status": "bad",
            "mode": header.metadata.get("mode"),
            "tag": "feature",
        }


def test_policy_metadata_view_and_tool_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = _Policy()
    runtime, _adapter = make_runtime(tmp_path / "policy", session_policy=policy)
    try:
        source = {"x": 1}
        view = runtime.create_session("T", metadata=source)
        assert source == {"x": 1}
        assert view["title"] == "T" and view["id"] != "squatted"
        assert view["status"] == "idle" and view["mode"] == "regular"
        assert view["tag"] == "feature"
        header = runtime._states[view["id"]].handle.session.header
        assert header.metadata == {"x": 1, "mode": "regular", "extra": True, "title": "T"}
        assert runtime._states[view["id"]].agent.options.tool_filter == ("keep",)
        summary = runtime.list_sessions()[0]
        assert summary["id"] == view["id"] and summary["tag"] == "feature"
        assert summary["status"] == "idle"
        with pytest.raises(LocalValidationError):
            runtime.create_session(metadata={"bad": float("nan")})
        with pytest.raises(LocalValidationError):
            runtime.create_session(metadata=["not", "object"])  # type: ignore[arg-type]
    finally:
        runtime.close()
    settings = local_settings(tmp_path / "composition")
    feature = build_novel_feature(settings)
    plain = LocalRuntime(settings)
    try:
        with pytest.raises(ValueError, match="domain"):
            create_app(plain, features=(feature,))
    finally:
        plain.close()
    no_policy = LocalRuntime(settings, domains=feature.domains)
    try:
        with pytest.raises(ValueError, match="policy"):
            create_app(no_policy, features=(feature,))
    finally:
        no_policy.close()
    router_a = APIRouter()
    router_b = APIRouter()
    @router_a.get("/feature-x")
    def _a() -> dict:
        return {}
    @router_b.get("/feature-x")
    def _b() -> dict:
        return {}
    cases = [
        (LocalFeature("dup"), LocalFeature("dup")),
        (LocalFeature("d1", domains=(DomainPack(id="same"),)), LocalFeature("d2", domains=(DomainPack(id="same"),))),
        (LocalFeature("p1", session_policy=_Policy()), LocalFeature("p2", session_policy=_Policy())),
        (LocalFeature("r1", routers=(router_a,)), LocalFeature("r2", routers=(router_b,))),
        (LocalFeature("b1", body_limit_overrides={"/x": 1}), LocalFeature("b2", body_limit_overrides={"/x": 2})),
    ]
    for left, right in cases:
        with pytest.raises(ValueError):
            create_app(settings=settings, features=(left, right))
    core_router = APIRouter()
    @core_router.get("/api/sessions")
    def _core() -> dict:
        return {}
    with pytest.raises(ValueError, match="conflicts"):
        create_app(settings=settings, features=(LocalFeature("core", routers=(core_router,)),))
    app = create_app(settings=settings, features=(feature,))
    try:
        with TestClient(app, base_url=BASE) as client:
            assert client.get("/api/novel/books").status_code == 200
    finally:
        app.state.runtime.close()
    runtime, _adapter, feature = make_novel_runtime(tmp_path / "data", [])
    try:
        with TestClient(create_app(runtime, features=(feature,)), base_url=BASE) as client:
            upload = client.post(
                "/api/novel/import",
                params={"filename": "a.txt"},
                content="第一章 初遇\n甲\n第二章 重逢\n乙\n".encode("utf-8"),
                headers={"content-type": "application/octet-stream"},
            )
            assert upload.status_code == 200
            book_id = upload.json()["book"]["id"]
            library = feature.session_policy.library
            assert [item["id"] for item in library.list_books()] == [book_id]
            tool = runtime.tools.get("list_books")
            assert tool is not None
            tool_result = tool.execute({}, SimpleNamespace(agent=None))
            assert [item["id"] for item in tool_result["books"]] == [book_id]
            meta = client.post(
                "/api/sessions",
                json={"title": "meta", "metadata": {"bookId": book_id, "tag": "meta"}},
            )
            assert meta.status_code == 201, meta.text
            meta_id = meta.json()["id"]
            assert meta.json()["bookId"] == book_id and "mode" not in meta.json()
            legacy = client.post(
                "/api/sessions",
                json={"title": "legacy", "bookId": book_id, "tag": "legacy"},
            )
            assert legacy.status_code == 201, legacy.text
            assert legacy.json()["bookId"] == book_id and "mode" not in legacy.json()
            listed = {item["id"]: item for item in client.get("/api/sessions").json()["sessions"]}
            assert listed[meta_id]["bookId"] == book_id and "mode" not in listed[meta_id]
            conflict = client.post(
                "/api/sessions",
                json={"title": "bad", "metadata": {"tag": "meta"}, "tag": "legacy"},
            )
            assert conflict.status_code == 400
            body = conflict.json()
            assert body["error"]["code"] == "INVALID_REQUEST"
            assert body["detail"] == body["error"]["message"]
            assert body["error"]["retryable"] is False
            for payload in (
                {"title": "bad", "metadata": {"x": 1}, "x": True},
                {"title": "bad", "metadata": {"x": True}, "x": 1},
                {"title": "bad", "metadata": {"x": 1}, "x": 1.0},
                {"title": "bad", "metadata": {"x": {"a": 1}}, "x": {"a": True}},
            ):
                strict = client.post("/api/sessions", json=payload)
                assert strict.status_code == 400, strict.text
                assert strict.json()["error"]["code"] == "INVALID_REQUEST"
            same = client.post(
                "/api/sessions",
                json={
                    "title": "same",
                    "metadata": {"x": {"a": 1, "b": [True, 2]}, "y": 1},
                    "x": {"b": [True, 2], "a": 1},
                    "y": 1,
                },
            )
            assert same.status_code == 201, same.text
            stored = runtime._states[same.json()["id"]].handle.session.header.metadata
            assert stored["x"] == {"a": 1, "b": [True, 2]}
            assert stored["x"]["b"][0] is True and type(stored["y"]) is int
            chapter = tmp_path / "data" / "novel" / "library" / book_id / "chapters" / "0001.txt"
            original = chapter.read_text(encoding="utf-8")
            chapter.write_text("", encoding="utf-8")
            corrupt = client.post("/api/sessions", json={"title": "corrupt", "bookId": book_id})
            assert corrupt.status_code == 400 and corrupt.json()["error"]["code"] == "INVALID_REQUEST"
            chapter.write_text(original, encoding="utf-8")
            missing = client.post(
                "/api/sessions", json={"title": "missing", "bookId": "no-such-book"}
            )
            assert missing.status_code == 404
            assert missing.json()["error"]["code"] == "BOOK_NOT_FOUND"
            legacy_mode = client.post(
                "/api/sessions", json={"title": "old-mode", "mode": "research"}
            )
            assert legacy_mode.status_code == 201
            assert "mode" not in legacy_mode.json()
            assert "mode" not in runtime._states[legacy_mode.json()["id"]].handle.session.header.metadata
        storage = novel_error_payload(NovelError("STORAGE_ERROR", "raw"))
        assert storage["detail"] == storage["error"]["message"] == "本地存储操作失败，请稍后重试。"
        assert storage["error"]["retryable"] is True
        prompt = novel_error_payload(NovelError("NEEDS_CHAPTER_FORMAT", "bad", prompt="第一章"))
        assert prompt["error"]["prompt"] == "第一章"
        assert prompt["error"]["retryable"] is False
        plain = novel_error_payload(NovelError("BOOK_NOT_FOUND", "missing"))
        assert "prompt" not in plain["error"]
    finally:
        runtime.close()
    runtime, _adapter = make_runtime(tmp_path)
    port = free_port()
    config = uvicorn.Config(
        create_app(runtime),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = LocalServer(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 8.0
    try:
        while time.monotonic() < deadline:
            try:
                if httpx.get(f"{base}/api/health", timeout=0.5).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.05)
        else:
            raise AssertionError("uvicorn did not start")
        sid = runtime.create_session()["id"]
        opened = threading.Event()
        lines: list[str] = []
        def read_stream() -> None:
            try:
                with httpx.stream("GET", f"{base}/api/sessions/{sid}/events", timeout=15.0) as response:
                    for line in response.iter_lines():
                        if line.startswith("data:"):
                            lines.append(line)
                            opened.set()
            except Exception:
                pass
        reader = threading.Thread(target=read_stream, daemon=True)
        reader.start()
        try:
            assert opened.wait(5.0)
            assert runtime._subscribers
            started = time.monotonic()
            server.should_exit = True
            thread.join(2.0)
            assert not thread.is_alive()
            assert time.monotonic() - started < 2.0
            assert runtime.closed
            assert runtime._subscribers == {}
            reader.join(5.0)
            assert any('"type": "closed"' in line for line in lines)
        finally:
            reader.join(1.0)
    finally:
        server.should_exit = True
        runtime.close()
    started = threading.Event()
    def slow(options):
        yield from ()
        started.set()
        options.cancel.wait(3.0)
    runtime, _adapter = make_runtime(tmp_path / "race", [slow])
    try:
        sid = runtime.create_session()["id"]
        runtime.submit(sid, "first")
        assert started.wait(3.0)
        errors: list[BaseException] = []
        barrier = threading.Barrier(4)
        def do_delete() -> None:
            barrier.wait()
            try:
                assert runtime.delete_session(sid) is True
            except BaseException as exc:  # pragma: no cover - diagnostic
                errors.append(exc)
        def do_submit(index: int) -> None:
            barrier.wait()
            try:
                runtime.submit(sid, f"after {index}")
            except SessionNotFoundError:
                pass
            except BaseException as exc:  # pragma: no cover - diagnostic
                errors.append(exc)
        def do_get() -> None:
            barrier.wait()
            for _ in range(20):
                try:
                    runtime.get_session(sid)
                except SessionNotFoundError:
                    break
                except BaseException as exc:  # pragma: no cover - diagnostic
                    errors.append(exc)
                    break
        threads = [
            threading.Thread(target=do_delete),
            threading.Thread(target=do_submit, args=(1,)),
            threading.Thread(target=do_submit, args=(2,)),
            threading.Thread(target=do_get),
        ]
        for item in threads:
            item.start()
        for item in threads:
            item.join(5.0)
        assert not errors, errors
        assert not runtime.persistence.path(sid).is_file()
        assert sid not in runtime._states and sid not in runtime._deleting
        with pytest.raises(SessionNotFoundError):
            runtime.get_session(sid)
        assert runtime._subscribers == {}
    finally:
        runtime.close()
    failure, _adapter = make_runtime(tmp_path / "unlink")
    try:
        sid = failure.create_session()["id"]
        original_unlink = Path.unlink
        def fail_unlink(self: Path, *args, **kwargs):
            if self.parent == failure.persistence.root:
                raise PermissionError("injected delete failure")
            return original_unlink(self, *args, **kwargs)
        monkeypatch.setattr(Path, "unlink", fail_unlink)
        with pytest.raises(LocalError) as caught:
            failure.delete_session(sid)
        assert caught.value.code == "AGENT_ERROR" and caught.value.status_code == 500
        monkeypatch.setattr(Path, "unlink", original_unlink)
        assert failure.persistence.path(sid).is_file()
        assert failure.get_session(sid)["id"] == sid
    finally:
        failure.close()
    runtime, _adapter = make_runtime(tmp_path, subagents_enabled=True)
    try:
        parent_id = runtime.create_session()["id"]
        persistence = JsonlSessionPersistence(tmp_path / "sessions")
        child = Session(SessionHeader(id="child-listen", created_at=0, origin="subagent", parent_session=parent_id))
        runtime._on_child_session(child)
        assert len(runtime._child_listener_disposers) == 1
        assert len(child._listeners) == 1
        runtime._on_child_session_end("child-listen")
        assert runtime._child_listener_disposers == {}
        assert child._listeners == []
        child_two = Session(SessionHeader(id="child-two", created_at=0, origin="subagent", parent_session=parent_id))
        runtime._on_child_session(child_two)
        assert len(child_two._listeners) == 1
        runtime.delete_session(parent_id)
        assert runtime._child_listener_disposers == {}
        assert child_two._listeners == []
        assert not persistence.path(parent_id).is_file()
    finally:
        runtime.close()


def test_feature_error_prefixes_wrap_framework_route_errors(tmp_path: Path) -> None:
    settings = local_settings(tmp_path / "error-prefixes")
    router = APIRouter()

    @router.get("/custom/thing")
    def _thing() -> dict:
        return {"ok": True}

    feature = LocalFeature(
        "custom",
        routers=(router,),
        error_prefixes=("/custom",),
    )
    runtime = LocalRuntime(settings)
    try:
        with TestClient(
            create_app(runtime, features=(feature,)), base_url=BASE
        ) as client:
            missing = client.get("/custom/missing")
            assert missing.status_code == 404
            body = missing.json()
            assert body["error"]["code"] == "NOT_FOUND"
            assert body["error"]["retryable"] is False
            assert body["detail"] == body["error"]["message"]
            root_missing = client.get("/custom")
            assert root_missing.status_code == 404
            assert root_missing.json()["error"]["code"] == "NOT_FOUND"
            bad_method = client.post("/custom/thing")
            assert bad_method.status_code == 405
            assert bad_method.json()["error"]["code"] == "METHOD_NOT_ALLOWED"
            assert "GET" in bad_method.headers.get("allow", "")
            assert client.get("/customx").json() == {"detail": "Not Found"}
            assert client.get("/api/no-such").json() == {"detail": "Not Found"}
            assert client.get("/custom/thing").json() == {"ok": True}
    finally:
        runtime.close()
    for kwargs in (
        {"error_prefixes": "/custom"},
        {"error_prefixes": ("",)},
        {"error_prefixes": ("custom",)},
        {"error_prefixes": ("/",)},
        {"error_prefixes": ("/custom/",)},
    ):
        with pytest.raises(ValueError):
            create_app(settings=settings, features=(LocalFeature("bad", **kwargs),))
    duplicate = (
        LocalFeature("a", error_prefixes=("/dup",)),
        LocalFeature("b", error_prefixes=("/dup",)),
    )
    with pytest.raises(ValueError, match="duplicate error prefix"):
        create_app(settings=settings, features=duplicate)


def test_signal_shutdown_closes_sse_without_timeout(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    script = f'''
import signal, sys, threading, tempfile, time
sys.path[:0] = [{str(root / "src")!r}, {str(root / "tests")!r}]
from pathlib import Path
import httpx, uvicorn
from support.local import make_runtime, free_port
from bookfriend.local.server import LocalServer, create_app
runtime, _ = make_runtime(Path(tempfile.mkdtemp(prefix="sse-signal-"))); port = free_port(); app = create_app(runtime); base = f"http://127.0.0.1:{{port}}"; lines = []
def client():
    for _ in range(100):
        try:
            if httpx.get(base + "/api/health", timeout=0.2).status_code == 200: break
        except Exception: time.sleep(0.05)
    sid = runtime.create_session()["id"]
    try:
        with httpx.stream("GET", f"{{base}}/api/sessions/{{sid}}/events", timeout=10.0) as response:
            for line in response.iter_lines():
                if line.startswith("data:"):
                    lines.append(line)
                    if len(lines) == 1:
                        threading.Timer(0.1, lambda: signal.raise_signal(signal.SIGINT)).start()
    except Exception: pass
threading.Thread(target=client, daemon=True).start(); started = time.monotonic()
try: LocalServer(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)).run()
except KeyboardInterrupt: pass
print("RESULT", round(time.monotonic() - started, 2), any('"type": "closed"' in line for line in lines), runtime.closed, len(lines), flush=True)
'''
    completed = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True, text=True, timeout=20, cwd=root,
    )
    assert completed.returncode == 0, completed.stderr
    line = next(
        item for item in completed.stdout.splitlines()
        if item.startswith("RESULT ")
    )
    _, elapsed, closed, runtime_closed, count = line.split()
    assert float(elapsed) < 5.0 and closed == "True"
    assert runtime_closed == "True" and int(count) >= 2
