"""Minimal Markdown helpers: ATX headings and inline local links.

This is intentionally not a full Markdown renderer; it handles the subset that
the knowledge checks need (README §7/§8): ATX headings outside fenced code and
inline ``[text](target)`` links outside fenced code and inline code spans.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
_ATX_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


@dataclass(frozen=True)
class Heading:
    line: int
    level: int
    text: str


def _mask_comments(text: str) -> str:
    def blank(match: re.Match[str]) -> str:
        return re.sub(r"[^\n]", " ", match.group(0))

    return _COMMENT_RE.sub(blank, text)


def _iter_outside_fences(text: str):
    """Yield ``(line_number, line)`` pairs for lines outside fenced code."""
    in_fence: tuple[str, int] | None = None
    for number, line in enumerate(text.split("\n"), start=1):
        match = _FENCE_RE.match(line)
        if in_fence is not None:
            if match:
                marker = match.group(1)
                if marker[0] == in_fence[0] and len(marker) >= in_fence[1]:
                    remainder = match.group(2).strip()
                    if not remainder:
                        in_fence = None
            continue
        if match:
            marker = match.group(1)
            if marker[0] == "~" or "`" not in match.group(2):
                in_fence = (marker[0], len(marker))
                continue
        yield number, line


def parse_headings(text: str) -> list[Heading]:
    """ATX headings outside fenced code blocks."""
    masked = _mask_comments(text)
    headings: list[Heading] = []
    for number, line in _iter_outside_fences(masked):
        match = _ATX_RE.match(line)
        if not match:
            continue
        content = (match.group(2) or "").strip()
        content = re.sub(r"[ \t]+#+$", "", content).strip()
        headings.append(Heading(line=number, level=len(match.group(1)), text=content))
    return headings


def find_headings(text: str, heading: str) -> list[Heading]:
    wanted = heading.strip()
    return [item for item in parse_headings(text) if item.text == wanted]


def section_body(text: str, heading: Heading) -> str:
    """Body under a heading until the next heading of same/higher level."""
    lines = text.split("\n")
    start = heading.line  # 0-based index of the line after the heading
    end = len(lines)
    for other in parse_headings(text):
        if other.line > heading.line and other.level <= heading.level:
            end = other.line - 1
            break
    body = [line.rstrip() for line in lines[start:end]]
    while body and not body[0].strip():
        body.pop(0)
    while body and not body[-1].strip():
        body.pop()
    return "\n".join(body)


def _mask_inline_code(line: str) -> str:
    chars = list(line)
    length = len(line)
    index = 0
    while index < length:
        if line[index] != "`":
            index += 1
            continue
        end = index
        while end < length and line[end] == "`":
            end += 1
        run = end - index
        cursor = end
        closing = -1
        while cursor < length:
            if line[cursor] == "`":
                marker_end = cursor
                while marker_end < length and line[marker_end] == "`":
                    marker_end += 1
                if marker_end - cursor == run:
                    closing = marker_end
                    break
                cursor = marker_end
            else:
                cursor += 1
        if closing == -1:
            index = end
            continue
        for pos in range(index, closing):
            if chars[pos] != "\n":
                chars[pos] = " "
        index = closing
    return "".join(chars)


def _parse_target(line: str, pos: int) -> tuple[str, int] | None:
    """Parse the destination of an inline link; returns (target, next pos)."""
    length = len(line)
    while pos < length and line[pos] in " \t":
        pos += 1
    if pos < length and line[pos] == "<":
        end = line.find(">", pos + 1)
        if end == -1:
            return None
        target = line[pos + 1 : end]
        pos = end + 1
    else:
        start = pos
        depth = 0
        escaped = False
        while pos < length:
            char = line[pos]
            if escaped:
                escaped = False
                pos += 1
                continue
            if char == "\\":
                escaped = True
                pos += 1
                continue
            if char == "(":
                depth += 1
            elif char == ")":
                if depth == 0:
                    break
                depth -= 1
            elif char in " \t":
                break
            pos += 1
        target = line[start:pos]
        if not target:
            return None
    while pos < length and line[pos] in " \t":
        pos += 1
    if pos < length and line[pos] in "\"'(":
        opener = line[pos]
        closer = ")" if opener == "(" else opener
        pos += 1
        while pos < length:
            if line[pos] == "\\":
                pos += 2
                continue
            if line[pos] == closer:
                pos += 1
                break
            pos += 1
        while pos < length and line[pos] in " \t":
            pos += 1
    if pos >= length or line[pos] != ")":
        return None
    return target, pos + 1


def iter_links(text: str) -> list[tuple[int, str]]:
    """Inline local-link candidates outside fences/inline code/images."""
    masked = _mask_comments(text)
    links: list[tuple[int, str]] = []
    for number, raw_line in _iter_outside_fences(masked):
        line = _mask_inline_code(raw_line)
        cursor = 0
        while True:
            marker = line.find("](", cursor)
            if marker == -1:
                break
            open_index = line.rfind("[", 0, marker)
            if open_index == -1:
                cursor = marker + 2
                continue
            if open_index > 0 and line[open_index - 1] == "\\":
                cursor = marker + 2
                continue
            is_image = open_index > 0 and line[open_index - 1] == "!"
            parsed = _parse_target(line, marker + 2)
            if parsed is None:
                cursor = marker + 2
                continue
            target, next_pos = parsed
            cursor = max(next_pos, marker + 2)
            if is_image:
                continue
            cleaned = re.sub(r"\\([\\()<> ])", r"\1", target).strip()
            if cleaned:
                links.append((number, cleaned))
    return links
