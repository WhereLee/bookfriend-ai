from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

DEFAULT_INSTRUCTIONS_FILE = "AGENTS.md"
DEFAULT_INSTRUCTIONS_MAX_BYTES = 64 * 1024
_DISABLED = {"off", "none", "0", "false", "disabled", "no"}
_SPLIT = re.compile(r"[,;\n]+")


@dataclass(frozen=True)
class LoadedInstructions:
    files: tuple[str, ...]
    text: str


def parse_instruction_files(raw: str) -> tuple[tuple[str, ...], bool]:
    value = raw.strip()
    if not value:
        return (DEFAULT_INSTRUCTIONS_FILE,), True
    if value.lower() in _DISABLED:
        return (), False
    names = tuple(part.strip() for part in _SPLIT.split(value) if part.strip())
    return names, False


def discover_instruction_files(
    explicit: Sequence[str] | None,
) -> tuple[str, ...]:
    if explicit is None:
        path = Path.cwd() / DEFAULT_INSTRUCTIONS_FILE
        return (DEFAULT_INSTRUCTIONS_FILE,) if path.is_file() else ()
    return tuple(explicit)


def load_instructions(
    files: Sequence[str],
    *,
    max_bytes: int,
    base_dir: Path | None = None,
) -> LoadedInstructions:
    if max_bytes <= 0:
        raise ValueError("instructions max bytes must be positive")
    root = Path.cwd() if base_dir is None else Path(base_dir)
    loaded: list[str] = []
    display: list[str] = []
    total = 0
    for name in files:
        path = Path(name).expanduser()
        if not path.is_absolute():
            path = root / path
        if not path.is_file():
            raise ValueError(f"instructions file not found: {name}")
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise ValueError(f"instructions file unreadable: {name}: {exc}") from exc
        total += len(data)
        if total > max_bytes:
            raise ValueError(
                f"instructions exceed {max_bytes} bytes: {name}"
            )
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(
                f"instructions file is not valid UTF-8: {name}"
            ) from exc
        text = text.strip()
        if not text:
            continue
        label = path.name if path.is_absolute() else name
        display.append(label)
        loaded.append(f"## Instructions from {label}\n{text}")
    return LoadedInstructions(files=tuple(display), text="\n\n".join(loaded))


__all__ = [
    "DEFAULT_INSTRUCTIONS_FILE",
    "DEFAULT_INSTRUCTIONS_MAX_BYTES",
    "LoadedInstructions",
    "discover_instruction_files",
    "load_instructions",
    "parse_instruction_files",
]
