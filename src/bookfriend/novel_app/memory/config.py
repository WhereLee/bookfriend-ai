"""记忆系统配置（SQLite Schema v7 版，无 FTS5/向量）。

`MemorySettings.from_mapping` 只做纯字典语法解析（不读全局环境），非法值严格抛
`ValueError`，不静默回退默认值；`from_env` 在解析后按 enabled 状态调用运行期就绪校验。
记忆库默认位于数据目录下的 ``memory.sqlite3``，可用 ``BOOKFRIEND_MEMORY_DB_PATH`` 覆盖。
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from . import constants
from .repo import MemoryConfigError

_ENV_ENABLED = "BOOKFRIEND_MEMORY_ENABLED"
_ENV_TURN_THRESHOLD = "BOOKFRIEND_MEMORY_TURN_THRESHOLD"
_ENV_DB_PATH = "BOOKFRIEND_MEMORY_DB_PATH"

_TRUE_LITERALS = frozenset({"true", "1", "yes"})
_FALSE_LITERALS = frozenset({"false", "0", "no"})
_DEFAULT_DB_FILENAME = "memory.sqlite3"


def _parse_enabled(raw: str) -> bool:
    text = raw.strip().lower()
    if text in _TRUE_LITERALS:
        return True
    if text in _FALSE_LITERALS:
        return False
    raise ValueError(f"{_ENV_ENABLED} 必须是 true/1/yes 或 false/0/no，实际值不受支持")


def _parse_positive_int(name: str, raw: str) -> int:
    text = raw.strip()
    digits = text[1:] if text[:1] in ("+", "-") else text
    if not digits.isdigit():
        raise ValueError(f"{name} 必须是正整数")
    value = int(text)
    if value <= 0:
        raise ValueError(f"{name} 必须是正整数")
    return value


@dataclass(frozen=True)
class MemorySettings:
    enabled: bool = constants.MEMORY_DEFAULT_ENABLED
    turn_threshold: int = constants.MEMORY_DEFAULT_TURN_THRESHOLD
    db_path: str = ""

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, str]) -> MemorySettings:
        enabled_raw = mapping.get(_ENV_ENABLED)
        enabled = constants.MEMORY_DEFAULT_ENABLED
        if enabled_raw is not None:
            enabled = _parse_enabled(enabled_raw)

        threshold_raw = mapping.get(_ENV_TURN_THRESHOLD)
        turn_threshold = constants.MEMORY_DEFAULT_TURN_THRESHOLD
        if threshold_raw is not None:
            turn_threshold = _parse_positive_int(_ENV_TURN_THRESHOLD, threshold_raw)

        db_path_raw = mapping.get(_ENV_DB_PATH)
        db_path = "" if db_path_raw is None else db_path_raw.strip()

        return cls(
            enabled=enabled,
            turn_threshold=turn_threshold,
            db_path=db_path,
        )

    @classmethod
    def from_env(cls) -> MemorySettings:
        settings = cls.from_mapping(os.environ)
        if settings.enabled:
            check_runtime_ready(settings)
        return settings

    def with_data_dir(self, data_dir: str | Path | None) -> MemorySettings:
        """未显式配置 db_path 时解析为 ``<data_dir>/memory.sqlite3``。"""
        if self.db_path.strip():
            return self
        base = Path(data_dir) if data_dir is not None else Path(".")
        return replace(self, db_path=str(base / _DEFAULT_DB_FILENAME))


def check_runtime_ready(settings: MemorySettings) -> None:
    """运行期就绪校验：回合阈值必须大于 0，显式库路径不能指向目录。"""
    if settings.turn_threshold <= 0:
        raise MemoryConfigError("记忆触发回合阈值必须大于 0")
    configured = settings.db_path.strip()
    if configured:
        path = Path(configured)
        if path.exists() and path.is_dir():
            raise MemoryConfigError("记忆库路径不能是目录")


__all__ = ["MemorySettings", "check_runtime_ready"]
