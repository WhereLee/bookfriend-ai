from __future__ import annotations

from typing import Any, Mapping

NOVEL_MODE_METADATA_KEY = "mode"
NOVEL_MODE_REGULAR = "regular"
NOVEL_MODE_RESEARCH = "research"
NOVEL_MODES = (NOVEL_MODE_REGULAR, NOVEL_MODE_RESEARCH)
DEFAULT_NOVEL_MODE = NOVEL_MODE_REGULAR
LEGACY_NOVEL_MODE = NOVEL_MODE_RESEARCH


def normalize_novel_mode(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if normalized in NOVEL_MODES:
        return normalized
    return None


def metadata_novel_mode(metadata: Any) -> str:
    if not isinstance(metadata, Mapping):
        return LEGACY_NOVEL_MODE
    normalized = normalize_novel_mode(metadata.get(NOVEL_MODE_METADATA_KEY))
    return normalized if normalized is not None else LEGACY_NOVEL_MODE


def session_novel_mode(header: Any) -> str:
    return metadata_novel_mode(getattr(header, "metadata", None))


__all__ = [
    "DEFAULT_NOVEL_MODE",
    "LEGACY_NOVEL_MODE",
    "NOVEL_MODES",
    "NOVEL_MODE_METADATA_KEY",
    "NOVEL_MODE_REGULAR",
    "NOVEL_MODE_RESEARCH",
    "metadata_novel_mode",
    "normalize_novel_mode",
    "session_novel_mode",
]
