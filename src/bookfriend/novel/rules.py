from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Iterable, Mapping, Sequence

MAX_TITLE_LINE_CHARS = 100
MAX_ZH_TITLE_CHARS = 60
MAX_EN_TITLE_CHARS = 100
MAX_MD_TITLE_CHARS = 100

PREAMBLE_RULE_ID = "synthetic:preamble"
PREAMBLE_TITLE = "序"

RULE_KINDS = ("chapter", "extra", "volume")
RULE_SOURCES = ("builtin", "user")
SECTION_KINDS = ("chapter", "extra")

_ZH_NUM_CHARS = "零〇一二三四五六七八九十百千万两"
_ZH_UPPER_NUM_CHARS = "壹贰叁肆伍陆柒捌玖拾佰仟"
_DIGITS = "0-9０-９"

_ZH_NUM = (
    r"(?:[" + _DIGITS + r"]+|[" + _ZH_NUM_CHARS + r"]+|[" + _ZH_UPPER_NUM_CHARS + r"]+)"
)
_ZH_SEP = r"[\s:：、.．\-—–―·,，]"
_ZH_UNITS_ATTACH = "章回"
_ZH_UNITS_STRICT = "节话集幕"
_ZH_UNITS_CHAPTER = _ZH_UNITS_ATTACH + _ZH_UNITS_STRICT
_ZH_VOLUME_UNITS = "卷部篇"
_EXTRA_MARKERS = (
    "番外篇",
    "特别篇",
    "序章",
    "序言",
    "前言",
    "楔子",
    "引子",
    "尾声",
    "终章",
    "后记",
    "番外",
    "附录",
    "间章",
    "外传",
    "序",
)

_EN_WORD_ONES = (
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
)
_EN_WORD_TENS = (
    "twenty",
    "thirty",
    "forty",
    "fifty",
    "sixty",
    "seventy",
    "eighty",
    "ninety",
)
_EN_WORDS: dict[str, int] = {
    **{word: index + 1 for index, word in enumerate(_EN_WORD_ONES)},
    **{word: (index + 2) * 10 for index, word in enumerate(_EN_WORD_TENS)},
}
EN_NUMBER_WORDS: tuple[str, ...] = tuple(
    sorted(_EN_WORDS, key=lambda word: (-len(word), word))
)
_EN_WORD_ALT = "|".join(EN_NUMBER_WORDS)
_EN_NUM = (
    r"(?:[" + _DIGITS + r"]+|"
    r"[IVXLCDM]+|"
    r"(?:" + _EN_WORD_ALT + r"))"
)
_EN_TITLE = r"(?:(?:\s*[:：\-–—.．]\s*|\s+)(?P<title>.{1," + str(MAX_EN_TITLE_CHARS) + r"}))?"

_GUARD = r"(?!.*。\s*$)(?=.{0," + str(MAX_TITLE_LINE_CHARS) + r"}\s*$)"

_ZH_CHAPTER_PATTERN = (
    r"^\s*"
    + _GUARD
    + r"第\s*"
    + _ZH_NUM
    + r"\s*(?:["
    + _ZH_UNITS_ATTACH
    + r"](?:"
    + _ZH_SEP
    + r".{1,"
    + str(MAX_ZH_TITLE_CHARS)
    + r"}|.{1,"
    + str(MAX_ZH_TITLE_CHARS)
    + r"})?|["
    + _ZH_UNITS_STRICT
    + r"](?:"
    + _ZH_SEP
    + r".{1,"
    + str(MAX_ZH_TITLE_CHARS)
    + r"})?)\s*$"
)

_ZH_EXTRA_PATTERN = (
    r"^\s*"
    + _GUARD
    + r"(?:"
    + "|".join(_EXTRA_MARKERS)
    + r")"
    + r"(?:\s*"
    + _ZH_NUM
    + r")?"
    + r"(?:(?:\s*[:：、.．\-—–―·]\s*|\s+)(.{1,"
    + str(MAX_ZH_TITLE_CHARS)
    + r"}))?\s*$"
)

_ZH_VOLUME_PATTERN = (
    r"^\s*"
    + _GUARD
    + r"第\s*"
    + _ZH_NUM
    + r"\s*["
    + _ZH_VOLUME_UNITS
    + r"](?:"
    + _ZH_SEP
    + r".{0,"
    + str(MAX_ZH_TITLE_CHARS)
    + r"})?\s*$"
)

_EN_CHAPTER_PATTERN = (
    r"^\s*"
    + _GUARD
    + r"(?:Chapter|Episode|Ch\.)\s+(?P<num>"
    + _EN_NUM
    + r")"
    + _EN_TITLE
    + r"\s*$"
)

_EN_VOLUME_PATTERN = (
    r"^\s*"
    + _GUARD
    + r"(?:Volume|Part|Book)\s+(?P<num>"
    + _EN_NUM
    + r")"
    + _EN_TITLE
    + r"\s*$"
)

_MD_HEADING_PATTERN = (
    r"^\s*"
    + _GUARD
    + r"#{1,3}\s+(?P<title>.{1,"
    + str(MAX_MD_TITLE_CHARS)
    + r"})\s*$"
)

_FLAG_MAP = {"i": re.IGNORECASE}


@lru_cache(maxsize=512)
def compile_pattern(pattern: str, flags: str = "") -> re.Pattern[str]:
    re_flags = 0
    for char in flags:
        try:
            re_flags |= _FLAG_MAP[char]
        except KeyError as exc:
            raise ValueError(f"unsupported rule flag: {char!r}") from exc
    return re.compile(pattern, re_flags)


@dataclass(frozen=True)
class Rule:
    id: str
    name: str
    kind: str
    pattern: str
    flags: str = ""
    source: str = "builtin"
    sample: str | None = None
    created_at: str | None = None
    number_style: str | None = field(default=None, compare=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "pattern": self.pattern,
            "flags": self.flags,
            "source": self.source,
        }
        if self.sample is not None:
            data["sample"] = self.sample
        if self.created_at is not None:
            data["createdAt"] = self.created_at
        return data

    def match_line(self, line: str) -> re.Match[str] | None:
        stripped = line.strip()
        if not stripped:
            return None
        if "\n" in stripped or "\r" in stripped:
            return None
        if len(stripped) > MAX_TITLE_LINE_CHARS:
            return None
        if stripped.endswith("。"):
            return None
        try:
            compiled = compile_pattern(self.pattern, self.flags)
        except (re.error, ValueError):
            return None
        match = compiled.fullmatch(stripped)
        if match is None:
            return None
        if self.number_style == "en":
            raw_number = match.groupdict().get("num")
            if raw_number is None or not is_valid_english_number(raw_number):
                return None
        return match

    def matches(self, line: str) -> bool:
        return self.match_line(line) is not None


def rule_from_mapping(data: Mapping[str, Any], *, source: str = "user") -> Rule:
    if not isinstance(data, Mapping):
        raise ValueError("rule entry must be a JSON object")
    rule_id = data.get("id")
    if not isinstance(rule_id, str) or not rule_id:
        raise ValueError("rule id must be a non-empty string")
    if rule_id.startswith("builtin:") or any(
        rule.id == rule_id for rule in BUILTIN_RULES
    ):
        raise ValueError(f"rule {rule_id!r} uses a reserved builtin id")
    kind = data.get("kind")
    if kind not in RULE_KINDS:
        raise ValueError(f"rule {rule_id!r} has unsupported kind {kind!r}")
    pattern = data.get("pattern")
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"rule {rule_id!r} must have a non-empty pattern")
    raw_source = data.get("source", source)
    if raw_source != "user" or source != "user":
        raise ValueError(f"rule {rule_id!r} in the user rule store must have source 'user'")
    flags = data.get("flags", "")
    if not isinstance(flags, str):
        raise ValueError(f"rule {rule_id!r} flags must be a string")
    if any(char not in _FLAG_MAP for char in flags):
        raise ValueError(f"rule {rule_id!r} uses unsupported flags {flags!r}")
    name = data.get("name", rule_id)
    if not isinstance(name, str) or not name:
        name = rule_id
    sample = data.get("sample")
    if sample is not None and not isinstance(sample, str):
        raise ValueError(f"rule {rule_id!r} sample must be a string")
    created_at = data.get("createdAt")
    if created_at is not None and not isinstance(created_at, str):
        raise ValueError(f"rule {rule_id!r} createdAt must be a string")
    try:
        compile_pattern(pattern, flags)
    except (re.error, ValueError) as exc:
        raise ValueError(f"rule {rule_id!r} pattern is invalid: {exc}") from exc
    return Rule(
        id=rule_id,
        name=name,
        kind=kind,
        pattern=pattern,
        flags=flags,
        source="user",
        sample=sample,
        created_at=created_at,
    )


def builtin_rules() -> tuple[Rule, ...]:
    return (
        Rule(
            id="builtin:zh-chapter",
            name="中文章节（章/回/节/话/集/幕）",
            kind="chapter",
            pattern=_ZH_CHAPTER_PATTERN,
            flags="",
            source="builtin",
        ),
        Rule(
            id="builtin:en-chapter",
            name="英文章节（Chapter/Episode/Ch.）",
            kind="chapter",
            pattern=_EN_CHAPTER_PATTERN,
            flags="i",
            source="builtin",
            number_style="en",
        ),
        Rule(
            id="builtin:md-heading",
            name="Markdown 标题（#～###）",
            kind="chapter",
            pattern=_MD_HEADING_PATTERN,
            flags="",
            source="builtin",
        ),
        Rule(
            id="builtin:zh-extra",
            name="中文特殊篇目（序/楔子/尾声/番外/后记等）",
            kind="extra",
            pattern=_ZH_EXTRA_PATTERN,
            flags="",
            source="builtin",
        ),
        Rule(
            id="builtin:en-volume",
            name="英文卷部（Volume/Part/Book）",
            kind="volume",
            pattern=_EN_VOLUME_PATTERN,
            flags="i",
            source="builtin",
            number_style="en",
        ),
        Rule(
            id="builtin:zh-volume",
            name="中文卷部篇（第X卷/部/篇）",
            kind="volume",
            pattern=_ZH_VOLUME_PATTERN,
            flags="",
            source="builtin",
        ),
    )


BUILTIN_RULES: tuple[Rule, ...] = builtin_rules()


@dataclass(frozen=True)
class TitleMatch:
    rule: Rule
    kind: str
    title: str


def classify_line(line: str, rules: Sequence[Rule]) -> TitleMatch | None:
    stripped = line.strip()
    if not stripped:
        return None
    for rule in rules:
        if rule.match_line(stripped) is not None:
            return TitleMatch(rule=rule, kind=rule.kind, title=stripped)
    return None


def match_title(line: str, rules: Sequence[Rule] | None = None) -> TitleMatch | None:
    active = BUILTIN_RULES if rules is None else tuple(rules)
    return classify_line(line, active)


def matching_rules(user_rules: Sequence[Rule] = ()) -> tuple[Rule, ...]:
    indexed = list(enumerate(user_rules))
    indexed.sort(key=lambda item: (item[1].created_at or "", item[0]), reverse=True)
    ordered = tuple(rule for _, rule in indexed)
    return ordered + BUILTIN_RULES


@dataclass(frozen=True)
class Section:
    title: str
    kind: str
    volume: str | None
    lines: tuple[str, ...]
    rule_id: str

    @property
    def body(self) -> str:
        return "\n".join(self.lines)

    @property
    def line_count(self) -> int:
        return len(self.lines)

    @property
    def char_count(self) -> int:
        return sum(len(line) for line in self.lines)


@dataclass(frozen=True)
class SliceResult:
    sections: tuple[Section, ...]
    rules_used: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return len(self.sections) >= 2 and any(
            section.kind == "chapter" for section in self.sections
        )


def _trim_body(lines: Sequence[str]) -> tuple[str, ...]:
    start = 0
    end = len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return tuple(lines[start:end])


def slice_lines(lines: Iterable[str], rules: Sequence[Rule]) -> SliceResult:
    raw_sections: list[dict[str, Any]] = []
    preamble: list[str] = []
    pending: list[str] = []
    collecting_preamble = True
    after_volume = False
    current_volume: str | None = None
    rules_used: list[str] = []
    seen_rules: set[str] = set()

    for line in lines:
        matched = classify_line(line, rules)
        if matched is None:
            if collecting_preamble:
                preamble.append(line)
            elif after_volume:
                pending.append(line)
            else:
                raw_sections[-1]["body"].append(line)
            continue
        if matched.rule.id not in seen_rules:
            seen_rules.add(matched.rule.id)
            rules_used.append(matched.rule.id)
        collecting_preamble = False
        if matched.kind == "volume":
            current_volume = matched.title
            after_volume = True
            continue
        initial_body = pending
        pending = []
        after_volume = False
        raw_sections.append(
            {
                "title": matched.title,
                "kind": matched.kind,
                "volume": current_volume,
                "rule_id": matched.rule.id,
                "body": initial_body,
            }
        )

    sections: list[Section] = []
    preamble_body = _trim_body(preamble)
    if preamble_body:
        sections.append(
            Section(
                title=PREAMBLE_TITLE,
                kind="extra",
                volume=None,
                lines=preamble_body,
                rule_id=PREAMBLE_RULE_ID,
            )
        )
    for item in raw_sections:
        trimmed = _trim_body(item["body"])
        if not trimmed:
            continue
        sections.append(
            Section(
                title=item["title"],
                kind=item["kind"],
                volume=item["volume"],
                lines=trimmed,
                rule_id=item["rule_id"],
            )
        )
    return SliceResult(sections=tuple(sections), rules_used=tuple(rules_used))


def slice_text(text: str, rules: Sequence[Rule] | None = None) -> SliceResult:
    active = BUILTIN_RULES if rules is None else tuple(rules)
    return slice_lines(text.split("\n"), active)


_ROMAN_VALUES = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
_ROMAN_TABLE = (
    (90, "XC"),
    (50, "L"),
    (40, "XL"),
    (10, "X"),
    (9, "IX"),
    (5, "V"),
    (4, "IV"),
    (1, "I"),
)


def _roman_to_int(token: str) -> int:
    total = 0
    previous = 0
    for char in reversed(token):
        value = _ROMAN_VALUES[char]
        if value < previous:
            total -= value
        else:
            total += value
            previous = value
    return total


def _int_to_roman(number: int) -> str:
    remaining = number
    parts: list[str] = []
    for value, symbol in _ROMAN_TABLE:
        while remaining >= value:
            parts.append(symbol)
            remaining -= value
    return "".join(parts)


def is_valid_english_number(token: str) -> bool:
    stripped = token.strip()
    if not stripped:
        return False
    upper = stripped.upper()
    if all(char in _ROMAN_VALUES for char in upper):
        number = _roman_to_int(upper)
        return 1 <= number <= 99 and _int_to_roman(number) == upper
    if stripped.isdigit():
        try:
            number = int(stripped)
        except ValueError:
            return False
        return 1 <= number <= 99
    word = stripped.lower()
    if word in _EN_WORDS:
        return 1 <= _EN_WORDS[word] <= 99
    return False


__all__ = [
    "BUILTIN_RULES",
    "MAX_TITLE_LINE_CHARS",
    "PREAMBLE_RULE_ID",
    "PREAMBLE_TITLE",
    "RULE_KINDS",
    "RULE_SOURCES",
    "Rule",
    "Section",
    "SliceResult",
    "TitleMatch",
    "builtin_rules",
    "classify_line",
    "compile_pattern",
    "is_valid_english_number",
    "match_title",
    "matching_rules",
    "rule_from_mapping",
    "slice_lines",
    "slice_text",
]
