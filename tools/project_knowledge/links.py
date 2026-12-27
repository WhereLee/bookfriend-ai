"""Local Markdown link validation for the documented documentation scope."""

from __future__ import annotations

import posixpath
import re
from pathlib import Path
from urllib.parse import unquote

from .common import error
from .markdown import iter_links
from .paths import GENERATED_FILES, RepoFiles, read_repo_text, walk_repo

_LINK_FILES = (
    "README.md",
    "AGENTS.md",
    "docs/**/*.md",
    "frontend/README.md",
    "src/bookfriend/harness/AGENTS.md",
)
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_EXTERNAL_PREFIXES = ("//", "#", "mailto:", "tel:", "data:", "javascript:", "cite:")


def link_scope_files(listing: RepoFiles) -> list[str]:
    selected: list[str] = []
    for rel in listing.files:
        if rel in _LINK_FILES:
            selected.append(rel)
        elif rel.startswith("docs/") and rel.endswith(".md"):
            selected.append(rel)
    return sorted(set(selected))


def is_external_target(target: str) -> bool:
    text = target.strip()
    if not text:
        return True
    lower = text.lower()
    if lower.startswith(_EXTERNAL_PREFIXES):
        return True
    if _SCHEME_RE.match(text):
        return True
    return False


def check_links(repo: Path, listing: RepoFiles | None = None) -> list[dict[str, str]]:
    """Validate relative inline Markdown links and return ``links`` errors."""
    listing = listing or walk_repo(repo)
    file_set = listing.file_set
    dir_set = listing.dir_set
    # README/AGENTS link to generated artifacts; update validates links before
    # writing them, and check reports missing artifacts via freshness instead.
    planned_outputs = set(GENERATED_FILES)
    errors: list[dict[str, str]] = []
    for source in link_scope_files(listing):
        try:
            text = read_repo_text(repo, source)
        except Exception:
            continue
        for line, target in iter_links(text):
            if is_external_target(target):
                continue
            stripped = target.strip()
            if stripped.startswith("<") and stripped.endswith(">"):
                stripped = stripped[1:-1].strip()
            without_fragment = stripped.split("#", 1)[0]
            if not without_fragment:
                continue
            decoded = unquote(without_fragment)
            base_dir = posixpath.dirname(source)
            if decoded.startswith("/"):
                joined = decoded.lstrip("/")
            else:
                joined = posixpath.join(base_dir, decoded)
            resolved = posixpath.normpath(joined)
            if resolved == ".":
                resolved = ""
            if resolved == ".." or resolved.startswith("../"):
                errors.append(
                    error(
                        "links",
                        f"{source}:{line} 本地链接越出仓库：{target}",
                    )
                )
                continue
            probe = resolved.rstrip("/")
            if probe in file_set or probe in dir_set or probe in planned_outputs:
                continue
            if probe == "" and "" in dir_set:
                continue
            errors.append(
                error(
                    "links",
                    f"{source}:{line} 本地链接目标不存在：{target}（解析为 {probe or '.'}）",
                )
            )
    return errors
