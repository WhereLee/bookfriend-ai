from __future__ import annotations

from dataclasses import dataclass
from typing import Any

MAX_PATTERN_LENGTH = 512
MAX_PROGRAM_SIZE = 4096
MAX_REPEAT = 1000
MAX_LITERAL_OPTIONS = 64

_REGEX_META = frozenset("\\[](){}.*+?^$|")

_CHAR = 0
_ANY = 1
_CLASS = 2
_SPLIT = 3
_JMP = 4
_ASSERT = 5
_MATCH = 6

_ASSERT_START = 0
_ASSERT_END = 1
_ASSERT_WORD = 2
_ASSERT_NOT_WORD = 3
_ASSERT_DOLLAR = 4


class SafeRegexError(ValueError):
    pass


@dataclass(frozen=True)
class SafeMatch:
    start: int
    end: int


@dataclass(frozen=True)
class _Empty:
    pass


@dataclass(frozen=True)
class _Literal:
    text: str


@dataclass(frozen=True)
class _Any:
    pass


@dataclass(frozen=True)
class _Anchor:
    kind: str


@dataclass(frozen=True)
class _Repeat:
    child: Any
    min_count: int
    max_count: int | None
    greedy: bool


@dataclass(frozen=True)
class _Concat:
    items: tuple[Any, ...]


@dataclass(frozen=True)
class _Alt:
    options: tuple[Any, ...]


def _feature_matches(char: str, feature: str) -> bool:
    if feature == "d":
        return char.isdecimal()
    if feature == "D":
        return not char.isdecimal()
    if feature == "w":
        return char.isalnum() or char == "_"
    if feature == "W":
        return not (char.isalnum() or char == "_")
    if feature == "s":
        return char.isspace()
    if feature == "S":
        return not char.isspace()
    return False


@dataclass(frozen=True)
class _CharClass:
    negated: bool
    ranges: tuple[tuple[int, int], ...]
    chars: frozenset[str]
    features: tuple[str, ...]

    def matches(self, char: str) -> bool:
        hit = char in self.chars
        if not hit and self.ranges:
            code = ord(char)
            for low, high in self.ranges:
                if low <= code <= high:
                    hit = True
                    break
        if not hit and self.features:
            for feature in self.features:
                if _feature_matches(char, feature):
                    hit = True
                    break
        return not hit if self.negated else hit


def _concat_nodes(items: list[Any]) -> Any:
    merged: list[Any] = []
    for item in items:
        if isinstance(item, _Empty):
            continue
        if (
            isinstance(item, _Literal)
            and merged
            and isinstance(merged[-1], _Literal)
        ):
            merged[-1] = _Literal(merged[-1].text + item.text)
        else:
            merged.append(item)
    if not merged:
        return _Empty()
    if len(merged) == 1:
        return merged[0]
    return _Concat(tuple(merged))


class _Parser:

    def __init__(self, pattern: str):
        self.pattern = pattern
        self.length = len(pattern)
        self.pos = 0

    def peek(self) -> str:
        if self.pos >= self.length:
            return ""
        return self.pattern[self.pos]

    def parse(self) -> Any:
        node = self._parse_alt()
        if self.pos != self.length:
            raise SafeRegexError(f"无法解析正则：位置 {self.pos}")
        return node

    def _parse_alt(self) -> Any:
        options = [self._parse_concat()]
        while self.peek() == "|":
            self.pos += 1
            options.append(self._parse_concat())
        if len(options) == 1:
            return options[0]
        return _Alt(tuple(options))

    def _parse_concat(self) -> Any:
        items: list[Any] = []
        while self.pos < self.length:
            char = self.pattern[self.pos]
            if char in "|)":
                break
            items.append(self._parse_repeat())
        return _concat_nodes(items)

    def _parse_repeat(self) -> Any:
        atom = self._parse_atom()
        while self.pos < self.length and self.pattern[self.pos] in "*+?{":
            quantifier = self._parse_quantifier()
            if quantifier is None:
                break
            min_count, max_count, greedy = quantifier
            if isinstance(atom, _Anchor):
                raise SafeRegexError("锚点不能重复")
            follow = self.peek()
            if follow and follow in "*+?":
                if follow == "+":
                    raise SafeRegexError("不支持占有量词（如 *+、++、?+）")
                raise SafeRegexError("正则量词不能重复叠加")
            if follow == "{" and self._peek_quantifier() is not None:
                raise SafeRegexError("正则量词不能重复叠加")
            if min_count == 0 and max_count == 0:
                atom = _Empty()
            elif min_count == 1 and max_count == 1:
                continue
            else:
                atom = _Repeat(atom, min_count, max_count, greedy)
        return atom

    def _peek_quantifier(self) -> tuple[int, int | None, bool] | None:
        saved = self.pos
        try:
            return self._parse_quantifier()
        finally:
            self.pos = saved

    def _parse_quantifier(self) -> tuple[int, int | None, bool] | None:
        char = self.peek()
        if char == "*":
            self.pos += 1
            min_count, max_count = 0, None
        elif char == "+":
            self.pos += 1
            min_count, max_count = 1, None
        elif char == "?":
            self.pos += 1
            min_count, max_count = 0, 1
        elif char == "{":
            parsed = self._parse_brace_quantifier()
            if parsed is None:
                return None
            min_count, max_count = parsed
        else:
            return None
        greedy = True
        if self.peek() == "?":
            self.pos += 1
            greedy = False
        return min_count, max_count, greedy

    def _parse_brace_quantifier(self) -> tuple[int, int | None] | None:
        saved = self.pos
        self.pos += 1
        digits = self._read_digits()
        if self.peek() == "}":
            if digits is None:
                self.pos = saved
                return None
            self.pos += 1
            return self._validate_counts(int(digits), int(digits))
        if self.peek() != ",":
            self.pos = saved
            return None
        self.pos += 1
        upper_digits = self._read_digits()
        if self.peek() != "}":
            self.pos = saved
            return None
        self.pos += 1
        lower = int(digits) if digits is not None else 0
        upper = int(upper_digits) if upper_digits is not None else None
        return self._validate_counts(lower, upper)

    def _read_digits(self) -> str | None:
        start = self.pos
        while self.pos < self.length and self.pattern[self.pos].isdigit():
            self.pos += 1
        if self.pos == start:
            return None
        return self.pattern[start : self.pos]

    @staticmethod
    def _validate_counts(
        lower: int, upper: int | None
    ) -> tuple[int, int | None]:
        if lower > MAX_REPEAT or (upper is not None and upper > MAX_REPEAT):
            raise SafeRegexError(f"量词重复次数不能超过 {MAX_REPEAT}")
        if upper is not None and lower > upper:
            raise SafeRegexError("量词下限不能大于上限")
        return lower, upper

    def _parse_atom(self) -> Any:
        if self.pos >= self.length:
            raise SafeRegexError("正则表达式不完整")
        char = self.pattern[self.pos]
        if char == "(":
            if self.pattern.startswith("(?", self.pos):
                if self.pattern.startswith("(?:", self.pos):
                    self.pos += 3
                    node = self._parse_alt()
                    if self.peek() != ")":
                        raise SafeRegexError("分组缺少右括号")
                    self.pos += 1
                    return node
                raise SafeRegexError(
                    "不支持的正则语法：仅支持 (...) 与 (?:...) 分组，"
                    "不支持 lookaround、内联 flags、命名分组"
                )
            self.pos += 1
            node = self._parse_alt()
            if self.peek() != ")":
                raise SafeRegexError("分组缺少右括号")
            self.pos += 1
            return node
        if char == "[":
            return self._parse_class()
        if char == ".":
            self.pos += 1
            return _Any()
        if char == "^":
            self.pos += 1
            return _Anchor("start")
        if char == "$":
            self.pos += 1
            return _Anchor("dollar")
        if char in "*+?":
            raise SafeRegexError(f"没有可重复的对象：{char}")
        if char == "{" and self._peek_quantifier() is not None:
            raise SafeRegexError("没有可重复的对象：{")
        if char == "\\":
            self.pos += 1
            kind, value = self._parse_escape(in_class=False)
            if kind == "anchor":
                return _Anchor(value)
            if kind == "feature":
                return _CharClass(False, (), frozenset(), (value,))
            return _Literal(value)
        self.pos += 1
        return _Literal(char)

    def _parse_escape(self, *, in_class: bool) -> tuple[str, str]:
        if self.pos >= self.length:
            raise SafeRegexError("正则转义不完整")
        char = self.pattern[self.pos]
        self.pos += 1
        if char in "dDwWsS":
            return "feature", char
        if char == "b":
            if in_class:
                return "char", "\b"
            return "anchor", "word"
        if char == "B":
            if in_class:
                raise SafeRegexError("字符类不支持 \\B")
            return "anchor", "not_word"
        if char in "AZ":
            if in_class:
                raise SafeRegexError(f"字符类不支持 \\{char}")
            return "anchor", "start" if char == "A" else "end"
        simple = {
            "n": "\n",
            "r": "\r",
            "t": "\t",
            "f": "\f",
            "v": "\v",
            "a": "\a",
        }
        if char in simple:
            return "char", simple[char]
        if char in "xuU":
            return "char", self._parse_hex_escape(char)
        if char.isdigit():
            if char == "0" and not in_class:
                return "char", "\0"
            raise SafeRegexError("不支持反向引用或八进制转义")
        if char.isalpha() and char.isascii():
            raise SafeRegexError(f"不支持的正则转义：\\{char}")
        return "char", char

    def _parse_hex_escape(self, prefix: str) -> str:
        widths = {"x": 2, "u": 4, "U": 8}
        width = widths[prefix]
        digits = self.pattern[self.pos : self.pos + width]
        if len(digits) != width or any(
            item not in "0123456789abcdefABCDEF" for item in digits
        ):
            raise SafeRegexError(f"无效的十六进制转义：\\{prefix}{digits}")
        self.pos += width
        value = int(digits, 16)
        if value > 0x10FFFF or 0xD800 <= value <= 0xDFFF:
            raise SafeRegexError(f"无效的 Unicode 码点：\\{prefix}{digits}")
        return chr(value)

    def _parse_class(self) -> _CharClass:
        self.pos += 1
        negated = False
        if self.peek() == "^":
            negated = True
            self.pos += 1
        ranges: list[tuple[int, int]] = []
        chars: set[str] = set()
        features: list[str] = []
        first = True
        while True:
            if self.pos >= self.length:
                raise SafeRegexError("字符类缺少右方括号")
            if self.pattern[self.pos] == "]" and not first:
                self.pos += 1
                break
            first = False
            item = self._parse_class_item()
            if item[0] == "feature":
                features.append(item[1])
                if self.peek() == "-" and self.pos + 1 < self.length:
                    if self.pattern[self.pos + 1] != "]":
                        raise SafeRegexError("字符类范围端点无效")
                continue
            start = item[1]
            if (
                self.peek() == "-"
                and self.pos + 1 < self.length
                and self.pattern[self.pos + 1] != "]"
            ):
                self.pos += 1
                end_item = self._parse_class_item()
                if end_item[0] != "char":
                    raise SafeRegexError("字符类范围端点无效")
                low, high = ord(start), ord(end_item[1])
                if low > high:
                    raise SafeRegexError("字符类范围顺序错误")
                ranges.append((low, high))
            else:
                chars.add(start)
        if not chars and not ranges and not features:
            raise SafeRegexError("字符类不能为空")
        return _CharClass(
            negated=negated,
            ranges=tuple(ranges),
            chars=frozenset(chars),
            features=tuple(features),
        )

    def _parse_class_item(self) -> tuple[str, str]:
        if self.pos >= self.length:
            raise SafeRegexError("字符类缺少右方括号")
        char = self.pattern[self.pos]
        if char == "\\":
            self.pos += 1
            kind, value = self._parse_escape(in_class=True)
            return kind, value
        self.pos += 1
        return "char", char


def _literal_options(node: Any) -> tuple[str, ...] | None:
    if isinstance(node, _Empty):
        return ("",)
    if isinstance(node, _Literal):
        return (node.text,)
    if isinstance(node, _Alt):
        out: list[str] = []
        for option in node.options:
            values = _literal_options(option)
            if values is None:
                return None
            out.extend(values)
            if len(out) > MAX_LITERAL_OPTIONS:
                return None
        return tuple(out)
    if isinstance(node, _Concat):
        out = [""]
        for item in node.items:
            values = _literal_options(item)
            if values is None:
                return None
            combined = [prefix + value for prefix in out for value in values]
            if len(combined) > MAX_LITERAL_OPTIONS:
                return None
            out = combined
        return tuple(out)
    return None


def _common_prefix(values: list[str]) -> str:
    if not values:
        return ""
    shortest = min(len(value) for value in values)
    index = 0
    while index < shortest and all(
        value[index] == values[0][index] for value in values[1:]
    ):
        index += 1
    return values[0][:index]


def _literal_prefix(node: Any) -> str | None:
    if isinstance(node, _Literal):
        return node.text
    if isinstance(node, _Empty):
        return ""
    if isinstance(node, _Anchor):
        return "" if node.kind == "start" else None
    if isinstance(node, _Concat):
        prefix = ""
        for item in node.items:
            if isinstance(item, _Anchor) and item.kind == "start" and not prefix:
                continue
            part = _literal_prefix(item)
            if part is None:
                return prefix or None
            prefix += part
            if not isinstance(item, _Literal):
                break
        return prefix or None
    if isinstance(node, _Alt):
        options = [_literal_prefix(option) for option in node.options]
        if any(option is None for option in options):
            return None
        prefix = _common_prefix([option or "" for option in options])
        return prefix or None
    if isinstance(node, _Repeat):
        if node.min_count >= 1:
            return _literal_prefix(node.child)
        return None
    return None


def _required_literals(node: Any) -> tuple[str, ...]:
    found: list[str] = []
    prefix = _literal_prefix(node)
    if prefix:
        found.append(prefix)
    if isinstance(node, _Concat):
        for item in node.items:
            found.extend(_required_literals(item))
    elif isinstance(node, _Alt):
        sets = [set(_required_literals(option)) for option in node.options]
        if sets:
            common = set.intersection(*sets)
            found.extend(sorted(common))
    elif isinstance(node, _Repeat):
        if node.min_count >= 1:
            found.extend(_required_literals(node.child))
    kept: list[str] = []
    for literal in sorted(set(found), key=lambda item: (-len(item), item)):
        if any(literal in other for other in kept):
            continue
        kept.append(literal)
    return tuple(kept)


class _Compiler:

    def __init__(self) -> None:
        self.program: list[list[int | Any]] = []

    def emit(self, op: int, first: Any = 0, second: Any = 0) -> int:
        if len(self.program) >= MAX_PROGRAM_SIZE:
            raise SafeRegexError("正则表达式太复杂，请简化后重试")
        self.program.append([op, first, second])
        return len(self.program) - 1

    def compile(self, node: Any) -> list[list[int | Any]]:
        self._node(node)
        self.emit(_MATCH)
        return self.program

    def _node(self, node: Any) -> None:
        if isinstance(node, _Empty):
            return
        if isinstance(node, _Literal):
            for char in node.text:
                self.emit(_CHAR, char)
            return
        if isinstance(node, _Any):
            self.emit(_ANY)
            return
        if isinstance(node, _CharClass):
            self.emit(_CLASS, node)
            return
        if isinstance(node, _Anchor):
            kinds = {
                "start": _ASSERT_START,
                "end": _ASSERT_END,
                "word": _ASSERT_WORD,
                "not_word": _ASSERT_NOT_WORD,
                "dollar": _ASSERT_DOLLAR,
            }
            self.emit(_ASSERT, kinds[node.kind])
            return
        if isinstance(node, _Concat):
            for item in node.items:
                self._node(item)
            return
        if isinstance(node, _Alt):
            jumps: list[int] = []
            for index, option in enumerate(node.options):
                if index < len(node.options) - 1:
                    split = self.emit(_SPLIT, 0, 0)
                    self.program[split][1] = len(self.program)
                    self._node(option)
                    jumps.append(self.emit(_JMP, 0))
                    self.program[split][2] = len(self.program)
                else:
                    self._node(option)
            end = len(self.program)
            for jump in jumps:
                self.program[jump][1] = end
            return
        if isinstance(node, _Repeat):
            self._repeat(node)
            return
        raise SafeRegexError("无法编译正则节点")

    def _star(self, child: Any, greedy: bool) -> None:
        split = self.emit(_SPLIT, 0, 0)
        body_start = len(self.program)
        self._node(child)
        self.emit(_JMP, split)
        exit_at = len(self.program)
        if greedy:
            self.program[split][1] = body_start
            self.program[split][2] = exit_at
        else:
            self.program[split][1] = exit_at
            self.program[split][2] = body_start

    def _plus(self, child: Any, greedy: bool) -> None:
        body_start = len(self.program)
        self._node(child)
        split = self.emit(_SPLIT, 0, 0)
        exit_at = len(self.program)
        if greedy:
            self.program[split][1] = body_start
            self.program[split][2] = exit_at
        else:
            self.program[split][1] = exit_at
            self.program[split][2] = body_start

    def _optional(self, child: Any, greedy: bool) -> None:
        split = self.emit(_SPLIT, 0, 0)
        body_start = len(self.program)
        self._node(child)
        exit_at = len(self.program)
        if greedy:
            self.program[split][1] = body_start
            self.program[split][2] = exit_at
        else:
            self.program[split][1] = exit_at
            self.program[split][2] = body_start

    def _repeat(self, node: _Repeat) -> None:
        child = node.child
        lower = node.min_count
        upper = node.max_count
        for _ in range(lower):
            self._node(child)
        if upper is None:
            self._star(child, node.greedy)
            return
        for _ in range(upper - lower):
            self._optional(child, node.greedy)


def _is_word(char: str) -> bool:
    return char.isalnum() or char == "_"


class SafeRegex:

    def __init__(self, pattern: str):
        if not isinstance(pattern, str):
            raise SafeRegexError("pattern 必须是字符串")
        if len(pattern) > MAX_PATTERN_LENGTH:
            raise SafeRegexError(
                f"pattern 太长（最多 {MAX_PATTERN_LENGTH} 个字符）"
            )
        self.pattern = pattern
        self._ast = _Parser(pattern).parse()
        self._literal_options = _literal_options(self._ast)
        self._required = _required_literals(self._ast)
        self._program: list[list[int | Any]] = []
        if self._literal_options is None:
            self._program = _Compiler().compile(self._ast)
        self.last_steps = 0

    @property
    def is_literal(self) -> bool:
        return self._literal_options is not None

    def search(self, text: str) -> SafeMatch | None:
        self.last_steps = 0
        if self._literal_options is not None:
            return self._search_literals(text)
        if not isinstance(text, str):
            text = str(text)
        for literal in self._required:
            if literal not in text:
                return None
        return self._search_program(text)

    def matches(self, text: str) -> bool:
        return self.search(text) is not None

    def _search_literals(self, text: str) -> SafeMatch | None:
        options = self._literal_options or ()
        best: tuple[int, int] | None = None
        self.last_steps = max(1, len(text))
        for literal in options:
            start = text.find(literal)
            if start < 0:
                continue
            if best is None or start < best[0]:
                best = (start, start + len(literal))
        if best is None:
            return None
        return SafeMatch(best[0], best[1])

    def _search_program(self, text: str) -> SafeMatch | None:
        program = self._program
        size = len(program)
        length = len(text)
        steps = 0
        best_start: int | None = None
        best_end = 0
        clist: list[tuple[int, int]] = []
        seen = [0] * size
        generation = 0

        def add_threads(
            target: list[tuple[int, int]],
            pc: int,
            position: int,
            start: int,
            seen_at: int,
        ) -> bool:
            nonlocal steps, best_start, best_end
            stack = [(pc, start)]
            matched = False
            while stack:
                current, origin = stack.pop()
                if seen[current] == seen_at:
                    continue
                seen[current] = seen_at
                steps += 1
                instruction = program[current]
                op = instruction[0]
                if op == _JMP:
                    stack.append((instruction[1], origin))
                elif op == _SPLIT:
                    stack.append((instruction[2], origin))
                    stack.append((instruction[1], origin))
                elif op == _ASSERT:
                    if self._assert_matches(instruction[1], text, position):
                        stack.append((current + 1, origin))
                elif op == _MATCH:
                    if (
                        best_start is None
                        or origin < best_start
                        or (origin == best_start and position > best_end)
                    ):
                        best_start = origin
                        best_end = position
                    matched = True
                    stack.clear()
                else:
                    target.append((current, origin))
            return matched

        for position in range(length + 1):
            generation += 1
            seen_at = generation
            for pc, _origin in clist:
                seen[pc] = seen_at
            if best_start is None:
                add_threads(clist, 0, position, position, seen_at)
            if position == length:
                break
            if best_start is not None and not clist:
                break
            char = text[position]
            nlist: list[tuple[int, int]] = []
            generation += 1
            next_seen = generation
            for pc, origin in clist:
                if best_start is not None and origin > best_start:
                    continue
                instruction = program[pc]
                op = instruction[0]
                matched = False
                if op == _CHAR:
                    steps += 1
                    matched = char == instruction[1]
                elif op == _ANY:
                    steps += 1
                    matched = char != "\n"
                elif op == _CLASS:
                    steps += 1
                    matched = instruction[1].matches(char)
                if not matched:
                    continue
                if add_threads(
                    nlist,
                    pc + 1,
                    position + 1,
                    origin,
                    next_seen,
                ):
                    break
            clist = nlist
            if best_start is not None and not clist:
                break
        self.last_steps = steps
        if best_start is None:
            return None
        return SafeMatch(best_start, best_end)

    @staticmethod
    def _assert_matches(kind: int, text: str, position: int) -> bool:
        if kind == _ASSERT_START:
            return position == 0
        if kind == _ASSERT_END:
            return position == len(text)
        if kind == _ASSERT_DOLLAR:
            if position == len(text):
                return True
            return (
                position == len(text) - 1 and text[position] == "\n"
            )
        if not text:
            return False
        before = position > 0 and _is_word(text[position - 1])
        after = position < len(text) and _is_word(text[position])
        boundary = before != after
        return boundary if kind == _ASSERT_WORD else not boundary


def compile_safe(pattern: str) -> SafeRegex:
    return SafeRegex(pattern)


def looks_like_regex(pattern: str) -> bool:
    return any(char in _REGEX_META for char in pattern)


__all__ = [
    "MAX_PATTERN_LENGTH",
    "SafeMatch",
    "SafeRegex",
    "SafeRegexError",
    "compile_safe",
    "looks_like_regex",
]
