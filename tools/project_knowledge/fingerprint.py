"""Deterministic source fingerprint for the knowledge input scope."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from .common import KnowledgeError
from .paths import RepoFiles, input_files, normalize_newlines


@dataclass(frozen=True)
class Fingerprint:
    value: str
    inputs: int
    files: tuple[str, ...]


def _normalised_bytes(repo: Path, rel: str) -> bytes:
    try:
        raw = (repo / rel).read_bytes()
    except OSError as exc:
        raise KnowledgeError("index", f"无法读取输入文件 {rel}") from exc
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise KnowledgeError("index", f"输入文件不是合法 UTF-8：{rel}") from exc
    return normalize_newlines(text).encode("utf-8")


def compute_fingerprint(repo: Path, listing: RepoFiles | None = None) -> Fingerprint:
    """Hash LF-normalised contents plus repo-relative paths.

    Format: for each sorted POSIX path, ``path + NUL + sha256(content) + LF``;
    then SHA-256 over the concatenation. No timestamps, absolute paths or
    git metadata are included, so Windows/Linux checkouts agree.
    """
    files = input_files(repo, listing)
    digest = hashlib.sha256()
    for rel in files:
        content_hash = hashlib.sha256(_normalised_bytes(repo, rel)).hexdigest()
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(content_hash.encode("ascii"))
        digest.update(b"\n")
    return Fingerprint(value=digest.hexdigest(), inputs=len(files), files=tuple(files))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
