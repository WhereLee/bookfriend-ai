from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .safe_regex import SafeRegexError, compile_safe, looks_like_regex


@dataclass(frozen=True)
class Section:
    seq: int | None
    kind: str
    title: str
    file: str
    chars: int


class Book:

    def __init__(
        self,
        data_root: Path,
        name: str | None = None,
        *,
        title: str | None = None,
    ):
        if name is None:
            candidates = [
                path
                for path in data_root.iterdir()
                if (path / "raw" / "manifest.json").is_file()
            ]
            if len(candidates) != 1:
                raise ValueError(
                    "必须显式指定书名；当前数据目录下有 "
                    f"{len(candidates)} 本书"
                )
            name = candidates[0].name
        self.data_root = data_root
        self.name = name
        self.root = data_root / name
        self.raw = self.root / "raw"
        manifest_path = self.raw / "manifest.json"
        if not manifest_path.is_file():
            raise FileNotFoundError(f"找不到 manifest：{manifest_path}")
        self.manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.title = (
            title
            or str(self.manifest.get("book") or name)
        )
        self.sections = [
            Section(
                seq=item.get("seq"),
                kind=str(item.get("kind", "")),
                title=str(item.get("title", "")),
                file=str(item.get("file", "")),
                chars=int(item.get("chars", 0)),
            )
            for item in self.manifest.get("sections", [])
            if item.get("file")
        ]
        self._line_cache: dict[str, list[str]] = {}
        self._full_text: str | None = None

    def chapters(self) -> list[Section]:
        return [s for s in self.sections if s.kind == "chapter"]

    def section(self, seq: int) -> Section:
        for section in self.sections:
            if section.seq == seq:
                return section
        raise KeyError(f"没有第 {seq} 章")

    def lines(self, section: Section) -> list[str]:
        if section.file not in self._line_cache:
            path = self.raw / section.file
            if not path.is_file():
                raise FileNotFoundError(f"找不到章节文件：{path}")
            self._line_cache[section.file] = path.read_text(
                encoding="utf-8"
            ).splitlines()
        return self._line_cache[section.file]

    def full_text(self) -> str:
        if self._full_text is None:
            self._full_text = "\n".join(
                line
                for section in self.chapters()
                for line in self.lines(section)
            )
        return self._full_text

    def describe(
        self,
        *,
        start: int = 1,
        limit: int | None = None,
    ) -> dict:
        chapters = self.chapters()
        total = len(chapters)
        start = max(1, int(start))
        if limit is None:
            selected = chapters[start - 1 :]
        else:
            limit = max(1, int(limit))
            selected = chapters[start - 1 : start - 1 + limit]
        return {
            "book": self.title,
            "chapters": [
                {"seq": s.seq, "title": s.title, "chars": s.chars}
                for s in selected
            ],
            "total_chapters": total,
            "start": start,
            "returned": len(selected),
            "truncated": start - 1 + len(selected) < total,
        }

    def search(
        self,
        pattern: str,
        max_hits: int = 60,
        chapter: int | None = None,
    ) -> dict:
        is_regex = looks_like_regex(pattern)
        terms = [
            term
            for term in re.split(r"\s+", pattern.strip())
            if term
        ] or [pattern.strip()]
        sections = (
            [self.section(chapter)]
            if chapter is not None
            else self.chapters()
        )
        candidates: list[tuple[float, int, int, str, int]] = []
        total = 0

        if is_regex:
            try:
                rx = compile_safe(pattern)
            except SafeRegexError as exc:
                return {"error": f"正则错误：{exc}"}
            for section in sections:
                for line_no, line in enumerate(self.lines(section), 1):
                    match = rx.search(line)
                    if not match:
                        continue
                    total += 1
                    left = max(0, match.start - 40)
                    right = min(len(line), match.end + 120)
                    candidates.append(
                        (
                            1.0,
                            int(section.seq or 0),
                            line_no,
                            line[left:right],
                            match.start,
                        )
                    )
        else:
            for section in sections:
                for line_no, line in enumerate(self.lines(section), 1):
                    present = [term for term in terms if term in line]
                    if not present:
                        continue
                    total += 1
                    score = 0.0
                    if pattern in line:
                        score += 10.0
                    for term in present:
                        score += 2.0 + min(line.count(term), 5) * 0.5
                    anchor = line.find(pattern)
                    if anchor < 0:
                        anchor = line.find(present[0])
                    if len(line) <= 240:
                        text = line
                    else:
                        left = max(0, anchor - 80)
                        right = min(len(line), anchor + 200)
                        text = line[left:right]
                    candidates.append(
                        (
                            score,
                            int(section.seq or 0),
                            line_no,
                            text,
                            anchor,
                        )
                    )

        candidates.sort(key=lambda item: (-item[0], item[1], item[2]))
        hits = [
            {
                "chapter": seq,
                "title": self.section(seq).title,
                "line": line_no,
                "read_hint": {
                    "chapter": seq,
                    "line": line_no,
                    "start": max(1, line_no - 20),
                    "end": line_no + 40,
                },
                "text": text,
            }
            for _, seq, line_no, text, _ in candidates[:max_hits]
        ]
        return {
            "pattern": pattern,
            "total": total,
            "hits": hits,
            "truncated": total > len(hits),
            "order": "document" if is_regex else "relevance",
        }

    def search_chapter(
        self,
        seq: int,
        pattern: str,
        max_hits: int = 50,
    ) -> dict:
        section = self.section(seq)
        try:
            rx = compile_safe(pattern)
        except SafeRegexError as exc:
            return {"error": f"正则错误：{exc}"}
        hits: list[dict] = []
        total = 0
        for line_no, line in enumerate(self.lines(section), 1):
            match = rx.search(line)
            if not match:
                continue
            total += 1
            if len(hits) >= max_hits:
                continue
            left = max(0, match.start - 40)
            right = min(len(line), match.end + 120)
            hits.append(
                {
                    "chapter": seq,
                    "title": section.title,
                    "line": line_no,
                    "read_hint": {
                        "chapter": seq,
                        "line": line_no,
                        "start": max(1, line_no - 20),
                        "end": line_no + 40,
                    },
                    "text": line[left:right],
                }
            )
        return {
            "pattern": pattern,
            "chapter": seq,
            "title": section.title,
            "total": total,
            "hits": hits,
            "truncated": total > len(hits),
        }

    def stats(self, pattern: str) -> dict:
        literal = not looks_like_regex(pattern)
        rx = None
        if not literal:
            try:
                rx = compile_safe(pattern)
            except SafeRegexError as exc:
                return {"error": f"正则错误：{exc}"}
        rows: list[dict] = []
        total = 0
        for section in self.chapters():
            if literal:
                count = sum(
                    1 for line in self.lines(section) if pattern in line
                )
            else:
                count = sum(
                    1 for line in self.lines(section) if rx.search(line)
                )
            if count:
                rows.append(
                    {"chapter": section.seq, "title": section.title, "hits": count}
                )
                total += count
        return {"pattern": pattern, "total": total, "by_chapter": rows}

    def read(
        self,
        seq: int,
        start: int = 1,
        end: int | None = None,
        max_lines: int = 1000,
        max_chars: int = 200000,
    ) -> dict:
        section = self.section(seq)
        lines = self.lines(section)
        total_lines = len(lines)
        start = max(1, int(start))
        if start > total_lines:
            return {
                "error": f"第 {seq} 章只有 {total_lines} 行，start={start} 超出范围"
            }
        requested_end = None if end is None else int(end)
        if end is None:
            end = start + max_lines - 1
        end = max(start, min(int(end), total_lines, start + max_lines - 1))
        selected: list[str] = []
        chars = 0
        stopped_by_chars = False
        for line_no in range(start, end + 1):
            text = f"{line_no:5d}\t{lines[line_no - 1]}"
            if chars + len(text) > max_chars and selected:
                end = line_no - 1
                stopped_by_chars = True
                break
            selected.append(text)
            chars += len(text)
        wanted_end = (
            total_lines
            if requested_end is None
            else min(requested_end, total_lines)
        )
        return {
            "chapter": seq,
            "title": section.title,
            "start": start,
            "end": end,
            "requested_end": requested_end,
            "total_lines": total_lines,
            "truncated": stopped_by_chars or end < wanted_end,
            "text": "\n".join(selected),
        }
