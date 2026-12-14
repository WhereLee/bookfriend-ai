from __future__ import annotations

from bookfriend.harness.context import (
    SystemPrompt,
    apply_system_update,
    assemble_system_admission,
    read_admission,
)
from bookfriend.harness.session import Session, SessionHeader
from bookfriend.harness.session.types import SurfaceOp


def _session() -> Session:
    session = Session(SessionHeader(id="admission", created_at=0))
    session.append("turn/start", {"turn": 1})
    return session


def _assemble(prompt: SystemPrompt, session: Session, step: int = 1):
    return prompt.assemble(session=session, turn=1, step=step, tools=())


def test_first_commitment_writes_empty_head() -> None:
    session = _session()
    prompt = SystemPrompt()
    apply_system_update(session, _assemble(prompt, session).system_updates(False))
    events = [event for event in session.events if event.type == "system/message"]
    assert len(events) == 1
    assert events[0].data["message"]["content"] == [{"type": "text", "text": ""}]
    assert read_admission(session).head_seq == events[0].seq


def test_unchanged_prompt_is_not_rewritten() -> None:
    session = _session()
    prompt = SystemPrompt(default_text="stable")
    apply_system_update(session, _assemble(prompt, session).system_updates(False))
    update = _assemble(prompt, session).system_updates(False)
    assert update.system_messages == ()
    assert update.replace_seq is None


def test_text_change_replaces_single_head() -> None:
    session = _session()
    prompt = SystemPrompt(default_text="v1")
    apply_system_update(session, _assemble(prompt, session).system_updates(False))
    dispose = prompt.section("base", "v2")
    dispose()
    prompt2 = SystemPrompt(default_text="v2")
    update = _assemble(prompt2, session).system_updates(False)
    assert len(update.system_messages) == 1
    assert update.replace_seq is not None
    apply_system_update(session, update)
    systems = [e for e in session.events if e.type == "system/message"]
    assert len(systems) == 2
    assert systems[-1].surface_op == SurfaceOp("replace", systems[0].seq, systems[0].seq)
    assert read_admission(session).head_seq == systems[-1].seq


def test_complete_flag_and_retirement() -> None:
    session = _session()
    prompt = SystemPrompt()
    prompt.section("base", "base")
    apply_system_update(session, _assemble(prompt, session).system_updates(False))
    prompt.section("win", "only this", complete=True)
    update = _assemble(prompt, session).system_updates(False)
    apply_system_update(session, update)
    state = read_admission(session)
    assert state.complete is True
    assert set(state.sections) == {"win"}

    prompt2 = SystemPrompt()
    prompt2.section("base", "base")
    prompt2.section("win", "")
    retired_prompt = SystemPrompt()
    retired_prompt.section("base", "base")
    retired_prompt.section("win", "", retire=True)
    update = _assemble(retired_prompt, session).system_updates(False)
    apply_system_update(session, update)
    assert "win" not in read_admission(session).sections


def test_compaction_sets_needs_rebuild_and_retry_only_rebuilds() -> None:
    session = _session()
    prompt = SystemPrompt(default_text="stable")
    apply_system_update(session, _assemble(prompt, session).system_updates(False))
    session.append("compaction/start", {"compactionId": "c1"})
    session.append("compaction/end", {"compactionId": "c1"})
    session.append(
        "compaction/summary",
        {
            "compactionId": "c1",
            "summary": [{"type": "text", "text": "s"}],
            "shadowedRange": {"start": 0, "end": 0},
            "shadowedSeqs": [0],
            "shadowedTokenCount": 10,
            "provider": "p",
            "model": "m",
        },
    )
    state = read_admission(session)
    assert state.needs_rebuild is True
    retry = _assemble(prompt, session).system_updates(True)
    assert len(retry.system_messages) == 1
    assert retry.system_messages[0]["message"]["source"].get("reset") is True
    apply_system_update(session, retry)
    assert read_admission(session).needs_rebuild is False


def test_retry_without_rebuild_never_rewrites() -> None:
    session = _session()
    prompt = SystemPrompt(default_text="stable")
    apply_system_update(session, _assemble(prompt, session).system_updates(False))
    assert _assemble(prompt, session).system_updates(True).system_messages == ()


def test_admission_state_folds_multiple_sections_and_indices() -> None:
    state = None
    session = _session()
    prompt = SystemPrompt()
    prompt.section("one", "first", order=1)
    prompt.section("two", "second", order=2)
    update = _assemble(prompt, session).system_updates(False)
    apply_system_update(session, update)
    state = read_admission(session)
    assert set(state.sections) == {"one", "two"}
    assert state.sections["two"]["contentIndex"] == "1"
    payloads, replace_seq = assemble_system_admission(
        state, [], turn=2, step=1, retry=False
    )
    assert payloads
    assert replace_seq == state.head_seq
