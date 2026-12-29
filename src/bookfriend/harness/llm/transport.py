
from __future__ import annotations

import logging
import socket
import threading
import time
import queue
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Iterator, Literal, Mapping, Protocol

from ..standards import LLM_TRANSPORT_READ_BYTES
from .cancel import CancelToken

log = logging.getLogger(__name__)

TransportErrorKind = Literal["timeout", "network", "cancelled"]


class TransportError(Exception):
    def __init__(self, message: str, kind: TransportErrorKind):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class HttpRequest:
    method: str
    url: str
    headers: Mapping[str, str]
    body: bytes
    timeout_s: float
    read_timeout_s: float | None = None

    def __post_init__(self) -> None:
        if not self.method:
            raise ValueError("method must not be empty")
        if not self.url:
            raise ValueError("url must not be empty")
        if self.timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        if self.read_timeout_s is not None and self.read_timeout_s <= 0:
            raise ValueError("read_timeout_s must be positive")


class HttpResponse(Protocol):
    status: int
    headers: Mapping[str, str]

    def iter_bytes(self) -> Iterator[bytes]: ...

    def close(self) -> None: ...


class HttpTransport(Protocol):
    def open(self, request: HttpRequest, cancel: CancelToken) -> HttpResponse: ...


class _StaticResponse:
    def __init__(self, status: int, headers: Mapping[str, str], body: bytes):
        self.status = status
        self.headers = dict(headers)
        self._body = body
        self._closed = False

    def iter_bytes(self) -> Iterator[bytes]:
        if not self._closed:
            yield self._body

    def close(self) -> None:
        self._closed = True


class _UrllibResponse:
    def __init__(
        self,
        raw: object,
        cancel: CancelToken,
        *,
        read_timeout_s: float | None = None,
    ):
        self._raw = raw
        self._cancel = cancel
        self._read_timeout = read_timeout_s
        self.status = int(getattr(raw, "status", 0) or getattr(raw, "getcode")() or 0)
        headers = getattr(raw, "headers", None)
        self.headers = dict(headers.items()) if headers is not None else {}
        self._closed = False
        self._reader_started = False
        self._queue: queue.Queue[tuple[str, object]] = queue.Queue(maxsize=16)
        self._close_lock = threading.Lock()
        self._remove_cancel = cancel.add_callback(self.close)

    def _start_reader(self) -> None:
        with self._close_lock:
            if self._reader_started or self._closed:
                return
            self._reader_started = True

        def read_loop() -> None:
            raw = self._raw
            try:
                reader = getattr(raw, "read1", None)
                while not self._closed and not self._cancel.cancelled:
                    chunk = (
                        reader(LLM_TRANSPORT_READ_BYTES)
                        if callable(reader)
                        else raw.read(LLM_TRANSPORT_READ_BYTES)
                    )
                    if not chunk:
                        self._queue.put(("eof", None))
                        return
                    self._queue.put(("chunk", bytes(chunk)))
            except BaseException as exc:  # noqa: BLE001
                try:
                    self._queue.put(("error", exc), timeout=1.0)
                except queue.Full:
                    log.warning("llm stream error enqueue dropped: queue full")

        threading.Thread(
            target=read_loop,
            name="llm-stream-reader",
            daemon=True,
        ).start()

    def iter_bytes(self) -> Iterator[bytes]:
        self._start_reader()
        last_activity = time.monotonic()
        try:
            while not self._cancel.cancelled:
                if self._closed:
                    raise TransportError(
                        "HTTP stream was closed before completion",
                        "cancelled",
                    )
                if self._read_timeout is not None:
                    remaining = self._read_timeout - (
                        time.monotonic() - last_activity
                    )
                    if remaining <= 0:
                        raise TransportError(
                            "HTTP stream read timed out", "timeout"
                        )
                    wait_s = min(0.2, remaining)
                else:
                    wait_s = 0.2
                try:
                    kind, payload = self._queue.get(timeout=wait_s)
                except queue.Empty:
                    continue
                if kind == "chunk":
                    last_activity = time.monotonic()
                    yield payload  # type: ignore[misc]
                    continue
                if kind == "eof":
                    return
                assert kind == "error"
                exc = payload
                if self._cancel.cancelled or self._closed:
                    raise TransportError(
                        "HTTP stream was cancelled", "cancelled"
                    ) from exc
                if isinstance(exc, TimeoutError | socket.timeout):
                    raise TransportError(
                        "HTTP stream read timed out", "timeout"
                    ) from exc
                if isinstance(exc, OSError | AttributeError | ValueError):
                    raise TransportError("HTTP stream failed", "network") from exc
                raise TransportError("HTTP stream failed", "network") from exc
            raise TransportError("HTTP stream was cancelled", "cancelled")
        finally:
            self.close()

    def close(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        remove_cancel = getattr(self, "_remove_cancel", None)
        if remove_cancel is not None:
            remove_cancel()
        _shutdown_raw_socket(self._raw)
        try:
            self._raw.close()
        except (OSError, AttributeError, ValueError) as exc:
            log.warning(
                "llm transport raw close failed: %s", type(exc).__name__, exc_info=True
            )


def _shutdown_raw_socket(raw: object) -> None:
    candidates: list[object] = [raw]
    fp = getattr(raw, "fp", None)
    if fp is not None:
        candidates.append(fp)
        candidates.append(getattr(fp, "raw", None))
    for candidate in candidates:
        if candidate is None:
            continue
        sock = candidate if hasattr(candidate, "shutdown") else getattr(
            candidate, "_sock", None
        )
        if sock is None or not hasattr(sock, "shutdown"):
            continue
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError as exc:
            log.warning(
                "llm transport socket shutdown failed: %s",
                type(exc).__name__,
                exc_info=True,
            )
        return


class UrllibHttpTransport:

    def open(self, request: HttpRequest, cancel: CancelToken) -> HttpResponse:
        cancel.raise_if_cancelled()
        prepared = urllib.request.Request(
            request.url,
            data=request.body,
            headers=dict(request.headers),
            method=request.method,
        )
        result: dict[str, object] = {}
        completed = threading.Event()
        abandoned = threading.Event()

        def connect() -> None:
            try:
                raw = urllib.request.urlopen(prepared, timeout=request.timeout_s)
            except Exception as exc:
                if abandoned.is_set():
                    close = getattr(exc, "close", None)
                    if callable(close):
                        try:
                            close()
                        except OSError as exc:
                            log.warning(
                                "llm transport abandoned close failed: %s",
                                type(exc).__name__,
                                exc_info=True,
                            )
                result["error"] = exc
            else:
                if abandoned.is_set():
                    try:
                        raw.close()
                    except OSError as exc:
                        log.warning(
                            "llm transport abandoned raw close failed: %s",
                            type(exc).__name__,
                            exc_info=True,
                        )
                else:
                    result["raw"] = raw
            finally:
                completed.set()

        wake = threading.Event()

        def _connect_with_wake() -> None:
            try:
                connect()
            finally:
                wake.set()

        worker = threading.Thread(
            target=_connect_with_wake,
            name="llm-connect",
            daemon=True,
        )
        remove_cancel = cancel.add_callback(wake.set)
        try:
            worker.start()
            while not completed.is_set():
                if cancel.cancelled:
                    abandoned.set()
                    raise TransportError(
                        "HTTP request was cancelled",
                        "cancelled",
                    )
                wake.wait()
                wake.clear()
        finally:
            remove_cancel()
        if cancel.cancelled:
            abandoned.set()
            raw = result.get("raw")
            if raw is not None:
                try:
                    raw.close()
                except OSError as exc:
                    log.warning(
                        "llm transport raw close failed: %s",
                        type(exc).__name__,
                        exc_info=True,
                    )
            raise TransportError("HTTP request was cancelled", "cancelled")
        error = result.get("error")
        if error is not None:
            return self._open_error(error, cancel)
        raw = result.get("raw")
        if raw is None:
            raise TransportError("HTTP connection returned no response", "network")
        if request.read_timeout_s is not None:
            _set_read_timeout(raw, request.read_timeout_s)
        return _UrllibResponse(
            raw,
            cancel,
            read_timeout_s=request.read_timeout_s,
        )

    def _open_error(
        self,
        error: object,
        cancel: CancelToken,
    ) -> HttpResponse:
        if isinstance(error, urllib.error.HTTPError):
            try:
                body = error.read()
            except OSError:
                body = b""
            headers = dict(error.headers.items()) if error.headers is not None else {}
            return _StaticResponse(error.code, headers, body)
        if isinstance(error, TimeoutError | socket.timeout):
            raise TransportError("HTTP request timed out", "timeout") from error
        if isinstance(error, urllib.error.URLError):
            reason = getattr(error, "reason", None)
            if isinstance(reason, TimeoutError | socket.timeout):
                raise TransportError("HTTP request timed out", "timeout") from error
            if cancel.cancelled:
                raise TransportError("HTTP request was cancelled", "cancelled") from error
            raise TransportError(f"HTTP connection failed: {error}", "network") from error
        if isinstance(error, OSError):
            if cancel.cancelled:
                raise TransportError("HTTP request was cancelled", "cancelled") from error
            raise TransportError(f"HTTP connection failed: {error}", "network") from error
        raise TransportError(f"HTTP connection failed: {error}", "network") from error


def _set_read_timeout(raw: object, timeout_s: float) -> None:

    try:
        socket_io = raw.fp.raw
        socket_io._sock.settimeout(timeout_s)
    except (AttributeError, OSError):
        return


__all__ = [
    "HttpRequest",
    "HttpResponse",
    "HttpTransport",
    "TransportError",
    "TransportErrorKind",
    "UrllibHttpTransport",
]
