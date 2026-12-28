"""书友产品应用层（公开入口采用 PEP 562 懒加载，不急切装配 feature）。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

__all__ = ["build_novel_feature"]


def __getattr__(name: str) -> Any:
    if name == "build_novel_feature":
        module = import_module(".feature", __name__)
        return module.build_novel_feature
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(__all__)
