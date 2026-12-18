
from __future__ import annotations

import codecs
import re
from dataclasses import dataclass
from typing import Callable, Iterable, Iterator

from ..standards import LLM_MAX_FRAME_BYTES
from .errors import MALFORMED_RESPONSE, LlmError

DEFAULT_MAX_FRAME_BYTES = LLM_MAX_FRAME_BYTES
_LINE_BREAK = re.compile(r"\r\n|\r|\n")


@dataclass(frozen=True)
class SseEvent:
    event: str | None
    data: str
    id: str | None = None
    retry_ms: int | None = None


def parse_event_stream(
    chunks: Iterable[bytes],
    *,
    on_activity: Callable[[], None] | None = None,
    max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES,
) -> Iterator[SseEvent]:

    buffer = ""
    bom_checked = False
    event_type: str | None = None
    data_lines: list[str] = []
    event_id: str | None = None
    retry_ms: int | None = None

    def activity() -> None:
        if on_activity is not None:
            on_activity()

    def reset() -> None:
        nonlocal event_type, data_lines, event_id, retry_ms
        event_type = None
        data_lines = []
        event_id = None
        retry_ms = None

    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    for raw in chunks:
        activity()
        buffer += decoder.decode(raw)
        if not bom_checked and buffer:
            bom_checked = True
            if buffer.startswith("\ufeff"):
                buffer = buffer[1:]
        while True:
            match = _LINE_BREAK.search(buffer)
            if match is None:
                break
            if match.group() == "\r" and match.end() == len(buffer):
                break
            line = buffer[: match.start()]
            buffer = buffer[match.end() :]
            if line == "":
                if data_lines:
                    data = "\n".join(data_lines)
                    if len(data.encode("utf-8")) > max_frame_bytes:
                        raise LlmError.create(
                            "SSE frame exceeds the configured limit",
                            MALFORMED_RESPONSE,
                        )
                    yield SseEvent(event_type, data, event_id, retry_ms)
                reset()
                activity()
                continue
            if line.startswith(":"):
                activity()
                continue
            field, separator, value = line.partition(":")
            if separator and value.startswith(" "):
                value = value[1:]
            if field == "event":
                event_type = value
            elif field == "data":
                data_lines.append(value)
            elif field == "id":
                event_id = value
            elif field == "retry" and value.isdigit():
                parsed = int(value)
                if parsed >= 0:
                    retry_ms = parsed
            activity()
    decoder.decode(b"", final=True)


__all__ = ["DEFAULT_MAX_FRAME_BYTES", "SseEvent", "parse_event_stream"]
