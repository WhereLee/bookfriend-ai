from __future__ import annotations

import argparse
import dataclasses
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Mapping, Sequence

import uvicorn

from ..local.config import DEFAULT_SHUTDOWN_GRACE_S, LocalSettings, ModelEndpoint
from ..local.runtime import LocalRuntime
from ..local.server import LocalServer, create_app, request_shutdown
from .feature import build_novel_feature

_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_ROUTE_TIMEOUT_S = 90.0
DEFAULT_BROWSER_TIMEOUT_MS = 180_000
DEFAULT_API_TIMEOUT_S = 30.0
PROBE_PROMPT = "请只回复 OK。"


def resolve_question(
    question: str | None,
    cases_path: str | None,
    case_id: str,
) -> str:
    if question and question.strip():
        return question.strip()
    if not cases_path:
        raise ValueError("provide --question or --cases/--case-id")
    path = Path(cases_path)
    rows = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    for row in rows:
        if str(row.get("id")) == case_id and isinstance(row.get("question"), str):
            value = row["question"].strip()
            if value:
                return value
    raise ValueError(f"case {case_id!r} not found in {path}")


def prepare_acceptance_book(
    source_data_dir: str | Path,
    book_id: str,
    target_data_dir: str | Path,
) -> dict[str, Any]:
    source_root = Path(source_data_dir)
    target_root = Path(target_data_dir)
    source_book = source_root / "novel" / "library" / book_id
    if not (source_book / "book.json").is_file():
        raise ValueError(f"book not found in source data dir: {book_id}")
    target_book = target_root / "novel" / "library" / book_id
    target_book.parent.mkdir(parents=True, exist_ok=True)
    if not target_book.exists():
        shutil.copytree(source_book, target_book)
    source_rules = source_root / "novel" / "rules.json"
    if source_rules.is_file():
        (target_root / "novel").mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_rules, target_root / "novel" / "rules.json")
    return json.loads((target_book / "book.json").read_text(encoding="utf-8"))


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _api_json(
    method: str,
    url: str,
    payload: Any | None = None,
    *,
    timeout_s: float = DEFAULT_API_TIMEOUT_S,
) -> tuple[int, Any]:
    data = None
    headers: dict[str, str] = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            body = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            body = raw.decode("utf-8", errors="replace")
        return exc.code, body


def _wait_health(base_url: str, timeout_s: float = DEFAULT_API_TIMEOUT_S) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            status, body = _api_json("GET", base_url + "/api/health", timeout_s=2.0)
            if status == 200 and isinstance(body, dict) and body.get("ok"):
                return body
        except Exception as exc:  # noqa: BLE001
            last_error = exc
        time.sleep(0.1)
    raise RuntimeError(f"server did not become healthy: {last_error}")


def _assistant_texts(view: Mapping[str, Any]) -> list[str]:
    texts: list[str] = []
    for message in view.get("messages") or []:
        if not isinstance(message, Mapping) or message.get("role") != "assistant":
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, Mapping) and block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str) and text.strip():
                    texts.append(text.strip())
    return texts


def probe_route(
    base_url: str,
    endpoint: ModelEndpoint,
    *,
    timeout_s: float,
    prompt: str = PROBE_PROMPT,
) -> dict[str, Any]:
    started = time.monotonic()
    result: dict[str, Any] = {
        "provider": endpoint.provider,
        "model": endpoint.model,
        "protocol": endpoint.protocol,
        "status": "error",
        "error": None,
        "elapsedSeconds": 0.0,
        "answer": "",
        "usage": {},
    }
    try:
        status, body = _api_json(
            "PUT",
            base_url + "/api/model",
            {
                "provider": endpoint.provider,
                "model": endpoint.model,
                "protocol": endpoint.protocol,
            },
        )
        if status != 200:
            result["error"] = f"model switch failed: HTTP {status} {body}"
            return result
        status, created = _api_json("POST", base_url + "/api/sessions", {})
        if status != 201 or not isinstance(created, dict):
            result["error"] = f"create session failed: HTTP {status} {created}"
            return result
        session_id = str(created["id"])
        status, accepted = _api_json(
            "POST",
            base_url + f"/api/sessions/{session_id}/messages",
            {"text": prompt},
            timeout_s=15.0,
        )
        if status != 202:
            result["error"] = f"send failed: HTTP {status} {accepted}"
            return result
        deadline = time.monotonic() + timeout_s
        view: dict[str, Any] = {}
        while time.monotonic() < deadline:
            status, view = _api_json(
                "GET", base_url + f"/api/sessions/{session_id}", timeout_s=5.0
            )
            if status == 200 and isinstance(view, dict):
                if view.get("status") == "idle" and _assistant_texts(view):
                    break
            time.sleep(0.2)
        else:
            try:
                _api_json("POST", base_url + f"/api/sessions/{session_id}/cancel")
            except Exception:  # noqa: BLE001
                pass
            result["error"] = f"timeout after {timeout_s:g}s"
            return result
        if not isinstance(view, dict):
            result["error"] = "invalid session view"
            return result
        result["status"] = "ok"
        result["answer"] = " ".join(_assistant_texts(view))[:400]
        result["usage"] = view.get("usage") or {}
        return result
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result
    finally:
        result["elapsedSeconds"] = round(time.monotonic() - started, 3)


def run_browser_smoke(
    base_url: str,
    book_title: str,
    question: str,
    *,
    timeout_ms: int,
    expect: str | None = None,
) -> dict[str, Any]:
    script = _REPO_ROOT / "frontend" / "e2e" / "real-smoke.mjs"
    if not script.is_file():
        raise RuntimeError(f"browser smoke script not found: {script}")
    node = shutil.which("node")
    if node is None:
        raise RuntimeError("node is not available on PATH")
    with tempfile.TemporaryDirectory(prefix="bookfriend-smoke-") as temp:
        output_path = Path(temp) / "result.json"
        command = [
            node,
            str(script),
            "--base-url",
            base_url,
            "--book-title",
            book_title,
            "--question",
            question,
            "--timeout-ms",
            str(timeout_ms),
            "--output-json",
            str(output_path),
        ]
        if expect:
            command.extend(["--expect", expect])
        completed = subprocess.run(
            command,
            cwd=str(_REPO_ROOT / "frontend"),
            capture_output=True,
            text=True,
            timeout=max(30.0, timeout_ms / 1000.0 + 30.0),
        )
        result: dict[str, Any] = {
            "returncode": completed.returncode,
            "stdout": completed.stdout[-2000:],
            "stderr": completed.stderr[-2000:],
        }
        if output_path.is_file():
            result["result"] = json.loads(output_path.read_text(encoding="utf-8"))
        return result


def _start_server(
    settings: LocalSettings,
) -> tuple[LocalRuntime, Any, LocalServer, threading.Thread, int]:
    port = free_port()
    feature = build_novel_feature(settings)
    runtime = LocalRuntime(
        settings,
        domains=feature.domains,
        session_policy=feature.session_policy,
    )
    app = create_app(runtime, settings=settings, features=(feature,))
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
        timeout_graceful_shutdown=DEFAULT_SHUTDOWN_GRACE_S,
    )
    server = LocalServer(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    return runtime, app, server, thread, port


def _stop_server(
    runtime: LocalRuntime,
    app: Any,
    server: LocalServer,
    thread: threading.Thread,
) -> None:
    request_shutdown(app)
    server.should_exit = True
    thread.join(10.0)
    runtime.close()


def run_acceptance(args: argparse.Namespace) -> dict[str, Any]:
    base_settings = LocalSettings.from_env()
    source_data_dir = (
        Path(args.source_data_dir)
        if args.source_data_dir
        else base_settings.data_dir
    )
    temp_root = Path(tempfile.mkdtemp(prefix="bookfriend-acceptance-"))
    data_dir = temp_root / "data"
    data_dir.mkdir(parents=True)
    settings = dataclasses.replace(
        base_settings,
        data_dir=data_dir,
        instructions_files=(),
        instructions="",
        instructions_loaded=(),
    )
    summary: dict[str, Any] = {
        "ok": False,
        "tempDataDir": str(temp_root),
        "routes": [],
        "browser": None,
        "errors": [],
    }
    runtime = app = server = thread = None
    try:
        question = None
        if args.browser or args.question or args.cases:
            question = resolve_question(
                args.question,
                args.cases,
                args.case_id,
            )
        if args.browser:
            if not args.book_id:
                raise ValueError("--book-id is required for --browser")
            meta = prepare_acceptance_book(
                source_data_dir, args.book_id, data_dir
            )
            summary["book"] = {
                "id": meta.get("id"),
                "title": meta.get("title"),
                "chapterCount": meta.get("chapterCount"),
                "charCount": meta.get("charCount"),
            }
        runtime, app, server, thread, port = _start_server(settings)
        base_url = f"http://127.0.0.1:{port}"
        health = _wait_health(base_url)
        summary["health"] = {
            "provider": health.get("provider"),
            "model": health.get("model"),
            "routes": [
                {
                    "provider": item.get("provider"),
                    "model": item.get("model"),
                    "protocol": item.get("protocol"),
                }
                for item in health.get("routes") or []
            ],
        }
        failures: list[str] = []
        if not args.no_routes:
            for endpoint in settings.configured_endpoints():
                probe = probe_route(
                    base_url,
                    endpoint,
                    timeout_s=args.route_timeout,
                )
                summary["routes"].append(probe)
                if probe["status"] != "ok":
                    failures.append(
                        f"route {endpoint.provider}/{endpoint.model}: {probe['error']}"
                    )
        if args.browser:
            browser = run_browser_smoke(
                base_url,
                str(summary["book"]["title"]),
                str(question),
                timeout_ms=args.browser_timeout_ms,
                expect=args.expect,
            )
            summary["browser"] = browser
            result = browser.get("result") or {}
            if browser.get("returncode") != 0:
                failures.append(
                    "browser smoke failed: "
                    + str(result.get("error") or browser.get("stderr") or "")
                )
            elif result.get("errors"):
                failures.append(f"browser errors: {result['errors']}")
            elif not result.get("answer"):
                failures.append("browser smoke returned empty answer")
        summary["errors"] = failures
        summary["ok"] = not failures
        return summary
    finally:
        if runtime is not None and app is not None and server is not None and thread is not None:
            _stop_server(runtime, app, server, thread)
        if not args.keep_data:
            shutil.rmtree(temp_root, ignore_errors=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m bookfriend.novel_app.acceptance",
        description="Bounded real-model acceptance checks against a temporary local server.",
    )
    parser.add_argument(
        "--source-data-dir",
        default=None,
        help="project data dir containing the book library (default from env)",
    )
    parser.add_argument("--book-id", default=None, help="book id for browser smoke")
    parser.add_argument("--cases", default=None, help="JSONL question bank path")
    parser.add_argument("--case-id", default="SD-01", help="case id used with --cases")
    parser.add_argument("--question", default=None, help="explicit browser prompt")
    parser.add_argument("--expect", default=None, help="substring expected in browser answer")
    parser.add_argument(
        "--browser",
        action="store_true",
        help="run the real-browser smoke against the copied book",
    )
    parser.add_argument(
        "--no-routes",
        action="store_true",
        help="skip configured route probes",
    )
    parser.add_argument(
        "--route-timeout",
        type=float,
        default=DEFAULT_ROUTE_TIMEOUT_S,
        help="per-route probe timeout seconds",
    )
    parser.add_argument(
        "--browser-timeout-ms",
        type=int,
        default=DEFAULT_BROWSER_TIMEOUT_MS,
        help="browser smoke timeout milliseconds",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="write the JSON summary to this path",
    )
    parser.add_argument(
        "--keep-data",
        action="store_true",
        help="keep the temporary data dir for inspection",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.route_timeout <= 0 or args.browser_timeout_ms <= 0:
        print("timeouts must be positive", file=sys.stderr)
        return 2
    try:
        summary = run_acceptance(args)
    except Exception as exc:  # noqa: BLE001
        print(f"acceptance error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(summary, ensure_ascii=False, indent=2)
    print(text)
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text + "\n", encoding="utf-8")
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "free_port",
    "main",
    "prepare_acceptance_book",
    "probe_route",
    "resolve_question",
    "run_acceptance",
    "run_browser_smoke",
]
