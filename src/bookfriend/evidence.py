from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, replace
from typing import Any, Iterable

_QUOTE_MARKS = str.maketrans("", "", "“”‘’\"'「」『』")


def normalize_quote(text: str) -> str:

    return "".join(str(text or "").split()).translate(_QUOTE_MARKS)


def quote_hash(text: str) -> str:
    return hashlib.sha1(normalize_quote(text).encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class EvidenceSpan:

    chapter: int
    start: int
    end: int
    text: str
    kind: str = "observed"
    title: str = ""

    def key(self) -> str:
        return f"{self.chapter}:{self.start}-{self.end}:{quote_hash(self.text)}"

    def to_citation(self, *, text_limit: int | None = None) -> dict[str, Any]:
        text = self.text
        if text_limit is not None and len(text) > text_limit:
            text = text[: max(0, text_limit - 1)] + "…"
        return {
            "chapter": self.chapter,
            "title": self.title,
            "line": self.start,
            "end": self.end,
            "text": text,
            "kind": self.kind,
            "quote_hash": quote_hash(self.text),
        }


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _numbered_lines(text: str) -> list[int]:
    numbers: list[int] = []
    for line in text.splitlines():
        line_no, _body = _number_and_body(line)
        if line_no is not None:
            numbers.append(line_no)
    return numbers


def _read_observation(
    args: dict[str, Any],
    observation: dict[str, Any],
) -> EvidenceSpan | None:
    requested_chapter = _as_int(args.get("chapter"))
    observed_chapter = _as_int(observation.get("chapter"))
    if requested_chapter and observed_chapter:
        if requested_chapter != observed_chapter:
            return None
    chapter = observed_chapter or requested_chapter
    if not chapter:
        return None
    requested_start = max(1, _as_int(args.get("start"), 1))
    start = max(1, _as_int(observation.get("start"), requested_start))
    if start < requested_start:
        return None
    requested_end = _as_int(args.get("end"), 0)
    end = max(start, _as_int(observation.get("end"), start))
    if requested_end and end > requested_end:
        return None
    text = observation.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    numbers = _numbered_lines(text)
    if numbers and numbers != list(range(start, end + 1)):
        return None
    return EvidenceSpan(
        chapter=chapter,
        start=start,
        end=end,
        text=text,
        kind="read",
        title=str(observation.get("title", "")),
    )


def spans_from_observation(
    name: str,
    args: dict[str, Any],
    observation: Any,
) -> list[EvidenceSpan]:

    if not isinstance(observation, dict) or observation.get("error"):
        return []
    if name == "read_chapter":
        span = _read_observation(args, observation)
        return [span] if span is not None else []
    if name == "search_text":
        hits = observation.get("hits")
        if not isinstance(hits, list):
            return []
        requested_chapter = _as_int(args.get("chapter"))
        out: list[EvidenceSpan] = []
        for hit in hits:
            if not isinstance(hit, dict):
                continue
            chapter = _as_int(hit.get("chapter"))
            line = _as_int(hit.get("line"))
            text = hit.get("text")
            if not chapter or not line or not isinstance(text, str) or not text:
                continue
            if requested_chapter and chapter != requested_chapter:
                continue
            out.append(
                EvidenceSpan(
                    chapter=chapter,
                    start=line,
                    end=line,
                    text=text,
                    kind="search",
                    title=str(hit.get("title", "")),
                )
            )
        return out
    return []


def spans_from_tool_trace(tool_trace: Iterable[dict[str, Any]]) -> list[EvidenceSpan]:
    spans: list[EvidenceSpan] = []
    for item in tool_trace:
        if not isinstance(item, dict):
            continue
        spans.extend(
            spans_from_observation(
                str(item.get("tool", "")),
                item.get("args") if isinstance(item.get("args"), dict) else {},
                item.get("observation"),
            )
        )
    return spans


def _number_and_body(line: str) -> tuple[int | None, str]:
    head, sep, body = line.lstrip().partition("\t")
    if sep and head.isdigit():
        return int(head), body
    return None, line


def _quoted_line_spans(
    span: EvidenceSpan,
    normalized_quotes: list[str],
) -> list[EvidenceSpan]:

    if span.kind != "read":
        return []
    lines: list[tuple[int, str, str, str]] = []
    for line in span.text.splitlines():
        line_no, body = _number_and_body(line)
        if line_no is None:
            continue
        strict = normalize_quote(body)
        lines.append((line_no, strict, _content_chars(strict), line))
    if not lines:
        return []

    out: list[EvidenceSpan] = []
    seen: set[tuple[int, int]] = set()
    for quote in normalized_quotes:
        if not quote:
            continue
        loose_quote = _content_chars(quote)
        best: tuple[int, int, int] | None = None
        for start in range(len(lines)):
            combined = ""
            combined_loose = ""
            for end in range(start, min(len(lines), start + 40)):
                combined += lines[end][1]
                combined_loose += lines[end][2]
                matched = quote in combined or (
                    bool(loose_quote) and loose_quote in combined_loose
                )
                if matched:
                    span_len = end - start
                    if (
                        best is None
                        or span_len < best[0]
                        or (span_len == best[0] and start < best[1])
                    ):
                        best = (span_len, start, end)
                    break
                if len(combined) > len(quote) + 120:
                    break
        if best is None:
            continue
        _, start_index, end_index = best
        key = (lines[start_index][0], lines[end_index][0])
        if key in seen:
            continue
        seen.add(key)
        out.append(
            replace(
                span,
                start=key[0],
                end=key[1],
                text="\n".join(
                    item[3]
                    for item in lines[start_index : end_index + 1]
                ),
                kind="quoted",
            )
        )
    return out


def mark_quoted(
    spans: Iterable[EvidenceSpan],
    quotes: Iterable[str],
) -> list[EvidenceSpan]:
    normalized_quotes = [
        normalize_quote(quote)
        for quote in quotes
        if normalize_quote(quote)
    ]
    if not normalized_quotes:
        return list(spans)

    def quote_parts(quote: str) -> list[str]:
        parts = [
            normalize_quote(part)
            for part in re.split(r"……|…|\.\.\.", quote)
            if len(normalize_quote(part)) >= 8
        ]
        return parts or [quote]

    out: list[EvidenceSpan] = []
    for span in spans:
        localized: list[EvidenceSpan] = []
        seen_lines: set[tuple[int, int]] = set()
        for quote in normalized_quotes:
            for part in quote_parts(quote):
                for found in _quoted_line_spans(span, [part]):
                    key = (found.start, found.end)
                    if key in seen_lines:
                        continue
                    seen_lines.add(key)
                    localized.append(found)
        if localized:
            out.extend(localized)
            continue
        text = normalize_quote(span.text)
        loose_text = _content_chars(text)
        if any(
            part in text
            or (
                bool(normalize_quote_loose(part))
                and normalize_quote_loose(part) in loose_text
            )
            for quote in normalized_quotes
            for part in quote_parts(quote)
        ):
            out.append(replace(span, kind="quoted"))
        else:
            out.append(span)
    return out


def _content_chars(text: str) -> str:
    return "".join(
        char
        for char in normalize_quote(text)
        if char.isalnum() or "\u4e00" <= char <= "\u9fff"
    )


def normalize_quote_loose(text: str) -> str:

    return _content_chars(text)


def _gram_set(text: str, size: int) -> set[str]:
    return {
        text[index : index + size]
        for index in range(len(text) - size + 1)
    }


def _answer_overlap(
    span: EvidenceSpan,
    answer_text: str,
    answer_grams: dict[int, set[str]],
) -> int:
    span_text = _content_chars(span.text)
    if not answer_text or not span_text:
        return 0
    score = 0
    for size in (4, 3, 2):
        if len(answer_text) < size or len(span_text) < size:
            continue
        span_grams = _gram_set(span_text, size)
        score += size * len(answer_grams[size] & span_grams)
    if span.title and _content_chars(span.title) in answer_text:
        score += 30
    title_chapter = re.search(r"第\s*(\d+)\s*章", span.title)
    if title_chapter:
        number = int(title_chapter.group(1))
        chapter_markers = (
            f"第{number}章",
            f"第{number:02d}章",
        )
        if any(marker in answer_text for marker in chapter_markers):
            score += 20
    return score


def rank_spans_for_answer(
    spans: Iterable[EvidenceSpan],
    answer: str,
    *,
    limit: int = 12,
) -> list[EvidenceSpan]:
    indexed = list(enumerate(spans))
    answer_text = _content_chars(answer)
    if not answer_text:
        return [span for _, span in indexed[:limit]]
    answer_grams = {
        size: _gram_set(answer_text, size)
        for size in (4, 3, 2)
    }

    def sort_key(item: tuple[int, EvidenceSpan]) -> tuple[int, int, int]:
        index, span = item
        quoted_rank = 0 if span.kind == "quoted" else 1
        return (
            quoted_rank,
            -_answer_overlap(span, answer_text, answer_grams),
            index,
        )

    ranked = sorted(indexed, key=sort_key)
    return [span for _, span in ranked[:limit]]


def citations_from_spans(
    spans: Iterable[EvidenceSpan],
    *,
    text_limit: int | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    quoted_lines: set[tuple[int, int]] = set()
    for span in spans:
        key = span.key()
        if key in seen:
            continue
        if span.kind == "quoted":
            line_key = (span.chapter, span.start)
            if line_key in quoted_lines:
                continue
            quoted_lines.add(line_key)
        seen.add(key)
        out.append(span.to_citation(text_limit=text_limit))
        if limit is not None and len(out) >= limit:
            break
    return out
