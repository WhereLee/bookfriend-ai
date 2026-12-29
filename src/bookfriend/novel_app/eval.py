from __future__ import annotations

import argparse
import dataclasses
import json
import re
import shutil
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ..local.config import LocalSettings, ModelEndpoint
from ..local.runtime import LocalRuntime
from ..novel.errors import NovelError
from ..novel.service import NovelLibrary
from ..novel.store import validate_book_id
from .feature import build_novel_feature

VERIFIER_VERSION = 5
TURN_SETTLE_QUIET_S = 0.05
RESEARCH_SUBAGENT_QUIET_S = 1.5
CASE_TYPES = frozenset({"clue", "chain", "discussion", "boundary"})
CITE_LINK_RE = re.compile(
    r"\[((?:\\.|[^\]\\])*)\]\(cite:(\d+):(\d+)(?:-(\d+))?\)"
)
CITE_BARE_RE = re.compile(r"\[cite:(\d+):(\d+)(?:-(\d+))?\]")
CITE_LINK_TAIL_RE = re.compile(r"^\]\(cite:\d+:\d+(?:-\d+)?\)")
CHAPTER_MENTION_RE = re.compile(r"第\s*(\d+)\s*章")
CHAPTER_TITLE_RE = re.compile(r"第\s*(\d+)\s*章")
SEQ_MENTION_RE = re.compile(r"(?<![A-Za-z])seq\s*=?\s*(\d+)", re.IGNORECASE)
LATIN_LINE_RE = re.compile(
    r"(?<![A-Za-z])L\s*(\d+)(?:\s*[-–—~～至到]\s*L?\s*(\d+))?"
)
CN_LINE_RE = re.compile(
    r"(?:第\s*)?(\d+)\s*(?:[-–—~～至到]\s*(?:第\s*)?(\d+))?\s*行"
)
HANG_LINE_RE = re.compile(r"行\s*(\d+)(?:\s*[-–—~～至到]\s*(\d+))?")
BARE_HANG_LINE_RE = re.compile(r"行\s*(\d+)(?:\s*[-–—~～至到]\s*(\d+))?")
BARE_DI_LINE_RE = re.compile(
    r"第\s*(\d+)(?:\s*[-–—~～至到]\s*第?\s*(\d+))?\s*行"
)
BARE_NUM_HANG_RE = re.compile(r"(\d+)(?:\s*[-–—~～至到]\s*(\d+))?\s*行")
QUOTE_RE = re.compile(
    r'「([^」\n]{2,180})」|“([^”\n]{2,180})”|"([^"\n]{2,180})"'
)
QUOTE_LINK_DISTANCE = 80
QUOTE_SOURCE_BEFORE_RE = re.compile(
    r"(?:原文(?:里|中)?(?:说|写|道)?(?:是|如下)?|原话(?:是)?|写道|写着|写|说道|说|道|问|答|叫|称|引|如下|点破|戳穿|宣布|表示|指出|承认|读法|喝道|笑道|怒道|骂道|叹道|暗道|心道|判道|：|:|——)\s*$"
)
QUOTE_CITATION_AFTER_RE = re.compile(
    r"^[（(][^）)\n]{0,24}(?:第\s*\d+\s*[章节]|第?\s*\d+\s*行|[Ll]\s*\d+)"
)
QUOTE_CITATION_PAREN_BEFORE_RE = re.compile(
    r"（[^（）\n]{0,28}(?:第\s*\d+\s*[章节]|[Ll]\s*\d+|第?\s*\d+\s*行)[^（）\n]{0,20}）\s*$"
)
QUOTE_CITATION_TAIL_BEFORE_RE = re.compile(
    r"(?:第\s*\d+\s*[章节][^\n。；]{0,24}?(?:[Ll]\s*\d+|第?\s*\d+\s*行)|(?<![A-Za-z])[Ll]\s*\d+)\s*$"
)


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    seen: set[str] = set()
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
        if not isinstance(item, dict):
            raise ValueError(f"{path}:{lineno}: case must be an object")
        _validate_case(item, f"{path}:{lineno}")
        case_id = item["id"]
        if case_id in seen:
            raise ValueError(f"{path}:{lineno}: duplicate case id {case_id!r}")
        seen.add(case_id)
        cases.append(item)
    if not cases:
        raise ValueError(f"{path}: no cases found")
    return cases


def _validate_case(item: Mapping[str, Any], where: str) -> None:
    case_id = item.get("id")
    if not isinstance(case_id, str) or not case_id.strip():
        raise ValueError(f"{where}: id must be a non-empty string")
    case_type = item.get("type")
    if not isinstance(case_type, str) or case_type not in CASE_TYPES:
        raise ValueError(f"{where}: invalid type {case_type!r}")
    for key in ("question", "judge"):
        value = item.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{where}: {key} must be a non-empty string")
    for key in ("answerPoints", "pitfalls"):
        value = item.get(key)
        if not isinstance(value, list) or not value or not all(
            isinstance(entry, str) and entry.strip() for entry in value
        ):
            raise ValueError(f"{where}: {key} must be a non-empty string list")
    evidence = item.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        raise ValueError(f"{where}: evidence must be a non-empty list")
    for anchor in evidence:
        if not isinstance(anchor, dict):
            raise ValueError(f"{where}: evidence item must be an object")
        seq = anchor.get("seq")
        chapter = anchor.get("chapter")
        if not _positive_int(seq) or not _positive_int(chapter):
            raise ValueError(f"{where}: evidence seq/chapter must be positive ints")
        if not isinstance(anchor.get("title"), str) or not anchor["title"].strip():
            raise ValueError(f"{where}: evidence title must be non-empty")
        ranges = anchor.get("lines")
        if not isinstance(ranges, list) or not ranges:
            raise ValueError(f"{where}: evidence lines must be non-empty")
        for pair in ranges:
            if (
                not isinstance(pair, list)
                or len(pair) != 2
                or not _positive_int(pair[0])
                or not _positive_int(pair[1])
                or pair[1] < pair[0]
            ):
                raise ValueError(f"{where}: invalid evidence line range {pair!r}")
        if "alternatives" in anchor:
            alternatives = anchor["alternatives"]
            if not isinstance(alternatives, list):
                raise ValueError(f"{where}: evidence alternatives must be a list")
            for alt in alternatives:
                if not isinstance(alt, dict):
                    raise ValueError(f"{where}: alternative must be an object")
                if not _positive_int(alt.get("seq")) or not _positive_int(
                    alt.get("chapter")
                ):
                    raise ValueError(f"{where}: alternative seq/chapter must be positive ints")
                if not isinstance(alt.get("title"), str) or not alt["title"].strip():
                    raise ValueError(f"{where}: alternative title must be non-empty")
                alt_lines = alt.get("lines")
                if not isinstance(alt_lines, list) or not alt_lines:
                    raise ValueError(f"{where}: alternative lines must be non-empty")
                replaces = alt.get("replaces")
                if not isinstance(replaces, list) or not replaces:
                    raise ValueError(f"{where}: alternative replaces must be non-empty")
                for pair in alt_lines + replaces:
                    if (
                        not isinstance(pair, list)
                        or len(pair) != 2
                        or not _positive_int(pair[0])
                        or not _positive_int(pair[1])
                        or pair[1] < pair[0]
                    ):
                        raise ValueError(f"{where}: invalid alternative range {pair!r}")
                    if pair in replaces and pair not in ranges:
                        raise ValueError(
                            f"{where}: alternative replaces range not in evidence: {pair!r}"
                        )
                if "note" in alt and not isinstance(alt["note"], str):
                    raise ValueError(f"{where}: alternative note must be a string")
        if "note" in anchor and not isinstance(anchor["note"], str):
            raise ValueError(f"{where}: evidence note must be a string")


def _positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def load_cases(path: str | Path) -> list[dict[str, Any]]:
    return _load_jsonl(Path(path))


class BookCorpus:
    def __init__(self, library: NovelLibrary, book_id: str) -> None:
        self.library = library
        self.book_id = book_id
        payload = library.chapters_payload(book_id)
        self.meta = payload["book"]
        self.chapters = {item["seq"]: item for item in payload["chapters"]}
        self._lines: dict[int, list[str]] = {}
        self._whole_text: str | None = None
        self._title_map: dict[int, int] = {}
        self._seq_map: dict[int, int] = {}
        for seq, chapter in self.chapters.items():
            self._seq_map[seq] = seq
            match = CHAPTER_TITLE_RE.search(chapter["title"])
            if match is not None:
                self._title_map.setdefault(int(match.group(1)), seq)

    def lines(self, seq: int) -> list[str]:
        if seq not in self._lines:
            payload = self.library.read(self.book_id, seq)
            self._lines[seq] = [item["text"] for item in payload["lines"]]
        return self._lines[seq]

    def resolve_chapter(self, chapter_no: int) -> tuple[int | None, str | None]:
        if chapter_no in self._title_map:
            return self._title_map[chapter_no], "title"
        if chapter_no in self._seq_map:
            return chapter_no, "seq"
        return None, None

    def chapter_number(self, seq: int) -> int:
        chapter = self.chapters.get(seq)
        if chapter is not None:
            match = CHAPTER_TITLE_RE.search(chapter["title"])
            if match is not None:
                return int(match.group(1))
        return seq

    def line_count(self, seq: int) -> int:
        return len(self.lines(seq))

    def whole_text_normalised(self) -> str:
        if self._whole_text is None:
            parts: list[str] = []
            for seq in sorted(self.chapters):
                parts.append(_normalise_text("\n".join(self.lines(seq))))
            self._whole_text = "".join(parts)
        return self._whole_text


def _normalise_text(text: str) -> str:
    cleaned = text.replace("**", "").replace("__", "").replace("`", "")
    return re.sub(r"\s+", "", cleaned)


def _best_line_match(tail: str) -> re.Match[str] | None:
    candidates = [
        match
        for pattern in (LATIN_LINE_RE, CN_LINE_RE, HANG_LINE_RE)
        if (match := pattern.search(tail)) is not None
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda match: match.start())


def parse_citations(answer: str) -> list[dict[str, Any]]:
    citations: list[dict[str, Any]] = []
    cite_spans: list[tuple[int, int]] = []
    for match in CITE_LINK_RE.finditer(answer):
        citations.append(_cite_citation(match, answer, (2, 3, 4)))
        cite_spans.append((match.start(), match.end()))
    for match in CITE_BARE_RE.finditer(answer):
        if any(
            match.start() < used_end and match.end() > used_start
            for used_start, used_end in cite_spans
        ):
            continue
        citations.append(_cite_citation(match, answer, (1, 2, 3)))
        cite_spans.append((match.start(), match.end()))

    masked_chars = list(answer)
    for start, end in cite_spans:
        masked_chars[start:end] = " " * (end - start)
    masked = "".join(masked_chars)

    markers = _collect_mention_markers(masked)
    for index, marker in enumerate(markers):
        next_start = (
            markers[index + 1]["start"] if index + 1 < len(markers) else len(masked)
        )
        segment_end = min(len(masked), marker["end"] + 80, next_start)
        segment = masked[marker["end"] : segment_end]
        newline = segment.find("\n")
        if newline >= 0:
            segment = segment[:newline]
        line_match = _best_line_match(segment)
        marker["lineMatch"] = line_match
        marker["lineStart"] = marker["end"] + line_match.start() if line_match else None
        marker["lineEnd"] = marker["end"] + line_match.end() if line_match else None

    consumed_line_spans: list[tuple[int, int]] = []
    for marker in markers:
        line_match = marker["lineMatch"]
        if line_match is None:
            continue
        start_line = int(line_match.group(1))
        end_line = int(line_match.group(2)) if line_match.group(2) else start_line
        if end_line < start_line:
            start_line, end_line = end_line, start_line
        consumed_line_spans.append((marker["lineStart"], marker["lineEnd"]))
        citations.append(
            {
                "chapter": marker["value"] if marker["kind"] == "chapter" else None,
                "seqHint": marker["value"] if marker["kind"] == "seq" else None,
                "startLine": start_line,
                "endLine": end_line,
                "raw": answer[marker["start"] : marker["lineEnd"]].strip(),
                "offset": marker["start"],
                "endOffset": marker["lineEnd"],
                "source": "explicit" if marker["kind"] == "chapter" else "explicit_seq",
            }
        )

    selected = _select_bare_line_matches(masked, consumed_line_spans, markers)

    for start, end, match in selected:
        context = _context_for_marker(markers, start)
        if context is None:
            continue
        start_line = int(match.group(1))
        end_line = int(match.group(2)) if match.group(2) else start_line
        if end_line < start_line:
            start_line, end_line = end_line, start_line
        citations.append(
            {
                "chapter": context["value"] if context["kind"] == "chapter" else None,
                "seqHint": context["value"] if context["kind"] == "seq" else None,
                "startLine": start_line,
                "endLine": end_line,
                "raw": answer[start:end].strip(),
                "offset": start,
                "endOffset": end,
                "source": "context",
            }
        )

    for marker in markers:
        if marker["kind"] != "chapter" or marker["lineMatch"] is not None:
            continue
        citations.append(
            {
                "chapter": marker["value"],
                "seqHint": None,
                "startLine": None,
                "endLine": None,
                "raw": answer[marker["start"] : marker["end"]].strip(),
                "offset": marker["start"],
                "endOffset": marker["end"],
                "source": "chapter_context",
            }
        )
    citations.sort(key=lambda item: (item["offset"], item["endOffset"]))
    return citations


def _collect_mention_markers(masked: str) -> list[dict[str, Any]]:
    markers: list[dict[str, Any]] = []
    for match in CHAPTER_MENTION_RE.finditer(masked):
        markers.append(
            {
                "start": match.start(),
                "end": match.end(),
                "kind": "chapter",
                "value": int(match.group(1)),
            }
        )
    for match in SEQ_MENTION_RE.finditer(masked):
        markers.append(
            {
                "start": match.start(),
                "end": match.end(),
                "kind": "seq",
                "value": int(match.group(1)),
            }
        )
    markers.sort(key=lambda item: (item["start"], item["end"]))
    return markers


def _context_for_marker(
    markers: list[dict[str, Any]], position: int
) -> dict[str, Any] | None:
    prior = [item for item in markers if item["start"] < position]
    chapter_only = [
        item
        for item in prior
        if item["kind"] == "chapter" and item["lineMatch"] is None
    ]
    if chapter_only:
        last = chapter_only[-1]
        return {"kind": last["kind"], "value": last["value"]}
    if prior:
        last = prior[-1]
        return {"kind": last["kind"], "value": last["value"]}
    return None


def _select_bare_line_matches(
    masked: str,
    consumed_line_spans: list[tuple[int, int]],
    markers: list[dict[str, Any]],
) -> list[tuple[int, int, re.Match[str]]]:
    bare: list[tuple[int, int, re.Match[str]]] = []
    for pattern in (BARE_HANG_LINE_RE, BARE_DI_LINE_RE, BARE_NUM_HANG_RE):
        for match in pattern.finditer(masked):
            bare.append((match.start(), match.end(), match))
    bare.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    marker_spans = [(item["start"], item["end"]) for item in markers]
    selected: list[tuple[int, int, re.Match[str]]] = []
    for start, end, match in bare:
        if any(
            start < used_end and end > used_start
            for used_start, used_end in consumed_line_spans
        ):
            continue
        if any(
            start < marker_end and end > marker_start
            for marker_start, marker_end in marker_spans
        ):
            continue
        if any(
            start < kept_end and end > kept_start
            for kept_start, kept_end in ((item[0], item[1]) for item in selected)
        ):
            continue
        selected.append((start, end, match))
    return selected


def _cite_citation(
    match: re.Match[str],
    answer: str,
    groups: tuple[int, int, int],
) -> dict[str, Any]:
    seq_group, start_group, end_group = groups
    start_line = int(match.group(start_group))
    end_raw = match.group(end_group)
    end_line = int(end_raw) if end_raw else start_line
    return {
        "chapter": None,
        "seqHint": int(match.group(seq_group)),
        "startLine": start_line,
        "endLine": end_line,
        "raw": match.group(0),
        "offset": match.start(),
        "endOffset": match.end(),
        "source": "cite",
    }


def verify_answer(
    answer: str,
    evidence: Sequence[Mapping[str, Any]],
    corpus: BookCorpus,
) -> dict[str, Any]:
    citations = parse_citations(answer)
    invalid_chapter, invalid_range = _resolve_citations(citations, corpus)
    required: list[dict[str, Any]] = []
    for evidence_index, anchor in enumerate(evidence):
        seq = anchor["seq"]
        for pair in anchor["lines"]:
            required.append(
                {
                    "seq": seq,
                    "chapter": anchor["chapter"],
                    "title": anchor["title"],
                    "start": pair[0],
                    "end": pair[1],
                    "hit": False,
                    "evidenceIndex": evidence_index,
                    "matchedBy": None,
                }
            )

    def _matches(citation: Mapping[str, Any], seq: int, start: int, end: int) -> bool:
        if citation.get("resolvedSeq") != seq:
            return False
        cited_start = citation.get("startLine")
        cited_end = citation.get("endLine")
        if cited_start is None or cited_end is None:
            return False
        return cited_start <= end and cited_end >= start

    for item in required:
        for citation in citations:
            if _matches(citation, item["seq"], item["start"], item["end"]):
                item["hit"] = True
                item["matchedBy"] = "primary"
                break
    for evidence_index, anchor in enumerate(evidence):
        for alt in anchor.get("alternatives") or ():
            alt_hit = all(
                any(_matches(citation, alt["seq"], pair[0], pair[1]) for citation in citations)
                for pair in alt["lines"]
            )
            if not alt_hit:
                continue
            replaced = {(pair[0], pair[1]) for pair in alt["replaces"]}
            for item in required:
                if (
                    item["evidenceIndex"] == evidence_index
                    and item["seq"] == anchor["seq"]
                    and (item["start"], item["end"]) in replaced
                    and not item["hit"]
                ):
                    item["hit"] = True
                    item["matchedBy"] = "equivalent"
    hit_count = sum(1 for item in required if item["hit"])

    quote_items = verify_quotes(answer, citations, corpus)
    linked = [item for item in quote_items if item["linked"]]
    source_linked = [item for item in linked if item["kind"] == "source"]
    source_verified = sum(1 for item in source_linked if item["status"] == "verified")
    source_partial = sum(1 for item in source_linked if item["status"] == "partial")
    source_not_found = sum(1 for item in source_linked if item["status"] == "not_found")
    quote_summary = {
        "linked": len(linked),
        "unlinked": len(quote_items) - len(linked),
        "verified": sum(1 for item in linked if item["status"] == "verified"),
        "partial": sum(1 for item in linked if item["status"] == "partial"),
        "notFound": sum(1 for item in linked if item["status"] == "not_found"),
        "sourceLinked": len(source_linked),
        "sourceVerified": source_verified,
        "sourcePartial": source_partial,
        "sourceNotFound": source_not_found,
        "sourceRate": _rate(
            source_verified, source_verified + source_partial + source_not_found
        ),
        "inlineLinked": len(linked) - len(source_linked),
        "items": quote_items,
    }
    citation_summary = {
        "total": len(citations),
        "withLines": sum(1 for item in citations if item["startLine"] is not None),
        "chapterOnly": sum(1 for item in citations if item["startLine"] is None),
        "invalidChapter": invalid_chapter,
        "invalidRange": invalid_range,
    }
    evidence_summary = {
        "totalRanges": len(required),
        "hitRanges": hit_count,
        "hitRate": _rate(hit_count, len(required)),
        "allHit": bool(required) and hit_count == len(required),
        "ranges": required,
    }
    return {
        "citations": citations,
        "citationSummary": citation_summary,
        "evidence": evidence_summary,
        "quotes": quote_summary,
    }



def _resolve_citations(
    citations: list[dict[str, Any]], corpus: BookCorpus
) -> tuple[int, int]:
    invalid_chapter = 0
    invalid_range = 0
    for citation in citations:
        seq_hint = citation.get("seqHint")
        if seq_hint is not None:
            if seq_hint in corpus.chapters:
                seq, resolved_by = seq_hint, "seq"
                if citation.get("chapter") is None:
                    citation["chapter"] = corpus.chapter_number(seq)
            else:
                seq, resolved_by = None, None
        else:
            seq, resolved_by = corpus.resolve_chapter(citation["chapter"])
        citation["resolvedSeq"] = seq
        citation["resolvedBy"] = resolved_by
        citation["rangeValid"] = False
        if seq is None:
            invalid_chapter += 1
            continue
        if citation["startLine"] is None:
            continue
        start = citation["startLine"]
        end = citation["endLine"]
        if 1 <= start <= end <= corpus.line_count(seq):
            citation["rangeValid"] = True
        else:
            invalid_range += 1
    return invalid_chapter, invalid_range


def verify_quotes(
    answer: str,
    citations: Sequence[Mapping[str, Any]],
    corpus: BookCorpus,
) -> list[dict[str, Any]]:
    haystack = corpus.whole_text_normalised()
    spans = [
        (int(item["offset"]), int(item["endOffset"])) for item in citations
    ]
    results: list[dict[str, Any]] = []
    for match in QUOTE_RE.finditer(answer):
        text = next(group for group in match.groups() if group is not None)
        quote_start, quote_end = match.start(), match.end()
        linked = any(
            _span_gap(quote_start, quote_end, start, end) <= QUOTE_LINK_DISTANCE
            for start, end in spans
        )
        results.append(
            {
                "text": text.strip(),
                "linked": linked,
                "kind": _quote_kind(answer, quote_start, quote_end),
                "status": _quote_status(text, haystack) if linked else "unlinked",
                "offset": quote_start,
            }
        )
    return results


def _quote_kind(answer: str, start: int, end: int) -> str:
    pre = answer[max(0, start - 24) : start]
    pre = re.sub(r"[\s*_`]+$", "", pre)
    post = answer[end : end + 28]
    post = re.sub(r"^[\s*_`]+", "", post)
    if (
        (
            re.search(r"\[[\s*_`]*$", answer[max(0, start - 4) : start])
            and CITE_LINK_TAIL_RE.search(answer[end : end + 40])
        )
        or QUOTE_SOURCE_BEFORE_RE.search(pre)
        or QUOTE_CITATION_PAREN_BEFORE_RE.search(pre)
        or QUOTE_CITATION_TAIL_BEFORE_RE.search(pre)
        or QUOTE_CITATION_AFTER_RE.search(post)
    ):
        return "source"
    return "inline"


def _span_gap(
    a_start: int, a_end: int, b_start: int, b_end: int
) -> int:
    if a_end < b_start:
        return b_start - a_end
    if b_end < a_start:
        return a_start - b_end
    return 0


def _quote_status(quote: str, haystack: str) -> str:
    normalised = _normalise_text(quote)
    if len(normalised) < 2:
        return "not_found"
    parts = [part for part in re.split(r"……|\.{3,}|…", normalised) if len(part) >= 2]
    if len(parts) >= 2:
        hits = [part in haystack for part in parts]
        if all(hits):
            return "verified"
        if any(hits):
            return "partial"
        return "not_found"
    return "verified" if normalised in haystack else "not_found"


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 4)


def _assistant_texts(view: Mapping[str, Any]) -> list[str]:
    texts: list[str] = []
    for message in view.get("messages", []):
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        content = message.get("content")
        if isinstance(content, str):
            text = content.strip()
        elif isinstance(content, list):
            text = "\n".join(
                str(block.get("text", ""))
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            ).strip()
        else:
            text = ""
        if text:
            texts.append(text)
    return texts


def _tool_calls(view: Mapping[str, Any]) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    for item in view.get("presentations", []):
        if not isinstance(item, dict):
            continue
        result_text = item.get("resultText")
        calls.append(
            {
                "callId": item.get("callId"),
                "name": item.get("name"),
                "arguments": item.get("arguments"),
                "status": item.get("status"),
                "isError": item.get("isError"),
                "resultChars": len(result_text) if isinstance(result_text, str) else 0,
            }
        )
    return calls


def _subagents_payload(view: Mapping[str, Any]) -> Mapping[str, Any]:
    payload = view.get("subagents")
    return payload if isinstance(payload, Mapping) else {}


def _has_subagents(view: Mapping[str, Any]) -> bool:
    children = _subagents_payload(view).get("subagents")
    return isinstance(children, list) and bool(children)


def _active_subagent_count(view: Mapping[str, Any]) -> int:
    payload = _subagents_payload(view)
    capacity = payload.get("capacity")
    if isinstance(capacity, Mapping):
        active = capacity.get("forSession")
        if isinstance(active, int) and not isinstance(active, bool) and active > 0:
            return active
    children = payload.get("subagents")
    if not isinstance(children, list):
        return 0
    count = 0
    for item in children:
        if isinstance(item, Mapping) and item.get("status") in {
            "running",
            "pending",
            "queued",
        }:
            count += 1
    return count


def _retry_active(view: Mapping[str, Any]) -> bool:
    retry_state = view.get("retryState")
    return isinstance(retry_state, Mapping) and bool(retry_state.get("active"))


def _last_turn_error(view: Mapping[str, Any]) -> Mapping[str, Any] | None:
    error = view.get("lastTurnError")
    return error if isinstance(error, Mapping) else None


def _turn_error_text(error: Mapping[str, Any]) -> str:
    code = str(error.get("code") or "UNKNOWN")
    message = str(error.get("message") or "").strip()
    return f"{code}: {message}" if message else code


def _turn_finished(view: Mapping[str, Any], before_event_count: int) -> bool:
    if (
        view.get("status") != "idle"
        or view.get("busy")
        or _active_subagent_count(view) != 0
        or int(view.get("eventCount", 0)) <= before_event_count
        or _retry_active(view)
    ):
        return False
    return bool(_assistant_texts(view)) or _last_turn_error(view) is not None


def wait_for_turn(
    runtime: LocalRuntime,
    session_id: str,
    *,
    before_event_count: int,
    timeout_s: float,
    poll_s: float = 0.2,
    quiet_s: float | None = None,
) -> tuple[dict[str, Any], bool]:
    deadline = time.monotonic() + timeout_s
    candidate_since: float | None = None
    candidate_event_count: int | None = None
    while time.monotonic() < deadline:
        view = runtime.get_session(session_id)
        if _turn_finished(view, before_event_count):
            now = time.monotonic()
            event_count = int(view.get("eventCount", 0))
            if candidate_since is None or candidate_event_count != event_count:
                candidate_since = now
                candidate_event_count = event_count
            effective_quiet = (
                quiet_s
                if quiet_s is not None
                else (
                    RESEARCH_SUBAGENT_QUIET_S
                    if _has_subagents(view)
                    else TURN_SETTLE_QUIET_S
                )
            )
            if now - candidate_since >= effective_quiet:
                confirmed = runtime.get_session(session_id)
                if (
                    _turn_finished(confirmed, before_event_count)
                    and int(confirmed.get("eventCount", 0)) == event_count
                ):
                    return confirmed, False
                candidate_since = None
                candidate_event_count = None
        else:
            candidate_since = None
            candidate_event_count = None
        time.sleep(poll_s)
    return runtime.get_session(session_id), True


def run_case(
    runtime: LocalRuntime,
    corpus: BookCorpus,
    case: Mapping[str, Any],
    *,
    book_id: str,
    timeout_s: float,
    poll_s: float = 0.2,
) -> dict[str, Any]:
    started = time.monotonic()
    session_id: str | None = None
    error: str | None = None
    timed_out = False
    view: dict[str, Any] = {}
    try:
        created = runtime.create_session(
            title=f"eval {case['id']}",
            metadata={"bookId": book_id},
        )
        session_id = created["id"]
        before_event_count = int(created.get("eventCount", 0))
        runtime.submit(session_id, case["question"])
        view, timed_out = wait_for_turn(
            runtime,
            session_id,
            before_event_count=before_event_count,
            timeout_s=timeout_s,
            poll_s=poll_s,
        )
        if timed_out:
            runtime.cancel(session_id)
            error = f"timeout after {timeout_s:g}s"
        else:
            turn_error = _last_turn_error(view)
            if turn_error is not None:
                error = _turn_error_text(turn_error)
    except Exception as exc:  # noqa: BLE001 - record per-case failure, keep run going
        error = f"{type(exc).__name__}: {exc}"
    elapsed = round(time.monotonic() - started, 3)
    assistant_texts = _assistant_texts(view)
    full_text = "\n\n".join(assistant_texts)
    final_answer = assistant_texts[-1] if assistant_texts else ""
    verification = verify_answer(full_text, case["evidence"], corpus)
    status = (
        "ok" if error is None and not timed_out else ("timeout" if timed_out else "error")
    )
    return {
        "id": case["id"],
        "type": case["type"],
        "difficulty": case.get("difficulty"),
        "question": case["question"],
        "answerPoints": list(case["answerPoints"]),
        "pitfalls": list(case["pitfalls"]),
        "judge": case["judge"],
        "status": status,
        "error": error,
        "sessionId": session_id,
        "elapsedSeconds": elapsed,
        "finalAnswer": final_answer,
        "assistantTexts": assistant_texts,
        "verification": verification,
        "toolCalls": _tool_calls(view),
        "usage": view.get("usage") or {},
        "eventCount": view.get("eventCount"),
    }


def execute_cases(
    runtime: LocalRuntime,
    corpus: BookCorpus,
    cases: Sequence[Mapping[str, Any]],
    *,
    book_id: str,
    timeout_s: float,
    on_case: Callable[[dict[str, Any]], None] | None = None,
    poll_s: float = 0.2,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for case in cases:
        result = run_case(
            runtime,
            corpus,
            case,
            book_id=book_id,
            timeout_s=timeout_s,
            poll_s=poll_s,
        )
        results.append(result)
        if on_case is not None:
            on_case(result)
    return results


def summarise(results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    ok = [item for item in results if item["status"] == "ok"]
    total_ranges = sum(item["verification"]["evidence"]["totalRanges"] for item in results)
    hit_ranges = sum(item["verification"]["evidence"]["hitRanges"] for item in results)
    all_anchor_cases = sum(
        1 for item in results if item["verification"]["evidence"]["allHit"]
    )
    citations_total = sum(
        item["verification"]["citationSummary"]["total"] for item in results
    )
    citations_with_lines = sum(
        item["verification"]["citationSummary"]["withLines"] for item in results
    )
    citations_chapter_only = sum(
        item["verification"]["citationSummary"]["chapterOnly"] for item in results
    )
    citations_invalid_chapter = sum(
        item["verification"]["citationSummary"]["invalidChapter"] for item in results
    )
    citations_invalid_range = sum(
        item["verification"]["citationSummary"]["invalidRange"] for item in results
    )
    quote_verified = sum(
        item["verification"]["quotes"]["verified"] for item in results
    )
    quote_partial = sum(item["verification"]["quotes"]["partial"] for item in results)
    quote_not_found = sum(
        item["verification"]["quotes"]["notFound"] for item in results
    )
    quote_linked = sum(item["verification"]["quotes"]["linked"] for item in results)
    quote_unlinked = sum(
        item["verification"]["quotes"]["unlinked"] for item in results
    )
    quote_source_linked = sum(
        item["verification"]["quotes"].get("sourceLinked", 0) for item in results
    )
    quote_source_verified = sum(
        item["verification"]["quotes"].get("sourceVerified", 0) for item in results
    )
    quote_source_partial = sum(
        item["verification"]["quotes"].get("sourcePartial", 0) for item in results
    )
    quote_source_not_found = sum(
        item["verification"]["quotes"].get("sourceNotFound", 0) for item in results
    )
    quote_inline_linked = sum(
        item["verification"]["quotes"].get("inlineLinked", 0) for item in results
    )

    usage_totals: Counter[str] = Counter()
    for item in results:
        usage = item.get("usage") or {}
        for key, value in usage.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                usage_totals[key] += value
    tool_counts: Counter[str] = Counter()
    for item in results:
        for call in item.get("toolCalls") or []:
            tool_counts[str(call.get("name") or "unknown")] += 1
    elapsed = [float(item["elapsedSeconds"]) for item in results]
    error_ids = [item["id"] for item in results if item["status"] != "ok"]
    return {
        "total": len(results),
        "completed": len(ok),
        "failed": len(results) - len(ok),
        "failedIds": error_ids,
        "evidence": {
            "totalRanges": total_ranges,
            "hitRanges": hit_ranges,
            "hitRate": _rate(hit_ranges, total_ranges),
            "casesAllAnchorsHit": all_anchor_cases,
            "casesAllAnchorsHitRate": _rate(all_anchor_cases, len(results)),
        },
        "citations": {
            "total": citations_total,
            "withLines": citations_with_lines,
            "chapterOnly": citations_chapter_only,
            "invalidChapter": citations_invalid_chapter,
            "invalidRange": citations_invalid_range,
            "averagePerCase": round(citations_total / len(results), 2)
            if results
            else 0.0,
        },
        "quotes": {
            "linked": quote_linked,
            "unlinked": quote_unlinked,
            "verified": quote_verified,
            "partial": quote_partial,
            "notFound": quote_not_found,
            "verifiedRate": _rate(
                quote_verified, quote_verified + quote_partial + quote_not_found
            ),
            "sourceLinked": quote_source_linked,
            "sourceVerified": quote_source_verified,
            "sourcePartial": quote_source_partial,
            "sourceNotFound": quote_source_not_found,
            "sourceRate": _rate(
                quote_source_verified,
                quote_source_verified + quote_source_partial + quote_source_not_found,
            ),
            "inlineLinked": quote_inline_linked,
        },
        "tools": {
            "totalCalls": sum(tool_counts.values()),
            "byName": dict(sorted(tool_counts.items())),
            "casesWithCalls": sum(
                1 for item in results if item.get("toolCalls")
            ),
        },
        "usage": dict(sorted(usage_totals.items())),
        "elapsedSeconds": {
            "total": round(sum(elapsed), 3),
            "average": round(sum(elapsed) / len(elapsed), 3) if elapsed else 0.0,
            "max": round(max(elapsed), 3) if elapsed else 0.0,
        },
    }


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z"
    )


def _run_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def prepare_run_dir(
    source_data_dir: str | Path,
    book_id: str,
    run_dir: str | Path,
) -> dict[str, Any]:
    validate_book_id(book_id)
    source_root = Path(source_data_dir)
    run_root = Path(run_dir)
    run_data = run_root / "data"
    target_book = run_data / "novel" / "library" / book_id
    if target_book.exists():
        raise FileExistsError(f"run directory already contains book: {target_book}")
    meta = NovelLibrary(source_root).validate_book(book_id)
    source_book = source_root / "novel" / "library" / book_id
    target_book.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source_book, target_book)
    source_rules = source_root / "novel" / "rules.json"
    if source_rules.exists():
        shutil.copy2(source_rules, run_data / "novel" / "rules.json")
    return meta


def build_eval_runtime(
    settings: LocalSettings,
    book_id: str,
    run_dir: str | Path,
) -> tuple[LocalRuntime, BookCorpus, dict[str, Any], LocalSettings]:
    run_data = (Path(run_dir) / "data").resolve()
    run_settings = dataclasses.replace(settings, data_dir=run_data)
    feature = build_novel_feature(run_settings)
    runtime = LocalRuntime(
        run_settings,
        domains=feature.domains,
        session_policy=feature.session_policy,
    )
    library = NovelLibrary(run_settings.data_dir)
    corpus = BookCorpus(library, book_id)
    meta = dict(corpus.meta)
    return runtime, corpus, meta, run_settings


def resolve_configured_endpoint(
    settings: LocalSettings,
    route: str,
) -> ModelEndpoint:
    spec = route.strip()
    if not spec:
        raise ValueError("route must not be empty")
    matches: list[ModelEndpoint] = []
    for endpoint in settings.configured_endpoints():
        candidates = {
            f"{endpoint.provider}/{endpoint.model}",
            f"{endpoint.provider}/{endpoint.model}/{endpoint.protocol}",
        }
        if spec in candidates:
            matches.append(endpoint)
    if not matches:
        raise ValueError(f"route is not configured: {spec}")
    if len(matches) > 1:
        raise ValueError(
            f"route {spec!r} matches multiple protocols; use provider/model/protocol"
        )
    return matches[0]


def active_route_details(
    runtime: LocalRuntime,
    settings: LocalSettings,
) -> tuple[ModelEndpoint, ModelEndpoint | None]:
    active = runtime.active_endpoint
    fallback = next(
        (
            endpoint
            for endpoint in settings.configured_endpoints()
            if (endpoint.provider, endpoint.model, endpoint.protocol)
            != (active.provider, active.model, active.protocol)
        ),
        None,
    )
    return active, fallback


def _format_report(
    run_id: str,
    book: Mapping[str, Any],
    *,
    provider: str,
    model: str,
    fallback_provider: str | None,
    fallback_model: str | None,
    summary: Mapping[str, Any],
    results: Sequence[Mapping[str, Any]],
) -> str:
    route = f"{provider}/{model}"
    if fallback_provider or fallback_model:
        route += f"（备用 {fallback_provider}/{fallback_model}）"
    lines = [
        f"# 小说侧评测报告 `{run_id}`",
        "",
        f"- 书：《{book.get('title') or book.get('id')}》（`{book.get('id')}`，" 
        f"{book.get('chapterCount')} 节 / {book.get('charCount')} 字）",
        f"- 模型：`{route}`；核验器 v{VERIFIER_VERSION}",
        "- 指标口径见 `docs/novel.md` 评测一节；本报告为本地原始产物，未入库。",
        "",
        "## 汇总",
        "",
        "| 指标 | 值 |",
        "|---|---|",
        f"| 完成 | {summary['completed']}/{summary['total']}（失败：{summary['failed']}） |",
        f"| 标准证据行段命中 | {summary['evidence']['hitRanges']}/{summary['evidence']['totalRanges']}（{summary['evidence']['hitRate']}） |",
        f"| 全锚点命中题数 | {summary['evidence']['casesAllAnchorsHit']}/{summary['total']} |",
        f"| 引用解析总数 | {summary['citations']['total']}（含行号 {summary['citations']['withLines']}，仅章 {summary['citations']['chapterOnly']}，非法章 {summary['citations']['invalidChapter']}，非法行段 {summary['citations']['invalidRange']}） |",
        f"| 关联引文核验 | 链接 {summary['quotes']['linked']}：verified {summary['quotes']['verified']} / partial {summary['quotes']['partial']} / notFound {summary['quotes']['notFound']}（unlinked {summary['quotes']['unlinked']}） |",
        f"| 原文引文（明确出处/紧跟引用） | 链接 {summary['quotes']['sourceLinked']}：verified {summary['quotes']['sourceVerified']} / partial {summary['quotes']['sourcePartial']} / notFound {summary['quotes']['sourceNotFound']}（verified {summary['quotes']['sourceRate']}；术语/泛引号 {summary['quotes']['inlineLinked']}） |",
        f"| 工具调用 | {summary['tools']['totalCalls']}（有调用题数 {summary['tools']['casesWithCalls']}）：{summary['tools']['byName']} |",
        f"| 耗时 | 总 {summary['elapsedSeconds']['total']}s，均 {summary['elapsedSeconds']['average']}s，最大 {summary['elapsedSeconds']['max']}s |",
        f"| 用量 | {summary['usage']} |",
        "",
        "## 逐题",
        "",
    ]
    for item in results:
        verification = item["verification"]
        evidence = verification["evidence"]
        citation = verification["citationSummary"]
        quotes = verification["quotes"]
        lines.extend(
            [
                f"### {item['id']}【{item['type']}】{item['status']}"
                f"（{item['elapsedSeconds']}s）",
                "",
                f"- 问题：{item['question']}",
                f"- 证据锚点：{evidence['hitRanges']}/{evidence['totalRanges']}"
                f"（allHit={evidence['allHit']}）；引用：{citation}",
                f"- 引文：linked={quotes['linked']} ok={quotes['verified']}"
                f" partial={quotes['partial']} notFound={quotes['notFound']}"
                f" unlinked={quotes['unlinked']}；原文引文"
                f"={quotes['sourceVerified']}/{quotes['sourceLinked']}"
                f"（术语/泛引号 {quotes['inlineLinked']}）",
                f"- 工具：{[(c.get('name'), c.get('status')) for c in item['toolCalls']]}",
                f"- 用量：{item.get('usage')}；错误：{item.get('error')}",
                "",
            ]
        )
        answer = item.get("finalAnswer") or "（无最终回答）"
        lines.extend(["<details><summary>最终回答</summary>", "", answer, "", "</details>", ""])
    return "\n".join(lines) + "\n"


def _write_outputs(
    run_dir: Path,
    *,
    run_id: str,
    book: Mapping[str, Any],
    provider: str,
    model: str,
    fallback_provider: str | None,
    fallback_model: str | None,
    results: Sequence[Mapping[str, Any]],
    summary: Mapping[str, Any],
) -> tuple[Path, Path]:
    report = {
        "schemaVersion": 1,
        "verifierVersion": VERIFIER_VERSION,
        "generatedAt": _utc_now(),
        "runId": run_id,
        "book": {
            "id": book.get("id"),
            "title": book.get("title"),
            "author": book.get("author"),
            "chapterCount": book.get("chapterCount"),
            "charCount": book.get("charCount"),
        },
        "config": {
            "provider": provider,
            "model": model,
            "fallbackProvider": fallback_provider,
            "fallbackModel": fallback_model,
        },
        "summary": dict(summary),
        "cases": list(results),
    }
    results_path = run_dir / "results.json"
    report_path = run_dir / "report.md"
    results_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    report_path.write_text(
        _format_report(
            run_id,
            book,
            provider=provider,
            model=model,
            fallback_provider=fallback_provider,
            fallback_model=fallback_model,
            summary=summary,
            results=results,
        ),
        encoding="utf-8",
    )
    return results_path, report_path


def rescore_run(
    run_dir: str | Path,
    cases: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    root = Path(run_dir)
    report = json.loads((root / "results.json").read_text(encoding="utf-8"))
    book = report["book"]
    config = report["config"]
    corpus = BookCorpus(NovelLibrary(root / "data"), book["id"])
    case_map = {str(case["id"]): case for case in cases}
    rescored: list[dict[str, Any]] = []
    for raw in report.get("cases", []):
        item = dict(raw)
        case = case_map.get(str(item.get("id")))
        if case is None:
            raise ValueError(f"case {item.get('id')!r} missing from question bank")
        text = "\n\n".join(item.get("assistantTexts") or [])
        item["verification"] = verify_answer(text, case["evidence"], corpus)
        rescored.append(item)
    summary = summarise(rescored)
    report["verifierVersion"] = VERIFIER_VERSION
    report["rescoredAt"] = _utc_now()
    report["summary"] = summary
    report["cases"] = rescored
    results_path = root / "results.json"
    report_path = root / "report.md"
    results_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    report_path.write_text(
        _format_report(
            str(report.get("runId") or root.name),
            book,
            provider=config.get("provider") or "",
            model=config.get("model") or "",
            fallback_provider=config.get("fallbackProvider"),
            fallback_model=config.get("fallbackModel"),
            summary=summary,
            results=rescored,
        ),
        encoding="utf-8",
    )
    return {
        "runDir": str(root),
        "results": str(results_path),
        "report": str(report_path),
        "summary": summary,
    }


def _select_cases(
    cases: Sequence[Mapping[str, Any]],
    *,
    ids: str | None,
    limit: int | None,
) -> list[Mapping[str, Any]]:
    selected = list(cases)
    if ids:
        wanted = {item.strip() for item in ids.split(",") if item.strip()}
        selected = [case for case in selected if case["id"] in wanted]
        missing = wanted - {case["id"] for case in selected}
        if missing:
            raise ValueError(f"unknown case ids: {sorted(missing)}")
    if limit is not None:
        if limit <= 0:
            raise ValueError("--limit must be positive")
        selected = selected[:limit]
    return selected


def _print_progress(result: Mapping[str, Any]) -> None:
    verification = result["verification"]
    evidence = verification["evidence"]
    citation = verification["citationSummary"]
    names = [str(call.get("name")) for call in result["toolCalls"]]
    print(
        f"[{result['id']}] {result['status']} {result['elapsedSeconds']}s "
        f"tools={names} citations={citation['total']} "
        f"anchors={evidence['hitRanges']}/{evidence['totalRanges']} "
        f"quotes={verification['quotes']['verified']}/"
        f"{verification['quotes']['linked']}",
        flush=True,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
    prog="python -m bookfriend.novel_app.eval",
    description="Run the local novel-side evaluation closed loop.",
    )
    parser.add_argument("--cases", required=True, help="JSONL question bank path")
    parser.add_argument("--book-id", default=None)
    parser.add_argument(
    "--rescore-run",
    default=None,
    help="re-verify an existing run using the question bank (no model calls)",
    )
    parser.add_argument("--data-dir", default=None, help="source data dir (default from env)")
    parser.add_argument(
    "--route",
    default=None,
    help="configured model route to use: provider/model[/protocol]",
    )
    parser.add_argument("--timeout", type=float, default=240.0, help="per-case timeout seconds")
    parser.add_argument("--run-dir", default=None)
    parser.add_argument("--ids", default=None, help="comma-separated case ids")
    parser.add_argument("--limit", type=int, default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        cases = load_cases(args.cases)
        selected = _select_cases(cases, ids=args.ids, limit=args.limit)
    except (OSError, ValueError) as exc:
        print(f"case error: {exc}", file=sys.stderr)
        return 2
    if args.timeout <= 0:
        print("--timeout must be positive", file=sys.stderr)
        return 2
    if args.rescore_run:
        try:
            output = rescore_run(args.rescore_run, cases)
        except (NovelError, OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
            print(f"rescore error: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    if not args.book_id:
        print("--book-id is required unless --rescore-run is used", file=sys.stderr)
        return 2

    try:
        settings = LocalSettings.from_env()
    except ValueError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    source_data_dir = Path(args.data_dir) if args.data_dir else settings.data_dir
    if source_data_dir != settings.data_dir:
        settings = dataclasses.replace(settings, data_dir=source_data_dir)
    selected_endpoint: ModelEndpoint | None = None
    if args.route is not None:
        try:
            selected_endpoint = resolve_configured_endpoint(settings, args.route)
        except ValueError as exc:
            print(f"route error: {exc}", file=sys.stderr)
            return 2

    run_id = _run_id()
    run_dir = (
        Path(args.run_dir)
        if args.run_dir
        else source_data_dir / "novel" / "eval" / "runs" / run_id
    )
    if run_dir.exists():
        print(f"run dir already exists: {run_dir}", file=sys.stderr)
        return 2
    try:
        prepare_run_dir(source_data_dir, args.book_id, run_dir)
        runtime, corpus, meta, run_settings = build_eval_runtime(
            settings, args.book_id, run_dir
        )
    except (NovelError, OSError, ValueError) as exc:
        print(f"setup error: {exc}", file=sys.stderr)
        return 2
    try:
        if not runtime.model_configured:
            print(
                "model not configured: set HARNESS_API_KEY/HARNESS_BASE_URL "
                "or DEEPSEEK_API_KEY in .env/environment",
                file=sys.stderr,
            )
            return 2
        if selected_endpoint is not None:
            runtime.select_model(
                selected_endpoint.provider,
                selected_endpoint.model,
                selected_endpoint.protocol,
            )
        active, fallback_route = active_route_details(runtime, run_settings)
        print(
            f"run {run_id}: {len(selected)} case(s) -> {run_dir} "
            f"route={active.provider}/{active.model}",
            flush=True,
        )
        results = execute_cases(
            runtime,
            corpus,
            selected,
            book_id=args.book_id,
            timeout_s=args.timeout,
            on_case=_print_progress,
        )
        summary = summarise(results)
        results_path, report_path = _write_outputs(
            run_dir,
            run_id=run_id,
            book=meta,
            provider=active.provider,
            model=active.model,
            fallback_provider=fallback_route.provider if fallback_route else None,
            fallback_model=fallback_route.model if fallback_route else None,
            results=results,
            summary=summary,
        )
        print(
            json.dumps(
                {
                    "runDir": str(run_dir),
                    "results": str(results_path),
                    "report": str(report_path),
                    "summary": summary,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if summary["failed"] == 0 else 1
    finally:
        runtime.close()


if __name__ == "__main__":
    raise SystemExit(main())
