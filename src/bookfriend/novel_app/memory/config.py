"""记忆系统配置（Spec v2 §11.2）。

`MemorySettings.from_mapping` 只做纯字典语法解析（不读全局环境），非法值严格抛
`ValueError`，不静默回退默认值；`from_env` 在解析后按 enabled 状态调用运行期就绪校验。
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from . import constants
from .repo import MemoryConfigError

_ENV_ENABLED = "BOOKFRIEND_MEMORY_ENABLED"
_ENV_PG_HOST = "BOOKFRIEND_MEMORY_PG_HOST"
_ENV_PG_PORT = "BOOKFRIEND_MEMORY_PG_PORT"
_ENV_PG_DB = "BOOKFRIEND_MEMORY_PG_DB"
_ENV_PG_USER = "BOOKFRIEND_MEMORY_PG_USER"
_ENV_PG_PASSWORD = "BOOKFRIEND_MEMORY_PG_PASSWORD"
_ENV_TURN_THRESHOLD = "BOOKFRIEND_MEMORY_TURN_THRESHOLD"
_ENV_EMBEDDING_MODEL_DIR = "BOOKFRIEND_MEMORY_EMBEDDING_MODEL_DIR"
_ENV_RERANK_MODEL_DIR = "BOOKFRIEND_MEMORY_RERANK_MODEL_DIR"

_TRUE_LITERALS = frozenset({"true", "1", "yes"})
_FALSE_LITERALS = frozenset({"false", "0", "no"})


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


def _string_or_default(raw: str | None, default: str) -> str:
    if raw is None:
        return default
    text = raw.strip()
    return text if text else default


def _password_value(raw: str | None) -> str:
    return raw if raw is not None else ""


@dataclass(frozen=True)
class MemorySettings:
    enabled: bool = constants.MEMORY_DEFAULT_ENABLED
    pg_host: str = constants.MEMORY_DEFAULT_PG_HOST
    pg_port: int = constants.MEMORY_DEFAULT_PG_PORT
    pg_db: str = constants.MEMORY_DEFAULT_PG_DB
    pg_user: str = constants.MEMORY_DEFAULT_PG_USER
    pg_password: str = ""
    turn_threshold: int = constants.MEMORY_DEFAULT_TURN_THRESHOLD
    embedding_model_dir: str = constants.EMBEDDING_MODEL_DIR_DEFAULT
    rerank_model_dir: str = constants.RERANK_MODEL_DIR_DEFAULT

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, str]) -> MemorySettings:
        enabled_raw = mapping.get(_ENV_ENABLED)
        enabled = constants.MEMORY_DEFAULT_ENABLED
        if enabled_raw is not None:
            enabled = _parse_enabled(enabled_raw)

        port_raw = mapping.get(_ENV_PG_PORT)
        pg_port = constants.MEMORY_DEFAULT_PG_PORT
        if port_raw is not None:
            pg_port = _parse_positive_int(_ENV_PG_PORT, port_raw)

        threshold_raw = mapping.get(_ENV_TURN_THRESHOLD)
        turn_threshold = constants.MEMORY_DEFAULT_TURN_THRESHOLD
        if threshold_raw is not None:
            turn_threshold = _parse_positive_int(_ENV_TURN_THRESHOLD, threshold_raw)

        return cls(
            enabled=enabled,
            pg_host=_string_or_default(mapping.get(_ENV_PG_HOST), constants.MEMORY_DEFAULT_PG_HOST),
            pg_port=pg_port,
            pg_db=_string_or_default(mapping.get(_ENV_PG_DB), constants.MEMORY_DEFAULT_PG_DB),
            pg_user=_string_or_default(mapping.get(_ENV_PG_USER), constants.MEMORY_DEFAULT_PG_USER),
            pg_password=_password_value(mapping.get(_ENV_PG_PASSWORD)),
            turn_threshold=turn_threshold,
            embedding_model_dir=_string_or_default(
                mapping.get(_ENV_EMBEDDING_MODEL_DIR), constants.EMBEDDING_MODEL_DIR_DEFAULT
            ),
            rerank_model_dir=_string_or_default(
                mapping.get(_ENV_RERANK_MODEL_DIR), constants.RERANK_MODEL_DIR_DEFAULT
            ),
        )

    @classmethod
    def from_env(cls) -> MemorySettings:
        settings = cls.from_mapping(os.environ)
        if settings.enabled:
            check_runtime_ready(settings)
        return settings


def check_runtime_ready(settings: MemorySettings) -> None:
    """运行期就绪校验：enabled 时必须具备 PG 密码且回合阈值大于 0。"""
    if settings.turn_threshold <= 0:
        raise MemoryConfigError("记忆触发回合阈值必须大于 0")
    if not settings.pg_password:
        raise MemoryConfigError("未配置 BOOKFRIEND_MEMORY_PG_PASSWORD")


__all__ = ["MemorySettings", "check_runtime_ready"]
