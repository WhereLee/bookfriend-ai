from __future__ import annotations

import logging
import os
import sys
import uuid
from contextvars import ContextVar, Token
from logging.handlers import RotatingFileHandler
from pathlib import Path

_request_id: ContextVar[str] = ContextVar("bookfriend_request_id", default="")

LOGGER_NAME = "bookfriend"
LOG_FORMAT = "%(asctime)s %(levelname)s [%(request_id)s] %(name)s: %(message)s"
DEFAULT_LOG_FILE = Path(__file__).resolve().parents[2] / "logs" / "bookfriend.log"
MAX_LOG_BYTES = 20 * 1024 * 1024
LOG_BACKUPS = 10


def new_request_id() -> str:
    return uuid.uuid4().hex[:16]


def get_request_id() -> str:
    return _request_id.get()


def bind_request_id(value: str) -> Token[str]:
    return _request_id.set(value)


def reset_request_id(token: Token[str]) -> None:
    _request_id.reset(token)


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = get_request_id() or "-"
        return True


def get_logger(name: str = LOGGER_NAME) -> logging.Logger:
    return logging.getLogger(name)


def log_file_path() -> Path | None:
    value = os.environ.get("BOOKFRIEND_LOG_FILE", "").strip()
    if value.lower() in ("0", "off", "false", "none"):
        return None
    if value:
        return Path(value).expanduser()
    return DEFAULT_LOG_FILE


def build_file_handler(path: Path) -> RotatingFileHandler:
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        path,
        maxBytes=MAX_LOG_BYTES,
        backupCount=LOG_BACKUPS,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler.addFilter(RequestIdFilter())
    return handler


def configure_logging() -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        handler.addFilter(RequestIdFilter())
        logger.addHandler(handler)
        file_path = log_file_path()
        if file_path is not None:
            logger.addHandler(build_file_handler(file_path))
    level = os.environ.get("BOOKFRIEND_LOG_LEVEL", "INFO").strip().upper()
    logger.setLevel(getattr(logging, level, logging.INFO))
    logger.propagate = False
    return logger
