from __future__ import annotations

import json
import logging
import sqlite3
import threading
from pathlib import Path
from typing import Any

from novel_harness.book import Book

from .profile import _sample_text
from .usage import Usage

log = logging.getLogger(__name__)

_LIKE_ESCAPE = "\\"


def _like_pattern(query: str) -> str:

    escaped = (
        query.replace(_LIKE_ESCAPE, _LIKE_ESCAPE * 2)
        .replace("%", _LIKE_ESCAPE + "%")
        .replace("_", _LIKE_ESCAPE + "_")
    )
    return f"%{escaped}%"

_CHARACTER_LIMIT = 40
_SCENE_LIMIT = 80

_BUILD_PROMPT = """你是《{title}》的阅读地图整理员。只根据给出的章节样本，输出导航用的 JSON。

输出严格 JSON：
{
  "chapters": [
    {"seq": 2, "title": "章节标题（从输入原样复制）",
     "summary": "一句话，不改写原文事实"}
  ],
  "characters": [
    {"name": "人物名", "aliases": ["别名"], "first_chapter": 1,
     "key_chapters": [1, 2], "description": "一句人物定位"}
  ],
  "scenes": [
    {"title": "场景名", "chapters": [1, 2], "summary": "一句场景概括",
     "keywords": ["关键词"]}
  ]
}

规则：
- 只用样本里出现过的章节、人物、场景；不要编造。
- seq 用输入清单里的文件序号（“N:标题”的 N，含“序”）；不要把标题里的
  “第01章”数字当成 seq。
- chapter 的 title 必须从输入原样复制，用来核对章号。
- chapters 只写最值得导航的 12–20 章，其余程序会补；不要逐章写全书。
- 人物最多 30 个，场景最多 40 个，只写对阅读导航有用的。
- 这是导航地图，不是原文证据。章节摘要写本章主要场景/事件，可以点到
  结局、转折和人物关系；仍要一句内，不要编造，也不要逐段复述全书。
- 只输出 JSON，不要 Markdown。
"""


def _clip(text: Any, limit: int) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)] + "…"


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_list(value: Any, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        text = " ".join(str(item or "").split())
        if text and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def _as_chapter_list(value: Any) -> list[int]:
    if not isinstance(value, list):
        return []
    out: list[int] = []
    for item in value:
        chapter = _as_int(item)
        if chapter > 0 and chapter not in out:
            out.append(chapter)
    return sorted(out)


class BookMap:

    def __init__(self, book_root: Path, memory_root: Path | None = None):
        self.book_root = Path(book_root)
        self.memory_root = Path(memory_root or (self.book_root / "memory"))
        self.path = self.book_root / "book_map.db"
        self._lock = threading.RLock()

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        self._ensure_schema(conn)
        return conn

    @staticmethod
    def _ensure_schema(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chapters (
                seq INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                summary TEXT NOT NULL,
                chars INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS entities (
                name TEXT PRIMARY KEY,
                aliases_json TEXT NOT NULL,
                first_chapter INTEGER NOT NULL,
                key_chapters_json TEXT NOT NULL,
                description TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scenes (
                title TEXT PRIMARY KEY,
                chapters_json TEXT NOT NULL,
                summary TEXT NOT NULL,
                keywords_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_entities_name ON entities(name);
            CREATE INDEX IF NOT EXISTS idx_scenes_title ON scenes(title);
            """
        )

    def _read_memory(self, name: str) -> list[dict[str, Any]]:
        path = self.memory_root / name
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    def _mtimes(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for name in ("chapter_map.json", "characters.json", "scenes.json"):
            try:
                out[name] = (self.memory_root / name).stat().st_mtime_ns
            except OSError:
                out[name] = 0
        return out

    def sync(self, *, force: bool = False) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                mtimes = self._mtimes()
                row = conn.execute(
                    "SELECT value FROM meta WHERE key = 'input_mtimes'"
                ).fetchone()
                stored: dict[str, int] | None = None
                if row is not None:
                    try:
                        stored = json.loads(str(row["value"]))
                    except (TypeError, json.JSONDecodeError):
                        stored = None
                if not force and stored == mtimes:
                    return False
                self._rebuild_locked(conn, mtimes)
                return True
            finally:
                conn.close()

    def _rebuild_locked(
        self,
        conn: sqlite3.Connection,
        mtimes: dict[str, int],
    ) -> None:
        chapters = self._read_memory("chapter_map.json")
        characters = self._read_memory("characters.json")
        scenes = self._read_memory("scenes.json")
        conn.execute("DELETE FROM chapters")
        conn.execute("DELETE FROM entities")
        conn.execute("DELETE FROM scenes")
        for item in chapters:
            seq = _as_int(item.get("seq"))
            if seq <= 0:
                continue
            conn.execute(
                "INSERT OR REPLACE INTO chapters(seq, title, summary, chars) "
                "VALUES (?, ?, ?, ?)",
                (
                    seq,
                    _clip(item.get("title"), 200),
                    _clip(item.get("summary"), 400),
                    _as_int(item.get("chars")),
                ),
            )
        for item in characters:
            name = _clip(item.get("name"), 120)
            if not name:
                continue
            conn.execute(
                "INSERT OR REPLACE INTO entities"
                "(name, aliases_json, first_chapter, key_chapters_json, description) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    name,
                    json.dumps(
                        _as_list(item.get("aliases", []), 12),
                        ensure_ascii=False,
                    ),
                    _as_int(item.get("first_chapter")),
                    json.dumps(
                        _as_chapter_list(item.get("key_chapters", [])),
                        ensure_ascii=False,
                    ),
                    _clip(item.get("description"), 600),
                ),
            )
        for item in scenes:
            title = _clip(item.get("title"), 120)
            if not title:
                continue
            conn.execute(
                "INSERT OR REPLACE INTO scenes"
                "(title, chapters_json, summary, keywords_json) "
                "VALUES (?, ?, ?, ?)",
                (
                    title,
                    json.dumps(
                        _as_chapter_list(item.get("chapters", [])),
                        ensure_ascii=False,
                    ),
                    _clip(item.get("summary"), 600),
                    json.dumps(
                        _as_list(item.get("keywords", []), 12),
                        ensure_ascii=False,
                    ),
                ),
            )
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('input_mtimes', ?)",
            (json.dumps(mtimes),),
        )
        conn.commit()

    def counts(self) -> dict[str, int]:
        self.sync()
        conn = self._connect()
        try:
            return {
                "chapters": int(
                    conn.execute("SELECT COUNT(*) AS n FROM chapters").fetchone()[
                        "n"
                    ]
                    or 0
                ),
                "characters": int(
                    conn.execute("SELECT COUNT(*) AS n FROM entities").fetchone()[
                        "n"
                    ]
                    or 0
                ),
                "scenes": int(
                    conn.execute("SELECT COUNT(*) AS n FROM scenes").fetchone()[
                        "n"
                    ]
                    or 0
                ),
            }
        finally:
            conn.close()

    def query(self, kind: str, query: str = "", limit: int = 40) -> dict[str, Any]:
        kind = kind.strip().lower()
        query = query.strip()
        limit = max(1, min(int(limit), 40))
        self.sync()
        conn = self._connect()
        try:
            if kind == "chapters":
                rows = self._query_chapters(conn, query, limit)
                return {
                    "kind": "chapters",
                    "query": query,
                    "results": rows,
                    "note": "章节卡只作导航；具体情节回原文。",
                }
            if kind in ("characters", "character"):
                rows = self._query_entities(conn, query, limit)
                return {
                    "kind": "characters",
                    "query": query,
                    "results": rows,
                    "note": "人物卡只作导航；具体情节回原文。",
                }
            if kind in ("scenes", "scene"):
                rows = self._query_scenes(conn, query, limit)
                return {
                    "kind": "scenes",
                    "query": query,
                    "results": rows,
                    "note": "场景卡只作导航；具体情节回原文。",
                }
            chapter_count = conn.execute(
                "SELECT COUNT(*) AS n FROM chapters"
            ).fetchone()["n"]
            entity_count = conn.execute(
                "SELECT COUNT(*) AS n FROM entities"
            ).fetchone()["n"]
            scene_count = conn.execute(
                "SELECT COUNT(*) AS n FROM scenes"
            ).fetchone()["n"]
            characters = self._query_entities(conn, "", limit)
            chapters = self._query_chapters(conn, "", min(limit, 20))
            scenes = self._query_scenes(conn, "", min(limit, 20))
            return {
                "kind": "all",
                "counts": {
                    "chapters": int(chapter_count or 0),
                    "characters": int(entity_count or 0),
                    "scenes": int(scene_count or 0),
                },
                "characters": [
                    {"name": item["name"], "aliases": item["aliases"]}
                    for item in characters
                ],
                "chapters": [
                    {
                        "seq": item["seq"],
                        "title": item["title"],
                    }
                    for item in chapters
                ],
                "scenes": [
                    {
                        "title": item["title"],
                        "chapters": item["chapters"],
                    }
                    for item in scenes
                ],
                "note": "先选 kind：chapters / characters / scenes。",
            }
        finally:
            conn.close()

    @staticmethod
    def _query_chapters(
        conn: sqlite3.Connection,
        query: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        if query:
            like = _like_pattern(query)
            rows = conn.execute(
                "SELECT seq, title, summary FROM chapters "
                "WHERE title LIKE ? ESCAPE '\\' OR summary LIKE ? ESCAPE '\\' "
                "ORDER BY seq LIMIT ?",
                (like, like, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT seq, title, summary FROM chapters ORDER BY seq LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _query_entities(
        conn: sqlite3.Connection,
        query: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        if query:
            like = _like_pattern(query)
            rows = conn.execute(
                "SELECT * FROM entities "
                "WHERE name LIKE ? ESCAPE '\\' "
                "OR aliases_json LIKE ? ESCAPE '\\' "
                "OR description LIKE ? ESCAPE '\\' "
                "OR instr(?, name) > 0 "
                "ORDER BY CASE WHEN first_chapter = 0 THEN 1 ELSE 0 END, "
                "first_chapter, name LIMIT ?",
                (like, like, like, query, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM entities "
                "ORDER BY CASE WHEN first_chapter = 0 THEN 1 ELSE 0 END, "
                "first_chapter, name LIMIT ?",
                (limit,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            out.append(
                {
                    "name": row["name"],
                    "aliases": _json_list(row["aliases_json"]),
                    "first_chapter": int(row["first_chapter"] or 0),
                    "key_chapters": _json_list(row["key_chapters_json"]),
                    "description": row["description"],
                }
            )
        return out

    @staticmethod
    def _query_scenes(
        conn: sqlite3.Connection,
        query: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        if query:
            like = _like_pattern(query)
            rows = conn.execute(
                "SELECT * FROM scenes "
                "WHERE title LIKE ? ESCAPE '\\' "
                "OR summary LIKE ? ESCAPE '\\' "
                "OR keywords_json LIKE ? ESCAPE '\\' "
                "OR instr(?, title) > 0 "
                "ORDER BY title LIMIT ?",
                (like, like, like, query, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM scenes ORDER BY title LIMIT ?",
                (limit,),
            ).fetchall()
        out = [
            {
                "title": row["title"],
                "chapters": _as_chapter_list(
                    _json_list(row["chapters_json"])
                ),
                "summary": row["summary"],
            }
            for row in rows
        ]
        out.sort(
            key=lambda item: (
                item["chapters"][0] if item["chapters"] else 10**9,
                item["title"],
            )
        )
        return out


def _json_list(value: Any) -> list[Any]:
    try:
        data = json.loads(str(value))
    except (TypeError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []


def _parse_json(text: str) -> dict[str, Any]:
    raw = str(text or "").strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型没有输出 JSON 对象")
    data = json.loads(raw[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("模型输出不是 JSON 对象")
    return data


_CHAPTER_SUMMARY_PROMPT = """你是《{title}》的阅读地图整理员。
为下面每个章节写一句导航摘要，根据给出的章节开头和中段样本，概括本章
主要事件/场景；可以点到结局或转折，但不要编造。

输出严格 JSON：
{"chapters": [{"seq": 2, "title": "章节标题（原样复制）", "summary": "不超过 60 字"}]}

规则：
- seq 和 title 必须从输入原样复制；不要用标题里的“第01章”数字当 seq。
- 只写样本能支持的地点、在场人物和事件；可以点到结局，但不要写整章
  逐段剧情，也不要编造因果。
- 如果本章有主要人物首次出场、身份揭晓或关键关系变化，摘要必须点出
  人物名或代称与地点，方便后续导航。
- 不确定就概括场景，不要补设定。
- 只输出 JSON，不要 Markdown，不要解释。
"""


class _SummaryBatchFailure(Exception):

    def __init__(self, batches: int, cause: BaseException) -> None:
        super().__init__(str(cause))
        self.batches = batches


def _complete_chapter_summaries(
    client: Any,
    book: Book,
    chapter_map: dict[int, dict[str, Any]],
    sections: list[Any],
    usage: Usage | None,
    *,
    batch_size: int = 6,
    lines_per_chapter: int = 40,
    max_chapters: int = 64,
) -> tuple[int, str]:

    section_by_seq = {int(section.seq): section for section in sections}
    title_to_seq = {
        _clip(section.title, 200): int(section.seq) for section in sections
    }
    missing = [
        seq
        for seq in section_by_seq
        if not (chapter_map.get(seq) or {}).get("summary")
    ][: max(0, max_chapters)]
    batches = 0
    for offset in range(0, len(missing), batch_size):
        batch = missing[offset : offset + batch_size]
        parts: list[str] = []
        chars = 0
        for seq in batch:
            section = section_by_seq[seq]
            try:
                head = book.read(seq, start=1, end=lines_per_chapter)
                text = str(head.get("text", ""))
                total = int(head.get("total_lines") or 0)
                if total > 80:
                    mid_start = max(1, total // 2 - 10)
                    middle = book.read(
                        seq,
                        start=mid_start,
                        end=min(total, mid_start + 19),
                    ).get("text", "")
                    if str(middle).strip():
                        text += "\n……（章节中段）……\n" + str(middle)
            except (KeyError, OSError):
                continue
            if not text.strip():
                continue
            chunk = f"\n## [seq={seq}] {section.title}\n{text}"
            if parts and chars + len(chunk) > 24_000:
                break
            parts.append(chunk)
            chars += len(chunk)
        if not parts:
            continue
        try:
            response = client.chat(
                [
                    {
                        "role": "system",
                        "content": _CHAPTER_SUMMARY_PROMPT.replace(
                            "{title}", book.title
                        ),
                    },
                    {"role": "user", "content": "章节样本：\n" + "".join(parts)},
                ],
                temperature=0.2,
                max_tokens=2_500,
            )
        except Exception as error:
            raise _SummaryBatchFailure(batches, error) from error
        batches += 1
        if usage is not None:
            usage.add(response)
        try:
            data = _parse_json(response.content)
        except (ValueError, json.JSONDecodeError):
            continue
        raw = data.get("chapters")
        if not isinstance(raw, list):
            continue
        for item in raw:
            if not isinstance(item, dict):
                continue
            raw_title = _clip(item.get("title"), 200)
            seq = title_to_seq.get(raw_title) or _as_int(item.get("seq"))
            if seq not in batch:
                continue
            summary = _clip(item.get("summary"), 120)
            if not summary:
                continue
            chapter_map[seq] = {
                "seq": seq,
                "title": section_by_seq[seq].title,
                "summary": summary,
            }
    return batches, ""


def build_book_map(
    client: Any,
    book: Book,
    *,
    title: str,
    author: str = "",
    usage: Usage | None = None,
    max_chapters: int = 24,
    complete_chapters: bool = False,
) -> dict[str, Any]:
    sample = _sample_text(
        book,
        max_chapters_override=max_chapters,
        include_seq=True,
    )
    if not sample.strip():
        raise ValueError("这本书没有可用于建图的正文")

    chapter_index = "；".join(
        f"{c.seq}:{c.title}" for c in book.chapters() if c.seq
    )
    prompt = (
        f"书名：{title}\n作者：{author or '未知'}\n"
        f"章节清单（文件序号:标题）：{chapter_index}\n"
        f"\n正文样本：\n{sample}"
    )
    messages = [
        {"role": "system", "content": _BUILD_PROMPT.replace("{title}", title)},
        {"role": "user", "content": prompt},
    ]
    response = client.chat(
        messages,
        temperature=0.2,
        max_tokens=8_000,
    )
    if usage is not None:
        usage.add(response)
    try:
        data = _parse_json(response.content)
    except (ValueError, json.JSONDecodeError) as exc:
        retry_messages = [
            *messages,
            {"role": "assistant", "content": response.content},
            {
                "role": "user",
                "content": (
                    "上一次输出不是合法 JSON。请重新输出，严格只输出一个 JSON "
                    "对象；缩小范围：chapters 最多 20 条，characters 最多 30 条，"
                    "scenes 最多 40 条；不要 Markdown，不要解释。"
                ),
            },
        ]
        response = client.chat(
            retry_messages,
            temperature=0.2,
            max_tokens=8_000,
        )
        if usage is not None:
            usage.add(response)
        try:
            data = _parse_json(response.content)
        except (ValueError, json.JSONDecodeError) as retry_exc:
            raise ValueError(
                f"模型两次都没有输出合法 JSON：{retry_exc}"
            ) from exc

    sections = [
        section for section in book.chapters() if section.seq is not None
    ]
    valid_chapters = {int(section.seq) for section in sections}
    section_by_seq = {int(section.seq): section for section in sections}
    title_to_seq = {
        _clip(section.title, 200): int(section.seq) for section in sections
    }
    chapter_map: dict[int, dict[str, Any]] = {}
    raw_chapters = data.get("chapters")
    if isinstance(raw_chapters, list):
        for item in raw_chapters:
            if not isinstance(item, dict):
                continue
            raw_title = _clip(item.get("title"), 200)
            seq = title_to_seq.get(raw_title) or _as_int(item.get("seq"))
            if seq not in valid_chapters:
                continue
            chapter_map[seq] = {
                "seq": seq,
                "title": section_by_seq[seq].title,
                "summary": _clip(item.get("summary"), 200),
            }

    summary_batches = 0
    summary_error = ""
    if complete_chapters:
        try:
            summary_batches, summary_error = _complete_chapter_summaries(
                client,
                book,
                chapter_map,
                sections,
                usage,
            )
        except _SummaryBatchFailure as error:
            summary_batches = error.batches
            cause = error.__cause__ or error
            summary_error = f"{type(cause).__name__}: {cause}"[:300]
            log.warning(
                "book map: completing missing chapter summaries failed; "
                "keeping the partial map",
                exc_info=True,
            )
        except Exception as error:
            summary_error = f"{type(error).__name__}: {error}"[:300]
            log.warning(
                "book map: completing missing chapter summaries failed; "
                "keeping the partial map",
                exc_info=True,
            )

    chapter_rows: list[dict[str, Any]] = []
    for section in book.chapters():
        if section.seq is None:
            continue
        existing = chapter_map.get(int(section.seq))
        if existing is not None and existing.get("summary"):
            chapter_rows.append(existing)
            continue
        try:
            first = book.read(int(section.seq), start=1, end=3).get("text", "")
        except (KeyError, OSError):
            first = ""
        chapter_rows.append(
            {
                "seq": int(section.seq),
                "title": section.title,
                "summary": _clip(first, 160),
            }
        )

    characters: list[dict[str, Any]] = []
    raw_characters = data.get("characters")
    if isinstance(raw_characters, list):
        for item in raw_characters:
            if not isinstance(item, dict):
                continue
            name = _clip(item.get("name"), 120)
            if not name:
                continue
            first = _as_int(item.get("first_chapter"))
            if first and first not in valid_chapters:
                first = 0
            key_chapters = [
                chapter
                for chapter in _as_chapter_list(item.get("key_chapters", []))
                if chapter in valid_chapters
            ]
            characters.append(
                {
                    "name": name,
                    "aliases": _as_list(item.get("aliases", []), 12),
                    "first_chapter": first,
                    "key_chapters": key_chapters,
                    "description": _clip(item.get("description"), 300),
                }
            )
            if len(characters) >= _CHARACTER_LIMIT:
                break

    scenes: list[dict[str, Any]] = []
    raw_scenes = data.get("scenes")
    if isinstance(raw_scenes, list):
        for item in raw_scenes:
            if not isinstance(item, dict):
                continue
            scene_title = _clip(item.get("title"), 120)
            if not scene_title:
                continue
            chapters = [
                chapter
                for chapter in _as_chapter_list(item.get("chapters", []))
                if chapter in valid_chapters
            ]
            scenes.append(
                {
                    "title": scene_title,
                    "chapters": chapters,
                    "summary": _clip(item.get("summary"), 400),
                    "keywords": _as_list(item.get("keywords", []), 12),
                }
            )
            if len(scenes) >= _SCENE_LIMIT:
                break

    return {
        "chapters": chapter_rows,
        "characters": characters,
        "scenes": scenes,
        "sample_chars": len(sample),
        "max_chapters": max_chapters,
        "summary_batches": summary_batches,
        "summary_error": summary_error,
    }


def write_book_map(book_root: Path, payload: dict[str, Any]) -> BookMap:
    memory_root = Path(book_root) / "memory"
    memory_root.mkdir(parents=True, exist_ok=True)
    for name, key in (
        ("chapter_map.json", "chapters"),
        ("characters.json", "characters"),
        ("scenes.json", "scenes"),
    ):
        data = payload.get(key)
        if not isinstance(data, list):
            data = []
        (memory_root / name).write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    book_map = BookMap(book_root, memory_root)
    book_map.sync(force=True)
    return book_map
