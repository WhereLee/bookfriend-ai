from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_QUERY_SPLIT = re.compile(r"[\s，。、；：！？,.;:!?/|（）()《》\"'“”‘’]+")


class BookMemory:

    def __init__(self, root: Path):
        self.root = root
        self.chapters = self._load("chapter_map.json")
        self.characters = self._load("characters.json")
        self.scenes = self._load("scenes.json")

    def _load(self, name: str) -> list[dict[str, Any]]:
        path = self.root / name
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, dict)]

    def query(self, kind: str, query: str = "", limit: int = 40) -> dict[str, Any]:
        kind = kind.strip().lower()
        query = query.strip()
        limit = max(1, min(int(limit), 40))
        if kind == "chapters":
            return {
                "kind": kind,
                "query": query,
                "results": self._filter_chapters(query, limit),
                "note": "章节卡只作导航；具体情节回原文。",
            }
        if kind in ("characters", "character"):
            return {
                "kind": "characters",
                "query": query,
                "results": self._filter_characters(query, limit),
                "note": "人物卡只作导航；具体情节回原文。",
            }
        if kind in ("scenes", "scene"):
            return {
                "kind": "scenes",
                "query": query,
                "results": self._filter_scenes(query, limit),
                "note": "场景卡只作导航；具体情节回原文。",
            }
        return {
            "kind": "all",
            "counts": {
                "chapters": len(self.chapters),
                "characters": len(self.characters),
                "scenes": len(self.scenes),
            },
            "characters": [
                {"name": item.get("name"), "aliases": item.get("aliases", [])}
                for item in self.characters[:limit]
            ],
            "note": "先选 kind：chapters / characters / scenes。",
        }

    @staticmethod
    def _terms(query: str) -> list[str]:
        return [
            term
            for term in _QUERY_SPLIT.split(query)
            if len(term) >= 2
        ]

    @staticmethod
    def _score(
        item: dict[str, Any],
        query: str,
        terms: list[str],
    ) -> int:
        title = str(item.get("title") or item.get("name") or "")
        summary = str(item.get("summary") or item.get("description") or "")
        keywords = [
            str(keyword) for keyword in item.get("keywords", [])
        ]
        aliases = [str(alias) for alias in item.get("aliases", [])]
        text = "\n".join([title, summary, *keywords, *aliases])
        score = 0
        if query and query in text:
            score += 10
        for term in terms:
            if term in text:
                score += 1
        for keyword in [*keywords, *aliases]:
            if keyword and keyword in query:
                score += 3
        return score

    @classmethod
    def _filter_rows(
        cls,
        rows: list[dict[str, Any]],
        query: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        if not query:
            return rows[:limit]
        terms = cls._terms(query)
        scored: list[tuple[int, int, dict[str, Any]]] = []
        for index, item in enumerate(rows):
            score = cls._score(item, query, terms)
            if score:
                scored.append((score, index, item))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [item for _, _, item in scored[:limit]]

    def _filter_chapters(self, query: str, limit: int) -> list[dict[str, Any]]:
        return [
            {
                "seq": item.get("seq"),
                "title": item.get("title"),
                "summary": item.get("summary"),
            }
            for item in self._filter_rows(self.chapters, query, limit)
        ]

    def _filter_characters(self, query: str, limit: int) -> list[dict[str, Any]]:
        return [
            {
                "name": item.get("name"),
                "aliases": item.get("aliases", []),
                "first_chapter": item.get("first_chapter"),
                "key_chapters": item.get("key_chapters", []),
                "description": item.get("description"),
            }
            for item in self._filter_rows(self.characters, query, limit)
        ]

    def _filter_scenes(self, query: str, limit: int) -> list[dict[str, Any]]:
        return [
            {
                "title": item.get("title"),
                "chapters": item.get("chapters", []),
                "summary": item.get("summary"),
            }
            for item in self._filter_rows(self.scenes, query, limit)
        ]
