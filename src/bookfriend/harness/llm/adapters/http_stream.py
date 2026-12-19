from __future__ import annotations

from typing import Callable, Iterator, Mapping

from ..cancel import CancelToken, IdleWatchdog
from ..errors import ABORTED, TIMEOUT, TRANSPORT, LlmError
from ..sse import SseEvent, parse_event_stream
from ..transport import HttpRequest, HttpResponse, HttpTransport, TransportError
from ..types import GenerateOptions, StreamChunk
from .common import http_failure, read_body, transport_failure


def stream_http(
    options: GenerateOptions,
    *,
    preflight: Callable[[], None],
    timeouts: Callable[[], tuple[float, float]],
    transport: HttpTransport,
    url: Callable[[], str],
    headers: Callable[[], Mapping[str, str]],
    body: Callable[[], bytes],
    translate: Callable[
        [Iterator[SseEvent], CancelToken], Iterator[StreamChunk]
    ],
    label: str,
) -> Iterator[StreamChunk]:
    preflight()
    caller = options.cancel or CancelToken()
    request_timeout_s, stream_idle_timeout_s = timeouts()
    watchdog = IdleWatchdog(stream_idle_timeout_s, caller)
    cancel = CancelToken.combine(caller, watchdog.token)
    response: HttpResponse | None = None
    try:
        request = HttpRequest(
            method="POST",
            url=url(),
            headers=headers(),
            body=body(),
            timeout_s=request_timeout_s,
            read_timeout_s=stream_idle_timeout_s,
        )
        response = transport.open(request, cancel)
        if response.status < 200 or response.status >= 300:
            raise http_failure(
                response.status,
                response.headers,
                read_body(response),
            )
        events = parse_event_stream(
            response.iter_bytes(), on_activity=watchdog.pulse
        )
        yield from translate(events, cancel)
    except LlmError as error:
        if watchdog.timed_out:
            raise LlmError.create(
                f"{label} stream idle timeout",
                TIMEOUT,
            ) from error
        if caller.cancelled:
            raise LlmError.create(
                f"{label} request cancelled",
                ABORTED,
            ) from error
        raise
    except TransportError as error:
        if watchdog.timed_out:
            raise LlmError.create(
                f"{label} stream idle timeout",
                TIMEOUT,
            ) from error
        if caller.cancelled:
            raise LlmError.create(
                f"{label} request cancelled",
                ABORTED,
            ) from error
        raise transport_failure(error, cancel) from error
    except Exception as error:
        if watchdog.timed_out:
            raise LlmError.create(
                f"{label} stream idle timeout",
                TIMEOUT,
            ) from error
        if caller.cancelled:
            raise LlmError.create(
                f"{label} request cancelled",
                ABORTED,
            ) from error
        raise LlmError.create(
            f"{label} transport failed: {error}",
            TRANSPORT,
        ) from error
    finally:
        if response is not None:
            response.close()
        watchdog.close()


__all__ = ["stream_http"]
