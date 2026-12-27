"""Repository paths, safe file enumeration and glob matching."""

from __future__ import annotations

import os
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path

from .common import KnowledgeError

DEFAULT_REPO = Path(__file__).resolve().parents[2]

REGISTRY_FILES = (
    "docs/project/contracts.json",
    "docs/project/decisions.json",
    "docs/project/benchmark-cases.json",
)

GENERATED_DIR = "docs/project/generated"
GENERATED_FILES = (
    "docs/project/generated/index.json",
    "docs/project/generated/repo-map.md",
    "docs/project/generated/manifest.json",
)

# Repository-relative directories that never enter the knowledge universe:
# VCS, dependencies, caches, generated web bundles and local runtime data/logs.
_SKIP_TOP = {
    ".git",
    ".venv",
    "data",
    "logs",
    ".workbuddy",
    "node_modules",
}
_SKIP_ANY = {
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".vite",
}
_SKIP_PREFIXES = (
    "frontend/node_modules",
    "frontend/test-results",
    "frontend/playwright-report",
    "frontend/coverage",
    "src/bookfriend/local/web",
)
_SKIP_FILES = {
    ".coverage",
    ".DS_Store",
    "Thumbs.db",
}

_SENSITIVE_DIRS = {".git", ".venv", "data", "logs", "node_modules", "__pycache__"}
_SENSITIVE_NAMES = {".env"}


def resolve_repo(value: str | None) -> Path:
    """Resolve ``--repo`` or fall back to the repository containing this tool."""
    if value is None:
        return DEFAULT_REPO
    if not value.strip():
        raise KnowledgeError("usage", "--repo 不能为空")
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    try:
        path = path.resolve()
    except OSError as exc:
        raise KnowledgeError("usage", "指定的仓库目录不可用") from exc
    if not path.is_dir():
        raise KnowledgeError("usage", "指定的仓库目录不存在或不是目录")
    return path


def to_repo_rel(repo: Path, value: str) -> str | None:
    """Convert a user supplied path to a repo-relative POSIX path.

    Returns ``None`` when the value points outside the repository (absolute
    paths from another root, ``..`` escapes, or drive-qualified paths).
    """
    text = value.strip()
    if not text:
        return None
    raw = Path(text.replace("\\", "/"))
    if raw.is_absolute() or re.match(r"^[A-Za-z]:", text):
        try:
            rel = raw.resolve().relative_to(repo.resolve())
        except (OSError, ValueError):
            return None
        rel_posix = rel.as_posix()
        return "" if rel_posix == "." else rel_posix
    normal = posixpath.normpath(text.replace("\\", "/"))
    if normal in {".", ""}:
        return ""
    if normal == ".." or normal.startswith("../") or normal.startswith("/"):
        return None
    return normal


def is_sensitive(rel: str) -> bool:
    """True when a path must never be read or echoed from local data dirs."""
    if not rel:
        return False
    parts = [part for part in rel.split("/") if part]
    if not parts:
        return False
    if any(part in _SENSITIVE_DIRS for part in parts):
        return True
    name = parts[-1]
    if name in _SENSITIVE_NAMES:
        return True
    if name.startswith(".env.") and name != ".env.example":
        return True
    return False


@dataclass(frozen=True)
class RepoFiles:
    """Snapshot of the repository's non-sensitive file listing."""

    files: tuple[str, ...]
    dirs: tuple[str, ...]
    file_set: frozenset[str]
    dir_set: frozenset[str]

    @property
    def test_files(self) -> tuple[str, ...]:
        return tuple(path for path in self.files if is_test_file(path))


def _skip_dir(rel: str, name: str) -> bool:
    if rel in {".git", ".venv", "data", "logs", ".workbuddy"}:
        return True
    if name in _SKIP_ANY:
        return True
    if name == "node_modules":
        return True
    for prefix in _SKIP_PREFIXES:
        if rel == prefix or rel.startswith(prefix + "/"):
            return True
    return False


def walk_repo(repo: Path) -> RepoFiles:
    """List repository files/directories deterministically, excluding secrets."""
    files: list[str] = []
    dirs: list[str] = [""]
    root = str(repo)
    for current, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        rel_dir = Path(current).relative_to(repo).as_posix()
        if rel_dir == ".":
            rel_dir = ""
        kept_dirs: list[str] = []
        for name in sorted(dirnames):
            rel = f"{rel_dir}/{name}" if rel_dir else name
            if _skip_dir(rel, name):
                continue
            kept_dirs.append(name)
            dirs.append(rel)
        dirnames[:] = kept_dirs
        for name in sorted(filenames):
            rel = f"{rel_dir}/{name}" if rel_dir else name
            if name in _SKIP_FILES or name.endswith((".pyc", ".pyo")):
                continue
            if is_sensitive(rel):
                continue
            files.append(rel)
    files.sort()
    dirs = sorted(set(dirs))
    return RepoFiles(
        files=tuple(files),
        dirs=tuple(dirs),
        file_set=frozenset(files),
        dir_set=frozenset(dirs),
    )


def input_files(repo: Path, listing: RepoFiles | None = None) -> list[str]:
    """Return the fingerprint/index input scope (README §3)."""
    listing = listing or walk_repo(repo)
    selected: list[str] = []
    for rel in listing.files:
        name = rel.rsplit("/", 1)[-1]
        if rel.startswith("src/bookfriend/") and name.endswith(".py"):
            selected.append(rel)
        elif rel.startswith("frontend/src/") and name.endswith((".ts", ".tsx")):
            selected.append(rel)
        elif rel.startswith("tests/") and name.endswith(".py"):
            selected.append(rel)
        elif rel.startswith("frontend/tests/") and name.endswith((".ts", ".tsx")):
            selected.append(rel)
        elif rel.startswith("frontend/e2e/") and name.endswith((".ts", ".tsx", ".py")):
            selected.append(rel)
        elif rel in REGISTRY_FILES:
            selected.append(rel)
    return sorted(set(selected))


def is_test_file(rel: str) -> bool:
    """Test universe used for contract/decision test anchors."""
    if rel.startswith("tests/"):
        name = rel.rsplit("/", 1)[-1]
        return name.startswith("test_") and name.endswith(".py")
    if rel.startswith("frontend/tests/"):
        return True
    if rel.startswith("frontend/e2e/"):
        return True
    return False


def is_safe_repo_pattern(pattern: str) -> bool:
    """Validate a repo-relative POSIX glob pattern."""
    if not isinstance(pattern, str) or not pattern.strip():
        return False
    if pattern != pattern.strip():
        return False
    if "\\" in pattern or pattern.startswith("/"):
        return False
    if re.match(r"^[A-Za-z]:", pattern):
        return False
    if any(segment == ".." for segment in pattern.split("/")):
        return False
    return True


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Translate ``*`` (no slash), ``**`` (any depth) and ``?`` globs."""
    out: list[str] = []
    index = 0
    length = len(pattern)
    while index < length:
        char = pattern[index]
        if char == "*":
            end = index
            while end < length and pattern[end] == "*":
                end += 1
            if end - index >= 2:
                if end < length and pattern[end] == "/":
                    out.append("(?:.*/)?")
                    index = end + 1
                else:
                    out.append(".*")
                    index = end
            else:
                out.append("[^/]*")
                index += 1
        elif char == "?":
            out.append("[^/]")
            index += 1
        else:
            out.append(re.escape(char))
            index += 1
    return re.compile("^" + "".join(out) + "$")


def glob_match(pattern: str, path: str) -> bool:
    """Match a repo-relative POSIX path against a glob pattern."""
    return bool(glob_to_regex(pattern).match(path))


def match_any(patterns: list[str], path: str) -> list[str]:
    """Return patterns that match a path (deterministic input order)."""
    return [pattern for pattern in patterns if glob_match(pattern, path)]


def normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def read_repo_text(repo: Path, rel: str) -> str:
    """Read UTF-8 (BOM tolerant) text with LF newlines, no path in errors."""
    try:
        raw = (repo / rel).read_bytes()
    except OSError as exc:
        raise KnowledgeError("index", f"无法读取文件 {rel}") from exc
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise KnowledgeError("index", f"文件不是合法 UTF-8：{rel}") from exc
    return normalize_newlines(text)


def format_rel(repo: Path, path: Path) -> str:
    """Best-effort repo-relative POSIX path for messages/artifacts."""
    try:
        rel = path.resolve().relative_to(repo.resolve()).as_posix()
    except (OSError, ValueError):
        return path.name
    return rel or "."
