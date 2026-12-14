
from __future__ import annotations

import logging

from bookfriend.logging_setup import (
    bind_request_id,
    build_file_handler,
    log_file_path,
    reset_request_id,
)


def test_file_handler_writes_request_scoped_lines(tmp_path) -> None:
    path = tmp_path / "logs" / "bookfriend.log"
    handler = build_file_handler(path)
    logger = logging.getLogger("bookfriend.tests.logfile")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.addHandler(handler)
    token = bind_request_id("req-1234")
    try:
        logger.info("probe line")
    finally:
        reset_request_id(token)
        logger.removeHandler(handler)
        handler.close()

    text = path.read_text(encoding="utf-8")
    assert "probe line" in text
    assert "[req-1234]" in text


def test_log_file_path_env_override(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("BOOKFRIEND_LOG_FILE", raising=False)
    assert log_file_path() is not None

    monkeypatch.setenv("BOOKFRIEND_LOG_FILE", "0")
    assert log_file_path() is None

    custom = tmp_path / "x.log"
    monkeypatch.setenv("BOOKFRIEND_LOG_FILE", str(custom))
    assert log_file_path() == custom
