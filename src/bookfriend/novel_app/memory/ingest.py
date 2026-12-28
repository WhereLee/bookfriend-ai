"""干净对话增量对账：会话 JSONL -> memory_conversations（Spec v2 §7）。

规则：从文件头流式扫描以维持跨轮次 turn_index 单调；只投影 seq > 游标的干净对话；
只在看到 turn/end（或下一 turn/start 闭合上一缓冲）时落库并推进游标；未闭合尾部
暂不落库；子代理会话整个文件跳过；单文件损坏/读取失败显式记录消毒后的错误信息。
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from bookfriend.harness.session.events import is_internal_user_message

from ..shared_contracts import is_memory_admin_header
from .repo import DialogueMessageInput, MemoryRepo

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
        self._last_errors: list[dict[str, str]] = []

    def last_errors(self) -> list[dict[str, str]]:
        return list(self._last_errors)

    def reconcile_all(self) -> dict[str, int]:
        result: dict[str, int] = {}
        errors: list[dict[str, str]] = []
        for session_id in self._list_session_ids():
            try:
                result[session_id] = self._reconcile_session(session_id)
            except _IngestCorruptError:
                log.warning(
                    "memory ingest corrupt record: session=%s",
                    session_id,
                    exc_info=True,
                )
                errors.append(self._error_entry(session_id, "INGEST_CORRUPT"))
                result[session_id] = 0
            except Exception as exc:  # 单文件读取失败隔离：记录显式错误并继续其他会话
                log.warning(
                    "memory ingest read failed: session=%s error=%s",
                    session_id,
                    type(exc).__name__,
                    exc_info=True,
                )
                errors.append(self._error_entry(session_id, "INGEST_FAILED"))
                result[session_id] = 0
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

    def _insert_rows(
        self,
        *,
        session_id: str,
        book_id: str | None,
        rows: list[DialogueMessageInput],
        next_last_seq: int,
    ) -> int:
        return self._repo.insert_messages_and_advance_cursor(
            session_id=session_id,
            book_id=book_id,
            rows=rows,
            next_last_seq=next_last_seq,
            now_ms=int(self._clock_ms()),
        )

    def _reconcile_session(self, session_id: str) -> int:
        path = Path(self._session_file_path(session_id))
        last_seq = self._repo.get_ingest_cursor(session_id)
        inserted = 0
        current_turn = 0
        last_event_seq: int | None = None
        buffer: list[DialogueMessageInput] = []
        header_seen = False
        book_id: str | None = None
        with path.open("r", encoding="utf-8") as handle:
            for raw_line in handle:
                if not raw_line.strip():
                    continue
                is_tail_fragment = not raw_line.endswith("\n")
                try:
                    record = json.loads(raw_line)
                except json.JSONDecodeError as exc:
                    if is_tail_fragment:
                        break
                    raise _IngestCorruptError() from exc
                if not header_seen:
                    header = self._parse_header(record)
                    header_seen = True
                    if header.get("origin") == "subagent":
                        return 0
                    if is_memory_admin_header(header):
                        return 0
                    book_id = self._header_book_id(header)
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
                        inserted += self._insert_rows(
                            session_id=session_id,
                            book_id=book_id,
                            rows=buffer,
                            next_last_seq=close_seq,
                        )
                        buffer = []
                    current_turn += 1
                    last_event_seq = seq if seq > last_seq else None
                    continue
                if event_type == "turn/end":
                    if seq > last_seq and buffer:
                        inserted += self._insert_rows(
                            session_id=session_id,
                            book_id=book_id,
                            rows=buffer,
                            next_last_seq=seq,
                        )
                    buffer = []
                    last_event_seq = None
                    continue
                if seq > last_seq:
                    projected: DialogueMessageInput | None = None
                    if event_type == "user/message":
                        projected = self._project_user(
                            record,
                            session_id=session_id,
                            book_id=book_id,
                            turn_index=current_turn,
                        )
                    elif event_type == "assistant/message":
                        projected = self._project_assistant(
                            record,
                            session_id=session_id,
                            book_id=book_id,
                            turn_index=current_turn,
                        )
                    if projected is not None:
                        buffer.append(projected)
                    last_event_seq = seq
        return inserted


__all__ = ["ConversationProjector"]
