from __future__ import annotations

import json
import os
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from novel_harness.book import Book
from .harness.llm.compat import ChatClient

from .atomic import write_json_atomic
from .usage import Usage


@dataclass
class BookProfile:

    title: str
    author: str = ""
    genre: str = ""
    narrative_style: str = ""
    cast: list[dict[str, Any]] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)
    themes: list[str] = field(default_factory=list)
    boundaries: list[str] = field(default_factory=list)
    angles: list[str] = field(default_factory=list)
    overlay: str = ""
    confidence: str = "low"
    version: int = 1
    updated_at: str = ""

    def __post_init__(self) -> None:
        if not self.updated_at:
            self.updated_at = datetime.now(timezone.utc).isoformat()

    def summary(
        self,
        *,
        max_chars: int | None = None,
        include_reader_notes: bool = True,
    ) -> str:
        lines: list[str] = []
        if self.genre:
            lines.append(f"题材：{self.genre}")
        if self.narrative_style:
            lines.append(f"叙事风格：{self.narrative_style}")
        if self.cast:
            people = []
            for item in self.cast:
                name = str(item.get("name", "")).strip()
                role = str(item.get("role", "")).strip()
                if name:
                    people.append(f"{name}（{role}）" if role else name)
            if people:
                lines.append("人物：" + "、".join(people))
        if self.terms:
            lines.append("术语：" + "、".join(self.terms))
        if self.themes:
            lines.append("主题：" + "、".join(self.themes))
        boundaries = [
            item
            for item in self.boundaries
            if not any(
                marker in item
                for marker in ("剧透", "凶手", "结局", "反转", "死亡", "死人")
            )
        ]
        if include_reader_notes and boundaries:
            lines.append("边界：" + "、".join(boundaries))
        if include_reader_notes and self.angles:
            lines.append("可聊的角度：" + "、".join(self.angles))
        if include_reader_notes and self.overlay:
            lines.append("阅读提示：" + self.overlay.strip())
        text = "\n".join(lines)
        if max_chars is None or len(text) <= max_chars:
            return text
        return text[: max(0, max_chars - 1)] + "…"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BookProfile":
        allowed = {
            "title",
            "author",
            "genre",
            "narrative_style",
            "cast",
            "terms",
            "themes",
            "boundaries",
            "angles",
            "overlay",
            "confidence",
            "version",
            "updated_at",
        }
        return cls(**{key: value for key, value in data.items() if key in allowed})


def load_profile(path: Path) -> BookProfile | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return BookProfile.from_dict(data)


def _next_profile(profile: BookProfile, **changes: Any) -> BookProfile:
    data = profile.to_dict()
    data.update(changes)
    data["version"] = profile.version + 1
    data["updated_at"] = ""
    return BookProfile.from_dict(data)


def _note_matches(item: str, note: str) -> bool:
    return item == note or (
        len(note) >= 4 and (note in item or item in note)
    )


def _remove_note(items: list[str], note: str) -> list[str] | None:
    for index, item in enumerate(items):
        if _note_matches(item, note):
            return [*items[:index], *items[index + 1 :]]
    return None


def apply_profile_note(
    profile: BookProfile,
    kind: str,
    note: str,
    action: str = "add",
) -> BookProfile | None:
    clean = " ".join(note.split()).strip()
    if not clean:
        return None
    if action == "remove":
        if kind == "boundary":
            remaining = _remove_note(profile.boundaries, clean)
            if remaining is None:
                return None
            return _next_profile(profile, boundaries=remaining)
        if kind == "angle":
            remaining = _remove_note(profile.angles, clean)
            if remaining is None:
                return None
            return _next_profile(profile, angles=remaining)
        parts = [
            part.strip()
            for part in re.split(r"[；;]\s*", profile.overlay)
            if part.strip()
        ]
        remaining = _remove_note(parts, clean)
        if remaining is None:
            return None
        return _next_profile(profile, overlay="；".join(remaining))
    if kind == "boundary":
        if clean in profile.boundaries:
            return None
        return _next_profile(
            profile,
            boundaries=[*profile.boundaries, clean],
        )
    if kind == "angle":
        if clean in profile.angles:
            return None
        return _next_profile(
            profile,
            angles=[*profile.angles, clean],
        )
    if clean in profile.overlay:
        return None
    overlay = profile.overlay.strip()
    overlay = f"{overlay}；{clean}" if overlay else clean
    return _next_profile(profile, overlay=overlay)


def save_profile(path: Path, profile: BookProfile) -> None:
    write_json_atomic(path, profile.to_dict())


_PROFILE_PROMPT = """你是这本书的阅读助理。根据章节标题和正文样本，生成一份供书友 Agent 使用的“阅读档案”。

只写对阅读和讨论有帮助的导航、风格、人物、术语、主题和边界。
不要写完整剧情梗概，不要写某道题的答案，不要编造样本里没有的人名或术语。
不要生成“防剧透”边界；剧透限制只能来自读者自己的偏好，不是书的属性。
这是一份“怎么读这本书”的档案，不是“这本书讲了什么”的总结。

只输出一个 JSON 对象：
{
  "genre": "题材（如武侠/悬疑/言情/科幻/历史）",
  "narrative_style": "叙事风格，一句话",
  "cast": [{"name": "人物名", "role": "身份/关系", "aliases": ["别名"]}],
  "terms": ["重要术语/地名/组织/设定"],
  "themes": ["可讨论的主题"],
  "boundaries": ["讨论边界，如注意版本差异、不要混入其他书"],
  "angles": ["适合和读者聊的角度"],
  "overlay": "给书友 Agent 的 1～3 句阅读提示",
  "confidence": "low|medium|high"
}

人物、术语、主题按实际需要列；没有把握就留空或用 low。
"""


def _sample_text(
    book: Book,
    *,
    max_chapters_override: int | None = None,
    include_seq: bool = False,
) -> str:
    chapters = book.chapters()
    if not chapters:
        return ""
    max_chars = int(os.environ.get("BOOKFRIEND_PROFILE_SAMPLE_CHARS", "40000"))
    lines_per_chapter = int(
        os.environ.get("BOOKFRIEND_PROFILE_LINES_PER_CHAPTER", "60")
    )
    max_chapters = int(
        os.environ.get("BOOKFRIEND_PROFILE_MAX_CHAPTERS", "24")
    )
    if max_chapters_override is not None:
        max_chapters = max(1, int(max_chapters_override))
    if max_chapters <= 0 or max_chapters > len(chapters):
        max_chapters = len(chapters)
    if len(chapters) <= max_chapters:
        selected = chapters
    else:
        step = len(chapters) / max_chapters
        selected = [
            chapters[min(len(chapters) - 1, int(index * step))]
            for index in range(max_chapters)
        ]
    parts: list[str] = []
    for chapter in selected:
        if chapter.seq is None:
            continue
        label = (
            f"[seq={chapter.seq}] {chapter.title}"
            if include_seq
            else chapter.title
        )
        parts.append(f"\n## {label}")
        parts.append(
            book.read(
                chapter.seq,
                start=1,
                end=lines_per_chapter,
            ).get("text", "")
        )
    return "\n".join(parts)[:max_chars]


def _parse_json(content: str) -> dict[str, Any] | None:
    start = content.find("{")
    end = content.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(content[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _strings(value: Any, limit: int | None = None) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        text = str(item).strip()
        if text and text not in out:
            out.append(text)
    return out if limit is None else out[:limit]


def _cast(value: Any, limit: int = 40) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    out: list[dict[str, Any]] = []
    for item in value[:limit]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        out.append(
            {
                "name": name,
                "role": str(item.get("role", "")).strip(),
                "aliases": _strings(item.get("aliases", [])),
            }
        )
    return out


_CJK_RE = re.compile(r"^[\u4e00-\u9fff]+$")
_SURNAMES = set(
    "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜"
    "戚谢邹喻柏水窦章云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳酆鲍史唐"
    "费廉岑薛雷贺倪汤滕殷罗毕郝邬安常乐于时傅皮卞齐康伍余元卜顾孟平黄"
    "和穆萧尹姚邵湛汪祁毛禹狄米贝明臧计伏成戴谈宋茅庞熊纪舒屈项祝董梁"
    "杜阮蓝闵席季麻强贾路娄危江童颜郭梅盛林刁钟徐邱骆高夏蔡田樊胡凌霍"
    "虞万支柯"
)
_NAME_CUES = (
    "说",
    "问",
    "答",
    "道",
    "喊",
    "叫",
    "笑",
    "哭",
    "走",
    "跑",
    "看",
    "望",
    "想",
    "推",
    "拉",
    "拿",
    "放",
    "站",
    "坐",
    "转身",
    "回头",
    "抬头",
    "低头",
    "点头",
    "摇头",
    "皱眉",
    "沉默",
    "把",
    "将",
    "被",
    "给",
)
_TERM_STOP = {
    "一个",
    "一些",
    "一种",
    "一样",
    "没有",
    "不是",
    "就是",
    "这个",
    "那个",
    "这些",
    "那些",
    "这样",
    "那样",
    "这里",
    "那里",
    "什么",
    "怎么",
    "因为",
    "所以",
    "但是",
    "然后",
    "而且",
    "如果",
    "已经",
    "还是",
    "只是",
    "只见",
    "可以",
    "自己",
    "他们",
    "她们",
    "我们",
    "你们",
    "起来",
    "出来",
    "时候",
    "知道",
    "说道",
    "看着",
    "心中",
    "脸上",
    "身上",
    "眼中",
    "手中",
    "口中",
    "第一",
    "第二",
    "第三",
    "第四",
    "第五",
    "第六",
    "第七",
    "第八",
    "第九",
    "第十",
}


def _heuristic_cast(sample: str) -> list[str]:
    sample = "\n".join(
        line for line in sample.splitlines() if not line.startswith("## ")
    )
    counts: Counter[str] = Counter()
    for index, char in enumerate(sample):
        if char not in _SURNAMES:
            continue
        for size in (2, 3, 4):
            name = sample[index : index + size]
            if len(name) != size or not _CJK_RE.match(name):
                continue
            after = sample[index + size : index + size + 2]
            if any(after.startswith(cue) for cue in _NAME_CUES):
                counts[name] += 1
    out: list[str] = []
    for name, count in counts.most_common():
        if len(name) == 2 and count < 2:
            continue
        if any(name in existing for existing in out):
            continue
        out.append(name)
        if len(out) >= 8:
            break
    return out


def _heuristic_terms(sample: str, *, names: list[str], limit: int = 8) -> list[str]:
    sample = "\n".join(
        line for line in sample.splitlines() if not line.startswith("## ")
    )
    counts: Counter[str] = Counter()
    for size in (2, 3, 4):
        for index in range(0, len(sample) - size + 1):
            term = sample[index : index + size]
            if _CJK_RE.match(term):
                counts[term] += 1
    out: list[str] = []
    for term, count in counts.most_common():
        if count < 2 or term in _TERM_STOP:
            continue
        if term in names:
            continue
        if any(term in existing for existing in out):
            continue
        out.append(term)
        if len(out) >= limit:
            break
    return out


def _fill_heuristic_profile(profile: BookProfile, sample: str) -> bool:
    names = _heuristic_cast(sample)
    added = False
    if not profile.cast and names:
        profile.cast = [
            {"name": name, "role": "文中出现的人物", "aliases": []}
            for name in names
        ]
        added = True
    if not profile.terms:
        terms = _heuristic_terms(sample, names=names)
        if terms:
            profile.terms = terms
            added = True
    if added:
        profile.confidence = "low"
        if not profile.boundaries:
            profile.boundaries = [
                "人物和术语是启发式抽取，只作导航，不是原文证据。"
            ]
    return added


def build_profile(
    client: ChatClient,
    book: Book,
    *,
    title: str,
    author: str = "",
    usage: Usage | None = None,
    sample: str | None = None,
    stream: bool = False,
    extra_body: dict[str, Any] | None = None,
) -> BookProfile:
    if sample is None:
        sample = _sample_text(book)
    fallback = BookProfile(
        title=title,
        author=author,
        confidence="low",
        overlay="",
    )
    if not sample.strip():
        return fallback
    prompt = (
        f"书名：{title}\n作者：{author or '未知'}\n"
        f"章节标题：{'；'.join(c.title for c in book.chapters())}\n"
        f"\n正文样本：\n{sample}"
    )
    try:
        response = client.chat(
            [
                {"role": "system", "content": _PROFILE_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=0.2,
            extra_body=extra_body,
            **(
                {"on_delta": lambda _text: None}
                if stream
                else {}
            ),
        )
        if usage is not None:
            usage.add(response)
        data = _parse_json(response.content)
        if data is None:
            _fill_heuristic_profile(fallback, sample)
            return fallback
    except Exception:
        _fill_heuristic_profile(fallback, sample)
        return fallback

    profile = BookProfile(
        title=title,
        author=author,
        genre=str(data.get("genre", "")).strip(),
        narrative_style=str(data.get("narrative_style", "")).strip(),
        cast=_cast(data.get("cast", [])),
        terms=_strings(data.get("terms", []), 40),
        themes=_strings(data.get("themes", []), 40),
        boundaries=_strings(data.get("boundaries", []), 40),
        angles=_strings(data.get("angles", []), 40),
        overlay=str(data.get("overlay", "")).strip(),
        confidence=str(data.get("confidence", "low")).strip() or "low",
    )
    _fill_heuristic_profile(profile, sample)
    return profile
