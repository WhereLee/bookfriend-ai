
from __future__ import annotations

import logging
from typing import Any, Callable

log = logging.getLogger("bookfriend.harness.callbacks")


def note_failure(
    label: str,
    error: BaseException | None = None,
    *,
    logger: logging.Logger | None = None,
) -> None:

    exc_info: Any = (
        True
        if error is None
        else (type(error), error, error.__traceback__)
    )
    (logger or log).warning("%s failed; continuing", label, exc_info=exc_info)


def run_callback(
    callback: Callable[..., Any],
    *args: Any,
    label: str,
    logger: logging.Logger | None = None,
    **kwargs: Any,
) -> bool:

    try:
        callback(*args, **kwargs)
    except Exception as error:
        note_failure(label, error, logger=logger)
        return False
    return True


__all__ = ["note_failure", "run_callback"]
