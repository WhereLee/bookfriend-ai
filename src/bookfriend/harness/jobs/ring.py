
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .types import JobChunk


def utf8_tail(text: str, max_bytes: int) -> tuple[str, int]:

    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text, len(raw)
    start = len(raw) - max_bytes
    while start < len(raw) and (raw[start] & 0xC0) == 0x80:
        start += 1
    tail = raw[start:]
    return tail.decode("utf-8"), len(tail)


def _utf8_from(text: str, offset: int) -> tuple[str, int]:
    if offset <= 0:
        return text, 0
    raw = text.encode("utf-8")
    if offset >= len(raw):
        return "", len(raw)
    start = offset
    while start < len(raw) and (raw[start] & 0xC0) == 0x80:
        start += 1
    return raw[start:].decode("utf-8"), start


@dataclass
class _RingChunk:
    at: int
    text: str
    bytes: int
    channel: str | None
    gap_before: bool


class OutputRing:

    def __init__(self) -> None:
        self._chunks: list[_RingChunk] = []
        self.total = 0
        self.retained_bytes = 0
        self.earliest = 0

    def append(
        self,
        text: str,
        *,
        channel: str | None = None,
        gap_before: bool = False,
        cap: int,
    ) -> bool:
        if text == "":
            return False
        size = len(text.encode("utf-8"))
        self._chunks.append(
            _RingChunk(
                at=self.total,
                text=text,
                bytes=size,
                channel=channel,
                gap_before=gap_before,
            )
        )
        self.total += size
        self.retained_bytes += size
        self.trim(cap)
        return True

    def trim(self, cap: int) -> None:
        while self.retained_bytes > cap and len(self._chunks) > 1:
            dropped = self._chunks.pop(0)
            self.retained_bytes -= dropped.bytes
        if len(self._chunks) == 1 and self._chunks[0].bytes > cap:
            single = self._chunks[0]
            text, size = utf8_tail(single.text, cap)
            single.at += single.bytes - size
            single.text = text
            single.bytes = size
            single.gap_before = True
            self.retained_bytes = size
        self.earliest = self._chunks[0].at if self._chunks else self.total

    def read_from(self, from_byte: int) -> tuple[tuple[JobChunk, ...], bool]:
        lossy = from_byte < self.earliest
        chunks: list[JobChunk] = []
        for chunk in self._chunks:
            end = chunk.at + chunk.bytes
            if end <= from_byte:
                continue
            if from_byte <= chunk.at:
                chunks.append(
                    JobChunk(
                        at=chunk.at,
                        text=chunk.text,
                        channel=chunk.channel,
                        gap_before=chunk.gap_before,
                    )
                )
                continue
            offset = from_byte - chunk.at
            text, start = _utf8_from(chunk.text, offset)
            if start != offset:
                lossy = True
            if not text:
                continue
            chunks.append(
                JobChunk(
                    at=chunk.at + start,
                    text=text,
                    channel=chunk.channel,
                    gap_before=chunk.gap_before,
                )
            )
        return tuple(chunks), lossy

    def snapshot(self) -> tuple[Any, ...]:
        return tuple(self._chunks)


__all__ = ["OutputRing", "utf8_tail"]
