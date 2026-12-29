"""记忆工具与管理工具共用的调用骨架（不依赖具体门面或仓储实现）。"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any, TypeVar

from bookfriend.harness.tools import GenericCallView, ToolRuntimeError

_T = TypeVar("_T")

log = logging.getLogger(__name__)

_ErrorRule = tuple[tuple[type[BaseException], ...], str, str]


def make_call_view(
    title: str, kind: str
) -> Callable[[Mapping[str, Any]], GenericCallView]:
    def present(args: Mapping[str, Any]) -> GenericCallView:
        return GenericCallView(title=title, kind=kind, raw_input=dict(args))

    return present


def require_service(
    box: Any,
    *,
    disabled_message: str,
    not_ready_message: str,
) -> Any:
    if box.settings.enabled is False:
        raise ToolRuntimeError(disabled_message, "MEMORY_UNAVAILABLE")
    service = box.service
    if service is None:
        raise ToolRuntimeError(
            not_ready_message, "MEMORY_UNAVAILABLE", name="MemoryServiceError"
        )
    return service


def call_service(
    call: Callable[[], _T],
    *,
    log_event: str,
    infra: tuple[type[BaseException], ...],
    unavailable_message: str,
    not_found: tuple[_ErrorRule, ...] = (),
    conflict: _ErrorRule | None = None,
    invalid: _ErrorRule | None = None,
) -> _T:
    try:
        return call()
    except Exception as exc:
        for types_, message, code in not_found:
            if isinstance(exc, types_):
                raise ToolRuntimeError(
                    message, code, name="MemoryServiceError"
                ) from exc
        if conflict is not None and isinstance(exc, conflict[0]):
            raise ToolRuntimeError(
                conflict[1], conflict[2], name="MemoryServiceError"
            ) from exc
        if invalid is not None and isinstance(exc, invalid[0]):
            detail = str(getattr(exc, "message", "") or invalid[1])
            raise ToolRuntimeError(
                detail, invalid[2], name="MemoryServiceError"
            ) from exc
        if isinstance(exc, infra):
            log.warning("%s: %s", log_event, type(exc).__name__)
            raise ToolRuntimeError(
                unavailable_message,
                "MEMORY_UNAVAILABLE",
                name="MemoryServiceError",
            ) from exc
        raise


__all__ = ["call_service", "make_call_view", "require_service"]
