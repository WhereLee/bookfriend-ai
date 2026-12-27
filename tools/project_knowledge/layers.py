"""Module-layer classification used by the repo map and overview."""

from __future__ import annotations

from typing import Any

PYTHON_ORDER = ["(root)", "harness", "local", "novel", "novel_app"]
TYPESCRIPT_ORDER = ["(root)", "api", "components", "features", "hooks", "lib"]


def python_layer(module_name: str, rel_path: str | None = None) -> str:
    if rel_path and rel_path.startswith("src/bookfriend/"):
        rest = rel_path[len("src/bookfriend/") :]
        if "/" in rest:
            return rest.split("/", 1)[0]
        return "(root)"
    parts = module_name.split(".")
    if len(parts) <= 1:
        return "(root)"
    if len(parts) >= 3 or parts[1] in {"harness", "local", "novel", "novel_app"}:
        return parts[1]
    return "(root)"


def typescript_layer(rel_path: str) -> str:
    if not rel_path.startswith("frontend/src/"):
        return "(root)"
    rest = rel_path[len("frontend/src/") :]
    if "/" not in rest:
        return "(root)"
    return rest.split("/", 1)[0]


def _ordered(names: set[str], preferred: list[str]) -> list[str]:
    ordered = [name for name in preferred if name in names]
    ordered.extend(sorted(name for name in names if name not in preferred))
    return ordered


def layer_summary(index: dict[str, Any]) -> dict[str, Any]:
    """Return per-layer module/symbol counts and dependency edge counts."""
    symbols_by_module: dict[str, int] = {}
    for symbol in index.get("symbols", []):
        module = symbol["module"]
        symbols_by_module[module] = symbols_by_module.get(module, 0) + 1
    module_by_id = {item["id"]: item for item in index.get("modules", [])}

    groups = {"python": [], "typescript": []}
    layer_of: dict[str, tuple[str, str]] = {}
    for module in index.get("modules", []):
        if module["language"] == "python":
            layer = python_layer(module["name"], module["path"])
            language = "python"
        else:
            layer = typescript_layer(module["path"])
            language = "typescript"
        layer_of[module["id"]] = (language, layer)
        groups[language].append(
            {
                "name": layer,
                "module": module["id"],
                "path": module["path"],
                "symbols": symbols_by_module.get(module["id"], 0),
            }
        )

    summary: dict[str, Any] = {
        "python": [],
        "typescript": [],
        "edges": {"python": [], "typescript": []},
    }
    for language, order in (
        ("python", PYTHON_ORDER),
        ("typescript", TYPESCRIPT_ORDER),
    ):
        buckets: dict[str, dict[str, int]] = {}
        for entry in groups[language]:
            bucket = buckets.setdefault(
                entry["name"], {"modules": 0, "symbols": 0}
            )
            bucket["modules"] += 1
            bucket["symbols"] += entry["symbols"]
        summary[language] = [
            {"name": name, "modules": buckets[name]["modules"],
             "symbols": buckets[name]["symbols"]}
            for name in _ordered(set(buckets), order)
        ]
        edge_counts: dict[tuple[str, str], int] = {}
        for module_id, (lang, layer) in layer_of.items():
            if lang != language or module_id not in module_by_id:
                continue
            module = module_by_id[module_id]
            for target in module.get("imports", []):
                target_info = layer_of.get(target)
                if target_info is None or target_info[0] != language:
                    continue
                key = (layer, target_info[1])
                edge_counts[key] = edge_counts.get(key, 0) + 1
        ordered_names = [item["name"] for item in summary[language]]
        summary["edges"][language] = [
            {"from": key[0], "to": key[1], "count": count}
            for key, count in sorted(
                edge_counts.items(),
                key=lambda item: (ordered_names.index(item[0][0]),
                                  ordered_names.index(item[0][1])),
            )
        ]
    return summary
