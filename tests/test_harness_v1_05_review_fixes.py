from __future__ import annotations

import pytest

from bookfriend.harness.agent import AgentOptions
from bookfriend.harness.compaction import (
    BasicCompactionEngine,
    CompactSpec,
    ManualCompactionError,
    SummaryOutput,
    compact_region,
    select_range,
    unmatched_compaction_start,
    validate_region,
)
from bookfriend.harness.context import SystemPrompt, apply_system_update, read_admission
from bookfriend.harness.meter import TokenMeter
from bookfriend.harness.session import Session, SessionHeader, SurfaceOp
from bookfriend.harness.session.types import SessionValidationError

from v1_04_helpers import ScriptedAdapter, make_loop, text_script, user_text


def _session(id_: str = "fixes") -> Session:
    return Session(SessionHeader(id=id_, created_at=0))


def _user(session: Session, text: str) -> int:
    return session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": text}]},
    ).seq


def _summary(text: str = "short") -> SummaryOutput:
    return SummaryOutput(
        blocks=({"type": "text", "text": text},),
        provider="p",
        model="m",
    )


def test_system_head_precedes_claimed_user_message() -> None:
    prompt = SystemPrompt(default_text="system first")
    adapter = ScriptedAdapter([text_script("ok")])
    loop = make_loop(adapter, system_prompt=prompt)
    session = _session("order")
    agent = loop.create(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("hi"))
    agent.when_idle()
    roles = [message["role"] for message in session.derive_messages()]
    assert roles[:2] == ["system", "user"]
    assert session.surface_nodes[0] == next(
        e.seq for e in session.events if e.type == "system/message"
    )


def test_surface_replace_splices_between_neighbours() -> None:
    session = _session("splice")
    first = _user(session, "first")
    middle = _user(session, "middle")
    last = _user(session, "last")
    checkpoint = session.append(
        "user/message",
        {
            "role": "user",
            "content": [{"type": "text", "text": "checkpoint"}],
            "source": {"kind": "compact-checkpoint", "compactionId": "c1"},
        },
        surface_op=SurfaceOp("replace", middle, middle),
        source_event_seqs=(middle,),
    )
    nodes = session.surface_nodes
    assert nodes == (first, checkpoint.seq, last)
    assert [m["content"][0]["text"] for m in session.derive_messages()] == [
        "first",
        "checkpoint",
        "last",
    ]


def test_pruner_keeps_following_messages_after_replaced_result() -> None:
    session = _session("prune-order")
    _user(session, "before")
    result_seq = session.append(
        "tool/result",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "tool",
                "toolCallId": "c1",
                "content": [{"type": "text", "text": "r" * 500}],
            },
        },
    ).seq
    _user(session, "after")
    from bookfriend.harness.compaction import PruneConfig, prune_session

    prune_session(
        session,
        PruneConfig(max_tokens=40, head_ratio=0.5, tail_ratio=0.25),
    )
    nodes = session.surface_nodes
    assert result_seq not in nodes
    assert nodes[-1] == [
        e.seq for e in session.events if e.type == "user/message"
    ][-1]
    assert [m["role"] for m in session.derive_messages()] == [
        "user",
        "tool",
        "user",
    ]


def test_paired_retain_cut_retreats_instead_of_refusing() -> None:
    session = _session("pair-cut")
    session.append(
        "system/message",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "system",
                "content": [{"type": "text", "text": "sys"}],
            },
        },
    )
    for index in range(8):
        _user(session, f"call-{index}")
        session.append(
            "assistant/message",
            {
                "turn": 1,
                "step": 1,
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool-call",
                            "id": f"c{index}",
                            "name": "t",
                            "arguments": "{}",
                        }
                    ],
                    "source": {"kind": "model", "provider": "p", "model": "m"},
                },
                "stream": [],
            },
        )
        session.append(
            "tool/result",
            {
                "turn": 1,
                "step": 1,
                "message": {
                    "role": "tool",
                    "toolCallId": f"c{index}",
                    "content": [{"type": "text", "text": "r" * 40}],
                },
            },
        )
    measurement = TokenMeter().measure(session)
    selected = select_range(session, measurement.nodes, retain_tokens=120)
    assert selected is not None
    assert selected.shadowed_seqs
    validate_region(session, selected.start_seq, selected.end_seq)


def test_retired_section_admission_converges() -> None:
    session = _session("converge")
    session.append("turn/start", {"turn": 1})
    prompt = SystemPrompt()
    prompt.section("a", "alpha")
    prompt.section("b", "beta")
    apply_system_update(
        session, prompt.assemble(session=session, turn=1, step=1, tools=()).system_updates(False)
    )
    prompt.section("a", "", retire=True)
    update = prompt.assemble(
        session=session, turn=1, step=2, tools=()
    ).system_updates(False)
    assert len(update.system_messages) == 1
    apply_system_update(session, update)
    assert read_admission(session).sections.keys() == {"b"}
    again = prompt.assemble(
        session=session, turn=1, step=3, tools=()
    ).system_updates(False)
    assert again.system_messages == ()


def test_end_seed_clears_unmatched_compaction_start() -> None:
    session = _session("seed")
    session.append("compaction/start", {"compactionId": "c1"})
    session.append("session/end-seed", {"inherited": True})
    assert unmatched_compaction_start(session) is None


def test_model_switch_error_keeps_structured_code() -> None:
    session = _session("switch-code")
    adapter = ScriptedAdapter([text_script("one")])
    loop = make_loop(adapter)
    agent = loop.create(session, AgentOptions("p", "m")).agent
    agent.followup(user_text("first"))
    agent.when_idle()

    class _Engine:
        spec = CompactSpec(context_window=1000)

        def compact_if_needed(self, session, **kwargs):
            raise ManualCompactionError("blocked", code="MODEL_SWITCH_COMPACTION_FAILED")

    loop.compaction = _Engine()
    agent2 = loop.create(session, AgentOptions("q", "m2")).agent
    agent2.followup(user_text("second"))
    agent2.when_idle()
    end = [e for e in session.events if e.type == "turn/end"][-1]
    assert end.data["reason"]["kind"] == "error"
    assert end.data["reason"]["error"]["code"] == "MODEL_SWITCH_COMPACTION_FAILED"


def test_meter_uses_anchor_header_not_latest_header() -> None:
    session = _session("anchor")
    session.append(
        "user/message",
        {"role": "user", "content": [{"type": "text", "text": "x" * 400}]},
    )
    session.append(
        "request/header",
        {"header": {"provider": "p", "model": "m"}, "reason": "initial"},
    )
    session.append(
        "assistant/message",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "ok"}],
                "source": {"kind": "model", "provider": "p", "model": "m"},
            },
            "usage": {"inputTokens": 500, "outputTokens": 10, "totalTokens": 510},
            "stream": [],
        },
    )
    session.append(
        "request/header",
        {"header": {"provider": "q", "model": "m"}, "reason": "change"},
    )
    measurement = TokenMeter().measure(
        session, header={"provider": "p", "model": "m"}
    )
    assert measurement.baseline == 510


def test_descending_shadow_range_is_accepted() -> None:
    session = _session("desc")
    session.append("user/message", {"role": "user", "content": [{"type": "text", "text": "a"}]})
    session.append("user/message", {"role": "user", "content": [{"type": "text", "text": "b"}]})
    session.append(
        "compaction/prune",
        {
            "shadowedRange": {"start": 1, "end": 0},
            "shadowedSeqs": [0, 1],
            "shadowedTokenCount": 4,
        },
    )
    assert session.events[-1].type == "compaction/prune"


def test_default_base_survives_custom_sections() -> None:
    prompt = SystemPrompt(default_text="base default")
    prompt.section("extra", "extra text")
    assembly = prompt.assemble(session=_session(), turn=1, step=1, tools=())
    names = [section["name"] for section in assembly.sections]
    assert names == ["base", "extra"]


def test_multiple_complete_sections_are_rejected() -> None:
    prompt = SystemPrompt()
    prompt.section("a", "a", complete=True)
    prompt.section("b", "b", complete=True)
    with pytest.raises(ValueError, match="only one"):
        prompt.assemble(session=_session(), turn=1, step=1, tools=())


def test_auto_owner_mismatch_is_busy() -> None:
    session = _session("owner")
    session.append("turn/start", {"turn": 2})
    _user(session, "a")
    _user(session, "b")
    measurement = TokenMeter().measure(session)
    range_ = select_range(session, measurement.nodes, retain_tokens=0)
    with pytest.raises(ManualCompactionError) as error:
        compact_region(session, range_, lambda _input: _summary(), owner=1)
    assert error.value.code == "busy"


def test_extra_sections_keep_complete_flag_invalid_state_rejected() -> None:
    session = _session("invalid-source")
    with pytest.raises(SessionValidationError):
        session.append(
            "user/message",
            {
                "role": "user",
                "content": [{"type": "text", "text": "x"}],
                "source": {"kind": "unknown-context"},
            },
        )


def test_fold_nodes_match_spliced_surface_order() -> None:
    session = _session("fold-order")
    session.append(
        "system/message",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "system",
                "content": [{"type": "text", "text": "v1"}],
            },
        },
    )
    _user(session, "hello")
    session.append(
        "assistant/message",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "answer"}],
                "source": {"kind": "model", "provider": "p", "model": "m"},
            },
            "stream": [],
        },
    )
    head = session.surface_nodes[0]
    replacement = session.append(
        "system/message",
        {
            "turn": 1,
            "step": 2,
            "message": {
                "role": "system",
                "content": [{"type": "text", "text": "v2"}],
                "source": {
                    "kind": "system-prompt",
                    "sections": [
                        {"name": "base", "state": "active", "contentIndex": "0"}
                    ],
                },
            },
        },
        surface_op=SurfaceOp("replace", head, head),
        source_event_seqs=(head,),
    )
    assert session.surface_nodes[0] == replacement.seq
    measurement = TokenMeter().measure(session)
    assert tuple(node.seq for node in measurement.nodes) == session.surface_nodes
    selected = select_range(
        session, measurement.nodes, retain_tokens=0
    )
    assert selected is not None


def test_two_successive_compactions_after_rebuild() -> None:
    session = _session("two-compactions")
    session.append(
        "system/message",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "system",
                "content": [{"type": "text", "text": "system"}],
                "source": {
                    "kind": "system-prompt",
                    "sections": [
                        {"name": "base", "state": "active", "contentIndex": "0"}
                    ],
                },
            },
        },
    )
    for index in range(3):
        _user(session, f"first-{index} " + "a" * 300)
    engine = BasicCompactionEngine(
        ask_model=lambda _input: _summary(),
        meter=TokenMeter(),
        spec=CompactSpec(context_window=10_000, retain_tokens=0),
    )
    assert engine.compact_now(session) is not None
    for index in range(3):
        _user(session, f"second-{index} " + "b" * 300)
    assert engine.compact_now(session) is not None
    summaries = [e for e in session.events if e.type == "compaction/summary"]
    assert len(summaries) == 2
    roles = [message["role"] for message in session.derive_messages()]
    assert roles[0] == "system"
    assert all(role != "system" for role in roles[1:])


def test_legacy_system_not_first_is_refused_for_compaction() -> None:
    session = _session("legacy-order")
    _user(session, "before")
    session.append(
        "system/message",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "system",
                "content": [{"type": "text", "text": "late system"}],
            },
        },
    )
    _user(session, "after")
    measurement = TokenMeter().measure(session)
    with pytest.raises(Exception) as error:
        select_range(session, measurement.nodes, retain_tokens=0)
    assert "system message is not the surface head" in str(error.value)


def test_inverted_positional_surface_op_is_legal() -> None:
    session = _session("inverted-op")
    head = session.append(
        "system/message",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "system",
                "content": [{"type": "text", "text": "v1"}],
            },
        },
    ).seq
    first = _user(session, "first")
    _user(session, "kept")
    replacement_head = session.append(
        "system/message",
        {
            "turn": 1,
            "step": 2,
            "message": {
                "role": "system",
                "content": [{"type": "text", "text": "v2"}],
            },
        },
        surface_op=SurfaceOp("replace", head, head),
        source_event_seqs=(head,),
    ).seq
    checkpoint = session.append(
        "user/message",
        {
            "role": "user",
            "content": [{"type": "text", "text": "checkpoint"}],
            "source": {"kind": "compact-checkpoint", "compactionId": "c1"},
        },
        surface_op=SurfaceOp("replace", replacement_head, first),
        source_event_seqs=(replacement_head, first),
    )
    assert session.surface_nodes[0] == checkpoint.seq
    assert len(session.derive_messages()) == 2


def test_inverted_shadowed_range_accepts_positional_span() -> None:
    session = _session("inverted-shadow")
    _user(session, "a")
    _user(session, "b")
    _user(session, "c")
    session.append(
        "compaction/prune",
        {
            "shadowedRange": {"start": 2, "end": 0},
            "shadowedSeqs": [2, 1, 0],
            "shadowedTokenCount": 6,
        },
    )
    assert session.events[-1].type == "compaction/prune"


def test_successive_compactions_with_retained_tail() -> None:
    session = _session("retained-tail")
    session.append(
        "system/message",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "system",
                "content": [{"type": "text", "text": "system"}],
                "source": {
                    "kind": "system-prompt",
                    "sections": [
                        {"name": "base", "state": "active", "contentIndex": "0"}
                    ],
                },
            },
        },
    )
    for index in range(6):
        _user(session, f"m{index} " + "a" * 800)
    engine = BasicCompactionEngine(
        ask_model=lambda _input: _summary(),
        meter=TokenMeter(),
        spec=CompactSpec(
            context_window=100_000, threshold_ratio=0.9, retain_tokens=400
        ),
    )
    first = engine.compact_now(session)
    assert first is not None
    for index in range(4):
        _user(session, f"n{index} " + "b" * 800)
    second = engine.compact_now(session)
    assert second is not None
    summaries = [e for e in session.events if e.type == "compaction/summary"]
    assert len(summaries) == 2
    roles = [message["role"] for message in session.derive_messages()]
    assert roles[0] == "system"
    assert all(role != "system" for role in roles[1:])


def test_engine_level_inverted_retained_tail_compaction() -> None:
    session = _session("inverted-engine")
    session.append(
        "system/message",
        {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "system",
                "content": [{"type": "text", "text": "system"}],
                "source": {
                    "kind": "system-prompt",
                    "sections": [
                        {"name": "base", "state": "active", "contentIndex": "0"}
                    ],
                },
            },
        },
    )
    for index in range(6):
        _user(session, f"p{index} " + "a" * 800)
    engine = BasicCompactionEngine(
        ask_model=lambda _input: _summary(),
        meter=TokenMeter(),
        spec=CompactSpec(
            context_window=100_000, threshold_ratio=0.9, retain_tokens=200
        ),
    )
    assert engine.compact_now(session) is not None
    _user(session, "growth " + "b" * 800)
    second = engine.compact_now(session)
    assert second is not None
    summary_events = [
        e for e in session.events if e.type == "compaction/summary"
    ]
    shadowed_range = summary_events[-1].data["shadowedRange"]
    assert shadowed_range["start"] > shadowed_range["end"]
    assert session.surface_nodes[0] == next(
        e.seq for e in session.events if e.type == "system/message"
    )
