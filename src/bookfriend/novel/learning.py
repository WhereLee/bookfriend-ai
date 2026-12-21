from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable, Sequence

from .errors import NovelError
from .rules import (
    EN_NUMBER_WORDS,
    Rule,
    SliceResult,
    compile_pattern,
    matching_rules,
    slice_text,
)

CHAPTER_FORMAT_MESSAGE = (
    "未能识别到足够的章节标题：至少需要 2 个有效分节，且其中至少 1 个为“章/回”等正文章节；"
    "请提供“第一章”标题那一行的样例。"
)
CHAPTER_FORMAT_PROMPT = (
    "未能识别到足够的章节标题（至少需要 2 个有效分节，且其中至少 1 个为“章/回”等正文章节）。\n"
    "请粘贴“第一章”标题那一行的原文（例如：第一章 初遇；若第一章带卷名可一并给出，如：第一卷 风起 第一章 初遇）。\n"
    "输入空行取消："
)

_DIGITS = "0-9０-９"
_ZH_NUM_CHARS = "零〇一二三四五六七八九十百千万两"
_ZH_UPPER_NUM_CHARS = "壹贰叁肆伍陆柒捌玖拾佰仟"
_CN_NUMBER = (
    r"(?:["
    + _DIGITS
    + r"]+|["
    + _ZH_NUM_CHARS
    + r"]+|["
    + _ZH_UPPER_NUM_CHARS
    + r"]+)"
)
_UNITS_CHAPTER = "章回节话集幕"
_UNITS_VOLUME = "卷部篇"
_ALL_UNITS = _UNITS_CHAPTER + _UNITS_VOLUME
_CLOSE_BRACKETS = "】」』》〉〕）)]}"
_SEPARATOR_CHARS = ":：、.．-—–―·,，"
_SEP_CLASS = "[" + re.escape(_SEPARATOR_CHARS) + "]"
_EN_WORD_ALT = "|".join(EN_NUMBER_WORDS)
_EN_WORD_UNITS = "one|two|three|four|five|six|seven|eight|nine"
_LEARN_NUM = (
    r"(?:["
    + _DIGITS
    + r"]+"
    r"|["
    + _ZH_NUM_CHARS
    + r"]+"
    r"|["
    + _ZH_UPPER_NUM_CHARS
    + r"]+"
    r"|(?i:[IVXLCDM]+)"
    r"|(?i:(?:"
    + _EN_WORD_ALT
    + r")(?:[-\s](?:"
    + _EN_WORD_UNITS
    + r"))?))"
)
_GUARD = r"^\s*(?!.*。\s*$)(?=.{0,100}\s*$)"

_ZH_MARKER_RE = re.compile(
    r"第\s*(?P<num>" + _CN_NUMBER + r")\s*(?P<unit>[" + _ALL_UNITS + r"])"
)
_EN_MARKER_RE = re.compile(
    r"(?P<unit>[A-Za-z]+\.?)\s*(?P<num>"
    + _LEARN_NUM
    + r")(?=(?:st|nd|rd|th)?(?![A-Za-z]))"
)
_ZH_VOLUME_PREFIX_RE = re.compile(
    r"第\s*(?P<num>" + _CN_NUMBER + r")\s*(?P<unit>[" + _UNITS_VOLUME + r"])"
)
_EN_VOLUME_PREFIX_RE = re.compile(
    r"(?P<unit>Volume|Vol\.?|Part|Book)\s*(?P<num>" + _LEARN_NUM + r")",
    re.IGNORECASE,
)
_VOLUME_WORDS = frozenset({"volume", "vol", "part", "book"})
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
_TRAILING_CLOSE_RE = re.compile(
    r"([" + re.escape(_CLOSE_BRACKETS) + r"]+)\s*$"
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def user_rule_id(pattern: str, flags: str) -> str:
    digest = hashlib.sha256((pattern + "\x00" + flags).encode("utf-8")).hexdigest()
    return "user-" + digest[:8]


def make_user_rule(
    pattern: str,
    flags: str,
    sample: str,
    *,
    created_at: str | None = None,
    name: str | None = None,
) -> Rule:
    return Rule(
        id=user_rule_id(pattern, flags),
        name=name or f"用户规则：{sample}",
        kind="chapter",
        pattern=pattern,
        flags=flags,
        source="user",
        sample=sample,
        created_at=created_at or utc_now_iso(),
    )


@dataclass(frozen=True)
class Candidate:
    pattern: str
    flags: str
    sample: str


@dataclass(frozen=True)
class LearnedRule:
    rule: Rule
    result: SliceResult
    sample: str
    is_new: bool


@dataclass(frozen=True)
class _Marker:
    style: str
    sample: str
    prefix: str
    chapter_part: str
    unit_after: str
    close: str
    structure: str
    title: str
    chapter_like: bool
    marker_start: int
    unit_start: int
    unit_text: str


def _split_tail(rest: str) -> tuple[str, str, str]:
    close = ""
    index = 0
    probe = 0
    while probe < len(rest) and rest[probe].isspace():
        probe += 1
    if probe < len(rest) and rest[probe] in _CLOSE_BRACKETS:
        index = probe
        close_chars: list[str] = []
        while index < len(rest) and rest[index] in _CLOSE_BRACKETS:
            close_chars.append(rest[index])
            index += 1
        close = "".join(close_chars)
    start = index
    while index < len(rest) and (
        rest[index].isspace() or rest[index] in _SEPARATOR_CHARS
    ):
        index += 1
    structure = rest[start:index]
    title = rest[index:]
    return close, structure, title


def _build_marker(
    *,
    style: str,
    sample: str,
    prefix: str,
    chapter_part: str,
    unit_after: str,
    rest: str,
    chapter_like: bool,
    marker_start: int,
    unit_start: int,
    unit_text: str,
) -> _Marker:
    close, structure, title = _split_tail(rest)
    return _Marker(
        style=style,
        sample=sample,
        prefix=prefix,
        chapter_part=chapter_part,
        unit_after=unit_after,
        close=close,
        structure=structure,
        title=title,
        chapter_like=chapter_like,
        marker_start=marker_start,
        unit_start=unit_start,
        unit_text=unit_text,
    )


def _parse_markers(sample: str) -> list[_Marker]:
    markers: list[_Marker] = []
    for match in _ZH_MARKER_RE.finditer(sample):
        unit = match.group("unit")
        num_start = match.start("num")
        markers.append(
            _build_marker(
                style="zh",
                sample=sample,
                prefix=sample[:num_start],
                chapter_part=sample[match.start() : num_start],
                unit_after=unit,
                rest=sample[match.end() :],
                chapter_like=unit in _UNITS_CHAPTER,
                marker_start=match.start(),
                unit_start=match.start("unit"),
                unit_text=unit,
            )
        )
    for match in _EN_MARKER_RE.finditer(sample):
        unit_text = match.group("unit")
        unit_key = unit_text.rstrip(".").lower()
        num_start = match.start("num")
        unit_start = match.start("unit")
        markers.append(
            _build_marker(
                style="en",
                sample=sample,
                prefix=sample[:num_start],
                chapter_part=sample[unit_start:num_start],
                unit_after="",
                rest=sample[match.end() :],
                chapter_like=unit_key not in _VOLUME_WORDS,
                marker_start=unit_start,
                unit_start=unit_start,
                unit_text=unit_text,
            )
        )
    markers.sort(key=lambda marker: marker.marker_start)
    return markers


def _numeric_markers(sample: str) -> list[_Marker]:
    markers: list[_Marker] = []
    for match in re.finditer(_LEARN_NUM, sample):
        start, end = match.span()
        prefix = sample[:start]
        if any(char.isalnum() for char in prefix):
            continue
        if end < len(sample) and sample[end].isalnum():
            continue
        markers.append(
            _build_marker(
                style="numeric",
                sample=sample,
                prefix=prefix,
                chapter_part="",
                unit_after="",
                rest=sample[end:],
                chapter_like=True,
                marker_start=start,
                unit_start=start,
                unit_text="",
            )
        )
    return markers


def _prepare_sample(raw: str) -> tuple[str | None, str]:
    if not isinstance(raw, str):
        return None, "样例必须是文本"
    stripped = raw.strip()
    if not stripped:
        return None, "样例为空"
    if "\n" in stripped or "\r" in stripped:
        return None, "样例必须是单行的第一章标题"
    if len(stripped) > 100:
        return None, "样例标题行超过 100 字符"
    if stripped.endswith("。"):
        return None, "样例标题行不能以句号结尾"
    return stripped, ""


def _escape_flex_literal(text: str) -> str:
    parts: list[str] = []
    for match in re.finditer(r"\s+|\S", text):
        token = match.group(0)
        if token.isspace():
            parts.append(r"\s*")
        else:
            parts.append(re.escape(token))
    return "".join(parts)


def _title_wildcard(marker: _Marker) -> str:
    limit = max(60, min(len(marker.title), 100))
    return r".{0," + str(limit) + r"}"


def _tail(marker: _Marker, mode: str) -> str:
    wild = _title_wildcard(marker)
    if mode == "strict":
        if marker.structure or marker.title:
            return _escape_flex_literal(marker.structure) + r"\s*" + wild + r"\s*$"
        return r"\s*$"
    if mode == "loose":
        if not marker.structure and not marker.title and not marker.close:
            if marker.style == "numeric":
                return (
                    r"(?:\s*$|\s+"
                    + wild
                    + r"\s*$|"
                    + _SEP_CLASS
                    + r"\s*"
                    + wild
                    + r"\s*$)"
                )
            return r"\s*" + wild + r"\s*$"
        return r"\s*(?:" + _SEP_CLASS + r"\s*)?" + wild + r"\s*$"
    raise ValueError(f"unknown tail mode: {mode}")


def _assemble(marker: _Marker, mode: str, *, intro: str | None = None) -> str:
    if intro is None:
        prefix_pattern = _escape_flex_literal(marker.prefix)
    else:
        prefix_pattern = intro + _escape_flex_literal(marker.chapter_part)
    parts = [_GUARD, prefix_pattern, r"\s*", _LEARN_NUM]
    if marker.unit_after:
        parts.append(r"\s*" + re.escape(marker.unit_after))
    if marker.close:
        parts.append(r"\s*" + _escape_flex_literal(marker.close))
    parts.append(_tail(marker, mode))
    return "".join(parts)


def _needs_loose(marker: _Marker) -> bool:
    if marker.style == "numeric" and not marker.close:
        return not (marker.structure or marker.title)
    return any(char in _SEPARATOR_CHARS for char in marker.structure) or not (
        marker.structure or marker.title
    )


def _inline_intro(marker: _Marker) -> tuple[str, str] | None:
    before_chapter = marker.sample[: marker.marker_start]
    if not before_chapter.strip():
        return None
    found: list[tuple[int, str, re.Match[str]]] = []
    for match in _ZH_VOLUME_PREFIX_RE.finditer(before_chapter):
        found.append((match.start(), "zh", match))
    for match in _EN_VOLUME_PREFIX_RE.finditer(before_chapter):
        found.append((match.start(), "en", match))
    if not found:
        return None
    found.sort(key=lambda item: item[0])
    volume_start, kind, match = found[-1]
    before_volume = marker.sample[:volume_start]
    tail_text = marker.sample[match.end() : marker.marker_start]
    close_match = _TRAILING_CLOSE_RE.search(tail_text)
    close_tail = close_match.group(1) if close_match else ""
    if kind == "zh":
        volume_pattern = r"第\s*" + _CN_NUMBER + r"\s*[卷部篇]\s*.{0,60}?\s*"
        volume_literal = match.group("unit")
    else:
        volume_literal = match.group("unit")
        volume_pattern = (
            _escape_flex_literal(volume_literal) + r"\s*" + _LEARN_NUM + r"\s*.{0,60}?\s*"
        )
    intro = _escape_flex_literal(before_volume) + volume_pattern
    if close_tail:
        intro += _escape_flex_literal(close_tail) + r"\s*"
    literal = before_volume + volume_literal + close_tail + marker.chapter_part
    return intro, literal


def _literal_material(marker: _Marker) -> str:
    return (
        marker.prefix
        + marker.unit_after
        + marker.close
        + marker.structure
    )


def _candidate_list(marker: _Marker) -> list[Candidate]:
    entries: list[Candidate] = []

    def add(pattern: str, literal: str) -> None:
        flags_options = [""]
        if _ASCII_LETTER_RE.search(literal):
            flags_options.append("i")
        for flags in flags_options:
            entries.append(Candidate(pattern=pattern, flags=flags, sample=marker.sample))

    strict = _assemble(marker, "strict")
    loose_needed = _needs_loose(marker)
    loose = _assemble(marker, "loose") if loose_needed else None

    inline = _inline_intro(marker)
    if inline is not None:
        intro, intro_literal = inline
        inline_strict = _assemble(marker, "strict", intro=intro)
        add(inline_strict, _literal_material(marker) + intro_literal)
        if loose is not None:
            inline_loose = _assemble(marker, "loose", intro=intro)
            if inline_loose != inline_strict:
                add(inline_loose, _literal_material(marker) + intro_literal)
        anchor_strict = _assemble(marker, "strict", intro="")
        add(anchor_strict, _literal_material(marker))
        if loose is not None:
            anchor_loose = _assemble(marker, "loose", intro="")
            if anchor_loose != anchor_strict:
                add(anchor_loose, _literal_material(marker))
        add(strict, _literal_material(marker))
        if loose is not None and loose != strict:
            add(loose, _literal_material(marker))
        return entries

    add(strict, _literal_material(marker))
    if loose is not None and loose != strict:
        add(loose, _literal_material(marker))
    return entries


def _matches_sample(candidate: Candidate) -> bool:
    try:
        compiled = compile_pattern(candidate.pattern, candidate.flags)
    except (re.error, ValueError):
        return False
    return compiled.fullmatch(candidate.sample) is not None


def generate_candidates(samples: Iterable[str]) -> list[Candidate]:
    prepared: list[str] = []
    problems: list[str] = []
    for raw in samples:
        stripped, problem = _prepare_sample(raw)
        if stripped is None:
            if problem:
                problems.append(problem)
            continue
        prepared.append(stripped)
    if not prepared:
        detail = problems[-1] if problems else "未提供样例"
        raise NovelError(
            "SAMPLE_INVALID",
            f"章节标题样例无效：{detail}。请粘贴包含序号的“第一章”标题行原文（如：第一章 初遇）。",
        )

    parsed = [(sample, _parse_markers(sample)) for sample in prepared]
    any_chapter_like = any(
        marker.chapter_like
        for _, markers in parsed
        for marker in markers
    )
    selected: list[_Marker] = []
    for _, markers in parsed:
        if any_chapter_like:
            selected.extend(marker for marker in markers if marker.chapter_like)
        else:
            selected.extend(markers)
    if not selected:
        for sample in prepared:
            selected.extend(_numeric_markers(sample))
    if not selected:
        raise NovelError(
            "SAMPLE_INVALID",
            "未在样例中找到可识别的章节序号。请粘贴“第一章”标题那一行的原文（需包含 第一章 / Chapter 1 / 1. 等序号）。",
        )

    seen: set[tuple[str, str]] = set()
    candidates: list[Candidate] = []
    for marker in selected:
        for candidate in _candidate_list(marker):
            key = (candidate.pattern, candidate.flags)
            if key in seen:
                continue
            if not _matches_sample(candidate):
                continue
            seen.add(key)
            candidates.append(candidate)
    if not candidates:
        raise NovelError(
            "SAMPLE_INVALID",
            "无法从样例生成可用的“第一章”标题规则；请换一种标题行写法再试（例如只给章标题那一行：第一章 初遇）。",
        )
    return candidates


def learn_rule(
    samples: Iterable[str],
    text: str,
    user_rules: Sequence[Rule] = (),
) -> LearnedRule:
    candidates = generate_candidates(samples)
    existing_rules = tuple(user_rules)
    existing: dict[tuple[str, str], Rule] = {}
    for rule in matching_rules(existing_rules):
        if rule.source != "user":
            continue
        existing.setdefault((rule.pattern, rule.flags), rule)
    best: tuple[int, int, Rule, SliceResult, bool, str] | None = None

    for index, candidate in enumerate(candidates):
        key = (candidate.pattern, candidate.flags)
        existing_rule = existing.get(key)
        if existing_rule is not None:
            if existing_rule.kind != "chapter":
                continue
            trial_rules = matching_rules(existing_rules)
            rule = existing_rule
            is_new = False
        else:
            rule = make_user_rule(candidate.pattern, candidate.flags, candidate.sample)
            trial_rules = (rule,) + matching_rules(existing_rules)
            is_new = True
        result = slice_text(text, trial_rules)
        if not result.ok:
            continue
        if not any(section.rule_id == rule.id for section in result.sections):
            continue
        count = len(result.sections)
        if best is None or count > best[0]:
            best = (count, index, rule, result, is_new, candidate.sample)

    if best is None:
        raise NovelError(
            "CHAPTER_FORMAT_FAILED",
            "样例未能让全书识别出足够的章节标题（至少需要 2 个有效分节，且至少 1 个为“章/回”等正文章节）。"
            "请换一种“第一章”标题行的写法再试（例如只给章标题那一行，如：第一章 初遇）。",
        )
    _, _, rule, result, is_new, sample = best
    return LearnedRule(rule=rule, result=result, sample=sample, is_new=is_new)


__all__ = [
    "CHAPTER_FORMAT_MESSAGE",
    "CHAPTER_FORMAT_PROMPT",
    "Candidate",
    "LearnedRule",
    "generate_candidates",
    "learn_rule",
    "make_user_rule",
    "user_rule_id",
    "utc_now_iso",
]
