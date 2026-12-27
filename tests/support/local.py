from __future__ import annotations

from queue import Empty
import socket
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

import httpx
import uvicorn

from bookfriend.harness.llm import LlmRuntime, RetryPolicy, Route, RoutePlan
from bookfriend.local.config import (
    DEFAULT_SHUTDOWN_GRACE_S,
    LocalSettings,
    ModelEndpoint,
)
from bookfriend.local.features import LocalFeature
from bookfriend.local.runtime import LocalRuntime
from bookfriend.local.server import create_app
from bookfriend.novel_app.feature import build_novel_feature
from .scripted import RouterAdapter, ScriptedAdapter


def model_endpoint(**overrides: Any) -> ModelEndpoint:
    values: dict[str, Any] = dict(
        provider="p", model="m", base_url="http://test.invalid", api_key="test-key",
        context_window=200_000, max_output_tokens=1024, max_retries=0,
        timeout_max_retries=0, request_timeout_s=2.0, stream_idle_timeout_s=2.0,
    )
    values.update(overrides)
    return ModelEndpoint(**values)


def local_settings(tmp_path: Path, **overrides: Any) -> LocalSettings:
    values: dict[str, Any] = {
        "data_dir": tmp_path, "primary": model_endpoint(), "compact_enabled": False,
        "jobs_enabled": False, "subagents_enabled": False,
    }
    values.update(overrides)
    return LocalSettings(**values)


def make_runtime(
    tmp_path: Path, scripts: Sequence[object] = (), *, router: bool = False,
    adapter: Any = None, domains: Sequence[Any] = (),
    session_policy: Any = None, **overrides: Any,
) -> tuple[LocalRuntime, Any]:
    if adapter is None:
        adapter = RouterAdapter() if router else ScriptedAdapter(
            scripts, policy=RetryPolicy(max_retries=0, timeout_max_retries=0)
        )
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    runtime = LocalRuntime(
        local_settings(tmp_path, **overrides), llm=llm,
        route_plan=RoutePlan(routes=(Route("p", "m"),)), domains=tuple(domains),
        session_policy=session_policy,
    )
    return runtime, adapter


def make_novel_runtime(
    tmp_path: Path, scripts: Sequence[object] = (), *, router: bool = False,
    adapter: Any = None, extra_domains: Sequence[Any] = (), **overrides: Any,
) -> tuple[LocalRuntime, Any, LocalFeature]:
    if adapter is None:
        adapter = RouterAdapter() if router else ScriptedAdapter(
            scripts, policy=RetryPolicy(max_retries=0, timeout_max_retries=0)
        )
    settings = local_settings(tmp_path, **overrides)
    feature = build_novel_feature(settings)
    llm = LlmRuntime()
    llm.register_adapter(["p"], adapter)
    runtime = LocalRuntime(
        settings,
        llm=llm,
        route_plan=RoutePlan(routes=(Route("p", "m"),)),
        domains=(*feature.domains, *extra_domains),
        session_policy=feature.session_policy,
    )
    return runtime, adapter, feature


def new_runtime(tmp_path: Path, **overrides: Any) -> LocalRuntime:
    return LocalRuntime(
        local_settings(tmp_path, **overrides), llm=LlmRuntime(),
        route_plan=RoutePlan(routes=(Route("p", "m"),)),
    )


def wait_view(
    runtime: LocalRuntime, session_id: str, predicate: Callable[[dict[str, Any]], bool],
    *, timeout: float = 5.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        last = runtime.get_session(session_id)
        if predicate(last):
            confirmed = runtime.get_session(session_id)
            if predicate(confirmed) and confirmed["eventCount"] == last["eventCount"]:
                return confirmed
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for session state: {last}")


def drain(queue: Any) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    while True:
        try:
            events.append(queue.get_nowait())
        except Empty:
            return events


def assistant_texts(view: dict[str, Any]) -> list[str]:
    return [
        block.get("text", "")
        for message in view.get("messages", []) if message.get("role") == "assistant"
        for block in message.get("content", []) if block.get("type") == "text"
    ]


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def serve(
    runtime: LocalRuntime,
    *,
    features: Sequence[LocalFeature] = (),
) -> Iterator[str]:
    port = free_port()
    config = uvicorn.Config(
        create_app(runtime, features=features),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
        timeout_graceful_shutdown=DEFAULT_SHUTDOWN_GRACE_S,
    )
    server = uvicorn.Server(config)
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
        yield base
    finally:
        server.should_exit = True
        thread.join(8.0)
        assert not thread.is_alive()
