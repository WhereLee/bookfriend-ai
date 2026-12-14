from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from novel_harness.book import Book
from novel_harness.config import (
    PROJECT_ROOT,
    get_model,
    get_provider_config,
    load_env,
)
from .harness.llm.compat import make_client

from .journal import JournalEntry, JournalStore
from .knowledge import (
    CONFIDENCE_LEVELS,
    KnowledgeStore,
    PriorVersion,
    WikiEntry,
    write_json_atomic,
)
from .library import BookRecord, Library
from .usage import Usage

log = logging.getLogger(__name__)


def _read_legacy_turns(path: Path) -> list[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    turns: list[dict[str, Any]] = []
    for line in lines:
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(record, dict) and record.get("type") == "turn":
            turns.append(record)
    return turns

MAX_BATCH_ENTRIES = 12
MAX_SOURCE_CHARS = 24_000
MAX_OUTPUT_TOKENS = 6_000
MAX_ANSWER_PROMPT_CHARS = 3_000
MAX_WIKI_ITEMS = 20
MAX_PRIOR_ITEMS = 3
MAX_WARNINGS = 20

_VERIFY_PROMPT = """你是“书友知识库”的事实核对员。

下面每个候选 Wiki 条目都带有 source_ids 对应的原文片段。
只判断：这条 claim 是否被对应原文直接支持？

规则：
- 逐句核对主语、宾语、时间、因果和传授关系。
- 特别注意“A 得 B 传授 X”只支持 X；不要把 A 自己的武功也算成 B 传授。
- 不要用外部知识补充原文没有的内容。
- 原文没有直接支持的，判 false；只能推出大概的，判 uncertain。
- 不要改写原文没有的事实。

只输出 JSON：
{
  "results": [
    {
      "index": 0,
      "supported": true,
      "reason": "",
      "corrected_claim": ""
    }
  ]
}

每个候选条目必须有一个 result，index 从 0 开始。
如果 claim 只是措辞可以更准确，但事实成立，可以在 corrected_claim 里给一个更保守的版本。
只输出 JSON，不要 Markdown。
"""

_SYSTEM_PROMPT = """你是“书友知识库”的离线整理员，不是聊天助手。

你的任务：从给定的 Journal 和原文片段中，抽取可复用的候选知识。

只允许使用提供的原文 source_ids。不得新造章节、行号、引文或事实。
Journal 里的旧“答”只是历史记录，不是证据；如果和原文冲突，以原文为准，不要照抄旧回答。
不确定就降低 confidence 或省略。
不要写剧情梗概、人物表、步骤说明。

输出严格 JSON：
{
  "wiki": [
    {
      "page": "人物/术语/场景",
      "claim": "一句可核对的事实",
      "confidence": "high|medium|low",
      "source_ids": ["S1"]
    }
  ],
  "priors": [
    {
      "content": "300-600 字阅读先验，不超过 800 字；指向性，不写剧情",
      "confidence": "high|medium|low",
      "evidence_source_ids": ["S1"]
    }
  ],
  "notes": "可选，说明不确定或冲突"
}

规则：
- Wiki 条目必须有 source_ids；没有原文来源就不要写。
- 每个 page 只写 1-3 条最有用的事实，不要把所有对话都搬进去。
- priors 最多 2 条，只写“这本书该怎么读”，不写“书里发生了什么”。
- 不要输出 active 状态；只输出候选。
- 如果已有 active 条目已经覆盖，不要重复。
- 只输出 JSON，不要 Markdown。
"""


@dataclass
class SourceContext:
    id: str
    chapter: int
    start: int
    end: int
    quote: str
    text: str


@dataclass
class LibrarianResult:
    status: str
    run_id: str
    processed_entries: int = 0
    remaining_entries: int = 0
    wiki_created: int = 0
    wiki_updated: int = 0
    wiki_skipped: int = 0
    priors_created: int = 0
    priors_updated: int = 0
    priors_skipped: int = 0
    usage: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    notes: str = ""
    error: str = ""
    prompt: str = ""
    unverified_entries: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clip(text: Any, limit: int) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)] + "…"


def _stable_id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha1(
        "\x1f".join(parts).encode("utf-8")
    ).hexdigest()[:12]
    return f"{prefix}_{digest}"


def _balanced_json_end(raw: str, start: int) -> int | None:

    pairs = {"{": "}", "[": "]"}
    stack: list[str] = []
    in_string = False
    escaped = False
    for index in range(start, len(raw)):
        char = raw[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in pairs:
            stack.append(pairs[char])
        elif char in "}]":
            if not stack or stack.pop() != char:
                return None
            if not stack:
                return index + 1
    return None


def _parse_json(text: str) -> dict[str, Any]:
    raw = str(text or "").strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    try:
        direct = json.loads(raw)
    except json.JSONDecodeError:
        pass
    else:
        if isinstance(direct, dict):
            return direct
        raise ValueError("模型输出不是 JSON 对象")
    position = 0
    last_error: Exception | None = None
    while True:
        openings = [
            found
            for found in (raw.find("{", position), raw.find("[", position))
            if found >= 0
        ]
        if not openings:
            break
        start = min(openings)
        end = _balanced_json_end(raw, start)
        if end is None:
            raise ValueError("模型输出不是完整配平的 JSON") from last_error
        try:
            value = json.loads(raw[start:end])
        except json.JSONDecodeError as error:
            last_error = error
            position = end
            continue
        if isinstance(value, dict):
            return value
        raise ValueError("模型输出不是 JSON 对象")
    raise ValueError("模型没有输出 JSON 对象") from last_error


def _confidence(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in CONFIDENCE_LEVELS else "low"


def _append_warning(warnings: list[str], message: str) -> None:
    if len(warnings) >= MAX_WARNINGS:
        return
    warnings.append(_clip(message, 300))


class LibrarianRunner:
    def __init__(
        self,
        book: Book,
        record: BookRecord,
        client: Any,
        *,
        model_alias: str = "",
        max_entries: int = MAX_BATCH_ENTRIES,
        max_source_chars: int = MAX_SOURCE_CHARS,
        max_output_tokens: int = MAX_OUTPUT_TOKENS,
    ):
        self.book = book
        self.record = record
        self.client = client
        self.model_alias = model_alias
        self.max_entries = max(1, int(max_entries))
        self.max_source_chars = max(2_000, int(max_source_chars))
        self.max_output_tokens = max(1_000, int(max_output_tokens))
        self.journal = JournalStore(record.knowledge_root / "journal.jsonl")
        self.knowledge = KnowledgeStore(record.knowledge_root)
        self.state_path = record.knowledge_root / "librarian.json"
        self._session_turns: dict[str, list[dict[str, Any]]] = {}

    def _load_state(self) -> dict[str, Any]:
        if not self.state_path.is_file():
            return {"last_journal_id": "", "runs": []}
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"last_journal_id": "", "runs": []}
        if not isinstance(data, dict):
            return {"last_journal_id": "", "runs": []}
        runs = data.get("runs")
        return {
            "last_journal_id": str(data.get("last_journal_id") or ""),
            "runs": runs if isinstance(runs, list) else [],
        }

    def _save_state(
        self,
        state: dict[str, Any],
        result: LibrarianResult,
        *,
        advance: bool,
        last_journal_id: str = "",
    ) -> None:
        runs = list(state.get("runs") or [])
        runs.append(
            {
                "run_id": result.run_id,
                "ts": _now(),
                "status": result.status,
                "processed_entries": result.processed_entries,
                "remaining_entries": result.remaining_entries,
                "wiki_created": result.wiki_created,
                "wiki_updated": result.wiki_updated,
                "wiki_skipped": result.wiki_skipped,
                "priors_created": result.priors_created,
                "priors_updated": result.priors_updated,
                "priors_skipped": result.priors_skipped,
                "usage": result.usage,
                "warnings": result.warnings,
                "notes": result.notes,
                "error": result.error,
                "model": self.model_alias,
            }
        )
        payload = {
            "last_journal_id": (
                last_journal_id
                if advance
                else str(state.get("last_journal_id") or "")
            ),
            "updated_at": _now(),
            "runs": runs[-20:],
        }
        write_json_atomic(self.state_path, payload)

    def _build_sources(
        self,
        entries: list[JournalEntry],
    ) -> tuple[list[SourceContext], dict[str, list[str]], set[str]]:
        sources: list[SourceContext] = []
        by_key: dict[tuple[int, int, int], str] = {}
        entry_sources: dict[str, list[str]] = {}
        starved: set[str] = set()
        total_chars = 0
        budget_hit = False
        for entry in entries:
            ids: list[str] = []
            for citation in entry.citations:
                if budget_hit:
                    break
                try:
                    chapter = int(citation.get("chapter", 0) or 0)
                    line = int(citation.get("line", 0) or 0)
                except (TypeError, ValueError):
                    continue
                if chapter <= 0 or line <= 0:
                    continue
                try:
                    section = self.book.section(chapter)
                    lines = self.book.lines(section)
                except (KeyError, OSError):
                    continue
                if line > len(lines):
                    continue
                start = max(1, line - 3)
                end = min(len(lines), line + 3)
                key = (chapter, start, end)
                source_id = by_key.get(key)
                if source_id is None:
                    try:
                        text = self.book.read(
                            chapter,
                            start=start,
                            end=end,
                            max_lines=7,
                            max_chars=1200,
                        ).get("text", "")
                    except (KeyError, OSError):
                        continue
                    if not text:
                        continue
                    if sources and total_chars + len(text) > self.max_source_chars:
                        budget_hit = True
                        break
                    source_id = f"S{len(sources) + 1}"
                    quote = _clip(
                        citation.get("text")
                        or citation.get("title")
                        or lines[line - 1],
                        500,
                    )
                    sources.append(
                        SourceContext(
                            id=source_id,
                            chapter=chapter,
                            start=start,
                            end=end,
                            quote=quote,
                            text=text,
                        )
                    )
                    by_key[key] = source_id
                    total_chars += len(text)
                if source_id not in ids:
                    ids.append(source_id)
            if ids:
                entry_sources[entry.id] = ids
            elif entry.citations and budget_hit:
                starved.add(entry.id)
        return sources, entry_sources, starved

    def _answer_for(self, entry: JournalEntry) -> str:
        if not entry.answer_truncated:
            return entry.answer_excerpt
        turns = self._session_turns.get(entry.session_id)
        if turns is None:
            path = self.record.sessions_dir / f"{entry.session_id}.jsonl"
            if not path.is_file():
                self._session_turns[entry.session_id] = []
                return entry.answer_excerpt
            turns = _read_legacy_turns(path)
            self._session_turns[entry.session_id] = turns
        index = max(0, int(entry.turn) - 1)
        if index >= len(turns):
            return entry.answer_excerpt
        answer = str(turns[index].get("answer", "") or "")
        return answer or entry.answer_excerpt

    def _build_messages(
        self,
        entries: list[JournalEntry],
        sources: list[SourceContext],
        entry_sources: dict[str, list[str]],
    ) -> list[dict[str, str]]:
        lines: list[str] = ["[Journal]"]
        for entry in entries:
            source_ids = entry_sources.get(entry.id, [])
            lines.append(
                f"[{entry.id}] session={entry.session_id} "
                f"turn={entry.turn} status={entry.status}"
            )
            lines.append(f"问：{_clip(entry.question, 800)}")
            answer = self._answer_for(entry)
            if answer:
                clipped = _clip(answer, MAX_ANSWER_PROMPT_CHARS)
                if len(answer) > MAX_ANSWER_PROMPT_CHARS:
                    clipped += "…[完整回答见会话]"
                lines.append(f"答：{clipped}")
            lines.append(
                "来源：" + (", ".join(source_ids) if source_ids else "无")
            )
            if entry.error:
                lines.append(f"错误：{_clip(entry.error, 200)}")
            lines.append("")
        lines.append("[原文片段]")
        for source in sources:
            lines.append(
                f"[{source.id}] 第 {source.chapter} 章 "
                f"第 {source.start}-{source.end} 行"
            )
            lines.append(source.text)
            lines.append("")
        active_wiki = self.knowledge.wiki.digest(
            limit=20,
            max_chars=2_000,
        )
        lines.append("[现有 active Wiki]")
        lines.append(active_wiki or "无")
        lines.append("")
        active_prior = self.knowledge.priors.active(self.record.id)
        lines.append("[现有 active 阅读先验]")
        lines.append(active_prior.content if active_prior else "无")
        lines.append("")
        lines.append("请只输出 JSON，不要 Markdown。")
        return [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": "\n".join(lines)},
        ]

    def _build_verify_messages(
        self,
        items: list[Any],
        sources_by_id: dict[str, SourceContext],
    ) -> list[dict[str, str]]:
        used_ids: list[str] = []
        candidate_lines: list[str] = ["[候选 Wiki]"]
        for index, item in enumerate(items[:MAX_WIKI_ITEMS]):
            if not isinstance(item, dict):
                continue
            page = _clip(item.get("page"), 120)
            claim = _clip(item.get("claim"), 800)
            raw_ids = item.get("source_ids")
            ids = [
                str(raw_id)
                for raw_id in raw_ids
                if isinstance(raw_ids, list)
                and str(raw_id) in sources_by_id
            ] if isinstance(raw_ids, list) else []
            for source_id in ids:
                if source_id not in used_ids:
                    used_ids.append(source_id)
            candidate_lines.append(
                f"[C{index}] page={page or '?'} claim={claim or '?'}"
            )
            candidate_lines.append(
                "来源：" + (", ".join(ids) if ids else "无")
            )
            candidate_lines.append("")
        candidate_lines.append("[原文片段]")
        for source_id in used_ids:
            source = sources_by_id[source_id]
            candidate_lines.append(
                f"[{source_id}] 第 {source.chapter} 章 "
                f"第 {source.start}-{source.end} 行"
            )
            candidate_lines.append(source.text)
            candidate_lines.append("")
        candidate_lines.append("请逐条核对，只输出 JSON。")
        return [
            {"role": "system", "content": _VERIFY_PROMPT},
            {"role": "user", "content": "\n".join(candidate_lines)},
        ]

    def _verify_wiki(
        self,
        items: list[Any],
        sources_by_id: dict[str, SourceContext],
        usage: Usage,
    ) -> dict[int, dict[str, Any]]:
        has_source = any(
            isinstance(item, dict)
            and isinstance(item.get("source_ids"), list)
            and any(str(raw_id) in sources_by_id for raw_id in item["source_ids"])
            for item in items[:MAX_WIKI_ITEMS]
        )
        if not has_source:
            return {}
        messages = self._build_verify_messages(items, sources_by_id)
        data = self._load_payload(messages, usage)
        raw_results = data.get("results")
        if not isinstance(raw_results, list):
            raise ValueError("verifier 输出缺少 results 数组")
        results: dict[int, dict[str, Any]] = {}
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            try:
                index = int(item.get("index"))
            except (TypeError, ValueError):
                continue
            results[index] = item
        return results

    def _filter_wiki(
        self,
        payload: dict[str, Any],
        sources_by_id: dict[str, SourceContext],
        usage: Usage,
        result: LibrarianResult,
    ) -> None:
        raw_items = payload.get("wiki", [])
        if raw_items is None:
            payload["wiki"] = []
            return
        if not isinstance(raw_items, list):
            raise ValueError("wiki 字段必须是数组")
        if not raw_items:
            return
        verdicts = self._verify_wiki(raw_items, sources_by_id, usage)
        kept: list[Any] = []
        for index, item in enumerate(raw_items):
            if not isinstance(item, dict):
                continue
            verdict = verdicts.get(index)
            if verdict is None:
                _append_warning(
                    result.warnings,
                    f"Wiki 候选 {index} 没有得到核对结果，已跳过",
                )
                result.wiki_skipped += 1
                continue
            supported = verdict.get("supported")
            if supported is True or str(supported).lower() == "true":
                pass
            elif str(supported).lower() == "uncertain":
                item["confidence"] = "low"
                _append_warning(
                    result.warnings,
                    f"Wiki 候选 {index} 核对为 uncertain，已降为 low",
                )
            else:
                reason = _clip(verdict.get("reason"), 200)
                _append_warning(
                    result.warnings,
                    f"Wiki 候选 {index} 未被原文支持，已跳过：{reason}",
                )
                result.wiki_skipped += 1
                continue
            corrected = _clip(verdict.get("corrected_claim"), 800)
            if corrected:
                item["claim"] = corrected
            kept.append(item)
        payload["wiki"] = kept

    def _call_llm(
        self,
        messages: list[dict[str, str]],
        usage: Usage,
    ) -> str:
        response = self.client.chat(
            messages,
            temperature=0.2,
            max_tokens=self.max_output_tokens,
        )
        usage.add(response)
        return response.content

    def _load_payload(
        self,
        messages: list[dict[str, str]],
        usage: Usage,
    ) -> dict[str, Any]:
        content = self._call_llm(messages, usage)
        try:
            return _parse_json(content)
        except (ValueError, json.JSONDecodeError) as exc:
            retry_messages = [
                *messages,
                {"role": "assistant", "content": content},
                {
                    "role": "user",
                    "content": (
                        "上一次输出不是合法 JSON。请重新输出，"
                        "只输出一个 JSON 对象，不要 Markdown，不要解释。"
                    ),
                },
            ]
            content = self._call_llm(retry_messages, usage)
            try:
                return _parse_json(content)
            except (ValueError, json.JSONDecodeError) as retry_exc:
                raise ValueError(
                    f"模型两次都没有输出合法 JSON：{retry_exc}"
                ) from exc

    def _apply_wiki(
        self,
        item: dict[str, Any],
        sources_by_id: dict[str, SourceContext],
        result: LibrarianResult,
    ) -> None:
        page = _clip(item.get("page"), 120)
        claim = _clip(item.get("claim"), 800)
        if not page or not claim:
            _append_warning(result.warnings, "Wiki 条目缺少 page/claim，已跳过")
            result.wiki_skipped += 1
            return
        raw_ids = item.get("source_ids")
        if not isinstance(raw_ids, list):
            _append_warning(result.warnings, f"Wiki {page} 缺少 source_ids，已跳过")
            result.wiki_skipped += 1
            return
        sources: list[dict[str, Any]] = []
        seen: set[tuple[int, int, int]] = set()
        for raw_id in raw_ids:
            source = sources_by_id.get(str(raw_id))
            if source is None:
                _append_warning(
                    result.warnings,
                    f"Wiki {page} 使用了未知来源 {raw_id}，已忽略",
                )
                continue
            key = (source.chapter, source.start, source.end)
            if key in seen:
                continue
            seen.add(key)
            sources.append(
                {
                    "chapter": source.chapter,
                    "start": source.start,
                    "end": source.end,
                    "quote": source.quote,
                }
            )
        if not sources:
            _append_warning(result.warnings, f"Wiki {page} 没有可用来源，已跳过")
            result.wiki_skipped += 1
            return
        confidence = _confidence(item.get("confidence"))
        entry_id = _stable_id("wiki", self.record.id, page, claim)
        existing = self.knowledge.wiki.current(entry_id)
        entry = WikiEntry(
            id=entry_id,
            book_id=self.record.id,
            page=page,
            claim=claim,
            sources=sources,
            status="candidate",
            confidence=confidence,
            created_by="librarian",
        )
        try:
            if existing is None:
                self.knowledge.wiki.create(entry)
                result.wiki_created += 1
            elif existing.status == "candidate":
                self.knowledge.wiki.upsert_candidate(entry)
                result.wiki_updated += 1
            else:
                _append_warning(
                    result.warnings,
                    f"Wiki {page} 已存在且状态为 {existing.status}，已跳过",
                )
                result.wiki_skipped += 1
        except (ValueError, KeyError) as exc:
            _append_warning(
                result.warnings,
                f"Wiki {page} 写入失败：{exc}",
            )
            result.wiki_skipped += 1

    def _apply_prior(
        self,
        item: dict[str, Any],
        sources_by_id: dict[str, SourceContext],
        result: LibrarianResult,
    ) -> None:
        content = " ".join(str(item.get("content") or "").split())
        if not content:
            _append_warning(result.warnings, "阅读先验内容为空，已跳过")
            result.priors_skipped += 1
            return
        if len(content) > 800:
            _append_warning(
                result.warnings,
                f"阅读先验 {len(content)} 字，超过 800 字上限，已跳过",
            )
            result.priors_skipped += 1
            return
        raw_ids = item.get("evidence_source_ids")
        if not isinstance(raw_ids, list):
            _append_warning(result.warnings, "阅读先验缺少 evidence_source_ids，已跳过")
            result.priors_skipped += 1
            return
        evidence_ids: list[str] = []
        for raw_id in raw_ids:
            source = sources_by_id.get(str(raw_id))
            if source is None:
                _append_warning(
                    result.warnings,
                    f"阅读先验使用了未知来源 {raw_id}，已忽略",
                )
                continue
            evidence = (
                f"source:{source.chapter}:{source.start}-{source.end}"
            )
            if evidence not in evidence_ids:
                evidence_ids.append(evidence)
        if not evidence_ids:
            _append_warning(result.warnings, "阅读先验没有可用来源，已跳过")
            result.priors_skipped += 1
            return
        confidence = _confidence(item.get("confidence"))
        prior_id = _stable_id("prior", self.record.id, content)
        existing = self.knowledge.priors.current(prior_id)
        prior = PriorVersion(
            id=prior_id,
            book_id=self.record.id,
            content=content,
            status="candidate",
            confidence=confidence,
            evidence_ids=evidence_ids,
            parent_id=str(item.get("parent_id") or "") or None,
        )
        try:
            if existing is None:
                self.knowledge.priors.create(prior)
                result.priors_created += 1
            elif existing.status == "candidate":
                self.knowledge.priors.upsert_candidate(prior)
                result.priors_updated += 1
            else:
                _append_warning(
                    result.warnings,
                    f"阅读先验已存在且状态为 {existing.status}，已跳过",
                )
                result.priors_skipped += 1
        except (ValueError, KeyError) as exc:
            _append_warning(
                result.warnings,
                f"阅读先验写入失败：{exc}",
            )
            result.priors_skipped += 1

    def _apply_payload(
        self,
        data: dict[str, Any],
        sources: list[SourceContext],
        result: LibrarianResult,
    ) -> None:
        wiki_items = data.get("wiki", [])
        prior_items = data.get("priors", [])
        if wiki_items is None:
            wiki_items = []
        if prior_items is None:
            prior_items = []
        if not isinstance(wiki_items, list):
            raise ValueError("wiki 字段必须是数组")
        if not isinstance(prior_items, list):
            raise ValueError("priors 字段必须是数组")
        result.notes = _clip(data.get("notes"), 500)
        sources_by_id = {source.id: source for source in sources}
        for item in wiki_items[:MAX_WIKI_ITEMS]:
            if not isinstance(item, dict):
                _append_warning(result.warnings, "Wiki 条目不是对象，已跳过")
                result.wiki_skipped += 1
                continue
            self._apply_wiki(item, sources_by_id, result)
        for item in prior_items[:MAX_PRIOR_ITEMS]:
            if not isinstance(item, dict):
                _append_warning(result.warnings, "阅读先验条目不是对象，已跳过")
                result.priors_skipped += 1
                continue
            self._apply_prior(item, sources_by_id, result)

    def run(
        self,
        *,
        max_entries: int | None = None,
        dry_run: bool = False,
    ) -> LibrarianResult:
        run_id = uuid.uuid4().hex[:12]
        limit = self.max_entries if max_entries is None else max(1, int(max_entries))
        state = self._load_state()
        usage = Usage()
        result = LibrarianResult(status="noop", run_id=run_id)
        try:
            cursor = str(state.get("last_journal_id") or "") or None
            new_entries = self.journal.since(cursor)
            if not new_entries:
                result.warnings.append("没有新的 Journal 记录")
                return result
            batch = new_entries[:limit]
            result.processed_entries = len(batch)
            result.remaining_entries = max(0, len(new_entries) - len(batch))
            eligible = [
                entry
                for entry in batch
                if entry.status in ("ok", "ask", "refused") and entry.question
            ]
            current_fingerprint = str(
                getattr(self.record, "corpus_fingerprint", "") or ""
            )
            if current_fingerprint:
                unknown_ids = {
                    entry.id
                    for entry in eligible
                    if not entry.corpus_fingerprint
                }
                if unknown_ids:
                    result.unverified_entries = len(unknown_ids)
                    warning = (
                        f"{len(unknown_ids)} 条 Journal 没有语料指纹，"
                        "按旧数据继续（来源不可校验）；如语料已替换请先重建"
                    )
                    result.warnings.append(_clip(warning, 300))
                    log.warning(
                        "librarian: %d journal entr(ies) lack a corpus "
                        "fingerprint; continuing in degraded mode",
                        len(unknown_ids),
                    )
                stale_ids = {
                    entry.id
                    for entry in eligible
                    if entry.corpus_fingerprint
                    and entry.corpus_fingerprint != current_fingerprint
                }
                if stale_ids:
                    _append_warning(
                        result.warnings,
                        f"{len(stale_ids)} 条 Journal 的语料指纹与当前书不一致，"
                        "引用坐标已失效，已跳过",
                    )
                    eligible = [
                        entry for entry in eligible if entry.id not in stale_ids
                    ]
            if not eligible:
                result.status = "noop"
                result.warnings.append("这一批 Journal 没有可抽取的成功问答")
                self._save_state(
                    state,
                    result,
                    advance=True,
                    last_journal_id=batch[-1].id,
                )
                return result
            sources, entry_sources, starved = self._build_sources(eligible)
            selected_batch = batch
            if starved:
                first_starved = next(
                    (
                        index
                        for index, entry in enumerate(batch)
                        if entry.id in starved
                    ),
                    None,
                )
                if first_starved == 0:
                    result.status = "noop"
                    result.warnings.append(
                        "原文来源预算不足，未推进 Journal 游标；下次重试"
                    )
                    self._save_state(state, result, advance=False)
                    return result
                if first_starved is not None:
                    selected_batch = batch[:first_starved]
                    result.remaining_entries = max(
                        0, len(new_entries) - len(selected_batch)
                    )
                    _append_warning(
                        result.warnings,
                        f"{len(starved)} 条 Journal 来源预算不足，"
                        "已保留给下一次整理",
                    )
            selected_ids = {entry.id for entry in selected_batch}
            selected_eligible = [
                entry for entry in eligible if entry.id in selected_ids
            ]
            result.processed_entries = len(selected_batch)
            if not sources:
                result.status = "noop"
                result.warnings.append("这一批 Journal 没有可用的原文引用")
                self._save_state(
                    state,
                    result,
                    advance=bool(selected_batch),
                    last_journal_id=(
                        selected_batch[-1].id if selected_batch else ""
                    ),
                )
                return result
            messages = self._build_messages(
                selected_eligible, sources, entry_sources
            )
            if dry_run:
                result.status = "dry_run"
                result.prompt = "\n\n".join(
                    f"{message['role']}:\n{message['content']}"
                    for message in messages
                )
                result.warnings.append("dry-run：未调用 LLM，未写入任何数据")
                return result
            payload = self._load_payload(messages, usage)
            sources_by_id = {source.id: source for source in sources}
            self._filter_wiki(payload, sources_by_id, usage, result)
            self._apply_payload(payload, sources, result)
            result.status = "ok"
            result.usage = usage.as_dict()
            self._save_state(
                state,
                result,
                advance=bool(selected_batch),
                last_journal_id=(
                    selected_batch[-1].id if selected_batch else ""
                ),
            )
            return result
        except Exception as exc:
            result.status = "error"
            result.error = f"{type(exc).__name__}: {exc}"[:500]
            result.usage = usage.as_dict()
            try:
                self._save_state(
                    state,
                    result,
                    advance=False,
                )
            except Exception:
                result.warnings.append("失败状态也没有写入 librarian.json")
            return result


def _default_library_root() -> Path:
    raw = os.environ.get("BOOKFRIEND_LIBRARY_ROOT", "").strip()
    if raw:
        return Path(raw).expanduser()
    return PROJECT_ROOT / "data" / "library"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="手动整理一本书的 Journal，生成候选 Wiki / 阅读先验。"
    )
    parser.add_argument("--book", required=True, help="book_id")
    parser.add_argument(
        "--library-root",
        default=str(_default_library_root()),
        help="书库根目录",
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("BOOKFRIEND_MODEL", "mimo-flash"),
        help="模型别名",
    )
    parser.add_argument(
        "--max-entries",
        type=int,
        default=MAX_BATCH_ENTRIES,
        help="本次最多处理多少条 Journal",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只构建 prompt，不调用 LLM，不写数据",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    load_env()
    args = build_parser().parse_args(argv)
    library = Library(Path(args.library_root).expanduser())
    record = library.get(args.book)
    if record is None:
        print(f"找不到书：{args.book}", file=sys.stderr)
        return 2
    model = get_model(args.model)
    provider = get_provider_config(model.provider)
    if not args.dry_run and not provider.api_key:
        print(f"{provider.name} 没有配置 API key", file=sys.stderr)
        return 2
    book = record.book(library.root)
    client = None if args.dry_run else make_client(provider, model)
    runner = LibrarianRunner(
        book,
        record,
        client,
        model_alias=args.model,
        max_entries=args.max_entries,
    )
    result = runner.run(max_entries=args.max_entries, dry_run=args.dry_run)
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    return 0 if result.status in ("ok", "noop", "dry_run") else 1


if __name__ == "__main__":
    raise SystemExit(main())
