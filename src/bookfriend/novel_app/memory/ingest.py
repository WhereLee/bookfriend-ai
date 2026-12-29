"""干净对话增量对账：会话 JSONL -> memory_conversations（事件驱动 + 偏移游标）。

规则：从持久化游标（last_seq/byte_offset/turn_counter）处 seek 增量读取，只投影未处理
的干净对话；只在提交点（turn/start 关闭上一缓冲、turn/end 或扫描结束且无未提交缓冲）
落库并原子推进游标；未闭合尾部暂不落库；文件截断/重建（size < byte_offset）时回退
全量重扫并保留 last_seq 保证幂等；子代理会话与记忆管理员会话整个文件跳过；单文件
损坏/读取失败显式记录消毒后的错误信息（INGEST_CORRUPT / INGEST_FAILED）。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from bookfriend.harness.session.events import is_internal_user_message

from ..shared_contracts import is_memory_admin_header
from .repo import DialogueMessageInput, IngestCursorState, MemoryRepo

log = logging.getLogger(__name__)

_ERROR_MESSAGES = {
    "INGEST_CORRUPT": "会话记录损坏，已停止读取该会话",
    "INGEST_FAILED": "读取会话记录失败，稍后将自动重试",
}


class _IngestCorruptError(ValueError):
    """JSON 行或 header 损坏（对上层映射为 INGEST_CORRUPT）。"""


def _extract_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        pieces: list[str] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") != "text":
                continue
            text = block.get("text")
            if isinstance(text, str):
                pieces.append(text)
        return "".join(pieces)
    return ""


class ConversationProjector:
    def __init__(
        self,
        repo: MemoryRepo,
        *,
        list_session_ids: Callable[[], list[str]],
        session_file_path: Callable[[str], Any],
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        self._repo = repo
        self._list_session_ids = list_session_ids
        self._session_file_path = session_file_path
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._errors_lock = threading.Lock()
        self._last_errors: list[dict[str, str]] = []

    def last_errors(self) -> list[dict[str, str]]:
        with self._errors_lock:
            return list(self._last_errors)

    def _record_error(self, session_id: str, code: str) -> None:
        entry = self._error_entry(session_id, code)
        with self._errors_lock:
            self._last_errors = [
                item
                for item in self._last_errors
                if item.get("sessionId") != session_id
            ]
            self._last_errors.append(entry)

    def _clear_error(self, session_id: str) -> None:
        with self._errors_lock:
            self._last_errors = [
                item
                for item in self._last_errors
                if item.get("sessionId") != session_id
            ]

    def project_session(self, session_id: str) -> int:
        try:
            inserted = self._project_session(session_id)
        except _IngestCorruptError:
            log.warning(
                "memory ingest corrupt record: session=%s",
                session_id,
                exc_info=True,
            )
            self._record_error(session_id, "INGEST_CORRUPT")
            raise
        except Exception as exc:
            log.warning(
                "memory ingest read failed: session=%s error=%s",
                session_id,
                type(exc).__name__,
                exc_info=True,
            )
            self._record_error(session_id, "INGEST_FAILED")
            raise
        self._clear_error(session_id)
        return inserted

    def reconcile_all(self) -> dict[str, int]:
        result: dict[str, int] = {}
        errors: list[dict[str, str]] = []
        for session_id in self._list_session_ids():
            try:
                result[session_id] = self._project_session(session_id)
            except _IngestCorruptError:
                log.warning(
                    "memory ingest corrupt record: session=%s",
                    session_id,
                    exc_info=True,
                )
                errors.append(self._error_entry(session_id, "INGEST_CORRUPT"))
                result[session_id] = 0
            except Exception as exc:
                log.warning(
                    "memory ingest read failed: session=%s error=%s",
                    session_id,
                    type(exc).__name__,
                    exc_info=True,
                )
                errors.append(self._error_entry(session_id, "INGEST_FAILED"))
                result[session_id] = 0
        with self._errors_lock:
            self._last_errors = errors
        return result

    @staticmethod
    def _error_entry(session_id: str, code: str) -> dict[str, str]:
        return {"sessionId": session_id, "code": code, "message": _ERROR_MESSAGES[code]}

    def _event_time_ms(self, record: dict[str, Any]) -> int:
        value = record.get("time")
        if type(value) is int:
            return value
        return int(self._clock_ms())

    @staticmethod
    def _parse_header(record: Any) -> dict[str, Any]:
        if not isinstance(record, dict):
            raise _IngestCorruptError()
        header = record.get("header") if "header" in record else record
        if not isinstance(header, dict):
            raise _IngestCorruptError()
        if type(header.get("version")) is not int and not isinstance(
            header.get("id"), str
        ):
            raise _IngestCorruptError()
        return header

    @staticmethod
    def _header_book_id(header: dict[str, Any]) -> str | None:
        metadata = header.get("metadata")
        if not isinstance(metadata, dict):
            return None
        raw = metadata.get("bookId")
        if not isinstance(raw, str):
            return None
        text = raw.strip()
        return text or None

    def _project_user(
        self,
        record: dict[str, Any],
        *,
        session_id: str,
        book_id: str | None,
        turn_index: int,
    ) -> DialogueMessageInput | None:
        data = record.get("data")
        if not isinstance(data, dict):
            return None
        content_raw = data.get("content")
        source = data.get("source")
        if is_internal_user_message(
            {"role": "user", "content": content_raw, "source": source}
        ):
            return None
        if isinstance(source, dict) and source.get("kind") is not None:
            return None
        text = _extract_content_text(content_raw)
        if not text.strip():
            return None
        return DialogueMessageInput(
            session_id=session_id,
            seq=record["seq"],
            book_id=book_id,
            turn_index=turn_index,
            role="user",
            kind="user",
            content=text,
            created_at_ms=self._event_time_ms(record),
        )

    def _project_assistant(
        self,
        record: dict[str, Any],
        *,
        session_id: str,
        book_id: str | None,
        turn_index: int,
    ) -> DialogueMessageInput | None:
        data = record.get("data")
        if not isinstance(data, dict):
            return None
        message = data.get("message")
        if not isinstance(message, dict):
            return None
        blocks = message.get("content")
        if not isinstance(blocks, list):
            return None
        texts: list[str] = []
        has_tool_call = False
        for block in blocks:
            if not isinstance(block, dict):
                continue
            block_type = block.get("type")
            if block_type == "text":
                text = block.get("text")
                if isinstance(text, str):
                    texts.append(text)
            elif block_type == "tool-call":
                has_tool_call = True
        text = "".join(texts)
        if not text.strip():
            return None
        return DialogueMessageInput(
            session_id=session_id,
            seq=record["seq"],
            book_id=book_id,
            turn_index=turn_index,
            role="assistant",
            kind="progress" if has_tool_call else "reply",
            content=text,
            created_at_ms=self._event_time_ms(record),
        )

    def _commit(
        self,
        *,
        session_id: str,
        book_id: str | None,
        rows: list[DialogueMessageInput],
        next_last_seq: int,
        byte_offset: int,
        turn_counter: int,
        now_ms: int,
    ) -> int:
        return self._repo.commit_ingest_batch(
            session_id=session_id,
            book_id=book_id,
            rows=rows,
            next_last_seq=next_last_seq,
            byte_offset=byte_offset,
            turn_counter=turn_counter,
            now_ms=now_ms,
        )

    def _project_session(self, session_id: str) -> int:
        path = Path(self._session_file_path(session_id))
        now_ms = int(self._clock_ms())
        state = self._repo.get_ingest_cursor_state(session_id)
        with path.open("rb") as handle:
            if state.byte_offset > 0:
                size = os.fstat(handle.fileno()).st_size
                if size < state.byte_offset:
                    state = IngestCursorState(
                        last_seq=state.last_seq,
                        byte_offset=0,
                        turn_counter=0,
                        book_id=None,
                    )
            handle.seek(state.byte_offset)
            position = state.byte_offset
            safe_position = state.byte_offset
            committed_offset = state.byte_offset
            last_seq = state.last_seq
            current_turn = state.turn_counter
            book_id = state.book_id
            header_seen = state.byte_offset > 0
            buffer: list[DialogueMessageInput] = []
            last_event_seq: int | None = None
            inserted = 0
            while True:
                line_start = position
                raw = handle.readline()
                if not raw:
                    break
                position += len(raw)
                has_newline = raw.endswith(b"\n")
                if not raw.strip():
                    if has_newline:
                        safe_position = position
                    continue
                is_tail_fragment = not has_newline
                record = self._decode_record(
                    raw, is_tail_fragment=is_tail_fragment
                )
                if record is None:
                    break
                if not header_seen:
                    header = self._parse_header(record)
                    header_seen = True
                    if header.get("origin") == "subagent" or is_memory_admin_header(header):
                        return 0
                    book_id = self._header_book_id(header)
                    if has_newline:
                        safe_position = position
                    continue
                if not isinstance(record, dict):
                    raise _IngestCorruptError()
                seq = record.get("seq")
                event_type = record.get("type")
                if type(seq) is not int or not isinstance(event_type, str):
                    raise _IngestCorruptError()
                if event_type == "turn/start":
                    if buffer:
                        close_seq = (
                            last_event_seq
                            if last_event_seq is not None
                            else buffer[-1].seq
                        )
                        inserted += self._commit(
                            session_id=session_id,
                            book_id=book_id,
                            rows=buffer,
                            next_last_seq=close_seq,
                            byte_offset=line_start,
                            turn_counter=current_turn,
                            now_ms=now_ms,
                        )
                        committed_offset = line_start
                        buffer = []
                    current_turn += 1
                    last_event_seq = seq if seq > last_seq else None
                    if has_newline:
                        safe_position = position
                    continue
                if event_type == "turn/end":
                    if seq > last_seq:
                        inserted += self._commit(
                            session_id=session_id,
                            book_id=book_id,
                            rows=buffer,
                            next_last_seq=seq,
                            byte_offset=position if has_newline else line_start,
                            turn_counter=current_turn,
                            now_ms=now_ms,
                        )
                        committed_offset = position if has_newline else line_start
                    buffer = []
                    last_event_seq = None
                    if has_newline:
                        safe_position = position
                    continue
                if seq > last_seq:
                    projected = self._project_message_event(
                        record,
                        session_id=session_id,
                        book_id=book_id,
                        turn_index=current_turn,
                    )
                    if projected is not None:
                        buffer.append(projected)
                    last_event_seq = seq
                if has_newline:
                    safe_position = position
            if not buffer and safe_position != committed_offset:
                self._commit_empty_cursor(
                    session_id=session_id,
                    book_id=book_id,
                    next_last_seq=last_seq,
                    byte_offset=safe_position,
                    turn_counter=current_turn,
                    now_ms=now_ms,
                )
        return inserted

    def _decode_record(
        self, raw: bytes, *, is_tail_fragment: bool
    ) -> dict[str, Any] | None:
        try:
            record = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            if is_tail_fragment:
                return None
            raise _IngestCorruptError() from exc
        return record

    def _project_message_event(
        self,
        record: dict[str, Any],
        *,
        session_id: str,
        book_id: str | None,
        turn_index: int,
    ) -> DialogueMessageInput | None:
        event_type = record.get("type")
        if event_type == "user/message":
            return self._project_user(
                record,
                session_id=session_id,
                book_id=book_id,
                turn_index=turn_index,
            )
        if event_type == "assistant/message":
            return self._project_assistant(
                record,
                session_id=session_id,
                book_id=book_id,
                turn_index=turn_index,
            )
        return None

    def _commit_empty_cursor(
        self,
        *,
        session_id: str,
        book_id: str | None,
        next_last_seq: int,
        byte_offset: int,
        turn_counter: int,
        now_ms: int,
    ) -> None:
        self._commit(
            session_id=session_id,
            book_id=book_id,
            rows=[],
            next_last_seq=next_last_seq,
            byte_offset=byte_offset,
            turn_counter=turn_counter,
            now_ms=now_ms,
        )


__all__ = ["ConversationProjector"]
