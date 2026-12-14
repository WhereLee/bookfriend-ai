
from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

LAYERED = {"app", "harness", "domains"}
ILLEGAL_EDGES = {
    ("bookfriend.app", "bookfriend.server"),
    ("bookfriend.harness", "bookfriend.app"),
    ("bookfriend.harness", "bookfriend.server"),
    ("bookfriend.domains", "bookfriend.app"),
    ("bookfriend.domains", "bookfriend.server"),
}

ACCEPTED_BASELINE = frozenset(
    {
        "cycle: bookfriend.book_map -> bookfriend.profile -> bookfriend.harness"
        " -> bookfriend.tools -> bookfriend.book_map",
        "cycle: bookfriend.harness -> bookfriend.tools -> bookfriend.domains"
        " -> bookfriend.harness",
        "cycle: bookfriend.harness -> bookfriend.tools -> bookfriend.harness",
        "cycle: bookfriend.harness -> bookfriend.tools -> bookfriend.usage"
        " -> bookfriend.harness",
    }
)


@dataclass(frozen=True, slots=True)
class Edge:
    source: str
    target: str


def _node(module: str) -> str:
    parts = module.split(".")
    if len(parts) >= 2 and parts[1] in LAYERED:
        return f"bookfriend.{parts[1]}"
    if len(parts) >= 2:
        return f"bookfriend.{parts[1]}"
    return "bookfriend"


def _package_parts(module: str) -> list[str]:
    return module.split(".")[:-1]


def _resolve_relative(package: str, level: int, module: str | None) -> str | None:
    base = _package_parts(package)
    if level <= 0:
        return module
    keep = len(base) - (level - 1)
    if keep < 0:
        return None
    target = base[:keep]
    if module:
        target.extend(module.split("."))
    return ".".join(target)


def _imports(path: Path, source_module: str) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = source_module
    targets: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            targets.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                resolved = _resolve_relative(package, node.level, node.module)
            else:
                resolved = node.module
            if resolved:
                targets.append(resolved)
    return targets


def scan(root: Path) -> list[Edge]:
    bookfriend = root / "bookfriend"
    edges: set[Edge] = set()
    for path in bookfriend.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        relative = path.relative_to(root).with_suffix("")
        parts = list(relative.parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        source = ".".join(parts)
        for target in _imports(path, source):
            if not target.startswith("bookfriend"):
                continue
            edge = Edge(_node(source), _node(target))
            if edge.source != edge.target:
                edges.add(edge)
    return sorted(edges, key=lambda edge: (edge.source, edge.target))


def violations(edges: list[Edge]) -> list[str]:
    found: list[str] = []
    for edge in edges:
        if (edge.source, edge.target) in ILLEGAL_EDGES:
            found.append(f"illegal edge: {edge.source} -> {edge.target}")
        if edge.target == "bookfriend.server" and edge.source != "bookfriend.__main__":
            found.append(f"entry-only module imported by {edge.source}")
    for cycle in cycles(edges):
        found.append("cycle: " + " -> ".join(cycle))
    return found


def cycles(edges: list[Edge]) -> list[list[str]]:
    graph: dict[str, list[str]] = {}
    for edge in edges:
        graph.setdefault(edge.source, []).append(edge.target)
    found: list[list[str]] = []
    visiting: list[str] = []
    seen: set[str] = set()

    def walk(node: str) -> None:
        if node in visiting:
            start = visiting.index(node)
            found.append(visiting[start:] + [node])
            return
        if node in seen:
            return
        visiting.append(node)
        for target in graph.get(node, []):
            walk(target)
        visiting.pop()
        seen.add(node)

    for node in sorted(graph):
        walk(node)
    unique: dict[tuple[str, ...], list[str]] = {}
    for cycle in found:
        key = tuple(cycle[:-1])
        unique.setdefault(key, cycle)
    return list(unique.values())


def summarize(edges: list[Edge]) -> dict[str, object]:
    nodes = sorted({edge.source for edge in edges} | {edge.target for edge in edges})
    found = violations(edges)
    return {
        "nodes": nodes,
        "edges": len(edges),
        "violations": found,
        "baseline_debt": sorted(ACCEPTED_BASELINE),
        "new_violations": [item for item in found if item not in ACCEPTED_BASELINE],
    }
