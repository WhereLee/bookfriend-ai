"""记忆管理员 Agent 系统（docs/memory-admin-architecture.md）公开入口。

公开 API 采用 PEP 562 懒加载：仅导入本包或其 ``constants`` 子模块时不会
连带加载工具定义、提示词上下文或记忆系统实现，避免包初始化链耦合。
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

__all__ = [
    "MEMORY_ADMIN_CONTEXT_NAME",
    "MEMORY_ADMIN_DOMAIN_ID",
    "build_memory_admin_domain",
    "build_memory_admin_prompt_context",
    "build_memory_admin_tools",
]

_LAZY_EXPORTS = {
    "MEMORY_ADMIN_CONTEXT_NAME": ".constants",
    "MEMORY_ADMIN_DOMAIN_ID": ".constants",
    "build_memory_admin_domain": ".assembly",
    "build_memory_admin_prompt_context": ".context",
    "build_memory_admin_tools": ".tools",
}


def __getattr__(name: str) -> Any:
    module_name = _LAZY_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = import_module(module_name, __name__)
    return getattr(module, name)


def __dir__() -> list[str]:
    return sorted(__all__)
