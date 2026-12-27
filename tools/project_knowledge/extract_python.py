"""Static Python fact extraction (AST only, no product imports)."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .common import KnowledgeError
from .paths import read_repo_text

HTTP_METHODS = {"get", "post", "put", "patch", "delete", "options", "head"}
TOOL_CALLS = {"ToolDefinition", "ToolSpec"}
_UNION_WRAPPERS = {"Optional", "Union", "Annotated", "Final"}
_COLLECTION_WRAPPERS = {
    "list",
    "tuple",
    "set",
    "frozenset",
    "dict",
    "Mapping",
    "Sequence",
    "Iterable",
    "Iterator",
    "AsyncIterator",
    "Awaitable",
}


def module_name_for_path(rel: str) -> str:
    """Dotted module name for ``src/bookfriend/**`` file path."""
    stem = rel
    if stem.startswith("src/"):
        stem = stem[4:]
    if stem.endswith(".py"):
        stem = stem[:-3]
    parts = stem.split("/")
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


@dataclass
class _Module:
    rel: str
    name: str
    id: str
    is_package: bool
    tree: ast.Module
    text: str
    line_count: int
    imports: set[str] = field(default_factory=set)
    import_aliases: dict[str, str] = field(default_factory=dict)
    symbol_aliases: dict[str, tuple[str, str]] = field(default_factory=dict)
    star_modules: list[str] = field(default_factory=list)


@dataclass
class _ClassInfo:
    id: str
    module_id: str
    name: str
    node: ast.ClassDef
    methods: dict[str, str] = field(default_factory=dict)
    base_exprs: list[ast.expr] = field(default_factory=list)
    bases: list[str] = field(default_factory=list)
    attr_types: dict[str, str] = field(default_factory=dict)


@dataclass
class PythonScan:
    modules: list[dict[str, Any]]
    symbols: list[dict[str, Any]]
    calls: list[dict[str, Any]]
    routes: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    source_kinds: list[dict[str, Any]]


def _symbol_id(module_id: str, qualified: str) -> str:
    return f"{module_id}:{qualified}"


def _end_line(node: ast.AST) -> int:
    return int(getattr(node, "end_lineno", None) or getattr(node, "lineno", 1))


def _dotted(node: ast.AST) -> list[str] | None:
    parts: list[str] = []
    current: ast.AST | None = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name):
        parts.append(current.id)
        return list(reversed(parts))
    return None


def _collect_symbols(mod: _Module) -> list[dict[str, Any]]:
    symbols: list[dict[str, Any]] = []
    for node in mod.tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols.append(
                {
                    "id": _symbol_id(mod.id, node.name),
                    "name": node.name,
                    "qualified": node.name,
                    "module": mod.id,
                    "kind": "function",
                    "path": mod.rel,
                    "line": node.lineno,
                    "endLine": _end_line(node),
                }
            )
        elif isinstance(node, ast.ClassDef):
            symbols.append(
                {
                    "id": _symbol_id(mod.id, node.name),
                    "name": node.name,
                    "qualified": node.name,
                    "module": mod.id,
                    "kind": "class",
                    "path": mod.rel,
                    "line": node.lineno,
                    "endLine": _end_line(node),
                }
            )
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qualified = f"{node.name}.{child.name}"
                    symbols.append(
                        {
                            "id": _symbol_id(mod.id, qualified),
                            "name": child.name,
                            "qualified": qualified,
                            "module": mod.id,
                            "kind": "method",
                            "path": mod.rel,
                            "line": child.lineno,
                            "endLine": _end_line(child),
                        }
                    )
    return symbols


class _Resolver:
    """Import/symbol/class resolution for one scan."""

    def __init__(self, modules: dict[str, _Module], symbol_maps: dict[str, dict[str, str]]):
        self.modules = modules
        self.by_name = {mod.name: mod for mod in modules.values()}
        self.symbol_maps = symbol_maps
        self.classes: dict[str, _ClassInfo] = {}
        self.class_by_key: dict[tuple[str, str], str] = {}

    # -- import phase -----------------------------------------------------
    def _relative_base(self, mod: _Module, node: ast.ImportFrom) -> str | None:
        if node.level == 0:
            return node.module or ""
        parts = mod.name.split(".")
        anchor = parts if mod.is_package else parts[:-1]
        drop = node.level - 1
        if drop > len(anchor):
            return None
        base_parts = anchor[: len(anchor) - drop] if drop else anchor
        if node.module:
            base_parts = base_parts + node.module.split(".")
        return ".".join(base_parts)

    def resolve_imports(self, mod: _Module) -> None:
        for node in mod.tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    target = self.by_name.get(alias.name)
                    if target is not None and target.id != mod.id:
                        mod.imports.add(target.id)
                    if alias.asname:
                        if target is not None:
                            mod.import_aliases[alias.asname] = alias.name
                    elif alias.name in self.by_name:
                        # ``import a.b.c`` binds ``a``; chain matching also
                        # understands raw dotted paths, so no alias is needed.
                        pass
            elif isinstance(node, ast.ImportFrom):
                base = self._relative_base(mod, node)
                if base is None:
                    continue
                base_module = self.by_name.get(base)
                if base_module is not None and base_module.id != mod.id:
                    mod.imports.add(base_module.id)
                for alias in node.names:
                    if alias.name == "*":
                        if base_module is not None:
                            mod.star_modules.append(base_module.id)
                        continue
                    sub_name = f"{base}.{alias.name}" if base else alias.name
                    sub_module = self.by_name.get(sub_name)
                    if sub_module is not None and sub_module.id != mod.id:
                        mod.imports.add(sub_module.id)
                    local = alias.asname or alias.name
                    if sub_module is not None:
                        mod.import_aliases[local] = sub_name
                    if base_module is not None:
                        mod.symbol_aliases[local] = (base_module.id, alias.name)

    # -- class phase ------------------------------------------------------
    def build_classes(self, mod: _Module) -> None:
        for node in mod.tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            class_id = _symbol_id(mod.id, node.name)
            info = _ClassInfo(
                id=class_id,
                module_id=mod.id,
                name=node.name,
                node=node,
                base_exprs=list(node.bases),
            )
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    info.methods[child.name] = _symbol_id(
                        mod.id, f"{node.name}.{child.name}"
                    )
            self.classes[class_id] = info
            self.class_by_key[(mod.id, node.name)] = class_id

    def resolve_bases(self) -> None:
        for info in self.classes.values():
            mod = self.modules[info.module_id]
            for expr in info.base_exprs:
                unwrapped = expr.value if isinstance(expr, ast.Subscript) else expr
                class_id = self.class_expr(mod, unwrapped)
                if class_id is not None and class_id != info.id:
                    info.bases.append(class_id)

    # -- class name resolution -------------------------------------------
    def class_name(self, mod: _Module, name: str) -> str | None:
        target = self.class_by_key.get((mod.id, name))
        if target is not None:
            return target
        alias = mod.symbol_aliases.get(name)
        if alias is not None:
            target = self.class_by_key.get(alias)
            if target is not None:
                return target
        for star in mod.star_modules:
            target = self.class_by_key.get((star, name))
            if target is not None:
                return target
        return None

    def class_chain(self, mod: _Module, parts: list[str]) -> str | None:
        candidates: list[list[str]] = []
        if parts and parts[0] in mod.import_aliases:
            candidates.append(mod.import_aliases[parts[0]].split(".") + parts[1:])
        candidates.append(parts)
        for full in candidates:
            for cut in range(len(full) - 1, 0, -1):
                module_name = ".".join(full[:cut])
                target = self.by_name.get(module_name)
                if target is None:
                    continue
                rest = full[cut:]
                if len(rest) == 1:
                    class_id = self.class_by_key.get((target.id, rest[0]))
                    if class_id is not None:
                        return class_id
                break
        return None

    def class_expr(self, mod: _Module, expr: ast.expr | None) -> str | None:
        if expr is None:
            return None
        if isinstance(expr, ast.Name):
            return self.class_name(mod, expr.id)
        if isinstance(expr, ast.Attribute):
            parts = _dotted(expr)
            if parts:
                return self.class_chain(mod, parts)
            return None
        if isinstance(expr, ast.Await):
            return self.class_expr(mod, expr.value)
        if isinstance(expr, ast.Subscript):
            value_name = expr.value.id if isinstance(expr.value, ast.Name) else None
            if value_name in _UNION_WRAPPERS or value_name == "Annotated":
                elements = (
                    expr.slice.elts if isinstance(expr.slice, ast.Tuple) else [expr.slice]
                )
                for element in elements:
                    found = self.class_expr(mod, element)
                    if found is not None:
                        return found
            return None
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitOr):
            return self.class_expr(mod, expr.left) or self.class_expr(mod, expr.right)
        return None

    def class_from_value(self, mod: _Module, expr: ast.expr | None) -> str | None:
        if expr is None:
            return None
        if isinstance(expr, ast.Await):
            return self.class_from_value(mod, expr.value)
        if isinstance(expr, ast.Call):
            return self.class_expr(mod, expr.func)
        return None

    def lookup_method(self, class_id: str, method: str, seen: set[str] | None = None) -> str | None:
        seen = seen or set()
        if class_id in seen:
            return None
        seen.add(class_id)
        info = self.classes.get(class_id)
        if info is None:
            return None
        if method in info.methods:
            return info.methods[method]
        for base in info.bases:
            found = self.lookup_method(base, method, seen)
            if found is not None:
                return found
        return None

    def lookup_attr_type(self, class_id: str, attr: str, seen: set[str] | None = None) -> str | None:
        seen = seen or set()
        if class_id in seen:
            return None
        seen.add(class_id)
        info = self.classes.get(class_id)
        if info is None:
            return None
        if attr in info.attr_types:
            return info.attr_types[attr]
        for base in info.bases:
            found = self.lookup_attr_type(base, attr, seen)
            if found is not None:
                return found
        return None

    # -- binding resolution ----------------------------------------------
    def name_symbol(self, mod: _Module, name: str) -> str | None:
        local = self.symbol_maps.get(mod.id, {}).get(name)
        if local is not None:
            return local
        alias = mod.symbol_aliases.get(name)
        if alias is not None:
            found = self.symbol_maps.get(alias[0], {}).get(alias[1])
            if found is not None:
                return found
        for star in mod.star_modules:
            found = self.symbol_maps.get(star, {}).get(name)
            if found is not None:
                return found
        return None

    def chain_symbols(self, mod: _Module, parts: list[str]) -> list[str]:
        targets: list[str] = []
        candidates: list[list[str]] = []
        if parts and parts[0] in mod.import_aliases:
            candidates.append(mod.import_aliases[parts[0]].split(".") + parts[1:])
        candidates.append(parts)
        for full in candidates:
            for cut in range(len(full) - 1, 0, -1):
                module_name = ".".join(full[:cut])
                target = self.by_name.get(module_name)
                if target is None:
                    continue
                rest = full[cut:]
                if len(rest) == 1:
                    found = self.symbol_maps.get(target.id, {}).get(rest[0])
                    if found is not None:
                        targets.append(found)
                elif len(rest) == 2:
                    class_id = self.class_by_key.get((target.id, rest[0]))
                    if class_id is not None:
                        method = self.lookup_method(class_id, rest[1])
                        if method is not None:
                            targets.append(method)
                break
        return targets


def _annotation_class(resolver: _Resolver, mod: _Module, annotation: ast.expr | None) -> str | None:
    if annotation is None:
        return None
    if isinstance(annotation, ast.Subscript):
        value_name = annotation.value.id if isinstance(annotation.value, ast.Name) else None
        if value_name in _UNION_WRAPPERS or value_name == "Annotated":
            elements = (
                annotation.slice.elts
                if isinstance(annotation.slice, ast.Tuple)
                else [annotation.slice]
            )
            for element in elements:
                found = resolver.class_expr(mod, element)
                if found is not None:
                    return found
        if value_name in _COLLECTION_WRAPPERS:
            return None
        return resolver.class_expr(mod, annotation)
    return resolver.class_expr(mod, annotation)


def _infer_locals(resolver: _Resolver, mod: _Module, func: ast.AST) -> dict[str, str]:
    mapping: dict[str, str] = {}
    args = getattr(func, "args", None)
    if isinstance(args, ast.arguments):
        all_args = list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs)
        for arg in all_args:
            found = _annotation_class(resolver, mod, arg.annotation)
            if found is not None:
                mapping[arg.arg] = found
    candidates: list[ast.AST] = []
    for node in ast.walk(func):
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            candidates.append(node)
    candidates.sort(key=lambda item: (getattr(item, "lineno", 0), getattr(item, "col_offset", 0)))
    for node in candidates:
        if isinstance(node, ast.Assign):
            targets = [target for target in node.targets if isinstance(target, ast.Name)]
            found = resolver.class_from_value(mod, node.value)
            for target in targets:
                if found is not None:
                    mapping[target.id] = found
                else:
                    mapping.pop(target.id, None)
        elif isinstance(node, ast.AnnAssign):
            if not isinstance(node.target, ast.Name):
                continue
            found = _annotation_class(resolver, mod, node.annotation)
            if found is None:
                found = resolver.class_from_value(mod, node.value)
            if found is not None:
                mapping[node.target.id] = found
            else:
                mapping.pop(node.target.id, None)
        elif isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
            found = resolver.class_from_value(mod, node.value)
            if found is not None:
                mapping[node.target.id] = found
            else:
                mapping.pop(node.target.id, None)
    return mapping


def _collect_class_attr_types(resolver: _Resolver, mod: _Module) -> None:
    for node in mod.tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        class_id = _symbol_id(mod.id, node.name)
        info = resolver.classes.get(class_id)
        if info is None:
            continue
        for child in node.body:
            if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            local_types = _infer_locals(resolver, mod, child)
            for statement in ast.walk(child):
                targets: list[ast.expr] = []
                value: ast.expr | None = None
                annotation: ast.expr | None = None
                if isinstance(statement, ast.Assign):
                    targets = list(statement.targets)
                    value = statement.value
                elif isinstance(statement, ast.AnnAssign):
                    targets = [statement.target]
                    value = statement.value
                    annotation = statement.annotation
                for target in targets:
                    if not (
                        isinstance(target, ast.Attribute)
                        and isinstance(target.value, ast.Name)
                        and target.value.id == "self"
                    ):
                        continue
                    found: str | None = None
                    if value is not None:
                        if isinstance(value, ast.Call):
                            found = resolver.class_from_value(mod, value)
                        elif isinstance(value, ast.Name):
                            found = local_types.get(value.id)
                    if found is None and annotation is not None:
                        found = _annotation_class(resolver, mod, annotation)
                    if found is not None:
                        info.attr_types[target.attr] = found


def _call_targets(
    resolver: _Resolver,
    mod: _Module,
    current_class: str | None,
    local_types: dict[str, str],
    func: ast.expr,
) -> list[str]:
    if isinstance(func, ast.Name):
        found = resolver.name_symbol(mod, func.id)
        return [found] if found is not None else []
    if not isinstance(func, ast.Attribute):
        return []
    parts = _dotted(func)
    if not parts:
        return []
    base = parts[0]
    if base in {"self", "cls"} and current_class is not None:
        if len(parts) == 2:
            found = resolver.lookup_method(current_class, parts[1])
            return [found] if found is not None else []
        if len(parts) == 3 and base == "self":
            attr_type = resolver.lookup_attr_type(current_class, parts[1])
            if attr_type is not None:
                found = resolver.lookup_method(attr_type, parts[2])
                return [found] if found is not None else []
        return []
    if (
        base == "super"
        and len(parts) == 2
        and isinstance(func.value, ast.Call)
        and current_class is not None
    ):
        info = resolver.classes.get(current_class)
        targets: list[str] = []
        if info is not None:
            for parent in info.bases:
                found = resolver.lookup_method(parent, parts[1])
                if found is not None and found not in targets:
                    targets.append(found)
        return targets
    if base in local_types and len(parts) == 2:
        found = resolver.lookup_method(local_types[base], parts[1])
        if found is not None:
            return [found]
    if base in mod.symbol_aliases and len(parts) == 2:
        alias = mod.symbol_aliases[base]
        class_id = resolver.class_by_key.get(alias)
        if class_id is not None:
            found = resolver.lookup_method(class_id, parts[1])
            return [found] if found is not None else []
    if base in local_types and len(parts) > 2:
        attr_type = resolver.lookup_attr_type(local_types[base], parts[1])
        if attr_type is not None and len(parts) == 3:
            found = resolver.lookup_method(attr_type, parts[2])
            return [found] if found is not None else []
    return resolver.chain_symbols(mod, parts)


def _collect_calls(
    resolver: _Resolver, mod: _Module, symbols: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    seen: set[tuple[str, str, int]] = set()
    symbol_by_qualified = {item["qualified"]: item for item in symbols if item["module"] == mod.id}
    for node in mod.tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            from_id = symbol_by_qualified.get(node.name, {}).get("id")
            targets_ctx: list[tuple[ast.AST, str | None]] = [(node, None)]
        elif isinstance(node, ast.ClassDef):
            targets_ctx = [
                (child, _symbol_id(mod.id, node.name))
                for child in node.body
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]
            from_id = None
        else:
            continue
        for func_node, class_id in targets_ctx:
            if class_id is None and from_id is None:
                continue
            owner = from_id or symbol_by_qualified.get(
                f"{node.name}.{func_node.name}", {}
            ).get("id")
            if owner is None:
                continue
            local_types = _infer_locals(resolver, mod, func_node)
            body = getattr(func_node, "body", [])
            for statement in body:
                for call in ast.walk(statement):
                    if not isinstance(call, ast.Call):
                        continue
                    for target in _call_targets(
                        resolver, mod, class_id, local_types, call.func
                    ):
                        if target == owner:
                            continue
                        key = (owner, target, call.lineno)
                        if key in seen:
                            continue
                        seen.add(key)
                        calls.append(
                            {
                                "from": owner,
                                "to": target,
                                "line": call.lineno,
                                "source": "python-ast",
                            }
                        )
    return calls


def _source_kind_values(node: ast.AST, env: dict[str, set[str]]) -> set[str] | None:
    if isinstance(node, ast.Constant):
        return None
    if isinstance(node, (ast.Set, ast.List, ast.Tuple)):
        values: set[str] = set()
        for element in node.elts:
            if isinstance(element, ast.Constant) and isinstance(element.value, str):
                values.add(element.value)
            else:
                return None
        return values
    if isinstance(node, ast.Name):
        return set(env[node.id]) if node.id in env else None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id in {"frozenset", "set", "tuple", "list"}:
            if not node.args and not node.keywords:
                return set()
            if len(node.args) == 1 and not node.keywords:
                return _source_kind_values(node.args[0], env)
        return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        left = _source_kind_values(node.left, env)
        right = _source_kind_values(node.right, env)
        if left is not None and right is not None:
            return left | right
    return None


def _collect_source_kinds(mod: _Module) -> list[dict[str, Any]]:
    env: dict[str, set[str]] = {}
    found: dict[str, dict[str, Any]] = {}
    for node in mod.tree.body:
        target: ast.expr | None = None
        value: ast.expr | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            value = node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target = node.target
            value = node.value
        if not isinstance(target, ast.Name) or value is None:
            continue
        if not target.id.endswith("_SOURCE_KINDS"):
            continue
        result = _source_kind_values(value, env)
        if result is None:
            continue
        env[target.id] = result
        found[target.id] = {
            "constant": target.id,
            "module": mod.name,
            "path": mod.rel,
            "line": node.lineno,
            "values": sorted(result),
        }
    return list(found.values())


def _eval_string_expr(node: ast.AST, env: dict[str, str]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return env.get(node.id)
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            elif isinstance(value, ast.FormattedValue):
                inner = _eval_string_expr(value.value, env)
                if inner is None:
                    return None
                parts.append(inner)
            else:
                return None
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _eval_string_expr(node.left, env)
        right = _eval_string_expr(node.right, env)
        if left is not None and right is not None:
            return left + right
    return None


def _module_string_constants(tree: ast.Module) -> dict[str, str]:
    env: dict[str, str] = {}
    for node in tree.body:
        target: ast.expr | None = None
        value: ast.expr | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            value = node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target = node.target
            value = node.value
        if not isinstance(target, ast.Name) or value is None:
            continue
        resolved = _eval_string_expr(value, env)
        if resolved is not None:
            env[target.id] = resolved
    return env


def _collect_routes(mod: _Module) -> list[dict[str, Any]]:
    routes: list[dict[str, Any]] = []
    constants = _module_string_constants(mod.tree)
    for node in ast.walk(mod.tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call):
                continue
            func = decorator.func
            if not isinstance(func, ast.Attribute) or func.attr not in HTTP_METHODS:
                continue
            if not decorator.args:
                continue
            first = decorator.args[0]
            path = _eval_string_expr(first, constants)
            if path is None:
                continue
            routes.append(
                {
                    "method": func.attr.upper(),
                    "path": path,
                    "handler": node.name,
                    "file": mod.rel,
                    "line": decorator.lineno,
                }
            )
    return routes


def _collect_tools(mod: _Module) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    for node in ast.walk(mod.tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else (
            func.attr if isinstance(func, ast.Attribute) else None
        )
        if name not in TOOL_CALLS:
            continue
        for keyword in node.keywords:
            if keyword.arg != "name":
                continue
            value = keyword.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str) and value.value:
                tools.append(
                    {
                        "name": value.value,
                        "module": mod.name,
                        "file": mod.rel,
                        "line": node.lineno,
                    }
                )
    return tools


def scan_python(repo: Path, src_files: list[str]) -> PythonScan:
    """Extract modules, symbols, calls, routes, tools and event source kinds."""
    modules: dict[str, _Module] = {}
    ordered: list[_Module] = []
    for rel in sorted(src_files):
        text = read_repo_text(repo, rel)
        try:
            tree = ast.parse(text, filename=rel)
        except SyntaxError as exc:
            line = exc.lineno or 1
            raise KnowledgeError(
                "index", f"Python 语法错误：{rel}:{line}（{exc.msg}）"
            ) from exc
        name = module_name_for_path(rel)
        mod = _Module(
            rel=rel,
            name=name,
            id=f"py:{name}",
            is_package=rel.endswith("/__init__.py"),
            tree=tree,
            text=text,
            line_count=len(text.splitlines()),
        )
        modules[mod.id] = mod
        ordered.append(mod)

    symbol_maps: dict[str, dict[str, str]] = {}
    all_symbols: list[dict[str, Any]] = []
    for mod in ordered:
        symbols = _collect_symbols(mod)
        all_symbols.extend(symbols)
        symbol_maps[mod.id] = {
            item["name"]: item["id"] for item in symbols if item["kind"] != "method"
        }

    resolver = _Resolver(modules, symbol_maps)
    for mod in ordered:
        resolver.resolve_imports(mod)
    for mod in ordered:
        resolver.build_classes(mod)
    resolver.resolve_bases()
    for mod in ordered:
        _collect_class_attr_types(resolver, mod)

    all_calls: list[dict[str, Any]] = []
    for mod in ordered:
        symbols = [item for item in all_symbols if item["module"] == mod.id]
        all_calls.extend(_collect_calls(resolver, mod, symbols))
    all_calls.sort(key=lambda item: (item["from"], item["line"], item["to"]))

    all_routes: list[dict[str, Any]] = []
    all_tools: list[dict[str, Any]] = []
    all_kinds: list[dict[str, Any]] = []
    for mod in ordered:
        all_routes.extend(_collect_routes(mod))
        all_tools.extend(_collect_tools(mod))
        all_kinds.extend(_collect_source_kinds(mod))
    all_routes.sort(key=lambda item: (item["file"], item["line"], item["path"], item["method"]))
    all_tools.sort(key=lambda item: (item["module"], item["line"], item["name"]))
    all_kinds.sort(key=lambda item: (item["module"], item["line"], item["constant"]))

    module_records = [
        {
            "id": mod.id,
            "language": "python",
            "path": mod.rel,
            "name": mod.name,
            "imports": sorted(mod.imports),
            "lineCount": mod.line_count,
        }
        for mod in ordered
    ]
    all_symbols.sort(key=lambda item: (item["path"], item["line"], item["id"]))
    return PythonScan(
        modules=module_records,
        symbols=all_symbols,
        calls=all_calls,
        routes=all_routes,
        tools=all_tools,
        source_kinds=all_kinds,
    )
