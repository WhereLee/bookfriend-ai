"""记忆系统子包（novel_app 组合层）公开入口。

使用 PEP 562 懒加载导出，避免导入 ``memory.repo`` / ``memory.constants`` 等
基础模块时连带加载生命周期、ONNX 模型与后台 worker。
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

__all__ = ["build_memory_components"]


def __getattr__(name: str) -> Any:
    if name == "build_memory_components":
        module = import_module(".lifecycle", __name__)
        return module.build_memory_components
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(__all__)
