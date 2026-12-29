"""测试替身：记忆抽取冷却存储的内存实现（生产默认使用 SqliteCooldownStore）。"""

from __future__ import annotations


class InMemoryCooldownStore:
    def __init__(self) -> None:
        self._current: dict | None = None

    def get(self) -> dict | None:
        return dict(self._current) if self._current is not None else None

    def set(
        self, until_ms: int, last_error: str, now_ms: int | None = None
    ) -> None:
        del now_ms
        self._current = {"until_ms": until_ms, "last_error": last_error}

    def clear(self) -> None:
        self._current = None


__all__ = ["InMemoryCooldownStore"]
