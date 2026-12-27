"""Static TypeScript/TSX extraction using a small lexer and regex bindings.

This is deliberately not a TypeScript compiler: declarations, imports,
re-exports, calls and JSX references are matched lexically (README §8).
"""

from __future__ import annotations

import bisect
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .paths import read_repo_text

_DECL_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"^(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:async\s+)?"
            r"function\s+([A-Za-z_$][\w$]*)"
        ),
        "function",
    ),
    (
        re.compile(
            r"^(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?"
            r"class\s+([A-Za-z_$][\w$]*)"
        ),
        "class",
    ),
    (
        re.compile(
            r"^(?:export\s+)?(?:declare\s+)?(?:const\s+)?enum\s+([A-Za-z_$][\w$]*)"
        ),
        "enum",
    ),
    (
        re.compile(r"^(?:export\s+)?(?:declare\s+)?const\s+(?!enum\b)([A-Za-z_$][\w$]*)"),
        "const",
    ),
    (
        re.compile(r"^(?:export\s+)?(?:declare\s+)?interface\s+([A-Za-z_$][\w$]*)"),
        "interface",
    ),
    (
        re.compile(r"^(?:export\s+)?(?:declare\s+)?type\s+([A-Za-z_$][\w$]*)"),
        "type",
    ),
]

_IMPORT_FROM_RE = re.compile(
    r"(?<![\w$.])import\s+(?:type\s+)?([\s\S]*?)\s+from\s*(['\"])([^'\"]+)\2"
)
_IMPORT_SIDE_RE = re.compile(r"(?<![\w$.])import\s*(['\"])([^'\"]+)\1")
_DYNAMIC_IMPORT_RE = re.compile(r"(?<![\w$.])import\s*\(\s*(['\"])([^'\"]+)\1")
_REEXPORT_RE = re.compile(
    r"(?<![\w$.])export\s+(?:type\s+)?(\*|\{[^}]*\})"
    r"(?:\s+as\s+([A-Za-z_$][\w$]*))?\s*from\s*(['\"])([^'\"]+)\3"
)
_EXPORT_LOCAL_RE = re.compile(r"(?<![\w$.])export\s+(?:type\s+)?\{([^}]*)\}")
_EXPORT_DEFAULT_NAME_RE = re.compile(
    r"(?<![\w$.])export\s+default\s+([A-Za-z_$][\w$]*)\s*(?:;|$)", re.MULTILINE
)

_CALLABLE_KINDS = {"function", "const", "class", "enum"}
_SCAN_KINDS = {"function", "const", "class"}


def mask_javascript(text: str, *, keep_strings: bool = False) -> str:
    """Blank comments (and optionally strings/regex/templates) preserving length."""
    out = list(text)
    length = len(text)
    index = 0

    def blank(start: int, end: int) -> None:
        for pos in range(start, min(end, length)):
            if out[pos] != "\n":
                out[pos] = " "

    def regex_allowed(pos: int) -> bool:
        cursor = pos - 1
        while cursor >= 0 and text[cursor] in " \t\r":
            cursor -= 1
        if cursor < 0 or text[cursor] == "\n":
            return True
        if text[cursor] in "=(:,![{;&|?+-*%~^<>":
            return True
        for keyword in ("return", "typeof", "case", "in", "of", "yield", "await"):
            start = cursor - len(keyword) + 1
            if start >= 0 and text[start : cursor + 1] == keyword:
                before = text[start - 1] if start > 0 else "\n"
                if not (before.isalnum() or before in "_$"):
                    return True
        return False

    while index < length:
        char = text[index]
        if char == "/" and index + 1 < length and text[index + 1] == "/":
            end = text.find("\n", index)
            end = length if end == -1 else end
            blank(index, end)
            index = end
        elif char == "/" and index + 1 < length and text[index + 1] == "*":
            end = text.find("*/", index + 2)
            end = length if end == -1 else end + 2
            blank(index, end)
            index = end
        elif char in "\"'`":
            quote = char
            cursor = index + 1
            while cursor < length:
                if text[cursor] == "\\":
                    cursor += 2
                    continue
                if text[cursor] == quote:
                    cursor += 1
                    break
                if quote == "`" and text[cursor] == "$" and cursor + 1 < length:
                    if text[cursor + 1] == "{":
                        depth = 1
                        cursor += 2
                        while cursor < length and depth > 0:
                            inner = text[cursor]
                            if inner == "{":
                                depth += 1
                            elif inner == "}":
                                depth -= 1
                            elif inner in "\"'`":
                                inner_quote = inner
                                cursor += 1
                                while cursor < length:
                                    if text[cursor] == "\\":
                                        cursor += 2
                                        continue
                                    if text[cursor] == inner_quote:
                                        break
                                    cursor += 1
                            cursor += 1
                        continue
                cursor += 1
            end = min(cursor, length)
            if not keep_strings:
                blank(index, end)
            index = end
        elif char == "/" and regex_allowed(index):
            cursor = index + 1
            in_class = False
            closed = False
            while cursor < length and text[cursor] != "\n":
                current = text[cursor]
                if current == "\\":
                    cursor += 2
                    continue
                if current == "[":
                    in_class = True
                elif current == "]":
                    in_class = False
                elif current == "/" and not in_class:
                    cursor += 1
                    closed = True
                    break
                cursor += 1
            if closed:
                while cursor < length and text[cursor].isalpha():
                    cursor += 1
                blank(index, cursor)
                index = cursor
            else:
                index += 1
        else:
            index += 1
    return "".join(out)


def _line_starts(text: str) -> list[int]:
    starts = [0]
    for index, char in enumerate(text):
        if char == "\n":
            starts.append(index + 1)
    return starts


def _line_of(starts: list[int], offset: int) -> int:
    return bisect.bisect_right(starts, offset)


def _match_pair(text: str, open_index: int, opener: str, closer: str) -> int:
    depth = 0
    for index in range(open_index, len(text)):
        char = text[index]
        if char == opener:
            depth += 1
        elif char == closer:
            depth -= 1
            if depth == 0:
                return index
    return -1


def _statement_end(masked: str, start: int) -> int:
    depth = 0
    index = start
    length = len(masked)
    declaration_start = re.compile(
        r"^(?:export\b|import\b|const\b|let\b|var\b|function\b|class\b|"
        r"interface\b|type\b|enum\b|async\b|declare\b|@)"
    )
    while index < length:
        char = masked[index]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif char == ";" and depth == 0:
            return index + 1
        elif char == "\n" and depth == 0:
            cursor = index + 1
            while cursor < length and masked[cursor] in " \t\r\n":
                cursor += 1
            if cursor >= length:
                return index + 1
            if declaration_start.match(masked[cursor:]):
                return index + 1
        index += 1
    return length


def _declaration_end(masked: str, start: int, kind: str) -> int:
    if kind == "function":
        paren = masked.find("(", start)
        if paren == -1:
            return _statement_end(masked, start)
        close = _match_pair(masked, paren, "(", ")")
        if close == -1:
            return _statement_end(masked, start)
        cursor = close + 1
        while cursor < len(masked):
            char = masked[cursor]
            if char == "{":
                end = _match_pair(masked, cursor, "{", "}")
                if end == -1:
                    return _statement_end(masked, start)
                after = end + 1
                while after < len(masked) and masked[after] in " \t\r\n":
                    after += 1
                nxt = masked[after] if after < len(masked) else ""
                if nxt in {"|", "&", ">", ",", ")", "]", "?", ".", "[", "{"}:
                    cursor = end + 1
                    continue
                return end + 1
            cursor += 1
        return _statement_end(masked, start)
    if kind in {"class", "interface", "enum"}:
        brace = masked.find("{", start)
        if brace == -1:
            return _statement_end(masked, start)
        end = _match_pair(masked, brace, "{", "}")
        return end + 1 if end != -1 else _statement_end(masked, start)
    return _statement_end(masked, start)


@dataclass
class _Declaration:
    name: str
    kind: str
    line: int
    end_line: int
    start: int
    end: int
    name_index: int
    symbol_id: str
    exported: bool
    is_default: bool


@dataclass
class _FsModule:
    rel: str
    id: str
    text: str
    masked: str
    imports_edges: set[str] = field(default_factory=set)
    declarations: list[_Declaration] = field(default_factory=list)
    decl_exports: dict[str, str] = field(default_factory=dict)
    default_symbol: str | None = None
    default_local: str | None = None
    local_exports: dict[str, str] = field(default_factory=dict)
    named_reexports: dict[str, tuple[str, str]] = field(default_factory=dict)
    namespace_reexports: dict[str, str] = field(default_factory=dict)
    star_exports: list[str] = field(default_factory=list)
    import_bindings: dict[str, tuple[str, str, str]] = field(default_factory=dict)
    local_symbols: dict[str, str] = field(default_factory=dict)


def specifier_candidates(importer_rel: str, spec: str) -> list[str]:
    """Candidate repo-relative paths for a frontend import specifier."""
    if spec.startswith("@/"):
        base = "frontend/src/" + spec[2:]
    elif spec.startswith("."):
        base = posixpath.normpath(
            posixpath.join(posixpath.dirname(importer_rel), spec)
        )
        if not base.startswith("frontend/src/"):
            return []
    else:
        return []
    candidates = [base]
    if base.endswith(".js"):
        candidates.extend([base[:-3] + ".ts", base[:-3] + ".tsx"])
    for extension in (".ts", ".tsx"):
        candidates.append(base + extension)
    candidates.extend([base + "/index.ts", base + "/index.tsx"])
    return candidates


def resolve_specifier(importer_rel: str, spec: str, known: set[str]) -> str | None:
    for candidate in specifier_candidates(importer_rel, spec):
        if candidate in known:
            return candidate
    return None


def import_specifiers(text: str) -> list[str]:
    """Module specifiers referenced by import/export-from/dynamic import."""
    code = mask_javascript(text, keep_strings=True)
    specs: list[str] = []
    for pattern, group in (
        (_IMPORT_FROM_RE, 3),
        (_IMPORT_SIDE_RE, 2),
        (_REEXPORT_RE, 4),
        (_DYNAMIC_IMPORT_RE, 2),
    ):
        for match in pattern.finditer(code):
            specs.append(match.group(group))
    return specs


def _parse_named_items(body: str) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    for raw in body.split(","):
        item = raw.strip()
        if not item:
            continue
        if item.startswith("type "):
            item = item[5:].strip()
        if not item:
            continue
        match = re.match(r"^([A-Za-z_$][\w$]*)\s+as\s+([A-Za-z_$][\w$]*)$", item)
        if match:
            items.append((match.group(1), match.group(2)))
        elif re.match(r"^[A-Za-z_$][\w$]*$", item):
            items.append((item, item))
    return items


def _split_import_clause(clause: str) -> tuple[str | None, list[tuple[str, str]], str | None]:
    default: str | None = None
    named: list[tuple[str, str]] = []
    namespace: str | None = None
    depth = 0
    parts: list[str] = []
    current: list[str] = []
    for char in clause:
        if char == "{":
            depth += 1
        elif char == "}":
            depth = max(0, depth - 1)
        if char == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    parts.append("".join(current))
    for part in parts:
        text = part.strip()
        if not text:
            continue
        if text.startswith("{"):
            inner = text[1:]
            if inner.endswith("}"):
                inner = inner[:-1]
            named.extend(_parse_named_items(inner))
        elif text.startswith("*"):
            match = re.match(r"^\*\s+as\s+([A-Za-z_$][\w$]*)$", text)
            if match:
                namespace = match.group(1)
        elif re.match(r"^[A-Za-z_$][\w$]*$", text):
            default = text
    return default, named, namespace


def _parse_module(rel: str, text: str) -> _FsModule:
    masked = mask_javascript(text)
    import_code = mask_javascript(text, keep_strings=True)
    mod = _FsModule(rel=rel, id=f"ts:{rel}", text=text, masked=masked)
    starts = _line_starts(text)

    # Top-level declarations (brace/paren depth at line start must be zero).
    depth = 0
    for number, line in enumerate(masked.split("\n"), start=1):
        stripped = line.strip()
        if depth == 0 and stripped:
            for pattern, kind in _DECL_PATTERNS:
                match = pattern.match(stripped)
                if not match:
                    continue
                name = match.group(1)
                indent = len(line) - len(line.lstrip())
                start = starts[number - 1] + indent
                end = _declaration_end(masked, start, kind)
                end = max(end, start + 1)
                end_line = _line_of(starts, max(start, end - 1))
                exported = bool(re.match(r"^export\b", stripped))
                is_default = bool(re.match(r"^export\s+default\b", stripped))
                name_index = start + match.start(1)
                mod.declarations.append(
                    _Declaration(
                        name=name,
                        kind=kind,
                        line=number,
                        end_line=end_line,
                        start=start,
                        end=end,
                        name_index=name_index,
                        symbol_id="",
                        exported=exported,
                        is_default=is_default,
                    )
                )
                break
        for char in line:
            if char in "([{":
                depth += 1
            elif char in ")]}":
                depth = max(0, depth - 1)

    # Assign unique symbol ids and local bindings.
    id_counts: dict[str, int] = {}
    grouped: dict[str, list[_Declaration]] = {}
    for declaration in mod.declarations:
        base_id = f"ts:{rel}:{declaration.name}"
        count = id_counts.get(base_id, 0) + 1
        id_counts[base_id] = count
        declaration.symbol_id = base_id if count == 1 else f"{base_id}#{count}"
        grouped.setdefault(declaration.name, []).append(declaration)
    for name, group in grouped.items():
        preferred = next(
            (item for item in group if item.kind in _CALLABLE_KINDS), group[0]
        )
        mod.local_symbols[name] = preferred.symbol_id
        for declaration in group:
            if declaration.exported:
                mod.decl_exports[name] = preferred.symbol_id
            if declaration.is_default:
                if declaration.name == preferred.name:
                    mod.default_symbol = preferred.symbol_id
    # Deterministic declaration -> export map: exported declarations map to the
    # preferred local symbol even when a type and a value share the name.

    # Local export lists and default local names.
    for match in _EXPORT_LOCAL_RE.finditer(import_code):
        tail = import_code[match.end() :]
        leading = tail.lstrip()
        if leading.startswith("from"):
            continue
        for original, exported in _parse_named_items(match.group(1)):
            mod.local_exports[exported] = original
    for match in _EXPORT_DEFAULT_NAME_RE.finditer(import_code):
        if mod.default_symbol is None:
            mod.default_local = match.group(1)

    # Stash regex matches for the resolution phase.
    mod._raw_import_code = import_code  # type: ignore[attr-defined]
    return mod


def _bind_imports_and_reexports(
    mod: _FsModule, known: set[str]
) -> None:
    import_code: str = mod._raw_import_code  # type: ignore[attr-defined]
    rel = mod.rel
    for match in _IMPORT_FROM_RE.finditer(import_code):
        target = resolve_specifier(rel, match.group(3), known)
        if target is None:
            continue
        if target != rel:
            mod.imports_edges.add(f"ts:{target}")
        default, named, namespace = _split_import_clause(match.group(1))
        if default:
            mod.import_bindings[default] = ("default", target, "default")
        for original, local in named:
            mod.import_bindings[local] = ("named", target, original)
        if namespace:
            mod.import_bindings[namespace] = ("namespace", target, "*")
    for match in _IMPORT_SIDE_RE.finditer(import_code):
        target = resolve_specifier(rel, match.group(2), known)
        if target is not None and target != rel:
            mod.imports_edges.add(f"ts:{target}")
    for match in _DYNAMIC_IMPORT_RE.finditer(import_code):
        target = resolve_specifier(rel, match.group(2), known)
        if target is not None and target != rel:
            mod.imports_edges.add(f"ts:{target}")
    for match in _REEXPORT_RE.finditer(import_code):
        target = resolve_specifier(rel, match.group(4), known)
        if target is None:
            continue
        if target != rel:
            mod.imports_edges.add(f"ts:{target}")
        clause = match.group(1)
        alias = match.group(2)
        if clause.startswith("*"):
            if alias:
                mod.namespace_reexports[alias] = target
            else:
                mod.star_exports.append(target)
        else:
            inner = clause.strip()[1:-1]
            for original, exported in _parse_named_items(inner):
                mod.named_reexports[exported] = (target, original)


class _Resolver:
    def __init__(self, modules: dict[str, _FsModule]):
        self.modules = modules
        self.cache: dict[tuple[str, str], Any] = {}

    def _resolve_local(self, mod: _FsModule, local: str, seen: frozenset) -> Any:
        if local in mod.local_symbols:
            return ("symbol", mod.local_symbols[local])
        raw = mod.import_bindings.get(local)
        if raw is None:
            return None
        kind, target, name = raw
        if kind == "namespace":
            return ("namespace", target)
        wanted = "default" if kind == "default" else name
        return self.resolve_export(target, wanted, seen)

    def resolve_export(self, rel: str, name: str, seen: frozenset | None = None) -> Any:
        key = (rel, name)
        if key in self.cache:
            return self.cache[key]
        seen = seen or frozenset()
        marker = ("export", rel, name)
        if marker in seen:
            return None
        next_seen = seen | {marker}
        mod = self.modules.get(rel)
        if mod is None:
            return None
        result: Any = None
        if name == "default":
            if mod.default_symbol is not None:
                result = ("symbol", mod.default_symbol)
            elif mod.default_local is not None:
                result = self._resolve_local(mod, mod.default_local, next_seen)
            if result is None and "default" in mod.local_exports:
                result = self._resolve_local(mod, mod.local_exports["default"], next_seen)
            if result is None and "default" in mod.named_reexports:
                target, original = mod.named_reexports["default"]
                result = self.resolve_export(target, original, next_seen)
            if result is None and "default" in mod.namespace_reexports:
                result = ("namespace", mod.namespace_reexports["default"])
        else:
            if name in mod.decl_exports:
                result = ("symbol", mod.decl_exports[name])
            elif name in mod.local_exports:
                result = self._resolve_local(mod, mod.local_exports[name], next_seen)
            elif name in mod.named_reexports:
                target, original = mod.named_reexports[name]
                result = self.resolve_export(target, original, next_seen)
            elif name in mod.namespace_reexports:
                result = ("namespace", mod.namespace_reexports[name])
            if result is None:
                for target in mod.star_exports:
                    found = self.resolve_export(target, name, next_seen)
                    if found is not None:
                        result = found
                        break
        self.cache[key] = result
        return result

    def bindings(self, mod: _FsModule) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for name in sorted(set(mod.local_symbols) | set(mod.import_bindings)):
            if name in mod.local_symbols:
                result[name] = ("symbol", mod.local_symbols[name])
            else:
                result[name] = self._resolve_local(mod, name, frozenset())
        return result


def _scan_calls(
    mod: _FsModule, resolver: _Resolver, declarations: list[_Declaration]
) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    seen: set[tuple[str, str, int]] = set()
    starts = _line_starts(mod.text)
    bindings = resolver.bindings(mod)
    is_tsx = mod.rel.endswith(".tsx")
    for declaration in declarations:
        if declaration.kind not in _SCAN_KINDS:
            continue
        from_id = declaration.symbol_id
        region = mod.masked[declaration.start : declaration.end]
        base_offset = declaration.start

        def add(match_start: int, target: Any) -> None:
            if target is None or target[0] != "symbol":
                return
            to_id = target[1]
            line = _line_of(starts, base_offset + match_start)
            key = (from_id, to_id, line)
            if key in seen:
                return
            seen.add(key)
            calls.append(
                {
                    "from": from_id,
                    "to": to_id,
                    "line": line,
                    "source": "typescript-lexical",
                }
            )

        for name, target in bindings.items():
            if target is None:
                continue
            if target[0] == "namespace":
                target_rel = target[1]
                call_re = re.compile(
                    r"(?<![\w$.])" + re.escape(name)
                    + r"\.([A-Za-z_$][\w$]*)\s*(?:<[^<>\n]*>)?\s*\("
                )
                for match in call_re.finditer(region):
                    resolved = resolver.resolve_export(target_rel, match.group(1))
                    add(match.start(), resolved)
                if is_tsx:
                    jsx_re = re.compile(
                        r"<\s*" + re.escape(name) + r"\.([A-Za-z_$][\w$]*)(?=[\s/>])"
                    )
                    for match in jsx_re.finditer(region):
                        resolved = resolver.resolve_export(target_rel, match.group(1))
                        add(match.start(), resolved)
                continue
            call_re = re.compile(
                r"(?<![\w$.])" + re.escape(name)
                + r"(?:\s*<[^<>\n]*>)?\s*\("
            )
            for match in call_re.finditer(region):
                absolute = base_offset + match.start()
                if absolute == declaration.name_index:
                    continue
                add(match.start(), target)
            if is_tsx:
                jsx_re = re.compile(
                    r"<\s*" + re.escape(name) + r"(?=[\s/>])|</\s*"
                    + re.escape(name) + r"\s*>"
                )
                for match in jsx_re.finditer(region):
                    add(match.start(), target)
    calls.sort(key=lambda item: (item["from"], item["line"], item["to"]))
    return calls


@dataclass
class FrontendScan:
    modules: list[dict[str, Any]]
    symbols: list[dict[str, Any]]
    calls: list[dict[str, Any]]
    source_paths: tuple[str, ...]


def scan_frontend(repo: Path, src_files: list[str]) -> FrontendScan:
    """Extract frontend modules, declarations, calls and JSX references."""
    known = set(src_files)
    modules: dict[str, _FsModule] = {}
    ordered: list[_FsModule] = []
    for rel in sorted(src_files):
        text = read_repo_text(repo, rel)
        mod = _parse_module(rel, text)
        modules[rel] = mod
        ordered.append(mod)

    for mod in ordered:
        _bind_imports_and_reexports(mod, known)

    resolver = _Resolver(modules)
    all_symbols: list[dict[str, Any]] = []
    all_calls: list[dict[str, Any]] = []
    module_records: list[dict[str, Any]] = []
    for mod in ordered:
        for declaration in mod.declarations:
            all_symbols.append(
                {
                    "id": declaration.symbol_id,
                    "name": declaration.name,
                    "qualified": declaration.name,
                    "module": mod.id,
                    "kind": declaration.kind,
                    "path": mod.rel,
                    "line": declaration.line,
                    "endLine": declaration.end_line,
                }
            )
        all_calls.extend(_scan_calls(mod, resolver, mod.declarations))
        name = mod.rel
        if name.startswith("frontend/src/"):
            name = name[len("frontend/src/") :]
        for extension in (".tsx", ".ts"):
            if name.endswith(extension):
                name = name[: -len(extension)]
                break
        module_records.append(
            {
                "id": mod.id,
                "language": "typescript",
                "path": mod.rel,
                "name": name,
                "imports": sorted(mod.imports_edges),
                "lineCount": len(mod.text.splitlines()),
            }
        )
    all_symbols.sort(key=lambda item: (item["path"], item["line"], item["id"]))
    return FrontendScan(
        modules=module_records,
        symbols=all_symbols,
        calls=all_calls,
        source_paths=tuple(sorted(known)),
    )
