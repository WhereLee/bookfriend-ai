from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

from bookfriend.app.runtime import ProductionHarness
from bookfriend.harness.llm import LlmRuntime, Route, RoutePlan
from bookfriend.library import BookRecord
from bookfriend.quota import QuotaConfig, Renewal, Reservation

DEFAULT_SECRET = "test-internal-secret-0123456789"


def hmac_hex(secret: str, payload: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def canonical(
    method: str,
    target: str,
    timestamp: str,
    nonce: str,
    body: bytes,
) -> str:
    return "\n".join(
        [
            method.upper(),
            target,
            timestamp,
            nonce,
            hashlib.sha256(body).hexdigest(),
        ]
    )


def gateway_headers(
    secret: str,
    user_id: int,
    *,
    expires_at: int | None = None,
    signature: str | None = None,
    payload: bytes | None = None,
) -> dict[str, str]:
    if payload is None:
        exp = expires_at if expires_at is not None else int(time.time()) + 60
        payload = (
            '{"sub":"'
            + str(user_id)
            + '","exp":'
            + str(exp)
            + "}"
        ).encode("utf-8")
    encoded = base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")
    signed = signature if signature is not None else hmac_hex(
        secret, encoded.encode("ascii")
    )
    return {
        "X-Bookfriend-Context": encoded,
        "X-Bookfriend-Context-Signature": signed,
    }


@dataclass
class RecordedRequest:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes
    json: Any
    signature_ok: bool
    expected_signature: str
    nonce: str
    timestamp: str


class QuotaStubServer:

    def __init__(
        self,
        secret: str = DEFAULT_SECRET,
        responses: list[Any] | None = None,
    ) -> None:
        self.secret = secret
        self.requests: list[RecordedRequest] = []
        self._responses: deque[Any] = deque(responses or [])
        self._lock = threading.Lock()
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802
                stub._handle(self)

            def log_message(self, format: str, *args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=lambda: self._server.serve_forever(poll_interval=0.02),
            daemon=True,
        )

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def __enter__(self) -> "QuotaStubServer":
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)

    def requests_for(self, suffix: str) -> list[RecordedRequest]:
        with self._lock:
            return [item for item in self.requests if item.path.endswith(suffix)]

    def wait_for(
        self,
        predicate: Callable[[RecordedRequest], bool],
        timeout: float = 3.0,
    ) -> RecordedRequest:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                for item in self.requests:
                    if predicate(item):
                        return item
            time.sleep(0.01)
        raise AssertionError("quota stub request did not arrive in time")

    def _handle(self, handler: BaseHTTPRequestHandler) -> None:
        length = int(handler.headers.get("Content-Length", "0") or 0)
        body = handler.rfile.read(length) if length > 0 else b""
        headers = {
            key.lower(): value for key, value in handler.headers.items()
        }
        timestamp = headers.get("x-bookfriend-timestamp", "")
        nonce = headers.get("x-bookfriend-nonce", "")
        signature = headers.get("x-bookfriend-signature", "")
        target = handler.path
        expected = hmac_hex(
            self.secret,
            canonical(
                handler.command, target, timestamp, nonce, body
            ).encode("utf-8"),
        )
        signature_ok = (
            bool(timestamp)
            and bool(nonce)
            and len(nonce) >= 16
            and hmac.compare_digest(expected, signature)
        )
        parsed: Any = None
        try:
            parsed = json.loads(body.decode("utf-8")) if body else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            parsed = None
        record = RecordedRequest(
            method=handler.command,
            path=target,
            headers=headers,
            body=body,
            json=parsed,
            signature_ok=signature_ok,
            expected_signature=expected,
            nonce=nonce,
            timestamp=timestamp,
        )
        with self._lock:
            self.requests.append(record)
            queued = self._responses.popleft() if self._responses else None
        status, payload = self._response_for(record, queued)
        if isinstance(payload, (bytes, bytearray)):
            raw = bytes(payload)
        elif isinstance(payload, str):
            raw = payload.encode("utf-8")
        elif payload is None:
            raw = b""
        else:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)

    def _response_for(
        self, record: RecordedRequest, queued: Any
    ) -> tuple[int, Any]:
        if callable(queued):
            return queued(record)
        if queued is not None:
            return queued
        now = time.time()
        expires = datetime.fromtimestamp(now + 1800).isoformat(timespec="seconds")
        if record.path == "/internal/quota/reservations":
            return (
                200,
                {
                    "reservation_no": "RSV-stub-1",
                    "reserved_credits": 500,
                    "expires_at": expires,
                },
            )
        if record.path.endswith("/renew"):
            return (
                200,
                {
                    "reservation_no": "RSV-stub-1",
                    "status": "RESERVED",
                    "expires_at": expires,
                },
            )
        if record.path.endswith("/finalize-unused"):
            return (
                200,
                {
                    "reservation_no": "RSV-stub-1",
                    "status": "RELEASED",
                    "outcome": "CANCELLED",
                    "actual_credits": 0,
                    "unbilled_credits": 0,
                    "charged": False,
                    "idempotent": False,
                },
            )
        if record.path == "/internal/quota/usages":
            return (
                200,
                {
                    "reservation_no": "RSV-stub-1",
                    "status": "SETTLED",
                    "actual_credits": 0,
                    "unbilled_credits": 0,
                    "charged": True,
                },
            )
        return 404, {"code": "NOT_FOUND", "message": "unknown stub path"}


class FakeQuotaClient:

    def __init__(
        self,
        *,
        renew_interval_s: float = 0.02,
        min_renew_interval_s: float = 0.005,
        require_context: bool = True,
        fail_open: bool = False,
        reserve_error: Exception | None = None,
        renew_errors: list[Exception] | None = None,
        usage_error: Exception | None = None,
        finalize_error: Exception | None = None,
        reservation_no: str = "RSV-test-1",
        ttl_s: float = 30.0,
    ) -> None:
        self.config = QuotaConfig(
            enabled=True,
            base_url="http://quota.test",
            secret=DEFAULT_SECRET,
            timeout_s=0.5,
            max_retries=0,
            retry_backoff_s=0.0,
            estimate_credits=500,
            renew_interval_s=renew_interval_s,
            min_renew_interval_s=min_renew_interval_s,
            default_ttl_s=ttl_s,
            require_context=require_context,
            fail_open=fail_open,
        )
        self.reservation_no = reservation_no
        self.ttl_s = ttl_s
        self.reserve_error = reserve_error
        self.renew_errors = deque(renew_errors or [])
        self.usage_error = usage_error
        self.finalize_error = finalize_error
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.renew_event = threading.Event()
        self._lock = threading.Lock()

    def _record(self, name: str, payload: dict[str, Any]) -> None:
        with self._lock:
            self.calls.append((name, payload))

    def named(self, name: str) -> list[dict[str, Any]]:
        with self._lock:
            return [payload for call, payload in self.calls if call == name]

    def wait_for(
        self,
        predicate: Callable[[list[tuple[str, dict[str, Any]]]], bool],
        timeout: float = 3.0,
    ) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                snapshot = list(self.calls)
            if predicate(snapshot):
                return
            time.sleep(0.01)
        raise AssertionError("quota fake call condition not met in time")

    def reserve(
        self,
        *,
        user_id: int,
        session_id: str,
        client_message_id: str,
        estimate_credits: int | None = None,
    ) -> Reservation:
        payload = {
            "user_id": user_id,
            "session_id": session_id,
            "client_message_id": client_message_id,
            "job_type": "chat",
            "estimate_credits": (
                self.config.estimate_credits
                if estimate_credits is None
                else estimate_credits
            ),
        }
        self._record("reserve", payload)
        if self.reserve_error is not None:
            raise self.reserve_error
        return Reservation(
            reservation_no=self.reservation_no,
            reserved_credits=500,
            expires_at=time.time() + self.ttl_s,
            raw={},
        )

    def renew(self, reservation_no: str) -> Renewal:
        self._record("renew", {"reservation_no": reservation_no})
        self.renew_event.set()
        if self.renew_errors:
            raise self.renew_errors.popleft()
        return Renewal(
            reservation_no=reservation_no,
            status="RESERVED",
            expires_at=time.time() + self.ttl_s,
            raw={},
        )

    def report_usage(self, **kwargs: Any) -> dict[str, Any]:
        self._record("usage", dict(kwargs))
        if self.usage_error is not None:
            raise self.usage_error
        return {
            "reservation_no": kwargs["reservation_no"],
            "status": "SETTLED",
            "actual_credits": 1,
            "unbilled_credits": 0,
            "charged": True,
        }

    def finalize_unused(
        self,
        reservation_no: str,
        *,
        source_request_id: str,
        reason: str = "",
        source: str = "PYTHON",
    ) -> dict[str, Any]:
        self._record(
            "finalize",
            {
                "reservation_no": reservation_no,
                "source": source,
                "source_request_id": source_request_id,
                "reason": reason,
            },
        )
        if self.finalize_error is not None:
            raise self.finalize_error
        return {
            "reservation_no": reservation_no,
            "status": "RELEASED",
            "outcome": "CANCELLED",
            "actual_credits": 0,
            "unbilled_credits": 0,
            "charged": False,
            "idempotent": False,
        }


class StubLibrary:

    def __init__(self, record: BookRecord, root: Path) -> None:
        self.record = record
        self.root = root

    def list(self) -> list[BookRecord]:
        return [self.record]

    def get(self, book_id: str) -> BookRecord | None:
        return self.record if book_id == self.record.id else None


def write_book_fixture(tmp_path: Path, book_id: str = "book-1") -> BookRecord:
    record = BookRecord(
        id=book_id, title="测试书", corpus_fingerprint="fp-quota"
    ).bind(tmp_path / "library" / book_id)
    raw = record.root / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "manifest.json").write_text(
        json.dumps(
            {
                "book": record.title,
                "sections": [
                    {
                        "seq": 1,
                        "kind": "chapter",
                        "title": "第一章",
                        "file": "0001.txt",
                        "chars": 3,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (raw / "0001.txt").write_text("原文。", encoding="utf-8")
    record.sessions_dir.mkdir(parents=True, exist_ok=True)
    return record


def make_runtime(
    tmp_path: Path,
    scripts: list[Any],
    quota: Any | None,
    *,
    turn_hooks: Any | None = None,
) -> tuple[ProductionHarness, BookRecord, Any]:
    from v1_04_helpers import ScriptedAdapter

    record = write_book_fixture(tmp_path)
    library = StubLibrary(record, tmp_path / "library")
    harness = ProductionHarness(
        library,
        data_root=tmp_path / "data",
        quota=quota,
        turn_hooks=turn_hooks,
    )
    adapter = ScriptedAdapter(scripts)
    harness.llm = LlmRuntime()
    harness.llm.register_adapter(["scripted"], adapter)
    harness.route_plan = RoutePlan(
        routes=(Route(provider="scripted", model="scripted-model"),)
    )
    harness.model = SimpleNamespace(
        model="scripted-model", provider="scripted"
    )
    harness.provider = SimpleNamespace(
        name="scripted",
        api_key="test-key",
        base_url="http://127.0.0.1:1",
        timeout=5,
        stream_timeout=None,
        max_output_tokens=None,
    )
    return harness, record, adapter
