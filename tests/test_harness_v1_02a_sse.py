from __future__ import annotations

import pytest

from bookfriend.harness.llm.errors import LlmError
from bookfriend.harness.llm.sse import SseEvent, parse_event_stream


def test_parses_event_data_and_multiline_data() -> None:
    events = list(
        parse_event_stream(
            [
                b"event: message\n",
                b"data: first\n",
                b"data: second\n",
                b"\n",
            ]
        )
    )
    assert events == [SseEvent(event="message", data="first\nsecond")]


def test_ignores_comments_and_handles_crlf() -> None:
    events = list(
        parse_event_stream(
            [
                b": keep-alive\r\n",
                b"data: hello\r\n",
                b"\r\n",
            ]
        )
    )
    assert events == [SseEvent(event=None, data="hello")]


def test_unterminated_tail_is_not_an_event() -> None:
    assert list(parse_event_stream([b"data: tail"])) == []


def test_done_is_delivered_as_data() -> None:
    assert list(parse_event_stream([b"data: [DONE]\n\n"])) == [
        SseEvent(event=None, data="[DONE]")
    ]


def test_retry_and_id_fields_are_parsed() -> None:
    events = list(
        parse_event_stream(
            [
                b"id: 7\n",
                b"retry: 1500\n",
                b"data: x\n",
                b"\n",
            ]
        )
    )
    assert events == [SseEvent(event=None, data="x", id="7", retry_ms=1500)]


def test_frame_limit_rejects_oversized_data() -> None:
    with pytest.raises(LlmError):
        list(parse_event_stream([b"data: 1234567890\n\n"], max_frame_bytes=3))


def test_utf8_bom_is_ignored() -> None:
    assert list(parse_event_stream([b"\xef\xbb\xbfdata: x\n\n"])) == [
        SseEvent(event=None, data="x")
    ]


def test_split_utf8_bom_is_ignored() -> None:
    assert list(parse_event_stream([b"\xef", b"\xbb\xbfdata: x\n\n"])) == [
        SseEvent(event=None, data="x")
    ]


def test_crlf_split_across_chunks_keeps_multiline_data() -> None:
    assert list(parse_event_stream([b"data: a\r", b"\ndata: b\r\n\r\n"])) == [
        SseEvent(event=None, data="a\nb")
    ]


def test_activity_callback_runs_for_comments_and_events() -> None:
    calls: list[int] = []
    list(
        parse_event_stream(
            [b": ping\n", b"data: x\n", b"\n"],
            on_activity=lambda: calls.append(1),
        )
    )
    assert calls
