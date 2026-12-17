
from __future__ import annotations

import socket
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Iterator, Literal, Mapping, Protocol

from .cancel import CancelToken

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
    def __init__(self, raw: object, cancel: CancelToken):
        self._raw = raw
        self._cancel = cancel
        self.status = int(getattr(raw, "status", 0) or getattr(raw, "getcode")() or 0)
        headers = getattr(raw, "headers", None)
        self.headers = dict(headers.items()) if headers is not None else {}
        self._closed = False
        self._close_lock = threading.Lock()
        self._remove_cancel = cancel.add_callback(self.close)

    def iter_bytes(self) -> Iterator[bytes]:
        try:
            while not self._cancel.cancelled:
                if self._closed:
                    raise TransportError(
                        "HTTP stream was closed before completion",
                        "cancelled",
                    )
                raw = self._raw
                try:
                    reader = getattr(raw, "read1", None)
                    chunk = (
                        reader(8192)
                        if callable(reader)
                        else raw.read(8192)
                    )
                except (TimeoutError, socket.timeout) as exc:
                    raise TransportError("HTTP stream read timed out", "timeout") from exc
                except (AttributeError, ValueError) as exc:
                    if self._cancel.cancelled or self._closed:
                        raise TransportError(
                            "HTTP stream was cancelled", "cancelled"
                        ) from exc
                    raise TransportError("HTTP stream failed", "network") from exc
                except OSError as exc:
                    if self._cancel.cancelled or self._closed:
                        raise TransportError("HTTP stream was cancelled", "cancelled") from exc
                    raise TransportError("HTTP stream failed", "network") from exc
                if not chunk:
                    return
                yield bytes(chunk)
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
        try:
            self._raw.close()
        except (OSError, AttributeError, ValueError):
            pass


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
                        except OSError:
                            pass
                result["error"] = exc
            else:
                if abandoned.is_set():
                    try:
                        raw.close()
                    except OSError:
                        pass
                else:
                    result["raw"] = raw
            finally:
                completed.set()

        worker = threading.Thread(
            target=connect,
            name="llm-connect",
            daemon=True,
        )
        worker.start()
        while not completed.wait(0.05):
            if cancel.cancelled:
                abandoned.set()
                raise TransportError(
                    "HTTP request was cancelled",
                    "cancelled",
                )
        if cancel.cancelled:
            abandoned.set()
            raw = result.get("raw")
            if raw is not None:
                try:
                    raw.close()
                except OSError:
                    pass
            raise TransportError("HTTP request was cancelled", "cancelled")
        error = result.get("error")
        if error is not None:
            return self._open_error(error, cancel)
        raw = result.get("raw")
        if raw is None:
            raise TransportError("HTTP connection returned no response", "network")
        if request.read_timeout_s is not None:
            _set_read_timeout(raw, request.read_timeout_s)
        return _UrllibResponse(raw, cancel)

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
