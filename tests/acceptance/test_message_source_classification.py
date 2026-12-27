"""独立验收：非人类 user/message 来源不得被当作真实人类消息。

契约锚点（task-8）：
- docs/architecture.md §3：标题取“第一条非 context 人类 user/message”。
- docs/harness-standards.md §5：标题、重试原文复用“最近真实人类原文”。
- docs/architecture.md §5 / docs/harness-standards.md §5：CONTENT_REFUSED 重试以隐藏
  runtime-context 复用上一条非 context 用户原文。
- docs/harness-standards.md §2.2：`HARNESS_COMPACT_PIN_USER_BRIEF` 只 pin 首条真实
  人类 user brief 且受 retain token 预算约束。

任务契约固定的 9 种内部 user/message source：
runtime-context、compact-checkpoint、system-prompt、agent-instructions、
time-context、session-reference、agent-message、subagent-settled、tool-jobs。

期望值全部是独立字面量；不 import 生产来源集合/常量作为 expected。
其中 `title_from_events`/SessionProjection/`get_session`/`list_sessions` 是黑盒主验收；
`LocalRuntime._last_real_user_text` 与 `compaction.region.first_user_brief_seqs` 是
协议/内部回归（私有函数与模块级函数），不作为唯一验收。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import pytest

from bookfriend.harness.compaction.region import first_user_brief_seqs
from bookfriend.harness.session import (
    JsonlSessionPersistence,
    Session,
    SessionHeader,
    validate_event_data,
)
from bookfriend.harness.session.read_model import SessionProjection
from bookfriend.harness.session.titles import title_from_events
from bookfriend.harness.session.types import SessionValidationError
from support.local import make_runtime

HUMAN_TEXT = "QUIET-READER-QUESTION-7f2a"
OLDER_HUMAN_TEXT = "EARLIER-READER-QUESTION-11c9"
LATER_HUMAN_TEXT = "LATEST-READER-QUESTION-5d3e"
INTERNAL_TITLE_FALLBACK = "New chat"

# (kind, source payload, visible notice text) — 与任务契约的 9 种内部来源一一对应。
INTERNAL_SOURCES: tuple[tuple[str, dict[str, Any], str], ...] = (
    (
        "runtime-context",
        {
            "kind": "runtime-context",
            "form": "snapshot",
            "sections": [
                {"name": "clock", "text": "<system-reminder>runtime clock</system-reminder>"}
            ],
        },
        "INTERNAL runtime-context notice 7f2a",
    ),
    (
        "compact-checkpoint",
        {"kind": "compact-checkpoint", "compactionId": "cmp-acceptance-1"},
        "INTERNAL compact checkpoint summary 7f2a",
    ),
    (
        "system-prompt",
        {"kind": "system-prompt"},
        "INTERNAL system prompt admission 7f2a",
    ),
    (
        "agent-instructions",
        {"kind": "agent-instructions"},
        "INTERNAL agent instructions body 7f2a",
    ),
    (
        "time-context",
        {"kind": "time-context"},
        "INTERNAL time context body 7f2a",
    ),
    (
        "session-reference",
        {"kind": "session-reference"},
        "INTERNAL session reference body 7f2a",
    ),
    (
        "agent-message",
        {
            "kind": "agent-message",
            "form": "relay",
            "senderSessionId": "sender-session-7f2a",
        },
        "Agent helper sent a message: INTERNAL relay body 7f2a",
    ),
    (
        "subagent-settled",
        {
            "kind": "subagent-settled",
            "form": "notice",
            "summary": "INTERNAL-SUBAGENT-SUMMARY-7f2a",
            "senderSessionId": "child-session-7f2a",
            "stopReason": "completed",
        },
        "INTERNAL subagent settled notice 7f2a",
    ),
    (
        "tool-jobs",
        {
            "kind": "tool-jobs",
            "form": "notice",
            "summary": "INTERNAL-JOB-SUMMARY-7f2a",
        },
        "INTERNAL job completion notice 7f2a",
    ),
)
NEW_SOURCE_KINDS = ("agent-message", "subagent-settled", "tool-jobs")
SOURCE_IDS = [kind for kind, _source, _text in INTERNAL_SOURCES]
NEW_SOURCE_CASES = [
    case for case in INTERNAL_SOURCES if case[0] in NEW_SOURCE_KINDS
]


def _message(
    text: str, source: dict[str, Any] | None, *, message_id: str
) -> dict[str, Any]:
    message: dict[str, Any] = {
        "id": message_id,
        "role": "user",
        "content": [{"type": "text", "text": text}],
    }
    if source is not None:
        message["source"] = source
    return message


def _internal_message(
    kind: str, source: dict[str, Any], notice_text: str
) -> dict[str, Any]:
    return _message(notice_text, source, message_id=f"internal-{kind}-7f2a")


def _human_message(text: str, *, message_id: str = "human-7f2a") -> dict[str, Any]:
    return _message(text, None, message_id=message_id)


def _session_with(
    messages: Sequence[dict[str, Any]], *, session_id: str
) -> Session:
    session = Session(SessionHeader(id=session_id, created_at=0))
    for message in messages:
        session.append("user/message", message)
    return session


def _persist_session(
    data_dir: Path, session_id: str, messages: Sequence[dict[str, Any]]
) -> None:
    persistence = JsonlSessionPersistence(data_dir / "sessions")
    handle = persistence.create(SessionHeader(id=session_id, created_at=0))
    try:
        for message in messages:
            handle.session.append("user/message", message)
    finally:
        handle.close()


# ---------------------------------------------------------------------------
# 标题：title_from_events / SessionProjection / Runtime 视图与列表
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind,source,notice_text", INTERNAL_SOURCES, ids=SOURCE_IDS)
def test_title_from_events_and_projection_take_the_first_real_human_message(
    kind: str, source: dict[str, Any], notice_text: str
) -> None:
    session = _session_with(
        [
            _internal_message(kind, source, notice_text),
            _human_message(HUMAN_TEXT),
        ],
        session_id=f"title-unit-{kind}",
    )
    events = list(session.events)

    assert title_from_events(events) == HUMAN_TEXT
    assert SessionProjection(events).title_text == HUMAN_TEXT


@pytest.mark.parametrize("kind,source,notice_text", INTERNAL_SOURCES, ids=SOURCE_IDS)
def test_title_from_events_and_projection_keep_internal_only_session_title_empty(
    kind: str, source: dict[str, Any], notice_text: str
) -> None:
    session = _session_with(
        [_internal_message(kind, source, notice_text)],
        session_id=f"title-internal-only-{kind}",
    )
    events = list(session.events)

    assert title_from_events(events) == ""
    projection = SessionProjection(events)
    assert projection.title_text in (None, "")


@pytest.mark.parametrize("kind,source,notice_text", INTERNAL_SOURCES, ids=SOURCE_IDS)
def test_runtime_view_and_list_titles_take_the_first_real_human_message(
    tmp_path: Path, kind: str, source: dict[str, Any], notice_text: str
) -> None:
    data_dir = tmp_path / "data"
    session_id = f"title-runtime-{kind}"
    _persist_session(
        data_dir,
        session_id,
        [
            _internal_message(kind, source, notice_text),
            _human_message(HUMAN_TEXT),
        ],
    )
    runtime, _adapter = make_runtime(data_dir)
    try:
        listed_before = {item["id"]: item for item in runtime.list_sessions()}
        assert listed_before[session_id]["title"] == HUMAN_TEXT

        view = runtime.get_session(session_id)
        assert view["title"] == HUMAN_TEXT

        listed_after = {item["id"]: item for item in runtime.list_sessions()}
        assert listed_after[session_id]["title"] == HUMAN_TEXT
    finally:
        runtime.close()


def test_runtime_internal_only_session_uses_empty_title_fallback(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    session_id = "title-runtime-internal-only"
    _persist_session(
        data_dir,
        session_id,
        [
            _internal_message(kind, source, notice_text)
            for kind, source, notice_text in INTERNAL_SOURCES
        ],
    )
    runtime, _adapter = make_runtime(data_dir)
    try:
        listed_before = {item["id"]: item for item in runtime.list_sessions()}
        assert listed_before[session_id]["title"] == INTERNAL_TITLE_FALLBACK

        view = runtime.get_session(session_id)
        assert view["title"] == INTERNAL_TITLE_FALLBACK

        listed_after = {item["id"]: item for item in runtime.list_sessions()}
        assert listed_after[session_id]["title"] == INTERNAL_TITLE_FALLBACK
    finally:
        runtime.close()


def test_real_human_first_message_keeps_title_regression(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    session_id = "title-human-regression"
    tool_jobs = INTERNAL_SOURCES[-1][1]
    agent_message = INTERNAL_SOURCES[-3][1]
    _persist_session(
        data_dir,
        session_id,
        [
            _human_message(HUMAN_TEXT),
            _message("INTERNAL trailing job notice 7f2a", tool_jobs, message_id="job-1"),
            _human_message(LATER_HUMAN_TEXT, message_id="human-second-7f2a"),
            _message("INTERNAL trailing relay 7f2a", agent_message, message_id="relay-1"),
        ],
    )
    runtime, _adapter = make_runtime(data_dir)
    try:
        listed = {item["id"]: item for item in runtime.list_sessions()}
        assert listed[session_id]["title"] == HUMAN_TEXT
        view = runtime.get_session(session_id)
        assert view["title"] == HUMAN_TEXT
        listed = {item["id"]: item for item in runtime.list_sessions()}
        assert listed[session_id]["title"] == HUMAN_TEXT
    finally:
        runtime.close()


# ---------------------------------------------------------------------------
# 重试原文：协议/内部回归（LocalRuntime._last_real_user_text）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind,source,notice_text", INTERNAL_SOURCES, ids=SOURCE_IDS)
def test_retry_original_text_skips_internal_injections_before_and_after_human(
    tmp_path: Path, kind: str, source: dict[str, Any], notice_text: str
) -> None:
    """协议/内部回归：尾部注入任一内部来源后仍取最近真实人类原文。"""
    session = _session_with(
        [
            _internal_message(kind, source, notice_text),
            _human_message(HUMAN_TEXT),
            _internal_message(kind, source, notice_text),
        ],
        session_id=f"retry-unit-{kind}",
    )
    runtime, _adapter = make_runtime(tmp_path / "data")
    try:
        assert runtime._last_real_user_text(session.events) == HUMAN_TEXT
    finally:
        runtime.close()


def test_retry_original_text_is_empty_when_only_internal_sources_exist(
    tmp_path: Path,
) -> None:
    session = _session_with(
        [
            _internal_message(kind, source, notice_text)
            for kind, source, notice_text in INTERNAL_SOURCES
        ],
        session_id="retry-unit-internal-only",
    )
    runtime, _adapter = make_runtime(tmp_path / "data")
    try:
        assert runtime._last_real_user_text(session.events) == ""
    finally:
        runtime.close()


def test_retry_original_text_picks_the_latest_real_human_message(
    tmp_path: Path,
) -> None:
    tool_jobs = INTERNAL_SOURCES[-1][1]
    subagent_settled = INTERNAL_SOURCES[-2][1]
    agent_message = INTERNAL_SOURCES[-3][1]
    session = _session_with(
        [
            _human_message(OLDER_HUMAN_TEXT, message_id="human-older-7f2a"),
            _message("INTERNAL job notice 7f2a", tool_jobs, message_id="job-1"),
            _message("INTERNAL relay body 7f2a", agent_message, message_id="relay-1"),
            _human_message(LATER_HUMAN_TEXT, message_id="human-later-7f2a"),
            _message(
                "INTERNAL subagent notice 7f2a",
                subagent_settled,
                message_id="child-1",
            ),
        ],
        session_id="retry-unit-latest-human",
    )
    runtime, _adapter = make_runtime(tmp_path / "data")
    try:
        assert runtime._last_real_user_text(session.events) == LATER_HUMAN_TEXT
    finally:
        runtime.close()


# ---------------------------------------------------------------------------
# pinned brief：协议/内部回归（harness.compaction.region.first_user_brief_seqs）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind,source,notice_text", INTERNAL_SOURCES, ids=SOURCE_IDS)
def test_first_user_brief_pins_only_the_first_real_human_message(
    kind: str, source: dict[str, Any], notice_text: str
) -> None:
    """协议/内部回归：首条内部注入被跳过，只 pin 随后真实人类 user brief 的 seq。"""
    session = Session(SessionHeader(id=f"pin-unit-{kind}", created_at=0))
    session.append("user/message", _internal_message(kind, source, notice_text))
    human = session.append("user/message", _human_message(HUMAN_TEXT))
    session.append(
        "user/message", _human_message(LATER_HUMAN_TEXT, message_id="human-later-7f2a")
    )

    assert first_user_brief_seqs(session, max_tokens=4096) == frozenset({human.seq})


@pytest.mark.parametrize("kind,source,notice_text", INTERNAL_SOURCES, ids=SOURCE_IDS)
def test_first_user_brief_does_not_pin_internal_only_session(
    kind: str, source: dict[str, Any], notice_text: str
) -> None:
    session = _session_with(
        [_internal_message(kind, source, notice_text)],
        session_id=f"pin-internal-only-{kind}",
    )
    assert first_user_brief_seqs(session, max_tokens=4096) == frozenset()


@pytest.mark.parametrize("kind,source,notice_text", NEW_SOURCE_CASES, ids=NEW_SOURCE_KINDS)
def test_first_user_brief_keeps_max_tokens_budget_bounds(
    kind: str, source: dict[str, Any], notice_text: str
) -> None:
    short_human = _human_message("SHORT HUMAN BRIEF 7f2a")
    within = _session_with(
        [
            _internal_message(kind, source, notice_text),
            short_human,
        ],
        session_id=f"pin-budget-within-{kind}",
    )
    expected_seq = within.events[-1].seq
    assert first_user_brief_seqs(within, max_tokens=4096) == frozenset({expected_seq})
    assert first_user_brief_seqs(within, max_tokens=0) == frozenset()
    assert first_user_brief_seqs(within, max_tokens=-1) == frozenset()

    over_budget = _session_with(
        [
            _internal_message(kind, source, notice_text),
            _human_message("WORD " * 2000),
        ],
        session_id=f"pin-budget-over-{kind}",
    )
    assert first_user_brief_seqs(over_budget, max_tokens=50) == frozenset()


# ---------------------------------------------------------------------------
# 校验未放宽：合法内部来源仍被接受，畸形来源仍被拒绝
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind,source,notice_text", INTERNAL_SOURCES, ids=SOURCE_IDS)
def test_valid_internal_source_messages_are_still_accepted(
    kind: str, source: dict[str, Any], notice_text: str
) -> None:
    session = Session(SessionHeader(id=f"valid-source-{kind}", created_at=0))
    event = session.append(
        "user/message", _internal_message(kind, source, notice_text)
    )
    assert event.type == "user/message"
    assert len(session.events) == 1


# (kind, label, malformed source, token that the validation error must name)
MALFORMED_SOURCES: tuple[tuple[str, str, dict[str, Any], str], ...] = (
    (
        "agent-message",
        "missing senderSessionId",
        {"kind": "agent-message", "form": "relay"},
        "senderSessionId",
    ),
    (
        "agent-message",
        "form is not relay",
        {
            "kind": "agent-message",
            "form": "notice",
            "senderSessionId": "sender-session-7f2a",
        },
        "relay",
    ),
    (
        "subagent-settled",
        "form is not notice",
        {
            "kind": "subagent-settled",
            "form": "relay",
            "summary": "child finished",
            "senderSessionId": "child-session-7f2a",
        },
        "notice",
    ),
    (
        "subagent-settled",
        "missing summary",
        {
            "kind": "subagent-settled",
            "form": "notice",
            "senderSessionId": "child-session-7f2a",
        },
        "summary",
    ),
    (
        "tool-jobs",
        "form is not notice",
        {"kind": "tool-jobs", "form": "relay", "summary": "job finished"},
        "notice",
    ),
    (
        "tool-jobs",
        "missing summary",
        {"kind": "tool-jobs", "form": "notice"},
        "summary",
    ),
)
MALFORMED_IDS = [f"{kind}-{label}" for kind, label, _source, _token in MALFORMED_SOURCES]


@pytest.mark.parametrize(
    "kind,label,malformed_source,expected_token", MALFORMED_SOURCES, ids=MALFORMED_IDS
)
def test_malformed_internal_sources_are_rejected_by_event_validation(
    kind: str,
    label: str,
    malformed_source: dict[str, Any],
    expected_token: str,
) -> None:
    message = _message("MALFORMED NOTICE 7f2a", malformed_source, message_id="bad-7f2a")

    with pytest.raises(SessionValidationError) as direct:
        validate_event_data("user/message", message)
    assert expected_token in str(direct.value)

    session = Session(SessionHeader(id=f"reject-unit-{kind}", created_at=0))
    with pytest.raises(SessionValidationError) as appended:
        session.append("user/message", message)
    assert expected_token in str(appended.value)
    assert len(session.events) == 0
