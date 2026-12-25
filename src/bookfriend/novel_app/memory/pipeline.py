from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Mapping, Sequence

from ...harness.memory.kernel import (
    apply_evidence_scores,
    build_search_text,
    clamp,
    content_hash_for,
    hash_text,
    normalise_text,
    source_weight,
)
from ...harness.memory.ports import ChatClient, Embedder, MemoryStore
from ...harness.memory.replay import item_from_dict
from ...harness.memory.types import (
    EvidenceRecord,
    MemoryFilter,
    MemoryItem,
    MemoryLink,
    MemoryJob,
)
from ...harness.session.events import derive_event_message, message_text
from .config import MemoryConfig
from .parsing import extract_json_object
from .prompts import (
    EXTRACTION_SYSTEM_PROMPT,
    MERGE_SYSTEM_PROMPT,
    REFLECTION_SYSTEM_PROMPT,
    SUMMARY_SYSTEM_PROMPT,
    build_extraction_user_payload,
    build_merge_user_payload,
    build_reflection_user_payload,
    build_summary_user_payload,
)

log = logging.getLogger(__name__)

_FACT_TYPES = {
    "preference",
    "habit",
    "opinion",
    "reading_state",
    "event",
    "relationship_observation",
    "context",
}
_SUBJECTS = {"reader", "companion", "relationship", "conversation"}
_EPISTEMIC = {"reported", "observed", "inferred", "evaluative"}
_REFERENCE_ALLOWED = {"session_user"}
_READER_MARKERS = ("读者", "用户", "对方", "觉得", "认为", "喜欢", "偏好", "希望", "不想", "想聊", "想继续")
_CANON_CUES = (
    "原著",
    "书中",
    "小说中",
    "人物设定",
    "世界观",
    "婚约",
    "身世",
    "武功",
    "门派",
    "掌门",
    "帮主",
    "结局是",
    "青梅竹马",
    "未婚妻",
    "未婚夫",
)
_CANON_RELATION_RE = re.compile(
    r"(?:^|[，。；、\s])[^，。；\s]{2,12}(?:与|和|跟)[^，。；\s]{2,12}"
    r"(?:有|是|结|立下|定下|成为|同属|来自|生下)"
    r"|[^，。；\s]{2,12}(?:是|乃)[^，。；\s]{2,12}(?:的)?"
    r"(?:父亲|母亲|女儿|儿子|妻子|丈夫|师父|徒弟|弟子|掌门|帮主|公主|王子|将军|传人)"
)


def _looks_like_canon_claim(content: str) -> bool:
    text = normalise_text(content)
    if not text:
        return False
    if any(marker in text for marker in _READER_MARKERS):
        return False
    if any(cue in text for cue in _CANON_CUES):
        return True
    return bool(_CANON_RELATION_RE.search(text))


def _evidence_to_payload(record: EvidenceRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "memory_id": record.memory_id,
        "stance": record.stance,
        "source_type": record.source_type,
        "session_id": record.session_id,
        "event_seq": record.event_seq,
        "speaker_role": record.speaker_role,
        "excerpt": record.excerpt,
        "excerpt_hash": record.excerpt_hash,
        "weight": record.weight,
        "observed_at": record.observed_at,
        "note": record.note,
    }


def _evidence_from_payload(payload: Any) -> EvidenceRecord | None:
    if not isinstance(payload, Mapping):
        return None
    return EvidenceRecord(
        id=str(payload.get("id") or ""),
        memory_id=str(payload.get("memory_id") or ""),
        stance=str(payload.get("stance") or "support"),
        source_type=str(payload.get("source_type") or "session_user"),
        session_id=payload.get("session_id") if isinstance(payload.get("session_id"), str) else None,
        event_seq=payload.get("event_seq") if isinstance(payload.get("event_seq"), int) else None,
        speaker_role=payload.get("speaker_role") if isinstance(payload.get("speaker_role"), str) else None,
        excerpt=payload.get("excerpt") if isinstance(payload.get("excerpt"), str) else None,
        excerpt_hash=payload.get("excerpt_hash") if isinstance(payload.get("excerpt_hash"), str) else None,
        weight=float(payload.get("weight") or 0.5),
        observed_at=float(payload.get("observed_at") or 0.0),
        note=payload.get("note") if isinstance(payload.get("note"), str) else None,
    )


def _same_evidence(left: EvidenceRecord, right: EvidenceRecord) -> bool:
    return (
        left.stance == right.stance
        and left.source_type == right.source_type
        and left.session_id == right.session_id
        and left.event_seq == right.event_seq
        and left.speaker_role == right.speaker_role
        and left.excerpt_hash == right.excerpt_hash
        and left.excerpt == right.excerpt
        and left.note == right.note
    )
@dataclass(frozen=True)
class TurnSpan:
    turn: int
    start_seq: int
    end_seq: int


def _reason_kind(event: Any) -> str:
    data = getattr(event, "data", {}) or {}
    reason = data.get("reason")
    if isinstance(reason, Mapping):
        value = reason.get("kind")
        return str(value) if value is not None else ""
    return str(reason or "")


def completed_turn_spans(events: Sequence[Any]) -> list[TurnSpan]:
    spans: list[TurnSpan] = []
    current_start: int | None = None
    current_turn = 0
    for event in events:
        event_type = getattr(event, "type", "")
        data = getattr(event, "data", {}) or {}
        if event_type == "turn/start":
            current_start = int(getattr(event, "seq", 0))
            current_turn = int(data.get("turn", 0) or 0)
        elif event_type == "turn/end":
            if _reason_kind(event) == "completed":
                start = current_start if current_start is not None else 0
                spans.append(
                    TurnSpan(
                        turn=current_turn,
                        start_seq=start,
                        end_seq=int(getattr(event, "seq", 0)),
                    )
                )
            current_start = None
    return spans


def turn_transcript(
    events: Sequence[Any],
    span: TurnSpan,
    *,
    max_message_tokens: int = 700,
) -> list[dict[str, Any]]:
    from ...harness.memory.kernel import trim_text

    transcript: list[dict[str, Any]] = []
    for event in events:
        seq = int(getattr(event, "seq", -1))
        if seq < span.start_seq or seq > span.end_seq:
            continue
        event_type = getattr(event, "type", "")
        if event_type not in {"user/message", "assistant/message"}:
            continue
        message = derive_event_message(event)
        text = message_text(message).strip()
        if not text:
            continue
        if event_type == "user/message" and text.lstrip().startswith("<system-reminder>"):
            continue
        role = "user" if event_type == "user/message" else "assistant"
        transcript.append(
            {
                "event_seq": seq,
                "role": role,
                "text": trim_text(text, max_message_tokens),
                "time": (int(getattr(event, "time", 0) or 0)) / 1000.0,
            }
        )
    return transcript


class MemoryPipeline:
    def __init__(
        self,
        config: MemoryConfig,
        store: MemoryStore,
        chat_client: ChatClient,
        *,
        embedder: Embedder | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self.store = store
        self.chat_client = chat_client
        self.embedder = embedder
        self.clock = clock
        self._session_reader: Callable[[str], tuple[dict[str, Any], list[Any]]] | None = None
        self._session_lister: Callable[[], list[str]] | None = None
        self._inbox: set[str] = set()
        self._inbox_lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._backfilled = False
        self._worker_id = f"memory-worker-{uuid.uuid4().hex[:8]}"

    def _now(self) -> float:
        return float(self.clock())

    def set_session_source(
        self,
        reader: Callable[[str], tuple[dict[str, Any], list[Any]]],
        lister: Callable[[], list[str]] | None = None,
    ) -> None:
        self._session_reader = reader
        self._session_lister = lister

    def start(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._stop.clear()
        self._worker = threading.Thread(
            target=self._run,
            name="bookfriend-memory-worker",
            daemon=True,
        )
        self._worker.start()

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        worker = self._worker
        if worker is not None and worker.is_alive():
            worker.join(timeout=10.0)
        self._worker = None
        try:
            self.store.close()
        except Exception:
            log.warning("closing memory store failed", exc_info=True)

    def notify_session(self, session_id: str) -> None:
        with self._inbox_lock:
            self._inbox.add(session_id)
        self._wake.set()

    def notify_events(self, session_id: str, events: Sequence[Any]) -> None:
        if any(getattr(event, "type", "") in {"turn/end", "session/end-seed"} for event in events):
            self.notify_session(session_id)

    def notify_deleted_session(self, session_id: str) -> None:
        try:
            self.store.enqueue_job(
                "session_cleanup",
                {"session_id": session_id},
                idempotency_key=f"session_cleanup:{session_id}",
                max_attempts=self.config.job_max_attempts,
            )
        except Exception:
            log.warning("enqueueing session cleanup failed", exc_info=True)
        self._wake.set()

    def _drain_inbox(self) -> None:
        with self._inbox_lock:
            items = list(self._inbox)
            self._inbox.clear()
        for session_id in items:
            if self._stop.is_set():
                return
            try:
                self.scan_session(session_id)
            except Exception:
                log.warning("memory scan failed for session %s", session_id, exc_info=True)

    def _read_session(self, session_id: str) -> tuple[dict[str, Any], list[Any]] | None:
        if self._session_reader is None:
            return None
        try:
            metadata, events = self._session_reader(session_id)
        except Exception:
            return None
        return dict(metadata or {}), list(events or ())

    def scan_session(self, session_id: str) -> int:
        loaded = self._read_session(session_id)
        if loaded is None:
            return 0
        metadata, events = loaded
        book_id = metadata.get("bookId")
        book_id = str(book_id).strip() if isinstance(book_id, str) and book_id.strip() else None
        count = 0
        for span in completed_turn_spans(events):
            transcript = turn_transcript(events, span)
            if not any(entry["role"] == "user" for entry in transcript):
                continue
            payload = {
                "session_id": session_id,
                "book_id": book_id,
                "turn": span.turn,
                "start_seq": span.start_seq,
                "end_seq": span.end_seq,
            }
            job, created = self.store.enqueue_job(
                "extract_turn",
                payload,
                idempotency_key=f"extract:{session_id}:{span.end_seq}",
                max_attempts=self.config.job_max_attempts,
            )
            if created:
                count += 1
        return count

    def scan_all_sessions(self) -> None:
        if self._session_lister is None:
            return
        try:
            session_ids = list(self._session_lister())
        except Exception:
            log.warning("memory session lister failed", exc_info=True)
            return
        for session_id in session_ids:
            if self._stop.is_set():
                return
            try:
                self.scan_session(session_id)
            except Exception:
                log.warning("memory backfill scan failed for %s", session_id, exc_info=True)

    def _schedule_daily_jobs(self) -> None:
        now = self._now()
        day = time.strftime("%Y%m%d", time.localtime(now))
        for job_type in ("decay_scan", "backfill_embeddings"):
            try:
                self.store.enqueue_job(
                    job_type,
                    {"day": day},
                    idempotency_key=f"{job_type}:{day}",
                    max_attempts=self.config.job_max_attempts,
                )
            except Exception:
                log.warning("enqueueing maintenance job %s failed", job_type, exc_info=True)

    def _run(self) -> None:
        if self._session_lister is not None and not self._backfilled:
            self._backfilled = True
            self.scan_all_sessions()
        self._schedule_daily_jobs()
        while not self._stop.is_set():
            try:
                self._drain_inbox()
                self.process_jobs(limit=8)
            except Exception:
                log.warning("memory worker loop error", exc_info=True)
            self._wake.wait(self.config.worker_poll_s)
            self._wake.clear()
        try:
            self._drain_inbox()
            self.process_jobs(limit=32)
        except Exception:
            log.warning("memory worker shutdown drain error", exc_info=True)

    def process_jobs(self, *, limit: int = 10) -> int:
        processed = 0
        while processed < limit:
            job = self.store.claim_job(
                self._worker_id, lease_seconds=self.config.worker_lease_s
            )
            if job is None:
                break
            self.process_job(job)
            processed += 1
        return processed

    def process_job(self, job: MemoryJob) -> None:
        try:
            self._dispatch(job)
        except Exception as exc:  # noqa: BLE001 - background failure is isolated
            log.warning("memory job failed: %s", job.job_type, exc_info=True)
            try:
                self.store.fail_job(job.id, f"{type(exc).__name__}: {exc}")
            except Exception:
                log.warning("recording memory job failure failed", exc_info=True)
        else:
            try:
                self.store.complete_job(job.id)
            except Exception:
                log.warning("marking memory job complete failed", exc_info=True)

    def _dispatch(self, job: MemoryJob) -> None:
        if job.job_type == "extract_turn":
            self._handle_extract_turn(job.payload)
        elif job.job_type == "reflect_batch":
            self._handle_reflect_batch(job.payload)
        elif job.job_type == "summarize_episodes":
            self._handle_summarize_episodes(job.payload)
        elif job.job_type == "embed_item":
            self._handle_embed_item(job.payload)
        elif job.job_type == "promote_reflection":
            self._handle_promote_reflection(job.payload)
        elif job.job_type == "merge_decision":
            self._handle_merge_decision(job.payload)
        elif job.job_type == "decay_scan":
            self._handle_decay_scan(job.payload)
        elif job.job_type == "backfill_embeddings":
            self._handle_backfill_embeddings(job.payload)
        elif job.job_type == "session_cleanup":
            self._handle_session_cleanup(job.payload)
        else:
            return

    def _complete_json(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int,
        purpose: str,
    ) -> dict[str, Any]:
        text = self.chat_client.complete(
            system,
            user,
            max_tokens=max_tokens,
            timeout=self.config.llm_timeout_s,
            purpose=purpose,
        )
        parsed = extract_json_object(text)
        if parsed is not None:
            return parsed
        retry = self.chat_client.complete(
            system,
            user + "\n\n上一次输出无法解析为 JSON。请只返回严格 JSON 对象，不要代码围栏或解释。",
            max_tokens=max_tokens,
            timeout=self.config.llm_timeout_s,
            purpose=f"{purpose}_repair",
        )
        parsed = extract_json_object(retry)
        if parsed is None:
            raise ValueError(f"{purpose} output was not valid JSON")
        return parsed

    def _scope_for(self, book_id: str | None) -> tuple[str, str | None]:
        if book_id:
            return "book", book_id
        return "global", None

    def _new_item(
        self,
        *,
        kind: str,
        scope_kind: str,
        book_id: str | None,
        origin_session_id: str | None,
        subject: str,
        content: str,
        fact_type: str | None = None,
        title: str = "",
        details: Mapping[str, Any] | None = None,
        status: str = "candidate",
        source_type: str = "session_user",
        epistemic_type: str = "reported",
        importance: float = 0.5,
        confidence: float = 0.5,
        valence: float | None = None,
        arousal: float | None = None,
        event_time: float | None = None,
        supersedes_id: str | None = None,
    ) -> MemoryItem:
        now = self._now()
        content = trim_content(normalise_text(content), self.config.max_content_chars)
        title = trim_content(normalise_text(title), 120)
        details_dict = dict(details or {})
        kind = kind
        item = MemoryItem(
            id=str(uuid.uuid4()),
            kind=kind,
            fact_type=fact_type,
            scope_kind=scope_kind,
            book_id=book_id,
            origin_session_id=origin_session_id,
            subject=subject,
            title=title,
            content=content,
            details=details_dict,
            status=status,
            source_type=source_type,
            epistemic_type=epistemic_type,
            importance=clamp(importance),
            confidence=clamp(confidence),
            valence=None if valence is None else clamp(valence, -1.0, 1.0),
            arousal=None if arousal is None else clamp(arousal, 0.0, 1.0),
            event_time=event_time,
            created_at=now,
            updated_at=now,
            supersedes_id=supersedes_id,
            content_hash=content_hash_for(
                kind=kind,
                scope_kind=scope_kind,
                book_id=book_id,
                subject=subject,
                fact_type=fact_type,
                content=content,
            ),
            search_text=build_search_text(title, content, details_dict, fact_type),
        )
        return item

    def _validated_evidence(
        self,
        raw_evidence: Any,
        transcript_by_seq: Mapping[int, dict[str, Any]],
    ) -> list[EvidenceRecord]:
        records: list[EvidenceRecord] = []
        if not isinstance(raw_evidence, list):
            return records
        seen: set[tuple[int, str, str]] = set()
        for entry in raw_evidence[:8]:
            if not isinstance(entry, Mapping):
                continue
            seq = entry.get("event_seq")
            quote = entry.get("quote")
            if isinstance(seq, bool) or not isinstance(seq, int):
                continue
            message = transcript_by_seq.get(seq)
            if message is None or not isinstance(quote, str):
                continue
            clean_quote = normalise_text(quote)
            if not clean_quote:
                continue
            if clean_quote.lower() not in normalise_text(message["text"]).lower():
                continue
            role = message["role"]
            source_type = "session_user" if role == "user" else "session_assistant"
            stance = "support"
            key = (seq, clean_quote, source_type)
            if key in seen:
                continue
            seen.add(key)
            excerpt = trim_content(clean_quote, 300)
            records.append(
                EvidenceRecord(
                    memory_id="",
                    stance=stance,
                    source_type=source_type,
                    session_id=message.get("session_id"),
                    event_seq=seq,
                    speaker_role=role,
                    excerpt=excerpt,
                    excerpt_hash=content_hash_for(
                        kind="evidence",
                        scope_kind="global",
                        book_id=None,
                        subject="conversation",
                        fact_type=None,
                        content=excerpt,
                    ),
                    weight=source_weight(source_type, stance),
                    observed_at=float(message.get("time") or self._now()),
                )
            )
        return records

    def _evidence_for_transcript(
        self,
        raw: Any,
        transcript: Sequence[dict[str, Any]],
        session_id: str,
    ) -> list[EvidenceRecord]:
        enriched = []
        for entry in transcript:
            copy = dict(entry)
            copy.setdefault("session_id", session_id)
            enriched.append(copy)
        by_seq = {int(entry["event_seq"]): entry for entry in enriched}
        return self._validated_evidence(raw, by_seq)

    def _handle_extract_turn(self, payload: Mapping[str, Any]) -> None:
        session_id = str(payload.get("session_id") or "")
        if not session_id:
            return
        loaded = self._read_session(session_id)
        if loaded is None:
            return
        _, events = loaded
        span = TurnSpan(
            turn=int(payload.get("turn") or 0),
            start_seq=int(payload.get("start_seq") or 0),
            end_seq=int(payload.get("end_seq") or 0),
        )
        transcript = turn_transcript(events, span)
        if not any(entry["role"] == "user" for entry in transcript):
            return
        # The public transcript for the model does not expose timestamps or session ids.
        model_transcript = [
            {"event_seq": entry["event_seq"], "role": entry["role"], "text": entry["text"]}
            for entry in transcript
        ]
        book_id = payload.get("book_id")
        book_id = str(book_id) if isinstance(book_id, str) and book_id.strip() else None
        user_payload = build_extraction_user_payload(
            book_id=book_id,
            session_id=session_id,
            turn_index=int(payload.get("turn") or 0),
            transcript=model_transcript,
        )
        parsed = self._complete_json(
            EXTRACTION_SYSTEM_PROMPT,
            user_payload,
            max_tokens=self.config.extraction_max_tokens,
            purpose="memory_extract",
        )
        self._persist_extraction(
            parsed,
            session_id=session_id,
            book_id=book_id,
            transcript=transcript,
            turn=int(payload.get("turn") or 0),
        )

    def _persist_extraction(
        self,
        parsed: Mapping[str, Any],
        *,
        session_id: str,
        book_id: str | None,
        transcript: Sequence[dict[str, Any]],
        turn: int,
    ) -> None:
        scope_kind, scope_book = self._scope_for(book_id)
        created_items: list[MemoryItem] = []
        episode_created = False
        episode = parsed.get("episode")
        if isinstance(episode, Mapping):
            evidence = self._evidence_for_transcript(
                episode.get("evidence"), transcript, session_id
            )
            if evidence:
                summary = episode.get("summary")
                title = episode.get("title") or ""
                if (
                    isinstance(summary, str)
                    and normalise_text(summary)
                    and not _looks_like_canon_claim(str(summary))
                ):
                    source_type = evidence[0].source_type
                    event_time = episode.get("event_time")
                    event_ts = self._parse_event_time(event_time)
                    if event_ts is None:
                        event_ts = max(
                            (
                                float(entry.get("time") or self._now())
                                for entry in transcript
                            ),
                            default=self._now(),
                        )
                    item = self._new_item(
                        kind="episode",
                        scope_kind=scope_kind,
                        book_id=scope_book,
                        origin_session_id=session_id,
                        subject="conversation",
                        title=str(title),
                        content=str(summary),
                        details={"turn": turn},
                        status="active",
                        source_type=source_type,
                        epistemic_type="observed" if source_type == "session_user" else "assistant_disclosure",
                        importance=0.5,
                        confidence=0.6,
                        valence=_optional_float(episode.get("valence")),
                        arousal=_optional_float(episode.get("arousal")),
                        event_time=event_ts,
                    )
                    created = self._persist_candidate(item, evidence)
                    if created is not None:
                        created_items.append(created)
                        episode_created = True
        fact_count = 0
        for raw in parsed.get("facts") or []:
            if fact_count >= 6:
                break
            if not isinstance(raw, Mapping):
                continue
            content = raw.get("content")
            fact_type = raw.get("fact_type")
            subject = raw.get("subject")
            epistemic = raw.get("epistemic_type")
            if not isinstance(content, str) or not normalise_text(content):
                continue
            if fact_type not in _FACT_TYPES or subject not in _SUBJECTS or epistemic not in _EPISTEMIC:
                continue
            if subject == "reader" and epistemic == "assistant_disclosure":
                continue
            if subject == "reader" and epistemic in {
                "reported",
                "observed",
                "evaluative",
            } and _looks_like_canon_claim(str(content)):
                continue
            evidence = self._evidence_for_transcript(raw.get("evidence"), transcript, session_id)
            if not evidence:
                continue
            user_evidence = [e for e in evidence if e.speaker_role == "user"]
            if subject == "reader" and not user_evidence:
                continue
            source_type = "session_user" if user_evidence else "session_assistant"
            if source_type == "session_assistant" and subject == "reader":
                continue
            status = "active" if source_type == "session_user" and epistemic in {"reported", "observed", "evaluative"} else "pending"
            details: dict[str, Any] = {"turn": turn}
            if subject == "reader":
                details["attribution"] = "reader"
            item = self._new_item(
                kind="fact",
                fact_type=str(fact_type),
                scope_kind=scope_kind,
                book_id=scope_book,
                origin_session_id=session_id,
                subject=str(subject),
                content=str(content),
                status=status,
                source_type=source_type,
                epistemic_type=str(epistemic),
                importance=_optional_float(raw.get("importance")) or 0.5,
                confidence=_optional_float(raw.get("confidence")) or 0.5,
                valence=_optional_float(raw.get("valence")),
                arousal=_optional_float(raw.get("arousal")),
                event_time=max((float(e.get("time") or self._now()) for e in transcript), default=self._now()),
                details=details,
            )
            created = self._persist_candidate(item, evidence)
            if created is not None:
                created_items.append(created)
            fact_count += 1
        for raw in parsed.get("prospective") or []:
            if not isinstance(raw, Mapping):
                continue
            content = raw.get("content")
            if not isinstance(content, str) or not normalise_text(content):
                continue
            if _looks_like_canon_claim(str(content)):
                continue
            evidence = self._evidence_for_transcript(raw.get("evidence"), transcript, session_id)
            if not evidence or not any(e.speaker_role == "user" for e in evidence):
                continue
            trigger = raw.get("trigger")
            details = {"trigger": str(trigger) if trigger else "none", "turn": turn}
            due_at = raw.get("due_at")
            if isinstance(due_at, str) and due_at.strip():
                details["due_at"] = due_at.strip()
            item = self._new_item(
                kind="prospective",
                scope_kind=scope_kind,
                book_id=scope_book,
                origin_session_id=session_id,
                subject="reader",
                content=str(content),
                details=details,
                status="active",
                source_type="session_user",
                epistemic_type="reported",
                importance=0.7,
                confidence=0.8,
                event_time=max((float(e.get("time") or self._now()) for e in transcript), default=self._now()),
            )
            created = self._persist_candidate(item, evidence)
            if created is not None:
                created_items.append(created)
        affect = parsed.get("affect")
        if isinstance(affect, Mapping):
            summary = affect.get("summary")
            evidence = self._evidence_for_transcript(affect.get("evidence"), transcript, session_id)
            if (
                isinstance(summary, str)
                and normalise_text(summary)
                and evidence
                and any(e.speaker_role == "user" for e in evidence)
            ):
                item = self._new_item(
                    kind="affect",
                    scope_kind=scope_kind,
                    book_id=scope_book,
                    origin_session_id=session_id,
                    subject="reader",
                    content=str(summary),
                    details={
                        "turn": turn,
                        "ttl_days": self.config.affect_ttl_days,
                    },
                    status="active",
                    source_type="session_user",
                    epistemic_type="observed",
                    importance=0.4,
                    confidence=0.6,
                    valence=_optional_float(affect.get("valence")),
                    arousal=_optional_float(affect.get("arousal")),
                    event_time=max(
                        (float(e.get("time") or self._now()) for e in transcript),
                        default=self._now(),
                    ),
                )
                created = self._persist_candidate(item, evidence)
                if created is not None:
                    created_items.append(created)
        if any(item.kind == "fact" for item in created_items):
            self._maybe_enqueue_reflection(scope_kind=scope_kind, book_id=scope_book)
        if episode_created:
            self._maybe_enqueue_summary(scope_kind=scope_kind, book_id=scope_book)

    def _after_persist(self, item: MemoryItem) -> None:
        if item.kind == "fact":
            self._maybe_enqueue_reflection(
                scope_kind=item.scope_kind,
                book_id=item.book_id if item.scope_kind == "book" else None,
            )
        elif item.kind == "episode":
            self._maybe_enqueue_summary(
                scope_kind=item.scope_kind,
                book_id=item.book_id if item.scope_kind == "book" else None,
            )

    def _persist_candidate(
        self,
        item: MemoryItem,
        evidence: Sequence[EvidenceRecord],
        *,
        links: Sequence[MemoryLink] = (),
    ) -> MemoryItem | None:
        duplicate = self.store.find_duplicate(item)
        if duplicate is not None:
            self._merge_into(duplicate, evidence, merged_content=None)
            return duplicate
        if item.kind == "fact":
            similar = self.store.search_lexical(
                item.content,
                MemoryFilter(
                    scope_kinds=(item.scope_kind,),
                    book_id=item.book_id if item.scope_kind == "book" else None,
                    kinds=("fact",),
                    statuses=("active", "confirmed", "pending", "disputed"),
                    subject=item.subject,
                ),
                limit=5,
            )
            similar = [(candidate, score) for candidate, score in similar if candidate.id != item.id and score >= 0.45]
            if similar:
                self.store.enqueue_job(
                    "merge_decision",
                    {
                        "candidate": item.to_dict(),
                        "evidence": [_evidence_to_payload(record) for record in evidence],
                        "existing_ids": [candidate.id for candidate, _ in similar],
                    },
                    idempotency_key=f"merge:{item.id}",
                    max_attempts=self.config.job_max_attempts,
                )
                return None
        return self._create_scored_candidate(item, evidence, links=links)

    def _create_scored_candidate(
        self,
        item: MemoryItem,
        evidence: Sequence[EvidenceRecord],
        *,
        links: Sequence[MemoryLink] = (),
    ) -> MemoryItem:
        scored_item = item
        apply_evidence_scores(
            scored_item,
            evidence,
            now=self._now(),
            half_life_days=0.0,
            cap=9999.0,
        )
        scored_item.support_score = round(
            sum(source_weight(e.source_type, e.stance) for e in evidence if e.stance == "support"),
            6,
        )
        scored_item.challenge_score = round(
            sum(source_weight(e.source_type, e.stance) for e in evidence if e.stance == "challenge"),
            6,
        )
        scored_item.evidence_count = len(evidence)
        created = self.store.create_item(
            scored_item,
            evidence=evidence,
            links=links,
            event_type="item.created",
            actor="pipeline",
        )
        self._enqueue_embed(created)
        return created

    def _merge_into(
        self,
        target: MemoryItem,
        evidence: Sequence[EvidenceRecord],
        *,
        merged_content: str | None,
    ) -> MemoryItem:
        before = MemoryItem(**target.to_dict())
        with self.store.transaction():
            existing_rows = self.store.list_evidence(target.id)
            new_records: list[EvidenceRecord] = []
            for record in evidence:
                if any(_same_evidence(record, existing) for existing in existing_rows):
                    continue
                if any(_same_evidence(record, existing) for existing in new_records):
                    continue
                copy_record = EvidenceRecord(**record.__dict__)
                copy_record.memory_id = target.id
                copy_record.id = ""
                new_records.append(copy_record)
            rows = [*existing_rows, *new_records]
            apply_evidence_scores(
                target,
                rows,
                now=self._now(),
                half_life_days=self.config.retrieval_policy().evidence_half_life_days,
                cap=self.config.retrieval_policy().evidence_cap,
            )
            changed = False
            if merged_content and normalise_text(merged_content) and normalise_text(merged_content) != target.content:
                target.content = trim_content(normalise_text(merged_content), self.config.max_content_chars)
                target.content_hash = content_hash_for(
                    kind=target.kind,
                    scope_kind=target.scope_kind,
                    book_id=target.book_id,
                    subject=target.subject,
                    fact_type=target.fact_type,
                    content=target.content,
                )
                target.search_text = build_search_text(target.title, target.content, target.details, target.fact_type)
                changed = True
            target.updated_at = self._now()
            saved = self.store.save_item(
                target,
                before=before,
                event_type="item.merged",
                actor="pipeline",
                event_payload={"merged": changed, "evidence_added": len(new_records)},
                revision_reason="merge" if changed else None,
                evidence=new_records,
            )
        if changed:
            self._enqueue_embed(saved)
        return saved

    def _handle_merge_decision(self, payload: Mapping[str, Any]) -> None:
        raw_candidate = payload.get("candidate")
        candidate = item_from_dict(raw_candidate) if isinstance(raw_candidate, Mapping) else None
        if candidate is None:
            return
        if self.store.get_item(candidate.id) is not None:
            return
        evidence = [
            record
            for raw in payload.get("evidence") or []
            if (record := _evidence_from_payload(raw)) is not None
        ]
        existing_ids = payload.get("existing_ids")
        existing: list[MemoryItem] = []
        if isinstance(existing_ids, list):
            for raw_id in existing_ids:
                if not isinstance(raw_id, str):
                    continue
                item = self.store.get_item(raw_id)
                if item is not None:
                    existing.append(item)
        duplicate = self.store.find_duplicate(candidate)
        if duplicate is not None:
            self._merge_into(duplicate, evidence, merged_content=None)
            self._after_persist(duplicate)
            return
        if not existing:
            created = self._create_scored_candidate(candidate, evidence)
            self._after_persist(created)
            return
        decision = self._decide_merge(candidate, evidence, existing)
        outcome = self._apply_merge_decision(candidate, evidence, decision, existing)
        if outcome is False:
            created = self._create_scored_candidate(candidate, evidence)
            self._after_persist(created)
        elif outcome is not None and isinstance(outcome, MemoryItem):
            self._after_persist(outcome)

    def _decide_merge(
        self,
        candidate: MemoryItem,
        evidence: Sequence[EvidenceRecord],
        existing: Sequence[MemoryItem],
    ) -> dict[str, Any]:
        payload = build_merge_user_payload(
            candidate={
                "kind": candidate.kind,
                "fact_type": candidate.fact_type,
                "subject": candidate.subject,
                "content": candidate.content,
                "epistemic_type": candidate.epistemic_type,
            },
            existing=[
                {
                    "id": item.id,
                    "kind": item.kind,
                    "fact_type": item.fact_type,
                    "subject": item.subject,
                    "content": item.content,
                    "status": item.status,
                }
                for item in existing
            ],
        )
        return self._complete_json(
            MERGE_SYSTEM_PROMPT,
            payload,
            max_tokens=self.config.merge_max_tokens,
            purpose="memory_merge",
        )

    def _apply_merge_decision(
        self,
        item: MemoryItem,
        evidence: Sequence[EvidenceRecord],
        decision: Mapping[str, Any],
        existing: Sequence[MemoryItem],
    ) -> MemoryItem | None | bool:
        action = str(decision.get("decision") or "").strip().lower()
        existing_by_id = {entry.id: entry for entry in existing}
        raw_target = decision.get("target_id")
        target = existing_by_id.get(str(raw_target)) if isinstance(raw_target, str) else None
        if action == "ignore":
            return None
        if action == "new":
            return False
        if action in {"merge", "supersede", "contradict"} and target is None:
            return False
        if action == "merge" and target is not None:
            merged_content = decision.get("merged_content")
            return self._merge_into(
                target,
                evidence,
                merged_content=str(merged_content) if isinstance(merged_content, str) else None,
            )
        if action == "supersede" and target is not None:
            item.supersedes_id = target.id
            item.status = "active" if item.source_type == "session_user" else "pending"
            old_before = MemoryItem(**target.to_dict())
            target.status = "superseded"
            target.superseded_by = item.id
            target.updated_at = self._now()
            apply_evidence_scores(
                item,
                evidence,
                now=self._now(),
                half_life_days=0.0,
                cap=9999.0,
            )
            item.support_score = round(
                sum(source_weight(e.source_type, e.stance) for e in evidence if e.stance == "support"), 6
            )
            item.evidence_count = len(evidence)
            with self.store.transaction():
                created = self.store.create_item(
                    item,
                    evidence=evidence,
                    links=(
                        MemoryLink(
                            from_id=item.id,
                            to_id=target.id,
                            relation="supersedes",
                            created_at=self._now(),
                        ),
                    ),
                    event_type="item.created",
                    actor="pipeline",
                )
                self.store.save_item(
                    target,
                    before=old_before,
                    event_type="item.superseded",
                    actor="pipeline",
                    event_payload={"superseded_by": created.id},
                    revision_reason="superseded",
                )
            self._enqueue_embed(created)
            return created
        if action == "contradict" and target is not None:
            item.details = {**item.details, "contradicts": target.id}
            apply_evidence_scores(item, evidence, now=self._now(), half_life_days=0.0, cap=9999.0)
            item.support_score = round(
                sum(source_weight(e.source_type, e.stance) for e in evidence if e.stance == "support"), 6
            )
            item.evidence_count = len(evidence)
            created = self.store.create_item(
                item,
                evidence=evidence,
                links=(
                    MemoryLink(
                        from_id=item.id,
                        to_id=target.id,
                        relation="contradicts",
                        created_at=self._now(),
                    ),
                ),
                event_type="item.created",
                actor="pipeline",
            )
            self._enqueue_embed(created)
            return created
        return False

    def _unabsorbed_facts(
        self, *, scope_kind: str, book_id: str | None, limit: int
    ) -> list[MemoryItem]:
        facts = self.store.list_items(
            MemoryFilter(
                scope_kinds=(scope_kind,),
                book_id=book_id if scope_kind == "book" else None,
                kinds=("fact",),
                statuses=("active", "confirmed"),
            ),
            limit=max(limit * 4, 80),
        )
        return [
            fact
            for fact in facts
            if not (isinstance(fact.details, Mapping) and fact.details.get("reflected_in"))
        ][:limit]

    def _mark_facts_reflected(
        self, facts_by_id: Mapping[str, MemoryItem], fact_ids: Sequence[str], reflection_id: str
    ) -> None:
        now = self._now()
        for fact_id in dict.fromkeys(fact_ids):
            fact = facts_by_id.get(fact_id)
            if fact is None:
                continue
            details = dict(fact.details or {})
            if details.get("reflected_in"):
                continue
            before = MemoryItem(**fact.to_dict())
            details["reflected_in"] = reflection_id
            fact.details = details
            fact.updated_at = now
            self.store.save_item(
                fact,
                before=before,
                event_type="fact.reflected",
                actor="pipeline",
                event_payload={"reflection_id": reflection_id},
            )

    def _maybe_enqueue_reflection(self, *, scope_kind: str, book_id: str | None) -> None:
        facts = self._unabsorbed_facts(
            scope_kind=scope_kind,
            book_id=book_id,
            limit=self.config.reflection_min_facts,
        )
        if len(facts) < self.config.reflection_min_facts:
            return
        scope_key = f"{scope_kind}:{book_id or ''}"
        for job in self.store.list_jobs(limit=100):
            if job.job_type == "reflect_batch" and job.status in {"queued", "running"}:
                if job.payload.get("scope_key") == scope_key:
                    return
        self.store.enqueue_job(
            "reflect_batch",
            {"scope_kind": scope_kind, "book_id": book_id, "scope_key": scope_key},
            idempotency_key=f"reflect:{scope_key}:{len(facts)}:{int(max(item.updated_at for item in facts))}",
            max_attempts=self.config.job_max_attempts,
        )

    def _handle_reflect_batch(self, payload: Mapping[str, Any]) -> None:
        scope_kind = str(payload.get("scope_kind") or "global")
        book_id = payload.get("book_id")
        book_id = str(book_id) if isinstance(book_id, str) and book_id.strip() else None
        facts = self._unabsorbed_facts(
            scope_kind=scope_kind, book_id=book_id, limit=20
        )
        if len(facts) < self.config.reflection_min_facts:
            return
        facts_by_id = {fact.id: fact for fact in facts}
        existing = self.store.list_items(
            MemoryFilter(
                scope_kinds=(scope_kind,),
                book_id=book_id if scope_kind == "book" else None,
                kinds=("reflection",),
                statuses=("pending", "active", "confirmed"),
            ),
            limit=10,
        )
        prompt_payload = build_reflection_user_payload(
            scope={"scopeKind": scope_kind, "bookId": book_id},
            facts=[
                {
                    "id": fact.id,
                    "fact_type": fact.fact_type,
                    "subject": fact.subject,
                    "content": fact.content,
                    "epistemic_type": fact.epistemic_type,
                    "importance": fact.importance,
                    "evidence_count": fact.evidence_count,
                }
                for fact in facts
            ],
            existing_reflections=[
                {"id": item.id, "content": item.content, "status": item.status}
                for item in existing
            ],
        )
        parsed = self._complete_json(
            REFLECTION_SYSTEM_PROMPT,
            prompt_payload,
            max_tokens=self.config.reflection_max_tokens,
            purpose="memory_reflect",
        )
        raw_reflections = parsed.get("reflections")
        if not isinstance(raw_reflections, list):
            return
        now = self._now()
        for raw in raw_reflections[:3]:
            if not isinstance(raw, Mapping):
                continue
            content = raw.get("content")
            based_on = raw.get("based_on")
            if not isinstance(content, str) or not normalise_text(content) or not isinstance(based_on, list):
                continue
            fact_ids = [str(fid) for fid in based_on if isinstance(fid, str) and fid in facts_by_id]
            if not fact_ids:
                continue
            try:
                subject = facts_by_id[fact_ids[0]].subject
                source_type = facts_by_id[fact_ids[0]].source_type
                importance = clamp(float(raw.get("importance", 0.5)))
                confidence = clamp(float(raw.get("confidence", 0.5)))
            except (TypeError, ValueError):
                continue
            item = self._new_item(
                kind="reflection",
                scope_kind=scope_kind,
                book_id=book_id if scope_kind == "book" else None,
                origin_session_id=facts_by_id[fact_ids[0]].origin_session_id,
                subject=subject if subject in _SUBJECTS else "reader",
                content=content,
                status="pending",
                source_type=source_type if source_type in {"session_user", "session_assistant", "system_rule"} else "system_rule",
                epistemic_type="inferred",
                importance=importance,
                confidence=confidence,
                event_time=max((facts_by_id[fid].event_time or now for fid in fact_ids), default=now),
                details={"based_on": fact_ids, "batch": payload.get("scope_key")},
            )
            evidence: list[EvidenceRecord] = []
            for fact_id in fact_ids[:3]:
                for record in self.store.list_evidence(fact_id)[:2]:
                    copy_record = EvidenceRecord(**record.__dict__)
                    copy_record.memory_id = ""
                    copy_record.id = ""
                    evidence.append(copy_record)
            if not evidence:
                continue
            apply_evidence_scores(item, evidence, now=now, half_life_days=0.0, cap=9999.0)
            support_score = round(
                sum(source_weight(e.source_type, e.stance) for e in evidence if e.stance == "support"),
                6,
            )
            challenge_score = round(
                sum(source_weight(e.source_type, e.stance) for e in evidence if e.stance == "challenge"),
                6,
            )
            independent_sessions = self._independent_support_count(evidence)
            auto_confirm = (
                independent_sessions
                >= self.config.reflection_confirm_min_independent_sessions
                and support_score - challenge_score
                >= self.config.reflection_confirm_min_net
                and challenge_score <= 0
            )
            item.status = "confirmed" if auto_confirm else "pending"
            item.support_score = support_score
            item.challenge_score = challenge_score
            item.evidence_count = len(evidence)
            links = [
                MemoryLink(
                    from_id=item.id,
                    to_id=fact_id,
                    relation="derived_from",
                    created_at=now,
                )
                for fact_id in fact_ids
            ]
            with self.store.transaction():
                created = self.store.create_item(
                    item,
                    evidence=evidence,
                    links=links,
                    event_type="item.created",
                    actor="pipeline",
                )
                self._mark_facts_reflected(facts_by_id, fact_ids, created.id)
                if auto_confirm:
                    self.store.enqueue_job(
                        "promote_reflection",
                        {"memory_id": created.id},
                        idempotency_key=f"promote:{created.id}:{int(now * 1000)}",
                        max_attempts=self.config.job_max_attempts,
                    )
            self._enqueue_embed(created)

    def _maybe_enqueue_summary(self, *, scope_kind: str, book_id: str | None) -> None:
        episodes = self.store.list_items(
            MemoryFilter(
                scope_kinds=(scope_kind,),
                book_id=book_id if scope_kind == "book" else None,
                kinds=("episode",),
                statuses=("active", "confirmed"),
            ),
            limit=50,
        )
        if not episodes:
            return
        summaries = self.store.list_items(
            MemoryFilter(
                scope_kinds=(scope_kind,),
                book_id=book_id if scope_kind == "book" else None,
                kinds=("summary",),
                statuses=("active", "confirmed"),
            ),
            limit=30,
        )
        covered: set[str] = set()
        for summary in summaries:
            ids = summary.details.get("covers_episode_ids")
            if isinstance(ids, list):
                covered.update(str(value) for value in ids)
        uncovered = [episode for episode in episodes if episode.id not in covered]
        if len(uncovered) < self.config.summary_min_episodes:
            return
        episode_ids = sorted(episode.id for episode in uncovered)
        scope_key = f"{scope_kind}:{book_id or ''}"
        for job in self.store.list_jobs(limit=200):
            if (
                job.job_type == "summarize_episodes"
                and job.status in {"queued", "running"}
                and job.payload.get("episode_ids") == episode_ids
            ):
                return
        digest = hash_text("|".join(episode_ids))[:16]
        self.store.enqueue_job(
            "summarize_episodes",
            {
                "scope_kind": scope_kind,
                "book_id": book_id if scope_kind == "book" else None,
                "episode_ids": episode_ids,
                "scope_key": scope_key,
            },
            idempotency_key=f"summary:{scope_key}:{digest}",
            max_attempts=self.config.job_max_attempts,
        )

    def _handle_summarize_episodes(self, payload: Mapping[str, Any]) -> None:
        scope_kind = str(payload.get("scope_kind") or "global")
        book_id = payload.get("book_id")
        book_id = str(book_id) if isinstance(book_id, str) and book_id.strip() else None
        raw_ids = payload.get("episode_ids")
        if not isinstance(raw_ids, list):
            return
        episode_ids = [str(value) for value in raw_ids if isinstance(value, str)]
        episodes = []
        for episode_id in episode_ids:
            episode = self.store.get_item(episode_id)
            if episode is not None and episode.kind == "episode" and episode.status in {"active", "confirmed"}:
                episodes.append(episode)
        if len(episodes) < self.config.summary_min_episodes:
            return
        existing_ids = set()
        for summary in self.store.list_items(
            MemoryFilter(
                scope_kinds=(scope_kind,),
                book_id=book_id if scope_kind == "book" else None,
                kinds=("summary",),
                statuses=("active", "confirmed"),
            ),
            limit=30,
        ):
            ids = summary.details.get("covers_episode_ids")
            if isinstance(ids, list):
                existing_ids.update(str(value) for value in ids)
        episodes = [episode for episode in episodes if episode.id not in existing_ids]
        if len(episodes) < self.config.summary_min_episodes:
            return
        prompt_payload = build_summary_user_payload(
            scope={"scopeKind": scope_kind, "bookId": book_id},
            episodes=[
                {
                    "id": episode.id,
                    "title": episode.title,
                    "content": episode.content,
                    "event_time": episode.event_time,
                }
                for episode in episodes
            ],
        )
        parsed = self._complete_json(
            SUMMARY_SYSTEM_PROMPT,
            prompt_payload,
            max_tokens=self.config.summary_max_tokens,
            purpose="memory_summary",
        )
        summary_text = parsed.get("summary")
        if not isinstance(summary_text, str) or not normalise_text(summary_text):
            return
        now = self._now()
        first = episodes[0]
        item = self._new_item(
            kind="summary",
            scope_kind=scope_kind,
            book_id=book_id if scope_kind == "book" else None,
            origin_session_id=first.origin_session_id,
            subject="conversation",
            title="对话摘要",
            content=summary_text,
            status="active",
            source_type="session_user" if any(episode.source_type == "session_user" for episode in episodes) else "system_rule",
            epistemic_type="observed",
            importance=clamp(float(parsed.get("importance", 0.5) or 0.5)),
            confidence=clamp(float(parsed.get("confidence", 0.6) or 0.6)),
            event_time=max((episode.event_time or episode.created_at for episode in episodes), default=now),
            details={"covers_episode_ids": [episode.id for episode in episodes]},
        )
        evidence: list[EvidenceRecord] = []
        for episode in episodes[:5]:
            for record in self.store.list_evidence(episode.id)[:1]:
                copy = EvidenceRecord(**record.__dict__)
                copy.memory_id = ""
                copy.id = ""
                evidence.append(copy)
        if not evidence:
            return
        apply_evidence_scores(item, evidence, now=now, half_life_days=0.0, cap=9999.0)
        item.support_score = round(sum(entry.weight for entry in evidence if entry.stance == "support"), 6)
        item.challenge_score = round(sum(entry.weight for entry in evidence if entry.stance == "challenge"), 6)
        item.evidence_count = len(evidence)
        links = [
            MemoryLink(
                from_id=item.id,
                to_id=episode.id,
                relation="part_of",
                created_at=now,
            )
            for episode in episodes
        ]
        created = self.store.create_item(
            item,
            evidence=evidence,
            links=links,
            event_type="item.created",
            actor="pipeline",
        )
        self._enqueue_embed(created)

    def _enqueue_embed_job(self, item: MemoryItem) -> None:
        job, created = self.store.enqueue_job(
            "embed_item",
            {"memory_id": item.id, "content_hash": item.content_hash},
            idempotency_key=f"embed:{item.id}:{item.content_hash}",
            max_attempts=self.config.job_max_attempts,
        )
        if not created and job.status in {"failed", "dead"}:
            self.store.retry_job(job.id)

    def _enqueue_embed(self, item: MemoryItem) -> None:
        self._enqueue_embed_job(item)

    def _handle_embed_item(self, payload: Mapping[str, Any]) -> None:
        memory_id = str(payload.get("memory_id") or "")
        if not memory_id:
            return
        item = self.store.get_item(memory_id)
        if item is None or item.status in {"superseded", "archived", "purged"}:
            return
        if self.embedder is None:
            raise RuntimeError("embedding client is not configured")
        text = normalise_text(f"{item.title}\n{item.content}")[:2000]
        vectors = self.embedder.embed(
            [text], timeout=self.config.embedding_background_timeout_s
        )
        if not vectors:
            raise RuntimeError("embedding returned no vector")
        self.store.upsert_embedding(
            memory_id,
            self.config.embedding_model,
            self.config.embedding_dim,
            vectors[0],
            item.content_hash,
        )

    def _mark_reflection_promoted(self, reflection: MemoryItem, target_id: str) -> None:
        before = MemoryItem(**reflection.to_dict())
        reflection.details = {**reflection.details, "promoted_to": target_id}
        reflection.updated_at = self._now()
        self.store.save_item(
            reflection,
            before=before,
            event_type="item.promoted",
            actor="pipeline",
            event_payload={"promoted_to": target_id},
        )

    def _independent_support_count(self, evidence: Sequence[EvidenceRecord]) -> int:
        keys: set[str] = set()
        for record in evidence:
            if record.stance != "support":
                continue
            if record.source_type in {"session_assistant", "user_confirmation"}:
                continue
            if source_weight(record.source_type, record.stance) <= 0:
                continue
            if record.session_id:
                keys.add(f"session:{record.session_id}")
            else:
                day = time.strftime(
                    "%Y-%m-%d", time.gmtime(record.observed_at or self._now())
                )
                keys.add(f"date:{day}")
        return len(keys)

    def _handle_promote_reflection(self, payload: Mapping[str, Any]) -> None:
        memory_id = str(payload.get("memory_id") or "")
        reflection = self.store.get_item(memory_id)
        if reflection is None or reflection.kind != "reflection" or reflection.status != "confirmed":
            return
        if reflection.details.get("promoted_to"):
            return
        rows = self.store.list_evidence(reflection.id)
        if len(rows) < self.config.promotion_min_evidence:
            return
        if reflection.evidence_count < self.config.promotion_min_evidence:
            return
        if reflection.challenge_score > 0:
            return
        if reflection.support_score - reflection.challenge_score < self.config.promotion_min_net:
            return
        if (
            self._independent_support_count(rows)
            < self.config.promotion_min_independent_sessions
        ):
            return
        target_kind = {
            "companion": "persona",
            "relationship": "relationship",
        }.get(reflection.subject, "procedure")
        now = self._now()
        candidate = self._new_item(
            kind=target_kind,
            scope_kind=reflection.scope_kind,
            book_id=reflection.book_id,
            origin_session_id=reflection.origin_session_id,
            subject=reflection.subject if reflection.subject in _SUBJECTS else "reader",
            content=reflection.content,
            status="confirmed",
            source_type=reflection.source_type,
            epistemic_type="inferred",
            importance=reflection.importance,
            confidence=reflection.confidence,
            event_time=reflection.event_time,
            details={"source_reflection_id": reflection.id},
        )
        evidence: list[EvidenceRecord] = []
        for record in rows[:8]:
            copy = EvidenceRecord(**record.__dict__)
            copy.memory_id = ""
            copy.id = ""
            evidence.append(copy)
        if not evidence:
            return
        apply_evidence_scores(candidate, evidence, now=now, half_life_days=0.0, cap=9999.0)
        candidate.support_score = round(sum(e.weight for e in evidence if e.stance == "support"), 6)
        candidate.challenge_score = round(sum(e.weight for e in evidence if e.stance == "challenge"), 6)
        candidate.evidence_count = len(evidence)
        existing = self.store.list_items(
            MemoryFilter(
                scope_kinds=(reflection.scope_kind,),
                book_id=reflection.book_id if reflection.scope_kind == "book" else None,
                kinds=(target_kind,),
                statuses=("active", "confirmed"),
                subject=candidate.subject,
            ),
            limit=10,
        )
        existing = [item for item in existing if not item.details.get("protected")]
        duplicate = self.store.find_duplicate(candidate)
        if duplicate is not None:
            with self.store.transaction():
                merged = self._merge_into(duplicate, evidence, merged_content=None)
                self.store.add_link(
                    MemoryLink(
                        from_id=merged.id,
                        to_id=reflection.id,
                        relation="derived_from",
                        created_at=now,
                    )
                )
                self._mark_reflection_promoted(reflection, merged.id)
            return
        decision: dict[str, Any] = {"decision": "new"}
        if existing:
            try:
                decision = self._decide_merge(candidate, evidence, existing[:5])
            except Exception:
                log.warning("promotion merge decision failed; using new", exc_info=True)
                decision = {"decision": "new"}
        action = str(decision.get("decision") or "new").lower()
        existing_by_id = {entry.id: entry for entry in existing}
        raw_target = decision.get("target_id")
        target = existing_by_id.get(str(raw_target)) if isinstance(raw_target, str) else None
        if action == "ignore":
            self._mark_reflection_promoted(reflection, "ignored")
            return
        if action == "merge" and target is not None:
            merged_content = decision.get("merged_content")
            with self.store.transaction():
                merged = self._merge_into(
                    target,
                    evidence,
                    merged_content=str(merged_content) if isinstance(merged_content, str) else None,
                )
                self.store.add_link(
                    MemoryLink(
                        from_id=merged.id,
                        to_id=reflection.id,
                        relation="derived_from",
                        created_at=now,
                    )
                )
                self._mark_reflection_promoted(reflection, merged.id)
            return
        if action == "supersede" and target is not None:
            old_before = MemoryItem(**target.to_dict())
            candidate.supersedes_id = target.id
            target.status = "superseded"
            target.superseded_by = candidate.id
            target.updated_at = now
            links = [
                MemoryLink(
                    from_id=candidate.id,
                    to_id=reflection.id,
                    relation="derived_from",
                    created_at=now,
                ),
                MemoryLink(
                    from_id=candidate.id,
                    to_id=target.id,
                    relation="supersedes",
                    created_at=now,
                ),
            ]
            with self.store.transaction():
                created = self.store.create_item(
                    candidate,
                    evidence=evidence,
                    links=links,
                    event_type="item.promoted",
                    actor="pipeline",
                )
                self.store.save_item(
                    target,
                    before=old_before,
                    event_type="item.superseded",
                    actor="pipeline",
                    event_payload={"superseded_by": created.id},
                    revision_reason="superseded by promotion",
                )
                self._mark_reflection_promoted(reflection, created.id)
            self._enqueue_embed(created)
            return
        links = [
            MemoryLink(
                from_id=candidate.id,
                to_id=reflection.id,
                relation="derived_from",
                created_at=now,
            )
        ]
        if action == "contradict" and target is not None:
            links.append(
                MemoryLink(
                    from_id=candidate.id,
                    to_id=target.id,
                    relation="contradicts",
                    created_at=now,
                )
            )
            candidate.details = {**candidate.details, "contradicts": target.id}
        with self.store.transaction():
            created = self.store.create_item(
                candidate,
                evidence=evidence,
                links=links,
                event_type="item.promoted",
                actor="pipeline",
            )
            self._mark_reflection_promoted(reflection, created.id)
        self._enqueue_embed(created)

    def _handle_decay_scan(self, payload: Mapping[str, Any]) -> None:
        now = self._now()
        policy = self.config.retrieval_policy()
        items = self.store.list_items(
            MemoryFilter(
                scope_kinds=("global", "book", "session"),
                statuses=("active", "pending", "confirmed"),
            ),
            limit=1000,
        )
        for item in items:
            before = MemoryItem(**item.to_dict())
            evidence = self.store.list_evidence(item.id)
            apply_evidence_scores(
                item,
                evidence,
                now=now,
                half_life_days=policy.evidence_half_life_days,
                cap=policy.evidence_cap,
            )
            changed = (
                item.support_score != before.support_score
                or item.challenge_score != before.challenge_score
                or item.evidence_count != before.evidence_count
            )
            if (
                item.kind == "affect"
                and item.status in {"active", "pending", "confirmed"}
                and not item.details.get("pinned")
            ):
                affect_stamp = item.event_time or item.created_at or now
                if max(0.0, now - affect_stamp) / 86400.0 >= self.config.affect_ttl_days:
                    item.status = "archived"
                    item.archived_at = now
                    changed = True
            if (
                item.kind not in {"persona", "relationship", "procedure", "prospective"}
                and item.status in {"active", "pending", "confirmed"}
                and not item.details.get("pinned")
            ):
                updated = item.updated_at or item.created_at or now
                age_days = max(0.0, now - updated) / 86400.0
                net = item.support_score - item.challenge_score
                if (
                    age_days >= self.config.decay_archive_min_age_days
                    and net < self.config.decay_archive_net_threshold
                ):
                    item.status = "archived"
                    item.archived_at = now
                    changed = True
            if not changed:
                continue
            item.updated_at = now
            self.store.save_item(
                item,
                before=before,
                event_type="item.decayed",
                actor="pipeline",
            )

    def _handle_backfill_embeddings(self, payload: Mapping[str, Any]) -> None:
        items = self.store.list_items(
            MemoryFilter(
                scope_kinds=("global", "book", "session"),
                statuses=("active", "confirmed", "pending"),
            ),
            limit=1000,
        )
        for item in items:
            if item.status in {"archived", "superseded", "purged"}:
                continue
            vector = self.store.get_embedding(item.id, self.config.embedding_model)
            if vector is None or len(vector) != self.config.embedding_dim:
                self._enqueue_embed_job(item)

    def _handle_session_cleanup(self, payload: Mapping[str, Any]) -> None:
        session_id = str(payload.get("session_id") or "")
        if not session_id:
            return
        memory_ids = self.store.memory_ids_for_session(session_id)
        if not memory_ids:
            return
        now = self._now()
        policy = self.config.retrieval_policy()
        with self.store.transaction():
            self.store.delete_evidence_for_session(session_id)
            for memory_id in memory_ids:
                item = self.store.get_item(memory_id)
                if item is None:
                    continue
                before = MemoryItem(**item.to_dict())
                remaining = self.store.list_evidence(memory_id)
                should_purge = not remaining or (
                    item.origin_session_id == session_id
                    and item.kind in {"episode", "affect", "summary"}
                )
                if should_purge:
                    item.status = "purged"
                    item.title = ""
                    item.content = "[已删除]"
                    item.details = {}
                    item.search_text = ""
                    item.content_hash = content_hash_for(
                        kind=item.kind,
                        scope_kind=item.scope_kind,
                        book_id=item.book_id,
                        subject=item.subject,
                        fact_type=item.fact_type,
                        content=item.content,
                    )
                    item.purged_at = now
                    item.archived_at = now
                    item.updated_at = now
                    self.store.save_item(
                        item,
                        before=before,
                        event_type="item.purged",
                        actor="system",
                        revision_reason="session cleanup",
                    )
                    self.store.delete_embedding(memory_id)
                else:
                    apply_evidence_scores(
                        item,
                        remaining,
                        now=now,
                        half_life_days=policy.evidence_half_life_days,
                        cap=policy.evidence_cap,
                    )
                    item.updated_at = now
                    self.store.save_item(
                        item,
                        before=before,
                        event_type="item.updated",
                        actor="pipeline",
                        event_payload={"session_cleanup": session_id},
                    )

    @staticmethod
    def _parse_event_time(value: Any) -> float | None:
        if isinstance(value, str) and value.strip():
            try:
                dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=datetime.now().astimezone().tzinfo)
                return dt.timestamp()
            except ValueError:
                return None
        if isinstance(value, (int, float)):
            return float(value)
        return None


def trim_content(text: str, max_chars: int) -> str:
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rstrip() + "…"


def _optional_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


__all__ = [
    "MemoryPipeline",
    "TurnSpan",
    "completed_turn_spans",
    "trim_content",
    "turn_transcript",
]
