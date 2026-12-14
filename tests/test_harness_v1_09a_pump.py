from __future__ import annotations

import logging
import time

from bookfriend.harness.jobs import JobOutputSource, JobSourceRead
from bookfriend.harness.jobs.pump import Pump


def test_zero_poll_interval_is_clamped_to_a_positive_floor() -> None:
    reads = {"count": 0}

    def read(_offset: int) -> JobSourceRead:
        reads["count"] += 1
        return JobSourceRead(text="", next_offset=0)

    pump = Pump(
        [JobOutputSource(read=read)],
        poll_ms=0,
        is_closed=lambda: False,
        append=lambda _text, _channel, _lossy: None,
        spill=lambda _index, _path: None,
    )
    assert pump._poll_s >= 0.005
    pump.start()
    time.sleep(0.06)
    pump.stop()
    pump.join()
    assert 1 <= reads["count"] < 200


def test_transient_source_failure_is_retried_with_backoff(caplog) -> None:
    attempts = {"count": 0}

    def read(offset: int) -> JobSourceRead:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("transient source failure")
        if offset >= 4:
            return JobSourceRead(text="", next_offset=offset)
        return JobSourceRead(text="late", next_offset=4)

    appended: list[tuple[str, str | None, bool]] = []
    pump = Pump(
        [JobOutputSource(read=read, channel="stdout")],
        poll_ms=5,
        is_closed=lambda: bool(appended),
        append=lambda text, channel, lossy: appended.append(
            (text, channel, lossy)
        ),
        spill=lambda _index, _path: None,
    )
    with caplog.at_level(logging.WARNING):
        pump.start()
        deadline = time.monotonic() + 2.0
        while not appended and time.monotonic() < deadline:
            time.sleep(0.01)
        pump.stop()
        pump.join()
    assert appended == [("late", "stdout", False)]
    assert attempts["count"] >= 2
    assert any(
        "retrying" in record.getMessage() for record in caplog.records
    )
